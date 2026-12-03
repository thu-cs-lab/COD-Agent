"""Coordinate local TUI sessions with scoped, independently terminal Agent processes."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from functools import partial
from hashlib import sha256
from itertools import islice
import json
from collections import defaultdict
import logging
import os
import re
import threading
import time
from typing import TYPE_CHECKING, Any

from agent_libos.api.interactive_coding import (
    MODEL_RETRY_NOTICE, can_retry_model, cancel_coding_tree, coding_process_tree, retry_model,
)
from agent_libos.llm.interactive import InteractiveModelCalls, budget_stopped, budget_summary, interactive_coding, waiting_for_input
from agent_libos.config.defaults import TUI_THEME_PATTERN, is_coding_image
from agent_libos.models import (
    DataFlowContext, DataFlowOutcome, DataSink, ProcessMessage, ProcessMessageKind,
    ProcessMessageStatus, ProcessStatus,
)
from agent_libos.models.exceptions import CapabilityDenied, HumanApprovalRequired, LibOSError, NotFound, ProcessError
from agent_libos.models.human import is_committed_output
from agent_libos.utils.ids import new_id, utc_now
from .errors import SubmissionNotStarted, WorkbenchInputError
from .history import Command, History, HistoryPage, Turn
from .operations import ProjectOperations
from .presentation import TuiPresentation, request_prompt
from .product import DEFAULT_PRODUCT, TurnFinished, TurnInput, WorkbenchProduct
from .tool_feedback import ToolFeedback
from .turn_evidence import TurnEvidence
from .turn_context import add_attachments, add_history, user_flow
from .workspace import Attachment, FileChoices, Snapshot, capture_snapshot, resolve_mentions, search_files, workspace_diff

if TYPE_CHECKING:
    from agent_libos import Runtime

_LOG = logging.getLogger(__name__)
_TERMINAL = {ProcessStatus.EXITED, ProcessStatus.FAILED, ProcessStatus.KILLED}
_FAILED_CALL_STATUSES = {"failed", "error", "cancelled", "timeout"}
_STOP_REASONS = {
    "turn_llm_budget": "Stopped: this turn reached its model-call limit · send a new message to continue",
    "turn_tool_budget": "Stopped: this turn reached its tool-call limit · send a new message to continue",
    "input_unavailable": "Stopped: this question was not kept after the restart · send it again",
    "image_updated": "Stopped: the assistant was updated · your next message starts a new conversation",
}
# Why the workbench closes a turn it must not continue (the process status message).
_CLOSED = {
    "input_unavailable": "Unretained turn input was released when the Runtime reopened",
    "image_updated": "The workbench product's coding image was updated",
}
_PATCH_PATH = re.compile(r"^\+\+\+ b/(.+)$", re.MULTILINE)
_UNAVAILABLE = {"unknown", "unavailable", "not_started"}
_AWAITING = "awaiting_input"
_FINISHED = {s.value for s in _TERMINAL} | _UNAVAILABLE | {_AWAITING}


def _call_tokens(usage: dict[str, Any]) -> dict[str, int]:
    """Token counts of one provider usage record (Chat and Responses field names).

    Stored call usage is normalized: cache hits are ``cache_read_tokens``.
    Raw provider spellings are accepted too.
    """
    prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    completion = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    cached = next((usage[key] for key in ("cache_read_tokens", "cached_tokens", "prompt_cache_hit_tokens")
                   if isinstance(usage.get(key), int)), None)
    if cached is None and isinstance(details, dict):
        cached = details.get("cached_tokens")
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": int(usage.get("total_tokens") or prompt + completion), "cached_tokens": int(cached or 0)}


def _fingerprint(*fields: str) -> str:
    return sha256(json.dumps(fields, ensure_ascii=True).encode("ascii")).hexdigest()


class _UsageFold:
    """Provider-reported usage of one PID's model calls, folded in as calls are recorded.

    A call is recorded when it completes but stamped with its start time, so its
    record can land below newer ones.  Calls run only inside a scheduler
    quantum: a record that arrives later cannot be stamped before the last time
    the process was seen outside the quantum it is running now.
    """

    def __init__(self, first_read_limit: int) -> None:
        self.totals = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cached_tokens": 0}
        self._first_read_limit = first_read_limit
        self._floor = ""  # Every call stamped before it is counted.
        self._recent: dict[str, str] = {}  # Counted calls stamped at or after the floor.
        self._seen: tuple[str, int, int, bool] | None = None  # time, revision, execution generation, running

    def update(self, process: Any, observed_at: str, query: Callable[..., Mapping[str, Any]]) -> dict[str, int]:
        """Fold in the calls recorded since the last update; ``observed_at`` precedes the process read."""
        running = process.status == ProcessStatus.RUNNING
        seen = self._seen
        if seen is not None and not (running or seen[3]) and seen[1] == process.revision:
            return dict(self.totals)  # Idle throughout: no quantum ran, so no call was recorded.
        for record in self._new_records(query):
            self._recent[record.call_id] = record.created_at
            usage = record.usage if isinstance(record.usage, dict) else {}
            if record.error or record.status in _FAILED_CALL_STATUSES or not usage:
                continue
            self.totals["calls"] += 1
            for key, value in _call_tokens(usage).items():
                self.totals[key] += value
        if not running:
            self._floor = max(self._floor, observed_at)
        elif seen is not None and (not seen[3] or seen[2] != process.execution_generation):
            self._floor = max(self._floor, seen[0])  # The running quantum started after the last observation.
        self._recent = {key: at for key, at in self._recent.items() if at >= self._floor}
        self._seen = (observed_at, process.revision, process.execution_generation, running)
        return dict(self.totals)

    def _new_records(self, query: Callable[..., Mapping[str, Any]]) -> list[Any]:
        fresh: list[Any] = []
        cursor, limit, read = None, 1, 0
        while True:
            page = query(before=cursor, limit=limit)
            for record in page["records"]:
                if record.created_at < self._floor:
                    return fresh
                read += 1
                if record.call_id not in self._recent:
                    fresh.append(record)
                if not self._floor and read >= self._first_read_limit:
                    self._floor = record.created_at  # Like a bounded listing, count the newest calls only.
                    return fresh
            cursor = page.get("next_cursor")
            if cursor is None:
                return fresh
            limit = min(limit * 2, 128)


class Workbench:
    """Synchronous interface for UI workers; only admitted turns own model execution."""

    def __init__(self, runtime: Runtime, history: History, *, product: WorkbenchProduct | None = None) -> None:
        self.config = runtime.config
        self.product = product or DEFAULT_PRODUCT
        self._runtime = runtime
        self._list_llm_calls = runtime.store.list_llm_calls
        self._query_llm_calls = runtime.store.query_llm_calls
        self._get_object = runtime.uow.objects.get_object
        self._processes = runtime.process
        self._messages = runtime.messages
        self._human = runtime.human
        self._manifests = runtime.authority_manifests
        self._profiles = runtime.llms
        self._advance = partial(runtime.scheduler.run_until_idle, runtime.arun_process_once)
        self._human_run = runtime.human_run_context
        self._scope = partial(coding_process_tree, runtime.uow.processes.list_child_processes)
        self._ancestors = runtime.uow.processes.get_processes_with_ancestors
        self._runnable = runtime.scheduler.runnable_pids
        self._can_retry_model = partial(can_retry_model, runtime)
        self._retry_model = partial(retry_model, runtime)
        self._evidence = TurnEvidence(runtime, history)
        self._patch_process = runtime.uow.processes.patch_process
        self._replay_head = runtime.uow.processes.get_llm_replay_head
        self._transaction = runtime.uow.transaction
        self._memory_lock = runtime.memory.ownership_locked
        self._audit = runtime.audit
        self._classify = runtime.data_flow.classify_egress_snapshot
        self._require_cap = runtime.capability.require
        self._attach = partial(add_attachments, runtime)
        self._carry_history = partial(add_history, runtime)
        self._resolve_files = partial(resolve_mentions, runtime)
        self._snapshot_workspace = partial(capture_snapshot, runtime)
        self._find_files = partial(search_files, runtime)
        self._git_diff = partial(workspace_diff, runtime)
        self.history = history
        self.presentation = TuiPresentation(runtime)
        self.operations = ProjectOperations(runtime, history, self.presentation, product=self.product)
        self._guard = threading.RLock()
        self._page_cursors: dict[str, list[tuple[str, str] | None]] = {}
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tui-turn")
        self._closing = False
        self._scheduled: dict[str, InteractiveModelCalls] = {}
        self._wake_requested: set[str] = set()
        self._baseline: dict[str, Snapshot | None] = {}
        self._volatile_inputs: dict[str, ProcessMessage] = {}
        self._connected_at = utc_now()
        self._shown_inputs: set[str] = set()
        self._live_turns: set[str] = set()
        self._notes: dict[str, str] = {}
        self._cards: dict[str, dict[str, Any]] = {}
        self._display_session: dict[str, str] = {}
        self._detail_releases: dict[str, str] = {}
        # Per-turn model/tool use is measured against the shared process
        # counters at the turn's first quantum; follow-up turns reuse a PID.
        self._turn_start_usage: dict[str, tuple[int, int]] = {}
        self._auto_retries: dict[str, int] = {}
        # Wakes a turn worker sleeping through an automatic-retry backoff.
        self._retry_wakeups: dict[str, threading.Event] = {}
        # Status-bar usage per PID, read outside the workbench lock.
        self._usage_lock = threading.Lock()
        self._usage_folds: dict[str, _UsageFold] = {}
        self._feedback = ToolFeedback(runtime, history, self._snapshot_tool_display,
                                      turn_for=self._feedback_turn, turn_end=self._evidence.turn_end)
        resumable = self._reconcile()
        self._session = history.active_session() or history.new_session(runtime.config.llm.default_profile_id)

        if self.operations.trusted:
            self._product_call(self.product.trusted, runtime)
            for turn_id in resumable:
                self._schedule(turn_id)

    def _product_call(self, hook, *args: Any) -> Any:
        """Run a Host product hook; a product defect must not break the workbench."""
        try:
            return hook(*args)
        except Exception:
            _LOG.exception("workbench product hook %s failed", getattr(hook, "__name__", hook))
            return None

    def _turn_binding(self, pid: str) -> tuple[str, str] | None:
        manifest = self._manifests.get_for_process(pid)
        if (manifest is not None and self.operations.owns_turn(manifest)
                and (is_coding_image(manifest.image_id, self.config.runtime.coding_image_id)
                     or self._earlier_image(manifest.image_id))):
            return manifest.metadata.get("tui_session"), manifest.metadata.get("tui_turn")
        return None

    def _earlier_image(self, image_id: str) -> bool:
        """An earlier version of the product's coding image: readable, never continued."""
        return (not is_coding_image(image_id, self.config.runtime.coding_image_id)
                and self._product_call(self.product.owns_image, image_id) is True)

    def _owns_turn(self, turn: Turn, pid: str) -> bool:
        binding = self._turn_binding(pid)
        if turn.kind == "restart":
            return binding == (turn.session_id, turn.id)
        return bool(binding and binding[0] == turn.session_id and (
            binding[1] == turn.id or ("launch_turn", binding[1]) in self.history.refs(turn.id)
        ))

    def _feedback_turn(self, pid: str, started_at: str) -> Turn | None:
        root = next((p for p in self._ancestors([pid]) if p.parent_pid is None), None)
        if root is None or not (binding := self._turn_binding(root.pid)):
            return None
        turn = self.history.turn_at(binding[0], root.pid, started_at)
        return turn if turn and self._owns_turn(turn, root.pid) else None

    def _recoverable_bindings(self, turns: list[Turn]) -> dict[tuple[str, str], list[str]]:
        bindings: dict[tuple[str, str], list[str]] = {}
        if any(not t.pid and (t.status == "prepared" or t.kind == "restart" and t.status == "unknown") for t in turns):
            for proc in self._processes.list():
                if binding := self._turn_binding(proc.pid):
                    bindings.setdefault(binding, []).append(proc.pid)
        return bindings

    def _reconcile(self) -> list[str]:
        # The Runtime launch and the private UI index have separate commits. A
        # committed manifest binds the original turn even if bind_pid was lost.
        indexed = [t for s in self.history.sessions() for t in self.history.turns(s.id)]
        bindings = self._recoverable_bindings(indexed)
        resumable = []
        for turn in indexed:
            binding = turn.session_id, turn.id
            matches = bindings.get(binding, [])
            pid = turn.pid
            if not pid and len(matches) == 1:
                pid = matches[0]
                self.history.bind_pid(turn.id, pid)
            if not pid and turn.kind == "restart" and not matches and turn.status in {"prepared", "unknown"}:
                self.history.finish(turn.id, "not_started")
                continue
            if not pid and turn.status in _FINISHED:
                continue
            status = self._recover_status(turn, pid)
            if status != turn.status:
                self.history.finish(turn.id, status)
            if status == ProcessStatus.RUNNABLE.value or (
                status == ProcessStatus.WAITING_EVENT.value and pid and self._runnable(pids=self._scope(pid))
            ):
                resumable.append(turn.id)
        return resumable

    def _recover_status(self, turn: Turn, pid: str | None) -> str:
        if not pid:
            return "unknown"
        try:
            if not self._owns_turn(turn, pid):
                return "unavailable"
            if turn.status == "not_started":
                return turn.status
            refs = self.history.refs(turn.id)
            if turn.kind == "restart" and ("admitted", turn.id) not in refs:
                return self._recover_unadmitted_restart(pid)
            if ("input_ready", turn.id) in refs and ("admitted", turn.id) not in refs:
                if not self._confirm_admission(turn, pid):
                    return self._hold_incomplete_turn(turn, pid)
                refs = self.history.refs(turn.id)
            if (closed := self._recover_admitted(turn, pid, refs)) is not None:
                return closed
            process = self._processes.get(pid)
            if turn.status == _AWAITING and any(kind == "handoff_wait" for kind, _ in refs):
                return _AWAITING
            if turn.status not in _FINISHED and ("admitted", turn.id) in refs:
                self._finish_turn(turn)
                sealed = self.history.get_turn(turn.id)
                return sealed.status if sealed.status in _FINISHED else process.status.value
            status = process.status.value
        except NotFound:
            return "unavailable"
        if status not in _FINISHED and ("admitted", turn.id) not in self.history.refs(turn.id):
            return self._hold_incomplete_turn(turn, pid)
        return status

    def _recover_admitted(self, turn: Turn, pid: str, refs: list[tuple[str, str]]) -> str | None:
        """Resume an interrupted admission, or close a turn this workbench must not continue."""
        if not self.operations.trusted or ("admitted", turn.id) not in refs:
            return None
        if (reason := self._stale_reason(turn, pid)) is not None:
            return self._close_turn(turn, pid, reason)
        self._resume_admitted_turn(pid, refs)
        return None

    def _stale_reason(self, turn: Turn, pid: str) -> str | None:
        process = self._processes.get(pid)
        if process.status in _TERMINAL:
            return None
        if self._earlier_image(process.image_id):
            # The process runs without this image's contract. Its last turn says so.
            latest = self.history.boundary_turn(turn.session_id, latest=True, skip_not_started=True)
            return None if latest and latest.id != turn.id and latest.pid == pid else "image_updated"
        if turn.status in _FINISHED or self.config.llm.persist_full_io or turn.id in self._live_turns:
            return None
        # A Runtime reopen releases the unretained goal and the messages its model
        # had received. Continuing would answer without the user's question.
        return "input_unavailable" if process.goal_oid and self._get_object(process.goal_oid) is None else None

    def _close_turn(self, turn: Turn, pid: str, reason: str) -> str:
        self.history.add_ref(turn.id, "stop_reason", reason)
        cancel_coding_tree(self._processes, pid, _CLOSED[reason])
        self._audit.record(actor="tui.host", action="tui.turn.closed", target=f"process:{pid}",
                           decision={"reason": reason, "turn": turn.id})
        self._finish_turn(turn)
        return self._processes.get(pid).status.value

    def _hold_incomplete_turn(self, turn: Turn, pid: str) -> str:
        # Older workbenches published ordinary roots before admitting the input.
        if turn.kind == "agent" and self._processes.get(pid).status == ProcessStatus.RUNNABLE:
            self._processes.pause(pid, "TUI turn admission is incomplete")
            self.history.add_ref(turn.id, "admission_pause", str(self._processes.get(pid).state_generation))
        return "unknown"

    def new_session(self) -> str:
        with self._guard:
            self._session = self.history.new_session(self._session.profile_id)
            self._cards.clear()
            return self._session.id

    def select_session(self, session_id: str) -> None:
        with self._guard:
            self._session = self.history.select_session(session_id)
            self._cards.clear()

    def select_model(self, profile_id: str) -> None:
        with self._guard:
            self._profiles.require_profile_id(profile_id)
            self.history.set_profile(self._session.id, profile_id)
            self.select_session(self._session.id)

    def set_trust(self, enabled: bool) -> None:
        with self._guard:
            newly_trusted = enabled and not self.operations.trusted
            self.operations.set_trusted(enabled)
            if newly_trusted:
                self._product_call(self.product.trusted, self._runtime)
                for turn_id in self._reconcile():
                    self._schedule(turn_id)
            elif not enabled:
                self._feedback.clear()
                self._detail_releases.clear()
                self._shown_inputs.clear()
                self._baseline.clear()
                self._cards.clear()

    def _require_trust(self) -> None:
        if self._closing:
            raise WorkbenchInputError("Workbench is closing")
        if not self.operations.trusted:
            raise CapabilityDenied("Trust this project in /permissions first")

    def _current_turn(self, session_id: str, *, expected_turn_id: str | None = None) -> Turn | None:
        turn = self.history.boundary_turn(session_id, latest=True, skip_not_started=True)
        if turn is None or not turn.pid or turn.status in _FINISHED:
            return None
        if expected_turn_id is not None and turn.id != expected_turn_id:
            return None
        self._finish_turn(turn)
        return None if self.history.get_turn(turn.id).status in _FINISHED else turn

    def submit(self, text: str, *, request_id: str | None = None) -> str:
        text = text.strip()
        restart = text.split(maxsplit=1)[:1] == ["/restart"]
        if restart:
            text = text[len("/restart"):].strip()
        elif text.startswith("//"):
            text = text[1:]
        if not text:
            raise WorkbenchInputError("Use /restart <new task>" if restart else "Enter a message")
        key = request_id or new_id("submission")
        with self._guard:
            self._require_trust()
            session = self._session
        if not restart and text.startswith("!"):
            self.operations.execute(text[1:].strip(), session.id, key)
            return key

        self._messages.validate_body(text)
        with self._guard:
            self._require_trust()
            receipt = _fingerprint(session.id, key)
            digest = _fingerprint(receipt, "restart", text) if restart else _fingerprint(receipt, text)
            self._recover_session_restart(session.id)
            # Both initial sends and follow-ups keep their original identity
            # after process exit. A late retry cannot create another turn.
            if found := self._existing_submission(session.id, receipt, digest, text):
                return found
            current = self._current_turn(session.id)
            if current is not None:
                if restart:
                    raise WorkbenchInputError("Stop the active turn with /stop before restarting")
                self._post_follow_up(current, text, receipt, digest)
                return current.id
            parked = self._continuation(session.id, restart=restart)
            return self._start_turn(session, receipt, digest, text, None if restart else parked,
                                    restart_from=parked if restart else None)

    def _continuation(self, session_id: str, *, restart: bool) -> str | None:
        previous = self.history.boundary_turn(session_id, latest=True, skip_not_started=True)
        parked = self._parked_pid(previous)
        if previous and previous.pid and previous.status not in _UNAVAILABLE:
            process = self._processes.get(previous.pid)
            if restart and process.status in _TERMINAL and self._owns_turn(previous, previous.pid):
                return previous.pid
            if budget_stopped(process) or (previous.status == _AWAITING and not parked):
                if not restart:
                    raise WorkbenchInputError("Process stopped or its wait changed. Use /restart <new task>")
                if process.status not in _TERMINAL and self._owns_turn(previous, previous.pid):
                    return previous.pid
        if previous and previous.status == "unknown":
            if not restart:
                raise WorkbenchInputError("Prior input delivery is unconfirmed. Review the turn, then use /restart <new task>")
            if previous.pid and self._owns_turn(previous, previous.pid):
                return previous.pid
        return parked

    def _parked_pid(self, previous: Turn | None) -> str | None:
        if not previous or previous.status != _AWAITING or not previous.pid:
            return None
        p = self._processes.get(previous.pid)
        refs = self.history.refs(previous.id)
        if (self._owns_turn(previous, p.pid)
                and ("wait_generation", str(p.state_generation)) in refs
                and waiting_for_input(p, self.config.runtime.default_human, "tui")):
            return p.pid
        return None

    def _discard_restart(self, pid: str) -> None:
        cancel_coding_tree(self._processes, pid, "Restart did not finish admission")

    def _recover_unadmitted_restart(self, pid: str) -> str:
        # Even a confirmed mailbox write cannot admit a staged restart. Its
        # predecessor remains the session boundary until retirement succeeds.
        if self.operations.trusted:
            try:
                self._discard_restart(pid)
                return "not_started"
            except LibOSError:
                pass  # Retry the interrupted cleanup on explicit submission.
        return "unknown"

    def _resume_admitted_turn(self, pid: str, refs: list[tuple[str, str]]) -> bool:
        process = self._processes.get(pid)
        generation = str(process.state_generation)
        if process.status != ProcessStatus.PAUSED or not any(
            (kind, generation) in refs for kind in ("admission_pause", "restart_pause")
        ):
            return False
        self._processes.resume(pid, expected_state_generation=process.state_generation)
        return True

    def _recover_session_restart(self, session_id: str) -> None:
        turn = self.history.boundary_turn(session_id, latest=True, skip_not_started=True)
        if not turn or turn.kind != "restart" or turn.status in (_FINISHED - {"unknown"}):
            return
        if not turn.pid:
            # A launch can publish its claim before either the pause or its
            # compensating cancellation returns a PID to the submitting code.
            matches = self._recoverable_bindings([turn]).get((turn.session_id, turn.id), [])
            if not matches:
                self.history.finish(turn.id, "not_started")
                return
            if len(matches) == 1:
                self.history.bind_pid(turn.id, matches[0])
                turn = self.history.get_turn(turn.id)
        if not turn.pid or not self._owns_turn(turn, turn.pid):
            raise WorkbenchInputError("Cannot confirm the process for the interrupted restart")
        refs = self.history.refs(turn.id)
        if ("admitted", turn.id) not in refs:
            self._discard_restart(turn.pid)
            self.history.finish(turn.id, "not_started")
            return
        resumed = self._resume_admitted_turn(turn.pid, refs)
        if resumed or turn.status == "unknown":
            status = self._processes.get(turn.pid).status
            if status == ProcessStatus.RUNNABLE:
                self._schedule(turn.id)
            self.history.finish(turn.id, status.value)

    def _launch_turn(self, turn: Turn, text: str) -> tuple[str, int]:
        pid = self._processes.spawn(
            image=self.config.runtime.coding_image_id, goal=text, llm_profile_id=turn.profile_id, working_directory=".",
            authority_manifest=self.operations.manifest({"tui_session": turn.session_id, "tui_turn": turn.id}),
            _publish_paused=True,
        )
        return pid, self._processes.get(pid).state_generation

    def _start_turn(self, session, receipt: str, digest: str, text: str, parked: str | None,
                    *, restart_from: str | None = None) -> str:
        if parked:
            self._check_parked_profile(parked, session.profile_id)
        # Reject an invalid reference while the previous handoff is still intact.
        attachments = self._resolve_files(parked, text) if parked else None
        previous = self.history.boundary_turn(session.id, latest=True, skip_not_started=True)
        restore = not parked or (previous and previous.id not in self._live_turns)
        kind = "restart" if restart_from else ("continuation" if parked else "agent")
        turn = self.history.start_turn(session.id, receipt, session.profile_id, kind=kind)
        self.history.add_ref(turn.id, "input_hash", digest)
        self._live_turns.add(turn.id)
        pid = parked
        pause_generation = None
        try:
            if parked:
                self.history.add_ref(turn.id, "launch_turn", self._turn_binding(parked)[1])
            else:
                pid, pause_generation = self._launch_turn(turn, text)
            self.history.bind_pid(turn.id, pid)
            if pause_generation is not None:
                self.history.add_ref(turn.id, "admission_pause", str(pause_generation))
            self._baseline[turn.id] = self._capture()
            prior = self._context(session.id, turn.id, pid) if restore else ()
            if parked and restore:
                # Historical attachments may require provider reads. Resolve
                # the bounded inputs before locking Object Memory or the store.
                prior = tuple(islice(prior, self.config.llm_context.recent_event_scan_limit))
            # A reused PID still owns the previous handoff. Roll back all
            # proposed profile and memory changes if this input is refused.
            with (self._memory_lock() if parked else nullcontext(),
                  self._transaction() if parked else nullcontext()):
                if parked:
                    self._select_parked_profile(parked, session.profile_id)
                self._add_files(pid, turn.id, text, receipt, resolved=attachments)
                if restore:
                    self._carry_history(pid, session.profile_id, prior)
                self.history.add_ref(turn.id, "input_ready", receipt)
            self._record_input(pid, turn.id, text, receipt, first=not parked)
            if restart_from:
                cancel_coding_tree(self._processes, restart_from, "Explicit interactive restart")
            self.history.add_ref(turn.id, "admitted", turn.id)
            self._turn_input(turn, "message", text)
            if pause_generation is not None:
                self._processes.resume(pid, expected_state_generation=pause_generation)
            self._schedule(turn.id)
            return turn.id
        except Exception as exc:
            if not self._abort_admission(turn, pid):
                raise
            raise SubmissionNotStarted(exc) from exc

    def _abort_admission(self, turn: Turn, pid: str | None) -> bool:
        refs = self.history.refs(turn.id)
        if pid is None and turn.kind == "agent":
            matches = self._recoverable_bindings([turn]).get((turn.session_id, turn.id), [])
            if len(matches) == 1:
                pid = matches[0]
                self.history.bind_pid(turn.id, pid)
        if turn.kind == "restart" and ("admitted", turn.id) not in refs:
            self.history.finish(turn.id, "unknown")
            if not pid:
                return False  # Reconcile the launch manifest before classifying its outcome.
            self._discard_restart(pid)
        elif pid and ("input_ready", turn.id) in refs:
            # Delivery and the index commit independently. Reconcile a
            # possibly delivered message before considering another send.
            self.history.finish(turn.id, "unknown")
            return False
        elif pid and turn.kind != "continuation" and self._processes.get(pid).status not in _TERMINAL:
            self._processes.cancel(pid, "TUI turn admission failed")
        self._baseline.pop(turn.id, None)
        self._volatile_inputs.pop(turn.id, None)
        self._live_turns.discard(turn.id)
        self.history.finish(turn.id, "not_started")
        return True

    def _check_parked_profile(self, pid: str, profile_id: str) -> None:
        if self._processes.get(pid).llm_profile_id != profile_id and self._replay_head(pid) is not None:
            raise WorkbenchInputError("This conversation is bound to its model profile. Use /restart <new task> to switch.")

    def _select_parked_profile(self, pid: str, profile_id: str) -> None:
        # A fresh logical model call materializes labeled inputs and enforces
        # the selected profile's Sink, including all earlier observed data.
        with self._transaction():
            self._check_parked_profile(pid, profile_id)
            p = self._processes.get(pid)
            if p.llm_profile_id == profile_id:
                return
            self._profiles.require_profile_id(profile_id)
            self._patch_process(pid, {"llm_profile_id": profile_id, "updated_at": utc_now()},
                                expected_revision=p.revision, expected_status=ProcessStatus.WAITING_EVENT)
            self._audit.record(actor="tui.host", action="tui.model.select", target=f"process:{pid}",
                               decision={"from": p.llm_profile_id, "to": profile_id})

    def _confirm_admission(self, turn: Turn, pid: str) -> bool:
        refs = self.history.refs(turn.id)
        if ("input_ready", turn.id) not in refs or (turn.kind == "restart" and ("admitted", turn.id) not in refs):
            return False
        found = self._messages.list(pid, include_acked=True, sender=f"human:{self.config.runtime.default_human}",
                                    channel="tui", correlation_id=turn.id)
        if len(found) != 1:
            return False
        message = found[0]
        digests = (_fingerprint(turn.id, message.body), _fingerprint(turn.id, "restart", message.body))
        if not any(("input_hash", digest) in refs for digest in digests):
            return False
        if turn.kind != "continuation" and message.status == ProcessMessageStatus.UNREAD:
            self._messages.ack(pid, [message.message_id])
        self.history.add_ref(turn.id, "user", message.message_id)
        self.history.add_ref(turn.id, "input_at", message.created_at)
        if ("admitted", turn.id) not in refs:
            self.history.add_ref(turn.id, "admitted", turn.id)
            self._turn_input(turn, "message", message.body)
        self.history.finish(turn.id, self._processes.get(pid).status.value)
        return True

    def _existing_submission(self, session_id: str, receipt: str, digest: str, text: str) -> str | None:
        prior = self.history.submission_turn(session_id, receipt)
        if prior is None:
            return None
        refs = self.history.refs(prior.id)
        if ("input_hash", digest) not in refs:
            raise WorkbenchInputError("Submission identity was reused with a different message")
        if prior.status == "not_started" or ("not_delivered", receipt) in refs:
            raise SubmissionNotStarted(WorkbenchInputError("Turn did not start. Send the request again."))
        if prior.status == "unknown" and prior.pid and self._owns_turn(prior, prior.pid):
            if self._confirm_admission(prior, prior.pid):
                self._resume_admitted_turn(prior.pid, self.history.refs(prior.id))
                self.history.finish(prior.id, self._processes.get(prior.pid).status.value)
                prior = self.history.get_turn(prior.id)
                if prior.status == ProcessStatus.RUNNABLE.value:
                    self._schedule(prior.id)
        if prior.status in _UNAVAILABLE or not prior.pid:
            raise WorkbenchInputError("Prior submission outcome is unavailable; review the turn before sending again")
        if ("volatile", receipt) in refs and prior.id == receipt:
            # The recorded initial goal was admitted, then intentionally expired.
            return prior.id
        found = self._messages.list(
            prior.pid, include_acked=True, sender=f"human:{self.config.runtime.default_human}",
            channel="tui", correlation_id=receipt,
        )
        if len(found) != 1 or found[0].body != text:
            raise WorkbenchInputError("Input delivery unconfirmed; review the turn before sending again")
        self.history.add_ref(prior.id, "user", found[0].message_id)
        self.history.add_ref(prior.id, "input_at", found[0].created_at)
        return prior.id

    def _record_input(self, pid: str, turn_id: str, text: str, receipt: str, *, first: bool) -> None:
        if first and not self.config.llm.persist_full_io:
            # Runtime's transient goal already carries the input to the first
            # quantum. A transcript must not introduce a new durable copy.
            now = utc_now()
            self._volatile_inputs[turn_id] = ProcessMessage(
                message_id=receipt, sender=f"human:{self.config.runtime.default_human}", recipient_pid=pid,
                kind=ProcessMessageKind.NORMAL, subject="", body=text, channel="tui", correlation_id=receipt,
                status=ProcessMessageStatus.ACKED, created_at=now, updated_at=now,
                metadata={"data_labels": {"trust_level": "user_asserted", "origin": f"human:{self.config.runtime.default_human}"}},
            )
            self.history.add_ref(turn_id, "volatile", receipt)
            return
        message = self._human.send_process_message(pid, text, channel="tui", correlation_id=receipt)
        if first:
            # The first input is already the root goal. Keep the Human message
            # as the transcript reference without adding a second unread task.
            self._messages.ack(pid, [message.message_id])
        self.history.add_ref(turn_id, "user", message.message_id)
        self.history.add_ref(turn_id, "input_at", message.created_at)

    def _post_follow_up(self, turn: Turn, text: str, receipt: str, digest: str) -> None:
        assert turn.pid is not None
        self._add_files(turn.pid, turn.id, text, receipt)
        # Record the id before dispatch; ambiguous submissions are never replayed.
        self.history.add_ref(turn.id, "input_hash", digest)
        self.history.add_ref(turn.id, "submission", receipt)
        try:
            self._record_input(turn.pid, turn.id, text, receipt, first=False)
        except ProcessError:
            # Resolve only a known pre-delivery failure. An ambiguous outcome
            # must keep its receipt, even after the process becomes terminal.
            found = self._messages.list(turn.pid, include_acked=True, sender=f"human:{self.config.runtime.default_human}",
                                        channel="tui", correlation_id=receipt)
            if not found and self._processes.get(turn.pid).status in _TERMINAL:
                self.history.add_ref(turn.id, "not_delivered", receipt)
                raise SubmissionNotStarted(WorkbenchInputError("The turn ended before this message was delivered."))
            raise
        self._turn_input(turn, "message", text)
        self._schedule(turn.id)

    def _turn_input(self, turn: Turn, kind: str, text: str, *, prompt: str | None = None) -> None:
        """Tell the product about delivered input now: an unretained copy may not outlive the Runtime."""
        self._product_call(self.product.on_turn_input, TurnInput(
            session_id=turn.session_id, turn_id=turn.id, kind=kind, text=text, submitted_at=utc_now(), prompt=prompt,
        ))

    @staticmethod
    def _attachment_id(receipt: str, file: Attachment) -> str:
        return receipt + "." + _fingerprint(
            file.path, str(file.start_line), str(file.end_line), file.sha256,
            json.dumps(file.flow.to_dict(), sort_keys=True),
        )

    def _add_files(self, pid: str, turn_id: str, text: str, receipt: str, *, resolved=None) -> None:
        attachments = self._resolve_files(pid, text) if resolved is None else resolved
        self._attach(pid, attachments)
        for file in attachments:
            self.history.add_ref(turn_id, "attachment", self._attachment_id(receipt, file))

    def _inputs(self, turn: Turn) -> list[ProcessMessage]:
        if not turn.pid:
            return []
        limit = min(self.config.tools.message_read_hard_limit, self.config.tools.message_filter_ids_hard_limit)
        allowed = [value for kind, value in self.history.refs(turn.id) if kind == "user"][-limit:]
        messages = self._messages.list(
            turn.pid, include_acked=True, channel="tui", message_ids=allowed,
            sender=f"human:{self.config.runtime.default_human}", limit=limit,
        ) if allowed else []
        first = self._volatile_inputs.get(turn.id)
        if not self.config.llm.persist_full_io:
            messages = [msg for msg in messages if msg.created_at >= self._connected_at]
        return ([first] if first is not None else []) + messages

    def _context(
        self, session_id: str, new_turn_id: str, recipient: str
    ) -> Iterator[tuple[str, str, str, DataFlowContext]]:
        seen_files: set[str] = set()
        for turn in reversed(self.history.turns(session_id)):
            if turn.id == new_turn_id or not turn.pid or turn.status in _UNAVAILABLE:
                continue
            records = []
            bound = {ref for kind, ref in self.history.refs(turn.id) if kind == "attachment"}
            for message in self._inputs(turn):
                records.append((message.created_at, "user", message.message_id, message.body, user_flow(message)))
                records.extend(self._historical_files(recipient, message, bound, seen_files))
            for view in self._turn_views(turn, turn.pid, self._refs(turn), outputs_only=True):
                if view["payload"].get("type") == "output" and view["status"] == "delivered":
                    out = self.presentation.history_output(turn.pid, view["request_id"])
                    if out:
                        records.append((view["created_at"], "assistant", view["request_id"], *out))
            for _, role, source, text, flow in sorted(records, key=lambda row: row[0], reverse=True):
                yield role, source, text, flow

    def _historical_files(
        self, recipient: str, message: ProcessMessage, bound: set[str], seen: set[str],
    ) -> Iterator[tuple[str, str, str, str, DataFlowContext]]:
        receipt = message.correlation_id or ""
        expected = {ref for ref in bound if ref.startswith(receipt + ".")}
        if not expected:
            return
        try:
            # Re-read as the receiving turn, bound to the original bytes, range
            # and labels. Neither prior authority nor raw file bytes cross turns.
            files = self._resolve_files(recipient, message.body)
        except (LibOSError, OSError, UnicodeError):
            files = []
        for file in files:
            key = self._attachment_id(receipt, file)
            if key not in expected:
                continue
            expected.remove(key)
            version = key.split(".", 1)[1]
            if version not in seen:
                seen.add(version)
                source = f"@{file.path} [{file.start_line}-{file.end_line}] sha256={file.sha256}"
                yield message.created_at, "file", source, file.content, file.flow
        if expected:
            yield (message.created_at, "file_reference", message.message_id,
                   "Earlier referenced version unavailable or access changed.", user_flow(message))

    def _capture(self, baseline: Snapshot | None = None) -> Snapshot | None:
        if baseline and baseline.unavailable_reason:
            return baseline
        try:
            pid = self.operations.actor_pid
            budget = self._processes.get(pid).resource_budget
            if any(limit is not None for limit in (budget.max_external_read_bytes, budget.max_subprocess_wall_seconds,
                                                   budget.max_subprocess_cpu_seconds, budget.max_subprocess_memory_bytes)):
                return Snapshot(unavailable_reason="finite workspace helper budget; use /diff workspace for a current diff")
            return self._snapshot_workspace(pid, baseline=baseline)
        except CapabilityDenied:
            return Snapshot(unavailable_reason="workspace access unavailable; use /diff workspace to review")
        except (LibOSError, OSError, UnicodeError):
            return None

    def _schedule(self, turn_id: str) -> None:
        if self._closing:
            return
        if turn_id in self._scheduled:
            self._wake_requested.add(turn_id)
            self._wake_retry(turn_id)
            return
        self._notes.pop(turn_id, None)
        self._scheduled[turn_id] = InteractiveModelCalls()
        try:
            self._worker.submit(self._drive, turn_id)
        except BaseException:
            del self._scheduled[turn_id]
            raise

    def _wake_retry(self, turn_id: str) -> None:
        if wake := self._retry_wakeups.get(turn_id):
            wake.set()

    def _drive(self, turn_id: str) -> None:
        try:
            calls = self._scheduled[turn_id]
            turn = self.history.get_turn(turn_id)
            if turn is None or not turn.pid:
                return
            budget = self.config.runtime.run_until_idle_max_quanta
            used = 0
            while not self._closing and self.operations.trusted:
                with self._guard:
                    self._finish_turn(turn)
                    if self.history.get_turn(turn.id).status in _FINISHED:
                        break
                if budget is not None and used >= budget:
                    self._notes[turn.id] = "Quantum budget reached"
                    break
                process = self._processes.get(turn.pid)
                start = self._turn_start_usage.setdefault(
                    turn.id, (process.resource_usage.llm_calls, process.resource_usage.tool_calls))
                if self._turn_limit_reached(turn, process, start):
                    break
                human = self.config.runtime.default_human
                with (calls.attached(), self._human_run(human=human),
                      interactive_coding(process, self.config.runtime.coding_image_id, human, "tui", self._guard,
                                         host_context=partial(self._host_context, turn.id, turn.pid, start))):
                    batch = self._advance(
                        max_quanta=1, pids=partial(self._scope, turn.pid),
                        cancel_inflight_on_budget_exhaustion=False,
                    )
                if not batch:
                    if self._auto_retry(turn, calls):
                        continue
                    with self._guard:
                        self._finish_turn(turn)
                        if self.history.get_turn(turn.id).status not in _FINISHED:
                            self.history.finish(turn.id, self._processes.get(turn.pid).status.value)
                    break
                used += len(batch)
        except Exception as exc:
            self._notes[turn_id] = f"Run needs attention ({type(exc).__name__})"
        finally:
            with self._guard:
                del self._scheduled[turn_id]
                if turn_id in self._wake_requested:
                    self._wake_requested.discard(turn_id)
                    if self.history.get_turn(turn_id).status not in _FINISHED:
                        self._schedule(turn_id)

    def _turn_limits(self) -> tuple[int | None, int | None]:
        gui = self.config.gui
        return getattr(gui, "tui_turn_llm_call_budget", None), getattr(gui, "tui_turn_tool_budget", None)

    @staticmethod
    def _hard_limit(soft: int) -> int:
        return soft + max(4, soft // 4)

    def _host_context(self, turn_id: str, pid: str, start: tuple[int, int]) -> str | None:
        """Trusted Host state appended to each model call of an attached turn."""
        parts = []
        context = self._product_call(self.product.turn_context)
        if isinstance(context, str) and context.strip():
            parts.append(context.strip())
        llm_limit, tool_limit = self._turn_limits()
        try:
            usage = self._processes.get(pid).resource_usage
        except LibOSError:
            usage = None
        if usage is not None:
            used_llm, used_tools = usage.llm_calls - start[0], usage.tool_calls - start[1]
            if (llm_limit is not None and used_llm >= llm_limit) or (tool_limit is not None and used_tools >= tool_limit):
                parts.append(
                    f"Turn budget notice: this turn has used {used_llm} model calls and {used_tools} tool calls, "
                    "which reaches its limit. Stop investigating now. Report what you found, what is still "
                    "uncertain and the next check the user can run, using human_output, then wait for the "
                    "user's next message. The Host stops the turn if it continues."
                )
        return "\n\n".join(parts) or None

    def _turn_limit_reached(self, turn: Turn, process, start: tuple[int, int]) -> bool:
        llm_limit, tool_limit = self._turn_limits()
        usage = process.resource_usage
        reason = None
        if llm_limit is not None and usage.llm_calls - start[0] >= self._hard_limit(llm_limit):
            reason = "turn_llm_budget"
        elif tool_limit is not None and usage.tool_calls - start[1] >= self._hard_limit(tool_limit):
            reason = "turn_tool_budget"
        if reason is None or process.status in _TERMINAL:
            return False
        with self._guard:
            self.history.add_ref(turn.id, "stop_reason", reason)
            cancel_coding_tree(self._processes, turn.pid, f"Terminal workbench {reason.replace('_', ' ')} reached")
            self._audit.record(actor="tui.host", action="tui.turn.limit", target=f"process:{turn.pid}",
                               decision={"reason": reason, "turn": turn.id})
            self._finish_turn(turn)
        return True

    def failure_hint(self, pid: str) -> Any | None:
        """Classify the newest failed model call of a turn root, if any."""
        try:
            from agent_libos.llm.failure_hints import failure_hint_for_call_record
        except ImportError:  # pragma: no cover - optional during staged upgrades
            return None
        try:
            records = self._list_llm_calls(pid=pid, limit=1)
        except (LibOSError, ValueError):
            return None
        if not records:
            return None
        record = records[-1]
        if not record.error and record.status not in _FAILED_CALL_STATUSES:
            return None
        try:
            return failure_hint_for_call_record(record)
        except Exception:
            _LOG.exception("cannot classify model failure")
            return None

    def _auto_retry(self, turn: Turn, calls: InteractiveModelCalls) -> bool:
        """Resume a transiently failed model request after a bounded, interruptible backoff."""
        limit = getattr(self.config.gui, "tui_model_auto_retries", 0) or 0
        backoff = tuple(getattr(self.config.gui, "tui_model_retry_backoff_s", ()) or ())
        done = self._auto_retries.get(turn.id, 0)
        if self._closing or calls.detached or done >= limit or not turn.pid:
            return False
        process = self._processes.get(turn.pid)
        if not self._can_retry_model(process):
            return False
        hint = self.failure_hint(turn.pid)
        if hint is not None and not getattr(hint, "retryable", True):
            return False
        delay = float(backoff[min(done, len(backoff) - 1)]) if backoff else 0.0
        self._auto_retries[turn.id] = done + 1
        category = getattr(hint, "category", None) or "transient error"
        wake = self._retry_wakeups[turn.id] = threading.Event()
        self._notes[turn.id] = (f"Model request failed ({category}) · retrying automatically "
                                f"in {delay:.0f}s ({done + 1}/{limit})")
        try:
            resumed = self._await_backoff(turn.pid, calls, wake, time.monotonic() + delay)
        finally:
            self._retry_wakeups.pop(turn.id, None)
        if resumed is None:
            with self._guard:
                resumed = not (self._closing or calls.detached) and self._retry_model(turn.pid)
        elif resumed:
            self._auto_retries[turn.id] = done  # A /retry during the backoff is not an automatic attempt.
        self._notes.pop(turn.id, None)
        return bool(resumed)

    def _await_backoff(self, pid: str, calls: InteractiveModelCalls, wake: threading.Event,
                       deadline: float) -> bool | None:
        """Sleep through a backoff: None when it ran out, True after a /retry, False when stopped or closing."""
        while not (self._closing or calls.detached):
            status = self._processes.get(pid).status
            if status != ProcessStatus.PAUSED:
                return status not in _TERMINAL
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            wake.wait(remaining)
            wake.clear()
        return False

    def _reported_usage(self, pid: str, since: str | None = None, until: str | None = None) -> dict[str, Any]:
        """Provider-reported usage of a turn root's model calls (failed reservations excluded)."""
        totals: dict[str, Any] = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
                                  "cached_tokens": 0}
        model = None
        try:
            records = self._list_llm_calls(pid=pid, limit=self.config.llm.call_record_hard_limit)
        except (LibOSError, ValueError):
            return totals
        for record in records:
            if (since and record.created_at < since) or (until and record.created_at > until):
                continue
            usage = record.usage if isinstance(record.usage, dict) else {}
            if record.error or record.status in _FAILED_CALL_STATUSES or not usage:
                continue
            totals["calls"] += 1
            for key, value in _call_tokens(usage).items():
                totals[key] += value
            model = record.model or model
        if model:
            totals["model"] = model
        return totals

    def _turn_finished_record(self, turn: Turn, status: str, sealed_at: str | None) -> TurnFinished:
        user_text = "\n\n".join(message.body for message in self._inputs(turn) if isinstance(message.body, str))
        refs = self._refs(turn)
        outputs = []
        views = sorted(self._turn_views(turn, turn.pid, refs, outputs_only=True),
                       key=lambda view: (view["created_at"], view["request_id"]))  # Sealed refs list newest first.
        for view in views:
            message = view["payload"].get("message")
            if view["payload"].get("type") == "output" and view["status"] == "delivered" and isinstance(message, str):
                outputs.append(message)
        usage = self._reported_usage(turn.pid, turn.created_at, sealed_at)
        patch = self.history.load_patch(turn.id)
        paths = sorted(set(_PATCH_PATH.findall(patch[0]))) if patch and isinstance(patch[0], str) else []
        profile = self.config.llm.profiles.get(turn.profile_id)
        return TurnFinished(
            session_id=turn.session_id, turn_id=turn.id, status=status, profile_id=turn.profile_id,
            model=usage.pop("model", None) or (profile.model if profile else None), user_text=user_text,
            outputs=outputs, started_at=turn.created_at, finished_at=sealed_at, usage=usage, patch_paths=paths,
        )

    def _notify_turn_finished(self, turn: Turn, status: str, sealed_at: str | None) -> None:
        if type(self.product).on_turn_finished is WorkbenchProduct.on_turn_finished:
            return
        try:
            record = self._turn_finished_record(self.history.get_turn(turn.id) or turn, status, sealed_at)
        except Exception:
            _LOG.exception("cannot collect finished turn evidence for the product")
            return
        self._product_call(self.product.on_turn_finished, record)

    def _finish_turn(self, turn: Turn) -> None:
        if not turn.pid or self.history.get_turn(turn.id).status in _FINISHED:
            return
        process = self._processes.get(turn.pid)
        status = process.status.value
        refs = self._evidence.boundary(turn, process)
        if not refs:
            return
        if process.status not in _TERMINAL:
            status = _AWAITING
        if self.operations.trusted:
            before = self._baseline.get(turn.id)
            result = self._evidence.patch(turn, self._scope(turn.pid), before, self._capture(before),
                                          through=dict(refs)["sealed_at"])
            self.history.save_patch(turn.id, result.text, result.flow)
        refs.extend(self._evidence.freeze(turn, self._scope(turn.pid), through=dict(refs)["sealed_at"]))
        self.history.seal_turn(turn.id, status, refs)
        self._baseline.pop(turn.id, None)
        self._turn_start_usage.pop(turn.id, None)
        self._auto_retries.pop(turn.id, None)
        self._notify_turn_finished(turn, status, dict(refs).get("sealed_at"))

    def stop(self, expected_turn_id: str | None = None) -> None:
        with self._guard:
            current = self._current_turn(self._session.id, expected_turn_id=expected_turn_id)
            if current and current.pid:
                cancel_coding_tree(self._processes, current.pid, "Stopped from terminal workbench")
                if calls := self._scheduled.get(current.id):
                    calls.interrupt()
                self._wake_retry(current.id)
                self._finish_turn(current)

    def retry(self) -> None:
        with self._guard:
            self._require_trust()
            turn = self._current_turn(self._session.id)
            if not (turn and turn.pid and self._owns_turn(turn, turn.pid) and self._retry_model(turn.pid)):
                raise WorkbenchInputError("No interrupted model request to retry")
            self._notes.pop(turn.id, None)  # An automatic-retry countdown no longer applies.
            self._schedule(turn.id)

    def begin_close(self) -> None:
        """Stop new quanta and notify any cancellable model call before joining UI workers."""
        with self._guard:
            self._closing = True
            for calls in self._scheduled.values():
                calls.interrupt()
            for wake in list(self._retry_wakeups.values()):
                wake.set()

    def close(self) -> None:
        self.begin_close()
        self._worker.shutdown(wait=True, cancel_futures=True)
        # A quantum already issued before exit may have reached terminal state
        # while the screen was closing. Preserve its final patch before release.
        try:
            with self._guard:
                for turn_id in list(self._baseline):
                    if turn := self.history.get_turn(turn_id):
                        self._finish_turn(turn)
        finally:
            self._feedback.close()
            self.operations.close()

    def _snapshot_tool_display(self, _pid: str, text: str, flow: DataFlowContext) -> DataFlowContext | None:
        return self.presentation.snapshot_tool_display(self.operations.actor_pid, text, flow)

    def _display(self, text: str, flow: DataFlowContext) -> str:
        try:
            return self.presentation.display(self.operations.actor_pid, text, flow)
        except HumanApprovalRequired as exc:
            self._display_session[exc.request_id] = self._session.id
            raise

    def files(self, query: str) -> list[str]:
        return self.file_choices(query)["paths"]

    def file_choices(self, query: str) -> FileChoices:
        with self._guard:
            self._require_trust()
            result = self._find_files(self.operations.workspace_actor(renew=True), query)
            choices = {"paths": result.paths, "truncated": result.truncated}
            data = self._display(json.dumps(choices, ensure_ascii=False), result.flow)
            return json.loads(data)

    def diff(self, scope: str, turn_id: str | None = None) -> str:
        with self._guard:
            self._require_trust()
            if scope == "workspace":
                result = self._git_diff(self.operations.workspace_actor(renew=True))
                return self._display(result.text, result.flow)
            if scope != "turn":
                raise WorkbenchInputError("Unknown diff scope")
            turn = (self.history.get_turn(turn_id) if turn_id
                    else self.history.boundary_turn(self._session.id, latest=True))
            if not turn or turn.session_id != self._session.id:
                return "No turn selected"
            self.operations.workspace_actor(renew=True)
            # Volatile patches can contain protected bytes. The saved projection
            # is authoritative for durable history and expires under Host policy.
            patch = self.history.load_patch(turn.id)
            if patch is None:
                if turn.id in self._baseline:
                    before = self._baseline[turn.id]
                    result = self._evidence.patch(turn, self._scope(turn.pid), before, self._capture(before))
                    patch = (result.text, result.flow)
                else:
                    return "Turn changes unavailable (baseline missing or content not retained)"
            return self._display(*patch)

    def _display_input(self, message: ProcessMessage) -> str:
        flow = user_flow(message)
        text = message.body
        human = self.config.runtime.default_human
        destination = DataSink(f"human:{human}:tui", trust_identity=f"human:{human}:{self.config.runtime.terminal_channel}")
        try:
            actor = self.operations.actor_pid
            receipt = _fingerprint(actor, message.message_id, text, json.dumps(flow.to_dict(), sort_keys=True))
            if receipt in self._shown_inputs and self._classify(sink=destination, context=flow) == DataFlowOutcome.ALLOW:
                self._require_cap(actor, f"human:{human}", "write", consume=False)
                return text
            shown = self._display(text, flow)
            self._shown_inputs.add(receipt)
            return shown
        except (CapabilityDenied, HumanApprovalRequired):
            return "Protected input"

    def _card(self, view: dict[str, Any], *, remember: bool = True) -> dict[str, Any] | None:
        if view["status"] != "pending" or view["payload"].get("release_required"):
            return None
        kind = view["payload"].get("type")
        if kind == "output":
            return None
        prompt, _, detail = request_prompt(view).partition("\n")
        if kind == "question":
            choices = [("answer", "Answer"), ("reject", "Decline")]
        elif kind == "permission_request":
            choices = [("ask_each_time", "Ask each time"), ("always_allow", "Always allow"),
                       ("reject", "Deny"), ("always_deny", "Always deny")]
        else:
            choices = [("approve", "Approve"), ("reject", "Reject")]
        token = _fingerprint(self._session.id, view["request_id"], str(view["revision"]),
                             str(view.get("preview_sha256")), prompt, detail)
        if remember:
            self._cards[token] = view
        return {"id": token, "request_id": view["request_id"], "prompt": prompt, "detail": detail,
                "choices": [{"id": key, "label": label} for key, label in choices],
                "allow_answer": kind == "question"}

    def respond(self, request_id: str, choice: str, answer: str = "") -> None:
        with self._guard:
            self._require_trust()
            view = self._cards.get(request_id)
            if view is None:
                raise WorkbenchInputError("Request changed; review its current card")
            card = self._card(view, remember=False)
            if not card or card["id"] != request_id or choice not in {c["id"] for c in card["choices"]}:
                raise WorkbenchInputError("Invalid or stale decision")
            current = self.presentation.view(view["request_id"], pending_only=True)
            current_card = self._card(current, remember=False)
            if not current_card or current_card["id"] != request_id:
                raise WorkbenchInputError("Request changed; review its current card")
            self.presentation.respond(
                view, approved=choice not in {"reject", "always_deny"},
                policy=choice if choice in {"ask_each_time", "always_allow", "always_deny"} else None,
                answer=answer if choice == "answer" else None,
            )
            self._cards.pop(request_id, None)
            pending = self.history.pending_commands(self._session.id)
            command = next((c for c in pending if c.request_id == view["request_id"]), None)
            turn = self._current_turn(self._session.id)
            if turn and view["pid"] in self._scope(turn.pid):
                self._record_answer(turn, view, choice, answer)
                self._schedule(turn.id)
        if command:
            self.operations.resume_command(command.id)

    def _record_answer(self, turn: Turn, view: dict[str, Any], choice: str, answer: str) -> None:
        """Products keep the model's clarifying question with the user's reply, in order."""
        question = view["payload"].get("question")
        if view["payload"].get("type") == "question" and isinstance(question, str):
            replied = choice == "answer"
            self._turn_input(turn, "answer" if replied else "decline", answer if replied else "", prompt=question)

    def tool_detail(self, operation_id: str) -> str:
        with self._guard:
            self._require_trust()
            entry = self._feedback.read(self._session.id, operation_id)
            if entry is None:
                return "Tool result unavailable"
            status, text, flow = entry
            try:
                displayed = self._display(f"{status}\n{text}", flow)
            except HumanApprovalRequired as exc:
                self._detail_releases[operation_id] = exc.request_id
                return "Protected tool result"
            except CapabilityDenied:
                return "Protected tool result"
            self._detail_releases.pop(operation_id, None)
            return displayed

    def _refs(self, turn: Turn) -> dict[str, list[str]]:
        refs = defaultdict(list)
        for kind, key in self.history.refs(turn.id):
            refs[kind].append(key)
        return refs

    def _turn_views(self, turn: Turn, pid: str, refs: dict[str, list[str]], *, outputs_only: bool = False):
        if "sealed_at" in refs:
            requests = self._evidence.sealed_requests(turn, pid, refs)
        else:
            requests = self._human.list(pid, limit=self.config.gui.snapshot_collection_max_items)
        for request in requests:
            if request is None or request.pid != pid or request.created_at < turn.created_at:
                continue
            pending = request.status.value == "pending"
            if pending:
                if outputs_only or request.payload.get("type") == "output":
                    continue
            elif not (is_committed_output(request) and (
                    self.config.llm.persist_full_io or request.created_at >= self._connected_at)):
                continue
            key = request.request_id
            view = self.presentation.view(key, pending_only=pending)
            yield view
            if not outputs_only and view["payload"].get("release_required"):
                yield from self._linked_release_views(view)

    def _linked_release_views(self, view: dict[str, Any]):
        # A policy change can create a release after the turn was sealed.
        release_id = view.get("release_request_id")
        release = self._human.requests.get(release_id) if release_id else None
        if (release and release.pid == view["pid"] and release.status.value == "pending"
                and release.payload.get("type") == "data_release_approval"):
            candidate = self.presentation.view(release_id, pending_only=True)
            if candidate.get("release_for_request_id") == view["request_id"]:
                yield candidate

    def _tool_items(self, pid: str, turn: Turn, refs: dict[str, list[str]]) -> list:
        items = []
        for op in self._evidence.operations(turn, pid, refs):
            if op.kind.value not in {"tool_call", "llm_request"}:
                continue
            terminal = op.state.value == "terminal"
            detail = terminal and op.name in {"tool.run_shell_command", "tool.edit_text_file"}
            status = op.outcome.value if terminal else op.state.value
            row = {"id": op.operation_id, "kind": "tool", "turn_id": turn.id,
                   "title": "Model request" if op.kind.value == "llm_request" else op.name,
                   "text": "completed" if detail and status == "succeeded" else status, "has_detail": detail}
            if detail:
                row["detail_ready"] = self._feedback.is_live(turn.session_id, op.operation_id)
                if release_id := self._detail_releases.get(op.operation_id):
                    release = self._human.requests.get(release_id)
                    if release and release.status.value == "approved":
                        row["detail_release"] = release_id
            items.append((op.started_at, row))
        return items

    def _turn_items(
        self, turn: Turn, number: int, items: list, cards: list,
    ) -> None:
        def item(key: str, kind: str, text: str, time: str, title: str = "") -> None:
            items.append((time, {"id": key, "kind": kind, "turn_id": turn.id, "title": title, "text": text}))

        if not turn.pid or turn.status in _UNAVAILABLE:
            item(turn.id, "status", turn.status, turn.created_at)
            return
        p = self._processes.get(turn.pid)
        inputs = self._inputs(turn)
        for message in inputs:
            item(message.message_id, "user", self._display_input(message), message.created_at)
        if not inputs:
            item(turn.id, "status", "Earlier input is unavailable", turn.created_at)
        refs = self._refs(turn)
        for pid in self._scope(turn.pid):
            for view in self._turn_views(turn, pid, refs):
                payload = view["payload"]
                if view["status"] == "delivered" and payload.get("type") == "output":
                    text = payload.get("message")
                    if not isinstance(text, str):
                        text = "Protected or unavailable output"
                    item(view["request_id"], "assistant", text, view["created_at"])
                elif card := self._card(view):
                    cards.append(card)
            items.extend(self._tool_items(pid, turn, refs))
        reason = f" · waiting for {p.wait_state.kind}" if p.wait_state is not None else ""
        status = self._notes.get(turn.id, p.status.value + reason)
        if turn.status in _FINISHED:
            status = turn.status
        if turn.status == "killed" and budget_stopped(p):
            status = budget_summary(p)
        elif stop := next((_STOP_REASONS[r] for r in refs.get("stop_reason", []) if r in _STOP_REASONS), None):
            status = stop
        elif turn.status == ProcessStatus.FAILED.value and (hint := self.failure_hint(turn.pid)) is not None:
            status = f"failed · {getattr(hint, 'category', 'unknown')}"
        item(f"state:{turn.id}", "status", f"Turn {number} · {status}", refs.get("sealed_at", [p.updated_at])[0])

    def _title(self, session_id: str) -> str | None:
        """The first line of a session's first input, when the terminal Sink may show it."""
        first = self.history.boundary_turn(session_id, latest=False)
        if not first or not first.pid or first.status in _UNAVAILABLE:
            return None
        messages = self._inputs(first)
        human = self.config.runtime.default_human
        sink = DataSink(f"human:{human}:tui", trust_identity=f"human:{human}:{self.config.runtime.terminal_channel}")
        if not messages or self._classify(sink=sink, context=user_flow(messages[0])) != DataFlowOutcome.ALLOW:
            return None
        lines = self._display_input(messages[0]).splitlines()
        return lines[0][:self.config.tools.message_subject_max_chars] if lines and lines[0] else None

    def _usage(self, turn: Turn | None) -> dict[str, int] | None:
        """Model use by the process tree serving the latest turn, which follow-up turns share."""
        if not turn or not turn.pid or turn.status in _UNAVAILABLE:
            return None
        try:
            # The runtime charges descendant usage to each ancestor, including this root.
            usage = self._processes.get(turn.pid).resource_usage
        except NotFound:
            return None
        return {"calls": usage.llm_calls, "tokens": usage.llm_total_tokens}

    def set_theme(self, theme: str) -> None:
        """Remember a display theme for this project; the name is never interpreted as a path."""
        if not isinstance(theme, str) or not TUI_THEME_PATTERN.fullmatch(theme):
            raise WorkbenchInputError("Unknown theme")
        with self._guard:
            self.history.set_theme(theme)

    def session_choices(self) -> list[dict[str, Any]]:
        """Only opening the picker projects titles belonging to other sessions."""
        with self._guard:
            trusted = self.operations.trusted
            sessions = []
            for session in self.history.sessions():
                title = (self._title(session.id) if trusted else None) or session.created_at[:16].replace("T", " ")
                sessions.append({"id": session.id, "title": title, "created_at": session.created_at,
                                 "current": session.id == self._session.id})
            return sessions

    def _page(self) -> HistoryPage:
        cursors = self._page_cursors.get(self._session.id)
        return self.history.page(self._session.id, self.config.gui.tui_history_page_size,
                                 cursors[-1] if cursors else None)

    def page_history(self, direction: str) -> None:
        with self._guard:
            session_id = self._session.id
            size = self.config.gui.tui_history_page_size
            # None denotes the live tail, including when retracing a visit to older pages.
            cursors = self._page_cursors.get(session_id, [None])
            if direction == "latest":
                cursors = [None]
            elif direction == "first":
                cursors = [self.history.page_end(session_id, size)]
            elif direction == "newer":
                if len(cursors) > 1:
                    cursors.pop()
                elif cursors[-1] is not None:
                    # A direct jump to the start has no newer pages to retrace.
                    cursors = [self.history.page_end(session_id, size, cursors[-1])]
            elif direction == "older":
                page = self._page()
                if not page.has_older:
                    return
                first = page.entries[0]
                cursors.append((first.created_at, first.id))
            else:
                raise WorkbenchInputError("Unknown transcript page direction")
            if cursors[-1] is None:
                self._page_cursors.pop(session_id, None)
            else:
                self._page_cursors[session_id] = cursors

    def _pending_page_cards(self, last: Turn | None, visible_turns: list[Turn]) -> Iterator[dict[str, Any]]:
        session_id = self._session.id
        # Pending decisions remain reachable while a different history page is visible.
        pids = {
            r.pid for r in self.history.pending_commands(session_id)
            if r.pid and self.operations.owns_command(r)
        }
        if last and last not in visible_turns and last.pid and last.status not in _FINISHED:
            pids.update(self._scope(last.pid))
        for pid in sorted(pids):
            for view in self.presentation.views(pid, pending_only=True):
                if card := self._card(view):
                    yield card
        actor = self.operations.existing_actor_pid
        if actor is not None and self._display_session:
            for view in self.presentation.views(actor, pending_only=True):
                if self._display_session.get(view["request_id"]) == session_id:
                    if card := self._card(view):
                        yield card

    def _page_items(
        self, page: HistoryPage, turns: list[Turn], last: Turn | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        dated: list[tuple[str, dict[str, Any]]] = []
        cards: list[dict[str, Any]] = []
        for i, turn in enumerate(turns, page.preceding_turns + 1):
            self._turn_items(turn, i, dated, cards)
        for record in page.entries:
            if isinstance(record, Command):
                result = self.operations.command_result(record)
                dated.append((record.created_at, {
                    "id": record.id, "kind": "command", "title": result.status,
                    "text": result.text or result.status, "exit_code": result.exit_code,
                }))
        cards.extend(self._pending_page_cards(last, turns))
        unique_cards = {card["id"]: card for card in cards}
        return [row for _, row in sorted(dated, key=lambda pair: pair[0])], list(unique_cards.values())

    def _status(self, last: Turn | None, trusted: bool) -> str:
        """The latest turn's state, with the action that resolves an interruption."""
        if not last:
            return "ready"
        if not last.pid or last.status in _UNAVAILABLE:
            return last.status
        process = self._processes.get(last.pid)
        if last.status not in _FINISHED:
            if trusted and self._can_retry_model(process):
                if note := self._notes.get(last.id):
                    return note
                hint = self.failure_hint(last.pid)
                category = getattr(hint, "category", None)
                if category and category != "unknown":
                    return f"{MODEL_RETRY_NOTICE} ({category})"
                return MODEL_RETRY_NOTICE
            return self._notes.get(last.id, process.status.value)
        if budget_stopped(process):
            return budget_summary(process)
        if last.status == _AWAITING and not self._parked_pid(last):
            return "Input wait changed · /restart <new task>"
        return last.status

    def _missing_key_env(self, profile_id: str, key_env: str) -> str | None:
        """The API-key variable a profile still needs; Host-injected clients need none."""
        if os.environ.get(key_env, "").strip() or self._profiles.has_host_client(profile_id):
            return None
        return key_env

    def snapshot(self) -> dict[str, Any]:
        with self._guard:
            trusted = self.operations.trusted
            session = self._session
            page = self._page()
            turns = [entry for entry in page.entries if isinstance(entry, Turn)]
            last = self.history.boundary_turn(session.id, latest=True)
            self._cards.clear()
            items, cards = self._page_items(page, turns, last) if trusted else ([], [])
            models = [
                {"id": key, "label": f"{key} · {profile.model}" if profile.model else key,
                 "missing_env": self._missing_key_env(key, profile.api_key_env)}
                for key, profile in sorted(self.config.llm.profiles.items())
            ]
            status = self._status(last, trusted)
            started = last
            if last and last.status == "not_started":
                started = self.history.boundary_turn(session.id, latest=True, skip_not_started=True)
            active_id = started.id if started and started.pid and started.status not in _FINISHED else None
            state = {
                "project": str(self.history.workspace), "trusted": trusted,
                "session_id": session.id, "model": session.profile_id, "models": models,
                "status": status, "has_history": bool(page.entries), "has_older": page.has_older,
                "has_newer": session.id in self._page_cursors,
                "active_turn_id": active_id, "busy": active_id is not None and active_id in self._scheduled,
                "items": items,
                "requests": cards,
                "turns": [{"id": turn.id, "title": f"Turn {i} · {turn.status}"}
                          for i, turn in enumerate(turns, page.preceding_turns + 1)],
                "title": self._title(session.id) if trusted else None,
                "usage": self._usage(last) if trusted else None,
                "usage_reported": None,
                "failure_hint": self._failure_view(last) if trusted else None,
                "theme": self.history.theme,
            }
        if trusted:
            state["usage_reported"] = self._usage_reported(last)  # Outside the lock that turn workers take.
        return state

    def _usage_reported(self, turn: Turn | None) -> dict[str, int] | None:
        """Provider-reported usage of the latest turn's root; each poll reads only newly recorded calls."""
        if not turn or not turn.pid or turn.status in _UNAVAILABLE:
            return None
        with self._usage_lock:
            fold = self._usage_folds.get(turn.pid)
            if fold is None:
                fold = self._usage_folds[turn.pid] = _UsageFold(self.config.llm.call_record_hard_limit)
            try:
                observed_at = utc_now()  # Before the process read: a later call starts after it.
                process = self._processes.get(turn.pid)
                return fold.update(process, observed_at, partial(self._query_llm_calls, turn.pid))
            except (LibOSError, ValueError):
                return dict(fold.totals)

    def _failure_view(self, turn: Turn | None) -> dict[str, Any] | None:
        """Student-facing guidance for the latest turn's model failure, when classified."""
        if not turn or not turn.pid or turn.status in _UNAVAILABLE:
            return None
        try:
            process = self._processes.get(turn.pid)
        except NotFound:
            return None
        if process.status not in {ProcessStatus.FAILED, ProcessStatus.PAUSED}:
            return None
        hint = self.failure_hint(turn.pid)
        if hint is None:
            return None
        return {"category": getattr(hint, "category", "unknown"), "retryable": bool(getattr(hint, "retryable", False)),
                "zh": getattr(hint, "zh", ""), "en": getattr(hint, "en", "")}
