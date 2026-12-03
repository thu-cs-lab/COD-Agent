"""Workbench labels: Host notices, receipts, errors and step targets in the reader's language."""
import re

import pytest
from rich.cells import cell_len

from agent_libos.api.tui.errors import WorkbenchInputError
from agent_libos.api.tui.ui_labels import (
    failure_category, message_text, problem_text, prompt_label, receipt_text, state_label, status_family, tool_label,
    tool_target,
)
from agent_libos.api.tui.ui_transcript import step_line, step_target
from agent_libos.llm.failure_hints import LLM_FAILURE_CATEGORIES
from agent_libos.models.exceptions import CapabilityDenied


def test_command_receipt_labels_are_localized_and_output_stays_literal() -> None:
    body = "\n".join([
        "cwd  .", "argv  iverilog -o sim.vvp top.sv", "exit  1", "truncated streams  stdout",
        "stdout", "compiling", "[truncated]", "stderr", "top.sv:3: syntax error", "exit 2",
    ])
    assert receipt_text(body, False) == body
    assert receipt_text(body, True).split("\n") == [
        "目录  .", "命令  iverilog -o sim.vvp top.sv", "退出码  1", "截断的输出  标准输出",
        "标准输出", "compiling", "[已截断]", "标准错误", "top.sv:3: syntax error", "exit 2",
    ]


def test_receipt_keeps_an_ambiguous_stderr_line_literal() -> None:
    # Program output that prints "stderr" itself: two candidates, so neither is relabeled.
    body = "\n".join(["cwd  .", "argv  make", "exit  0", "truncated streams  none",
                      "stdout", "stderr", "done", "stderr", "warning"])
    lines = receipt_text(body, True).split("\n")
    assert lines[:5] == ["目录  .", "命令  make", "退出码  0", "截断的输出  无", "标准输出"]
    assert lines[5:] == ["stderr", "done", "stderr", "warning"]
    # Output alone on stderr, and a final diff marker.
    only = "\n".join(["cwd  src", "argv  ls", "exit  2", "truncated streams  stdout, stderr", "stderr", "missing"])
    assert receipt_text(only, True).split("\n")[3:] == ["截断的输出  标准输出，标准错误", "标准错误", "missing"]
    assert receipt_text("--- a\n+++ b\n[diff truncated]", True) == "--- a\n+++ b\n[差异已截断]"
    assert receipt_text("Command timed out. Execution outcome unknown.", True) == "命令超时，执行结果未知。"
    # An output line that only looks like a header is not a receipt.
    assert receipt_text("cwd  .\nhello", True) == "cwd  .\nhello"


@pytest.mark.parametrize(("text", "expected"), [
    ("Enter a message", "请输入消息"),
    ("binary file", "这是二进制文件"),
    ("Set permission policy for filesystem:workspace:src rights=['write']: fix it",
     "设置权限策略：filesystem:workspace:src（write）：fix it"),
    ("Allow this process to run shell command make?", "允许运行命令 make？"),
    ("Something the Host never said", "Something the Host never said"),
])
def test_host_messages_are_translated_and_other_text_stays_literal(text, expected) -> None:
    assert message_text(text, True) == expected
    assert message_text(text, False) == text


def test_card_prompts_have_chinese_titles() -> None:
    assert prompt_label("Operation approval", True) == "操作审批"
    assert prompt_label("Operation details unavailable", True) == "操作详情不可用"
    assert prompt_label("Protected content · release required", True) == "受保护的内容 · 需要先批准展示"
    assert prompt_label("Operation approval", False) == "Operation approval"


def test_problem_text_keeps_host_input_errors_and_hides_everything_else() -> None:
    assert problem_text(WorkbenchInputError("Enter a message"), True) == "请输入消息"
    assert problem_text(WorkbenchInputError("Enter a message")) == "Enter a message"
    denied = CapabilityDenied("missing read on /home/alice/.ssh/id_rsa")
    chinese = problem_text(denied, True)
    assert chinese.startswith("操作失败：权限不足（CapabilityDenied，关联 ID ") and "alice" not in chinese
    assert "alice" not in problem_text(denied)
    leaked = problem_text(RuntimeError("api key sk-live-123"), True)
    assert leaked.startswith("操作失败（") and "sk-live" not in leaked


@pytest.mark.parametrize(("state", "zh", "family"), [
    ("Budget exhausted (12 calls, 34567 tokens) · /restart <new task>",
     "预算已耗尽（12 次调用，34567 token） · /restart <新任务>", "stopped"),
    ("Turn 3 · Budget exhausted (12 calls, 34567 tokens) · /restart <new task>",
     "第 3 轮 · 预算已耗尽（12 次调用，34567 token） · /restart <新任务>", "stopped"),
    ("Stopped: this turn reached its model-call limit · send a new message to continue",
     "已停止：本轮模型调用次数已达上限 · 发送新消息即可继续", "stopped"),
    ("Stopped: this turn reached its tool-call limit · send a new message to continue",
     "已停止：本轮工具调用次数已达上限 · 发送新消息即可继续", "stopped"),
    ("Model request interrupted · /retry to continue this turn", "模型请求中断 · 输入 /retry 继续本轮", "attention"),
    ("Model request interrupted · /retry to continue this turn (rate_limit)",
     "模型请求中断（请求过于频繁） · 输入 /retry 继续本轮", "attention"),
    ("Model request failed (transient error) · retrying automatically in 5s (1/3)",
     "模型请求失败（临时错误） · 5 秒后自动重试（1/3）", "attention"),
    ("Model request failed (server_error) · retrying automatically in 20s (2/2)",
     "模型请求失败（服务端错误） · 20 秒后自动重试（2/2）", "attention"),
    ("Turn 2 · failed · network", "第 2 轮 · 失败 · 网络错误", "failed"),
    ("Turn 3 · failed · missing_key", "第 3 轮 · 失败 · 缺少 API Key", "failed"),
    ("Run needs attention (TimeoutError)", "运行需要处理（TimeoutError）", "attention"),
])
def test_host_notices_translate_and_keep_their_status_family(state, zh, family) -> None:
    assert state_label(state, True) == zh
    assert state_label(state, False) == state
    assert status_family(state) == family


@pytest.mark.parametrize("category", LLM_FAILURE_CATEGORIES)
def test_every_model_failure_category_has_a_chinese_label(category: str) -> None:
    label = failure_category(category, True)

    assert label != category and re.search(r"[一-鿿]", label)
    assert failure_category(category, False) == category


def test_plain_states_are_named_in_both_languages() -> None:
    assert (state_label("running", True), state_label("running", False)) == ("运行中", "Running")
    assert status_family("running") == "running" and status_family("succeeded") == "done"
    assert state_label("some_future_state", True) == "some_future_state"


def test_failure_categories_and_course_tool_names() -> None:
    assert failure_category("insufficient_quota", True) == "额度不足"
    assert failure_category("weird\x1b[31m", True) == failure_category("weird\x1b[31m", False)
    assert "\x1b" not in failure_category("weird\x1b[31m", True)
    assert tool_label("tool.hdl_simulate", True) == "HDL 仿真" and tool_label("course_docs_search", False) == \
        "Search course docs"
    assert tool_label("tool.my_new_tool", False) == "My new tool"


@pytest.mark.parametrize(("name", "arguments", "expected"), [
    ("tool.read_file_lines", {"path": "src/alu.sv", "start_line": 10, "count": 21}, "src/alu.sv:10-30"),
    ("tool.read_text_file", {"path": "src/alu.sv", "line": 7}, "src/alu.sv:7"),
    ("tool.grep_files", {"pattern": "always_ff", "path": ".", "include": "**/*"}, "/always_ff/"),
    ("tool.grep_files", {"pattern": "wire", "path": "src", "include": "*.sv"}, "/wire/  src  include=*.sv"),
    ("tool.run_shell_command", {"argv": ["iverilog", "-o", "a b.vvp", "top.sv"], "cwd": "sim"},
     'iverilog -o "a b.vvp" top.sv  (sim)'),
    ("tool.hdl_lint", {"files": ["a.sv", "b.sv", "c.sv", "d.sv"], "top": "cpu"}, "a.sv b.sv c.sv …(+1)  top=cpu"),
    ("tool.course_docs_search", {"query": "数据前递  冒险"}, "数据前递 冒险"),
    ("tool.edit_text_file", {"path": "src/x.sv", "old_text": "secret body", "new_text": "other"}, "src/x.sv"),
    ("tool.human_output", {"text": "a long reply"}, ""),
    ("tool.read_text_file", "not a mapping", ""),
])
def test_tool_targets_summarize_paths_patterns_and_commands(name, arguments, expected) -> None:
    assert tool_target(name, arguments) == expected


def test_step_rows_show_targets_from_the_host_summary_or_arguments() -> None:
    long_path = "src/" + "very_long_directory_name/" * 6 + "alu.sv"
    target = tool_target("tool.read_text_file", {"path": long_path})
    assert len(target) == 72 and target.endswith("…")
    # Wide characters count by cell width.
    wide = tool_target("tool.course_docs_search", {"query": "流水线冒险" * 20})
    assert cell_len(wide) <= 72 and wide.endswith("…")
    step = {"title": "tool.read_file_lines", "text": "succeeded", "arguments": {"path": "src/alu.sv", "line": 3}}
    assert step_target(step) == "src/alu.sv:3"
    shown = step_target({"title": "tool.read_text_file", "target": "a\nb\x1b[2J"})
    assert shown.startswith("a b") and "\x1b" not in shown and "\n" not in shown
    line = step_line(step, True)
    assert line.plain == "  → 读取行  src/alu.sv:3"
    failed = step_line({"title": "tool.run_shell_command", "text": "failed", "arguments": {"argv": ["make", "sim"]}},
                       False)
    assert failed.plain == "  ✗ Shell  make sim  ·  Failed"
