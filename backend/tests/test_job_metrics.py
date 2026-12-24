from types import SimpleNamespace
import pytest
from models.models import EmailStatus
from utils.job_metrics import cache_hit_rate, progress_percent, check_reuse


@pytest.mark.parametrize("dns,smtp,reused_dns,reused_smtp,status,expected", [
    (True, True, True, True, EmailStatus.verified, (1,1,1)),
    (True, True, True, False, EmailStatus.risky, (0,1,0)),
    (True, False, True, False, EmailStatus.invalid, (1,1,0)),
    (False, False, False, False, EmailStatus.invalid, (0,0,0)),
    (True, True, True, True, EmailStatus.error, (0,1,1)),
    (True, True, False, False, EmailStatus.verified, (0,0,0)),
])
def test_reuse(dns,smtp,reused_dns,reused_smtp,status,expected):
    result = SimpleNamespace(record_existed=True, status=status, dns_check_applicable=dns,
        smtp_check_applicable=smtp, dns_reused=reused_dns, smtp_reused=reused_smtp)
    assert check_reuse(result) == expected


def test_progress_and_reuse_have_different_denominators():
    assert progress_percent(8,100) == 8
    assert cache_hit_rate(6,8) == 75
    assert cache_hit_rate(1,16) == 6.3
    assert progress_percent(999,1000) == 99
    assert cache_hit_rate(0,0) == progress_percent(0,0) == 0
