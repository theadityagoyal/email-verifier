"""
DNS validation utilities for email verification.
Provides synchronous and asynchronous DNS lookup functions for domain validation,
MX records, SPF records, and DMARC records.
"""

import asyncio
import dns.resolver
import dns.exception
from typing import Optional
from utils.config import settings
from utils.logging import get_logger

logger = get_logger(__name__)

# DNS configuration from settings with fallback defaults
DNS_SERVERS: list[str] = getattr(settings, 'DNS_SERVERS', [
    "8.8.8.8",        # Google Primary
    "1.1.1.1",        # Cloudflare Primary
    "8.8.4.4",        # Google Secondary
    "1.0.0.1",        # Cloudflare Secondary
])
DNS_TIMEOUT: float = getattr(settings, 'DNS_TIMEOUT', 1.5)
# Used only when the fast lookup times out on every server/record type —
# gives DNS one more, more patient, chance before we fall back to "unknown".
DNS_RETRY_TIMEOUT: float = DNS_TIMEOUT * 3


def _make_resolver(timeout: float = DNS_TIMEOUT) -> dns.resolver.Resolver:
    """
    Create a DNS resolver configured with our DNS servers and timeout settings.

    Args:
        timeout: DNS query timeout in seconds (defaults to DNS_TIMEOUT from settings)

    Returns:
        Configured dns.resolver.Resolver instance
    """
    r = dns.resolver.Resolver()
    r.nameservers = DNS_SERVERS
    r.timeout = timeout
    r.lifetime = timeout * 2
    return r

# Global resolver instances
_resolver = _make_resolver()
_retry_resolver = _make_resolver(timeout=DNS_RETRY_TIMEOUT)


class LookupUnavailable(TimeoutError):
    """No definitive DNS answer. Never treat this as a negative record."""


def check_domain_exists(domain: str) -> bool:
    """
    Check if a domain exists by querying for A or MX records.

    Args:
        domain: Domain name to check (will be lowercased and stripped)

    Returns:
        bool: True if domain has A or MX records, False otherwise

    Note:
        Returns False immediately for NXDOMAIN (domain definitively doesn't exist).
        On a network-level timeout across all record types/servers, we retry once
        with a more patient resolver. Raise LookupUnavailable if still inconclusive.
    """
    domain = domain.lower().strip()
    if not domain or "." not in domain:
        logger.debug("dns_invalid_domain", domain=domain)
        return False

    saw_timeout = False

    for rtype in ("A", "MX"):
        try:
            _resolver.resolve(domain, rtype)
            logger.debug("dns_domain_found", domain=domain, record_type=rtype)
            return True
        except dns.resolver.NXDOMAIN:
            logger.debug("dns_domain_not_found", domain=domain)
            return False
        except (dns.exception.Timeout, dns.resolver.NoNameservers):
            saw_timeout = True
            continue
        except dns.resolver.NoAnswer as exc:
            logger.debug("dns_query_failed", domain=domain, record_type=rtype, error=str(exc))
            continue

    if saw_timeout:
        for rtype in ("A", "MX"):
            try:
                _retry_resolver.resolve(domain, rtype)
                logger.debug("dns_domain_found_on_retry", domain=domain, record_type=rtype)
                return True
            except dns.resolver.NXDOMAIN:
                logger.debug("dns_domain_not_found_on_retry", domain=domain)
                return False
            except Exception as exc:
                logger.debug("dns_retry_query_failed", domain=domain, record_type=rtype, error=str(exc))
                continue

        raise LookupUnavailable("Domain lookup inconclusive")

    logger.debug("dns_no_records_found", domain=domain)
    return False


def get_mx_records(domain: str) -> list[str]:
    """
    Get MX records for a domain, sorted by priority.

    Args:
        domain: Domain name to query (will be lowercased and stripped)

    Returns:
        list[str]: List of MX hostnames sorted by priority (lowest first).
                  Falls back to [domain] if A record exists but no MX records.
                  Returns empty list if domain doesn't exist / has no records.
    """
    domain = domain.lower().strip()
    if not domain or "." not in domain:
        logger.debug("dns_invalid_domain_for_mx", domain=domain)
        return []

    mx_timed_out = False

    try:
        answers = _resolver.resolve(domain, "MX")
        records = sorted(answers, key=lambda r: r.preference)
        if any(str(r.exchange) == "." for r in records):
            return []  # Explicit null MX forbids address-record fallback.
        mx_list = [str(r.exchange).rstrip(".") for r in records]
        mx_list = [mx for mx in mx_list if mx and "." in mx]
        if mx_list:
            logger.debug("dns_mx_records_found", domain=domain, count=len(mx_list))
            return mx_list
    except dns.resolver.NXDOMAIN:
        logger.debug("dns_domain_not_found_for_mx", domain=domain)
        return []
    except dns.exception.Timeout:
        mx_timed_out = True
    except dns.resolver.NoAnswer:
        pass
    except dns.exception.DNSException as exc:
        raise LookupUnavailable("MX lookup unavailable") from exc

    if mx_timed_out:
        try:
            answers = _retry_resolver.resolve(domain, "MX")
            records = sorted(answers, key=lambda r: r.preference)
            if any(str(r.exchange) == "." for r in records):
                return []
            mx_list = [str(r.exchange).rstrip(".") for r in records]
            mx_list = [mx for mx in mx_list if mx and "." in mx]
            if mx_list:
                logger.debug("dns_mx_records_found_on_retry", domain=domain, count=len(mx_list))
                return mx_list
        except dns.resolver.NXDOMAIN:
            return []
        except dns.resolver.NoAnswer:
            pass
        except Exception as exc:
            raise LookupUnavailable("MX lookup unavailable") from exc

    # Fallback to A record if no MX records found
    try:
        _resolver.resolve(domain, "A")
        logger.debug("dns_mx_fallback_to_a", domain=domain)
        return [domain]
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        pass
    except dns.exception.DNSException as exc:
        raise LookupUnavailable("Address lookup unavailable") from exc

    logger.debug("dns_no_mx_or_a_records", domain=domain)
    return []


def get_spf_record(domain: str) -> Optional[str]:
    """
    Get SPF record for a domain.

    Args:
        domain: Domain name to query (will be lowercased and stripped)

    Returns:
        str | None: SPF record string if found, None otherwise
    """
    try:
        answers = _resolver.resolve(domain, "TXT")
        for record in answers:
            txt = b''.join(record.strings).decode('utf-8', errors='replace').strip()
            if txt.lower().split()[:1] == ['v=spf1']:
                logger.debug("dns_spf_record_found", domain=domain)
                return txt
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return None

    logger.debug("dns_no_spf_record", domain=domain)
    return None


def get_dmarc_record(domain: str) -> Optional[str]:
    """
    Get DMARC record for a domain.

    Args:
        domain: Domain name to query (will be lowercased and stripped)

    Returns:
        str | None: DMARC record string if found, None otherwise
    """
    try:
        answers = _resolver.resolve(f"_dmarc.{domain}", "TXT")
        for record in answers:
            txt = b''.join(record.strings).decode('utf-8', errors='replace').strip()
            if txt.split(';', 1)[0].strip().lower() == 'v=dmarc1':
                logger.debug("dns_dmarc_record_found", domain=domain)
                return txt
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return None

    logger.debug("dns_no_dmarc_record", domain=domain)
    return None


async def async_check_domain_exists(domain: str) -> bool:
    """
    Asynchronously check if a domain exists by querying for A or MX records.

    Args:
        domain: Domain name to check

    Returns:
        bool: True if domain has A or MX records, False otherwise
    """
    return await asyncio.to_thread(check_domain_exists, domain)


async def async_get_mx_records(domain: str) -> list[str]:
    """
    Asynchronously get MX records for a domain.

    Args:
        domain: Domain name to query

    Returns:
        list[str]: List of MX hostnames sorted by priority
    """
    return await asyncio.to_thread(get_mx_records, domain)


async def async_get_spf_record(domain: str) -> Optional[str]:
    """
    Asynchronously get SPF record for a domain.

    Args:
        domain: Domain name to query

    Returns:
        str | None: SPF record string if found, None otherwise
    """
    return await asyncio.to_thread(get_spf_record, domain)


async def async_get_dmarc_record(domain: str) -> Optional[str]:
    """
    Asynchronously get DMARC record for a domain.

    Args:
        domain: Domain name to query

    Returns:
        str | None: DMARC record string if found, None otherwise
    """
    return await asyncio.to_thread(get_dmarc_record, domain)


async def optional_record(lookup, domain):
    try:
        return (await lookup(domain)) is not None
    except (dns.exception.DNSException, LookupUnavailable, OSError, TimeoutError) as exc:
        logger.warning("optional_dns_unavailable", record=getattr(lookup, "__name__", "TXT"), error=type(exc).__name__)
        return None
