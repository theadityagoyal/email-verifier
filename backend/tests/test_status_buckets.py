from types import SimpleNamespace

from sqlalchemy import Boolean, Column, Integer, MetaData, String, Table, create_engine, insert, select

from models.models import EmailStatus
from utils.status_buckets import classify_email_bucket, email_bucket_case


def test_python_and_sql_bucket_rules_match():
    cases = [
        (EmailStatus.verified, False, False, False, "safe"),
        (EmailStatus.deliverable, False, True, False, "safe"),
        (EmailStatus.trusted, False, False, True, "risky"),
        (EmailStatus.probably_valid, True, False, False, "unsafe"),
        (EmailStatus.risky, False, False, False, "risky"),
        (EmailStatus.unconfirmed, False, False, False, "risky"),
        (EmailStatus.uncertain, False, False, False, "unknown"),
        (EmailStatus.invalid, False, False, False, "unsafe"),
        (EmailStatus.undeliverable, False, False, False, "unsafe"),
        (EmailStatus.processing, False, False, False, "processing"),
        (EmailStatus.error, False, False, False, "error"),
        (EmailStatus.processing, True, False, False, "processing"),
        (EmailStatus.error, True, True, True, "error"),
        ("unexpected_status", False, False, False, "unsafe"),
    ]

    metadata = MetaData()
    emails = Table(
        "emails",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("status", String, nullable=False),
        Column("disposable", Boolean, nullable=False),
        Column("role_based", Boolean, nullable=False),
        Column("catch_all", Boolean, nullable=False),
    )
    engine = create_engine("sqlite:///:memory:")
    metadata.create_all(engine)

    email_columns = SimpleNamespace(
        status=emails.c.status,
        disposable=emails.c.disposable,
        role_based=emails.c.role_based,
        catch_all=emails.c.catch_all,
    )
    with engine.begin() as connection:
        connection.execute(
            insert(emails),
            [
                {
                    "id": index,
                    "status": getattr(status, "value", status),
                    "disposable": disposable,
                    "role_based": role_based,
                    "catch_all": catch_all,
                }
                for index, (status, disposable, role_based, catch_all, _) in enumerate(cases, 1)
            ],
        )
        sql_buckets = connection.execute(
            select(email_bucket_case(email_columns)).select_from(emails).order_by(emails.c.id)
        ).scalars().all()

    expected_buckets = [expected for *_, expected in cases]
    python_buckets = [
        classify_email_bucket(status, disposable, role_based, catch_all)
        for status, disposable, role_based, catch_all, _ in cases
    ]
    assert sql_buckets == expected_buckets
    assert python_buckets == expected_buckets
    engine.dispose()
