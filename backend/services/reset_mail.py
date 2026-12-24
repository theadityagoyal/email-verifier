"""Send recovery mail using the SES API or a TLS relay."""
import smtplib
import ssl
from email.message import EmailMessage
from urllib.parse import urlsplit

import boto3
from utils.config import settings


def configured():
    url = urlsplit(settings.RESET_APP_URL)
    secure = url.scheme == "https" or (
        url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"}
    )
    if not (secure and url.hostname and not url.query and not url.fragment and settings.RESET_MAIL_FROM):
        return False
    if settings.RESET_SES_REGION:
        return bool(settings.RESET_SES_ACCESS_KEY_ID and settings.RESET_SES_SECRET_ACCESS_KEY)
    return bool(settings.RESET_SMTP_HOST and
                bool(settings.RESET_SMTP_USER) == bool(settings.RESET_SMTP_PASSWORD))


def send_reset(email, organization, token):
    # A URL fragment keeps the secret out of HTTP request paths and access logs.
    url = settings.RESET_APP_URL.rstrip("/") + "/reset-password#" + token
    message = EmailMessage()
    message["From"] = settings.RESET_MAIL_FROM
    message["To"] = email
    message["Subject"] = f"Reset your EmailVerifier password for {organization}"
    message.set_content(
        f"Use this link to set a new password for the {organization} workspace.\n\n"
        f"{url}\n\nThis link expires in 15 minutes and works once. "
        "If you did not request it, ignore this message."
    )
    if settings.RESET_SES_REGION:
        ses = boto3.session.Session(
            region_name=settings.RESET_SES_REGION,
            aws_access_key_id=settings.RESET_SES_ACCESS_KEY_ID,
            aws_secret_access_key=settings.RESET_SES_SECRET_ACCESS_KEY,
        ).client("ses")
        ses.send_email(
            Source=settings.RESET_MAIL_FROM,
            Destination={"ToAddresses": [email]},
            Message={
                "Subject": {"Data": str(message["Subject"]), "Charset": "UTF-8"},
                "Body": {"Text": {"Data": message.get_content(), "Charset": "UTF-8"}},
            },
        )
        return
    tls = ssl.create_default_context()
    host, port = settings.RESET_SMTP_HOST, settings.RESET_SMTP_PORT
    client = (smtplib.SMTP_SSL(host, port, timeout=12, context=tls)
              if port == 465 else smtplib.SMTP(host, port, timeout=12))
    with client as server:
        if port != 465:
            server.starttls(context=tls)
        if settings.RESET_SMTP_USER:
            server.login(settings.RESET_SMTP_USER, settings.RESET_SMTP_PASSWORD)
        server.send_message(message)
