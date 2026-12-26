from datetime import date, datetime, timezone

import httpx
import pytest

from services import domain_age as age


@pytest.fixture(autouse=True)
def clear_cache():
    age._registries.cache_clear()
    age._registration.cache_clear()
    yield
    age._registries.cache_clear()
    age._registration.cache_clear()


def test_registered_parent_and_age(monkeypatch):
    calls = []

    def read(url):
        calls.append(url)
        if url == age._bootstrap:
            return {"services": [[["in"], ["https://registry.test/"]]]}
        return {"ldhName": "EXAMPLE.CO.IN", "events": [
            {"eventAction": "last changed", "eventDate": "2025-10-01T00:00:00Z"},
            {"eventAction": "registration", "eventDate": "2020-02-29T23:30:00-01:00"},
        ]}

    monkeypatch.setattr(age, "_read", read)
    result = age.domain_age("Mail.Example.CO.IN.")
    assert result == {
        "registered_domain": "example.co.in",
        "registered_on": date(2020, 3, 1),
        "domain_age_days": (datetime.now(timezone.utc).date() - date(2020, 3, 1)).days,
    }
    assert age.domain_age("example.co.in") == result
    assert calls == [age._bootstrap, "https://registry.test/domain/example.co.in"]


@pytest.mark.parametrize("domain", ["co.uk", "localhost", "user@example.com", "a/b.com", "127.0.0.1"])
def test_invalid_domain(domain, monkeypatch):
    monkeypatch.setattr(age, "_read", lambda url: pytest.fail(url))
    assert age.domain_age(domain)["domain_age_days"] is None


def test_timeout(monkeypatch):
    def timeout(url):
        raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr(age, "_read", timeout)
    assert age.domain_age("example.com")["registered_on"] is None
