"""What COD-Agent's AI-usage record keeps, and what a lab report export shows."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from agent_libos.api.tui.product import TurnFinished, TurnInput

from cod_agent.paths import SCRATCH_DIR
from cod_agent.product import CodAgentProduct
from cod_agent.settings import ModelSettings, Settings
from cod_agent.usage_log import append_turn, export_markdown, read_entries, render_markdown


def _settings() -> Settings:
    return Settings(model=ModelSettings(provider="deepseek", base_url="https://api.deepseek.com",
                                        model="deepseek-chat", context_window=65_536))


@pytest.fixture
def product(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CodAgentProduct:
    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    project = tmp_path / "lab"
    project.mkdir()
    return CodAgentProduct(project, _settings())


class _UI:
    chinese = True

    def __init__(self) -> None:
        self.notices: list[str] = []
        self.texts: list[str] = []

    def t(self, english: str, chinese: str) -> str:
        return chinese

    def notify_text(self, text: str, *, error: bool = False) -> None:
        self.notices.append(text)

    def show_text(self, title: str, text: str) -> None:
        self.texts.append(text)


def _three_labs(workspace: Path) -> None:
    append_turn(workspace, {"turn": "t1", "lab": "lab3", "question": "lab3 的问题", "answer": "a1"})
    append_turn(workspace, {"turn": "t2", "lab": "lab4", "question": "lab4 的问题", "answer": "a2"})
    append_turn(workspace, {"turn": "t3", "lab": None, "question": "没选实验时的问题", "answer": "a3"})


def test_lab_export_keeps_unlabelled_turns_and_counts_the_turns_it_leaves_out(tmp_path: Path) -> None:
    _three_labs(tmp_path)
    text = render_markdown(list(read_entries(tmp_path)), lab="lab3")
    assert "lab3 的问题" in text and "没选实验时的问题" in text and "lab4 的问题" not in text
    assert "实验：未标注实验" in text
    assert "另有 1 轮属于其他实验" in text and "不指定实验" in text
    _, count = export_markdown(tmp_path, lab="lab3")
    assert count == 2
    _, count = export_markdown(tmp_path)
    assert count == 3


def test_report_command_says_how_many_turns_of_other_labs_it_left_out(product: CodAgentProduct) -> None:
    _three_labs(product.workspace)
    ui = _UI()
    product.run_command(ui, "/report", "lab3")
    assert ui.notices[-1].startswith("已导出 2 轮记录到 .cod-agent/reports/")
    assert "另有 1 轮属于其他实验" in ui.notices[-1] and "/report" in ui.notices[-1]
    assert "没选实验时的问题" in ui.texts[-1]


def _input(turn: str, kind: str, text: str, prompt: str | None = None) -> TurnInput:
    return TurnInput(session_id="s1", turn_id=turn, kind=kind, text=text,
                     submitted_at="2026-12-03T08:00:00Z", prompt=prompt)


def _finished(turn: str, status: str, *, user_text: str = "", outputs: list[str] | None = None,
              started: datetime | None = None) -> TurnFinished:
    start = started or datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)
    return TurnFinished(session_id="s1", turn_id=turn, status=status, profile_id="cod", model="deepseek-chat",
                        user_text=user_text, outputs=outputs or [], started_at=start.isoformat(),
                        finished_at=(start + timedelta(seconds=40)).isoformat())


def test_questions_recorded_when_sent_survive_a_turn_that_ends_without_them(product: CodAgentProduct) -> None:
    product.on_turn_input(_input("t1", "message", "为什么 ack 一直是 X？"))
    product.on_turn_input(_input("t1", "decline", "", prompt="能贴一下波形吗？"))
    # After a restart the turn ends without its unretained question.
    product.on_turn_finished(_finished("t1", "killed"))
    product.on_turn_input(_input("t2", "message", "还没答完的问题"))

    entries = list(read_entries(product.workspace))
    turns = [entry for entry in entries if entry.get("kind") == "turn"]
    assert [(entry["turn"], entry["question"]) for entry in turns] == [("t1", "为什么 ack 一直是 X？")]
    report = render_markdown(entries)
    assert report.count("为什么 ack 一直是 X？") == 1
    assert "能贴一下波形吗？" in report and "（你选择了不回答）" in report
    assert "还没答完的问题" in report and "未完成" in report
    _, count = export_markdown(product.workspace)
    assert count == 2


def test_files_written_under_the_scratch_home_are_listed(product: CodAgentProduct) -> None:
    work = product.workspace / SCRATCH_DIR
    (work / "home").mkdir(parents=True)
    (work / "build").mkdir()
    (work / "home" / "notes.md").write_text("first X at 120ns\n", encoding="utf-8")
    (work / "build" / "top.v").write_text("module top; endmodule\n", encoding="utf-8")
    started = datetime.now(timezone.utc) - timedelta(seconds=20)
    product.on_turn_finished(_finished("t1", "awaiting_input", user_text="问题", outputs=["回答"], started=started))
    entry: dict[str, Any] = list(read_entries(product.workspace))[-1]
    assert entry["files_written"] == [".cod-agent/work/home/notes.md"]
