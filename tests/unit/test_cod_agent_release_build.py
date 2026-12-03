"""Deterministic tests for scripts/build_cod_agent_release.py and the installer templates.

No uv, network or package index is used: uv invocations go through fake runners,
and installer runs use a fake uv, fake downloads and a scratch HOME.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import functools
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import threading
import time
import zipfile

import pytest

from scripts import build_cod_agent_release as release
from scripts.build_cod_agent_release import (
    GitState,
    ReleaseError,
    check_platform_wheels,
    constraint_pins,
    escape_powershell_messages,
    export_constraints,
    inspect_wheel,
    normalize_base_url,
    prepare_output_dir,
    read_versions,
    render_install_ps1,
    render_install_sh,
    render_template,
    unescape_powershell_messages,
    write_release,
)

ROOT = Path(__file__).resolve().parents[2]
SH_TEMPLATE = (ROOT / "install" / "install.sh").read_text(encoding="utf-8")
PS1_TEMPLATE = (ROOT / "install" / "install.ps1").read_text(encoding="utf-8")
SAMPLE_VALUES = {
    "VERSION": "2026.12.0",
    "AGENT_LIBOS_VERSION": "1.6.0",
    "TOOL_NAME": "agent-libos",
    "BASE_URL": "https://lab.example.edu.cn/cod-agent/releases/2026.12.0",
    "WHEEL_NAME": "agent_libos-1.6.0-py3-none-any.whl",
    "WHEEL_SHA256": "a" * 64,
    "CONSTRAINTS_SHA256": "b" * 64,
    "PYTHON": release.DEFAULT_PYTHON,
    "PYTHON_WINDOWS_ARM64": release.WINDOWS_ARM64_PYTHON,
    "DEFAULT_INDEX": release.DEFAULT_INDEX,
    "PYTHON_MIRROR": release.PYTHON_INSTALL_MIRROR,
    "UV_MIN_VERSION": release.UV_MIN_VERSION,
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


_FAKE_CARDS = ("policy.md", "labs/lab3.md", "symptoms/latch-inferred.md")


def _fake_wheel(
    directory: Path,
    *,
    product_version: str = "2026.12.0",
    dist_version: str = "1.6.0",
    entry_point: str = "cod_agent.cli:main",
    with_cli: bool = True,
    extra_dist_info: bool = False,
    with_index: bool = True,
    omit_card: str | None = None,
) -> Path:
    wheel = directory / f"agent_libos-{dist_version}-py3-none-any.whl"
    dist_info = f"agent_libos-{dist_version}.dist-info"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("cod_agent/__init__.py", f'__version__ = "{product_version}"\n')
        if with_cli:
            archive.writestr("cod_agent/cli.py", "def main() -> int:\n    return 0\n")
        if with_index:
            index = [{"id": Path(card).stem, "path": card} for card in _FAKE_CARDS]
            archive.writestr("cod_agent/knowledge/index.json", json.dumps(index))
        for card in _FAKE_CARDS:
            if card != omit_card:
                archive.writestr(f"cod_agent/knowledge/{card}", "---\nid: card\n---\n")
        archive.writestr(f"{dist_info}/METADATA", f"Name: agent-libos\nVersion: {dist_version}\n")
        archive.writestr(f"{dist_info}/entry_points.txt", f"[console_scripts]\ncod-agent = {entry_point}\n")
        if extra_dist_info:
            archive.writestr("other-1.0.dist-info/METADATA", "Name: other\n")
    return wheel


# ---------------------------------------------------------------------------
# --base-url


@pytest.mark.parametrize(
    ("raw", "expected"),
    (
        (
            "https://lab.cs.tsinghua.edu.cn/cod-agent/releases/2026.12.0/",
            "https://lab.cs.tsinghua.edu.cn/cod-agent/releases/2026.12.0",
        ),
        ("HTTPS://Lab.Example.EDU.cn/cod-agent", "https://lab.example.edu.cn/cod-agent"),
        ("http://127.0.0.1:18765/2026.12.0", "http://127.0.0.1:18765/2026.12.0"),
        ("http://localhost:8000/", "http://localhost:8000"),
    ),
)
def test_base_url_is_normalized_without_trailing_slash(raw: str, expected: str) -> None:
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    (
        "http://lab.cs.tsinghua.edu.cn/cod-agent",
        "ftp://lab.example.edu.cn/cod-agent",
        "file:///tmp/cod-agent",
        "https://student:secret@lab.example.edu.cn/cod-agent",
        "https://lab.example.edu.cn/cod-agent?token=1",
        "https://lab.example.edu.cn/cod-agent#latest",
        "https://lab.example.edu.cn/cod-agent/../other",
        "https://lab.example.edu.cn/it's",
        "https://lab.example.edu.cn/$(id)",
        "https://lab example.edu.cn/cod-agent",
        "https://例子.cn/cod-agent",
        "https://lab.example.edu.cn:99999/cod-agent",
    ),
)
def test_base_url_rejects_remote_plain_http_and_unsafe_text(raw: str) -> None:
    with pytest.raises(ReleaseError):
        normalize_base_url(raw)


# ---------------------------------------------------------------------------
# Template rendering


def test_installer_templates_render_every_placeholder() -> None:
    script = render_install_sh(SH_TEMPLATE, SAMPLE_VALUES)
    powershell = render_install_ps1(PS1_TEMPLATE, SAMPLE_VALUES)

    for rendered in (script, powershell):
        assert "@@" not in rendered
        assert SAMPLE_VALUES["BASE_URL"] in rendered
        assert SAMPLE_VALUES["WHEEL_SHA256"] in rendered
        assert SAMPLE_VALUES["CONSTRAINTS_SHA256"] in rendered
        assert SAMPLE_VALUES["DEFAULT_INDEX"] in rendered
        assert SAMPLE_VALUES["PYTHON_MIRROR"] in rendered
    assert script.startswith("#!/bin/sh\n")
    assert "\r" not in script
    assert f"WHEEL_SHA256='{'a' * 64}'" in script
    assert f"$WheelSha256 = '{'a' * 64}'" in powershell
    assert "$WindowsArm64Python = '3.12'" in powershell


def test_template_rendering_rejects_missing_unknown_and_unsafe_values() -> None:
    with pytest.raises(ReleaseError, match="lacks placeholders"):
        render_template(SH_TEMPLATE.replace("@@WHEEL_SHA256@@", "0" * 64), SAMPLE_VALUES, name="install.sh")
    with pytest.raises(ReleaseError, match="unknown placeholders"):
        render_template(SH_TEMPLATE + "\n# @@SURPRISE@@\n", SAMPLE_VALUES, name="install.sh")
    for key, value in (
        ("BASE_URL", "https://lab.example.edu.cn/x'; rm -rf ~; echo '"),
        ("TOOL_NAME", "$(id)"),
        ("WHEEL_NAME", "agent libos.whl"),
        ("VERSION", "2026.12.0\nexit 0"),
        ("PYTHON", ""),
    ):
        with pytest.raises(ReleaseError, match="unsafe"):
            render_template(SH_TEMPLATE, {**SAMPLE_VALUES, key: value}, name="install.sh")


def test_powershell_installer_is_ascii_and_restores_the_chinese_messages() -> None:
    rendered = render_install_ps1(PS1_TEMPLATE, SAMPLE_VALUES)
    before_escape = render_template(PS1_TEMPLATE.replace("\r\n", "\n"), SAMPLE_VALUES, name="install.ps1")

    assert rendered.isascii()
    assert not before_escape.isascii()
    assert "\\u5b89\\u88c5" in rendered  # 安装
    assert unescape_powershell_messages(rendered) == before_escape
    # Characters outside the Basic Multilingual Plane become surrogate pairs,
    # which [regex]::Unescape joins back together.
    emoji_block = "# BEGIN COD-AGENT MESSAGES\n$M = @{ A = '\U0001F600' }\n# END COD-AGENT MESSAGES\n"
    escaped = escape_powershell_messages(emoji_block)
    assert "\\ud83d\\ude00" in escaped
    assert unescape_powershell_messages(escaped) == emoji_block


def test_powershell_messages_reject_backslashes_and_text_outside_the_block() -> None:
    with pytest.raises(ReleaseError, match="backslashes"):
        escape_powershell_messages(PS1_TEMPLATE.replace("Step1 = '检查系统环境'", "Step1 = 'C:\\temp'"))
    with pytest.raises(ReleaseError, match="non-ASCII"):
        escape_powershell_messages(
            PS1_TEMPLATE.replace("$ExampleLabPath = 'D:\\cod\\lab3'", "$ExampleLabPath = 'D:\\实验'")
        )
    with pytest.raises(ReleaseError, match="exactly one messages block"):
        escape_powershell_messages(PS1_TEMPLATE.replace("# END COD-AGENT MESSAGES", "# END"))
    with pytest.raises(ReleaseError, match="exactly one messages block"):
        escape_powershell_messages(PS1_TEMPLATE + "\n# BEGIN COD-AGENT MESSAGES\n# END COD-AGENT MESSAGES\n")


@pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="needs a POSIX shell")
def test_rendered_shell_installer_passes_posix_syntax_checks(tmp_path: Path) -> None:
    script = tmp_path / "install.sh"
    script.write_bytes(render_install_sh(SH_TEMPLATE, SAMPLE_VALUES).encode("utf-8"))

    assert "sh" in release.check_shell_syntax(script)


def test_shell_installer_braces_every_variable_next_to_chinese_text() -> None:
    # macOS /bin/sh is bash 3.2.  In a UTF-8 locale (the Terminal default) it
    # reads the first byte of a multibyte character after `$name` as part of
    # the name, so "$python_version（" stops the script with "unbound variable".
    unbraced = re.findall(r"\$[A-Za-z_][A-Za-z0-9_]*(?=[^\x00-\x7f])", SH_TEMPLATE)

    assert unbraced == []


@pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="needs a POSIX shell")
def test_unrendered_shell_template_refuses_to_run(tmp_path: Path) -> None:
    completed = subprocess.run(
        ["sh", str(ROOT / "install" / "install.sh")],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )

    assert completed.returncode == 1
    assert "模板" in completed.stderr
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------------------
# Old-download cleanup: the installers' cleanup blocks run verbatim on a scratch cache

_CLEANUP_MARKER = "Keep only this release's download"


def _cleanup_block(template: str, end_line: str) -> str:
    lines = template.splitlines()
    start = next(index for index, line in enumerate(lines) if _CLEANUP_MARKER in line)
    end = next(index for index in range(start, len(lines)) if lines[index].strip() == end_line)
    return "\n".join(lines[start:end])


def _seed_old_downloads(install_root: Path) -> set[str]:
    """Create the current release, an older one, a foreign folder and a mixed folder.

    Partial downloads are named ``<file>.part.<pid>`` (``<file>.part`` before);
    one in the current release may belong to an installer that is still running.
    Returns the relative paths the cleanup must keep.
    """
    layout = {
        "2026.12.0": (
            "constraints.txt",
            "agent_libos-1.6.0-py3-none-any.whl",
            "agent_libos-1.6.0-py3-none-any.whl.part.4242",
        ),
        "2026.11.9": (
            "constraints.txt",
            "agent_libos-1.5.0-py3-none-any.whl",
            "agent_libos-1.5.0-py3-none-any.whl.part",
            "agent_libos-1.5.0-py3-none-any.whl.part.4242",
            "constraints.txt.part.4243",
        ),
        "2026.11.8": ("notes.txt",),
        "2026.11.7": ("constraints.txt", "agent_libos-1.5.0-py3-none-any.whl", "keep.txt"),
    }
    for folder, names in layout.items():
        (install_root / folder).mkdir(parents=True)
        for name in names:
            (install_root / folder / name).write_text("x", encoding="ascii")
    (install_root / "loose.txt").write_text("x", encoding="ascii")
    return {
        "2026.12.0",
        "2026.12.0/constraints.txt",
        "2026.12.0/agent_libos-1.6.0-py3-none-any.whl",
        "2026.12.0/agent_libos-1.6.0-py3-none-any.whl.part.4242",
        "2026.11.8",
        "2026.11.8/notes.txt",
        "2026.11.7",
        "2026.11.7/keep.txt",
        "loose.txt",
    }


def _remaining(install_root: Path) -> set[str]:
    return {path.relative_to(install_root).as_posix() for path in install_root.rglob("*")}


@pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="needs a POSIX shell")
def test_shell_installer_cleanup_removes_only_its_own_old_downloads(tmp_path: Path) -> None:
    install_root = tmp_path / "install"
    expected = _seed_old_downloads(install_root)
    block = _cleanup_block(SH_TEMPLATE, "say ''")
    script = tmp_path / "cleanup.sh"
    script.write_text(
        "set -u\n"
        f"install_root={shlex.quote(str(install_root))}\n"
        f"release_dir={shlex.quote(str(install_root / '2026.12.0'))}\n"
        "CONSTRAINTS_NAME='constraints.txt'\n"
        f"{block}\n"
        f"install_root={shlex.quote(str(tmp_path / 'missing'))}\n"
        f"{block}\n"
        "echo cleanup-finished\n",
        encoding="utf-8",
    )

    completed = subprocess.run(
        ["sh", str(script)], capture_output=True, text=True, timeout=60, check=False
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "cleanup-finished"
    assert completed.stderr == ""
    assert _remaining(install_root) == expected


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="needs PowerShell 7 (pwsh)")
def test_powershell_installer_cleanup_removes_only_its_own_old_downloads(tmp_path: Path) -> None:
    install_root = tmp_path / "install"
    expected = _seed_old_downloads(install_root)
    block = _cleanup_block(PS1_TEMPLATE, "Write-Host ''")

    def literal(path: Path) -> str:
        return "'" + str(path).replace("'", "''") + "'"

    script = tmp_path / "cleanup.ps1"
    script.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        f"$installRoot = {literal(install_root)}\n"
        "$CodAgentVersion = '2026.12.0'\n"
        "$ConstraintsName = 'constraints.txt'\n"
        f"{block}\n"
        f"$installRoot = {literal(tmp_path / 'missing')}\n"
        f"{block}\n"
        "Write-Output 'cleanup-finished'\n",
        encoding="ascii",
    )
    pwsh_home = tmp_path / "pwsh-home"
    env = {
        **os.environ,
        "POWERSHELL_TELEMETRY_OPTOUT": "1",
        "POWERSHELL_UPDATECHECK": "Off",
        "PSModuleAnalysisCachePath": str(pwsh_home / "ModuleAnalysisCache"),
    }
    if os.name != "nt":
        env.update(
            XDG_CONFIG_HOME=str(pwsh_home / "config"),
            XDG_DATA_HOME=str(pwsh_home / "data"),
            XDG_CACHE_HOME=str(pwsh_home / "cache"),
        )
    command = [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive"]
    if os.name == "nt":
        command += ["-ExecutionPolicy", "Bypass"]
    command += ["-File", str(script)]

    completed = subprocess.run(
        command,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "cleanup-finished"
    assert _remaining(install_root) == expected


# ---------------------------------------------------------------------------
# Installer runs: a fake uv, fake downloads and a scratch HOME (never the real ones)

_RELEASED_WHEEL = b"released wheel bytes\n" * 4096
_RELEASED_CONSTRAINTS = b"pyyaml==6.0.3\n"

_FAKE_UV = """#!/bin/sh
# Fake uv: logs its arguments; never touches the network or the real HOME.
printf '%s\\n' "$*" >> "$FAKE_UV_LOG"
case "$1" in
    --version) echo "uv $FAKE_UV_VERSION (fake)" ;;
    python)
        if [ "${3:-}" = --help ]; then
            echo '      --no-bin  Do not install a Python executable into the bin directory'
        fi
        ;;
    tool)
        case "$2" in
            install)
                mkdir -p "$FAKE_UV_BIN"
                printf '#!/bin/sh\\necho "COD-Agent fake"\\n' > "$FAKE_UV_BIN/cod-agent"
                chmod +x "$FAKE_UV_BIN/cod-agent"
                ;;
            dir) echo "$FAKE_UV_BIN" ;;
        esac
        ;;
esac
exit 0
"""

# Fake curl for file:// URLs.  With FAKE_CURL_PAUSE_DIR set, a wheel download
# stops halfway: the first one until a second one is halfway too, the second
# one until the test creates first-exited.  Like curl, it writes through one
# open descriptor.
_FAKE_CURL = """#!/bin/sh
for arg in "$@"; do url=$arg; done
dest=''
while [ $# -gt 0 ]; do
    if [ "$1" = -o ]; then dest=$2; fi
    shift
done
src=${url#file://}
[ -f "$src" ] || exit 22
wait_for() {
    tries=0
    while [ ! -e "$1" ]; do
        tries=$((tries + 1))
        [ "$tries" -le 1200 ] || exit 28
        sleep 0.05
    done
}
case "$src" in
    *.whl)
        if [ -n "${FAKE_CURL_PAUSE_DIR:-}" ]; then
            pause=$FAKE_CURL_PAUSE_DIR
            if mkdir "$pause/first" 2>/dev/null; then role=first; else role=second; fi
            half=$(( $(wc -c < "$src") / 2 ))
            exec 3> "$dest"
            head -c "$half" "$src" >&3
            : > "$pause/$role-half"
            if [ "$role" = first ]; then wait_for "$pause/second-half"; else wait_for "$pause/first-exited"; fi
            tail -c +"$((half + 1))" "$src" >&3
            exec 3>&-
            exit 0
        fi
        ;;
esac
cat "$src" > "$dest"
"""


@dataclass(frozen=True)
class _Sandbox:
    root: Path
    served: Path
    home: Path
    cod_home: Path
    uv_log: Path
    env: dict[str, str]

    @property
    def release_cache(self) -> Path:
        return self.cod_home / "cache" / "install" / SAMPLE_VALUES["VERSION"]

    def values(self) -> dict[str, str]:
        return {
            **SAMPLE_VALUES,
            "WHEEL_SHA256": hashlib.sha256(_RELEASED_WHEEL).hexdigest(),
            "CONSTRAINTS_SHA256": hashlib.sha256(_RELEASED_CONSTRAINTS).hexdigest(),
        }

    def uv_commands(self) -> list[str]:
        if not self.uv_log.exists():
            return []
        return [line.split()[0] for line in self.uv_log.read_text(encoding="utf-8").splitlines() if line]

    def shell_installer(self) -> Path:
        script = self.root / "install.sh"
        script.write_bytes(render_install_sh(SH_TEMPLATE, self.values()).encode("utf-8"))
        return script


def _sandbox(tmp_path: Path, *, uv_version: str = "0.13.10") -> _Sandbox:
    """A release served from a folder, fake uv and curl first on PATH, a scratch HOME.

    The environment is built from scratch, so the installer cannot find the
    developer's uv, caches or shell files through inherited variables.
    """
    root = tmp_path / "sandbox"
    tools, served, home = root / "tools", root / "served", root / "home"
    for directory in (tools, served, home):
        directory.mkdir(parents=True)
    for name, text in (("uv", _FAKE_UV), ("curl", _FAKE_CURL)):
        (tools / name).write_text(text, encoding="utf-8")
        (tools / name).chmod(0o755)
    (served / SAMPLE_VALUES["WHEEL_NAME"]).write_bytes(_RELEASED_WHEEL)
    (served / "constraints.txt").write_bytes(_RELEASED_CONSTRAINTS)
    cod_home = root / "cod-home"
    uv_log = root / "uv.log"
    env = {
        "PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "COD_AGENT_HOME": str(cod_home),
        "COD_AGENT_BASE_URL": f"file://{served}",
        "COD_AGENT_NO_MODIFY_PATH": "1",
        "FAKE_UV_LOG": str(uv_log),
        "FAKE_UV_VERSION": uv_version,
        "FAKE_UV_BIN": str(root / "uv-bin"),
    }
    return _Sandbox(root, served, home, cod_home, uv_log, env)


def _wait_for_file(path: Path, process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + 60
    while not path.exists():
        if process.poll() is not None:
            _, stderr = process.communicate()
            pytest.fail(f"installer exited ({process.returncode}) before {path.name}:\n{stderr}")
        if time.monotonic() > deadline:
            process.kill()
            pytest.fail(f"timed out waiting for {path.name}")
        time.sleep(0.05)


@pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize("uv_version", ("0.13.10", "0.1.0"), ids=("uv-ready", "uv-too-old"))
def test_shell_installer_rejects_a_bad_download_before_installing_uv_or_python(
    tmp_path: Path, uv_version: str
) -> None:
    box = _sandbox(tmp_path, uv_version=uv_version)
    (box.served / SAMPLE_VALUES["WHEEL_NAME"]).write_bytes(b"replaced by a caching proxy\n")
    uv_installer = box.root / "uv-installer.sh"
    uv_installer.write_text(f": > {shlex.quote(str(box.root / 'uv-installer-ran'))}\n", encoding="utf-8")
    env = {**box.env, "COD_AGENT_UV_INSTALLER_URL": f"file://{uv_installer}"}

    completed = subprocess.run(
        ["sh", str(box.shell_installer())],
        cwd=box.root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )

    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert "文件校验失败" in completed.stderr
    assert not (box.root / "uv-installer-ran").exists()
    assert not {"python", "tool"} & set(box.uv_commands())
    assert list(box.home.iterdir()) == []
    assert [path for path in box.cod_home.rglob("*") if not path.is_dir()] == []


@pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="needs a POSIX shell")
def test_shell_installer_installs_in_a_utf8_locale(tmp_path: Path) -> None:
    box = _sandbox(tmp_path)

    completed = subprocess.run(
        ["sh", str(box.shell_installer())],
        cwd=box.root,
        env=box.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "自检通过：COD-Agent fake" in completed.stdout
    assert box.uv_commands() == ["--version", "python", "python", "tool", "tool"]
    assert sorted(path.name for path in box.release_cache.iterdir()) == [
        SAMPLE_VALUES["WHEEL_NAME"],
        "constraints.txt",
    ]
    assert list(box.home.iterdir()) == []


@pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="needs a POSIX shell")
def test_two_shell_installers_started_together_both_finish(tmp_path: Path) -> None:
    box = _sandbox(tmp_path)
    pause = box.root / "pause"
    pause.mkdir()
    env = {**box.env, "FAKE_CURL_PAUSE_DIR": str(pause)}
    script = box.shell_installer()

    def start() -> subprocess.Popen[str]:
        return subprocess.Popen(
            ["sh", str(script)],
            cwd=box.root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    first = start()
    _wait_for_file(pause / "first-half", first)
    second = start()
    _wait_for_file(pause / "second-half", second)
    _, first_errors = first.communicate(timeout=120)
    (pause / "first-exited").touch()
    _, second_errors = second.communicate(timeout=120)

    assert first.returncode == 0, first_errors
    assert second.returncode == 0, second_errors
    assert sorted(path.name for path in box.release_cache.iterdir()) == [
        SAMPLE_VALUES["WHEEL_NAME"],
        "constraints.txt",
    ]
    assert (box.release_cache / SAMPLE_VALUES["WHEEL_NAME"]).read_bytes() == _RELEASED_WHEEL


@contextlib.contextmanager
def _http_server(directory: Path) -> Iterator[str]:
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(directory))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("pwsh") is None, reason="needs PowerShell 7 (pwsh) on macOS or Linux"
)
@pytest.mark.parametrize("uv_version", ("0.13.10", "0.1.0"), ids=("uv-ready", "uv-too-old"))
def test_powershell_installer_rejects_a_bad_download_before_installing_uv_or_python(
    tmp_path: Path, uv_version: str
) -> None:
    box = _sandbox(tmp_path, uv_version=uv_version)
    (box.served / SAMPLE_VALUES["WHEEL_NAME"]).write_bytes(b"replaced by a caching proxy\n")
    script = box.root / "install.ps1"
    script.write_bytes(render_install_ps1(PS1_TEMPLATE, box.values()).encode("ascii"))
    pwsh_home = tmp_path / "pwsh-home"

    with _http_server(box.served) as base_url:
        completed = subprocess.run(
            [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive", "-File", str(script)],
            cwd=box.root,
            env={
                **box.env,
                "COD_AGENT_BASE_URL": base_url,
                "POWERSHELL_TELEMETRY_OPTOUT": "1",
                "POWERSHELL_UPDATECHECK": "Off",
                "XDG_CONFIG_HOME": str(pwsh_home / "config"),
                "XDG_DATA_HOME": str(pwsh_home / "data"),
                "XDG_CACHE_HOME": str(pwsh_home / "cache"),
            },
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            check=False,
        )

    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output
    assert "文件校验失败" in output
    assert not {"python", "tool"} & set(box.uv_commands())
    assert [path for path in box.cod_home.rglob("*") if not path.is_dir()] == []


# ---------------------------------------------------------------------------
# Wheel and constraints


def test_inspect_wheel_accepts_the_product_entry_point(tmp_path: Path) -> None:
    inspect_wheel(_fake_wheel(tmp_path), product_version="2026.12.0", dist_version="1.6.0")


@pytest.mark.parametrize(
    ("options", "error"),
    (
        ({"with_cli": False}, "lacks cod_agent/cli.py"),
        ({"entry_point": "cod_agent.cli:run"}, "does not declare"),
        ({"product_version": "2026.11.0"}, "differs from the source tree"),
        ({"extra_dist_info": True}, "one .dist-info"),
    ),
)
def test_inspect_wheel_rejects_wheels_the_installers_cannot_start(
    tmp_path: Path, options: dict[str, object], error: str
) -> None:
    wheel = _fake_wheel(tmp_path, **options)  # type: ignore[arg-type]

    with pytest.raises(ReleaseError, match=error):
        inspect_wheel(wheel, product_version="2026.12.0", dist_version="1.6.0")


def test_inspect_wheel_rejects_metadata_for_another_distribution_version(tmp_path: Path) -> None:
    wheel = _fake_wheel(tmp_path, dist_version="1.5.0")

    with pytest.raises(ReleaseError, match="does not match version 1.6.0"):
        inspect_wheel(wheel, product_version="2026.12.0", dist_version="1.6.0")


@pytest.mark.parametrize(
    ("options", "error"),
    (
        ({"with_index": False}, "lacks cod_agent/knowledge/index.json"),
        ({"omit_card": "symptoms/latch-inferred.md"}, "lacks cod_agent/knowledge/symptoms/latch-inferred.md"),
    ),
)
def test_inspect_wheel_requires_every_knowledge_card_the_index_lists(
    tmp_path: Path, options: dict[str, object], error: str
) -> None:
    wheel = _fake_wheel(tmp_path, **options)  # type: ignore[arg-type]

    with pytest.raises(ReleaseError, match=error):
        inspect_wheel(wheel, product_version="2026.12.0", dist_version="1.6.0")


def test_constraint_pins_normalize_names_and_ignore_markers_and_comments() -> None:
    text = "PyYAML==6.0.3 ; sys_platform == 'win32'\n    # via agent-libos\ntyping_extensions==4.16.0\n\n"

    assert constraint_pins(text) == {"pyyaml": "6.0.3", "typing-extensions": "4.16.0"}
    with pytest.raises(ReleaseError, match="not an exact pin"):
        constraint_pins("rich>=15\n")


def test_export_constraints_checks_the_lock_offline_without_index_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UV_DEFAULT_INDEX", "https://mirror.example.edu.cn/simple")
    monkeypatch.setenv("UV_INDEX_URL", "https://mirror.example.edu.cn/simple")
    monkeypatch.setenv("UV_EXTRA_INDEX_URL", "https://extra.example.edu.cn/simple")
    calls: list[tuple[list[str], Mapping[str, str] | None]] = []

    def runner(command: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None) -> str:
        calls.append((list(command), env))
        if "export" in command:
            output = Path(command[list(command).index("--output-file") + 1])
            output.write_text("pyyaml==6.0.3\n    # via agent-libos\nrich==15.0.0\n", encoding="utf-8")
        return ""

    target = export_constraints("uv", ROOT, tmp_path, runner)

    assert constraint_pins(target.read_text(encoding="utf-8")) == {"pyyaml": "6.0.3", "rich": "15.0.0"}
    lock_command, lock_env = calls[0]
    assert lock_command[1:] == ["lock", "--check", "--offline", "--no-config"]
    assert lock_env is not None
    assert not {"UV_DEFAULT_INDEX", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL"} & set(lock_env)
    export_command, export_env = calls[1]
    assert export_env is None
    for flag in ("--frozen", "--no-dev", "--no-emit-project", "--no-hashes"):
        assert flag in export_command
    assert not any(part.startswith("--extra") or part == "--all-extras" for part in export_command)


@pytest.mark.parametrize(
    ("exported", "error"),
    (
        ("-e ./agent_libos\n", "not an exact pin"),
        ("agent-libos @ https://lab.example.edu.cn/agent_libos.whl\n", "not an exact pin"),
        ("    # via nothing\n", "pins no packages"),
    ),
)
def test_export_constraints_rejects_anything_but_version_pins(
    tmp_path: Path, exported: str, error: str
) -> None:
    def runner(command: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None) -> str:
        if "export" in command:
            Path(command[list(command).index("--output-file") + 1]).write_text(exported, encoding="utf-8")
        return ""

    with pytest.raises(ReleaseError, match=error):
        export_constraints("uv", ROOT, tmp_path, runner)


@pytest.mark.parametrize(
    ("resolved", "error"),
    (
        ("pyyaml==6.0.2\n", "drifted=\\['pyyaml'\\]"),
        ("pyyaml==6.0.3\nsurprise==1.0\n", "unpinned=\\['surprise'\\]"),
    ),
)
def test_platform_check_rejects_drifted_or_unpinned_resolutions(
    tmp_path: Path, resolved: str, error: str
) -> None:
    wheel = _fake_wheel(tmp_path)
    constraints = tmp_path / "constraints.txt"
    constraints.write_text("pyyaml==6.0.3\n", encoding="utf-8")

    def runner(command: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None) -> str:
        output = Path(command[list(command).index("--output-file") + 1])
        output.write_text(f"agent-libos @ {wheel.as_uri()}\n{resolved}", encoding="utf-8")
        return ""

    with pytest.raises(ReleaseError, match=error):
        check_platform_wheels("uv", wheel, constraints, tmp_path, runner)


def test_platform_check_covers_every_student_platform_with_binary_wheels(tmp_path: Path) -> None:
    wheel = _fake_wheel(tmp_path)
    constraints = tmp_path / "constraints.txt"
    constraints.write_text("pyyaml==6.0.3\n", encoding="utf-8")
    seen: list[tuple[str, str]] = []

    def runner(command: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None) -> str:
        parts = list(command)
        assert parts[parts.index("--only-binary") + 1] == ":all:"
        seen.append((parts[parts.index("--python-platform") + 1], parts[parts.index("--python-version") + 1]))
        Path(parts[parts.index("--output-file") + 1]).write_text("pyyaml==6.0.3\n", encoding="utf-8")
        return ""

    lines = check_platform_wheels("uv", wheel, constraints, tmp_path, runner)

    assert len(lines) == len(release.PLATFORM_TARGETS)
    assert seen == list(release.PLATFORM_TARGETS)
    assert ("aarch64-pc-windows-msvc", "3.12") in seen
    assert ("x86_64-pc-windows-msvc", "3.11") in seen


# ---------------------------------------------------------------------------
# Versions and output


def _write_tree(root: Path, *, product_version: str = "2026.12.0", script: str | None = "cod_agent.cli:main") -> Path:
    (root / "cod_agent").mkdir(parents=True)
    (root / "cod_agent" / "__init__.py").write_text(f'__version__ = "{product_version}"\n', encoding="utf-8")
    scripts = f'\n[project.scripts]\ncod-agent = "{script}"\n' if script else ""
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "agent-libos"\nversion = "1.6.0"\n{scripts}', encoding="utf-8"
    )
    return root


def test_read_versions_requires_the_console_script_and_plain_versions(tmp_path: Path) -> None:
    assert read_versions(_write_tree(tmp_path / "ok")) == ("2026.12.0", "agent-libos", "1.6.0")
    with pytest.raises(ReleaseError, match="console script"):
        read_versions(_write_tree(tmp_path / "no-script", script=None))
    with pytest.raises(ReleaseError, match="console script"):
        read_versions(_write_tree(tmp_path / "wrong-script", script="cod_agent.other:main"))
    with pytest.raises(ReleaseError, match="not a plain release version"):
        read_versions(_write_tree(tmp_path / "bad-version", product_version="2026.12.0'; exit 0"))


def test_prepare_output_dir_requires_a_new_or_empty_folder_outside_the_repository(tmp_path: Path) -> None:
    created = prepare_output_dir(tmp_path / "new" / "2026.12.0")
    assert created.is_dir()
    assert prepare_output_dir(created) == created  # still empty

    (created / "stale.whl").write_bytes(b"old")
    with pytest.raises(ReleaseError, match="new or empty"):
        prepare_output_dir(created)
    a_file = tmp_path / "file"
    a_file.write_bytes(b"")
    with pytest.raises(ReleaseError, match="not a directory"):
        prepare_output_dir(a_file)

    inside = ROOT / "cod-agent-release-test-output"
    assert not inside.exists()
    with pytest.raises(ReleaseError, match="outside the repository"):
        prepare_output_dir(inside)
    assert not inside.exists()
    with pytest.raises(ReleaseError, match="outside the repository"):
        prepare_output_dir(ROOT)


def test_write_release_records_digests_and_bakes_them_into_the_installers(tmp_path: Path) -> None:
    wheel = _fake_wheel(tmp_path)
    constraints = tmp_path / "constraints.txt"
    constraints.write_text("pyyaml==6.0.3\n    # via agent-libos\nrich==15.0.0 ; python_version >= '3.11'\n", encoding="utf-8")
    out = prepare_output_dir(tmp_path / "out")

    manifest = write_release(
        out,
        wheel=wheel,
        constraints=constraints,
        sh_template=SH_TEMPLATE,
        ps1_template=PS1_TEMPLATE,
        product_version="2026.12.0",
        dist_name="agent-libos",
        dist_version="1.6.0",
        base_url="https://lab.example.edu.cn/cod-agent/releases/2026.12.0",
        git=GitState("0" * 40, False),
        build_info={"uv": "uv 0.13.10", "wheel_contract": "passed"},
        created_at=datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc),
    )

    names = sorted(path.name for path in out.iterdir())
    assert names == sorted(
        [wheel.name, "constraints.txt", "install.sh", "install.ps1", "release.json", "SHA256SUMS"]
    )
    wheel_sha256 = _sha256(out / wheel.name)
    constraints_sha256 = _sha256(out / "constraints.txt")
    assert manifest == json.loads((out / "release.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == "cod-agent-release/1"
    assert manifest["version"] == "2026.12.0"
    assert manifest["agent_libos_version"] == "1.6.0"
    assert manifest["created_at"] == "2026-12-03T08:00:00Z"
    assert manifest["git_commit"] == "0" * 40
    assert manifest["git_dirty"] is False
    assert manifest["wheel"] == wheel.name
    assert manifest["wheel_sha256"] == wheel_sha256
    assert manifest["constraints_sha256"] == constraints_sha256
    assert manifest["constraints_pins"] == 2
    assert manifest["install"]["tool_name"] == "agent-libos"
    assert manifest["install"]["console_script"] == "cod-agent"
    assert manifest["install"]["extras"] == []
    assert {entry["name"]: entry["sha256"] for entry in manifest["files"]} == {
        name: _sha256(out / name) for name in (wheel.name, "constraints.txt", "install.sh", "install.ps1")
    }

    checksums = (out / "SHA256SUMS").read_text(encoding="ascii").splitlines()
    assert checksums == sorted(checksums, key=lambda line: line.split("  ", 1)[1])
    assert {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in checksums} == {
        name: _sha256(out / name) for name in names if name != "SHA256SUMS"
    }

    script = (out / "install.sh").read_text(encoding="utf-8")
    powershell_bytes = (out / "install.ps1").read_bytes()
    assert f"WHEEL_SHA256='{wheel_sha256}'" in script
    assert f"CONSTRAINTS_SHA256='{constraints_sha256}'" in script
    assert f"$WheelSha256 = '{wheel_sha256}'".encode("ascii") in powershell_bytes
    assert powershell_bytes.isascii()
    if os.name != "nt":
        assert (out / "install.sh").stat().st_mode & stat.S_IXUSR


def test_main_refuses_a_dirty_tree_before_creating_the_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(release, "git_state", lambda root, runner=None: GitState("0" * 40, True))
    out = tmp_path / "out"

    code = release.main(["--base-url", "https://lab.example.edu.cn/cod-agent/2026.12.0", "--out", str(out)])

    assert code == 1
    assert "--allow-dirty" in capsys.readouterr().err
    assert not out.exists()


def test_main_rejects_a_plain_http_release_url(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out"

    code = release.main(["--base-url", "http://lab.example.edu.cn/cod-agent", "--out", str(out)])

    assert code == 1
    assert "https" in capsys.readouterr().err
    assert not out.exists()
