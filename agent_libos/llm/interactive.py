"""Host selection of the coding process attached to a live human input channel."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from agent_libos.config.defaults import is_coding_image
from agent_libos.llm.client import LLMTransientError
from agent_libos.models import AgentProcess, MaterializedContext, MessageProcessWait, ProcessStatus


class ProjectGuidanceHook(Protocol):
    """Host observations used when selecting and delivering coding-process input."""

    def root(self, pid: str) -> bool: ...
    def scoped_revision(self, pid: str) -> object | None: ...
    def pending_review(self, pid: str) -> set[str]: ...
    def current_versions(self, pid: str, context: MaterializedContext) -> dict[str, str] | None: ...
    def record_model_delivery(self, pid: str, refs: Iterable[str], messages: list[dict[str, Any]],
                              *, guide_digests: dict[str, tuple[str, str]] | None = None) -> None: ...


LEGACY_INTERACTIVE_SUFFIX = (
    "\n\nHost interactive completion contract: finish each user turn by reporting the result "
    "and asking what to do next via human_output, then block in receive_process_messages "
    "using the Host input filters below. The image's terminal review and exit sequence "
    "applies only when the human explicitly asks to end the session."
)

ATTACHED_MODE = "Host completion mode: interactive"
ONE_SHOT_MODE = "Host completion mode: one-shot"
CODING_COMPLETION_CONTRACT = (
    "The Host sets the completion mode on the final line of each process snapshot. "
    f"With '{ATTACHED_MODE}', completing a request keeps this process alive: "
    "report the result and ask what to do next with human_output, then block in "
    "receive_process_messages using the Host's input filters. The image's terminal "
    "review and process_exit sequence applies only when the human explicitly ends the session. "
    f"With '{ONE_SHOT_MODE}', follow the image's terminal review and exit sequence "
    "when the goal is complete."
)


DIAGNOSE_POSTURE = "diagnose"
"""Image metadata ``interactive_posture`` value for read-only troubleshooting tutors."""


def interactive_posture(image: Any) -> str | None:
    """Return the attached-conversation posture an image declares, if any."""
    metadata = getattr(image, "metadata", None)
    value = metadata.get("interactive_posture") if isinstance(metadata, dict) else None
    return value if isinstance(value, str) else None


@dataclass(frozen=True)
class CodingConversation:
    pid: str
    human: str
    channel: str
    boundary: AbstractContextManager
    workspace_tools: bool
    host_context: Callable[[], str | None] | None = None

    def instruction(self, posture: str | None = None) -> str:
        receive = json.dumps({"sender": f"human:{self.human}", "channel": self.channel,
                              "block": True, "include_acked": False, "ack": True})
        if posture == DIAGNOSE_POSTURE:
            text = self._diagnose_instruction(receive)
        else:
            text = self._coding_instruction(receive)
        return text + self._host_context_text()

    def _host_context_text(self) -> str:
        if self.host_context is None:
            return ""
        try:
            context = self.host_context()
        except Exception:  # Host context is advisory; never block a model call on it.
            return ""
        if not context or not context.strip():
            return ""
        return ("\n\nHost context for this turn (written by the Host application, not by the user; "
                "it is current state, not a new request):\n" + context.strip())

    def _diagnose_instruction(self, receive: str) -> str:
        return (
            "Host interactive completion contract for this turn. Treat the initial goal as the first request and "
            "each new human message as the current request. You are a troubleshooting tutor: the user's project "
            "files are read-only evidence, and only paths under .cod-agent/work/ may be written (diagnostic "
            "harnesses, notes, simulation outputs). Reproduce or inspect with the visible course tools, narrow the "
            "problem to the first point where observed behavior diverges from the expected behavior, and explain "
            "the cause with evidence (file:line, log line, waveform time, course document link). Do not write, "
            "rewrite or paste replacement code for the user's lab deliverables; say what to check and why, and "
            "let the user make the fix. Keep tool use proportional to the question: a focused question needs a "
            "few targeted reads, not a survey of the repository, and an answer you already gave does not need "
            "to be re-derived. When finished, use human_output with its default output channel to give the "
            "diagnosis in the user's language, separating confirmed facts from hypotheses, and suggest the next "
            "check. Send that answer once: after human_output has delivered it, the next action is "
            "receive_process_messages, not a revised or repeated answer. Call receive_process_messages with "
            "exactly " + receive + ". "
            "Work on returned messages. Let an empty mailbox block. For clarification use ask_human "
            f"with human={json.dumps(self.human)}. Only when the user explicitly ends the session perform the "
            "cumulative completion review and call process_exit."
        )

    def _coding_instruction(self, receive: str) -> str:
        workspace = (
            "For a focused change, use the coding workspace tools to find matching files, read just the "
            "lines around a match, and edit the observed version. "
            if self.workspace_tools else ""
        )
        return (
            "Host interactive completion contract for this turn. Treat the initial goal as the first request and each "
            f"new human message as the current request. {workspace}"
            "For a small follow-up, the previous messages and tool receipts are sufficient to track the work. "
            "Run the verification command specified by the user "
            "or applicable repository guidance directly with run_shell_command; its approval card "
            "handles permission. Use the observed failure and the check after the last edit as "
            "verification evidence. When finished, use human_output with its default output channel to summarize "
            "the changes and actual verification results, and ask what to do next in the user's language. "
            "Then call receive_process_messages with exactly " + receive + ". "
            "Work on returned messages. Let an empty mailbox block. For clarification use ask_human "
            f"with human={json.dumps(self.human)}. Use normal command approvals. Only when the user explicitly "
            "ends the session perform the cumulative completion review and call process_exit."
        )


_current: ContextVar[CodingConversation | None] = ContextVar("interactive_coding", default=None)


class InteractiveModelCallNotStarted(LLMTransientError):
    """The workbench detached before any provider dispatch."""


class InteractiveModelCalls:
    """Interrupt a workbench's pending model requests at detach, preserving its processes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._closed = False
        self._calls: dict[Callable[[], None], asyncio.AbstractEventLoop] = {}

    @contextmanager
    def attached(self) -> Iterator[None]:
        token = _model_calls.set(self)
        try:
            yield
        finally:
            _model_calls.reset(token)

    def interrupt(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for cancel, loop in self._calls.items():
                loop.call_soon_threadsafe(cancel)

    @property
    def detached(self) -> bool:
        with self._lock:
            return self._closed

    @contextmanager
    def request(self) -> Iterator[None]:
        task = asyncio.current_task()
        assert task is not None

        def cancel() -> None:
            # The model may have answered before the loop received the
            # callback. Never interrupt a subsequent tool or settlement.
            with self._lock:
                if cancel in self._calls:
                    task.cancel()

        with self._lock:
            if self._closed:
                raise InteractiveModelCallNotStarted("Workbench detached before model selection")
            self._calls[cancel] = asyncio.get_running_loop()
        try:
            yield
        except asyncio.CancelledError as exc:
            if self._closed:
                raise LLMTransientError("Workbench detached during model selection") from exc
            raise
        finally:
            with self._lock:
                del self._calls[cancel]


_model_calls: ContextVar[InteractiveModelCalls | None] = ContextVar("interactive_model_calls", default=None)


def interactive_model_request() -> AbstractContextManager:
    calls = _model_calls.get()
    return calls.request() if calls is not None else nullcontext()


def interactive_attachment() -> InteractiveModelCalls | None:
    """Return the Host that owns input and detach for the current execution."""
    return _model_calls.get()


def coding_root(process: AgentProcess, coding_image: str) -> bool:
    return is_coding_image(process.image_id, coding_image) and process.parent_pid is None and process.task_run_id is None


def workspace_coding_process(process: AgentProcess, coding_image: str) -> bool:
    """Older stores can bind the same coding image ID to its original tool table."""
    return is_coding_image(process.image_id, coding_image) and {
        "glob_files", "grep_files", "read_file_lines", "edit_text_file",
    }.issubset(process.tool_table)


@contextmanager
def interactive_coding(process: AgentProcess, coding_image: str, human: str, channel: str,
                       boundary: AbstractContextManager | None = None, *,
                       host_context: Callable[[], str | None] | None = None) -> Iterator[None]:
    selected = CodingConversation(process.pid, human, channel, boundary or nullcontext(),
                                  workspace_coding_process(process, coding_image), host_context)
    token = _current.set(selected if coding_root(process, coding_image) else None)
    try:
        yield
    finally:
        _current.reset(token)


def conversation_for(pid: str) -> CodingConversation | None:
    active = _current.get()
    return active if active and active.pid == pid else None


def waiting_for_input(process: AgentProcess, human: str, channel: str) -> bool:
    wait = process.wait_state
    if process.status != ProcessStatus.WAITING_EVENT or not isinstance(wait, MessageProcessWait):
        return False
    selected = {key: val for key, val in wait.filters.items() if val is not None}
    return selected == {"sender": f"human:{human}", "channel": channel}


def budget_stopped(process: AgentProcess) -> bool:
    return getattr(process.outcome, "code", None) == "resource_limit_exceeded"


def budget_summary(process: AgentProcess) -> str:
    usage = process.resource_usage
    return f"Budget exhausted ({usage.llm_calls} calls, {usage.llm_total_tokens} tokens) · /restart <new task>"
