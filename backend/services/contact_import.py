"""Read-only contact pages. Credentials and provider hosts are never taken from browser input."""
import re

import httpx
from fastapi import HTTPException

from models.tenant import organization_id
from utils.config import settings

PROVIDERS = ("hubspot", "zoho", "salesforce", "mailchimp")


def connectors():
    config = settings.CONTACT_IMPORTS.get(str(organization_id()), {})
    return {key: config[key] for key in PROVIDERS if config.get(key, {}).get("token") or config.get(key, {}).get("refresh_token")}


async def contact_page(client, provider, config, cursor):
    token = config["token"]
    include = bool(config.get("status_field"))
    headers = {"Authorization": "Bearer " + token}
    params = {}
    auth = None
    if provider == "hubspot":
        url = "https://api.hubapi.com/crm/v3/objects/contacts"
        params = {"limit": 100, "properties": "email,ev_status" if include else "email"}
        if cursor:
            if not cursor.isdigit():
                raise HTTPException(422, "Invalid contact cursor")
            params["after"] = cursor
    elif provider == "zoho":
        region = config.get("region", "com")
        if region not in {"com", "in", "eu", "com.au", "jp", "ca"}:
            raise HTTPException(409, "Unsupported Zoho region")
        url = f"https://www.zohoapis.{region}/crm/v8/Contacts"
        headers["Authorization"] = "Zoho-oauthtoken " + token
        params = {"fields":"Email,EV_Status" if include else "Email", "per_page":200}
        if cursor:
            params["page_token"] = cursor
    elif provider == "salesforce":
        host = config.get("host", "")
        if not re.fullmatch(r"[a-zA-Z0-9-]+(?:\.sandbox)?\.my\.salesforce\.com", host):
            raise HTTPException(409, "Configure a Salesforce My Domain host")
        url = f"https://{host}/services/data/v61.0/query"
        if cursor and not re.fullmatch(r"[a-zA-Z0-9]{15,18}", cursor):
            raise HTTPException(422, "Invalid contact cursor")
        clause = f" AND Id > '{cursor}'" if cursor else ""
        fields = "Id, Email, EV_Status__c" if include else "Id, Email"
        params["q"] = f"SELECT {fields} FROM Contact WHERE Email != null" + clause + " ORDER BY Id LIMIT 200"
    elif provider == "mailchimp":
        region, audience = config.get("region", ""), config.get("audience", "")
        if not re.fullmatch(r"us[0-9]+", region) or not re.fullmatch(r"[a-zA-Z0-9]+", audience):
            raise HTTPException(409, "Configure the Mailchimp region and audience")
        if cursor and (not cursor.isdigit() or len(cursor) > 9):
            raise HTTPException(422, "Invalid contact offset")
        url = f"https://{region}.api.mailchimp.com/3.0/lists/{audience}/members"
        headers = {}
        auth = ("verifier", token)
        params = {"status":"subscribed", "count":200, "offset":int(cursor or 0),
                  "fields":"members.id,members.email_address,total_items" + (",members.merge_fields" if include else "")}
    else:
        raise HTTPException(404, "Unsupported connector")
    response = await client.get(url, params=params, headers=headers, auth=auth)
    response.raise_for_status()
    if response.status_code == 204:
        return [], None
    payload = response.json()
    if provider == "hubspot":
        rows = [(r["id"], r["properties"].get("email")) for r in payload["results"]]
        more = payload.get("paging", {}).get("next", {}).get("after")
    elif provider == "zoho":
        rows = [(r["id"], r.get("Email")) for r in payload["data"]]
        more = payload["info"].get("next_page_token")
    elif provider == "salesforce":
        rows = [(r["Id"], r["Email"]) for r in payload["records"]]
        more = rows[-1][0] if len(rows) == 200 else None
    else:
        rows = [(r["id"], r["email_address"]) for r in payload["members"]]
        offset = params["offset"] + len(rows)
        more = offset if rows and offset < payload["total_items"] else None
    contacts = [{"id":str(i), "email":email} for i,email in rows if email]
    if include:
        previous = {}
        source = {"hubspot":"results", "salesforce":"records", "zoho":"data", "mailchimp":"members"}[provider]
        for (rid, email), raw in zip(rows, payload[source]):
            if not email:
                continue
            values = raw.get("properties") if provider == "hubspot" else raw.get("merge_fields") if provider == "mailchimp" else raw
            # Providers may omit unset fields entirely.
            previous[str(rid)] = (values or {}).get(config["status_field"])
        for contact in contacts:
            contact["previous"] = previous.get(contact["id"])
    return contacts, str(more) if more else None
