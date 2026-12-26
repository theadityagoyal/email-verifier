"""Read public registration dates independently of mailbox verification."""
import re
from datetime import datetime, timezone
from functools import lru_cache
from time import monotonic

import httpx
import tldextract

_extract = tldextract.TLDExtract(cache_dir=None, suffix_list_urls=())
_bootstrap = "https://data.iana.org/rdap/dns.json"


def registered_domain(domain: str):
    try:
        name = domain.strip().rstrip(".").encode("idna").decode().lower()
    except UnicodeError:
        return None
    if len(name) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in name.split(".")
    ):
        return None
    return _extract(name).top_domain_under_public_suffix or None


def _read(url):
    response = httpx.get(url, timeout=3, follow_redirects=False)
    response.raise_for_status()
    return response.json()


@lru_cache(maxsize=2)
def _registries(day):
    return {
        suffix: url.rstrip("/")
        for suffixes, urls in _read(_bootstrap)["services"]
        for suffix in suffixes
        for url in urls if url.startswith("https://")
    }


@lru_cache(maxsize=4096)
def _registration(name, hour):
    base = _registries(hour // 24).get(name.rsplit(".", 1)[1])
    if not base:
        return None
    record = _read(f"{base}/domain/{name}")
    if record.get("ldhName", "").lower() != name:
        return None
    for event in record.get("events", []):
        if event.get("eventAction") == "registration":
            stamp = datetime.fromisoformat(event["eventDate"])
            if stamp.tzinfo:
                return stamp.astimezone(timezone.utc).date()
    return None


def domain_age(domain: str):
    name = registered_domain(domain)
    try:
        created = _registration(name, int(monotonic() // 3600)) if name else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        created = None
    today = datetime.now(timezone.utc).date()
    if created and created > today:
        created = None
    return {
        "registered_domain": name,
        "registered_on": created,
        "domain_age_days": (today - created).days if created else None,
    }
