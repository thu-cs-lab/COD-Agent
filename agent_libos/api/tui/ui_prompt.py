"""The workbench composer, its inline choices and process-local input history."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
import re
from typing import TYPE_CHECKING

from rich.cells import cell_len
from rich.text import Text
from textual import events, on, work
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import OptionList, Static, TextArea

from agent_libos.models.exceptions import HumanApprovalRequired

from .errors import WorkbenchInputError
from .presentation import terminal_text
from .ui_dialogs import Choice, choice_prompt
from .ui_labels import problem_text
from .workspace import FileChoices, accepts_mention_after, mention_for_path

if TYPE_CHECKING:
    from .product import ProductCommand


@dataclass(frozen=True)
class CommandSpec:
    english: str
    chinese: str
    group: str
    keys: str = ""
    suggested: bool = False
    takes_argument: bool = False


# Group ids map to their Chinese names; the product group is named after the product.
COMMAND_GROUPS = {"Suggested": "建议", "Product": "", "Session": "会话", "Agent": "智能体", "View": "视图",
                  "System": "系统"}
COMMANDS = {
    "/new": CommandSpec("New session", "新建会话", "Session", "ctrl+x n", True),
    "/sessions": CommandSpec("Switch session", "切换会话", "Session", "ctrl+o", True),
    "/diff": CommandSpec("Review changes", "审阅改动", "Session", "ctrl+x d", True),
    "/models": CommandSpec("Choose model", "选择模型", "Agent", "ctrl+x m", True),
    "/stop": CommandSpec("Stop current turn", "停止本轮", "Agent", "esc esc"),
    "/retry": CommandSpec("Retry interrupted model request", "重试中断的模型请求", "Agent", "ctrl+x r"),
    "/restart": CommandSpec("Restart with a new task", "用新任务重启进程", "Agent", takes_argument=True),
    "/permissions": CommandSpec("Project permissions", "项目权限", "System", "ctrl+x p", True),
    "/themes": CommandSpec("Change theme", "切换主题", "View", "ctrl+x t"),
    "/sidebar": CommandSpec("Toggle sidebar", "显示或隐藏侧栏", "View", "ctrl+x b"),
    "/help": CommandSpec("Keyboard shortcuts", "快捷键", "System", "ctrl+x h"),
    "/quit": CommandSpec("Quit", "退出", "System", "ctrl+q"),
}
_COMMAND_NAME = re.compile(r"/[A-Za-z0-9][A-Za-z0-9_.-]{0,31}")


def command_registry(product_commands: Iterable[ProductCommand] = (),
                     reserved_keys: Iterable[str] = ()) -> dict[str, CommandSpec]:
    """Built-in commands plus a product's commands; built-in names and leader keys win."""
    registry = dict(COMMANDS)
    taken = set(reserved_keys)
    for command in product_commands:
        if not _COMMAND_NAME.fullmatch(command.name) or command.name in registry:
            continue
        leader = command.leader_key if command.leader_key and command.leader_key not in taken else None
        if leader:
            taken.add(leader)
        registry[command.name] = CommandSpec(command.english, command.chinese, "Product",
                                             f"ctrl+x {leader}" if leader else "", command.suggested,
                                             command.takes_argument)
    return registry


def _padded(text: str, width: int) -> str:
    return text + " " * max(0, width - cell_len(text))


def palette_choices(translate: Callable[[str, str], str], commands: Mapping[str, CommandSpec] | None = None,
                    product_name: str = "") -> list[Choice]:
    """Suggested commands first, then every other command under its group, in aligned columns."""
    commands = COMMANDS if commands is None else commands
    names = {key: translate(spec.english, spec.chinese) for key, spec in commands.items()}
    width = max((cell_len(name) for name in names.values()), default=0)

    def group_label(group: str) -> str:
        if group == "Product":
            return product_name or translate("Product", "产品")
        return translate(group, COMMAND_GROUPS.get(group, group))

    def choice(key: str, spec: CommandSpec, group: str) -> Choice:
        return Choice(key, f"{_padded(names[key], width)}   {key}", spec.keys, group_label(group))

    order = {group: index for index, group in enumerate(COMMAND_GROUPS)}
    suggested = [choice(k, spec, "Suggested") for k, spec in commands.items() if spec.suggested]
    rest = sorted(((k, spec) for k, spec in commands.items() if not spec.suggested),
                  key=lambda item: order.get(item[1].group, len(order)))
    return suggested + [choice(k, spec, spec.group) for k, spec in rest]


def completion_choices(translate: Callable[[str, str], str],
                       commands: Mapping[str, CommandSpec] | None = None) -> list[Choice]:
    """Inline `/` completions: the command, then its description in an aligned column."""
    commands = COMMANDS if commands is None else commands
    width = max((cell_len(key) for key in commands), default=0)
    return [Choice(key, f"{_padded(key, width)}   {translate(spec.english, spec.chinese)}", spec.keys)
            for key, spec in commands.items()]


@dataclass(frozen=True)
class EditorDraft:
    text: str = ""
    history_index: int | None = None
    scratch: str = ""


class Composer(TextArea):
    class Send(Message):
        pass

    def __init__(self, prompt: PromptBox, placeholder: str) -> None:
        super().__init__(id="composer", placeholder=placeholder)
        self.prompt = prompt

    async def _on_key(self, event: events.Key) -> None:
        if self.prompt.edit_key(event):
            event.prevent_default()
            event.stop()

    async def _on_paste(self, event: events.Paste) -> None:
        event.prevent_default()
        event.stop()
        self.prompt.dismiss_choices()
        text = event.text.replace("\r\n", "\n").replace("\r", "\n")
        safe_text = terminal_text(text)
        self.replace(safe_text, *self.selection, maintain_selection_offset=False)


class PromptBox(Vertical):
    DEFAULT_CSS = """
    PromptBox { height: auto; }
    PromptBox #suggestions { height: auto; max-height: 8; margin: 0 0 0 1; padding: 0;
        border: none; background: $surface; scrollbar-size-vertical: 1; }
    PromptBox #completion-note { height: auto; padding: 0 1; color: $text-muted; }
    PromptBox #composer { height: auto; min-height: 1; max-height: 10; margin: 0; padding: 0 1;
        border: none; border-left: heavy $accent; background: $surface; }
    PromptBox #composer:focus { border: none; border-left: heavy $accent; }
    PromptBox.-shell #composer, PromptBox.-shell #composer:focus { border-left: heavy $warning; }
    PromptBox #composer .text-area--cursor-line { background: $surface; }
    """

    def __init__(
        self, translate: Callable[[str, str], str], history_limit: int,
        search: Callable[[str], Awaitable[FileChoices]], command: Callable[[str], None],
        on_approval: Callable[[Exception], None], commands: Mapping[str, CommandSpec] | None = None,
        chinese: bool = False,
    ) -> None:
        super().__init__(id="prompt")
        self.t, self.search, self.command, self.on_approval = translate, search, command, on_approval
        self.history_limit = history_limit
        self.chinese = chinese
        self.command_specs = dict(COMMANDS if commands is None else commands)
        self.commands = completion_choices(translate, self.command_specs)
        self.session = ""
        self.trusted = False
        self.drafts: dict[str, EditorDraft] = {}
        self.sent: dict[str, deque[str]] = {}
        self.history_index: int | None = None
        self.scratch = ""
        self.editor = Composer(self, translate("Ask anything…   / commands   @ files   ! shell",
                                              "描述你的任务…   / 命令   @ 文件   ! 终端"))
        self.options = OptionList(id="suggestions", markup=False, compact=True)
        self.note = Static("", id="completion-note", markup=False)
        self.anchor: tuple[int, int] | None = None
        self.trigger = ""
        self.query_text: str | None = None
        self.generation = 0
        self.matches: list[Choice] = []

    def compose(self) -> ComposeResult:
        self.options.display = self.note.display = False
        yield self.note
        yield self.options
        yield self.editor

    def on_unmount(self) -> None:
        self.dismiss_choices()
        self.drafts.clear()
        self.sent.clear()
        self.scratch = ""
        self.editor.load_text("")

    def bind_session(self, session: str, trusted: bool) -> None:
        if self.session != session:
            self.dismiss_choices()
            if self.session:
                self.drafts[self.session] = EditorDraft(self.editor.text, self.history_index, self.scratch)
                draft = self.drafts.pop(session, EditorDraft())
                self.set_text(draft.text)
                self.history_index, self.scratch = draft.history_index, draft.scratch
            self.session = session
        if self.trusted and not trusted:
            self.dismiss_choices()
        self.trusted = trusted

    def remember(self, session: str, text: str) -> None:
        self.sent.setdefault(session, deque(maxlen=self.history_limit)).append(text)
        if self.session == session:
            self.history_index = None
            self.scratch = ""

    def set_text(self, value: str) -> None:
        self.editor.load_text(value)
        self.editor.move_cursor(self.editor.document.end)

    def prepare_restart(self) -> None:
        draft = self.editor.text
        if draft.split(maxsplit=1)[:1] != ["/restart"]:
            self.editor.insert("/restart ", (0, 0))
        elif draft.strip() == "/restart" and not draft[-1].isspace():
            self.editor.insert(" ", self.editor.document.end)
        self.editor.move_cursor(self.editor.document.end)
        self.editor.focus()

    def recall(self, direction: int) -> bool:
        entries = self.sent.get(self.session)
        if not entries or not self.editor.selection.is_empty:
            return False
        wrapped = self.editor.wrapped_document
        row = wrapped.location_to_offset(self.editor.cursor_location).y
        boundary = 0 if direction < 0 else wrapped.height - 1
        if row != boundary or (direction > 0 and self.history_index is None):
            return False
        if self.history_index is None:
            self.scratch = self.editor.text
            self.history_index = len(entries)
        index = max(0, self.history_index + direction)
        self.history_index = index if index < len(entries) else None
        self.set_text(entries[index] if self.history_index is not None else self.scratch)
        return True

    def dismiss_choices(self) -> None:
        self.generation += 1
        self.anchor = None
        self.trigger = ""
        self.query_text = None
        self.matches = []
        self.options.clear_options()
        self.options.display = self.note.display = False
        self.note.update("")

    def choice_key(self, key: str) -> bool:
        """Keys that act on open inline choices."""
        if self.anchor is not None:
            self.update_query()
        if self.anchor is None:
            return False
        if key == "escape":
            self.dismiss_choices()
            return True
        if key in {"tab", "enter"}:
            self.accept(self.options.highlighted, execute=key == "enter")
            return True
        if self.matches and key in {"up", "down"}:
            if key == "up":
                self.options.action_cursor_up()
            else:
                self.options.action_cursor_down()
            return True
        return False

    def edit_key(self, event: events.Key) -> bool:
        key = event.key
        editor = self.editor
        if self.choice_key(key):
            return True
        if key == "ctrl+c" and editor.selection.is_empty and editor.text:
            # Clear first; an empty composer lets the App confirm quitting.
            self.dismiss_choices()
            editor.clear()
            self.history_index, self.scratch = None, ""
            return True
        if key in {"up", "down"}:
            if self.recall(-1 if key == "up" else 1):
                self.dismiss_choices()
                return True
        if key in {"ctrl+j", "shift+enter", "alt+enter"}:
            self.dismiss_choices()
            editor.replace("\n", *editor.selection, maintain_selection_offset=False)
            return True
        if key == "enter":
            editor.post_message(Composer.Send())
            return True
        if event.character in {"@", "/"}:
            start = min(editor.selection)
            prefix = editor.document.get_text_range((0, 0), start)
            trigger = event.character
            if (trigger == "/" and not prefix.strip()) or (
                trigger == "@" and not prefix.lstrip().startswith("!") and accepts_mention_after(prefix)
            ):
                self.dismiss_choices()
                editor.replace(trigger, *editor.selection, maintain_selection_offset=False)
                self.anchor, self.trigger = start, trigger
                self.update_query()
                return True
        return False

    def current_query(self) -> str | None:
        editor = self.editor
        if self.anchor is None or not editor.selection.is_empty:
            return None
        row, col = editor.cursor_location
        start, left = self.anchor
        if row != start or col <= left:
            return None
        line = editor.document[row]
        token = line[left:col]
        if not token.startswith(self.trigger):
            return None
        query = token[1:]
        if self.trigger == "/" and (query.startswith("/") or any(c.isspace() for c in query) or line[col:].strip()):
            return None
        if self.trigger == "@" and "#" in query:
            return None  # A line range belongs to the literal reference.
        return query

    @on(TextArea.Changed)
    def mark_shell(self) -> None:
        self.set_class(self.editor.text.lstrip().startswith("!"), "-shell")

    @on(TextArea.Changed)
    @on(TextArea.SelectionChanged)
    def update_query(self) -> None:
        if self.anchor is None:
            return
        query = self.current_query()
        if query is None:
            self.dismiss_choices()
            return
        if self.query_text == query:
            return
        self.query_text = query
        self.generation += 1
        if self.trigger == "/":
            term = query.casefold()
            self.show_choices([c for c in self.commands if term in c.label.casefold()])
        elif self.trusted:
            self.show_choices([], self.t("Searching files…", "正在搜索文件…"))
            self.search_files(query, self.generation)
        else:
            self.show_choices([], self.t("Trust the project in /permissions to search files.",
                                         "在 /permissions 中信任项目即可搜索文件。"))

    @work(exclusive=True, group="completion")
    async def search_files(self, query: str, generation: int) -> None:
        def current() -> bool:
            return (self.is_attached and self.trusted and generation == self.generation
                    and self.current_query() == query)

        await asyncio.sleep(0.12)
        if not current():
            return
        try:
            result = await self.search(query)
        except Exception as exc:
            if current():
                if isinstance(exc, HumanApprovalRequired):
                    self.dismiss_choices()
                    self.on_approval(exc)
                else:
                    self.show_choices([], problem_text(exc, self.chinese))
            return
        if current():
            note = self.t("Search incomplete. Type a more specific directory.",
                          "搜索结果不完整，请输入更具体的目录。") if result["truncated"] else ""
            self.show_choices([Choice(path, path) for path in result["paths"]], note)

    def show_choices(self, choices: list[Choice], note: str = "") -> None:
        self.matches = choices
        aligned = any(item.hint for item in choices)
        self.options.set_options(choice_prompt(item) if aligned else Text(terminal_text(item.label, multiline=False))
                                 for item in choices)
        self.options.display = bool(choices)
        self.note.display = True
        if choices:
            self.options.highlighted = 0
            keys = self.t("↑↓ choose    Tab complete    Enter select    Esc close",
                          "↑↓ 选择    Tab 补全    Enter 确认    Esc 收起")
            note = f"{note}\n{keys}" if note else keys
        self.note.update(note or self.t("No matches  ·  Esc to close", "无匹配项  ·  Esc 收起"))

    def accept(self, index: int | None, *, execute: bool) -> None:
        if (self.anchor is None or self.current_query() != self.query_text
                or index is None or not 0 <= index < len(self.matches)):
            self.dismiss_choices()
            return
        start, trigger = self.anchor, self.trigger
        key = self.matches[index].key
        self.dismiss_choices()
        try:
            replacement = mention_for_path(key) if trigger == "@" else key
        except WorkbenchInputError as exc:
            self.app.notify(problem_text(exc, self.chinese), severity="error", markup=False)
            return
        spec = self.command_specs.get(key) if trigger == "/" else None
        if spec is not None and spec.takes_argument:
            # Commands that take an argument wait for it instead of running at once.
            replacement += " "
        self.editor.replace(replacement, start, self.editor.cursor_location, maintain_selection_offset=False)
        self.editor.focus()
        if trigger == "/" and execute and not (spec is not None and spec.takes_argument):
            self.command(key)

    @on(OptionList.OptionSelected, "#suggestions")
    def click_choice(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        index = event.option_index
        if index < self.options.option_count and self.options.get_option_at_index(index) is event.option:
            self.accept(index, execute=True)
