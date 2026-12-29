import asyncio
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine

from accounts import password_hash
from api.v1.endpoints import auth
from models.identity import directory, organizations, users
from utils.rate_limiter import RateLimiter


@pytest.mark.asyncio
async def test_password_reset(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    monkeypatch.setattr(auth, "api_engine", engine)
    monkeypatch.setattr(auth, "sessions", {})
    monkeypatch.setattr(auth, "pending_resets", {})
    monkeypatch.setattr(auth, "limiter", RateLimiter())
    send = Mock()
    monkeypatch.setattr(auth.reset_mail, "send_reset", send)
    monkeypatch.setattr(auth.reset_mail, "configured", lambda: True)
    email = "owner@example.org"
    original = "original-password"
    async with engine.begin() as db:
        await db.run_sync(directory.create_all)
        for i, slug in enumerate(["north", "south"], 1):
            await db.execute(organizations.insert().values(id=i, slug=slug, name=slug))
            salt = str(i) * 32
            await db.execute(users.insert().values(id=i, organization_id=i, email=email,
                             role="admin", salt=salt, password_hash=password_hash(original, salt)))
    app = FastAPI()
    app.include_router(auth.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test/api/v1/auth/") as client:
        account = dict(organization="north", email=email)

        async def login(slug, password):
            return await client.post("login", json=dict(organization=slug, email=email, password=password))

        async def session(slug):
            return {"Authorization": "Bearer " + (await login(slug, original)).json()["token"]}

        north, south = await session("north"), await session("south")
        auth.sessions.clear()
        assert (await client.get("me", headers=north)).json()["organization"] == "north"
        temporary = await session("north")
        assert (await client.post("logout", headers=temporary)).status_code == 204
        auth.sessions.clear()
        assert (await client.get("me", headers=temporary)).status_code == 401
        expired = await session("north")
        async with engine.begin() as db:
            digest = auth.token_digest(expired["Authorization"].split()[1])
            await db.execute(auth.tickets.update().where(auth.tickets.c.digest == digest)
                             .values(expires_at=auth.utc_now_naive()))
        auth.sessions.clear()
        assert (await client.get("me", headers=expired)).status_code == 401
        missing = await client.post("forgot-password", json=dict(account, organization="missing"))
        send.assert_not_called()
        sent = await client.post("forgot-password", json=account)
        assert sent.status_code == missing.status_code == 202 and sent.json() == missing.json()
        assert send.call_args.args[:2] == (email, "north")
        first = send.call_args.args[2]
        assert first not in sent.text
        await client.post("forgot-password", json=account)
        payload = dict(token=send.call_args.args[2], password="new-account-password")
        assert (await client.post("reset-password", json=dict(payload, token=first))).status_code == 400
        assert (await client.post("reset-password", json=dict(payload, password="short"))).status_code == 422
        results = await asyncio.gather(*(client.post("reset-password", json=payload) for _ in range(2)))
        assert sorted(r.status_code for r in results) == [204, 400]
        assert (await client.get("me", headers=north)).status_code == 401
        assert (await client.get("me", headers=south)).status_code == 200
        assert (await login("north", original)).status_code == 401
        assert (await login("north", payload["password"])).status_code == 200
        assert (await login("south", original)).status_code == 200
        monkeypatch.setattr(auth, "reset_lifetime", -1)
        await client.post("forgot-password", json=account)
        payload["token"] = send.call_args.args[2]
        assert (await client.post("reset-password", json=payload)).status_code == 400
        monkeypatch.setattr(auth.reset_mail, "configured", lambda: False)
        assert (await client.post("forgot-password", json=account)).status_code == 503
    await engine.dispose()


@pytest.mark.parametrize("port", [465, 587])
def test_reset_mail(monkeypatch, port):
    mail = auth.reset_mail
    monkeypatch.setattr(mail.settings, "RESET_SES_REGION", "")
    for name, value in dict(RESET_APP_URL="https://app.example.org",
                            RESET_MAIL_FROM="help@example.org", RESET_SMTP_HOST="smtp.example.org",
                            RESET_SMTP_PORT=port, RESET_SMTP_USER="test", RESET_SMTP_PASSWORD="fake").items():
        monkeypatch.setattr(mail.settings, name, value)
    assert mail.configured()
    from unittest.mock import MagicMock
    smtp = MagicMock()
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL" if port == 465 else "SMTP", smtp)
    mail.send_reset("user@example.org", "north", "test-token")
    client = smtp.return_value.__enter__.return_value
    assert client.starttls.called == (port == 587)
    client.login.assert_called_once_with("test", "fake")
    message = client.send_message.call_args.args[0]
    assert message["To"] == "user@example.org"
    assert "https://app.example.org/reset-password#test-token" in message.get_content()


def test_ses_reset_mail(monkeypatch):
    mail = auth.reset_mail
    for name, value in dict(RESET_APP_URL="https://app.example.org", RESET_MAIL_FROM="noreply@example.org",
                            RESET_SES_REGION="us-east-1", RESET_SES_ACCESS_KEY_ID="test",
                            RESET_SES_SECRET_ACCESS_KEY="").items():
        monkeypatch.setattr(mail.settings, name, value)
    assert not mail.configured()
    monkeypatch.setattr(mail.settings, "RESET_SES_SECRET_ACCESS_KEY", "fake")
    assert mail.configured()
    session = Mock()
    monkeypatch.setattr(mail.boto3.session, "Session", session)
    mail.send_reset("user@example.org", "north", "test-token")
    session.assert_called_once_with(region_name="us-east-1", aws_access_key_id="test",
                                    aws_secret_access_key="fake")
    session.return_value.client.assert_called_once_with("ses")
    sent = session.return_value.client.return_value.send_email.call_args.kwargs
    assert sent["Source"] == "noreply@example.org"
    assert sent["Destination"] == {"ToAddresses": ["user@example.org"]}
    assert "https://app.example.org/reset-password#test-token" in sent["Message"]["Body"]["Text"]["Data"]
