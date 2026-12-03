"""COD-Agent product composition: tutor image, per-turn authority, Host context and usage log."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_libos import Runtime
from agent_libos.api.tui.errors import WorkbenchInputError
from agent_libos.llm.client import LLMCompletion, LLMTransientError
from agent_libos.substrate import LocalResourceProviderSubstrate

import cod_agent.config as cod_config
from cod_agent.config import TUTOR_IMAGE_ID, build_config
from cod_agent.image import BASE_TOOLS, build_tutor_image
from cod_agent.labs import ProjectState
from cod_agent.paths import USAGE_LOG
from cod_agent.product import CodAgentProduct
from cod_agent.settings import ModelSettings, Settings
from cod_agent.usage_log import read_entries, render_markdown

_TIMEOUT_S = 300 if os.name == "nt" else 120


class _TutorModel:
    """Scripted tutor: one denied write, one scratch write, an answer, then wait."""

    def __init__(self, human: str, answer: str) -> None:
        self.prompts: list[str] = []
        self.tool_names: list[set[str]] = []
        self.results: list[str] = []
        self.steps = [
            ("write_text_file", {"path": "alu.sv", "content": "module alu; /* rewritten */ endmodule\n"}),
            ("write_text_file", {"path": ".cod-agent/work/notes.md", "content": "first X at 120ns\n"}),
            ("human_output", {"message": answer}),
            ("receive_process_messages", {"sender": f"human:{human}", "channel": "tui", "block": True,
                                          "include_acked": False, "ack": True}),
        ]

    def complete_action(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMCompletion:
        self.prompts.append(json.dumps(messages, ensure_ascii=False))
        self.tool_names.append({tool["function"]["name"] for tool in tools})
        assert self.steps, "tutor script exhausted"
        name, args = self.steps.pop(0)
        return LLMCompletion(content="", tool_calls=[{
            "id": f"tutor-{len(self.prompts)}", "name": name, "arguments": json.dumps(args),
        }])


@contextmanager
def _tutor(project: Path, state: Path, settings: Settings,
           **gui: Any) -> Iterator[tuple[Any, Runtime, CodAgentProduct]]:
    from agent_libos.api.tui.controller import Workbench
    from agent_libos.api.tui.history import History

    config = build_config(settings)
    if gui:
        config = replace(config, gui=replace(config.gui, **gui))
    db = state / "runtime.sqlite"
    substrate = LocalResourceProviderSubstrate(project)
    substrate.human.output_sink = lambda _message: None
    runtime = Runtime.open(db, substrate=substrate, config=config)
    product = CodAgentProduct(project, settings)
    try:
        product.on_runtime_open(runtime)
        history = History(project, db, state_dir=state / "tui", config=config, runtime=runtime)
        try:
            bench = Workbench(runtime, history, product=product)
            try:
                yield bench, runtime, product
            finally:
                bench.close()
        finally:
            history.close()
    finally:
        runtime.close()


def _settings() -> Settings:
    return Settings(model=ModelSettings(provider="deepseek", base_url="https://api.deepseek.com",
                                        model="deepseek-chat", context_window=65_536))


def _wait_idle(bench: Any) -> dict[str, Any]:
    deadline = time.monotonic() + _TIMEOUT_S
    while True:
        state = bench._worker.submit(bench.snapshot).result(timeout=_TIMEOUT_S)
        if state["turns"] and not state["busy"]:
            return state
        if time.monotonic() > deadline:
            pytest.fail(f"tutor turn did not settle: {state!r}")
        time.sleep(0.05)


def _until_state(bench: Any, condition: Any, *, timeout: float = _TIMEOUT_S) -> dict[str, Any]:
    """Poll snapshots from the test thread; the turn worker may be busy driving the turn."""
    deadline = time.monotonic() + timeout
    while True:
        state = bench.snapshot()
        if condition(state):
            return state
        if time.monotonic() > deadline:
            pytest.fail(f"workbench did not reach the expected state: {state!r}")
        time.sleep(0.05)


@pytest.mark.timeout(2 * _TIMEOUT_S)
def test_tutor_turn_reads_only_writes_scratch_and_is_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    project = tmp_path / "lab"
    project.mkdir()
    (project / "alu.sv").write_text("module alu; endmodule\n", encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    ProjectState(project).set_lab("lab3")
    answer = "诊断：第一个 X 出现在 120ns 的 ack 信号上。"

    with _tutor(project, state, _settings()) as (bench, runtime, product):
        assert runtime.image_registry.registered_image(TUTOR_IMAGE_ID) == build_tutor_image(runtime.config)
        bench.set_trust(True)
        assert (project / ".cod-agent" / ".gitignore").read_text(encoding="utf-8").strip().endswith("*")
        model = _TutorModel(runtime.config.runtime.default_human, answer)
        runtime.llm.client = model
        bench.submit("lab3 仿真卡住了，帮我看看 alu.sv", request_id="tutor-q1")
        snapshot = _wait_idle(bench)

        assert answer in [item["text"] for item in snapshot["items"]]
        assert not model.steps
        # Tools: directly visible course table, no generic shell or process-message reads.
        visible = model.tool_names[0]
        assert {"read_file_lines", "grep_files", "edit_text_file", "human_output"} <= visible
        assert set(BASE_TOOLS) - {"process_exit"} <= visible | {"process_exit"}
        assert not {"run_shell_command", "read_process_messages", "delete_file", "spawn_child_process",
                    "activate_skill", "discover_skills"} & visible
        # Posture and Host context reach every attached model call.
        first = model.prompts[0]
        assert "troubleshooting tutor" in first
        assert "Host context for this turn" in first
        assert "Selected lab: lab3" in first
        # Lab files stay untouched; scratch writes succeed.
        assert (project / "alu.sv").read_text(encoding="utf-8") == "module alu; endmodule\n"
        assert (project / ".cod-agent" / "work" / "notes.md").read_text(encoding="utf-8") == "first X at 120ns\n"
        pid = next(p.pid for p in runtime.process.list() if p.image_id == TUTOR_IMAGE_ID)
        manifest = runtime.authority_manifests.get_for_process(pid)
        rights = {grant["resource"]: set(grant["rights"]) for grant in manifest.authorized_capabilities}
        workspace = runtime.filesystem.workspace_resource()
        assert rights[workspace] == {"read"}
        assert rights[runtime.filesystem.directory_resource_for(".cod-agent/work")] == {"read", "write", "delete"}
        assert not any("delete" in rights_ for resource, rights_ in rights.items() if resource == workspace)

    entries = [json.loads(line) for line in (project / USAGE_LOG).read_text(encoding="utf-8").splitlines()]
    # The question is recorded when it is sent, the result when the turn ends.
    assert [entry["kind"] for entry in entries] == ["input", "turn"]
    assert entries[0]["question"] == "lab3 仿真卡住了，帮我看看 alu.sv" and entries[0]["lab"] == "lab3"
    entry = entries[1]
    assert entry["question"] == "lab3 仿真卡住了，帮我看看 alu.sv"
    assert entry["answer"] == answer
    assert entry["lab"] == "lab3"
    assert entry["files_written"] == [".cod-agent/work/notes.md"]


def test_product_manifest_has_no_generic_shell_policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_libos.api.tui.product import TurnResources

    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    project = tmp_path / "lab"
    project.mkdir()
    product = CodAgentProduct(project, _settings())
    resources = TurnResources(
        human="human:local", workspace="filesystem:workspace:*", git="git:workspace",
        shell_policy={"resource": "shell:*", "rights": ["execute"], "delegable": False},
        directory=lambda path: f"filesystem:workspace:{path}/*",
    )
    manifest = product.turn_manifest(resources)
    assert manifest is not None
    resources_granted = [grant["resource"] for grant in manifest["authorized_capabilities"]]
    assert "shell:*" not in resources_granted
    assert manifest["approval_policy"] == {"requestable_capabilities": []}
    assert all(grant["delegable"] is False for grant in manifest["authorized_capabilities"])


class _ScriptedSteps:
    """Replay tool calls; an exception instance in the script is raised instead."""

    def __init__(self, steps: list[Any], *, repeat: tuple[str, dict[str, Any]] | None = None,
                 usage: dict[str, int] | None = None) -> None:
        self.steps = list(steps)
        self.repeat = repeat
        self.usage = usage
        self.prompts: list[str] = []

    def complete_action(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMCompletion:
        self.prompts.append(json.dumps(messages, ensure_ascii=False))
        assert len(self.prompts) < 40, "runaway scripted model"
        if self.steps:
            step = self.steps.pop(0)
        else:
            assert self.repeat is not None, "script exhausted"
            step = self.repeat
        if isinstance(step, BaseException):
            raise step
        name, args = step
        return LLMCompletion(content="", tool_calls=[{
            "id": f"step-{len(self.prompts)}", "name": name, "arguments": json.dumps(args),
        }], usage=dict(self.usage or {}))


def _receive(human: str) -> tuple[str, dict[str, Any]]:
    return ("receive_process_messages", {"sender": f"human:{human}", "channel": "tui", "block": True,
                                         "include_acked": False, "ack": True})


@pytest.mark.timeout(2 * _TIMEOUT_S)
def test_transient_model_failure_is_retried_automatically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    project = tmp_path / "lab"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    answer = "重试后继续：先检查复位极性。"

    with _tutor(project, state, _settings(), tui_model_auto_retries=1,
                tui_model_retry_backoff_s=(0.0,)) as (bench, runtime, _product):
        bench.set_trust(True)
        human = runtime.config.runtime.default_human
        model = _ScriptedSteps([LLMTransientError("temporary provider failure"),
                                ("human_output", {"message": answer}), _receive(human)])
        runtime.llm.client = model
        bench.submit("仿真卡住了", request_id="retry-q1")
        snapshot = _wait_idle(bench)

        assert not model.steps, "the failed request was not retried"
        assert len(model.prompts) == 3
        assert answer in [item["text"] for item in snapshot["items"]]
        assert "/retry" not in str(snapshot["status"])
        audit = runtime.uow.evidence.list_audit(action="llm.action_retryable_failure", limit=5)
        assert len(audit) == 1


@pytest.mark.timeout(2 * _TIMEOUT_S)
def test_turn_model_call_limit_warns_then_stops_the_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    project = tmp_path / "lab"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)

    with _tutor(project, state, _settings(), tui_turn_llm_call_budget=2,
                tui_turn_tool_budget=None) as (bench, runtime, _product):
        bench.set_trust(True)
        model = _ScriptedSteps([], repeat=("get_working_directory", {}))
        runtime.llm.client = model
        bench.submit("一直查下去", request_id="limit-q1")
        snapshot = _wait_idle(bench)

        # Soft limit 2 → notice from the third call; hard limit 2 + 4 stops the turn.
        assert 6 <= len(model.prompts) <= 9, len(model.prompts)
        assert "Turn budget notice" not in model.prompts[1]
        assert "Turn budget notice" in model.prompts[2]
        texts = " ".join(str(item.get("text")) for item in snapshot["items"])
        assert "model-call limit" in texts
        assert not snapshot["busy"]
        audit = runtime.uow.evidence.list_audit(action="tui.turn.limit", limit=5)
        assert [entry.decision["reason"] for entry in audit] == ["turn_llm_budget"]

    entries = [json.loads(line) for line in (project / USAGE_LOG).read_text(encoding="utf-8").splitlines()]
    turns = [entry for entry in entries if entry.get("kind") == "turn"]
    assert len(turns) == 1 and turns[0]["question"] == "一直查下去"


@pytest.mark.timeout(2 * _TIMEOUT_S)
def test_clarifying_question_and_answer_reach_the_usage_report_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    project = tmp_path / "lab"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    question = "lab3 仿真卡住了"
    clarify = "你用的是哪个仿真器？报错原文是什么？"
    reply = "Icarus，报错是 timeout"

    with _tutor(project, state, _settings()) as (bench, runtime, _product):
        bench.set_trust(True)
        human = runtime.config.runtime.default_human
        model = _ScriptedSteps([
            ("human_output", {"message": "第一部分：先确认仿真器。"}),
            ("ask_human", {"question": clarify, "human": human}),
            ("human_output", {"message": "第二部分：检查 ack。"}),
            _receive(human),
        ])
        runtime.llm.client = model
        bench.submit(question, request_id="ask-q1")
        card = _until_state(bench, lambda s: bool(s["requests"]))["requests"][0]
        assert clarify in card["prompt"]
        bench.respond(card["id"], "answer", reply)
        _wait_idle(bench)
        assert any(reply in prompt for prompt in model.prompts)

    report = render_markdown(list(read_entries(project)))
    positions = [report.find(text) for text in (question, clarify, reply, "第一部分", "第二部分")]
    assert -1 not in positions and positions == sorted(positions), report


@pytest.mark.timeout(3 * _TIMEOUT_S)
@pytest.mark.parametrize("follow_up", [False, True], ids=["first-message", "follow-up"])
def test_question_released_by_a_restart_closes_its_turn_and_stays_in_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, follow_up: bool,
) -> None:
    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    project = tmp_path / "lab"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    question = "为什么 ack 信号一直是 X？"

    with _tutor(project, state, _settings(), tui_model_auto_retries=0) as (bench, runtime, _product):
        bench.set_trust(True)
        human = runtime.config.runtime.default_human
        answered = [("human_output", {"message": "先看复位。"}), _receive(human)] if follow_up else []
        runtime.llm.client = _ScriptedSteps([*answered, LLMTransientError("connection reset by peer")])
        if follow_up:
            bench.submit("第一个问题", request_id="restart-q0")
            _wait_idle(bench)
        bench.submit(question, request_id="restart-q1")
        assert "/retry" in _wait_idle(bench)["status"]

    # Reopening (for example after /setup) releases the unretained question.
    with _tutor(project, state, _settings(), tui_model_auto_retries=0) as (bench, runtime, _product):
        model = _ScriptedSteps([])
        runtime.llm.client = model
        texts = [str(item["text"]) for item in bench.snapshot()["items"]]
        assert any("not kept after the restart" in text for text in texts), texts
        with pytest.raises(WorkbenchInputError):
            bench.retry()
        assert not model.prompts, "the model was asked to continue without the question"
        assert {p.status.value for p in runtime.process.list() if p.image_id == TUTOR_IMAGE_ID} == {"killed"}
        audit = runtime.uow.evidence.list_audit(action="tui.turn.closed", limit=5)
        assert [entry.decision["reason"] for entry in audit] == ["input_unavailable"]

    entries = list(read_entries(project))
    closed = [entry for entry in entries if entry.get("kind") == "turn"][-1]
    assert closed["status"] == "killed" and closed["question"] == question
    assert question in render_markdown(entries)


@pytest.mark.timeout(2 * _TIMEOUT_S)
def test_manual_retry_during_the_automatic_backoff_sends_the_request_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    project = tmp_path / "lab"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    answer = "手动重试后继续：先检查复位极性。"

    with _tutor(project, state, _settings(), tui_model_auto_retries=1,
                tui_model_retry_backoff_s=(60.0,)) as (bench, runtime, _product):
        bench.set_trust(True)
        human = runtime.config.runtime.default_human
        model = _ScriptedSteps([LLMTransientError("temporary provider failure"),
                                ("human_output", {"message": answer}), _receive(human)])
        runtime.llm.client = model
        bench.submit("仿真卡住了", request_id="manual-retry-q1")
        _until_state(bench, lambda s: "retrying automatically" in str(s["status"]))
        started = time.monotonic()
        bench.retry()
        assert "retrying automatically" not in str(bench.snapshot()["status"])
        snapshot = _wait_idle(bench)
        assert time.monotonic() - started < 30, "the manual retry waited for the automatic backoff"
        assert answer in [item["text"] for item in snapshot["items"]]
        assert len(model.prompts) == 3


@pytest.mark.timeout(2 * _TIMEOUT_S)
def test_idle_snapshots_do_not_reread_the_model_call_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    project = tmp_path / "lab"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}

    with _tutor(project, state, _settings()) as (bench, runtime, _product):
        bench.set_trust(True)
        human = runtime.config.runtime.default_human
        runtime.llm.client = _ScriptedSteps([("get_working_directory", {}), ("human_output", {"message": "答一"}),
                                             _receive(human)], usage=usage)
        bench.submit("第一个问题", request_id="usage-q1")
        first = _wait_idle(bench)["usage_reported"]
        assert first == {"calls": 3, "prompt_tokens": 300, "completion_tokens": 60, "total_tokens": 360,
                         "cached_tokens": 0}

        decoded: list[int] = []
        locked: list[bool] = []
        listing = bench._list_llm_calls
        paging = getattr(bench, "_query_llm_calls", None)

        def list_calls(*args: Any, **kwargs: Any) -> Any:
            records = listing(*args, **kwargs)
            decoded.append(len(records))
            return records

        def query_calls(*args: Any, **kwargs: Any) -> Any:
            locked.append(bench._guard._is_owned())
            page = paging(*args, **kwargs)
            decoded.append(len(page["records"]))
            return page

        monkeypatch.setattr(bench, "_list_llm_calls", list_calls)
        monkeypatch.setattr(bench, "_query_llm_calls", query_calls, raising=False)
        for _ in range(5):
            assert bench.snapshot()["usage_reported"] == first
        assert sum(decoded) == 0, decoded

        # A follow-up turn on the same process folds in only its own calls.
        runtime.llm.client = _ScriptedSteps([("human_output", {"message": "答二"}), _receive(human)], usage=usage)
        bench.submit("追问", request_id="usage-q2")
        second = _wait_idle(bench)["usage_reported"]
        pid = next(p.pid for p in runtime.process.list() if p.image_id == TUTOR_IMAGE_ID)
        full = bench._reported_usage(pid)
        full.pop("model", None)
        assert second == full and second["calls"] == 5
        assert locked and not any(locked), "the call history was read under the workbench lock"


@pytest.mark.timeout(3 * _TIMEOUT_S)
def test_turns_from_an_earlier_tutor_version_stay_readable_and_its_conversation_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    project = tmp_path / "lab"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    earlier = "cod-tutor:0.0.1-earlier"

    monkeypatch.setattr(cod_config, "TUTOR_IMAGE_ID", earlier)
    with _tutor(project, state, _settings()) as (bench, runtime, _product):
        assert runtime.config.runtime.coding_image_id == earlier
        bench.set_trust(True)
        human = runtime.config.runtime.default_human
        runtime.llm.client = _ScriptedSteps([("get_working_directory", {}),
                                             ("human_output", {"message": "旧版本的回答"}), _receive(human)])
        bench.submit("旧版本的问题", request_id="upgrade-q1")
        _wait_idle(bench)

    monkeypatch.setattr(cod_config, "TUTOR_IMAGE_ID", TUTOR_IMAGE_ID)
    with _tutor(project, state, _settings()) as (bench, runtime, _product):
        assert runtime.config.runtime.coding_image_id == TUTOR_IMAGE_ID
        items = bench.snapshot()["items"]
        # The earlier turn keeps its steps and says why its conversation ended.
        assert any(item["kind"] == "tool" for item in items), items
        assert any("the assistant was updated" in str(item["text"]) for item in items), items
        assert [p.status.value for p in runtime.process.list() if p.image_id == earlier] == ["killed"]
        audit = runtime.uow.evidence.list_audit(action="tui.turn.closed", limit=5)
        assert [entry.decision["reason"] for entry in audit] == ["image_updated"]
        # The next message starts a new conversation on the current tutor.
        runtime.llm.client = _ScriptedSteps([("human_output", {"message": "新版本的回答"}), _receive(human)])
        bench.submit("新版本的问题", request_id="upgrade-q2")
        after = _wait_idle(bench)
        assert "新版本的回答" in [item["text"] for item in after["items"]]
        waiting = {p.image_id for p in runtime.process.list() if p.status.value == "waiting_event"}
        assert waiting == {TUTOR_IMAGE_ID}
