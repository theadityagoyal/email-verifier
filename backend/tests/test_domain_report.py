from services.domain_report import select_rows, summarize, overview, csv_rows
from api.v1.endpoints.dashboard import _verdict


def row(domain, safe, risky, unsafe, **extra):
    data = dict(domain=domain, safe_count=safe, risky_count=risky, unsafe_count=unsafe,
                disposable_count=0, catch_all_count=0, role_based_count=0, processing_count=0, error_count=0,
                mx_status="Unknown", stale=0, total_emails=safe+risky+unsafe)
    data.update(extra)
    return summarize(data, _verdict)


def match(rows, **kwargs):
    args = dict(search='', risk_filter='', mx_status='', flags='', min_emails=0,
                volume='', provider='', quality='', age='', sort_by='priority', sort_order='desc')
    return select_rows({r['domain']:r for r in rows}, **{**args, **kwargs})


def test_priority_and_small_sample():
    limited = row('test.io',0,0,2)
    watch = row('two.io',8,0,2)
    high = row('three.io',3,0,2)
    assert match([limited,watch,high]) == [high,watch,limited]
    assert high['unsafe_rate'] == 40 and high['risky_rate'] == 0
    assert limited['low_sample']


def test_filters_and_counts():
    stale = row('gmail.com',4,4,2,stale=2,catch_all_count=3)
    safe = row('test.io',11,0,0)
    rows = [safe,stale]
    assert match(rows, volume='1-10',quality='Risky',provider='Public',age='stale') == [stale]
    assert match(rows, volume='11-50',quality='Safe') == [safe]
    assert overview(rows)['high'] == [1,6]
    assert overview(rows)['old'] == [1,2]
    assert overview(rows)['catch'] == [1,3]


def test_unclassified_is_not_safe():
    pending = row('pending.io',0,0,0,total_emails=4)
    assert pending['risk_percent'] is None
    assert not match([pending],quality='Safe')
    assert 'pending.io' in ''.join(csv_rows([pending]))


def test_views_do_not_leak_between_snapshots(monkeypatch):
    from services import domain_report as report
    data = {"example.test": row("example.test", 8, 1, 1)}
    monkeypatch.setattr(report, "_snapshot", data)
    monkeypatch.setattr(report, "_view", None)
    args = ("", "", "", "", 0, "", "", "", "", "priority", "desc")
    first, totals = report.report_view(data, *args)
    assert report.report_view(data, *args)[0] is first
    assert report.report_view({}, *args)[0] == []
    assert report.report_view(data, "missing", *args[1:])[0] == []


def test_overview_uses_classified_rows_and_preserves_flags():
    from datetime import datetime
    from api.v1.endpoints.dashboard import _domain_overview
    now = datetime(2026, 12, 24)
    data = {
        "one": row("one", 7, 1, 2, first_seen=now, role_based_count=1, catch_all_count=1),
        "two": row("two", 0, 0, 0, total_emails=1, processing_count=1, first_seen=None),
    }
    stats = _domain_overview(data, now)
    assert (stats.total_emails, stats.flagged_domains, stats.new_domains_count) == (11, 1, 1)
    assert (stats.high_risk_domains, stats.average_risk_percent, stats.average_trust_score) == (1, 30, 70)


def test_legacy_order_and_trend():
    from api.v1.endpoints.dashboard import _legacy_item
    from datetime import datetime
    rows = {
        "a": row("a", 8, 2, 0, first_seen=None, recent_total=5, recent_bad=2, prev_total=5, prev_bad=1),
        "b": row("b", 0, 0, 0, first_seen=None, processing_count=1, total_emails=1),
    }
    args = ("", "", "", "", 0, "", "", "", "", "trend")
    assert select_rows(rows, *args, "asc", True)[0]["domain"] == "b"
    first = select_rows(rows, *args, "desc", True)[0]
    item = _legacy_item(first, True, datetime.now())
    assert (item["trend"], item["trend_delta_pct"], item["trust_score"]) == ("up", 20, 80)
    assert _legacy_item(first, False, datetime.now())["trend"] is None
    assert _legacy_item(rows["b"], True, datetime.now())["trust_score"] == 0


def test_domain_summary_reuses_three_windows():
    from api.v1.endpoints.dashboard import _compute_domain_summary
    data = {"one": row("one", 9, 1, 0, recent_total=10, recent_bad=1, prev_total=10,
                       prev_bad=4, previous_seen=11, prior_bad=4, prior_total=10)}
    result = _compute_domain_summary(data)
    assert result.improving_count == 1
    assert result.total_domains_trend_pct == 0
    assert result.avg_reputation == 90
