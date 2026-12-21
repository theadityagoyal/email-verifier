from sqlalchemy import and_, case, or_

from models.models import Email, EmailStatus


SAFE_STATUSES = [
    EmailStatus.verified,
    EmailStatus.deliverable,
    EmailStatus.trusted,
    EmailStatus.probably_valid,
]
RISKY_STATUSES = [
    EmailStatus.risky,
    EmailStatus.unconfirmed,
    EmailStatus.uncertain,
]
UNSAFE_STATUSES = [EmailStatus.invalid, EmailStatus.undeliverable]
SAFE_STATUS_VALUES = frozenset(status.value for status in SAFE_STATUSES)
RISKY_STATUS_VALUES = frozenset(status.value for status in RISKY_STATUSES)
UNSAFE_STATUS_VALUES = frozenset(status.value for status in UNSAFE_STATUSES)


def email_bucket_case(email_model=Email):
    return case(
        (email_model.disposable.is_(True), "unsafe"),
        (
            and_(
                email_model.status.in_(SAFE_STATUSES),
                or_(
                    email_model.role_based.is_(True),
                    email_model.catch_all.is_(True),
                ),
            ),
            "risky",
        ),
        (email_model.status.in_(SAFE_STATUSES), "safe"),
        (email_model.status.in_(RISKY_STATUSES), "risky"),
        (email_model.status.in_(UNSAFE_STATUSES), "unsafe"),
        (email_model.status == EmailStatus.processing, "processing"),
        (email_model.status == EmailStatus.error, "error"),
        else_="unsafe",
    )


def classify_email_bucket(status, disposable=False, role_based=False, catch_all=False):
    status_value = getattr(status, "value", status)
    status_value = str(status_value or "").lower()

    if disposable is True:
        return "unsafe"
    if status_value in SAFE_STATUS_VALUES and (
        role_based is True or catch_all is True
    ):
        return "risky"
    if status_value in SAFE_STATUS_VALUES:
        return "safe"
    if status_value in RISKY_STATUS_VALUES:
        return "risky"
    if status_value in UNSAFE_STATUS_VALUES:
        return "unsafe"
    if status_value == EmailStatus.processing.value:
        return "processing"
    if status_value == EmailStatus.error.value:
        return "error"
    return "unsafe"
