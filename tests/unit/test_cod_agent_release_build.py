"""Deterministic tests for scripts/build_cod_agent_release.py and the installer templates.

No uv, network or package index is used: uv invocations go through fake
runners, and installer runs use a fake uv, a bundle folder and a scratch HOME.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import zipfile

import pytest

from cod_agent import docs_index
from cod_agent.docs_index import DocsIndex, KnowledgeBase
from scripts import build_cod_agent_release as release
from scripts.build_cod_agent_release import (
    BundleDocs,
    GitState,
    ReleaseError,
    check_platform_wheels,
    constraint_pins,
    escape_powershell_messages,
    export_constraints,
    inspect_wheel,
    prepare_output_dir,
    read_versions,
    render_install_cmd,
    render_install_ps1,
    render_install_sh,
    render_readme,
    render_template,
    unescape_powershell_messages,
    write_bundle,
    write_zip,
)

ROOT = Path(__file__).resolve().parents[2]
SH_TEMPLATE = (ROOT / "install" / "install.sh").read_text(encoding="utf-8")
PS1_TEMPLATE = (ROOT / "install" / "install.ps1").read_text(encoding="utf-8")
CMD_TEMPLATE = (ROOT / "install" / "install.cmd").read_text(encoding="utf-8")
README_TEMPLATE = (ROOT / "install" / "README.txt").read_text(encoding="utf-8")
STUDENT_GUIDE = (ROOT / "docs" / "cod-agent" / "student-guide.md").read_text(encoding="utf-8")
DOCS_JSON = ROOT / "tests" / "fixtures" / "cod_agent" / "docs" / "search_index.json"
SAMPLE_VALUES = {
    "VERSION": "2026.12.0",
    "AGENT_LIBOS_VERSION": "1.6.0",
    "TOOL_NAME": "agent-libos",
    "WHEEL_NAME": "agent_libos-1.6.0-py3-none-any.whl",
    "WHEEL_SHA256": "a" * 64,
    "CONSTRAINTS_SHA256": "b" * 64,
    "DOCS_DIR": release.DOCS_DIR,
    "PYTHON": release.DEFAULT_PYTHON,
    "PYTHON_WINDOWS_ARM64": release.WINDOWS_ARM64_PYTHON,
    "DEFAULT_INDEX": release.DEFAULT_INDEX,
    "PYTHON_MIRROR": release.PYTHON_INSTALL_MIRROR,
    "UV_MIN_VERSION": release.UV_MIN_VERSION,
}
CREATED_AT = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)

needs_sh = pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="needs a POSIX shell")
needs_pwsh = pytest.mark.skipif(
    os.name == "nt" or shutil.which("pwsh") is None, reason="needs PowerShell 7 (pwsh) on macOS or Linux"
)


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
# Template rendering


def test_installer_templates_render_every_placeholder() -> None:
    script = render_install_sh(SH_TEMPLATE, SAMPLE_VALUES)
    powershell = render_install_ps1(PS1_TEMPLATE, SAMPLE_VALUES)

    for rendered in (script, powershell):
        assert "@@" not in rendered
        assert SAMPLE_VALUES["WHEEL_SHA256"] in rendered
        assert SAMPLE_VALUES["CONSTRAINTS_SHA256"] in rendered
        assert SAMPLE_VALUES["DEFAULT_INDEX"] in rendered
        assert SAMPLE_VALUES["PYTHON_MIRROR"] in rendered
        # Nothing is downloaded from a release server any more.
        assert "BASE_URL" not in rendered and "ReleaseBaseUrl" not in rendered
    assert script.startswith("#!/bin/sh\n")
    assert "\r" not in script
    assert f"WHEEL_SHA256='{'a' * 64}'" in script
    assert "DOCS_DIR_NAME='course-docs'" in script
    assert f"$WheelSha256 = '{'a' * 64}'" in powershell
    assert "$DocsDirName = 'course-docs'" in powershell
    assert "$WindowsArm64Python = '3.12'" in powershell


def test_bundle_layout_matches_what_the_docs_import_expects() -> None:
    assert release.DOCS_DIR == docs_index.BUNDLE_DOCS_DIR
    assert release.DOCS_INDEX_NAME == docs_index.BUNDLE_INDEX_FILE
    assert release.DOCS_SOURCE_NAME == docs_index.BUNDLE_SOURCE_FILE
    for template in (SH_TEMPLATE, PS1_TEMPLATE):
        assert f"'{docs_index.BUNDLE_INDEX_FILE}'" in template or f"/{docs_index.BUNDLE_INDEX_FILE}\"" in template


def test_template_rendering_rejects_missing_unknown_and_unsafe_values() -> None:
    with pytest.raises(ReleaseError, match="lacks placeholders"):
        render_template(SH_TEMPLATE.replace("@@WHEEL_SHA256@@", "0" * 64), SAMPLE_VALUES, name="install.sh")
    with pytest.raises(ReleaseError, match="lacks placeholders"):
        render_template(SH_TEMPLATE.replace("@@DOCS_DIR@@", "course-docs"), SAMPLE_VALUES, name="install.sh")
    with pytest.raises(ReleaseError, match="unknown placeholders"):
        render_template(SH_TEMPLATE + "\n# @@SURPRISE@@\n", SAMPLE_VALUES, name="install.sh")
    for key, value in (
        ("DOCS_DIR", "course docs'; rm -rf ~; echo '"),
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


def test_install_cmd_is_ascii_crlf_and_restores_its_message() -> None:
    rendered = render_install_cmd(CMD_TEMPLATE)

    assert rendered.isascii()
    assert rendered.startswith("@echo off\r\n") and rendered.endswith("\r\n")
    assert "\n" not in rendered.replace("\r\n", "")
    assert unescape_powershell_messages(rendered).replace("\r\n", "\n") == CMD_TEMPLATE.replace("\r\n", "\n")
    assert "\\u5b89\\u88c5" in rendered  # 安装
    assert '-ExecutionPolicy Bypass -File "%~dp0install.ps1"' in rendered
    assert '"COD_AGENT_BUNDLE_DIR=%~dp0"' in rendered
    assert 'if not "%COD_AGENT_NO_PAUSE%"=="1" pause' in rendered
    lines = rendered.split("\r\n")
    labels = {line[1:] for line in lines if line.startswith(":")}
    targets = {match for line in lines for match in re.findall(r"\bgoto (\w+)", line)}
    assert targets and targets <= labels


@pytest.mark.parametrize(
    ("change", "error"),
    (
        (("安装失败：", "安装失败 100%："), "'%'"),
        (("安装失败：", "安装失败！!"), "'!'"),
        (("安装失败：", "安装失败 C:\\temp："), "backslashes"),
        (("rem END COD-AGENT MESSAGES", "rem END"), "exactly one messages block"),
        (("rem COD-Agent installer entry", "rem COD-Agent 安装入口"), "non-ASCII"),
        (("setlocal", "setlocal @@VERSION@@"), "'@@'"),
        (("@echo off", "echo on"), "@echo off"),
    ),
)
def test_install_cmd_rejects_text_cmd_would_change(change: tuple[str, str], error: str) -> None:
    old, new = change
    assert old in CMD_TEMPLATE

    with pytest.raises(ReleaseError, match=error):
        render_install_cmd(CMD_TEMPLATE.replace(old, new, 1))


def test_readme_is_crlf_and_keeps_the_docs_section_only_with_docs() -> None:
    notice = docs_index.DOCS_NOTICE_ZH

    with_docs = render_readme(README_TEMPLATE, version="2026.12.0", docs_notice=notice)
    without = render_readme(README_TEMPLATE, version="2026.12.0", docs_notice=None)

    for text in (with_docs, without):
        assert "\n" not in text.replace("\r\n", "")
        assert "@@" not in text
        assert text.startswith("COD-Agent 计组实验排障助手 2026.12.0\r\n")
        assert "install.cmd" in text and "install.sh" in text and "cod-agent setup" in text
    assert "course-docs" in with_docs and with_docs.endswith(notice + "\r\n")
    assert "课程文档索引" not in without and "course-docs" not in without
    assert without.endswith("这个文件夹可以删除。\r\n")
    with pytest.raises(ReleaseError, match="@@VERSION@@ once"):
        render_readme(README_TEMPLATE.replace("@@VERSION@@", "x"), version="2026.12.0", docs_notice=notice)
    with pytest.raises(ReleaseError, match="@@DOCS_NOTICE@@ once"):
        render_readme(README_TEMPLATE + "@@DOCS_NOTICE@@\n", version="2026.12.0", docs_notice=notice)


@needs_sh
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


@needs_sh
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
# Installer runs: a bundle folder, a fake uv and a scratch HOME (never the real ones)

_BUNDLED_WHEEL = b"bundled wheel bytes\n" * 4096
_BUNDLED_CONSTRAINTS = b"pyyaml==6.0.3\n"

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
                cp "$FAKE_COD_AGENT_SRC" "$FAKE_UV_BIN/cod-agent"
                chmod +x "$FAKE_UV_BIN/cod-agent"
                ;;
            dir) echo "$FAKE_UV_BIN" ;;
        esac
        ;;
esac
exit 0
"""

# The cod-agent that the fake `uv tool install` puts on PATH.
_FAKE_COD_AGENT = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_COD_AGENT_LOG"
case "${1:-}" in
    --version) echo "COD-Agent fake" ;;
    docs) exit "${FAKE_DOCS_EXIT:-0}" ;;
esac
exit 0
"""


@dataclass(frozen=True)
class _Sandbox:
    root: Path
    bundle: Path
    home: Path
    cod_home: Path
    uv_log: Path
    cod_agent_log: Path
    env: dict[str, str]

    def values(self) -> dict[str, str]:
        return {
            **SAMPLE_VALUES,
            "WHEEL_SHA256": hashlib.sha256(_BUNDLED_WHEEL).hexdigest(),
            "CONSTRAINTS_SHA256": hashlib.sha256(_BUNDLED_CONSTRAINTS).hexdigest(),
        }

    def uv_commands(self) -> list[str]:
        if not self.uv_log.exists():
            return []
        return [line.split()[0] for line in self.uv_log.read_text(encoding="utf-8").splitlines() if line]

    def cod_agent_calls(self) -> list[str]:
        if not self.cod_agent_log.exists():
            return []
        return self.cod_agent_log.read_text(encoding="utf-8").splitlines()

    def docs_import(self) -> str:
        return f"docs import {self.bundle.resolve() / release.DOCS_DIR}"

    def written_files(self) -> list[Path]:
        return [path for path in self.cod_home.rglob("*") if not path.is_dir()]


def _sandbox(tmp_path: Path, *, bundle_name: str = "下载/COD-Agent 2026.12.0", docs: bool = True) -> _Sandbox:
    """An extracted bundle, a fake uv first on PATH and a scratch HOME.

    The bundle folder has a space and Chinese characters in its path, as a
    student's Downloads folder may.  The environment is built from scratch, so
    the installer cannot find the developer's uv, caches or shell files
    through inherited variables.
    """
    root = tmp_path / "sandbox"
    tools, home, bundle = root / "tools", root / "home", root / bundle_name
    for directory in (tools, home, bundle):
        directory.mkdir(parents=True)
    for name, text in (("uv", _FAKE_UV), ("fake-cod-agent", _FAKE_COD_AGENT)):
        (tools / name).write_text(text, encoding="utf-8")
        (tools / name).chmod(0o755)
    (bundle / SAMPLE_VALUES["WHEEL_NAME"]).write_bytes(_BUNDLED_WHEEL)
    (bundle / "constraints.txt").write_bytes(_BUNDLED_CONSTRAINTS)
    if docs:
        (bundle / release.DOCS_DIR).mkdir()
        shutil.copyfile(DOCS_JSON, bundle / release.DOCS_DIR / release.DOCS_INDEX_NAME)
    cod_home = root / "cod-home"
    uv_log, cod_agent_log = root / "uv.log", root / "cod-agent.log"
    env = {
        "PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(home),
        # The macOS Terminal default; bash 3.2 misreads "$name中" only in a UTF-8 locale.
        "LANG": "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8",
        "COD_AGENT_HOME": str(cod_home),
        "COD_AGENT_NO_MODIFY_PATH": "1",
        "FAKE_UV_LOG": str(uv_log),
        "FAKE_UV_VERSION": "0.13.10",
        "FAKE_UV_BIN": str(root / "uv-bin"),
        "FAKE_COD_AGENT_SRC": str(tools / "fake-cod-agent"),
        "FAKE_COD_AGENT_LOG": str(cod_agent_log),
    }
    box = _Sandbox(root, bundle, home, cod_home, uv_log, cod_agent_log, env)
    (bundle / "install.sh").write_bytes(render_install_sh(SH_TEMPLATE, box.values()).encode("utf-8"))
    (bundle / "install.sh").chmod(0o755)
    (bundle / "install.ps1").write_bytes(render_install_ps1(PS1_TEMPLATE, box.values()).encode("ascii"))
    return box


def _run_sh(box: _Sandbox, script: str, *, cwd: Path, env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", script],
        cwd=cwd,
        env=dict(env if env is not None else box.env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )


@needs_sh
@pytest.mark.parametrize(
    ("damage", "message"),
    (
        ("wheel", "文件校验失败：agent_libos-1.6.0-py3-none-any.whl"),
        ("constraints", "找到 constraints.txt"),
    ),
)
def test_shell_installer_stops_on_a_damaged_bundle_before_running_uv(
    tmp_path: Path, damage: str, message: str
) -> None:
    box = _sandbox(tmp_path)
    if damage == "wheel":
        (box.bundle / SAMPLE_VALUES["WHEEL_NAME"]).write_bytes(b"cut off by an interrupted download\n")
    else:
        (box.bundle / "constraints.txt").unlink()

    completed = _run_sh(box, str(box.bundle / "install.sh"), cwd=box.root)

    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert message in completed.stderr
    assert "重新下载压缩包" in completed.stderr
    assert box.uv_commands() == []
    assert box.cod_agent_calls() == []
    assert list(box.home.iterdir()) == []
    assert box.written_files() == []


@needs_sh
def test_shell_installer_installs_from_the_bundle_and_imports_the_docs(tmp_path: Path) -> None:
    box = _sandbox(tmp_path)
    elsewhere = box.root / "elsewhere"
    elsewhere.mkdir()

    completed = _run_sh(box, str(box.bundle / "install.sh"), cwd=elsewhere)

    assert completed.returncode == 0, completed.stderr
    assert "校验通过：agent_libos-1.6.0-py3-none-any.whl" in completed.stdout
    assert "自检通过：COD-Agent fake" in completed.stdout
    assert f"安装包：{box.bundle.resolve()}" in completed.stdout
    assert "安装包文件夹现在可以删除。" in completed.stdout
    assert box.uv_commands() == ["--version", "python", "python", "tool", "tool"]
    install = next(line for line in box.uv_log.read_text(encoding="utf-8").splitlines() if line.startswith("tool install"))
    assert install.endswith(f"--constraints {box.bundle.resolve()}/constraints.txt "
                            f"{box.bundle.resolve()}/{SAMPLE_VALUES['WHEEL_NAME']}")
    assert box.cod_agent_calls() == ["--version", box.docs_import()]
    assert list(box.home.iterdir()) == []
    assert list(elsewhere.iterdir()) == []


@needs_sh
def test_shell_installer_finds_its_folder_from_a_relative_path_despite_cdpath(tmp_path: Path) -> None:
    box = _sandbox(tmp_path, bundle_name="COD-Agent-2026.12.0")
    decoy = box.root / "decoy"
    (decoy / box.bundle.name).mkdir(parents=True)  # what `cd COD-Agent-2026.12.0` would find through CDPATH
    env = {**box.env, "CDPATH": str(decoy)}

    from_parent = _run_sh(box, f"{box.bundle.name}/install.sh", cwd=box.root, env=env)
    from_inside = _run_sh(box, "install.sh", cwd=box.bundle, env=env)

    for completed in (from_parent, from_inside):
        assert completed.returncode == 0, completed.stderr
    assert box.cod_agent_calls() == ["--version", box.docs_import()] * 2


@needs_sh
@pytest.mark.parametrize("case", ("no-docs", "import-fails"))
def test_shell_installer_finishes_without_the_docs_index(tmp_path: Path, case: str) -> None:
    box = _sandbox(tmp_path, docs=case != "no-docs")
    env = {**box.env, "FAKE_DOCS_EXIT": "1"}

    completed = _run_sh(box, str(box.bundle / "install.sh"), cwd=box.root, env=env)

    assert completed.returncode == 0, completed.stderr
    assert "安装完成" in completed.stdout
    if case == "no-docs":
        assert "没有附带课程文档索引" in completed.stdout
        assert box.cod_agent_calls() == ["--version"]
    else:
        assert "课程文档索引没有导入成功" in completed.stderr
        assert box.cod_agent_calls() == ["--version", box.docs_import()]


def _pwsh(box: _Sandbox, script: Path, *, cwd: Path, extra: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    pwsh_home = box.root / "pwsh-home"
    env = {
        **box.env,
        "POWERSHELL_TELEMETRY_OPTOUT": "1",
        "POWERSHELL_UPDATECHECK": "Off",
        "PSModuleAnalysisCachePath": str(pwsh_home / "ModuleAnalysisCache"),
        "XDG_CONFIG_HOME": str(pwsh_home / "config"),
        "XDG_DATA_HOME": str(pwsh_home / "data"),
        "XDG_CACHE_HOME": str(pwsh_home / "cache"),
        **(extra or {}),
    }
    return subprocess.run(
        [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive", "-File", str(script)],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )


@needs_pwsh
def test_powershell_installer_installs_from_its_own_folder_and_imports_the_docs(tmp_path: Path) -> None:
    box = _sandbox(tmp_path)
    elsewhere = box.root / "elsewhere"
    elsewhere.mkdir()

    completed = _pwsh(box, box.bundle / "install.ps1", cwd=elsewhere)

    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert "校验通过：constraints.txt" in output
    assert "自检通过：COD-Agent fake" in output
    assert "安装包文件夹现在可以删除。" in output
    assert box.uv_commands() == ["--version", "python", "python", "tool", "tool"]
    assert box.cod_agent_calls() == ["--version", box.docs_import()]
    assert list(elsewhere.iterdir()) == []


@needs_pwsh
@pytest.mark.parametrize("case", ("damaged-wheel", "missing-folder"))
def test_powershell_installer_stops_on_a_damaged_bundle_before_running_uv(tmp_path: Path, case: str) -> None:
    box = _sandbox(tmp_path)
    extra: dict[str, str] = {}
    if case == "damaged-wheel":
        (box.bundle / SAMPLE_VALUES["WHEEL_NAME"]).write_bytes(b"cut off by an interrupted download\n")
        expected = "文件校验失败：agent_libos-1.6.0-py3-none-any.whl"
    else:
        extra["COD_AGENT_BUNDLE_DIR"] = str(box.root / "not-extracted")
        expected = "找不到安装包所在的文件夹"

    completed = _pwsh(box, box.bundle / "install.ps1", cwd=box.root, extra=extra)

    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output
    assert expected in output
    assert "全部解压缩" in output
    assert box.uv_commands() == []
    assert box.cod_agent_calls() == []
    assert box.written_files() == []


@needs_pwsh
def test_unrendered_powershell_template_refuses_to_run(tmp_path: Path) -> None:
    box = _sandbox(tmp_path)

    completed = _pwsh(box, ROOT / "install" / "install.ps1", cwd=box.root)

    assert completed.returncode != 0
    assert "模板" in completed.stdout + completed.stderr
    assert box.uv_commands() == []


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
# Course docs index for the bundle


def test_load_docs_file_validates_the_index_and_records_its_time(tmp_path: Path) -> None:
    saved = tmp_path / "search_index.json"
    shutil.copyfile(DOCS_JSON, saved)
    os.utime(saved, (1_764_547_200, 1_764_547_200))  # 2025-12-01T00:00:00Z

    docs = release.load_docs_file(saved)

    assert docs.body == DOCS_JSON.read_bytes()
    assert docs.source["sha256"] == hashlib.sha256(docs.body).hexdigest()
    assert (docs.source["pages"], docs.source["sections"], docs.source["bytes"]) == (9, 19, len(docs.body))
    assert docs.source["fetched_at"] == "2025-12-01T00:00:00+00:00"
    assert docs.source["source_url"] == docs_index.DEFAULT_URL
    assert docs.source["etag"] is None
    assert docs.source["notice"] == docs_index.DOCS_NOTICE_ZH


def test_load_docs_file_refuses_files_that_are_not_a_search_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = tmp_path / "login.html"
    page.write_text("<html>proxy login</html>", encoding="utf-8")

    with pytest.raises(ReleaseError, match="not a MkDocs search index"):
        release.load_docs_file(page)
    with pytest.raises(ReleaseError, match="cannot read"):
        release.load_docs_file(tmp_path / "missing.json")
    monkeypatch.setattr(docs_index, "MAX_INDEX_BYTES", 100)
    with pytest.raises(ReleaseError, match="larger than"):
        release.load_docs_file(DOCS_JSON)


def test_fetch_docs_explains_the_offline_options(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreachable(*args: object, **kwargs: object) -> object:
        raise RuntimeError("network error: ConnectError")

    monkeypatch.setattr(docs_index, "fetch_search_index", unreachable)

    with pytest.raises(ReleaseError, match="--docs-index FILE or --no-docs"):
        release.fetch_docs()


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


def _write_sample_bundle(tmp_path: Path, docs: BundleDocs | None) -> tuple[Path, dict[str, object]]:
    wheel = _fake_wheel(tmp_path)
    constraints = tmp_path / "constraints.txt"
    constraints.write_text("pyyaml==6.0.3\n    # via agent-libos\nrich==15.0.0 ; python_version >= '3.11'\n",
                           encoding="utf-8")
    out = prepare_output_dir(tmp_path / "out")
    bundle = out / release.bundle_name("2026.12.0")
    manifest = write_bundle(
        bundle,
        wheel=wheel,
        constraints=constraints,
        sh_template=SH_TEMPLATE,
        ps1_template=PS1_TEMPLATE,
        cmd_template=CMD_TEMPLATE,
        readme_template=README_TEMPLATE,
        student_guide=STUDENT_GUIDE,
        docs=docs,
        product_version="2026.12.0",
        dist_name="agent-libos",
        dist_version="1.6.0",
        git=GitState("0" * 40, False),
        build_info={"uv": "uv 0.13.10", "wheel_contract": "passed"},
        created_at=CREATED_AT,
    )
    return bundle, manifest


def _relative_files(bundle: Path) -> set[str]:
    return {path.relative_to(bundle).as_posix() for path in bundle.rglob("*") if path.is_file()}


def test_write_bundle_records_digests_and_bakes_them_into_the_installers(tmp_path: Path) -> None:
    docs = release.load_docs_file(DOCS_JSON)

    bundle, manifest = _write_sample_bundle(tmp_path, docs)

    wheel_name = SAMPLE_VALUES["WHEEL_NAME"]
    assert bundle.name == "COD-Agent-2026.12.0"
    assert _relative_files(bundle) == {
        wheel_name, "constraints.txt", "install.sh", "install.ps1", "install.cmd", "README.txt",
        "student-guide.md", "course-docs/search_index.json", "course-docs/source.json", "release.json", "SHA256SUMS",
    }
    wheel_sha256 = _sha256(bundle / wheel_name)
    constraints_sha256 = _sha256(bundle / "constraints.txt")
    assert manifest == json.loads((bundle / "release.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == "cod-agent-release/2"
    assert manifest["bundle"] == "COD-Agent-2026.12.0"
    assert manifest["version"] == "2026.12.0"
    assert manifest["agent_libos_version"] == "1.6.0"
    assert manifest["created_at"] == "2026-12-03T08:00:00Z"
    assert (manifest["git_commit"], manifest["git_dirty"]) == ("0" * 40, False)
    assert manifest["wheel"] == wheel_name
    assert manifest["wheel_sha256"] == wheel_sha256
    assert manifest["constraints_sha256"] == constraints_sha256
    assert manifest["constraints_pins"] == 2
    assert manifest["install"]["tool_name"] == "agent-libos"  # type: ignore[index]
    assert manifest["install"]["console_script"] == "cod-agent"  # type: ignore[index]
    assert manifest["install"]["extras"] == []  # type: ignore[index]
    assert manifest["course_docs"] == {
        "source_url": docs_index.DEFAULT_URL, "fetched_at": docs.source["fetched_at"], "etag": None,
        "last_modified": None, "bytes": len(docs.body), "sha256": _sha256(DOCS_JSON), "pages": 9, "sections": 19,
    }
    files = {entry["name"]: entry for entry in manifest["files"]}  # type: ignore[attr-defined]
    assert set(files) == _relative_files(bundle) - {"release.json", "SHA256SUMS"}
    assert {name: entry["sha256"] for name, entry in files.items()} == {
        name: _sha256(bundle / name) for name in files
    }
    assert files["install.cmd"]["role"] == "installer-windows-entry"
    assert files["course-docs/search_index.json"]["role"] == "course-docs-index"

    checksums = (bundle / "SHA256SUMS").read_text(encoding="ascii").splitlines()
    assert checksums == sorted(checksums, key=lambda line: line.split("  ", 1)[1])
    assert {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in checksums} == {
        name: _sha256(bundle / name) for name in _relative_files(bundle) - {"SHA256SUMS"}
    }

    script = (bundle / "install.sh").read_text(encoding="utf-8")
    powershell = (bundle / "install.ps1").read_bytes()
    cmd = (bundle / "install.cmd").read_bytes()
    readme = (bundle / "README.txt").read_bytes()
    assert f"WHEEL_SHA256='{wheel_sha256}'" in script
    assert f"CONSTRAINTS_SHA256='{constraints_sha256}'" in script
    assert f"$WheelSha256 = '{wheel_sha256}'".encode("ascii") in powershell
    assert powershell.isascii() and cmd.isascii()
    assert b"\n" not in cmd.replace(b"\r\n", b"")
    assert readme.startswith(b"\xef\xbb\xbf")
    assert docs_index.DOCS_NOTICE_ZH in readme.decode("utf-8-sig")
    assert (bundle / "student-guide.md").read_text(encoding="utf-8") == STUDENT_GUIDE.replace("\r\n", "\n")
    assert json.loads((bundle / "course-docs" / "source.json").read_text(encoding="utf-8")) == docs.source
    assert (bundle / "course-docs" / "search_index.json").read_bytes() == DOCS_JSON.read_bytes()
    if os.name != "nt":
        assert (bundle / "install.sh").stat().st_mode & stat.S_IXUSR


def test_bundled_docs_import_with_their_recorded_download_time(tmp_path: Path) -> None:
    docs = release.load_docs_file(DOCS_JSON)
    bundle, _ = _write_sample_bundle(tmp_path, docs)
    index = DocsIndex(tmp_path / "cache", cards=KnowledgeBase(tmp_path / "no-cards"))

    result = index.import_bundle(bundle / "course-docs")

    assert result.ok and result.changed and (result.pages, result.sections) == (9, 19)
    assert index.status().fetched_at == docs.source["fetched_at"]


def test_write_bundle_without_docs_leaves_out_the_folder_and_its_readme_section(tmp_path: Path) -> None:
    bundle, manifest = _write_sample_bundle(tmp_path, None)

    assert not (bundle / "course-docs").exists()
    assert manifest["course_docs"] is None
    readme = (bundle / "README.txt").read_bytes().decode("utf-8-sig")
    assert "course-docs" not in readme and "课程文档索引" not in readme


def test_write_bundle_refuses_docs_that_do_not_match_their_record(tmp_path: Path) -> None:
    docs = release.load_docs_file(DOCS_JSON)

    with pytest.raises(ReleaseError, match="does not match its source record"):
        _write_sample_bundle(tmp_path, BundleDocs(docs.body + b" ", docs.source))


def test_write_zip_keeps_one_folder_ascii_names_and_the_executable_bit(tmp_path: Path) -> None:
    bundle, _ = _write_sample_bundle(tmp_path, release.load_docs_file(DOCS_JSON))

    archive = write_zip(bundle, tmp_path / "out" / "COD-Agent-2026.12.0.zip", created_at=CREATED_AT)

    with zipfile.ZipFile(archive) as opened:
        infos = opened.infolist()
        assert infos[0].filename == "COD-Agent-2026.12.0/"
        assert all(info.filename.startswith("COD-Agent-2026.12.0/") and info.filename.isascii() for info in infos)
        assert all(info.date_time == (2026, 12, 3, 8, 0, 0) and info.create_system == 3 for info in infos)
        files = {info.filename.split("/", 1)[1]: info for info in infos if not info.is_dir()}
        assert set(files) == _relative_files(bundle)
        for name, info in files.items():
            assert opened.read(info) == (bundle / name).read_bytes()
            mode = stat.S_IMODE(info.external_attr >> 16)
            assert mode == (0o755 if name == "install.sh" else 0o644), name
        folders = [info for info in infos if info.is_dir()]
        assert {info.filename for info in folders} == {"COD-Agent-2026.12.0/", "COD-Agent-2026.12.0/course-docs/"}
        assert all(info.external_attr == (0o40755 << 16) | 0x10 for info in folders)
    (bundle / "说明.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ReleaseError, match="ASCII"):
        write_zip(bundle, tmp_path / "other.zip", created_at=CREATED_AT)


# ---------------------------------------------------------------------------
# main


def test_main_refuses_a_dirty_tree_before_creating_the_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(release, "git_state", lambda root, runner=None: GitState("0" * 40, True))
    out = tmp_path / "out"

    code = release.main(["--out", str(out), "--no-docs"])

    assert code == 1
    assert "--allow-dirty" in capsys.readouterr().err
    assert not out.exists()


def test_main_takes_either_a_saved_docs_index_or_none(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as stopped:
        release.main(["--out", str(tmp_path / "out"), "--no-docs", "--docs-index", str(DOCS_JSON)])

    assert stopped.value.code == 2
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("docs_mode", ("download", "file", "none"))
def test_main_writes_the_bundle_and_its_zip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], docs_mode: str
) -> None:
    product_version, _, dist_version = read_versions(ROOT)
    downloads: list[str] = []

    def fake_fetch(timeout: float = 60.0) -> BundleDocs:
        downloads.append("course site")
        return release.load_docs_file(DOCS_JSON)

    def fake_constraints(uv: str, root: Path, work: Path, runner: object = None) -> Path:
        target = work / "constraints.txt"
        target.write_text("pyyaml==6.0.3\n", encoding="utf-8")
        return target

    monkeypatch.setattr(release, "git_state", lambda root, runner=None: GitState("0" * 40, False))
    monkeypatch.setattr(release, "find_uv", lambda explicit: "uv")
    monkeypatch.setattr(release, "check_knowledge", lambda root, runner=None: "ok")
    monkeypatch.setattr(release, "fetch_docs", fake_fetch)
    monkeypatch.setattr(
        release, "build_wheel",
        lambda uv, root, work, runner=None: _fake_wheel(work, product_version=product_version,
                                                        dist_version=dist_version),
    )
    monkeypatch.setattr(release, "export_constraints", fake_constraints)
    monkeypatch.setattr(release, "_run", lambda command, cwd, env=None: "uv 0.13.10 (fake)\n")
    out = tmp_path / "out"
    arguments = ["--out", str(out), "--skip-wheel-contract"]
    if docs_mode == "file":
        arguments += ["--docs-index", str(DOCS_JSON)]
    elif docs_mode == "none":
        arguments.append("--no-docs")

    code = release.main(arguments)

    captured = capsys.readouterr()
    assert code == 0, captured.err
    name = f"COD-Agent-{product_version}"
    assert sorted(path.name for path in out.iterdir()) == [name, f"{name}.zip"]
    with zipfile.ZipFile(out / f"{name}.zip") as archive:
        names = set(archive.namelist())
    assert f"{name}/install.cmd" in names and f"{name}/README.txt" in names
    assert (f"{name}/course-docs/search_index.json" in names) is (docs_mode != "none")
    assert downloads == (["course site"] if docs_mode == "download" else [])
    assert f"Upload {out / f'{name}.zip'}" in captured.out
    assert ("no course docs index" in captured.out) is (docs_mode == "none")
