from __future__ import annotations

from types import SimpleNamespace

from agent_libos.api.tui.controller import _UsageFold, _call_tokens
from agent_libos.models import ProcessStatus


def test_normalized_cache_read_tokens_are_reported_as_cached() -> None:
    usage = {"prompt_tokens": 15544, "completion_tokens": 326, "total_tokens": 15870, "cache_read_tokens": 11776,
             "reasoning_tokens": 207}

    assert _call_tokens(usage) == {
        "prompt_tokens": 15544, "completion_tokens": 326, "total_tokens": 15870, "cached_tokens": 11776,
    }


def test_raw_provider_cache_spellings_are_accepted() -> None:
    assert _call_tokens({"prompt_tokens": 10, "completion_tokens": 2, "prompt_cache_hit_tokens": 6})["cached_tokens"] == 6
    assert _call_tokens({"input_tokens": 10, "output_tokens": 2,
                         "input_tokens_details": {"cached_tokens": 4}}) == {
        "prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12, "cached_tokens": 4,
    }


def test_missing_cache_fields_count_as_zero() -> None:
    assert _call_tokens({"prompt_tokens": 3, "completion_tokens": 1})["cached_tokens"] == 0
    assert _call_tokens({})["total_tokens"] == 0


class _Calls:
    """``query_llm_calls`` for one PID over a mutable table: newest first, keyset cursor."""

    def __init__(self) -> None:
        self.rows: list[SimpleNamespace] = []
        self.decoded = 0

    def add(self, call_id: str, at: float, usage: dict | None = None, status: str = "ok") -> None:
        self.rows.append(SimpleNamespace(call_id=call_id, created_at=_at(at), usage=usage or {}, status=status,
                                         error=None))

    def __call__(self, *, before: tuple[str, str] | None, limit: int) -> dict:
        rows = sorted(self.rows, key=lambda row: (row.created_at, row.call_id), reverse=True)
        if before is not None:
            rows = [row for row in rows if (row.created_at, row.call_id) < before]
        page = rows[:limit]
        self.decoded += len(page)
        more = len(rows) > limit and page
        return {"records": tuple(page), "next_cursor": (page[-1].created_at, page[-1].call_id) if more else None}


def _at(seconds: float) -> str:
    return f"2026-12-03T10:00:{seconds:09.6f}+00:00"


def _process(status: ProcessStatus, revision: int, generation: int) -> SimpleNamespace:
    return SimpleNamespace(status=status, revision=revision, execution_generation=generation)


_USAGE = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
_WAITING = ProcessStatus.WAITING_EVENT


def test_usage_fold_counts_each_call_once_even_when_it_is_recorded_late() -> None:
    calls = _Calls()
    calls.add("c1", 1, _USAGE)
    calls.add("c2", 2, _USAGE)
    fold = _UsageFold(first_read_limit=1000)
    assert fold.update(_process(_WAITING, 5, 1), _at(3), calls)["calls"] == 2
    # Idle and unchanged: nothing is read again.
    calls.decoded = 0
    assert fold.update(_process(_WAITING, 5, 1), _at(4), calls)["calls"] == 2
    assert calls.decoded == 0
    # A quantum records a marker first; the call it ran, stamped with its start time, lands below it.
    calls.add("marker", 6)
    assert fold.update(_process(ProcessStatus.RUNNING, 7, 2), _at(7), calls)["calls"] == 2
    calls.add("c3", 5, _USAGE)
    assert fold.update(_process(ProcessStatus.RUNNING, 8, 2), _at(8), calls)["calls"] == 3
    assert fold.update(_process(_WAITING, 9, 2), _at(9), calls) == {
        "calls": 3, "prompt_tokens": 30, "completion_tokens": 6, "total_tokens": 36, "cached_tokens": 0,
    }
    # Failed calls carry no reported usage.
    calls.add("c4", 10, _USAGE, status="error")
    assert fold.update(_process(_WAITING, 11, 3), _at(11), calls)["calls"] == 3


def test_usage_fold_first_read_is_bounded_like_a_listing() -> None:
    calls = _Calls()
    for index in range(5):
        calls.add(f"c{index}", index + 1, _USAGE)
    fold = _UsageFold(first_read_limit=3)
    assert fold.update(_process(_WAITING, 1, 1), _at(9), calls)["calls"] == 3
    calls.add("c5", 10, _USAGE)
    assert fold.update(_process(_WAITING, 2, 2), _at(11), calls)["calls"] == 4
