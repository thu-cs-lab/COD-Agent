"""Turn activity reads every page of a busy PID's operations, not just the newest page."""
from agent_libos.api.tui.turn_evidence import TurnEvidence
from agent_libos.models import OperationRecord
from agent_libos.models.operations import OperationKind, OperationOutcome, OperationState
from agent_libos.storage.tui_history import Turn


def _at(seconds: float) -> str:
    return f"2026-12-03T10:00:{seconds:09.6f}+00:00"


def _op(op_id: str, kind: str, started: float, *, name: str = "", completed: float | None = None,
        pid: str = "p1") -> OperationRecord:
    done = completed is not None
    return OperationRecord(
        operation_id=op_id, root_operation_id=op_id, parent_operation_id=None, kind=OperationKind(kind),
        name=name, actor=pid, pid=pid, state=OperationState.TERMINAL if done else OperationState.RUNNING,
        outcome=OperationOutcome.SUCCEEDED if done else OperationOutcome.PENDING, started_at=_at(started),
        updated_at=_at(completed if done else started), completed_at=_at(completed) if done else None,
    )


class _Store:
    """The evidence store's operation listing: newest first, keyset cursor, optional start bound."""

    def __init__(self, operations: list[OperationRecord]) -> None:
        self.operations = {op.operation_id: op for op in operations}
        self.pages = 0

    def list_operations(self, *, pid=None, started_through=None, limit=None, cursor=None, **_unused):
        self.pages += 1
        rows = sorted((op for op in self.operations.values()
                       if (pid is None or op.pid == pid)
                       and (started_through is None or op.started_at <= started_through)),
                      key=lambda op: (op.started_at, op.operation_id), reverse=True)
        if cursor is not None:
            after = self.operations[cursor]
            rows = [op for op in rows if (op.started_at, op.operation_id) < (after.started_at, after.operation_id)]
        return rows if limit is None else rows[:limit]

    def get_operation(self, operation_id: str) -> OperationRecord | None:
        return self.operations.get(operation_id)


class _NoRequests:
    def list(self, **_unused):
        return []

    def get(self, _key):
        return None


def _evidence(store: _Store, limit: int) -> TurnEvidence:
    evidence = TurnEvidence.__new__(TurnEvidence)
    evidence._evidence = store
    evidence._limit = limit
    evidence._requests = _NoRequests()
    return evidence


def _busy_turn() -> tuple[Turn, _Store]:
    """Two model requests and two tool calls, each tool call followed by many runtime operations."""
    operations = [
        _op("before", "llm_request", 0.5, name="llm", completed=0.6),
        _op("l1", "llm_request", 1.0, name="llm", completed=1.5),
        _op("t1", "tool_call", 2.0, name="tool.run_shell_command", completed=2.9),
        *(_op(f"t1-sys{index}", "syscall", 2.1 + index / 100, name="shell.run", completed=2.8) for index in range(9)),
        _op("l2", "llm_request", 3.0, name="llm", completed=3.5),
        _op("t2", "tool_call", 4.0, name="tool.edit_text_file", completed=6.0),
        *(_op(f"t2-prim{index}", "primitive", 4.1 + index / 100, name="fs.write", completed=4.5) for index in range(9)),
        _op("l3", "llm_request", 5.0, name="llm"),
        _op("other", "tool_call", 4.2, name="tool.read_text_file", completed=4.3, pid="p2"),
    ]
    turn = Turn(id="turn-1", session_id="s1", profile_id="coding", kind="task", pid="p1", status="running",
                created_at=_at(1.0))
    return turn, _Store(operations)


def test_live_turn_counts_every_step_across_pages_and_stops_at_the_turn_start() -> None:
    turn, store = _busy_turn()
    evidence = _evidence(store, limit=4)
    # The newest page holds one of the turn's five steps; the rest are further back.
    newest = store.list_operations(pid="p1", limit=4)
    assert [op.kind.value in {"llm_request", "tool_call"} for op in newest] == [True, False, False, False]
    steps = evidence.operations(turn, "p1", {})
    assert [op.operation_id for op in steps] == ["l3", "t2", "l2", "t1"]
    store.pages = 0
    everything = _evidence(store, limit=50).operations(turn, "p1", {})
    assert [op.operation_id for op in everything] == ["l3", "t2", "l2", "t1", "l1"]
    # A short page or an operation from before the turn ends the scan.
    assert store.pages == 1


def test_frozen_turn_keeps_steps_from_older_pages_and_ignores_later_work() -> None:
    turn, store = _busy_turn()
    evidence = _evidence(store, limit=3)
    through = _at(5.5)
    refs = evidence.freeze(turn, ["p1", "p2"], through=through)
    operations = [ref for kind, ref in refs if kind == "operation"]
    coding = [ref for kind, ref in refs if kind == "coding_step"]
    # l3 was still running at the seal; t2 completed after it; l1 is past the step limit.
    assert operations == ["l3", "l2", "t1", "other"]
    assert coding == ["t1"]
    grouped: dict[str, list[str]] = {}
    for kind, ref in [*refs, ("sealed_at", through)]:
        grouped.setdefault(kind, []).append(ref)
    sealed = evidence.operations(turn, "p1", grouped)
    assert [op.operation_id for op in sealed] == ["l3", "l2", "t1"]
    # Another PID's operations never join this PID's steps.
    assert [op.operation_id for op in evidence.operations(turn, "p2", grouped)] == ["other"]


def test_operations_started_after_the_seal_are_not_frozen() -> None:
    turn, store = _busy_turn()
    store.operations["late"] = _op("late", "llm_request", 7.0, name="llm", completed=7.5)
    refs = _evidence(store, limit=10).freeze(turn, ["p1"], through=_at(6.5))
    assert ("operation", "late") not in refs
    assert [ref for kind, ref in refs if kind == "operation"] == ["l3", "t2", "l2", "t1", "l1"]
    assert [ref for kind, ref in refs if kind == "coding_step"] == ["t2", "t1"]
