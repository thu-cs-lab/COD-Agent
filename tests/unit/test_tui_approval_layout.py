"""Approval cards: a readable summary first, buttons in view, the exact preview one toggle away."""
import asyncio

import pytest
from textual.widgets import Collapsible, Static

from agent_libos.api.tui.app import Approval, WorkbenchApp
from agent_libos.api.tui.ui_approval import card_summary
from tests.support.tui import WorkbenchFixture, press_button_and_wait, shell_approval_request


_ARGV = ["iverilog", "-g2012", "-o", ".cod-agent/work/build/sim.vvp", "src/top.sv", "tb/top_tb.sv"]


def _history(count: int) -> list[dict]:
    rows = []
    for index in range(count):
        rows.append({"id": f"u{index}", "kind": "user", "text": f"问题 {index}", "turn_id": f"t{index}"})
        rows.append({"id": f"a{index}", "kind": "assistant", "text": f"回答 {index}", "turn_id": f"t{index}"})
    return rows


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_long_operation_preview_keeps_transcript_rows_and_decision_buttons_on_screen(size) -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        request = shell_approval_request(_ARGV)
        assert request["detail"].count("\n") >= 40
        bench.state.update(has_history=True, items=_history(6), requests=[request])
        app = WorkbenchApp(bench, language="zh")
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            card = app.query_one(Approval)
            approve = next(button for button, choice in card.actions.items() if choice == "approve")
            width, height = size
            cap = max(6, height // 3)

            def assert_layout() -> None:
                dock = app.decision_dock.region
                assert 0 < dock.height <= cap
                assert app.log_view.region.height >= 3
                assert approve.region.height == 1 and dock.contains_region(approve.region)
                assert approve.region.bottom <= height and approve.region.right <= width

            assert_layout()
            # The summary line precedes the buttons; the raw preview is folded away.
            summary = card.query_one(".approval-summary", Static)
            assert str(summary.content).startswith("运行命令：iverilog -g2012")
            assert summary.region.y < approve.region.y
            details = card.query_one(Collapsible)
            assert details.collapsed and "SHA-256" in str(details.query_one(".approval-detail", Static).content)
            # Expanding the full preview keeps the dock capped and the transcript visible.
            details.collapsed = False
            await pilot.pause()
            await pilot.wait_for_scheduled_animations()
            assert app.decision_dock.region.height <= cap and app.log_view.region.height >= 3
            # Focusing the button (as Tab does) brings it back into the dock's view.
            approve.focus()
            await pilot.pause()
            await pilot.wait_for_scheduled_animations()
            assert_layout()
            await press_button_and_wait(pilot, approve, "mutate")
            assert bench.decisions == [(request["id"], "approve", "")]

    asyncio.run(scenario())


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_decision_dock_follows_terminal_resizes(size) -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        bench.state.update(has_history=True, items=_history(3), requests=[shell_approval_request(_ARGV)])
        app = WorkbenchApp(bench, language="en")
        async with app.run_test(size=(200, 60)) as pilot:
            await pilot.pause()
            await pilot.resize_terminal(*size)
            await pilot.pause()
            assert app.decision_dock.styles.max_height.value == max(6, size[1] // 3)
            card = app.query_one(Approval)
            approve = next(button for button, choice in card.actions.items() if choice == "approve")
            assert app.decision_dock.region.contains_region(approve.region)
            assert app.log_view.region.height >= 3

    asyncio.run(scenario())


def test_new_card_scrolls_the_dock_back_to_its_summary() -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        first = shell_approval_request(_ARGV, request_id="first")
        bench.state.update(has_history=True, items=_history(2), requests=[first])
        app = WorkbenchApp(bench, language="en")
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            app.query_one(Approval).query_one(Collapsible).collapsed = False
            await pilot.pause()
            app.decision_dock.scroll_end(animate=False, immediate=True)
            await pilot.pause()
            assert app.decision_dock.scroll_y > 0
            bench.state["requests"] = [shell_approval_request(["make", "sim"], request_id="second"), first]
            await app.refresh_view()
            await pilot.pause()
            assert app.decision_dock.scroll_y == 0

    asyncio.run(scenario())


def test_shell_card_summary_names_the_command_folder_timeout_and_risk() -> None:
    request = shell_approval_request(_ARGV)
    chinese = card_summary(request, True)
    assert chinese.lines == ["运行命令：iverilog -g2012 -o .cod-agent/work/build/sim.vvp src/top.sv tb/top_tb.sv"]
    assert chinese.facts == ["目录：项目根目录", "超时 120 秒", "风险：高"]
    assert chinese.structured and chinese.technical == request["detail"]
    english = card_summary(request, False)
    assert english.lines == ["Run command: iverilog -g2012 -o .cod-agent/work/build/sim.vvp src/top.sv tb/top_tb.sv"]
    assert english.facts == ["in the project folder", "timeout 120s", "risk: high"]


def test_shell_card_summary_keeps_hidden_values_hidden() -> None:
    argv = ["/opt/bin/tool", "../secret/notes.txt", "--token=abc123", "--out=../x.txt", "7"]
    outside = shell_approval_request(argv, cwd="/home/other", workspace_root="/work/lab")
    summary = card_summary(outside, True)
    # The executable path is the preview's public resource name; arguments stay hidden.
    assert summary.lines == ["运行命令：/opt/bin/tool <已隐藏> <已隐藏> --out=<已隐藏> <数字>"]
    assert summary.facts[0] == "目录：未显示（不是项目根目录）"
    assert "secret" not in summary.lines[0] and "abc123" not in summary.lines[0]
    # A resource the Host does not display stays hidden in the summary too.
    private = shell_approval_request(argv, cwd="/home/other", sensitivity="secret")
    assert card_summary(private, False).lines == ["Run command: <hidden> <hidden> <hidden> --out=<hidden> <number>"]
    english = card_summary(outside, False)
    assert english.facts[0] == "folder: not shown (not the project root)"


def test_permission_card_summarizes_the_resource_rights_and_reason() -> None:
    request = {
        "id": "p@1", "prompt": "Set permission policy for filesystem:workspace:src rights=['write']: fix the adder",
        "detail": '{\n  "resource": "filesystem:workspace:src",\n  "rights": ["write"],\n  "subject": "pid_1"\n}\n'
                  '{\n  "reason": "fix the adder",\n  "risk": "high"\n}',
        "choices": [{"id": "ask_each_time", "label": "Ask each time"}, {"id": "reject", "label": "Reject"}],
    }
    summary = card_summary(request, True)
    assert summary.lines == ["请求权限：filesystem:workspace:src（写入）", "原因：fix the adder"]
    assert summary.facts == ["风险：高"] and summary.structured


def test_plain_question_keeps_a_short_detail_inline_and_localizes_the_prompt() -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        bench.state["requests"] = [
            {"id": "q@1", "prompt": "Which lab are you working on?", "detail": "lab3 or lab4",
             "choices": [{"id": "answer", "label": "Send answer"}], "allow_answer": True},
            {"id": "o@1", "prompt": "Operation details unavailable", "detail": "",
             "choices": [{"id": "reject", "label": "Reject"}]},
        ]
        app = WorkbenchApp(bench, language="zh")
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            question, unavailable = list(app.query(Approval))
            assert str(question.query_one(".approval-detail", Static).content) == "lab3 or lab4"
            assert not list(question.query(Collapsible))
            assert str(unavailable.query_one(".approval-summary", Static).content) == "操作详情不可用"

    asyncio.run(scenario())
