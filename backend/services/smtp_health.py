"""Read-only, cached DNS checks of the configured verifier identity."""
from threading import Lock
from time import monotonic
from ipaddress import ip_address

import dns.resolver
import dns.reversename

from utils.config import settings

_lock = Lock()
_cached = None


def inspect_identity(resolve):
    host = settings.SMTP_HELO_DOMAIN.lower().rstrip(".")
    sender = settings.SMTP_SENDER_EMAIL.rpartition("@")[2].lower().rstrip(".")
    summary = {"forward": "unknown", "reverse": "unknown", "sender_spf": "unknown"}
    try:
        ips = [ip_address(str(r)) for r in resolve(host + ".", "A")]
        public = [ip for ip in ips if ip.is_global and not ip.is_multicast]
        summary["forward"] = "public" if public else "missing"
        if len(public) == 1:
            ptr = resolve(dns.reversename.from_address(str(public[0])), "PTR")
            summary["reverse"] = "matched" if any(
                str(r).lower().rstrip(".") == host for r in ptr) else "mismatch"
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        summary["forward" if summary["forward"] == "unknown" else "reverse"] = "missing"
    except (dns.exception.DNSException, ValueError):
        pass
    try:
        answers = resolve(sender + ".", "TXT")
        texts = [b"".join(r.strings).decode("ascii", "replace").lower() for r in answers]
        spf = [t for t in texts if t.split()[:1] == ["v=spf1"]]
        summary["sender_spf"] = "one record" if len(spf) == 1 else ("multiple" if spf else "missing")
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        summary["sender_spf"] = "missing"
    except (dns.exception.DNSException, ValueError):
        pass
    return summary


def identity_health():
    global _cached
    with _lock:
        if not _cached or monotonic() >= _cached[0]:
            resolver = dns.resolver.Resolver()
            resolver.lifetime = 2
            _cached = (monotonic() + 300, inspect_identity(resolver.resolve))
        return _cached[1]
