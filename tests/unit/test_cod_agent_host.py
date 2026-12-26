"""COD-Agent Host pieces: settings, providers, configuration, usage log and CLI."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from agent_libos.config import DEFAULT_CONFIG

from cod_agent import __version__
from cod_agent.config import PROFILE_ID, TUTOR_IMAGE_ID, build_config, model_profile
from cod_agent.labs import LAB_IDS, ProjectState, lab
from cod_agent.modelcheck import ModelCheck
from cod_agent.providers import (
    DEFAULT_CONTEXT_WINDOW, MIN_CONTEXT_WINDOW, parse_token_count, service_id, valid_base_url,
)
from cod_agent.settings import (
    KEY_ENV, ModelSettings, Settings, forget_api_key, load_api_key, load_settings, mask_key, save_api_key,
    save_settings,
)
from cod_agent.usage_log import append_turn, ensure_product_dir, export_markdown, read_entries, render_markdown


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "cod-home"
    monkeypatch.setenv("COD_AGENT_HOME", str(home))
    return home


def _model(**overrides: object) -> ModelSettings:
    values: dict[str, object] = {"provider": "api.example.com", "base_url": "https://api.example.com/v1",
                                 "model": "example-chat", "context_window": 131_072}
    values.update(overrides)
    return ModelSettings(**values)  # type: ignore[arg-type]


def test_settings_round_trip_and_key_file_is_private(_private_home: Path) -> None:
    assert not load_settings().configured
    save_settings(Settings(model=_model(), language="zh"))
    save_api_key("api.example.com", "sk-test-0123456789")
    loaded = load_settings()
    assert loaded.model == _model()
    assert loaded.language == "zh"
    assert load_api_key("api.example.com") == "sk-test-0123456789"
    credentials = _private_home / "config" / "credentials.json"
    assert "sk-test-0123456789" not in (_private_home / "config" / "settings.json").read_text(encoding="utf-8")
    if os.name == "posix":
        assert stat.S_IMODE(credentials.stat().st_mode) == 0o600
    forget_api_key("api.example.com")
    assert load_api_key("api.example.com") is None


@pytest.mark.parametrize("key", ["", "has space", "two\nlines", "x" * 600, "sk-全角", "sk-\x07bell"])
def test_invalid_api_keys_are_refused(key: str) -> None:
    with pytest.raises(ValueError):
        save_api_key("api.example.com", key)


def test_mask_key_never_reveals_the_middle() -> None:
    masked = mask_key("sk-abcdefghijklmnop")
    assert masked.startswith("sk-") and masked.endswith("mnop") and "ghij" not in masked
    assert mask_key(None) == "（未设置）"


@pytest.mark.parametrize("url, ok", [
    ("https://api.example.com", True),
    ("https://example.com/v1", True),
    ("http://127.0.0.1:8000/v1", True),
    ("http://example.com/v1", False),
    ("https://user:pass@example.com/v1", False),
    ("https://example.com/v1?key=1", False),
    ("ftp://example.com", False),
    ("https://example.com:99999/v1", False),
])
def test_base_url_validation(url: str, ok: bool) -> None:
    assert valid_base_url(url) is ok


@pytest.mark.parametrize(("url", "slot"), [
    ("https://API.Example.com/v1", "api.example.com"),
    ("https://api.example.com:8443/v1/", "api.example.com:8443"),
    ("http://127.0.0.1:8000/v1", "127.0.0.1:8000"),
    ("http://[::1]:8000/v1", "[::1]:8000"),
])
def test_keys_are_stored_per_service_host(url: str, slot: str) -> None:
    assert service_id(url) == slot


@pytest.mark.parametrize(("text", "tokens"), [
    ("262144", 262_144), ("131,072", 131_072), ("128k", 128_000), ("128K", 128_000), ("1M", 1_000_000),
    ("1.5m", 1_500_000), (" 64_000 ", 64_000), ("", None), ("abc", None), ("12.5", None), ("-1", None),
    ("128kb", None), ("32k", 32_000), ("256k", 256_000),
])
def test_context_windows_accept_plain_and_k_m_counts(text: str, tokens: int | None) -> None:
    assert parse_token_count(text) == tokens


def test_no_provider_is_preset_and_the_default_window_is_262144() -> None:
    from cod_agent import providers

    assert DEFAULT_CONTEXT_WINDOW == 262_144
    assert not hasattr(providers, "PRESETS")
    # Nothing in the package names a provider's endpoint or a course gateway.
    root = Path(providers.__file__).parent
    sources = "\n".join(path.read_text(encoding="utf-8") for path in root.rglob("*.py"))
    for needle in ("api.deepseek.com", "dashscope.aliyuncs.com", "open.bigmodel.cn", "siliconflow", "volces.com"):
        assert needle not in sources
    assert not (root / "course.toml").exists()


def test_config_binds_tutor_image_and_single_profile() -> None:
    config = build_config(Settings(model=_model()))
    assert config.runtime.coding_image_id == TUTOR_IMAGE_ID == f"cod-tutor:{__version__}"
    assert list(config.llm.profiles) == [PROFILE_ID]
    assert config.llm.default_profile_id == PROFILE_ID
    assert config.llm.persist_full_io is False
    profile = config.llm.profiles[PROFILE_ID]
    assert profile.api_key_env == KEY_ENV and profile.api_mode == "chat" and profile.allow_custom_base_url
    assert profile.max_total_tokens_per_call == 131_072
    assert profile.max_input_tokens_per_call + profile.max_tokens == 131_072
    # Thinking tokens billed past max_tokens stay inside the per-call reserve.
    assert profile.reserved_completion_tokens == 131_072 > profile.max_tokens
    assert config.tools.filesystem_read_hard_limit_bytes >= 32 * 1024 * 1024


def test_unconfigured_profile_points_at_no_provider() -> None:
    profile = model_profile(Settings())
    host = urlsplit(profile.base_url).hostname or ""
    # A reserved name that never resolves: nothing can reach a provider before setup.
    assert host.endswith(".invalid")
    assert profile.api_key_env == KEY_ENV


def test_unconfigured_settings_never_export_an_environment_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from cod_agent import launcher

    monkeypatch.setattr(launcher, "_KEY_AT_START", "sk-from-environment-1")
    monkeypatch.setenv(KEY_ENV, "sk-from-environment-1")
    launcher.prepare_environment(Settings())
    # The workbench then reports the key as missing and refuses to send.
    assert os.environ.get(KEY_ENV) is None
    launcher.prepare_environment(Settings(model=_model()))
    assert os.environ[KEY_ENV] == "sk-from-environment-1"


def test_a_slow_model_gets_one_long_attempt_and_at_most_one_retry() -> None:
    config = build_config(Settings(model=_model()))
    profile = config.llm.profiles[PROFILE_ID]
    # Requests are not streamed and a timed-out request is still billed: a slow
    # but working provider must not be cut off and asked again inside one call.
    assert profile.timeout_s >= profile.logical_call_timeout_s >= DEFAULT_CONFIG.llm.timeout_s
    gui = config.gui
    retries = gui.tui_model_auto_retries
    assert 1 + retries <= 2
    # Worst case before the student sees a timeout: the call plus the workbench's automatic retry.
    waits = [gui.tui_model_retry_backoff_s[min(i, len(gui.tui_model_retry_backoff_s) - 1)] for i in range(retries)]
    assert profile.logical_call_timeout_s * (1 + retries) + sum(waits) <= 11 * 60


@pytest.mark.parametrize("window", [8_192, 16_384, 24_576])
def test_context_windows_too_small_for_the_tutor_are_refused_clearly(window: int) -> None:
    with pytest.raises(ValueError, match=str(MIN_CONTEXT_WINDOW)):
        _model(context_window=window).validate()
    _model(context_window=MIN_CONTEXT_WINDOW).validate()


@pytest.mark.parametrize("window", ["0", "0k", "12k", "32k"])
def test_scripted_setup_with_a_small_window_fails_with_a_clear_message(
        window: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from cod_agent.cli import main

    monkeypatch.setenv("FIXTURE_KEY", "sk-fixture-000000")
    assert main(["setup", "--base-url", "https://gateway.example.edu.cn/v1", "--model", "m1",
                 "--context-window", window, "--key-env", "FIXTURE_KEY", "--no-test"]) == 2
    error = capsys.readouterr().err
    assert "上下文窗口" in error and str(MIN_CONTEXT_WINDOW) in error
    assert not load_settings().configured
    assert load_api_key("gateway.example.edu.cn") is None


def test_setup_with_only_zero_window_refuses_to_replace_or_reuse_saved_value(
        capsys: pytest.CaptureFixture[str]) -> None:
    from cod_agent.cli import main

    save_settings(Settings(model=_model()))
    assert main(["setup", "--context-window", "0"]) == 2
    assert str(MIN_CONTEXT_WINDOW) in capsys.readouterr().err
    assert load_settings().model == _model()


def test_setup_with_only_no_test_is_noninteractive_and_skips_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    from cod_agent import wizard
    from cod_agent.cli import main

    save_settings(Settings(model=_model()))
    save_api_key("api.example.com", "sk-fixture-000000")
    monkeypatch.setattr(wizard, "interactive_setup", lambda: pytest.fail("unexpected prompt"))
    monkeypatch.setattr(wizard, "check_model", lambda *_: pytest.fail("unexpected model request"))
    assert main(["setup", "--no-test"]) == 0
    assert load_settings().model == _model()


def test_lab_state_is_validated(tmp_path: Path) -> None:
    state = ProjectState(tmp_path)
    assert state.lab is None
    state.set_lab("lab4")
    assert state.lab == "lab4"
    with pytest.raises(ValueError):
        state.set_lab("lab9")
    state.set_lab(None)
    assert state.lab is None
    assert set(LAB_IDS) == {"ex0", "lab1", "lab2", "lab3", "lab4", "lab5", "lab6", "ex2"}
    assert lab("lab3").url.startswith("https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/")


def test_choosing_a_lab_keeps_the_product_folder_out_of_git(tmp_path: Path) -> None:
    # /lab works before the folder is trusted, so it must not leave an unignored .cod-agent/.
    ProjectState(tmp_path).set_lab("lab3")
    assert (tmp_path / ".cod-agent" / ".gitignore").read_text(encoding="utf-8").splitlines()[-1] == "*"
    git = shutil.which("git")
    if git is None:
        return
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run([git, "init", "-q"], cwd=tmp_path, check=True, env=env)
    status = subprocess.run([git, "status", "--porcelain", "--untracked-files=all"], cwd=tmp_path, check=True,
                            env=env, capture_output=True, text=True).stdout
    assert ".cod-agent" not in status


def _wizard(answers: list[str], key: str = "sk-test-0123456789",
            check: ModelCheck = ModelCheck(True, "ok")) -> tuple[int, list[str], list[tuple[ModelSettings, str | None]]]:
    from cod_agent.wizard import interactive_setup

    pending = iter(answers)
    prompts: list[str] = []
    tested: list[tuple[ModelSettings, str | None]] = []

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return next(pending, "")

    def test(model: ModelSettings, api_key: str | None) -> ModelCheck:
        tested.append((model, api_key))
        return check

    code = interactive_setup(ask=ask, ask_secret=lambda _prompt: key, test=test)
    return code, prompts, tested


def test_setup_wizard_asks_for_the_service_and_defaults_to_262144_tokens(
        capsys: pytest.CaptureFixture[str]) -> None:
    code, prompts, tested = _wizard(["https://api.example.com/v1", "example-chat", ""])

    assert code == 0
    out = capsys.readouterr().out
    assert "课程不指定服务商" in out and "sk-test-0123456789" not in out
    assert prompts[0].startswith("服务地址") and prompts[1].startswith("模型名称")
    assert "[262144]" in prompts[2]
    saved = load_settings().model
    assert saved == ModelSettings(provider="api.example.com", base_url="https://api.example.com/v1",
                                  model="example-chat", context_window=262_144)
    assert tested == [(saved, "sk-test-0123456789")]
    assert load_api_key("api.example.com") == "sk-test-0123456789"


def test_setup_wizard_keeps_values_for_the_same_service_but_not_its_key_for_another(
        capsys: pytest.CaptureFixture[str]) -> None:
    assert _wizard(["https://api.example.com/v1", "example-chat", "128k"])[0] == 0
    # Re-running setup: Enter keeps the address, model, window and stored key.
    code, prompts, tested = _wizard(["", "", ""], key="")
    assert code == 0
    assert "[https://api.example.com/v1]" in prompts[0] and "[example-chat]" in prompts[1]
    assert "[128000]" in prompts[2]
    assert tested[0][1] == "sk-test-0123456789"
    # Another host never receives the stored key.
    capsys.readouterr()
    code, prompts, tested = _wizard(["https://other.example.org/v1", "other-model", ""], key="")
    assert code == 1 and tested == []
    assert "没有输入 API Key" in capsys.readouterr().out
    assert "[262144]" in prompts[2] and not prompts[1].endswith("[example-chat]：")
    assert load_settings().model.base_url == "https://api.example.com/v1"


@pytest.mark.parametrize(("answers", "message"), [
    ([], "未做修改"),
    (["https://api.example.com/v1", ""], "没有填写模型名称"),
])
def test_setup_wizard_stops_on_empty_answers_without_saving(
        answers: list[str], message: str, capsys: pytest.CaptureFixture[str]) -> None:
    # An empty answer (also EOF) ends setup instead of asking forever.
    code, _prompts, tested = _wizard(answers)
    assert code == 1 and tested == []
    assert message in capsys.readouterr().out
    assert not load_settings().configured


def test_setup_wizard_reasks_bad_addresses_and_windows(capsys: pytest.CaptureFixture[str]) -> None:
    code, prompts, _tested = _wizard([
        "http://api.example.com/v1", "https://api.example.com/v1", "example-chat", "16k", "lots", "200000",
    ])
    assert code == 0
    out = capsys.readouterr().out
    assert "https://" in out and str(MIN_CONTEXT_WINDOW) in out
    assert sum(prompt.startswith("服务地址") for prompt in prompts) == 2
    assert sum(prompt.startswith("上下文窗口") for prompt in prompts) == 3
    assert load_settings().model.context_window == 200_000


def test_setup_wizard_refuses_a_malformed_key_before_testing(capsys: pytest.CaptureFixture[str]) -> None:
    code, _prompts, tested = _wizard(["https://api.example.com/v1", "example-chat", ""], key="sk-有空格 的key")
    assert code == 1 and tested == []
    assert "未保存" in capsys.readouterr().out


def test_setup_wizard_saves_a_failing_service_only_when_asked(capsys: pytest.CaptureFixture[str]) -> None:
    failing = ModelCheck(False, "模型服务拒绝了 API Key")
    assert _wizard(["https://api.example.com/v1", "example-chat", "", "n"], check=failing)[0] == 1
    assert not load_settings().configured
    assert _wizard(["https://api.example.com/v1", "example-chat", "", "y"], check=failing)[0] == 0
    assert load_settings().configured


def test_usage_log_appends_and_exports_markdown(tmp_path: Path) -> None:
    ensure_product_dir(tmp_path)
    assert (tmp_path / ".cod-agent" / ".gitignore").read_text(encoding="utf-8").splitlines()[-1] == "*"
    append_turn(tmp_path, {"turn": "t1", "lab": "lab3", "model": "deepseek-chat", "question": "为什么 ack 不来？",
                           "answer": "检查 stb 是否保持。\n第二行", "finished_at": "2026-12-03T08:00:00Z",
                           "files_written": [".cod-agent/work/tb.sv"], "usage": {"total_tokens": 1234}})
    append_turn(tmp_path, {"turn": "t2", "lab": "lab4", "model": "deepseek-chat", "question": "q2", "answer": "a2"})
    (tmp_path / ".cod-agent" / "ai-usage.jsonl").open("a", encoding="utf-8").write("not json\n")
    entries = list(read_entries(tmp_path))
    assert [entry["turn"] for entry in entries] == ["t1", "t2"]
    text = render_markdown(entries, lab="lab3")
    assert "> 为什么 ack 不来？" in text and "> 第二行" in text and "q2" not in text
    assert "`.cod-agent/work/tb.sv`" in text and "1234" in text
    path, count = export_markdown(tmp_path)
    assert count == 2 and path.parent == tmp_path / ".cod-agent" / "reports"
    assert json.loads((tmp_path / ".cod-agent" / "ai-usage.jsonl").read_text(encoding="utf-8").splitlines()[0])["v"] == 1


def test_cli_version_and_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from cod_agent.cli import main

    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert __version__ in capsys.readouterr().out
    assert main(["-C", str(tmp_path), "report"]) == 0
    assert "已导出 0 轮记录" in capsys.readouterr().out
    assert main(["-C", str(tmp_path), "report", "--lab", "lab9"]) == 2


def test_cli_scripted_setup_reads_key_from_environment(monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    from cod_agent.cli import main

    monkeypatch.setenv("FIXTURE_KEY", "sk-fixture-000000")
    assert main(["setup", "--base-url", "https://api.example.com/v1", "--model", "example-chat",
                 "--context-window", "131072", "--key-env", "FIXTURE_KEY", "--no-test"]) == 0
    assert load_settings().model == _model(context_window=131_072)
    assert load_api_key("api.example.com") == "sk-fixture-000000"
    assert "sk-fixture-000000" not in capsys.readouterr().out
    # Unset options keep the current values; only the model changes here.
    assert main(["setup", "--model", "example-reasoner", "--no-test"]) == 0
    assert load_settings().model == _model(model="example-reasoner")
    # A new service starts from the default window and needs its own key.
    monkeypatch.delenv("FIXTURE_KEY")
    assert main(["setup", "--base-url", "https://other.example.org/v1", "--model", "m", "--no-test"]) == 2
    assert "缺少 API Key" in capsys.readouterr().err
    assert main(["setup", "--base-url", "https://other.example.org/v1", "--key-env", "FIXTURE_KEY"]) == 2
    assert "FIXTURE_KEY" in capsys.readouterr().err
    assert main(["setup", "--base-url", "http://other.example.org/v1", "--model", "m", "--no-test"]) == 2
    with pytest.raises(SystemExit):
        main(["setup", "--context-window", "lots"])
    assert load_settings().model == _model(model="example-reasoner")


@pytest.mark.skipif(importlib.util.find_spec("socksio") is not None, reason="httpx can use SOCKS with socksio")
def test_every_command_ignores_a_socks_proxy_before_its_first_request(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from cod_agent import docs_index, doctor, launcher, wizard
    from cod_agent.cli import main

    seen: dict[str, str | None] = {}

    def reached(name: str, result: object) -> Callable[..., object]:
        def stub(*_args: object, **_kwargs: object) -> object:
            seen[name] = os.environ.get("all_proxy")
            return result
        return stub

    # Clash's "copy shell command" sets an HTTP proxy and a SOCKS one; httpx cannot use SOCKS without socksio.
    for name in ("ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(wizard, "check_model", reached("setup", ModelCheck(True, "ok")))
    monkeypatch.setattr(doctor, "run_doctor", reached("doctor", ""))
    monkeypatch.setattr(docs_index.DocsIndex, "update_with_progress", reached("docs", 0))
    monkeypatch.setattr(launcher, "run_workbench", reached("workbench", 0))
    monkeypatch.setenv("FIXTURE_KEY", "sk-fixture-000000")
    for argv in (["setup", "--base-url", "https://api.example.com/v1", "--model", "m", "--key-env", "FIXTURE_KEY"],
                 ["doctor"], ["docs", "update"], ["-C", str(tmp_path)]):
        monkeypatch.setenv("all_proxy", "socks5://127.0.0.1:7890")
        monkeypatch.setenv("https_proxy", "http://127.0.0.1:7890")
        assert main(argv) == 0
        assert os.environ["https_proxy"] == "http://127.0.0.1:7890"
        assert "SOCKS" in capsys.readouterr().err
    assert seen == {"setup": None, "doctor": None, "docs": None, "workbench": None}


def test_home_directory_is_refused_as_project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from agent_libos.api.tui import check_project_directory
    from agent_libos.models.exceptions import ValidationError

    home = tmp_path / "home"
    (home / "lab").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    with pytest.raises(ValidationError):
        check_project_directory(home.resolve())
    with pytest.raises(ValidationError):
        check_project_directory(tmp_path.resolve())
    check_project_directory((home / "lab").resolve())


def test_environment_key_is_kept_when_no_key_is_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    from cod_agent import launcher

    settings = Settings(model=_model())
    monkeypatch.setattr(launcher, "_KEY_AT_START", "sk-from-environment-1")
    monkeypatch.delenv(KEY_ENV, raising=False)
    launcher.prepare_environment(settings)
    assert os.environ[KEY_ENV] == "sk-from-environment-1"
    save_api_key("api.example.com", "sk-stored-0000000001")
    launcher.prepare_environment(settings)
    assert os.environ[KEY_ENV] == "sk-stored-0000000001"
    forget_api_key("api.example.com")
    monkeypatch.setattr(launcher, "_KEY_AT_START", None)
    launcher.prepare_environment(settings)
    assert os.environ.get(KEY_ENV) is None


@pytest.mark.parametrize(("encoding", "expected"), (("cp936", "√ 已找到 · × 未找到 · ! 注意"),
                                                    ("cp1252", "v ??? · × ??? · ! ??"),
                                                    ("utf-8", "✓ 已找到 · ✗ 未找到 · ⚠ 注意")))
def test_redirected_output_keeps_check_marks_readable(encoding: str, expected: str) -> None:
    import io

    from cod_agent.cli import configure_output

    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding=encoding, errors="strict")
    configure_output((stream,))
    stream.write("✓ 已找到 · ✗ 未找到 · ⚠ 注意")
    stream.flush()
    assert raw.getvalue().decode(encoding) == expected
