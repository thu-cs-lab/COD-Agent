"""Approval and question cards: a readable summary first, the exact preview on request.

The workbench receives each card as the prompt line and detail text that
``presentation.request_prompt`` derived from the Host's canonical operation
preview. The summary here is computed only from that same preview, so it
describes exactly what the decision is bound to; the raw preview and its
SHA-256 stay one keypress away.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import json
from typing import Any

from rich.syntax import Syntax
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, Collapsible, Input, Static

from .presentation import terminal_text
from .ui_labels import message_text, prompt_label

_RISK = {"low": ("low", "低"), "medium": ("medium", "中"), "high": ("high", "高"), "critical": ("critical", "严重")}
_RIGHTS = {
    "read": ("read", "读取"), "write": ("write", "写入"), "execute": ("execute", "执行"), "delete": ("delete", "删除"),
    "diff": ("diff", "查看差异"), "link": ("link", "链接"), "materialize": ("materialize", "生成"),
    "grant": ("grant", "授权"), "revoke": ("revoke", "撤销"), "approve": ("approve", "批准"), "admin": ("admin", "管理"),
}
_FILE_VERBS = {
    "filesystem.read": ("Read file", "读取文件"), "filesystem.diff": ("Compare file", "比较文件"),
    "filesystem.write": ("Write file", "写入文件"), "filesystem.delete": ("Delete", "删除"),
    "filesystem.execute": ("Execute file", "执行文件"), "filesystem.link": ("Create link", "创建链接"),
    "filesystem.materialize": ("Create file", "生成文件"),
}
_GIT_VERBS = {
    "git.read": ("Read Git", "读取 Git"), "git.diff": ("Git diff", "查看 Git 差异"),
    "git.write": ("Change Git repository", "修改 Git 仓库"), "git.execute": ("Run Git operation", "执行 Git 操作"),
}
_PLACEHOLDERS = {"<redacted>": ("<hidden>", "<已隐藏>"), "<number>": ("<number>", "<数字>"),
                 "<workspace>": ("<project>", "<项目>")}
_WORKSPACE_PREFIX = "filesystem:workspace:"


@dataclass(frozen=True)
class CardSummary:
    """What a card shows before its buttons, and the exact text kept behind a toggle."""

    lines: list[str]
    facts: list[str] = field(default_factory=list)
    technical: str = ""
    structured: bool = False


def _json_blocks(detail: str) -> tuple[list[Any], str]:
    """Leading JSON values of a card detail and the text that follows them."""
    decoder = json.JSONDecoder()
    values: list[Any] = []
    rest = detail
    while True:
        stripped = rest.lstrip()
        if not stripped.startswith(("{", "[")):
            return values, stripped
        try:
            value, end = decoder.raw_decode(stripped)
        except ValueError:
            return values, stripped
        values.append(value)
        rest = stripped[end:]


def _t(chinese: bool, english: str, zh: str) -> str:
    return zh if chinese else english


def _word(value: Any, chinese: bool) -> str:
    text = str(value)
    if text in _PLACEHOLDERS:
        return _PLACEHOLDERS[text][chinese]
    option, equals, rest = text.partition("=")
    if equals and option.startswith("-") and rest in _PLACEHOLDERS:
        return f"{option}={_PLACEHOLDERS[rest][chinese]}"
    if equals and option.startswith("-") and rest.startswith("<workspace>/"):
        return f"{option}={_PLACEHOLDERS['<workspace>'][chinese]}{rest[len('<workspace>'):]}"
    if text.startswith("<workspace>/"):
        return _PLACEHOLDERS["<workspace>"][chinese] + text[len("<workspace>"):]
    return text if text and not any(ch.isspace() for ch in text) else json.dumps(text, ensure_ascii=False)


def _risk(preview: Mapping[str, Any], chinese: bool) -> list[str]:
    risk = preview.get("risk")
    if isinstance(risk, str) and risk in _RISK:
        return [_t(chinese, "risk: ", "风险：") + _RISK[risk][chinese]]
    return []


def _shell_summary(preview: Mapping[str, Any], projection: Mapping[str, Any], chinese: bool) -> CardSummary:
    argv = [item for item in projection.get("display_argv") or [] if isinstance(item, str)]
    resource = preview.get("resource_display")
    if isinstance(resource, str) and resource.startswith("shell:") and (not argv or argv[0] == "<redacted>"):
        # The executable is the public resource name even when argv[0] is a path.
        argv[:1] = [resource.removeprefix("shell:")]
    words = [_word(item, chinese) for item in argv]
    count = projection.get("argv_count")
    if projection.get("argv_truncated") or (isinstance(count, int) and count > len(argv)):
        words.append("…")
    verb = _t(chinese, "Start terminal session: ", "启动终端会话：") if preview.get("action_id") == "pty.spawn" else \
        _t(chinese, "Run command: ", "运行命令：")
    facts = []
    cwd = projection.get("safe_cwd")
    if cwd in {".", "<workspace>"}:
        facts.append(_t(chinese, "in the project folder", "目录：项目根目录"))
    else:
        # The preview names only the project root; any other folder stays hidden.
        facts.append(_t(chinese, "folder: not shown (not the project root)", "目录：未显示（不是项目根目录）"))
    timeout = projection.get("timeout_seconds")
    if isinstance(timeout, str) and timeout:
        facts.append(_t(chinese, f"timeout {timeout}s", f"超时 {timeout} 秒"))
    if projection.get("network_access") is True:
        facts.append(_t(chinese, "network access", "需要联网"))
    if projection.get("continuous_session") is True:
        facts.append(_t(chinese, "keeps running", "持续运行"))
    return CardSummary([verb + " ".join(words)], facts + _risk(preview, chinese))


def _path_display(resource: Any, chinese: bool) -> str:
    if isinstance(resource, str) and resource.startswith(_WORKSPACE_PREFIX):
        return resource.removeprefix(_WORKSPACE_PREFIX)
    if isinstance(resource, str) and resource and resource != "<redacted>":
        return resource
    return _t(chinese, "<hidden path>", "<已隐藏的路径>")


def _filesystem_summary(preview: Mapping[str, Any], projection: Mapping[str, Any], chinese: bool) -> CardSummary:
    action = preview.get("action_id")
    verb = _FILE_VERBS.get(action, (f"File operation {action}", f"文件操作 {action}"))[chinese]
    facts = []
    size = projection.get("content_bytes")
    if isinstance(size, int):
        facts.append(_t(chinese, f"{size} bytes", f"{size} 字节"))
    for key, english, zh in (("overwrite", "overwrites the existing file", "覆盖已有文件"),
                             ("recursive", "recursive", "包括子目录"), ("parents", "creates parent folders", "创建上级目录")):
        if projection.get(key) is True:
            facts.append(_t(chinese, english, zh))
    return CardSummary([f"{verb}{_t(chinese, ': ', '：')}{_path_display(preview.get('resource_display'), chinese)}"],
                       facts + _risk(preview, chinese))


def _git_summary(preview: Mapping[str, Any], projection: Mapping[str, Any], chinese: bool) -> CardSummary:
    action = preview.get("action_id")
    verb = _GIT_VERBS.get(action, (f"Git operation {action}", f"Git 操作 {action}"))[chinese]
    operation = projection.get("operation")
    references = [f"{ref.get('role')}={ref.get('display')}" for ref in projection.get("git_references") or []
                  if isinstance(ref, Mapping)]
    line = f"{verb}{_t(chinese, ': ', '：')}{operation}" if isinstance(operation, str) else verb
    facts = [" ".join(references)] if references else []
    facts.extend(str(token) for token in (projection.get("git_fact_tokens") or [])[:4])
    return CardSummary([line], facts + _risk(preview, chinese))


def _remote_summary(preview: Mapping[str, Any], projection: Mapping[str, Any], chinese: bool) -> CardSummary:
    kind = projection.get("kind")
    if kind == "mcp":
        target = f"{_word(projection.get('server_id'), chinese)} / {_word(projection.get('tool_id'), chinese)}"
        line = _t(chinese, "Call remote tool: ", "调用远程工具：") + target
    else:
        target = f"{_word(projection.get('endpoint_id'), chinese)} / {_word(projection.get('method_id'), chinese)}"
        line = _t(chinese, "Call remote service: ", "调用远程服务：") + target
    return CardSummary([line], _risk(preview, chinese))


def preview_summary(preview: Mapping[str, Any], chinese: bool) -> CardSummary:
    """Describe a canonical operation preview in one line plus short facts."""
    projection = preview.get("argument_projection")
    projection = projection if isinstance(projection, Mapping) else {}
    action = str(preview.get("action_id") or "")
    kind = projection.get("kind")
    if kind == "shell" or action in {"shell.run", "pty.spawn"}:
        return _shell_summary(preview, projection, chinese)
    if kind == "filesystem" or action.startswith("filesystem."):
        return _filesystem_summary(preview, projection, chinese)
    if kind == "git" or action.startswith("git."):
        return _git_summary(preview, projection, chinese)
    if kind in {"jsonrpc", "mcp"}:
        return _remote_summary(preview, projection, chinese)
    resource = preview.get("resource_display")
    line = _t(chinese, "Operation: ", "执行操作：") + action
    if isinstance(resource, str) and resource:
        line += f"  ·  {_word(resource, chinese)}"
    return CardSummary([line], _risk(preview, chinese))


def _rights(values: Any, chinese: bool) -> str:
    names = [str(value) for value in values] if isinstance(values, list) else []
    return _t(chinese, ", ", "、").join(_RIGHTS.get(name, (name, name))[chinese] for name in names)


def _permission_summary(blocks: list[Any], chinese: bool) -> CardSummary | None:
    requested = next((block for block in blocks if isinstance(block, Mapping) and "rights" in block
                      and "resource" in block and "subject" in block), None)
    if requested is None:
        return None
    context = next((block for block in blocks if isinstance(block, Mapping) and "reason" in block), {})
    line = (_t(chinese, "Request permission: ", "请求权限：") + str(requested.get("resource"))
            + f"{_t(chinese, ' (', '（')}{_rights(requested.get('rights'), chinese)}{_t(chinese, ')', '）')}")
    lines = [line]
    reason = context.get("reason")
    if isinstance(reason, str) and reason.strip():
        lines.append(_t(chinese, "Reason: ", "原因：") + reason.strip())
    facts = []
    risk = context.get("risk")
    if isinstance(risk, str) and risk in _RISK:
        facts.append(_t(chinese, "risk: ", "风险：") + _RISK[risk][chinese])
    return CardSummary(lines, facts)


def card_summary(request: Mapping[str, Any], chinese: bool) -> CardSummary:
    """Summary lines, short facts and the technical text of one workbench card."""
    prompt = terminal_text(str(request.get("prompt") or ""))
    detail = terminal_text(str(request.get("detail") or ""))
    blocks, _ = _json_blocks(detail) if detail else ([], "")
    preview = blocks[0] if blocks and isinstance(blocks[0], Mapping) and "action_id" in blocks[0] else None
    if preview is not None and prompt in {"Operation approval", "Approval"}:
        summary = preview_summary(preview, chinese)
        return CardSummary(summary.lines, summary.facts, detail, True)
    if blocks and (permission := _permission_summary(blocks, chinese)) is not None:
        return CardSummary(permission.lines, permission.facts, detail, True)
    lines = [prompt_label(line, chinese) for line in prompt.split("\n") if line] or [prompt_label(prompt, chinese)]
    return CardSummary(lines, [], detail, bool(blocks))


def detail_text(detail: str) -> Text:
    """Highlight a JSON-only operation preview; any other detail stays plain."""
    try:
        json.loads(detail)
    except ValueError:
        return Text(detail)
    highlighted = Syntax(detail, "json", theme="ansi_dark", word_wrap=True).highlight(detail)
    highlighted.rstrip_end(len(detail))
    return highlighted


# A short plain detail (for example one path) stays visible; longer or
# structured text folds behind the technical-details toggle.
_INLINE_DETAIL_LINES = 3


class Approval(Vertical):
    """A decision always carries the exact projected request the user saw."""

    DEFAULT_CSS = """
    Approval { height: auto; margin: 1 0 0 0; padding: 0 1; border-left: heavy $warning; background: $surface; }
    Approval:first-child { margin: 0; }
    Approval:focus-within { border-left: heavy $accent; }
    Approval .approval-title { color: $warning; text-style: bold; height: auto; }
    Approval .approval-summary { height: auto; text-style: bold; }
    Approval .approval-facts { color: $text-muted; height: auto; }
    Approval .approval-detail { color: $text-muted; height: auto; }
    Approval Input { margin: 1 0 0 0; }
    Approval .actions { height: auto; min-height: 1; margin: 1 0 0 0; }
    Approval .actions Button { width: auto; min-width: 6; margin: 0 1 0 0; }
    Approval .approval-keys { color: $text-muted; height: auto; }
    Approval Collapsible.approval-more { height: auto; padding: 0; margin: 0; border: none;
        background: $surface; }
    Approval Collapsible.approval-more > CollapsibleTitle { padding: 0; color: $text-muted; }
    Approval Collapsible.approval-more > Contents { padding: 0 0 0 2; }
    """

    class Decision(Message):
        def __init__(self, request_id: str, choice: str, answer: str) -> None:
            super().__init__()
            self.request_id, self.choice, self.answer = request_id, choice, answer

    def __init__(self, request: dict[str, Any], translate: Callable[[str, str], str]) -> None:
        super().__init__(classes="approval")
        self.request = request
        self.translate = translate
        self.chinese = translate("en", "zh") == "zh"
        self.summary = card_summary(request, self.chinese)
        self.actions: dict[Button, str] = {}

    def compose(self) -> ComposeResult:
        t = self.translate
        question = self.request.get("allow_answer")
        title = t("Question", "需要你回答") if question else t("Permission required", "需要你的决定")
        yield Static("△ " + title, classes="approval-title role", markup=False)
        yield Static("\n".join(self.summary.lines), classes="approval-summary", markup=False)
        if self.summary.facts:
            yield Static("  ·  ".join(self.summary.facts), classes="approval-facts", markup=False)
        detail = self.summary.technical
        inline = detail and not self.summary.structured and detail.count("\n") < _INLINE_DETAIL_LINES
        if inline:
            yield Static(detail_text(detail), classes="approval-detail", markup=False)
        if question:
            yield Input(placeholder=t("Your answer", "你的回答"))
        labels = {
            "approve": t("Approve", "批准"),
            "reject": t("Reject", "拒绝"),
            "answer": t("Send answer", "提交回答"),
            "ask_each_time": t("Ask each time", "每次询问"),
            "always_allow": t("Always allow", "总是允许"),
            "always_deny": t("Always deny", "总是拒绝"),
        }
        with Horizontal(classes="actions"):
            for choice in self.request["choices"]:
                label = labels.get(choice["id"], message_text(choice["label"], self.chinese))
                button = Button(Text(terminal_text(label, multiline=False)), compact=True)
                self.actions[button] = choice["id"]
                yield button
        yield Static(t("tab focus   ←→ select   enter confirm", "Tab 聚焦   ←→ 选择   Enter 确认"),
                     classes="approval-keys", markup=False)
        if detail and not inline:
            heading = (t("Technical details: exact preview and SHA-256", "技术细节：完整预览与 SHA-256")
                       if self.summary.structured else t("Details", "详细信息"))
            with Collapsible(title=heading, collapsed=True, collapsed_symbol="▸", expanded_symbol="▾",
                             classes="approval-more"):
                yield Static(detail_text(detail), classes="approval-detail", markup=False)

    def on_key(self, event: events.Key) -> None:
        focused = self.app.focused
        if event.key in {"left", "right"} and isinstance(focused, Button) and focused in self.actions:
            event.stop()
            buttons = list(self.actions)
            step = 1 if event.key == "right" else -1
            buttons[(buttons.index(focused) + step) % len(buttons)].focus()

    @on(Input.Submitted)
    def submit_answer(self, event: Input.Submitted) -> None:
        if event.value.strip() and "answer" in self.actions.values():
            event.stop()
            self.post_message(self.Decision(self.request["id"], "answer", event.value))

    @on(Button.Pressed)
    def decide(self, event: Button.Pressed) -> None:
        if event.button not in self.actions:
            return
        event.stop()
        choice = self.actions[event.button]
        answer_input = self.query(Input).first() if self.request.get("allow_answer") else None
        answer = answer_input.value if answer_input is not None else ""
        if choice == "answer" and not answer.strip():
            assert answer_input is not None
            answer_input.focus()
            return
        self.post_message(self.Decision(self.request["id"], choice, answer))


__all__ = ["Approval", "CardSummary", "card_summary", "detail_text", "preview_summary"]
