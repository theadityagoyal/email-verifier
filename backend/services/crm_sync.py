"""Operator-enabled CRM synchronization. One bounded page per connector per cycle."""
import asyncio
import re

import httpx
from sqlalchemy import select

from models.database import ApiSession
from models.models import Email
from models.operations import Suppression
from models.tenant import organization_scope
from services.contact_import import contact_page, connectors
from services.controls import blocked, charge, log_event, suppressed_count
from utils.config import settings
from utils.logging import get_logger
from validators.syntax_validator import canonical_email, validate_syntax

logger = get_logger(__name__)
FIELDS = {"hubspot": "ev_status", "zoho": "EV_Status", "salesforce": "EV_Status__c", "mailchimp": "EVSTATUS"}
MODES = {"preview", "write", "verify_and_write"}


def configuration():
    return {p: {"mode": c.get("sync", "off") if c.get("sync") in MODES else "off",
                "field": FIELDS[p], "refresh": bool(c.get("refresh_token"))}
            for p, c in connectors().items()}


def salesforce_host(config):
    host = config.get("host", "")
    if not re.fullmatch(r"[a-zA-Z0-9-]+(?:[.]sandbox)?[.]my[.]salesforce[.]com", host):
        raise ValueError("Salesforce host required")
    return "https://" + host


async def authorized(client, provider, config):
    if not config.get("refresh_token"):
        return config
    if provider == "hubspot":
        url = "https://api.hubspot.com/oauth/v3/token"
    elif provider == "zoho":
        region = config.get("region", "com")
        if region not in {"com", "in", "eu", "com.au", "jp", "ca"}:
            raise ValueError("Unsupported region")
        accounts = "zohocloud.ca" if region == "ca" else "zoho." + region
        url = f"https://accounts.{accounts}/oauth/v2/token"
    elif provider == "salesforce":
        url = salesforce_host(config) + "/services/oauth2/token"
    else:
        raise ValueError("Use a Mailchimp access token")
    form = {key: config[key] for key in ("client_id", "client_secret", "refresh_token")}
    reply = await client.post(url, data=dict(form, grant_type="refresh_token"))
    reply.raise_for_status()
    token = reply.json()["access_token"]
    if not isinstance(token, str) or not token:
        raise ValueError("Invalid OAuth response")
    return dict(config, token=token)


async def write_status(client, provider, config, record_id, status):
    if not re.fullmatch("[a-zA-Z0-9]{1,64}", record_id):
        raise ValueError("Unexpected contact id")
    data = {FIELDS[provider]: status}
    headers = {"Authorization": "Bearer " + config["token"]}
    method = "PATCH"
    if provider == "hubspot":
        url = "https://api.hubapi.com/crm/v3/objects/contacts/" + record_id
        body = {"properties": data}
    elif provider == "salesforce":
        url = salesforce_host(config) + "/services/data/v61.0/sobjects/Contact/" + record_id
        body = data
    elif provider == "zoho":
        method = "PUT"
        url = "https://www.zohoapis." + config.get("region", "com") + "/crm/v8/Contacts/" + record_id
        headers = {"Authorization": "Zoho-oauthtoken " + config["token"]}
        body = {"data": [data], "trigger": []}
    else:
        url = "https://" + config["region"] + ".api.mailchimp.com/3.0/lists/" + config["audience"] + "/members/" + record_id
        body = {"merge_fields": data}
    response = await client.request(method, url, headers=headers, json=body)
    response.raise_for_status()
    if provider == "zoho" and response.json()["data"][0]["status"] != "success":
        raise ValueError("Zoho rejected update")


async def resolve(email, verify_new):
    async with ApiSession() as db:
        row = (await db.execute(select(Email.verdict, blocked().label("held")).where(Email.email == email))).first()
        if row:
            return "suppressed" if row.held else row.verdict
        if await suppressed_count(db, [email]):
            return "suppressed"
        if not verify_new or settings.SMTP_CHECKS_PAUSED or not validate_syntax(email)[0]:
            return None
        await charge(db, "CRM", "crm.verification")
        await db.commit()
    from services.email_service import verify_email
    await verify_email(email)
    return await resolve(email, False)


async def page_statuses(addresses, verify_new):
    """Resolve an entire provider page without holding a DB connection during HTTP."""
    if len(addresses) <= 1:
        return {address: await resolve(address, verify_new) for address in addresses}
    async with ApiSession() as db:
        rows = await db.execute(select(Email.email, Email.verdict, blocked().label("held"))
                                .where(Email.email.in_(addresses)))
        statuses = {row.email: "suppressed" if row.held else row.verdict for row in rows}
        missing = addresses - statuses.keys()
        if missing:
            targets = missing | {address.rpartition("@")[2] for address in missing}
            held = set(await db.scalars(select(Suppression.target).where(Suppression.target.in_(targets))))
            for email in missing:
                if email in held or email.rpartition("@")[2] in held:
                    statuses[email] = "suppressed"
    return statuses


async def sync_page(client, provider, config, cursor):
    mode = config.get("sync")
    if mode not in MODES:
        raise ValueError("Sync disabled")
    config = await authorized(client, provider, config)
    rows, next_cursor = await contact_page(client, provider, dict(config, status_field=FIELDS[provider]), cursor)
    matched = written = 0
    contacts = [(canonical_email(row["email"]), row) for row in rows]
    verify_new = mode == "verify_and_write"
    statuses = await page_statuses({address for address, _ in contacts}, verify_new)
    for email, row in contacts:
        if verify_new and email not in statuses:
            # Recheck immediately before charging, once per canonical address.
            statuses[email] = await resolve(email, True)
        status = statuses.get(email)
        if status not in {"safe", "risky", "unsafe", "unknown", "suppressed"}:
            continue
        matched += 1
        if mode != "preview" and row.get("previous") != status:
            await write_status(client, provider, config, row["id"], status)
            written += 1
            await asyncio.sleep(0.25)
    return next_cursor or "", f"{provider} {mode}: read {len(rows)}, matched {matched}, updated {written}"


async def run():
    cursors = {}
    while True:
        for key in settings.CONTACT_IMPORTS:
            if not key.isdecimal():
                continue
            with organization_scope(int(key)):
                for provider, cfg in connectors().items():
                    if cfg.get("sync") not in MODES:
                        continue
                    slot = key, provider
                    try:
                        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
                            cursor, detail = await sync_page(client, provider, cfg, cursors.get(slot, ""))
                        async with ApiSession() as db:
                            log_event(db, "CRM", "crm.synced", detail)
                            await db.commit()
                        cursors[slot] = cursor
                    except Exception as exc:
                        logger.warning("crm_sync_failed", organization=key, provider=provider, error=type(exc).__name__)
        await asyncio.sleep(900)
