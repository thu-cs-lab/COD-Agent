"""Keyboard-first, project-scoped terminal workbench."""
from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
import logging
import os
import time
from typing import Any, TYPE_CHECKING
from uuid import uuid4

from rich.cells import cell_len
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widget import Widget
from textual.widgets import Button, Static

from agent_libos.models.exceptions import HumanApprovalRequired

from .errors import SubmissionNotStarted
from .presentation import terminal_text
from .product import DEFAULT_PRODUCT, ProductCommand, WorkbenchProduct
from .ui_approval import Approval
from .ui_chrome import Home, Sidebar, display_path, usage_figures
from .ui_dialogs import Choice, HelpScreen, LeaderScreen, Picker, TextScreen
from .ui_labels import SPINNER, compact_number, problem_text, state_label, status_family
from .ui_language import resolve_language
from .ui_prompt import Composer, PromptBox, command_registry, palette_choices
from .ui_review import DiffReview, ReviewDocument
from .ui_transcript import (
    Activity, AgentMessage, CommandBlock, TurnDiff, TurnFooter, UserMessage, glyph_text,
)

if TYPE_CHECKING:
    from .controller import Workbench
    from .workspace import FileChoices

__all__ = ["Activity", "Approval", "TurnDiff", "WorkbenchApp", "conversation_rows"]

# The leader key (ctrl+x) followed by one of these keys runs a command.
LEADER_KEYS = (
    ("n", "/new"), ("l", "/sessions"), ("d", "/diff"), ("m", "/models"), ("s", "/stop"), ("r", "/retry"),
    ("p", "/permissions"), ("t", "/themes"), ("b", "/sidebar"), ("h", "/help"), ("q", "/quit"),
)
_INTERRUPT_WINDOW_S = 5.0
_QUIT_WINDOW_S = 2.0
_SIDEBAR_MIN_WIDTH = 121
# The decision dock and the composer each take at most a third of the terminal's rows.
_DOCK_SHARE = 3
_DOCK_MIN_ROWS = 6
_LOG = logging.getLogger(__name__)


def conversation_rows(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Coalesce adjacent runtime steps while preserving the order of human messages."""
    rows: list[dict[str, Any]] = []
    for item in items:
        if item["kind"] != "tool":
            rows.append(item)
            continue
        previous = rows[-1] if rows else None
        if previous and previous["kind"] == "activity" and previous["turn_id"] == item.get("turn_id"):
            previous["steps"].append(item)
        else:
            rows.append({"id": item["id"], "kind": "activity", "turn_id": item.get("turn_id"), "steps": [item]})
    return rows


def _relative_time(created_at: str, chinese: bool) -> tuple[str, str]:
    """Group sessions by local day and describe their age briefly."""
    try:
        moment = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return "", ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    local = moment.astimezone()
    today = now.astimezone().date()
    days = (today - local.date()).days
    group = ("今天" if chinese else "Today") if days == 0 else (
        ("昨天" if chinese else "Yesterday") if days == 1 else local.strftime("%Y-%m-%d"))
    seconds = max(0, int((now - moment).total_seconds()))
    for size, en, zh in ((86400, "d", "天"), (3600, "h", "小时"), (60, "m", "分钟")):
        if seconds >= size:
            count = seconds // size
            return group, (f"{count} {zh}前" if chinese else f"{count}{en} ago")
    return group, ("刚刚" if chinese else "just now")


class WorkbenchApp(App[None]):
    TITLE = "Agent libOS"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("ctrl+p", "commands", "Commands", priority=True),
        Binding("ctrl+o", "sessions", "Sessions", priority=True),
        Binding("ctrl+q", "quit", "Quit", priority=True),
        Binding("ctrl+x", "leader", "More", priority=True, show=False),
        Binding("pageup", "scroll_transcript(-1)", show=False, priority=True),
        Binding("pagedown", "scroll_transcript(1)", show=False, priority=True),
        Binding("ctrl+home", "transcript_edge('home')", show=False, priority=True),
        Binding("ctrl+end", "transcript_edge('end')", show=False, priority=True),
        Binding("f1", "help", "Help", show=False),
        Binding("escape", "escape", "Close review", show=False),
    ]
    CSS = """
    Screen { background: $background; }
    #main { height: 1fr; }
    #chat { width: 1fr; padding: 0 2; }
    #history-nav { height: 1; }
    #history-nav Button { width: auto; min-width: 9; margin-right: 1; }
    #timeline { height: 1fr; scrollbar-size-vertical: 1; scrollbar-background: $background;
        scrollbar-background-hover: $background; scrollbar-background-active: $background;
        scrollbar-color: $panel; scrollbar-color-hover: $accent 60%; scrollbar-color-active: $accent; }
    #entries, #approvals { height: auto; }
    #entries { padding-bottom: 1; }
    #jump-row { height: 1; align-horizontal: right; }
    #jump-latest { width: auto; min-width: 0; color: $accent; background: $background; text-style: none; }
    #input-stack { height: auto; }
    #home { display: none; }
    #chat.home { align: center middle; }
    #chat.home #timeline, #chat.home #history-nav, #chat.home #jump-row { display: none; }
    #chat.home #home { display: block; }
    #chat.home #input-stack { max-width: 75; }
    #decision-dock { height: auto; margin-bottom: 1; scrollbar-size-vertical: 1; }
    #notice { height: auto; padding: 0 1; color: $warning; }
    #status-bar { height: 1; padding-left: 2; }
    #status { width: 1fr; height: 1; }
    #open-models { width: auto; min-width: 8; }
    #footer { height: 1; }
    #activity { width: auto; height: 1; padding-right: 2; }
    #permissions { width: auto; min-width: 0; height: 1; background: $background; color: $text-muted;
        text-style: none; }
    #permissions:hover, #permissions:focus { color: $text; background: $surface; }
    #permissions.-untrusted { color: $warning; }
    #hint { width: 1fr; height: 1; color: $text-muted; text-align: right; }
    .review-only #chat, .review-only #sidebar { display: none; }
    .review-only #review { width: 1fr; border: none; }
    .entry { height: auto; margin: 1 0 0 0; padding: 0 1; }
    .role { color: $accent; text-style: bold; }
    """

    def __init__(self, controller: Workbench, language: str | None = None,
                 product: WorkbenchProduct | None = None) -> None:
        super().__init__()
        self.controller = controller
        if product is None:
            product = getattr(controller, "product", None)
        self.product: WorkbenchProduct = product if isinstance(product, WorkbenchProduct) else DEFAULT_PRODUCT
        if type(self.product) is not WorkbenchProduct and self.product_name:
            self.title = self.product_name
        gui = getattr(getattr(controller, "config", None), "gui", None)
        self.language = resolve_language(language, configured=getattr(gui, "tui_language", None),
                                         product=getattr(self.product, "language", None))
        self.chinese = self.language == "zh"
        # Built-in commands and leader keys win over a product's.
        product_commands = [c for c in getattr(self.product, "commands", ()) or () if isinstance(c, ProductCommand)]
        self.commands = command_registry(product_commands, reserved_keys=[key for key, _ in LEADER_KEYS])
        self.product_commands = {name for name, spec in self.commands.items() if spec.group == "Product"}
        self.leader_keys = [*LEADER_KEYS, *(
            (spec.keys.removeprefix("ctrl+x "), name) for name, spec in self.commands.items()
            if name in self.product_commands and spec.keys.startswith("ctrl+x "))]
        # Set by a product command that ends the app with a result for its launcher.
        self.product_exit: str | None = None
        # A missing-credential notice and the model it was shown for.
        self.model_hint = ""
        self.model_hint_for: str | None = None
        self._failed_hooks: set[str] = set()
        # VS Code's integrated terminal binds ctrl+p and F1 itself; `/` commands always reach the app.
        self.vscode = os.environ.get("TERM_PROGRAM", "").strip().lower() == "vscode"
        self.backend_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="libos-tui")
        self.state: dict[str, Any] = {}
        self.send_intents: dict[str, tuple[str, str]] = {}
        self.view_lock = asyncio.Lock()
        self.layout_revision = 0
        self.last_rows: list[dict[str, Any]] = []
        self.last_requests: list[dict[str, Any]] = []
        self.row_widgets: list[Widget] = []
        self.operation_pending = False
        self._revocation: Future[None] | None = None
        self.poll_error = ""
        self.review_epoch = 0
        self.open_review: tuple[str, str | None] | None = None
        self.default_screen_ready = False
        self.sidebar_enabled = True
        self.busy_since: float | None = None
        self.interrupt_armed_at: float | None = None
        self.quit_armed_at: float | None = None
        self.frame = 0
        self.applied_theme: str | None = None
        self.version = _version()

    def t(self, english: str, chinese: str) -> str:
        return chinese if self.chinese else english

    @property
    def product_name(self) -> str:
        name = getattr(self.product, "name", "")
        return terminal_text(name, multiline=False) if isinstance(name, str) else ""

    def compose(self) -> ComposeResult:
        with Horizontal(id="main"):
            self.chat = Vertical(id="chat")
            with self.chat:
                self.home = Home(id="home")
                yield self.home
                self.history_nav = Horizontal(id="history-nav")
                with self.history_nav:
                    self.older = Button(self.t("← Older", "← 更早"), id="older", compact=True)
                    self.newer = Button(self.t("Newer →", "更新 →"), id="newer", compact=True)
                    yield self.older
                    yield self.newer
                self.log_view = VerticalScroll(id="timeline")
                with self.log_view:
                    self.entries = Vertical(id="entries")
                    yield self.entries
                self.jump_row = Horizontal(id="jump-row")
                with self.jump_row:
                    yield Button(self.t("Jump to latest ↓", "回到最新 ↓"), id="jump-latest", compact=True)
                with Vertical(id="input-stack"):
                    self.decision_dock = VerticalScroll(id="decision-dock")
                    with self.decision_dock:
                        self.approvals = Vertical(id="approvals")
                        yield self.approvals
                    self.notice = Static("", id="notice", markup=False)
                    yield self.notice
                    self.prompt = PromptBox(self.t, self.controller.config.gui.tui_input_history_limit,
                                            self.search_files, self.command, self.show_problem,
                                            commands=self.commands, chinese=self.chinese)
                    self.composer = self.prompt.editor
                    yield self.prompt
                    with Horizontal(id="status-bar"):
                        self.status_line = Static("", id="status", markup=False)
                        yield self.status_line
                        self.model_button = Button("/models", id="open-models", compact=True)
                        yield self.model_button
                    with Horizontal(id="footer"):
                        self.activity = Static("", id="activity", markup=False)
                        yield self.activity
                        self.trust_button = Button("", id="permissions", compact=True)
                        yield self.trust_button
                        self.hint = Static("", id="hint", markup=False)
                        yield self.hint
            self.sidebar = Sidebar(self.t, self.chinese, self.product_name)
            yield self.sidebar
            self.review = DiffReview(self.t)
            yield self.review

    async def search_files(self, query: str) -> FileChoices:
        return await self.call(self.controller.file_choices, query)

    # -- Product (the ProductUI facade handed to product commands) ------------------------

    def _product_hook(self, name: str, *args: Any) -> Any:
        """Call a presentation hook; a defective product must not break the workbench."""
        hook = getattr(self.product, name, None)
        if not callable(hook):
            return None
        try:
            return hook(*args)
        except Exception:
            if name not in self._failed_hooks:
                self._failed_hooks.add(name)
                _LOG.exception("workbench product hook %s failed", name)
            return None

    def _run_product(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Run product UI code on the UI thread; its errors become a safe notice."""
        try:
            return fn(*args)
        except Exception as exc:
            self.show_problem(exc)
            return None

    def pick_choice(self, title: str, choices: list[tuple[str, str]], callback: Callable[[str | None], Any], *,
                    detail: str = "", current: str | None = None) -> None:
        items = [Choice(str(key), terminal_text(str(label), multiline=False), current=key == current)
                 for key, label in choices]
        self.pick(terminal_text(title, multiline=False), items, lambda key: self._run_product(callback, key),
                  detail=terminal_text(detail) if detail else "")

    def show_text(self, title: str, text: str) -> None:
        self.prompt.dismiss_choices()
        self.push_screen(TextScreen(title, text, self.t("↑↓ scroll   PgUp/PgDn page   Esc close",
                                                        "↑↓ 滚动   PgUp/PgDn 翻页   Esc 关闭")))

    def notify_text(self, text: str, *, error: bool = False) -> None:
        self.notify(terminal_text(text), severity="error" if error else "information", markup=False)

    def run_background(self, fn: Callable[[], Any], done: Callable[[Any], Any] | None = None) -> None:
        self.product_task(fn, done)

    @work(group="product")
    async def product_task(self, fn: Callable[[], Any], done: Callable[[Any], Any] | None) -> None:
        try:
            result = await self.call(fn)
        except Exception as exc:
            if self.is_running:
                self.show_problem(exc)
            return
        if done is not None and self.is_running:
            self._run_product(done, result)

    def request_exit(self, code: str) -> None:
        self.product_exit = code
        self.exit()

    def set_composer_text(self, text: str) -> None:
        self.prompt.dismiss_choices()
        self.prompt.set_text(terminal_text(text))
        self.composer.focus()

    def refresh_product(self) -> None:
        """Re-render what the product contributes: the home title and text, and the status bar."""
        if not self.default_screen_ready:
            return
        title = self._product_hook("home_title")
        lines = [line for line in title if isinstance(line, str)] if isinstance(title, list) else None
        text = self._product_hook("home_text", self.chinese)
        self.home.set_product(lines or None, text if isinstance(text, str) else None,
                              self.vscode_tip() if self.vscode else "")
        if self.state:
            self.update_status()
            self.update_notice()
        self.update_footer()

    def run_product_command(self, name: str, argument: str) -> None:
        self._run_product(self.product.run_command, self, name, argument)

    def on_mount(self) -> None:
        theme = getattr(self.controller.config.gui, "tui_theme", None)
        if theme in self.available_themes:
            self.theme = theme
        self.history_nav.display = False
        self.decision_dock.display = False
        self.model_button.display = False
        self.jump_row.display = False
        self.notice.display = False
        self.activity.display = False
        self.sidebar.display = False
        self.chat.add_class("home")
        self.review.display = False
        self.composer.focus()
        self.default_screen_ready = True
        self.theme_changed_signal.subscribe(self, self.recolor)
        self.watch(self.log_view, "scroll_y", self.update_jump, init=False)
        self.set_composer_height(self.size.height)
        self.refresh_product()
        if self.vscode:
            self.notify(self.vscode_tip(), timeout=8)
        self.poll()
        self.set_interval(self.controller.config.gui.tui_poll_interval_s, self.poll)
        self.set_interval(0.1, self.tick)

    def vscode_tip(self) -> str:
        return self.t("In VS Code, ctrl+p and F1 may open VS Code's own menus. Type / for commands; they always work.",
                      "在 VS Code 中，ctrl+p 和 F1 可能被 VS Code 占用；输入 / 即可使用命令，始终有效。")

    def on_unmount(self) -> None:
        self.send_intents.clear()
        self.controller.begin_close()
        try:
            if self._revocation is not None:
                self._revocation.result()
        finally:
            self.backend_pool.shutdown(wait=True, cancel_futures=True)

    async def call(self, method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        if self._revocation is not None:
            await asyncio.shield(asyncio.wrap_future(self._revocation))
        return await asyncio.get_running_loop().run_in_executor(
            self.backend_pool, partial(method, *args, **kwargs)
        )

    def poll(self) -> None:
        if self.is_running and not self.view_lock.locked():
            self.run_worker(self.refresh_view(), name="snapshot")

    async def refresh_view(self) -> None:
        async with self.view_lock:
            try:
                new_state = await self.call(self.controller.snapshot)
            except Exception as exc:
                if self.is_running:
                    self.poll_error = problem_text(exc, self.chinese)
                    self.update_notice()
                return
            if not self.is_running:
                return
            if self._revocation is not None and new_state["trusted"]:
                # A snapshot already dispatched before the operator revoked trust.
                return
            self.poll_error = ""
            old_id = self.state.get("session_id")
            changed = old_id != new_state["session_id"]
            if changed or (self.state.get("trusted") and not new_state["trusted"]):
                self.action_close_diff()
            self.prompt.bind_session(new_state["session_id"], new_state["trusted"])
            self.update_activity_clock(new_state, changed)
            self.state = new_state
            theme = new_state.get("theme")
            if theme and theme != self.applied_theme and theme in self.available_themes:
                self.applied_theme = theme
                self.theme = theme
            has_history = new_state.get("has_history", bool(new_state["items"] or new_state["turns"]))
            self.chat.set_class(not (has_history or new_state["requests"]), "home")
            has_older, has_newer = new_state.get("has_older", False), new_state.get("has_newer", False)
            self.history_nav.display = has_older or has_newer
            self.older.disabled, self.newer.disabled = not has_older, not has_newer
            self.update_jump()
            self.update_status()
            self.update_notice()
            self.update_footer()
            self.apply_layout(self.size.width)
            rows = conversation_rows(new_state["items"])
            requests = new_state["requests"]
            if changed or rows != self.last_rows or requests != self.last_requests:
                await self.update_log(rows, requests, changed)

    # -- Chrome -----------------------------------------------------------------------------

    def update_activity_clock(self, state: dict[str, Any], changed_session: bool) -> None:
        busy = bool(state.get("busy"))
        if (changed_session or not busy or not self.state.get("busy")
                or self.state.get("active_turn_id") != state.get("active_turn_id")):
            self.busy_since = time.monotonic() if busy else None
            self.interrupt_armed_at = None

    def current_model(self) -> dict[str, Any]:
        return next((m for m in self.state.get("models", []) if m["id"] == self.state.get("model")), {})

    def model_text(self) -> str:
        model = self.current_model()
        return terminal_text(model.get("label") or self.state.get("model") or "", multiline=False)

    def session_title(self) -> str:
        title = self.state.get("title")
        if isinstance(title, str) and title.strip():
            return terminal_text(title, multiline=False)
        return self.t("New session", "新会话")

    def agent_label(self) -> str:
        """The stock workbench codes; a product names itself."""
        if type(self.product) is WorkbenchProduct or not self.product_name:
            return self.t("Coding", "编码")
        return self.product_name

    def update_status(self) -> None:
        """The row under the composer names the agent and model, or the shell for `!` input."""
        line = Text()
        if self.prompt.has_class("-shell"):
            line.append(self.t("Shell", "终端"), style="bold yellow")
            line.append("  " + self.t("runs one command under the project's shell policy",
                                      "按项目的命令策略运行一条命令"), style="dim")
        else:
            line.append(self.agent_label(), style="bold")
            line.append("  " + self.model_text(), style="dim")
        env = self.current_model().get("missing_env")
        self.model_button.display = bool(env)
        if env:
            line.append("  ·  " + self.t("Missing ", "缺少 ") + terminal_text(env, multiline=False), style="yellow")
        status = self._product_hook("status_text", self.chinese)
        if isinstance(status, str) and status.strip():
            line.append("  ·  " + terminal_text(" ".join(status.split()), multiline=False), style="cyan")
        self.status_line.update(line)

    def missing_model_text(self) -> str | None:
        """Why a message cannot be sent with the selected model, or None when it can."""
        env = self.current_model().get("missing_env")
        if not env:
            return None
        hint = self._product_hook("missing_model_hint", self.chinese)
        if isinstance(hint, str) and hint.strip():
            return terminal_text(hint.strip())
        name = terminal_text(str(env), multiline=False)
        return self.t(f"The selected model needs the environment variable {name}. "
                      "Set it and restart, or choose another model with /models.",
                      f"所选模型需要环境变量 {name}。请设置后重新启动，或用 /models 选择其他模型。")

    def update_notice(self) -> None:
        """Surface only states that need the reader: credentials, retries, budget stops and failures."""
        if self.poll_error:
            self.notice.update(Text("✗ " + self.poll_error))
            self.notice.display = True
            return
        if self.model_hint and (self.model_hint_for != self.state.get("model")
                                or not self.current_model().get("missing_env")):
            self.model_hint, self.model_hint_for = "", None
        if self.model_hint:
            self.notice.update(Text("◆ " + self.model_hint))
            self.notice.display = True
            return
        status = self.state.get("status", "")
        family = status_family(status) if status else "done"
        if family in {"attention", "stopped", "failed", "unknown"} and status not in {"killed", "cancelled"}:
            text = Text()
            text.append_text(glyph_text(status))
            text.append(" " + state_label(status, self.chinese))
            hint = self.state.get("failure_hint")
            guidance = hint.get("zh" if self.chinese else "en") if isinstance(hint, dict) else None
            if isinstance(guidance, str) and guidance.strip():
                text.append("\n  " + terminal_text(guidance.strip()), style="dim")
            self.notice.update(text)
            self.notice.display = True
        else:
            self.notice.display = False

    def chat_width(self, width: int) -> int:
        """The conversation column's content width for a terminal width, before layout runs."""
        if self.open_review is not None:
            width = 0 if width < 100 else width - int(width * 0.45)
        elif self.sidebar.display:
            width -= Sidebar.WIDTH
        return max(0, width - 4)

    def update_footer(self, width: int | None = None) -> None:
        """Left: what is running, or the project. Right: usage and the key to everything."""
        width = self.chat_width(self.size.width if width is None else width)
        working = bool(self.state.get("busy"))
        self.activity.display = working
        self.trust_button.display = not working
        if working:
            elapsed = int(time.monotonic() - (self.busy_since or time.monotonic()))
            text = Text(SPINNER[self.frame % len(SPINNER)] + " ", style="bold")
            text.append(self.t("Working", "运行中"))
            text.append(f"  {elapsed // 60}m {elapsed % 60:02d}s" if elapsed >= 60 else f"  {elapsed}s", style="dim")
            if self.interrupt_armed():
                text.append("  " + self.t("esc again to interrupt", "再按 esc 中断"), style="bold yellow")
            else:
                text.append("  " + self.t("esc interrupt", "esc 中断"), style="dim")
            self.activity.update(text)
        elif self.state:
            # Trust comes first so a long project path cannot push it out of view.
            trusted = self.state.get("trusted")
            label = Text()
            if not trusted:
                label.append("○ " + self.t("Untrusted project", "项目未获信任") + "  ")
            label.append(display_path(self.state["project"], limit=max(12, width // 3)))
            self.trust_button.label = label
            self.trust_button.set_class(not trusted, "-untrusted")
        # Right side, by priority: the palette key, usage, then the leader key; whatever fits.
        if self.chat.has_class("home"):
            width = min(width, 75)
        shown = self.activity.content if working else self.trust_button.label
        room = width - cell_len(getattr(shown, "plain", str(shown))) - 4
        # VS Code's terminal keeps ctrl+p for itself; `/` reaches the composer everywhere.
        palette = "/ " + self.t("commands", "命令") if self.vscode else "ctrl+p " + self.t("commands", "命令")
        candidates = [(1, palette)]
        figures = usage_figures(self.state)
        if figures and figures["tokens"] and not self.sidebar.display:
            candidates.append((0, compact_number(figures["tokens"]) + (" token" if self.chinese else " tokens")))
        candidates.append((2, "ctrl+x " + self.t("more", "更多")))
        pieces = []
        for position, text in candidates:
            if cell_len(text) + 3 <= room:
                pieces.append((position, text))
                room -= cell_len(text) + 3
        self.hint.update(Text("   ".join(text for _, text in sorted(pieces))))

    def tick(self) -> None:
        if self.state.get("busy"):
            self.frame += 1
            self.update_footer()

    def set_composer_height(self, height: int) -> None:
        """Cap the composer and the decision dock in cells.

        Percent heights do not bind inside the auto-height input stack, so a
        long card would otherwise push the transcript and its own buttons
        off screen. The dock scrolls; its buttons sit near the top.
        """
        rows = max(_DOCK_MIN_ROWS, height // _DOCK_SHARE)
        self.composer.styles.max_height = rows
        self.decision_dock.styles.max_height = rows

    def apply_layout(self, width: int) -> None:
        if not self.default_screen_ready:
            return
        review_only = self.open_review is not None and width < 100
        self.screen_stack[0].set_class(review_only, "review-only")
        home = self.chat.has_class("home")
        show = (self.sidebar_enabled and width >= _SIDEBAR_MIN_WIDTH and self.open_review is None
                and not home and bool(self.state))
        if show:
            self.sidebar.update_state(self.state, self.session_title(), self.model_text(), self.version)
        if self.sidebar.display != show:
            self.sidebar.display = show
            self.update_footer(width)

    def set_review_layout(self, width: int) -> None:
        self.apply_layout(width)

    def on_resize(self, event: events.Resize) -> None:
        if self.default_screen_ready:
            self.set_composer_height(event.size.height)
            self.apply_layout(event.size.width)
            self.update_footer(event.size.width)

    def update_jump(self, _value: float | None = None) -> None:
        view = self.log_view
        self.jump_row.display = not self.chat.has_class("home") and (
            self.state.get("has_newer", False) or (view.max_scroll_y > 0 and not view.is_vertical_scroll_end)
        )

    def code_background(self) -> str | None:
        return self.get_css_variables().get("surface")

    def recolor(self, _theme: Any = None) -> None:
        for message in self.entries.query(AgentMessage):
            message.recolor(self.code_background())

    # -- Transcript ---------------------------------------------------------------------------

    async def update_log(self, rows: list[dict[str, Any]], requests: list[dict[str, Any]], changed: bool) -> None:
        self.layout_revision += 1
        previous_y = self.log_view.scroll_y
        follow = changed or self.log_view.is_vertical_scroll_end
        # The compositor's screen coordinates may still describe the frame before
        # the reader scrolled. Row positions within the transcript are independent of that frame.
        anchor = None
        if not follow:
            top = previous_y - self.entries.virtual_region.y
            for widget in self.row_widgets:
                region = widget.virtual_region_with_margin
                if region.y <= top < region.bottom:
                    anchor = (widget, widget.virtual_region.y)
                    break
        if changed or requests != self.last_requests:
            await self.update_approvals(requests, changed)
        if changed or rows != self.last_rows:
            await self.update_rows(rows, changed)
        self.last_rows, self.last_requests = rows, requests
        self.call_after_refresh(self.finish_scroll, self.layout_revision, previous_y, follow, anchor)

    async def update_approvals(self, requests: list[dict[str, Any]], changed_session: bool) -> None:
        wanted = {request["id"]: request for request in requests}
        retained = {}
        for widget in list(self.approvals.query(Approval)):
            key = widget.request["id"]
            if not changed_session and wanted.get(key) == widget.request:
                retained[key] = widget
            else:
                if self.focused is not None and widget in self.focused.ancestors_with_self:
                    self.composer.focus()
                await widget.remove()
        ordered = [retained.get(key) or Approval(request, self.t) for key, request in wanted.items()]
        new = [widget for widget in ordered if not widget.is_mounted]
        if new:
            await self.approvals.mount(*new)
        for index, widget in enumerate(ordered):
            self.approvals.move_child(widget, before=index)
        self.decision_dock.display = bool(requests)
        if new:
            # A new decision starts at its summary and buttons, not where the reader left the dock.
            self.decision_dock.scroll_home(animate=False, immediate=True)

    @staticmethod
    def row_keys(rows: list[dict[str, Any]]) -> Iterator[tuple[str, str, str | None]]:
        seen = set()
        for row in rows:
            turn = row.get("turn_id") if row["kind"] == "user" else None
            yield row["kind"], row["id"], turn if turn not in seen else None
            seen.add(turn)

    async def update_rows(self, rows: list[dict[str, Any]], changed_session: bool) -> None:
        available = defaultdict(deque)
        if not changed_session:
            for key, row, widget in zip(self.row_keys(self.last_rows), self.last_rows, self.row_widgets):
                available[key].append((row, widget))
        ordered = []
        for key, item in zip(self.row_keys(rows), rows):
            previous, widget = available[key].popleft() if available[key] else (None, None)
            if widget is None or previous != item:
                if isinstance(widget, Activity):
                    widget.update_steps(item["steps"], self.chinese)
                elif isinstance(widget, CommandBlock):
                    widget.update_item(item)
                elif isinstance(widget, TurnFooter):
                    widget.set_state(item["text"], self.chinese)
                else:
                    widget = self.row(item, key[2])
            ordered.append(widget)
        retained = set(ordered)
        obsolete = [widget for widget in self.row_widgets if widget not in retained]
        if obsolete:
            await self.entries.remove_children(obsolete)
        new = [widget for widget in ordered if not widget.is_mounted]
        if new:
            await self.entries.mount(*new)
        for index, widget in enumerate(ordered):
            if self.entries.children[index] is not widget:
                self.entries.move_child(widget, before=index)
        self.row_widgets = ordered

    def finish_scroll(self, revision: int, previous_y: float, follow: bool,
                      anchor: tuple[Widget, int] | None) -> None:
        # Respect scrolling performed by the reader while Textual measured the new rows.
        if revision != self.layout_revision or self.log_view.scroll_y != min(previous_y, self.log_view.max_scroll_y):
            return
        if follow:
            self.log_view.scroll_end(animate=False, immediate=True)
        elif anchor and anchor[0].is_mounted:
            self.log_view.scroll_relative(y=anchor[0].virtual_region.y - anchor[1], animate=False, immediate=True)
        self.update_jump()

    def row(self, item: dict[str, Any], turn_id: str | None = None) -> Widget:
        kind = item["kind"]
        if kind == "activity":
            return Activity(item["steps"], self.chinese)
        if kind == "user":
            button = TurnDiff(turn_id, self.t("Turn diff", "本轮改动")) if turn_id else None
            # Later inputs of a turn were sent while it ran and joined it.
            note = "" if turn_id or not item.get("turn_id") else "↳ " + self.follow_up_text()
            return UserMessage(item["text"], button, note)
        if kind == "assistant":
            return AgentMessage(item["text"], self.code_background())
        if kind == "command":
            return CommandBlock(item, self.chinese)
        if kind == "status":
            return TurnFooter(item["text"], self.chinese)
        labels = {"error": self.t("Error", "错误")}
        heading = labels.get(kind, terminal_text(kind, multiline=False))
        return Vertical(Static(heading, classes="role", markup=False),
                        Static(terminal_text(item["text"]), markup=False), classes="entry")

    def show_problem(self, exc: Exception) -> None:
        if isinstance(exc, HumanApprovalRequired):
            self.notify(self.t("Review the approval above the composer.", "请查看输入框上方的审批卡。"))
            self.poll()
        else:
            self.notify(problem_text(exc, self.chinese), severity="error", markup=False)

    def follow_up_text(self) -> str:
        return self.t("Added to the current turn as a follow-up message", "已作为补充消息加入当前轮次")

    # -- Sending ------------------------------------------------------------------------------

    @on(Composer.Send)
    async def send(self) -> None:
        draft = self.composer.text
        text = draft.strip()
        if not text or self._operation_blocked():
            return
        if not self.state:
            # A paste and Enter can arrive while the first project snapshot
            # is loading. Keep the submission bound to the original draft.
            await self.refresh_view()
            if not self.state or self.composer.text != draft or self._operation_blocked():
                return
        if (text.startswith("/") and not text.startswith("//")
                and (text == "/restart" or text.split(maxsplit=1)[0] != "/restart")):
            self.command(text)
            return
        if not text.startswith("!") and (hint := self.missing_model_text()) is not None:
            # A message for a model without credentials would only fail; keep the draft.
            self.model_hint, self.model_hint_for = hint, self.state.get("model")
            self.update_notice()
            return
        session_id = self.state["session_id"]
        self.ensure_trust(lambda: self.send_draft(session_id, draft))

    @on(Composer.Changed)
    def composer_changed(self) -> None:
        self.quit_armed_at = None
        if self.state:
            self.update_status()

    def ensure_trust(self, callback: Callable[[], Any]) -> None:
        if self.state.get("trusted"):
            callback()
        else:
            self.permissions(callback)

    def send_draft(self, session: str, original: str) -> None:
        if self.state["session_id"] != session or self.composer.text != original or self._operation_blocked():
            return
        self.operation_pending = True
        text = original.strip()
        intent = self.send_intents.get(session)
        if intent is None or intent[0] != text:
            intent = self.send_intents[session] = (text, str(uuid4()))
        self.deliver(session, original, intent[1])

    @work
    async def deliver(self, session: str, original: str, request_id: str) -> None:
        running = self.state.get("active_turn_id") if self.state.get("session_id") == session else None
        try:
            turn_id = await self.call(self.controller.submit, original.strip(), request_id=request_id)
            self.prompt.remember(session, original)
            if session == self.state["session_id"] and self.composer.text == original:
                self.composer.clear()
            self.send_intents.pop(session, None)
            if running is not None and turn_id == running and not original.strip().startswith("!"):
                # The controller merged the message into the turn that is still running.
                self.notify(self.follow_up_text(), timeout=4)
            if session == self.state["session_id"] and self.state.get("has_newer"):
                await self.call(self.controller.page_history, "latest")
            await self.refresh_view()
            self.call_after_refresh(self.log_view.scroll_end, animate=False, immediate=True)
        except SubmissionNotStarted as exc:
            self.send_intents.pop(session, None)
            self.show_problem(exc.reason)
        except Exception as exc:
            self.show_problem(exc)
        finally:
            self.operation_pending = False

    # -- Dialogs ------------------------------------------------------------------------------

    def permissions(self, after_trust: Callable[[], Any] | None = None) -> None:
        if not self.state:
            return
        trusted = self.state["trusted"]
        scope = terminal_text(self.state["project"], multiline=False)
        product_detail = self._product_hook("trust_detail", self.chinese)
        detail = terminal_text(product_detail.strip()) if isinstance(product_detail, str) and product_detail.strip() \
            else self.t(
                "Project files: read and write. Local Git: read and diff. Deletion and commands use separate policies.",
                "项目文件可读写，本地 Git 可读取和查看差异。删除与命令分别由运行时策略控制。",
            )
        action = self.t("Revoke project trust", "撤销项目信任") if trusted else self.t("Trust this project", "信任此项目")
        choices = [Choice("cancel", self.t("Go back", "返回")), Choice("change", action)]
        def selected(key: str | None) -> None:
            if key == "change":
                if trusted:
                    self.action_close_diff()
                    self.revoke_trust()
                else:
                    self.mutate(self.controller.set_trust, True, after=after_trust)
        self.pick(self.t("Project permissions", "项目权限"), choices, selected, detail=scope + "\n" + detail)

    def pick(self, title: str, choices: list[Choice], callback: Callable[[str | None], Any], **kwargs: Any) -> None:
        self.prompt.dismiss_choices()
        kwargs.setdefault("keys", self.t("↑↓ select   enter confirm   esc close", "↑↓ 选择   Enter 确认   Esc 关闭"))
        kwargs.setdefault("empty", self.t("No results found", "没有匹配项"))
        kwargs.setdefault("chinese", self.chinese)
        self.push_screen(Picker(title, choices, placeholder=self.t("Search…", "搜索…"), **kwargs), callback)

    def revoke_trust(self) -> None:
        if self._revocation is not None:
            return
        self.notify(self.t("Revoking project trust…", "正在撤销项目信任…"))
        self._revocation = self.backend_pool.submit(self.controller.set_trust, False)
        self.observe_revocation(self._revocation)

    @work
    async def observe_revocation(self, pending: Future[None]) -> None:
        try:
            await asyncio.shield(asyncio.wrap_future(pending))
            await self.refresh_view()
        except Exception as exc:
            self.show_problem(exc)
        finally:
            if pending.done():
                self._revocation = None

    def _operation_blocked(self) -> bool:
        if self.operation_pending or self._revocation is not None:
            self.notify(self.t("Another action is in progress. Try again when it finishes.", "操作进行中，请在结束后重试。"))
            return True
        return False

    @work
    async def mutate(self, method: Callable[..., Any], *args: Any, after: Callable[[], Any] | None = None) -> None:
        if self._operation_blocked():
            return
        self.operation_pending = True
        try:
            await self.call(method, *args)
            await self.refresh_view()
        except Exception as exc:
            self.show_problem(exc)
            return
        finally:
            self.operation_pending = False
        if after is not None:
            after()

    @on(Approval.Decision)
    def decide(self, event: Approval.Decision) -> None:
        self.mutate(self.controller.respond, event.request_id, event.choice, event.answer)

    def action_commands(self) -> None:
        if len(self.screen_stack) > 1 or not self.state:
            return
        self.pick(self.t("Commands", "命令"), palette_choices(self.t, self.commands, self.product_name),
                  lambda cmd: self.command(cmd) if cmd else None)

    def action_sessions(self) -> None:
        if len(self.screen_stack) > 1 or not self.state:
            return
        current = self.state["session_id"]

        async def load() -> list[Choice]:
            sessions = await self.call(self.controller.session_choices)
            choices = []
            for s in sessions:
                group, age = _relative_time(s.get("created_at", ""), self.chinese)
                choices.append(Choice(s["id"], s["title"], age, group, s["id"] == current))
            return choices

        self.pick(self.t("Sessions", "会话"), [],
                  lambda key: self.mutate(self.controller.select_session, key) if key else None, load=load)

    @on(Button.Pressed, "#open-models")
    def models(self) -> None:
        choices = []
        for model in self.state["models"]:
            label = model.get("label") or model["id"]
            if env := model.get("missing_env"):
                label += "  ·  " + self.t("Missing ", "缺少 ") + env
            choices.append(Choice(model["id"], label, current=model["id"] == self.state.get("model")))
        self.pick(self.t("Model", "模型"), choices,
                  lambda key: self.mutate(self.controller.select_model, key) if key else None)

    def themes(self) -> None:
        original = self.theme
        choices = [Choice(name, name, current=name == original) for name in sorted(self.available_themes)]

        def preview(name: str) -> None:
            if name in self.available_themes:
                self.theme = name

        def chosen(name: str | None) -> None:
            if not name:
                self.theme = original
                return
            self.theme = name
            self.applied_theme = name
            if hasattr(self.controller, "set_theme"):
                self.mutate(self.controller.set_theme, name)

        self.pick(self.t("Theme", "主题"), choices, chosen, on_highlight=preview)

    def command_title(self, name: str) -> str:
        spec = self.commands[name]
        return self.t(spec.english, spec.chinese)

    def action_help(self) -> None:
        if len(self.screen_stack) > 1:
            return
        t = self.t
        leader = [(f"ctrl+x {key}", self.command_title(name)) for key, name in self.leader_keys]
        anywhere = [
            ("ctrl+p", t("Command palette", "命令面板")), ("ctrl+o", t("Switch session", "切换会话")),
            ("ctrl+x", t("Leader key: press a letter next", "前导键：随后按一个字母")),
            ("f1", t("This reference", "本帮助")), ("ctrl+q, ctrl+c ×2", t("Quit", "退出")),
        ]
        if self.vscode:
            anywhere.insert(0, ("/", t("Commands; works even when VS Code takes ctrl+p and F1",
                                       "命令；VS Code 占用 ctrl+p 和 F1 时依然可用")))
        sections = [
            (t("Anywhere", "全局"), anywhere),
            (t("Composer", "输入框"), [
                ("enter", t("Send, or steer the running turn", "发送，或补充正在运行的一轮")),
                ("ctrl+j, shift+enter", t("New line", "换行")),
                ("↑ ↓", t("Recall sent inputs from the first or last line", "在首行或末行浏览已发送输入")),
                ("/  @  !", t("Commands, file ranges, a shell command", "命令、文件片段、终端命令")),
                ("ctrl+c", t("Clear the input", "清空输入")),
            ]),
            (t("Transcript", "对话"), [
                ("pageup pagedown", t("Scroll half a page", "滚动半页")),
                ("ctrl+home ctrl+end", t("First or latest", "跳到开头或最新")),
                ("esc esc", t("Interrupt the running turn", "中断正在运行的一轮")),
                ("tab", t("Move to approvals, steps and commands", "在审批卡、步骤和命令间移动")),
                ("enter", t("Expand the focused step or command", "展开聚焦的步骤或命令")),
            ]),
            (t("Review", "审阅"), [
                ("↑ ↓, enter", t("Choose a file, read its patch", "选择文件，阅读补丁")),
                ("shift+tab, esc", t("Back to the list, close", "返回列表，关闭")),
            ]),
        ]
        product = [(name + (f"  {self.commands[name].keys}" if self.commands[name].keys else ""),
                    self.command_title(name)) for name in self.commands if name in self.product_commands]
        if product:
            sections.insert(0, (self.product_name or t("Product", "产品"), product))
        sections.append((t("Leader", "前导键"), leader))
        self.push_screen(HelpScreen(t("Keyboard shortcuts", "快捷键"), sections,
                                    t("↑↓ scroll   PgUp/PgDn page   Esc close", "↑↓ 滚动   PgUp/PgDn 翻页   Esc 关闭")))

    def action_leader(self) -> None:
        if len(self.screen_stack) > 1 or not self.state:
            return
        if self.focused is self.composer and not self.composer.selection.is_empty:
            # With text selected, ctrl+x keeps its editing meaning.
            self.composer.action_cut()
            return
        self.prompt.dismiss_choices()
        keys = [(key, name, self.command_title(name)) for key, name in self.leader_keys]
        self.push_screen(LeaderScreen("ctrl+x", keys), lambda name: self.command(name) if name else None)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in {"scroll_transcript", "transcript_edge", "leader"}:
            if len(self.screen_stack) > 1 or not self.default_screen_ready:
                return False
            if action != "leader" and (self.open_review is not None and (
                    self.screen.has_class("review-only") or self.review in getattr(self.focused, "ancestors_with_self", []))):
                return False
        return True

    def action_scroll_transcript(self, direction: int) -> None:
        self.log_view.scroll_relative(y=direction * max(1, self.log_view.size.height // 2), animate=False)

    def action_transcript_edge(self, edge: str) -> None:
        if edge == "home":
            if self.state.get("has_older"):
                self.move_to_page("first")
            else:
                self.log_view.scroll_home(animate=False)
        elif self.state.get("has_newer"):
            self.move_to_page("latest")
        else:
            self.log_view.scroll_end(animate=False)

    def move_to_page(self, direction: str) -> None:
        scroll = self.log_view.scroll_end if direction in {"older", "latest"} else self.log_view.scroll_home
        self.mutate(self.controller.page_history, direction,
                    after=lambda: self.call_after_refresh(scroll, animate=False, immediate=True))

    def interrupt_armed(self) -> bool:
        return (self.interrupt_armed_at is not None
                and time.monotonic() - self.interrupt_armed_at < _INTERRUPT_WINDOW_S)

    def action_escape(self) -> None:
        if self.open_review is not None:
            self.action_close_diff()
        elif self.state.get("busy") and (turn_id := self.state.get("active_turn_id")):
            if self.interrupt_armed():
                self.interrupt_armed_at = None
                self.stop_turn(turn_id)
            else:
                self.interrupt_armed_at = time.monotonic()
            self.update_footer()
        elif self.focused is not self.composer:
            self.composer.focus()

    def action_help_quit(self) -> None:
        if not self.default_screen_ready or self.composer.text:
            return
        now = time.monotonic()
        if self.quit_armed_at is not None and now - self.quit_armed_at < _QUIT_WINDOW_S:
            self.exit()
            return
        self.quit_armed_at = now
        self.notify(self.t("Press ctrl+c again to quit", "再按一次 ctrl+c 退出"), timeout=_QUIT_WINDOW_S)

    def command(self, text: str) -> None:
        parts = text.split(maxsplit=1)
        name = parts[0]
        if name == "/restart":
            self.prompt.prepare_restart()
            return
        if name not in self.commands and name != "/":
            self.notify(self.t("Unknown command. Use // for a literal slash, or type / to list commands.",
                               "未知命令。以 // 开头可发送字面斜杠，输入 / 可查看命令。"))
            return
        if self.composer.text.strip() == text:
            self.composer.clear()
        if name in self.product_commands:
            self.run_product_command(name, parts[1].strip() if len(parts) > 1 else "")
        elif name == "/new":
            self.mutate(self.controller.new_session)
        elif name == "/sessions":
            self.action_sessions()
        elif name == "/models":
            self.models()
        elif name == "/diff":
            self.ensure_trust(lambda: self.choose_diff(parts[1] if len(parts) > 1 else ""))
        elif name == "/permissions":
            self.permissions()
        elif name == "/stop":
            if turn_id := self.state.get("active_turn_id"):
                self.stop_turn(turn_id)
        elif name == "/retry":
            self.mutate(self.controller.retry)
        elif name == "/themes":
            self.themes()
        elif name == "/sidebar":
            self.sidebar_enabled = not self.sidebar_enabled
            self.apply_layout(self.size.width)
            if self.size.width < _SIDEBAR_MIN_WIDTH:
                self.notify(self.t("The sidebar needs a terminal wider than 120 columns.",
                                   "终端宽度超过 120 列时才显示侧栏。"))
        elif name == "/help":
            self.action_help()
        elif name == "/quit":
            self.exit()
        else:
            self.action_commands()

    @work
    async def stop_turn(self, turn_id: str) -> None:
        try:
            await self.call(self.controller.stop, turn_id)
            await self.refresh_view()
        except Exception as exc:
            self.show_problem(exc)

    # -- Review -------------------------------------------------------------------------------

    def choose_diff(self, key: str = "") -> None:
        choices = [Choice("workspace", self.t("Current workspace", "当前工作区"))]
        choices.extend(Choice(t["id"], state_label(t["title"], self.chinese)) for t in self.state["turns"])
        if key and key not in {c.key for c in choices}:
            self.notify(self.t("Unknown turn", "轮次不存在"))
        elif key or len(choices) == 1:
            self.load_diff(key or "workspace")
        else:
            self.pick(self.t("Review changes", "审阅改动"), choices, lambda k: self.load_diff(k) if k else None)

    def load_diff(self, key: str) -> None:
        self.review_epoch += 1
        self.read_diff(key, self.review_epoch)

    @work
    async def read_diff(self, key: str, serial: int) -> None:
        is_worktree = key == "workspace"
        scope, turn = ("workspace", None) if is_worktree else ("turn", key)
        try:
            data = await self.call(self.controller.diff, scope, turn)
        except Exception as exc:
            if serial == self.review_epoch:
                self.action_close_diff()
                self.show_problem(exc)
            return
        if serial != self.review_epoch or not self.state["trusted"]:
            return
        scope_key = (scope, turn)
        self.review.show_document(ReviewDocument.parse(data, is_worktree), workspace=is_worktree,
                                  keep_selection=self.open_review == scope_key)
        self.open_review = scope_key
        self.review.display = True
        self.prompt.dismiss_choices()
        self.apply_layout(self.size.width)
        self.review.choices.focus()

    def action_close_diff(self) -> None:
        self.review_epoch += 1
        was_open = self.open_review is not None
        self.open_review = None
        if self.default_screen_ready:
            self.review.display = False
            self.review.clear_document()
            self.apply_layout(self.size.width)
            if was_open and len(self.screen_stack) == 1:
                self.composer.focus()

    # -- Mouse --------------------------------------------------------------------------------

    @on(Button.Pressed, "#older")
    @on(Button.Pressed, "#newer")
    def change_page(self, event: Button.Pressed) -> None:
        direction = event.button.id
        if direction in {"older", "newer"}:
            self.move_to_page(direction)

    @on(Button.Pressed, ".turn-diff")
    def click_turn(self, event: Button.Pressed) -> None:
        assert isinstance(event.button, TurnDiff)
        self.load_diff(event.button.turn_id)

    @on(Sidebar.OpenTurn)
    def sidebar_turn(self, event: Sidebar.OpenTurn) -> None:
        self.ensure_trust(lambda: self.load_diff(event.turn_id))

    @on(Button.Pressed, "#jump-latest")
    def jump_latest(self) -> None:
        self.action_transcript_edge("end")

    @on(Button.Pressed, "#permissions")
    def click_permissions(self) -> None:
        self.permissions()

    @on(Button.Pressed, "#refresh-review")
    def refresh_workspace_diff(self) -> None:
        if self.open_review == ("workspace", None):
            self.load_diff("workspace")

    @on(Button.Pressed, "#review-close")
    def close_review(self) -> None:
        self.action_close_diff()


def _version() -> str:
    from agent_libos import __version__

    return __version__
