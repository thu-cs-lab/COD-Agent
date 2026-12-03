"""Localized workbench state, tool names, status glyphs and safe user-facing error text."""
from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from rich.cells import cell_len, set_cell_size

from agent_libos.utils.public_errors import public_error_envelope

from .errors import WorkbenchInputError
from .presentation import terminal_text


# Host-authored states and phrases. Unknown values are shown literally.
_STATUS = {
    "ready": ("Ready", "就绪"), "created": ("Created", "已创建"), "prepared": ("Preparing", "准备中"),
    "runnable": ("Queued", "等待运行"), "running": ("Running", "运行中"), "active": ("Active", "进行中"),
    "queued": ("Queued", "排队中"), "pending": ("Pending", "等待中"), "waiting_event": ("Waiting", "等待事件"),
    "waiting_tool": ("Waiting for a tool", "等待工具"), "waiting_human": ("Waiting for your decision", "等待你的决定"),
    "waiting_message": ("Waiting for a message", "等待消息"), "waiting_process": ("Waiting for a process", "等待进程"),
    "waiting_approval": ("Waiting for approval", "等待审批"),
    "awaiting_input": ("Waiting for your next message", "等待下一条消息"),
    "waiting_output": ("Waiting to show output", "等待输出"), "paused": ("Paused", "已暂停"),
    "suspended": ("Suspended", "已挂起"), "exited": ("Completed", "已完成"), "completed": ("Completed", "已完成"),
    "succeeded": ("Succeeded", "成功"), "failed": ("Failed", "失败"), "killed": ("Stopped", "已终止"),
    "cancelled": ("Cancelled", "已取消"), "rejected": ("Rejected", "已拒绝"), "denied": ("Denied", "已拒绝"),
    "unavailable": ("Unavailable", "不可用"), "outcome_unknown": ("Outcome unknown", "结果未知"),
    "unknown": ("Unknown", "未知"), "interrupted": ("Interrupted", "已中断"), "waiting": ("Waiting", "等待中"),
    "terminal": ("Ended", "已结束"), "waiting_presentation": ("Waiting for display approval", "等待展示授权"),
    "output_withheld": ("Output withheld", "输出受保护"), "not_started": ("Not started", "未开始"),
    "dispatched": ("Dispatched", "已派发"), "timeout": ("Timed out", "已超时"),
    "result_unavailable": ("Result unavailable", "结果不可用"), "publishing": ("Publishing output", "正在发布输出"),
    "Input wait changed · /restart <new task>": (
        "Input wait changed · /restart <new task>", "原进程的等待状态已改变 · /restart <新任务>"),
    "Model request interrupted · /retry to continue this turn": (
        "Model request interrupted · /retry to continue this turn", "模型请求中断 · 输入 /retry 继续本轮"),
    "Stopped: this question was not kept after the restart · send it again": (
        "Stopped: this question was not kept after the restart · send it again",
        "已停止：重启后没有保留这轮的提问 · 请重新发送问题"),
    "Stopped: the assistant was updated · your next message starts a new conversation": (
        "Stopped: the assistant was updated · your next message starts a new conversation",
        "已停止：助手已更新 · 下一条消息会开始新对话"),
    "Tool result unavailable": ("Tool result unavailable", "工具结果已清理或不可用"),
    "Protected tool result": ("Protected tool result", "工具结果受保护"),
    "Model request": ("Model request", "模型请求"), "Quantum budget reached": ("Quantum budget reached", "已达执行预算"),
    "Earlier input is unavailable": ("Earlier input is unavailable", "先前的输入不可用"),
    "Protected input": ("Protected input", "输入受保护"),
    "Protected or unavailable output": ("Protected or unavailable output", "输出受保护或不可用"),
}
_WAITS = {
    "message": ("Waiting for a message", "等待消息"), "human": ("Waiting for your decision", "等待你的决定"),
    "child": ("Waiting for a child process", "等待子进程"), "tool": ("Waiting for a tool", "等待工具"),
    "paused": ("Paused", "已暂停"), "host_resume": ("Waiting for the Host to resume", "等待宿主恢复"),
    "stale_execution": ("Reconciling an interrupted step", "正在核对中断的步骤"),
}
# Friendly names for the coding image's tools; other names are humanized.
_TOOLS = {
    "read_text_file": ("Read", "读取"), "read_file_lines": ("Read lines", "读取行"),
    "glob_files": ("Glob", "匹配文件"), "grep_files": ("Grep", "搜索内容"), "read_directory": ("List", "列目录"),
    "edit_text_file": ("Edit", "编辑"), "write_text_file": ("Write", "写入"), "delete_file": ("Delete", "删除"),
    "delete_directory": ("Delete directory", "删除目录"), "write_directory": ("Create directory", "创建目录"),
    "run_shell_command": ("Shell", "命令"), "exec_process": ("Exec", "执行"), "parse_pytest_log": ("Pytest log", "测试日志"),
    "human_output": ("Reply", "回复"), "ask_human": ("Question", "提问"), "process_exit": ("Finish", "结束"),
    "request_permission": ("Permission", "权限请求"), "discover_skills": ("Find skills", "查找技能"),
    "activate_skill": ("Load skill", "加载技能"), "unload_skill": ("Unload skill", "卸载技能"),
    "read_process_messages": ("Read messages", "读取消息"), "receive_process_messages": ("Read messages", "读取消息"),
    "send_process_message": ("Send message", "发送消息"), "compact_process_context": ("Compact context", "压缩上下文"),
    "create_checkpoint": ("Checkpoint", "检查点"), "restore_checkpoint": ("Restore checkpoint", "恢复检查点"),
    "spawn_child_process": ("Subagent", "子进程"), "fork_child_process": ("Fork subagent", "派生子进程"),
    "wait_child_process": ("Wait for subagent", "等待子进程"), "get_working_directory": ("Working directory", "工作目录"),
    "set_working_directory": ("Change directory", "切换目录"), "sleep": ("Wait", "等待"),
    # Course tools registered by Host products (for example COD-Agent).
    "course_docs_search": ("Search course docs", "查课程文档"), "course_docs_read": ("Read course doc", "读课程文档"),
    "lab_guide": ("Lab guide", "实验指南"), "explain_log": ("Explain log", "解读日志"),
    "rv32_decode": ("Decode RV32", "RV32 解码"), "vcd_inspect": ("Inspect waveform", "查看波形"),
    "hdl_lint": ("Check HDL", "HDL 检查"), "hdl_simulate": ("Simulate HDL", "HDL 仿真"),
    "env_check": ("Check environment", "环境检查"),
}
# One glyph per outcome family. Running steps animate in the widgets.
_GLYPHS = {
    "done": ("✓", "success"), "failed": ("✗", "error"), "stopped": ("■", "muted"),
    "attention": ("◆", "warning"), "unknown": ("?", "warning"), "running": ("•", "accent"),
}
_FAMILY = {
    **dict.fromkeys(("succeeded", "completed", "exited", "awaiting_input", "ready"), "done"),
    **dict.fromkeys(("failed", "denied", "rejected", "timeout"), "failed"),
    **dict.fromkeys(("killed", "cancelled", "interrupted", "terminal", "not_started"), "stopped"),
    **dict.fromkeys(("waiting_human", "waiting_approval", "waiting_output", "waiting_presentation",
                     "output_withheld", "paused", "suspended"), "attention"),
    **dict.fromkeys(("unknown", "outcome_unknown", "unavailable", "result_unavailable"), "unknown"),
}
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def _phrase(value: str, chinese: bool) -> str | None:
    if value in _STATUS:
        return _STATUS[value][chinese]
    wait = re.fullmatch(r"[a-z_]+ · waiting for ([a-z_]+)", value)
    if wait and wait[1] in _WAITS:
        return _WAITS[wait[1]][chinese]
    turn = re.fullmatch(r"Turn (\d+) · (.+)", value)
    if turn:
        state = state_label(turn[2], chinese)
        return f"第 {turn[1]} 轮 · {state}" if chinese else f"Turn {turn[1]} · {state}"
    budget = re.fullmatch(r"Budget exhausted \((\d+) calls, (\d+) tokens\) · /restart <new task>", value)
    if budget and chinese:
        return f"预算已耗尽（{budget[1]} 次调用，{budget[2]} token） · /restart <新任务>"
    attention = re.fullmatch(r"Run needs attention \((\w+)\)", value)
    if attention and chinese:
        return f"运行需要处理（{attention[1]}）"
    return _notice_phrase(value, chinese)


def _notice_phrase(value: str, chinese: bool) -> str | None:
    """Host notices that carry values: budgets, turn limits, retries and failure categories."""
    if not chinese:
        return None
    budget = re.fullmatch(r"Budget exhausted \((.+)\) · /restart <new task>", value)
    if budget:
        counts = budget[1]
        for english, zh in (("tool calls", "次工具调用"), ("calls", "次调用"), ("tokens", "token")):
            counts = re.sub(rf"(\d+) {english}\b", rf"\1 {zh}", counts)
        return f"预算已耗尽（{counts.replace(', ', '，')}） · /restart <新任务>"
    stop = re.fullmatch(r"Stopped: this turn reached its (model-call|tool-call) limit · send a new message to continue",
                        value)
    if stop:
        kind = "模型调用" if stop[1] == "model-call" else "工具调用"
        return f"已停止：本轮{kind}次数已达上限 · 发送新消息即可继续"
    retry = re.fullmatch(r"Model request interrupted · /retry to continue this turn \((.+)\)", value)
    if retry:
        return f"模型请求中断（{failure_category(retry[1], True)}） · 输入 /retry 继续本轮"
    auto = re.fullmatch(r"Model request failed \((.+)\) · retrying automatically in (\d+)s \((\d+)/(\d+)\)", value)
    if auto:
        return (f"模型请求失败（{failure_category(auto[1], True)}） · "
                f"{auto[2]} 秒后自动重试（{auto[3]}/{auto[4]}）")
    failed = re.fullmatch(r"failed · (.+)", value)
    if failed:
        return f"失败 · {failure_category(failed[1], True)}"
    return None


_FAILURES = {
    "auth": "认证失败", "authentication": "认证失败", "invalid_api_key": "密钥无效", "permission": "无权访问",
    "missing_key": "缺少 API Key", "quota": "额度不足", "insufficient_quota": "额度不足",
    "billing": "账户欠费或额度不足", "rate_limit": "请求过于频繁", "network": "网络错误", "connection": "连接失败",
    "proxy": "代理错误", "proxy_socks": "不支持 SOCKS 代理", "custom_base_url_optin": "未允许自定义服务地址",
    "timeout": "请求超时", "context_length": "上下文过长", "server": "服务端错误", "server_error": "服务端错误",
    "overloaded": "服务繁忙", "bad_request": "请求无效", "model_not_found": "模型不存在",
    "transient error": "临时错误", "transient": "临时错误", "unknown": "未知原因",
}


def failure_category(value: str, chinese: bool) -> str:
    """Name a model-failure category; unknown categories stay literal."""
    key = value.strip()
    if chinese and key.lower() in _FAILURES:
        return _FAILURES[key.lower()]
    return terminal_text(key, multiline=False)


def state_label(value: str, chinese: bool) -> str:
    """Translate a Host-authored state; any other value stays literal."""
    phrase = _phrase(value, chinese)
    return terminal_text(value if phrase is None else phrase, multiline=False)


def status_family(value: str) -> str:
    """Classify a state for its glyph: running, done, failed, stopped, attention or unknown."""
    state = value.split(" · ", 1)[1] if value.startswith("Turn ") and " · " in value else value
    if state.startswith(("Budget exhausted", "Stopped: ")):
        return "stopped"
    if state.startswith(("Model request interrupted", "Model request failed (", "Input wait changed",
                         "Run needs attention", "Quantum budget reached")) or state.endswith("waiting for human"):
        return "attention"
    return _FAMILY.get(state.split(" · ", 1)[0], "running")


def status_glyph(value: str) -> tuple[str, str]:
    """Return a glyph and its semantic color variable name for a state."""
    return _GLYPHS[status_family(value)]


def tool_label(name: str, chinese: bool) -> str:
    """Name a tool step for people; Host and model-provided names stay literal text."""
    if name in _STATUS:
        return _STATUS[name][chinese]
    bare = name.removeprefix("tool.")
    if bare in _TOOLS:
        return _TOOLS[bare][chinese]
    if bare.startswith("git_"):
        return terminal_text("Git " + bare[4:].replace("_", " "), multiline=False)
    if re.fullmatch(r"[a-z][a-z0-9_]*", bare):
        return terminal_text(bare.replace("_", " ").capitalize(), multiline=False)
    return terminal_text(name, multiline=False)


def compact_number(value: int) -> str:
    """Format token and call counts compactly, for example 34.5K."""
    for limit, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if value >= limit:
            return f"{value / limit:.1f}".rstrip("0").rstrip(".") + suffix
    return str(value)


# Host-authored input errors (WorkbenchInputError and the coding-source errors
# it forwards). Exact English text, then patterns; anything else stays literal.
_MESSAGES = {
    "Enter a message": "请输入消息",
    "Use /restart <new task>": "请使用 /restart <新任务>",
    "Workbench is closing": "工作台正在关闭",
    "Unknown theme": "未知主题",
    "Unknown diff scope": "未知的改动范围",
    "Unknown transcript page direction": "未知的翻页方向",
    "Invalid or stale decision": "该决定无效或已过期",
    "Request changed; review its current card": "请求已变化，请查看最新的审批卡",
    "No interrupted model request to retry": "没有可重试的中断模型请求",
    "Stop the active turn with /stop before restarting": "请先用 /stop 停止当前轮次，再重新开始",
    "Process stopped or its wait changed. Use /restart <new task>":
        "进程已停止或其等待状态已改变。请使用 /restart <新任务>",
    "Prior input delivery is unconfirmed. Review the turn, then use /restart <new task>":
        "上一条输入是否送达尚未确认。请先查看该轮，再使用 /restart <新任务>",
    "Input delivery unconfirmed; review the turn before sending again": "输入是否送达尚未确认，请先查看该轮再重新发送",
    "Prior submission outcome is unavailable; review the turn before sending again":
        "上一次提交的结果不可用，请先查看该轮再重新发送",
    "Submission identity was reused with a different message": "提交标识被另一条消息重复使用",
    "Cannot confirm the process for the interrupted restart": "无法确认被中断的重启所对应的进程",
    "This conversation is bound to its model profile. Use /restart <new task> to switch.":
        "此会话已绑定模型配置。要切换模型，请使用 /restart <新任务>。",
    "The turn ended before this message was delivered.": "这条消息送达前，该轮已经结束。",
    "Turn did not start. Send the request again.": "本轮没有开始，请重新发送。",
    "Trust this project in /permissions first": "请先在 /permissions 中信任此项目",
    "Project access requires trust in the current directory.": "访问项目前需要先信任当前目录。",
    "Workspace helper stopped. Open a workspace diff to start a new one.":
        "工作区辅助进程已停止。重新打开工作区改动即可启动新的。",
    "Check the command's single and double quotes.": "请检查命令中的单引号和双引号。",
    "Enter one command and quote any literal shell operators.": "请只输入一条命令；需要原样传递的 shell 运算符请加引号。",
    "Expected a command name and arguments.": "需要命令名和参数。",
    "file reference must name a relative workspace file": "文件引用必须是项目内的相对路径",
    "invalid quoted file reference": "带引号的文件引用无效",
    "use #first-last with positive line numbers": "行范围请写成 #起始行-结束行，行号为正整数",
    "file range ends before its first line": "文件行范围的结束行早于起始行",
    "too many file references": "引用的文件太多",
    "attachment text exceeds the message budget; select a line range":
        "附带的文件内容超过消息长度上限，请选择行范围（例如 @文件#10-40）",
    "binary file": "这是二进制文件",
    "file is not UTF-8 text": "文件不是 UTF-8 文本",
    "file exceeds the Host read limit": "文件超过读取上限",
    "complete file exceeds remaining external read budget": "完整文件超过剩余的读取额度",
    "external read budget exhausted": "读取额度已用完",
    "referenced line is outside the file": "引用的行超出文件范围",
    "select a line range": "请选择行范围",
}
_ERROR_TYPES = {
    "CapabilityDenied": "权限不足", "ValidationError": "输入或状态无效", "NotFound": "对象不存在",
    "ResourceLimitExceeded": "超出资源上限", "ProcessError": "进程状态不允许此操作", "TimeoutError": "操作超时",
}
# First lines of approval and question cards (presentation.request_prompt).
_PROMPTS = {
    "Operation approval": "操作审批", "Operation details unavailable": "操作详情不可用",
    "Protected content · release required": "受保护的内容 · 需要先批准展示", "Approval": "审批",
}


def message_text(text: str, chinese: bool) -> str:
    """Translate a known Host-authored message; any other text stays literal."""
    if not chinese:
        return text
    if text in _MESSAGES:
        return _MESSAGES[text]
    permission = re.fullmatch(r"Set permission policy for (\S+) rights=\[(.*?)\]: (.*)", text, re.DOTALL)
    if permission:
        rights = permission[2].replace("'", "") or "无"
        return f"设置权限策略：{permission[1]}（{rights}）：{permission[3]}"
    shell = re.fullmatch(r"Allow this process to run shell command (.+)\?", text)
    if shell:
        return f"允许运行命令 {shell[1]}？"
    return text


def prompt_label(text: str, chinese: bool) -> str:
    """The first line of an approval card in the reader's language."""
    if chinese and text in _PROMPTS:
        return _PROMPTS[text]
    return message_text(text, chinese)


def problem_text(exc: Exception, chinese: bool = False) -> str:
    """User-facing text for a failed action; only Host input errors keep their own words."""
    if type(exc) is WorkbenchInputError:
        return message_text(terminal_text(str(exc)), chinese)
    envelope = public_error_envelope(exc, code="tui_operation_failed")
    if not chinese:
        return envelope["message"]
    kind = envelope["error_type"]
    detail = f"{kind}，关联 ID {envelope['correlation_id']}"
    reason = _ERROR_TYPES.get(kind)
    return f"操作失败：{reason}（{detail}）" if reason else f"操作失败（{detail}）"


_RECEIPT_HEAD = (("cwd  ", "目录  "), ("argv  ", "命令  "), ("exit  ", "退出码  "),
                 ("truncated streams  ", "截断的输出  "))
_STREAMS = {"stdout": "标准输出", "stderr": "标准错误", "none": "无"}
_MARKERS = {"[truncated]": "[已截断]", "[diff truncated]": "[差异已截断]"}
_RECEIPT_BODIES = {"Command timed out. Execution outcome unknown.": "命令超时，执行结果未知。"}


def receipt_text(body: str, chinese: bool) -> str:
    """Localize the fixed labels of a command or edit receipt; output lines stay literal.

    Receipts are stored in English. The four header lines always come first and
    the first stream label follows them. A later ``stderr`` label is relabeled
    only when exactly one line could be it, and only a final marker line is
    treated as the receipt's own truncation marker.
    """
    if not chinese or not body:
        return body
    if body in _RECEIPT_BODIES:
        return _RECEIPT_BODIES[body]
    lines = body.split("\n")
    if len(lines) > len(_RECEIPT_HEAD) and all(
            line.startswith(english) for (english, _), line in zip(_RECEIPT_HEAD, lines)):
        for index, (english, zh) in enumerate(_RECEIPT_HEAD):
            value = lines[index][len(english):]
            if index == len(_RECEIPT_HEAD) - 1:
                value = "，".join(_STREAMS.get(part.strip(), part.strip()) for part in value.split(","))
            lines[index] = zh + value
        first = len(_RECEIPT_HEAD)
        if lines[first] in _STREAMS:
            if lines[first] == "stdout":
                later = [i for i in range(first + 1, len(lines)) if lines[i] == "stderr"]
                if len(later) == 1:
                    lines[later[0]] = _STREAMS["stderr"]
                    if "stdout" in body.split("\n", first)[first - 1] and lines[later[0] - 1] == "[truncated]":
                        lines[later[0] - 1] = _MARKERS["[truncated]"]
            lines[first] = _STREAMS[lines[first]]
    if lines[-1] in _MARKERS:
        lines[-1] = _MARKERS[lines[-1]]
    return "\n".join(lines)


# Argument keys that name what a tool step touched, in display order. Long
# payloads (file contents, replacement text, messages) are never summarized.
_TARGET_PATHS = ("path", "file", "file_path", "filename", "source", "log", "log_path", "vcd", "vcd_path", "elf",
                 "binary", "directory", "dir")
_TARGET_LISTS = ("files", "paths", "sources")
_TARGET_TERMS = ("pattern", "query", "include", "top", "module", "signal", "signals", "instruction", "word", "lab",
                 "topic", "name", "url")
_TARGET_LIMIT = 72


def _shell_word(value: str) -> str:
    return value if value and not re.search(r"[\s'\"\\]", value) else '"' + value.replace('"', '\\"') + '"'


def _fit(*parts: str, limit: int = _TARGET_LIMIT) -> str:
    """One display line: each part on a single line, parts two spaces apart, cut at ``limit`` cells."""
    text = "  ".join(shown for part in parts if (shown := terminal_text(" ".join(part.split()), multiline=False)))
    return text if cell_len(text) <= limit else set_cell_size(text, limit - 1).rstrip() + "…"


def _line_range(arguments: Mapping[str, Any]) -> str:
    start = arguments.get("start_line", arguments.get("line"))
    if type(start) is not int or start < 1:
        return ""
    count, end = arguments.get("count"), arguments.get("end_line")
    if type(end) is not int and type(count) is int and count > 0:
        end = start + count - 1
    return f":{start}-{end}" if type(end) is int and end > start else f":{start}"


def _string_list(value: object) -> list[str] | None:
    if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        return value
    return None


def _command_target(arguments: Mapping[str, Any]) -> str | None:
    """A shell step's command line (with a non-root cwd), or None for other tools."""
    argv = _string_list(arguments.get("argv"))
    if argv:
        command = " ".join(_shell_word(item) for item in argv)
        cwd = arguments.get("cwd")
        return _fit(command, f"({cwd})" if isinstance(cwd, str) and cwd not in {"", "."} else "")
    if isinstance(arguments.get("command"), str):
        return _fit(arguments["command"])
    return None


def _subject_parts(name: str, arguments: Mapping[str, Any]) -> list[str]:
    """The search pattern, the path with its line range, and the first list of files."""
    parts: list[str] = []
    path = next((arguments[key] for key in _TARGET_PATHS if isinstance(arguments.get(key), str) and arguments[key]), None)
    pattern = arguments.get("pattern")
    if isinstance(pattern, str) and pattern:
        parts.append(f"/{pattern}/" if name.removeprefix("tool.") == "grep_files" else pattern)
    if path is not None and not (parts and path == "."):
        parts.append(path + _line_range(arguments))
    for key in _TARGET_LISTS:
        values = _string_list(arguments.get(key))
        if values:
            shown = values[:3]
            parts.append(" ".join(shown) + (f" …(+{len(values) - len(shown)})" if len(values) > len(shown) else ""))
            break
    return parts


def _term_parts(arguments: Mapping[str, Any]) -> list[str]:
    """Search terms and names (query, module, signal, lab, ...) as short ``key=value`` parts."""
    parts: list[str] = []
    for key in _TARGET_TERMS:
        value = arguments.get(key)
        if key == "pattern" or (key == "include" and value == "**/*"):
            continue
        values = _string_list(value)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value):
            parts.append(f"{key}={value}" if key not in {"query", "topic"} else str(value))
        elif values:
            parts.append(f"{key}=" + ",".join(values[:3]))
    return parts


def tool_target(name: str, arguments: object) -> str:
    """Summarize what a tool step touched: a path with lines, a pattern or a command.

    The result is short, single-line literal text for a step row. Unknown
    tools get their path-like and search-like arguments; content stays out.
    """
    if not isinstance(arguments, Mapping):
        return ""
    command = _command_target(arguments)
    if command is not None:
        return command
    return _fit(*_subject_parts(name, arguments), *_term_parts(arguments))
