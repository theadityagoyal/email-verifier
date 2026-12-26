"""Opt-in consumer for a dedicated SES -> SNS -> SQS subscription."""
import json
import re
import threading
from datetime import datetime, timezone

import boto3
from botocore.config import Config
from sqlalchemy import select
from sqlalchemy.orm import undefer

from models.database import SyncSessionLocal
from models.models import Email, DeliveryFeedback
from models.tenant import organization_scope, organization_ids
from services.delivery_history import provider_for
from utils.config import settings
from utils.logging import get_logger
from utils.timezone import utc_now_naive
from validators.syntax_validator import canonical_email

logger = get_logger(__name__)
stop = threading.Event()
worker = None
state = {"status": "disabled"}


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not parsed.tzinfo:
        raise ValueError("Missing timezone")
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def parse(body, topic):
    envelope = json.loads(body)
    if envelope.get("Type") != "Notification" or envelope.get("TopicArn") != topic:
        raise ValueError("Unexpected SNS envelope")
    event = json.loads(envelope["Message"])
    kind = event.get("eventType") or event.get("notificationType")
    if kind not in ("Bounce", "Delivery", "Complaint"):
        return []
    mail = event["mail"]
    sent = timestamp(mail["timestamp"])
    destinations = {canonical_email(a) for a in mail["destination"]}
    detail = event[kind.lower()]
    when = timestamp(detail["timestamp"])
    if kind == "Delivery":
        addresses = detail["recipients"]
        outcome = "delivered"
    elif kind == "Bounce":
        addresses = [x["emailAddress"] for x in detail["bouncedRecipients"]]
        outcome = "hard_bounce" if detail["bounceType"] == "Permanent" else "soft_bounce"
    else:
        if detail.get("complaintFeedbackType") == "not-spam":
            return []
        addresses = [x["emailAddress"] for x in detail["complainedRecipients"]]
        outcome = "complaint"
    return [(address, sent, when, outcome) for address in
            sorted(destinations.intersection(map(canonical_email, addresses)))]


def record(db, address, sent, when, outcome):
    row = db.scalar(select(Email).options(undefer(Email.verdict))
                    .where(Email.email == address).with_for_update())
    if not row or row.status.value in ("processing", "error"):
        return False
    checked = row.smtp_checked_at if row.smtp_outcome and row.smtp_checked_at else row.verified_at
    if not checked or checked > sent:
        return False  # Never attribute a delayed notification to a newer verification.
    report = db.scalar(select(DeliveryFeedback).where(
        DeliveryFeedback.email_id == row.id, DeliveryFeedback.checked_at == checked).with_for_update())
    if report:
        # Manual corrections are authoritative. Delivery does not clear complaints.
        if (not report.source_time or report.outcome == "complaint" or
                (outcome != "complaint" and report.source_time >= when)):
            return False
    else:
        provider, _ = provider_for(row.smtp_diagnostics, [])
        report = DeliveryFeedback(email_id=row.id, checked_at=checked,
                                  provider=provider or "Unknown", verdict=row.verdict)
        db.add(report)
    report.recorded_at = when
    report.source_time = when
    report.outcome = outcome
    from services.controls import BLOCKING, automatic_block
    if outcome in BLOCKING:
        db.execute(automatic_block(row.email, outcome))
    return True


def consume(client, message):
    events = parse(message["Body"], settings.SES_TOPIC_ARN)
    with organization_scope(settings.SES_ORGANIZATION_ID), SyncSessionLocal() as db:
        changes = sum(record(db, *event) for event in events)
        db.commit()
    client.delete_message(QueueUrl=settings.SES_QUEUE_URL, ReceiptHandle=message["ReceiptHandle"])
    logger.info("ses_feedback_processed", updates=changes)


def poll(region):
    client = None
    while not stop.is_set():
        try:
            if client is None:
                if settings.SES_ORGANIZATION_ID not in organization_ids():
                    raise ValueError("Unknown workspace")
                client = boto3.client("sqs", region_name=region, config=Config(
                    connect_timeout=3, read_timeout=12, retries={"max_attempts": 1}))
            messages = client.receive_message(QueueUrl=settings.SES_QUEUE_URL, WaitTimeSeconds=5,
                                              MaxNumberOfMessages=5).get("Messages", [])
            for message in messages:
                consume(client, message)
            state.update(status="running", last_poll=utc_now_naive().isoformat() + "Z")
        except Exception as exc:
            state.update(status="error")
            logger.warning("ses_consumer_failed", error_type=type(exc).__name__)
            stop.wait(10)


def start():
    global worker
    if not (settings.SES_QUEUE_URL or settings.SES_TOPIC_ARN or settings.SES_ORGANIZATION_ID):
        return
    topic = re.fullmatch(r"arn:aws:sns:([a-z0-9-]+):([0-9]{12}):[A-Za-z0-9_-]+", settings.SES_TOPIC_ARN)
    if not topic or settings.SES_ORGANIZATION_ID < 1 or not re.fullmatch(
            rf"https://sqs[.]{topic[1]}[.]amazonaws[.]com/{topic[2]}/[A-Za-z0-9_-]+",
            settings.SES_QUEUE_URL):
        state.update(status="configuration_error")
        logger.error("ses_invalid_configuration")
        return
    stop.clear()
    state.update(status="starting")
    worker = threading.Thread(target=poll, args=(topic[1],), daemon=True, name="ses-feedback")
    worker.start()


def shutdown():
    stop.set()
    if worker:
        worker.join(timeout=12)
