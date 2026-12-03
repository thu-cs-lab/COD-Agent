"""Workbench chrome: the home wordmark and the session sidebar."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from rich.cells import cell_len
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from .presentation import terminal_text
from .ui_labels import compact_number, state_label
from .ui_transcript import glyph_text


_LETTERS = {
    "a": ("▄▀█", "█▀█"), "g": ("█▀▀", "█▄█"), "e": ("█▀▀", "██▄"), "n": ("█▄ █", "█ ▀█"), "t": ("▀█▀", " █ "),
    "l": ("█  ", "█▄▄"), "i": ("█", "█"), "b": ("█▄▄", "█▄█"), "o": ("█▀█", "█▄█"), "s": ("█▀", "▄█"),
}


def wordmark() -> Text:
    """Two-row block lettering: a muted "agent" and a bold "libOS"."""
    rows = []
    for row in range(2):
        line = Text()
        for word, style in (("agent", "dim"), ("libos", "bold")):
            if line:
                line.append("   ")
            line.append(" ".join(_LETTERS[letter][row] for letter in word), style=style)
        rows.append(line)
    return Text("\n").join(rows)


def display_path(path: str, limit: int | None = None) -> str:
    """Abbreviate the home directory the way shells do; a limit keeps the path's end."""
    try:
        relative = Path(path).relative_to(Path.home())
        shown = "~" if str(relative) == "." else f"~/{relative}"
    except ValueError:
        shown = path
    shown = terminal_text(shown, multiline=False)
    if limit is not None and cell_len(shown) > limit:
        while shown and cell_len(shown) > limit - 1:
            shown = shown[1:]
        shown = "…" + shown
    return shown


def _count(value: Any) -> int:
    return value if type(value) is int and value >= 0 else 0


def usage_figures(state: dict[str, Any]) -> dict[str, int] | None:
    """Provider-reported usage of the latest turn when present, else the Runtime's counters."""
    reported = state.get("usage_reported")
    if isinstance(reported, dict) and (_count(reported.get("calls")) or _count(reported.get("total_tokens"))):
        return {"calls": _count(reported.get("calls")), "tokens": _count(reported.get("total_tokens")),
                "prompt": _count(reported.get("prompt_tokens")),
                "completion": _count(reported.get("completion_tokens")),
                "cached": _count(reported.get("cached_tokens")), "reported": 1}
    usage = state.get("usage")
    if isinstance(usage, dict) and (_count(usage.get("tokens")) or _count(usage.get("calls"))):
        return {"calls": _count(usage.get("calls")), "tokens": _count(usage.get("tokens")), "reported": 0}
    return None


def usage_total(figures: dict[str, int], chinese: bool) -> str:
    """Tokens and model calls, for example ``12.3K tokens · 3 calls``."""
    tokens, calls = compact_number(figures["tokens"]), figures["calls"]
    if chinese:
        return f"{tokens} token · {calls} 次调用"
    return f"{tokens} tokens · {calls} {'call' if calls == 1 else 'calls'}"


def usage_split(figures: dict[str, int], chinese: bool) -> str:
    """Input, output and cached tokens as the provider reported them; empty otherwise."""
    if not figures.get("reported"):
        return ""
    parts = [("输入 " if chinese else "in ") + compact_number(figures["prompt"]),
             ("输出 " if chinese else "out ") + compact_number(figures["completion"])]
    if figures.get("cached"):
        parts.append(("缓存 " if chinese else "cached ") + compact_number(figures["cached"]))
    return " · ".join(parts)


class Sidebar(VerticalScroll):
    """Session context beside the transcript on wide terminals."""

    class OpenTurn(Message):
        def __init__(self, turn_id: str) -> None:
            super().__init__()
            self.turn_id = turn_id

    WIDTH = 42  # The CSS width below; the footer budgets space before layout runs.
    DEFAULT_CSS = """
    Sidebar { width: 42; height: 1fr; padding: 1 2; background: $surface; border-left: none; }
    Sidebar .sidebar-title { text-style: bold; height: auto; margin-bottom: 1; }
    Sidebar .sidebar-heading { text-style: bold; color: $text-muted; height: 1; margin-top: 1; }
    Sidebar .sidebar-text { height: auto; }
    Sidebar #sidebar-turns { height: auto; max-height: 12; border: none; padding: 0; background: $surface; }
    Sidebar .sidebar-footer { color: $text-muted; height: auto; margin-top: 1; }
    """

    def __init__(self, translate: Callable[[str, str], str], chinese: bool, product_name: str = "") -> None:
        super().__init__(id="sidebar")
        self.t = translate
        self.chinese = chinese
        self.product_name = product_name
        self.heading = Static("", classes="sidebar-title", markup=False)
        self.context = Static("", classes="sidebar-text", markup=False)
        self.turns = OptionList(id="sidebar-turns", markup=False, compact=True)
        self.project = Static("", classes="sidebar-text", markup=False)
        self.footer = Static("", classes="sidebar-footer", markup=False)
        self.turn_ids: list[str] = []

    def compose(self) -> ComposeResult:
        yield self.heading
        yield Static(self.t("Usage", "用量"), classes="sidebar-heading", markup=False)
        yield self.context
        yield Static(self.t("Turns", "轮次"), classes="sidebar-heading", markup=False)
        yield self.turns
        yield Static(self.t("Project", "项目"), classes="sidebar-heading", markup=False)
        yield self.project
        yield self.footer

    def update_state(self, state: dict[str, Any], title: str, model: str, version: str) -> None:
        self.heading.update(Text(title))
        figures = usage_figures(state)
        context = Text(model)
        if figures is not None:
            context.append("\n" + usage_total(figures, self.chinese), style="dim")
            if split := usage_split(figures, self.chinese):
                context.append("\n" + split, style="dim")
        else:
            context.append("\n" + self.t("No model calls yet", "尚无模型调用"), style="dim")
        self.context.update(context)
        turns = state.get("turns") or []
        ids = [turn["id"] for turn in turns]
        prompts = []
        for turn in turns:
            line = Text()
            line.append_text(glyph_text(turn["title"]))
            line.append(" " + state_label(turn["title"], self.chinese))
            # One row per turn: the list does not wrap long states.
            line.truncate(self.WIDTH - 5, overflow="ellipsis")
            prompts.append(Option(line))
        highlighted = self.turns.highlighted
        if ids != self.turn_ids or self.turns.option_count != len(prompts):
            self.turns.set_options(prompts)
        else:
            for index, prompt in enumerate(prompts):
                self.turns.replace_option_prompt_at_index(index, prompt.prompt)
        self.turns.highlighted = highlighted if highlighted is not None and highlighted < len(prompts) else None
        self.turn_ids = ids
        self.turns.display = bool(prompts)
        project = Text(display_path(state["project"]))
        trusted = state.get("trusted")
        project.append("\n")
        project.append("● " if trusted else "○ ", style="green" if trusted else "yellow")
        project.append(self.t("Trusted", "已信任") if trusted else self.t("Untrusted project", "项目未获信任"),
                       style="dim" if trusted else "yellow")
        self.project.update(project)
        name = terminal_text(self.product_name, multiline=False)
        engine = f"Agent libOS {version}"
        self.footer.update(Text(f"{name} · {engine}" if name and name != "Agent libOS" else engine, style="dim"))

    @on(OptionList.OptionSelected, "#sidebar-turns")
    def open_turn(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if 0 <= event.option_index < len(self.turn_ids):
            self.post_message(self.OpenTurn(self.turn_ids[event.option_index]))


class Home(Vertical):
    """The empty-session wordmark (or a product's title) above the composer."""

    DEFAULT_CSS = """
    Home { height: auto; width: 100%; align-horizontal: center; margin-bottom: 1; }
    Home > Static { width: auto; height: auto; }
    Home #home-text { max-width: 75; color: $text-muted; margin-top: 1; }
    Home #home-tip { max-width: 75; color: $text-muted; margin-top: 1; }
    """

    def compose(self) -> ComposeResult:
        yield Static(wordmark(), id="wordmark", markup=False)
        yield Static("", id="home-text", markup=False)
        yield Static("", id="home-tip", markup=False)

    def on_mount(self) -> None:
        for name in ("#home-text", "#home-tip"):
            self.query_one(name).display = False

    def set_product(self, title: list[str] | None, text: str | None, tip: str = "") -> None:
        """Show a product's title lines and introduction; None keeps the stock wordmark."""
        lines = [terminal_text(str(line), multiline=False) for line in title or []]
        self.query_one("#wordmark", Static).update(Text("\n".join(lines), style="bold") if lines else wordmark())
        for name, value in (("#home-text", text), ("#home-tip", tip)):
            widget = self.query_one(name, Static)
            shown = terminal_text(value).strip("\n") if isinstance(value, str) else ""
            widget.update(Text(shown))
            widget.display = bool(shown)
