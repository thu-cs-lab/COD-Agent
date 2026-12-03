"""Fixtures and keyboard helpers for Textual interaction tests."""
import asyncio
from copy import deepcopy
import hashlib
import json
from typing import Any

from textual.message import Message
from textual.pilot import Pilot
from textual.widgets import Button
from textual.worker import Worker

from agent_libos.api.tui.workspace import FileChoices
from agent_libos.config import DEFAULT_CONFIG


async def press_button_and_wait(pilot: Pilot, button: Button, worker_name: str) -> None:
    """Press Enter and wait for the worker dispatched by that button."""
    app = pilot.app
    started = asyncio.get_running_loop().create_future()

    def observe(message: Message) -> None:
        if isinstance(message, Worker.StateChanged) and message.worker.name == worker_name and not started.done():
            started.set_result(message.worker)

    app.message_signal.subscribe(app, observe, immediate=True)
    try:
        app.screen.set_focus(button)
        assert app.focused is button
        await pilot.press("enter")
        worker = await asyncio.wait_for(started, timeout=30)
        await worker.wait()
    finally:
        app.message_signal.unsubscribe(app)


class WorkbenchFixture:
    config = DEFAULT_CONFIG

    def __init__(self) -> None:
        self.state: dict[str, Any] = {
            "project": "/tmp/示例", "trusted": True, "model": "local", "status": "ready",
            "session_id": "one", "sessions": [{"id": "one", "title": "First"}],
            # The selected model is ready; "keyed" lacks its credential variable.
            "models": [{"id": "local", "label": "Local", "missing_env": None},
                       {"id": "keyed", "label": "Keyed", "missing_env": "TEST_KEY"}],
            "items": [], "requests": [], "turns": [],
        }
        self.sent: list[tuple[str, str]] = []
        self.decisions: list[tuple[str, str, str]] = []

    def snapshot(self) -> dict[str, Any]:
        return deepcopy(self.state)

    def begin_close(self) -> None:
        pass

    def submit(self, text: str, *, request_id: str) -> None:
        self.sent.append((text, request_id))
        self.state["items"].append({"id": "u", "kind": "user", "text": text})
        self.state["items"].append({"id": "t", "kind": "tool", "title": "read_file", "text": "file read"})

    def set_trust(self, enabled: bool) -> None:
        self.state["trusted"] = enabled

    def file_choices(self, query: str) -> FileChoices:
        paths = [p for p in ["src/parser.py", "src/中文 file.py"] if query in p]
        return {"paths": paths, "truncated": False}

    def diff(self, scope: str, turn_id: str | None = None) -> str:
        return f"{scope} {turn_id}\n+new\n-old"

    def respond(self, request_id: str, choice: str, answer: str) -> None:
        self.decisions.append((request_id, choice, answer))
        self.state["requests"] = []

    def session_choices(self) -> list[dict[str, str]]:
        return self.state["sessions"]

    def select_session(self, session_id: str) -> None:
        self.state["session_id"] = session_id

    def select_model(self, model_id: str) -> None:
        self.state["model"] = model_id


def shell_approval_request(
    argv: list[str], *, cwd: str = ".", workspace_root: str = "/work/lab", request_id: str = "approval-1",
    sensitivity: str = "normal",
) -> dict[str, Any]:
    """A workbench card for a shell approval, shaped like the controller's ``_card``.

    The detail is the Host's canonical preview as ``presentation.request_prompt``
    prints it (indented JSON, then its SHA-256), so it spans well over 40 lines.
    The resource and the arguments go through the Host's own projections.
    """
    from agent_libos.semantic.preview import build_host_argument_projection, build_host_resource_projection

    resource = f"shell:{argv[0]}"
    projection = build_host_argument_projection(
        action_id="shell.run", resource=resource,
        context={"operation": "shell.run", "argv": argv, "cwd": cwd, "workspace_root": workspace_root,
                 "timeout_s": 120},
    )
    resource_display, resource_sha256 = build_host_resource_projection(
        resource=resource, action_id="shell.run", sensitivity=sensitivity,
    )
    preview = {
        "schema_version": 1, "request_id": request_id, "revision": 1, "pid": "pid_tutor",
        "action_id": "shell.run", "resource_display": resource_display, "resource_sha256": resource_sha256,
        "rights": ["execute"], "effect_id": "shell.run", "canonical_args_sha256": "2" * 64,
        "argument_projection": projection.to_dict(), "target_state_sha256": None, "risk": "high",
        "source_labels": {"confidentiality": "internal", "integrity": "model", "provenance": ["model"]},
        "expires_at": None,
    }
    text = json.dumps(preview, ensure_ascii=False, indent=2, sort_keys=True)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return {"id": f"{request_id}@1", "request_id": request_id, "prompt": "Operation approval",
            "detail": f"{text}\nSHA-256  {digest}",
            "choices": [{"id": "approve", "label": "Approve"}, {"id": "reject", "label": "Reject"}],
            "allow_answer": False}
