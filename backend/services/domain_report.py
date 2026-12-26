"""Bounded workspace domain snapshots, shared by filters and CSV."""
import asyncio
import csv
from collections import OrderedDict
from dataclasses import dataclass, field
from io import StringIO
from threading import Lock
from time import monotonic
from weakref import WeakValueDictionary

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from models.tenant import current_org
from models.models import Domain, Email
from validators.score_calculator import TRUSTED_DOMAINS

_guard = Lock()
_refresh = WeakValueDictionary()
_snapshots = OrderedDict()
_MAX_SNAPSHOTS = 8


@dataclass
class Snapshot:
    data: dict = field(default_factory=dict)
    dirty: set = field(default_factory=set)
    expires: float = 0
    view: tuple | None = None


@event.listens_for(Session, "before_flush")
def collect(session, *_):
    for obj in session.new | session.deleted | session.dirty:
        if isinstance(obj, (Domain, Email)):
            changes = session.info.setdefault("changed_domains", set())
            changes.add(obj.domain)
            changes.update(inspect(obj).attrs.domain.history.deleted)


@event.listens_for(Session, "do_orm_execute")
def collect_bulk(state):
    if state.is_update or state.is_delete or state.is_insert:
        table = getattr(state.statement, "table", None)
        if getattr(table, "name", None) in {"emails", "domains"}:
            state.session.info.setdefault("changed_domains", set()).add(None)


@event.listens_for(Session, "after_commit")
def committed(session):
    changes = session.info.pop("changed_domains", None)
    if changes:
        with _guard:
            entry = _snapshots.get(session.info.get("organization_id", current_org.get()))
            if entry is None:
                return  # A cache miss will fetch all domains.
            if len(entry.dirty) + len(changes) > 500:
                entry.dirty = {None}
            else:
                entry.dirty.update(changes)


async def snapshot(fetch):
    org = current_org.get()
    # Coalesce concurrent loads for the same organization only. Locks are
    # released from the registry once the last reader finishes.
    async with _refresh.setdefault(org, asyncio.Lock()):
        with _guard:
            entry = _snapshots.setdefault(org, Snapshot())
            _snapshots.move_to_end(org)
            if len(_snapshots) > _MAX_SNAPSHOTS:
                _snapshots.popitem(last=False)
            changed, entry.dirty = entry.dirty, set()
        # Reconcile writes from other workers and rolling age thresholds.
        full = monotonic() >= entry.expires or None in changed
        if not full and not changed:
            return entry.data
        try:
            fresh = await fetch(None if full else changed)
            updated = {} if full else entry.data.copy()
            for name in changed:
                if name:
                    updated.pop(name.lower(), None)
            updated.update(fresh)
            with _guard:
                entry.data = updated
                entry.view = None
                if full:
                    entry.expires = monotonic() + 300
            return updated
        except BaseException:
            entry.expires = 0
            raise


def summarize(record, verdict):
    r = dict(record)
    recent, previous = r.pop("recent_total", 0), r.pop("prev_total", 0)
    bad, old_bad = r.pop("recent_bad", 0), r.pop("prev_bad", 0)
    r["_windows"] = ((bad, recent), (old_bad, previous), (r.pop("prior_bad", 0), r.pop("prior_total", 0)))
    r["_previous_seen"] = bool(r.pop("previous_seen", 0))
    r["trend"] = (bad * previous - old_bad * recent) * 100 / (recent * previous) if recent and previous else None
    for k, v in r.items():
        if k.endswith('_count') or k in ('recent', 'stale', 'total_emails'):
            r[k] = int(v or 0)
    n = r['classified'] = r['safe_count'] + r['unsafe_count'] + r['risky_count']
    bad = r['unsafe_count'] + r['risky_count']
    risk = bad * 100 / n if n else None
    r['verdict'] = verdict(n, risk or 0)
    r['low_sample'] = r['verdict'] == 'Low Sample'
    r['risk_percent'] = risk
    r['unsafe_rate'] = r['unsafe_count'] * 100 / n if n else None
    r['risky_rate'] = r['risky_count'] * 100 / n if n else None
    r['provider'] = ('Disposable' if r['disposable_count'] else
                     'Public' if r['domain'].lower() in TRUSTED_DOMAINS else 'Custom')
    return r


def overview(rows):
    totals = {key: [0, 0] for key in ('all', 'high', 'missing', 'temporary', 'catch', 'old')}
    for r in rows:
        for key, count in (
            ('all', r['total_emails']),
            ('high', r['unsafe_count'] + r['risky_count'] if r['verdict'] == 'High Risk' else 0),
            ('missing', r['total_emails'] if r['mx_status'] == 'No MX' else 0),
            ('temporary', r['disposable_count']),
            ('catch', r['catch_all_count']),
            ('old', r['stale']),
        ):
            if count:
                totals[key][0] += 1
                totals[key][1] += count
    return totals


def select_rows(data, search, risk_filter, mx_status, flags, min_emails, volume,
                provider, quality, age, sort_by, sort_order, legacy=False):
    search = search.strip().lower()
    flag = {'Disposable':'disposable_count', 'Catch All':'catch_all_count',
            'Role Based':'role_based_count'}.get(flags)
    low, high = {'1-10':(1,10), '11-50':(11,50), '51-100':(51,100),
                 '101+':(101,None)}.get(volume, (0,None))
    rows = []
    for r in data.values():
        if search and search not in r['domain'].lower():
            continue
        if risk_filter and risk_filter != r['verdict'] or mx_status and mx_status != r['mx_status']:
            continue
        if provider and provider != r['provider'] or flag and not r[flag]:
            continue
        if r['total_emails'] < max(low, min_emails) or high and r['total_emails'] > high:
            continue
        if quality == 'Safe' and r['safe_count'] != r['total_emails']:
            continue
        if quality in ('Risky','Unsafe') and not r[quality.lower()+'_count']:
            continue
        if age and not r[age]:
            continue
        rows.append(r)
    rows.sort(key=lambda r:r['domain'])
    field = sort_by + '_count' if sort_by in ('safe','risky','unsafe') else sort_by
    if field == 'priority':
        # Break ties by unsafe share only when the sample supports comparison.
        key = lambda r: (r['unsafe_count'], not r['low_sample'],
                         r['unsafe_rate'] if not r['low_sample'] else 0, r['classified'], r['risky_count'])
    else:
        key = lambda r: r[field]
    if legacy:
        # MySQL sorts NULL first in ascending order. Unclassified risk used zero.
        if field == "risk_percent":
            key = lambda r: r[field] or 0
        rows.sort(key=lambda r: (key(r) is not None, key(r)), reverse=sort_order == "desc")
        return rows
    known = [r for r in rows if key(r) is not None]
    known.sort(key=key, reverse=sort_order == 'desc')
    return known + [r for r in rows if key(r) is None]


# A full snapshot is immutable. Keep only the latest snapshot's overview and
# last sort so adjacent pages don't scan and sort the entire dataset again.
def report_view(data, *filters):
    with _guard:
        entry = _snapshots.get(current_org.get())
        cached = entry.view if entry and entry.data is data else None
    if cached and cached[1] == filters:
        return cached[2], cached[3]
    summary = cached[3] if cached else overview(data.values())
    rows = select_rows(data, *filters)
    with _guard:
        if entry and entry.data is data:
            entry.view = (data, filters, rows, summary)
    return rows, summary


def csv_rows(rows, fields=None):
    fields = fields or ['domain','provider','verdict','total_emails','safe_count','risky_count','unsafe_count','unknown_count',
              'processing_count','error_count','risk_percent','risky_rate','unsafe_rate','mx_status',
              'disposable_count','role_based_count','catch_all_count','stale','first_seen','last_verified']
    output = StringIO()
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction='ignore')
    writer.writeheader()
    for row in rows:
        name = row['domain']
        writer.writerow({**row, 'domain': "'" + name if name.lstrip().startswith(('=', '+', '-', '@')) else name})
        if output.tell() >= 65536:
            yield output.getvalue()
            output.seek(0)
            output.truncate()
    yield output.getvalue()
