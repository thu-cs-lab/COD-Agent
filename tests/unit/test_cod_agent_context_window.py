"""The smallest context window COD-Agent accepts still fits the tutor's first request."""

from __future__ import annotations

import json
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest

from agent_libos import Runtime
from agent_libos.llm.client import LLMCompletion
from agent_libos.substrate import LocalResourceProviderSubstrate

from cod_agent.config import build_config
from cod_agent.product import CodAgentProduct
from cod_agent.providers import MIN_CONTEXT_WINDOW
from cod_agent.settings import ModelSettings, Settings

_ANSWER = "先确认复位信号的极性。"


class _AnswerAtOnce:
    """Answers the first question directly, then waits for the next message."""

    def __init__(self, human: str) -> None:
        self.human = human
        self.calls = 0

    def complete_action(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMCompletion:
        self.calls += 1
        if self.calls == 1:
            name, args = "human_output", {"message": _ANSWER}
        else:
            name, args = "receive_process_messages", {"sender": f"human:{self.human}", "channel": "tui",
                                                      "block": True, "include_acked": False, "ack": True}
        return LLMCompletion(content="", tool_calls=[{"id": f"call-{self.calls}", "name": name,
                                                      "arguments": json.dumps(args)}])


def _wait_idle(bench: Any) -> dict[str, Any]:
    deadline = time.monotonic() + 60
    while True:
        state = bench._worker.submit(bench.snapshot).result(timeout=60)
        if state["turns"] and not state["busy"]:
            return state
        assert time.monotonic() < deadline, f"the turn did not settle: {state!r}"
        time.sleep(0.05)


def test_the_smallest_accepted_window_fits_the_first_question(tmp_path: Path,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_libos.api.tui.controller import Workbench
    from agent_libos.api.tui.history import History

    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    project = tmp_path / "lab"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    model_settings = ModelSettings(provider="custom", base_url="https://example.com/v1", model="m",
                                   context_window=MIN_CONTEXT_WINDOW)
    model_settings.validate()
    settings = Settings(model=model_settings)
    config = build_config(settings)
    substrate = LocalResourceProviderSubstrate(project)
    substrate.human.output_sink = lambda _message: None
    with ExitStack() as stack:
        runtime = Runtime.open(state / "runtime.sqlite", substrate=substrate, config=config)
        stack.callback(runtime.close)
        product = CodAgentProduct(project, settings)
        product.on_runtime_open(runtime)
        history = History(project, state / "runtime.sqlite", state_dir=state / "tui", config=config,
                          runtime=runtime)
        stack.callback(history.close)
        bench = Workbench(runtime, history, product=product)
        stack.callback(bench.close)
        bench.set_trust(True)
        model = _AnswerAtOnce(runtime.config.runtime.default_human)
        runtime.llm.client = model
        bench.submit("仿真卡住了，一直没有输出", request_id="q1")
        snapshot = _wait_idle(bench)
    # The tutor's instructions and tool descriptions alone take about 20K tokens;
    # a smaller window refuses every question before the model is called.
    assert model.calls >= 1, snapshot["status"]
    assert _ANSWER in [item["text"] for item in snapshot["items"]]
