"""A product brands the workbench and adds commands without forking it."""
import asyncio
from typing import Any

import pytest
from rich.cells import cell_len
from textual.widgets import Static

from agent_libos.api.tui.app import WorkbenchApp
from agent_libos.api.tui.product import ProductCommand, ProductUI, WorkbenchProduct
from agent_libos.api.tui.ui_dialogs import HelpScreen, LeaderScreen, Picker, TextScreen
from agent_libos.api.tui.ui_language import LANGUAGE_ENV
from agent_libos.api.tui.ui_transcript import UserMessage
from tests.support.tui import WorkbenchFixture


class SampleProduct(WorkbenchProduct):
    name = "COD-Agent"
    language = "zh"
    commands = (
        # "l" is the built-in leader for /sessions, so /lab gets no leader key.
        ProductCommand("/lab", "Choose lab", "选择实验", leader_key="l", suggested=True, takes_argument=True),
        ProductCommand("/doctor", "Check environment", "检查环境", leader_key="e"),
        # Built-in names win, and a taken leader key is not reassigned.
        ProductCommand("/new", "Shadowed", "被覆盖"),
        ProductCommand("/setup", "Settings", "设置", leader_key="e"),
        ProductCommand("/crash", "Crash", "崩溃"),
        ProductCommand("not a command", "Bad", "无效"),
    )

    def __init__(self, hint: str | None = None) -> None:
        self.lab = "lab1"
        self.hint = hint
        self.calls: list[tuple[str, str]] = []

    def home_title(self) -> list[str]:
        return ["COD-Agent", "计算机组成原理 · 排障助手"]

    def home_text(self, chinese: bool) -> str:
        return "只读你的仓库，帮你定位问题。" if chinese else "Reads your repository to find problems."

    def trust_detail(self, chinese: bool) -> str:
        return "只读项目文件；只在 .cod-agent/work/ 下写入。" if chinese else "Read-only; writes only .cod-agent/work/."

    def status_text(self, chinese: bool) -> str:
        return f"实验 {self.lab}" if chinese else f"lab {self.lab}"

    def missing_model_hint(self, chinese: bool) -> str | None:
        return self.hint

    def run_command(self, ui: ProductUI, name: str, argument: str) -> None:
        self.calls.append((name, argument))
        if name == "/lab" and argument:
            self.lab = argument
            ui.refresh_product()
        elif name == "/lab":
            ui.pick_choice(ui.t("Lab", "实验"), [("lab1", "Lab 1"), ("lab2", "Lab 2")], self.chosen,
                           detail="当前实验", current=self.lab)
        elif name == "/doctor":
            ui.run_background(lambda: "\n".join(f"检查 {index}：正常" for index in range(60)),
                              lambda text: ui.show_text(ui.t("Environment", "环境检查"), text))
        elif name == "/setup":
            ui.request_exit("setup")
        elif name == "/crash":
            raise RuntimeError("token sk-live-secret leaked")

    def chosen(self, key: str | None) -> None:
        if key:
            self.lab = key
            ui = self.ui
            ui.notify_text(f"已切换到 {key}")
            ui.set_composer_text(f"请帮我看看 {key} 的仿真")
            ui.refresh_product()


@pytest.fixture(autouse=True)
def _plain_terminal(monkeypatch) -> None:
    for name in (LANGUAGE_ENV, "TERM_PROGRAM"):
        monkeypatch.delenv(name, raising=False)


def _app(bench: WorkbenchFixture, product: SampleProduct) -> WorkbenchApp:
    app = WorkbenchApp(bench, product=product)
    product.ui = app
    return app


def _messages(app: WorkbenchApp) -> list[str]:
    return [str(note.message) for note in app._notifications]


def test_product_brands_home_status_and_trust_dialog() -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        bench.state["trusted"] = False
        product = SampleProduct()
        app = _app(bench, product)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert app.chinese and app.product_exit is None and app.title == "COD-Agent"
            assert str(app.query_one("#wordmark", Static).content) == "COD-Agent\n计算机组成原理 · 排障助手"
            text = app.query_one("#home-text", Static)
            assert text.display and str(text.content) == "只读你的仓库，帮你定位问题。"
            assert not app.query_one("#home-tip", Static).display
            status = str(app.status_line.content)
            assert status.startswith("COD-Agent") and "实验 lab1" in status
            await pilot.click("#permissions")
            await pilot.pause()
            assert isinstance(app.screen, Picker)
            assert "只读项目文件；只在 .cod-agent/work/ 下写入。" in app.screen.detail
            await pilot.press("escape")
            # The status bar follows the product on every snapshot.
            product.lab = "lab4"
            await app.refresh_view()
            assert "实验 lab4" in str(app.status_line.content)

    asyncio.run(scenario())


def test_product_commands_join_palette_help_completion_and_leader() -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        product = SampleProduct()
        app = _app(bench, product)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert "not a command" not in app.commands and app.commands["/new"].chinese == "新建会话"
            assert app.commands["/lab"].keys == "" and app.commands["/setup"].keys == ""
            assert app.commands["/doctor"].keys == "ctrl+x e"
            # The palette lists each command once, suggestions first, in aligned columns.
            await pilot.press("ctrl+p")
            assert isinstance(app.screen, Picker)
            choices = app.screen.choices
            keys = [choice.key for choice in choices]
            assert len(keys) == len(set(keys)) and keys[:4] == ["/new", "/sessions", "/diff", "/models"]
            groups = {choice.key: choice.group for choice in choices}
            assert groups["/lab"] == "建议" and groups["/doctor"] == groups["/setup"] == "COD-Agent"
            assert len({cell_len(choice.label) - len(choice.key) for choice in choices}) == 1
            await pilot.press("escape")
            # F1 lists the product's commands first, under its name.
            await pilot.press("f1")
            assert isinstance(app.screen, HelpScreen)
            title, rows = app.screen.sections[0]
            assert title == "COD-Agent"
            assert ("/doctor  ctrl+x e", "检查环境") in rows and ("/lab", "选择实验") in rows
            await pilot.press("escape")
            # The leader key runs a product command; its result opens in a scrollable text view.
            await pilot.press("ctrl+x")
            assert isinstance(app.screen, LeaderScreen)
            assert ("e", "/doctor", "检查环境") in app.screen.keys
            assert all(name != "/lab" for _, name, _ in app.screen.keys)
            await pilot.press("e")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert isinstance(app.screen, TextScreen)
            assert app.screen.body_text.startswith("检查 0：正常") and product.calls == [("/doctor", "")]
            await pilot.press("escape")
            # A command that takes an argument waits for it after completion.
            app.composer.focus()
            await pilot.press("/", "l", "a", "tab")
            assert app.composer.text == "/lab " and product.calls == [("/doctor", "")]
            await pilot.press(*"lab3", "enter")
            await pilot.pause()
            assert product.calls[-1] == ("/lab", "lab3") and app.composer.text == ""
            assert "实验 lab3" in str(app.status_line.content) and not bench.sent

    asyncio.run(scenario())


def test_product_pick_choice_notifies_and_fills_the_composer() -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        product = SampleProduct()
        app = _app(bench, product)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app.composer.focus()
            # Enter in the completion list waits for an optional argument; a second Enter runs it.
            await pilot.press(*"/lab", "enter")
            assert app.composer.text == "/lab " and not product.calls
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, Picker) and app.screen.detail == "当前实验"
            assert [(choice.key, choice.current) for choice in app.screen.choices] == [("lab1", True), ("lab2", False)]
            await pilot.press("down", "enter")
            await pilot.pause()
            assert len(app.screen_stack) == 1 and product.lab == "lab2"
            assert "已切换到 lab2" in _messages(app)
            assert app.composer.text == "请帮我看看 lab2 的仿真" and app.focused is app.composer
            assert "实验 lab2" in str(app.status_line.content)

    asyncio.run(scenario())


def test_failing_product_command_shows_a_safe_notice_and_exit_returns_a_code() -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        product = SampleProduct()
        app = _app(bench, product)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app.composer.focus()
            await pilot.press(*"/crash", "enter")
            await pilot.pause()
            messages = _messages(app)
            assert any(message.startswith("操作失败") for message in messages)
            assert all("sk-live-secret" not in message for message in messages)
            assert app.is_running
            await pilot.press(*"/setup", "enter")
            await pilot.pause()
        assert app.product_exit == "setup"

    asyncio.run(scenario())


class _BrokenHooks(SampleProduct):
    def status_text(self, chinese: bool) -> str:
        raise RuntimeError("status backend down")

    def home_text(self, chinese: bool) -> str:
        raise RuntimeError("no text")


def test_broken_presentation_hooks_keep_the_workbench_usable() -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        app = _app(bench, _BrokenHooks())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert str(app.status_line.content).startswith("COD-Agent")
            assert not app.query_one("#home-text", Static).display
            await app.refresh_view()
            app.composer.focus()
            await pilot.press(*"hi", "enter")
            await app.workers.wait_for_complete()
            assert bench.sent and bench.sent[0][0] == "hi"

    asyncio.run(scenario())


@pytest.mark.parametrize(("hint", "expected"), [
    ("请先运行 cod-agent setup 配置模型密钥。", "请先运行 cod-agent setup 配置模型密钥。"),
    (None, "所选模型需要环境变量 TEST_KEY。请设置后重新启动，或用 /models 选择其他模型。"),
])
def test_missing_model_credentials_block_sending_with_a_hint(hint, expected) -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        bench.state["model"] = "keyed"
        app = _app(bench, SampleProduct(hint))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app.composer.focus()
            await pilot.press(*"hello", "enter")
            await pilot.pause()
            assert not bench.sent and app.composer.text == "hello"
            assert app.notice.display and str(app.notice.content) == "◆ " + expected
            # Shell input does not need a model.
            app.composer.clear()
            await pilot.press(*"!ls", "enter")
            await app.workers.wait_for_complete()
            assert [text for text, _ in bench.sent] == ["!ls"]
            # Choosing a ready model clears the notice; the next message goes out.
            bench.select_model("local")
            await app.refresh_view()
            assert not app.notice.display
            app.composer.focus()
            await pilot.press(*"hello", "enter")
            await app.workers.wait_for_complete()
            assert [text for text, _ in bench.sent] == ["!ls", "hello"]

    asyncio.run(scenario())


def test_english_generic_missing_model_hint_names_the_variable() -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        bench.state["model"] = "keyed"
        app = WorkbenchApp(bench, language="en")
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app.composer.focus()
            await pilot.press(*"hello", "enter")
            await pilot.pause()
            assert not bench.sent
            assert str(app.notice.content) == ("◆ The selected model needs the environment variable TEST_KEY. "
                                               "Set it and restart, or choose another model with /models.")

    asyncio.run(scenario())


def test_vscode_terminal_points_to_slash_commands(monkeypatch) -> None:
    monkeypatch.setenv("TERM_PROGRAM", "vscode")

    async def scenario() -> None:
        bench = WorkbenchFixture()
        app = _app(bench, SampleProduct())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            tip = "在 VS Code 中，ctrl+p 和 F1 可能被 VS Code 占用；输入 / 即可使用命令，始终有效。"
            assert str(app.hint.content).startswith("/ 命令")
            home_tip = app.query_one("#home-tip", Static)
            assert home_tip.display and str(home_tip.content) == tip
            assert tip in _messages(app)
            app.action_help()
            assert isinstance(app.screen, HelpScreen)
            anywhere = dict(app.screen.sections)["全局"]
            assert anywhere[0][0] == "/"

    asyncio.run(scenario())


def test_usage_prefers_provider_reported_counts() -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        bench.state.update(
            has_history=True, items=[{"id": "u", "kind": "user", "text": "hi", "turn_id": "t1"}],
            usage={"calls": 9, "tokens": 99_999},
            usage_reported={"calls": 3, "prompt_tokens": 1_000, "completion_tokens": 234,
                            "cached_tokens": 512, "total_tokens": 1_234},
        )
        app = _app(bench, SampleProduct())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert "1.2K token" in str(app.hint.content) and "100K" not in str(app.hint.content)
            await pilot.resize_terminal(160, 40)
            await pilot.pause()
            await app.refresh_view()
            await pilot.pause()
            assert app.sidebar.display
            context = str(app.sidebar.context.content)
            assert "1.2K token · 3 次调用" in context and "输入 1K · 输出 234 · 缓存 512" in context
            assert str(app.sidebar.footer.content).startswith("COD-Agent · Agent libOS")
            bench.state.pop("usage_reported")
            await app.refresh_view()
            context = str(app.sidebar.context.content)
            assert "100K token · 9 次调用" in context and "输入" not in context

    asyncio.run(scenario())


def test_messages_sent_while_a_turn_runs_are_marked_as_follow_ups() -> None:
    async def scenario() -> None:
        bench = WorkbenchFixture()
        bench.state.update(
            has_history=True, busy=True, active_turn_id="t1", status="running",
            items=[{"id": "u1", "kind": "user", "text": "第一条", "turn_id": "t1"},
                   {"id": "a1", "kind": "assistant", "text": "正在查看", "turn_id": "t1"},
                   {"id": "u2", "kind": "user", "text": "补充：用的是 lab2", "turn_id": "t1"}],
        )

        def submit(text: str, *, request_id: str) -> Any:
            bench.sent.append((text, request_id))
            return "t1"

        bench.submit = submit
        app = _app(bench, SampleProduct())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            first, second = list(app.query(UserMessage))
            assert not list(first.query(".follow-up"))
            note = second.query_one(".follow-up", Static)
            assert str(note.content) == "↳ 已作为补充消息加入当前轮次"
            app.composer.focus()
            await pilot.press(*"再补充一句", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert bench.sent[-1][0] == "再补充一句"
            assert "已作为补充消息加入当前轮次" in _messages(app)

    asyncio.run(scenario())
