from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

import agent_libos.substrate.local as local_substrate
from agent_libos.config import DEFAULT_CONFIG, ShellDefaults
from agent_libos.models.exceptions import ValidationError
from agent_libos.substrate import LocalResourceProviderSubstrate, ProviderEffectNotStarted

_GBK_MESSAGE = "找不到文件"
_PASSTHROUGH = "COD_AGENT_TEST_PASSTHROUGH"
_SECRET = "COD_AGENT_TEST_SECRET"


class _FakePsutilProcess:
    def __init__(self, pid: int) -> None:
        self.pid = pid

    def children(self, recursive: bool = False) -> list[Any]:
        return []

    def cpu_times(self) -> Any:
        return type("Times", (), {"user": 0.0, "system": 0.0})()

    def memory_info(self) -> Any:
        return type("Mem", (), {"rss": 0})()


def _fake_popen(
    monkeypatch: pytest.MonkeyPatch,
    *,
    stdout: bytes = b"ok\n",
    stderr: bytes = b"",
) -> list[dict[str, Any]]:
    launches: list[dict[str, Any]] = []

    class FakePopen:
        pid = 12345
        returncode = 0

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            launches.append({"argv": argv, "kwargs": kwargs})
            stdout_read, stdout_write = os.pipe()
            stderr_read, stderr_write = os.pipe()
            os.write(stdout_write, stdout)
            os.write(stderr_write, stderr)
            os.close(stdout_write)
            os.close(stderr_write)
            self.stdout = os.fdopen(stdout_read, "rb", buffering=0)
            self.stderr = os.fdopen(stderr_read, "rb", buffering=0)

        def poll(self) -> int:
            return 0

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(local_substrate.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(local_substrate.psutil, "Process", _FakePsutilProcess)
    return launches


def _child_env(launches: list[dict[str, Any]]) -> dict[str, str]:
    assert len(launches) == 1
    return launches[0]["kwargs"]["env"]


def test_default_child_environment_is_utf8_and_homed_in_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv(_SECRET, "host-only")
    launches = _fake_popen(monkeypatch)

    result = local_substrate.LocalShellProvider(tmp_path).run(["echo", "hi"])

    env = _child_env(launches)
    assert result.stdout == "ok\n"
    assert env["HOME"] == env["USERPROFILE"] == str(tmp_path.resolve())
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert _SECRET not in env
    assert not (tmp_path / ".cod-agent").exists()


def test_env_passthrough_copies_only_listed_host_variables(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv(_PASSTHROUGH, "C:/Xilinx/Vivado/2019.2")
    monkeypatch.setenv(_SECRET, "host-only")
    launches = _fake_popen(monkeypatch)
    provider = local_substrate.LocalShellProvider(tmp_path, shell_config=ShellDefaults(env_passthrough=(_PASSTHROUGH,)))

    provider.run(["echo", "hi"])

    env = _child_env(launches)
    assert env[_PASSTHROUGH] == "C:/Xilinx/Vivado/2019.2"
    assert _SECRET not in env


def test_passthrough_cannot_override_host_controlled_variables(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    # A ShellDefaults built outside AgentLibOSConfig skips config validation;
    # the provider must still keep these names under Host control.
    smuggled = ShellDefaults(env_passthrough=("HOME", "PATH", "GIT_DIR", "PYTHONIOENCODING", "GCM_INTERACTIVE"))
    monkeypatch.setenv("HOME", str(tmp_path / "real-home"))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "evil.git"))
    monkeypatch.setenv("PYTHONIOENCODING", "latin-1")
    monkeypatch.setenv("GCM_INTERACTIVE", "Always")
    launches = _fake_popen(monkeypatch)
    provider = local_substrate.LocalShellProvider(tmp_path, shell_config=smuggled)

    provider.run(["echo", "hi"])

    env = _child_env(launches)
    assert env["HOME"] == str(tmp_path.resolve())
    assert "GIT_DIR" not in env
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env.get("GCM_INTERACTIVE") != "Always"
    assert str(tmp_path) not in env["PATH"].split(os.pathsep)


def test_child_home_is_created_inside_the_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    launches = _fake_popen(monkeypatch)
    provider = local_substrate.LocalShellProvider(
        tmp_path, shell_config=ShellDefaults(child_home=".cod-agent/work/home"),
    )

    provider.run(["echo", "hi"])
    provider_again = local_substrate.LocalShellProvider(
        tmp_path, shell_config=ShellDefaults(child_home=".cod-agent/work/home"),
    )
    launches.clear()
    provider_again.run(["echo", "again"])

    home = (tmp_path / ".cod-agent" / "work" / "home").resolve()
    env = _child_env(launches)
    assert home.is_dir()
    assert env["HOME"] == env["USERPROFILE"] == str(home)


def _assert_refused_before_launch(provider: local_substrate.LocalShellProvider, launches: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError) as raised:
        provider.run(["echo", "hi"])
    assert isinstance(raised.value, ProviderEffectNotStarted)
    assert launches == []


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs extra privileges on Windows")
def test_child_home_through_a_link_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    (workspace / "link").symlink_to(outside, target_is_directory=True)
    launches = _fake_popen(monkeypatch)
    provider = local_substrate.LocalShellProvider(workspace, shell_config=ShellDefaults(child_home="link/home"))

    _assert_refused_before_launch(provider, launches)
    assert not (outside / "home").exists()


def test_child_home_that_is_a_file_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "home").write_text("not a directory", encoding="utf-8")
    launches = _fake_popen(monkeypatch)
    provider = local_substrate.LocalShellProvider(tmp_path, shell_config=ShellDefaults(child_home="home"))

    _assert_refused_before_launch(provider, launches)


@pytest.mark.parametrize("value", ["../escape", "/absolute/home", "a/../../b", "C:\\home"])
def test_child_home_outside_the_workspace_grammar_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    launches = _fake_popen(monkeypatch)
    provider = local_substrate.LocalShellProvider(workspace, shell_config=ShellDefaults(child_home=value))

    _assert_refused_before_launch(provider, launches)
    assert not (tmp_path / "escape").exists()


def test_substrate_shell_config_binding_rejects_conflicts(tmp_path: Path) -> None:
    declared = ShellDefaults(child_home=".cod-agent/work/home")
    substrate = LocalResourceProviderSubstrate(tmp_path, shell_config=declared)

    with pytest.raises(ValidationError, match="shell configuration does not match"):
        substrate.bind_runtime_shell_config(DEFAULT_CONFIG.shell)

    substrate.bind_runtime_shell_config(declared)
    assert substrate.shell.shell_config == declared


def test_substrate_without_declared_shell_config_adopts_the_runtime_policy(tmp_path: Path) -> None:
    substrate = LocalResourceProviderSubstrate(tmp_path)
    runtime_policy = ShellDefaults(env_passthrough=(_PASSTHROUGH,))

    substrate.bind_runtime_shell_config(runtime_policy)

    assert substrate.shell.shell_config == runtime_policy


def _capture(data: bytes, *, limit: int = 1_000, fallback: str | None = "gb18030") -> Any:
    read_fd, write_fd = os.pipe()
    os.write(write_fd, data)
    os.close(write_fd)
    stream = os.fdopen(read_fd, "rb", buffering=0)
    capture = local_substrate._BoundedUnicodePipeCapture(
        stream, limit=limit, overflow_event=threading.Event(), fallback_encoding=fallback,
    )
    capture.run()
    assert capture.error is None
    return capture


def test_gbk_output_is_decoded_with_the_fallback_codec() -> None:
    capture = _capture(_GBK_MESSAGE.encode("gbk"))

    assert capture.text == _GBK_MESSAGE
    assert capture.encoding == "gb18030"
    assert capture.lossy is False


def test_utf8_prefix_then_gbk_bytes_are_decoded_again_as_a_whole() -> None:
    capture = _capture(b"error: " + _GBK_MESSAGE.encode("gbk"))

    assert capture.text == f"error: {_GBK_MESSAGE}"
    assert capture.encoding == "gb18030"


def test_utf8_output_stays_utf8() -> None:
    capture = _capture(_GBK_MESSAGE.encode("utf-8"))

    assert capture.text == _GBK_MESSAGE
    assert capture.encoding == "utf-8"
    assert capture.lossy is False


def test_undecodable_output_falls_back_to_replacement() -> None:
    capture = _capture(b"ok \xff\xff\xff")

    assert capture.text.startswith("ok ")
    assert "\ufffd" in capture.text
    assert capture.encoding == "utf-8"
    assert capture.lossy is True


def test_without_fallback_codec_output_uses_replacement() -> None:
    capture = _capture(_GBK_MESSAGE.encode("gbk"), fallback=None)

    assert "\ufffd" in capture.text
    assert capture.lossy is True


def test_fallback_decoding_keeps_the_character_limit() -> None:
    capture = _capture(_GBK_MESSAGE.encode("gbk") * 50, limit=3)

    assert capture.text == _GBK_MESSAGE[:3]
    assert capture.truncated is True


def test_fallback_codec_follows_the_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name != "nt":
        assert local_substrate._shell_output_fallback_encoding() == "gb18030"
    with monkeypatch.context() as patched:
        patched.setattr(local_substrate.locale, "getencoding", lambda: "cp936")
        patched.setattr(local_substrate.os, "name", "nt")
        windows_ansi = local_substrate._shell_output_fallback_encoding()
    with monkeypatch.context() as patched:
        patched.setattr(local_substrate.locale, "getencoding", lambda: "UTF-8")
        patched.setattr(local_substrate.os, "name", "nt")
        windows_utf8 = local_substrate._shell_output_fallback_encoding()

    assert windows_ansi == "gbk"
    assert windows_utf8 is None


def test_provider_run_decodes_gbk_child_output(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(local_substrate, "_shell_output_fallback_encoding", lambda: "gb18030")
    _fake_popen(monkeypatch, stdout=(_GBK_MESSAGE + "\n").encode("gbk"), stderr=_GBK_MESSAGE.encode("gbk"))

    result = local_substrate.LocalShellProvider(tmp_path).run(["echo", "hi"])

    assert result.stdout == f"{_GBK_MESSAGE}\n"
    assert result.stderr == _GBK_MESSAGE


@pytest.mark.skipif(os.name == "nt" or shutil.which("printf") is None, reason="POSIX printf is needed")
def test_real_child_gbk_output_is_readable(tmp_path: Path) -> None:
    octal = "".join(f"\\{byte:03o}" for byte in _GBK_MESSAGE.encode("gbk"))

    result = local_substrate.LocalShellProvider(tmp_path).run(["printf", octal])

    assert result.stdout == _GBK_MESSAGE


@pytest.mark.skipif(os.name == "nt" or shutil.which("env") is None, reason="POSIX env is needed")
def test_real_child_environment_uses_the_configured_policy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(_PASSTHROUGH, "visible")
    monkeypatch.setenv(_SECRET, "hidden")
    provider = local_substrate.LocalShellProvider(
        tmp_path, shell_config=ShellDefaults(env_passthrough=(_PASSTHROUGH,), child_home=".cod-agent/work/home"),
    )

    result = provider.run(["env"])

    env = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    home = str((tmp_path / ".cod-agent" / "work" / "home").resolve())
    assert env["HOME"] == home
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env[_PASSTHROUGH] == "visible"
    assert _SECRET not in env


def test_children_never_load_python_user_site(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Build tools run Python helpers (Verilator's make flow runs python3); the
    # child HOME must not contribute site packages, whatever the Host or a
    # passthrough entry says.
    monkeypatch.setenv("PYTHONNOUSERSITE", "")
    launches = _fake_popen(monkeypatch)
    smuggled = ShellDefaults(env_passthrough=("PYTHONNOUSERSITE",), child_home=".cod-agent/home")

    local_substrate.LocalShellProvider(tmp_path, shell_config=smuggled).run(["echo", "hi"])

    assert _child_env(launches)["PYTHONNOUSERSITE"] == "1"


def test_python_user_site_switch_is_host_controlled() -> None:
    from agent_libos.config.defaults import is_host_controlled_shell_env_name

    assert is_host_controlled_shell_env_name("PYTHONNOUSERSITE")
    assert is_host_controlled_shell_env_name("pythonnousersite")
