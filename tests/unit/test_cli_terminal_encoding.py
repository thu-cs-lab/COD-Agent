from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent_libos.api import cli
from agent_libos.config import DEFAULT_CONFIG
from agent_libos.models.exceptions import ValidationError

_ROOT = Path(__file__).resolve().parents[2]
_NOT_IN_GBK = "ก"  # Thai letter: outside the GBK repertoire.


def _terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)


def test_redirected_output_is_utf8_even_with_a_gbk_locale_codec(tmp_path: Path) -> None:
    script = (
        "from agent_libos.api import cli\n"
        "def fake_main(argv=None):\n"
        f"    print('找不到文件 {_NOT_IN_GBK} ' + chr(0xDCFF))\n"
        "cli.main = fake_main\n"
        "cli.cli([])\n"
    )
    env = {**os.environ, "PYTHONIOENCODING": "gbk", "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}

    completed = subprocess.run(
        [sys.executable, "-c", script], cwd=_ROOT, env=env, capture_output=True, timeout=120, check=False,
    )

    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    assert completed.stdout.decode("utf-8").rstrip("\r\n") == f"找不到文件 {_NOT_IN_GBK} \\udcff"


def test_redirected_streams_are_reconfigured_in_place(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout = io.TextIOWrapper(io.BytesIO(), encoding="gbk")
    stderr = io.TextIOWrapper(io.BytesIO(), encoding="gbk")
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)

    cli._ensure_utf8_redirected_streams()

    for stream in (stdout, stderr):
        assert stream.encoding == "utf-8"
        assert stream.errors == "backslashreplace"
    print(_NOT_IN_GBK)
    stdout.flush()
    assert stdout.buffer.getvalue().decode("utf-8").strip() == _NOT_IN_GBK


def test_terminal_streams_keep_their_encoding(monkeypatch: pytest.MonkeyPatch) -> None:
    class Console(io.TextIOWrapper):
        def isatty(self) -> bool:
            return True

    console = Console(io.BytesIO(), encoding="gbk")
    monkeypatch.setattr(sys, "stdout", console)
    monkeypatch.setattr(sys, "stderr", None)

    cli._ensure_utf8_redirected_streams()

    assert console.encoding == "gbk"


def test_tui_language_option_is_forwarded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _terminal(monkeypatch)
    monkeypatch.setattr(cli, "load_config_from_project_root", lambda: DEFAULT_CONFIG)
    launch = Mock(return_value=None)
    monkeypatch.setattr("agent_libos.api.tui.launch", launch)

    cli.main(["tui", "--language", "zh", str(tmp_path)])

    launch.assert_called_once_with(
        tmp_path, config=DEFAULT_CONFIG, db=None, module_manifests=[], trusted_modules=[],
        trusted_module_sha256=[], language="zh",
    )


def test_tui_language_option_rejects_unknown_languages(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _terminal(monkeypatch)
    launch = Mock()
    monkeypatch.setattr("agent_libos.api.tui.launch", launch)

    with pytest.raises(SystemExit) as exit_status:
        cli.main(["tui", "--language", "fr"])

    assert exit_status.value.code == 2
    assert "--language" in capsys.readouterr().err
    launch.assert_not_called()


def test_tui_language_needs_a_workbench_that_accepts_it(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _terminal(monkeypatch)
    monkeypatch.setattr(cli, "load_config_from_project_root", lambda: DEFAULT_CONFIG)
    calls: list[Path] = []

    def legacy_launch(project, *, db, config, module_manifests, trusted_modules, trusted_module_sha256):
        calls.append(project)

    monkeypatch.setattr("agent_libos.api.tui.launch", legacy_launch)

    with pytest.raises(SystemExit) as exit_status:
        cli.main(["tui", "--language", "en"])

    assert exit_status.value.code == 2
    assert "--language is not supported" in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize(
    "error",
    [
        ValidationError("Project directory does not exist: /nowhere\n\x1b[31mred"),
        PermissionError(13, "Permission denied", "/locked"),
    ],
)
def test_tui_startup_failure_prints_one_plain_line(
    monkeypatch: pytest.MonkeyPatch, capsys, error: BaseException,
) -> None:
    _terminal(monkeypatch)
    monkeypatch.setattr(cli, "load_config_from_project_root", lambda: DEFAULT_CONFIG)
    monkeypatch.setattr("agent_libos.api.tui.launch", Mock(side_effect=error))

    with pytest.raises(SystemExit) as exit_status:
        cli.cli(["tui"])

    captured = capsys.readouterr()
    assert exit_status.value.code == 1
    assert captured.out == ""
    lines = captured.err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith(f"agent-libos tui failed: {type(error).__name__}: ")
    assert "schema_version" not in captured.err
    assert "\x1b" not in captured.err


def test_tui_startup_failure_line_follows_the_requested_language(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _terminal(monkeypatch)
    monkeypatch.setattr(cli, "load_config_from_project_root", lambda: DEFAULT_CONFIG)
    monkeypatch.setattr(
        "agent_libos.api.tui.launch", Mock(side_effect=ValidationError("Project directory does not exist: /x")),
    )

    with pytest.raises(SystemExit) as exit_status:
        cli.main(["tui", "--language", "zh"])

    assert exit_status.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("agent-libos tui 无法运行（ValidationError: Project directory does not exist: /x）")
    assert len(err.splitlines()) == 1


def test_tui_failure_line_is_bounded() -> None:
    line = cli._terminal_workbench_failure_line(OSError("x" * 5_000))

    assert len(line) < 500
    assert line.endswith("...")


def test_non_tui_domain_errors_keep_the_json_envelope(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    def failing_main(argv=None):
        raise ValidationError("bad input")

    monkeypatch.setattr(cli, "main", failing_main)

    with pytest.raises(SystemExit) as exit_status:
        cli.cli(["init"])

    assert exit_status.value.code == 1
    assert '"schema_version": 1' in capsys.readouterr().out
