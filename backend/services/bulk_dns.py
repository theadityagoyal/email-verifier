"""Share a domain lookup within one upload, including across worker event loops."""
import asyncio
from collections import OrderedDict
from concurrent.futures import Future
from datetime import datetime
from threading import Lock
from time import monotonic
from typing import NamedTuple

from models.tenant import current_org


class DnsRecords(NamedTuple):
    exists: bool | None
    mx: tuple[str, ...] | None
    spf: bool | None
    dmarc: bool | None
    checked_at: datetime


_guard = Lock()
_pending = {}
_answers = OrderedDict()
_MAX_DOMAINS = 2048
_TTL_SECONDS = 60


async def lookup(job_id, domain, fetch):
    key = (current_org.get(), job_id, domain)
    with _guard:
        cached = _answers.get(key)
        if cached and cached[0] > monotonic():
            _answers.move_to_end(key)
            return cached[1], True
        pending = _pending.get(key)
        owner = pending is None
        if owner:
            pending = _pending[key] = Future()

    if not owner:
        answer = await asyncio.shield(asyncio.wrap_future(pending))
        if answer is None:  # The previous worker was cancelled.
            return await lookup(job_id, domain, fetch)
        return answer, True

    try:
        answer = await fetch(domain)
        # Do not retain timeouts or incomplete records for subsequent checks.
        complete = answer.exists is False or (answer.spf is not None and answer.dmarc is not None)
        if answer.mx is not None and complete:
            with _guard:
                _answers[key] = (monotonic() + _TTL_SECONDS, answer)
                _answers.move_to_end(key)
                if len(_answers) > _MAX_DOMAINS:
                    _answers.popitem(last=False)
        pending.set_result(answer)
        return answer, False
    except asyncio.CancelledError:
        pending.set_result(None)
        raise
    except BaseException as exc:
        pending.set_exception(exc)
        raise
    finally:
        with _guard:
            _pending.pop(key, None)
