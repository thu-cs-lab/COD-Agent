"""Build the COD-Agent installation bundle for the course files.

Run it from a clean checkout of the repository (nothing is uploaded)::

    uv run python scripts/build_cod_agent_release.py --out /tmp/cod-agent-2026.12.0

The output folder receives ``COD-Agent-<version>/`` and the same folder as
``COD-Agent-<version>.zip``, which the TA uploads to the course files.  The
script builds the wheel with ``uv build --wheel`` into a temporary directory,
exports ``constraints.txt`` from ``uv.lock`` (``uv export --frozen --no-dev
--no-emit-project --no-hashes``, no extras), renders ``install/install.sh``,
``install/install.ps1`` and ``install/install.cmd`` with the file names,
versions and SHA-256 digests baked in, adds ``README.txt`` and the student
guide, downloads the course docs search index into ``course-docs/`` (for
internal course use; ``--docs-index FILE`` uses a saved copy, ``--no-docs``
leaves it out), and writes ``release.json`` plus ``SHA256SUMS``.  Nothing is
written inside the repository; ``--out`` must be a new or empty directory.
See docs/cod-agent/ta-guide.md.
"""

from __future__ import annotations

import argparse
import ast
from collections.abc import Mapping, Sequence
from configparser import ConfigParser
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from typing import Any, Protocol
import zipfile

ROOT = Path(__file__).resolve().parents[1]
INSTALL_DIR = ROOT / "install"
SH_TEMPLATE = INSTALL_DIR / "install.sh"
PS1_TEMPLATE = INSTALL_DIR / "install.ps1"
CMD_TEMPLATE = INSTALL_DIR / "install.cmd"
README_TEMPLATE = INSTALL_DIR / "README.txt"
STUDENT_GUIDE = ROOT / "docs" / "cod-agent" / "student-guide.md"

PRODUCT_NAME = "COD-Agent"
PRODUCT_PACKAGE = "cod_agent"
CONSOLE_SCRIPT = "cod-agent"
CONSOLE_TARGET = "cod_agent.cli:main"
CONSTRAINTS_NAME = "constraints.txt"
MANIFEST_NAME = "release.json"
CHECKSUMS_NAME = "SHA256SUMS"
MANIFEST_SCHEMA = "cod-agent-release/2"
README_NAME = "README.txt"
STUDENT_GUIDE_NAME = "student-guide.md"
# Must match cod_agent.docs_index.BUNDLE_DOCS_DIR / BUNDLE_INDEX_FILE / BUNDLE_SOURCE_FILE.
DOCS_DIR = "course-docs"
DOCS_INDEX_NAME = "search_index.json"
DOCS_SOURCE_NAME = "source.json"

# Interpreter pins for `uv tool install --managed-python --python ...`.  The wheel
# requires >=3.11,<3.15; PyYAML has no cp311 win_arm64 wheel, so Windows on ARM
# uses 3.12.
DEFAULT_PYTHON = "3.11"
WINDOWS_ARM64_PYTHON = "3.12"
# Mainland-China mirrors; the installers only use them when the student has not
# configured UV_DEFAULT_INDEX / UV_PYTHON_INSTALL_MIRROR already.
DEFAULT_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"
PYTHON_INSTALL_MIRROR = (
    "https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone"
)
# Oldest uv with every option the installers pass (`--managed-python` arrived in
# 0.6.8; `uv python install --no-bin` with 0.8).
UV_MIN_VERSION = "0.8.0"

# (uv --python-platform target, Python version) pairs students install on.
PLATFORM_TARGETS: tuple[tuple[str, str], ...] = (
    ("x86_64-pc-windows-msvc", DEFAULT_PYTHON),
    ("aarch64-pc-windows-msvc", WINDOWS_ARM64_PYTHON),
    ("x86_64-apple-darwin", DEFAULT_PYTHON),
    ("aarch64-apple-darwin", DEFAULT_PYTHON),
    ("x86_64-unknown-linux-gnu", DEFAULT_PYTHON),
    ("aarch64-unknown-linux-gnu", DEFAULT_PYTHON),
)

PLACEHOLDER = re.compile(r"@@([A-Z][A-Z0-9_]*)@@")
REQUIRED_PLACEHOLDERS = frozenset(
    {
        "VERSION",
        "AGENT_LIBOS_VERSION",
        "TOOL_NAME",
        "WHEEL_NAME",
        "WHEEL_SHA256",
        "CONSTRAINTS_SHA256",
        "DOCS_DIR",
        "PYTHON",
        "DEFAULT_INDEX",
        "PYTHON_MIRROR",
        "UV_MIN_VERSION",
    }
)
# Everything substituted into the installers is inside single quotes in both
# shells; this alphabet can never close the quotes or start an expansion.
_SAFE_VALUE = re.compile(r"[A-Za-z0-9._~:/%+-]+\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)*(?:[.+-][0-9A-Za-z.]+)?\Z")
_WHEEL_NAME = re.compile(r"[A-Za-z0-9_.+-]+-py3-none-any\.whl\Z")

PS_MESSAGES_BEGIN = "# BEGIN COD-AGENT MESSAGES"
PS_MESSAGES_END = "# END COD-AGENT MESSAGES"
CMD_MESSAGES_BEGIN = "rem BEGIN COD-AGENT MESSAGES"
CMD_MESSAGES_END = "rem END COD-AGENT MESSAGES"

# Index settings that change which registry uv resolves against.  The offline
# lock-freshness check must see the project's own registry (the one recorded in
# uv.lock), not a mirror configured for downloads, or uv tries to re-resolve.
_INDEX_ENVIRONMENT = (
    "UV_DEFAULT_INDEX",
    "UV_INDEX",
    "UV_INDEX_URL",
    "UV_EXTRA_INDEX_URL",
    "UV_FIND_LINKS",
    "UV_NO_INDEX",
    "UV_INDEX_STRATEGY",
)


class ReleaseError(RuntimeError):
    """A release cannot be built; the message says why."""


@dataclass(frozen=True)
class GitState:
    commit: str | None
    dirty: bool | None


class Runner(Protocol):
    def __call__(
        self, command: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None
    ) -> str: ...


# --------------------------------------------------------------------------
# Inputs


def module_string_constant(path: Path, name: str) -> str:
    """Read ``name = "literal"`` from a module without importing it."""

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in node.targets
        ):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                return node.value.value
    raise ReleaseError(f"{path.name} must assign {name} a string literal")


def read_versions(root: Path) -> tuple[str, str, str]:
    """Return (cod_agent version, distribution name, distribution version)."""

    product_version = module_string_constant(root / PRODUCT_PACKAGE / "__init__.py", "__version__")
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject.get("project", {})
    name = str(project.get("name", ""))
    version = str(project.get("version", ""))
    scripts = project.get("scripts", {})
    if not name or not version:
        raise ReleaseError("pyproject.toml has no project name/version")
    if scripts.get(CONSOLE_SCRIPT) != CONSOLE_TARGET:
        raise ReleaseError(
            f"pyproject.toml must declare the console script {CONSOLE_SCRIPT} = {CONSOLE_TARGET!r}"
        )
    for label, value in (("cod_agent.__version__", product_version), ("project.version", version)):
        if not _VERSION.fullmatch(value):
            raise ReleaseError(f"{label} {value!r} is not a plain release version")
    return product_version, name, version


def _run(command: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None) -> str:
    completed = subprocess.run(
        list(command),
        cwd=cwd,
        env=None if env is None else dict(env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise ReleaseError(f"command failed ({completed.returncode}): {' '.join(command)}\n{detail}")
    return completed.stdout


def git_state(root: Path, runner: Runner = _run) -> GitState:
    git = shutil.which("git")
    if git is None:
        return GitState(None, None)
    try:
        commit = runner([git, "rev-parse", "HEAD"], root).strip()
        status = runner([git, "status", "--porcelain", "--untracked-files=normal"], root)
    except ReleaseError:
        return GitState(None, None)
    return GitState(commit or None, bool(status.strip()))


def find_uv(explicit: str | None) -> str:
    candidate = explicit or os.environ.get("UV") or shutil.which("uv")
    if not candidate:
        raise ReleaseError("uv was not found; install uv or pass --uv")
    return candidate


# --------------------------------------------------------------------------
# Build steps


def check_knowledge(root: Path, runner: Runner = _run) -> str:
    """Validate the packaged knowledge cards and their generated index.json."""

    environment = dict(os.environ, PYTHONPATH=str(root), PYTHONDONTWRITEBYTECODE="1")
    return runner([sys.executable, "-m", f"{PRODUCT_PACKAGE}.knowledge", "--check"], root, environment).strip()


def build_wheel(uv: str, root: Path, work: Path, runner: Runner = _run) -> Path:
    dist = work / "dist"
    dist.mkdir()
    runner(
        [uv, "build", "--wheel", "--no-create-gitignore", "--out-dir", str(dist), str(root)],
        root,
    )
    wheels = sorted(dist.glob("*.whl"))
    if len(wheels) != 1:
        raise ReleaseError(f"uv build produced {len(wheels)} wheels, expected exactly one")
    return wheels[0]


def lock_check_environment(environ: Mapping[str, str]) -> dict[str, str]:
    return {key: value for key, value in environ.items() if key not in _INDEX_ENVIRONMENT}


def export_constraints(uv: str, root: Path, work: Path, runner: Runner = _run) -> Path:
    # The lock must already match pyproject.toml; --frozen alone would export a stale lock.
    # Offline and without uv.toml/index overrides this compares uv.lock with
    # pyproject.toml only; it never rewrites the lock.
    runner(
        [uv, "lock", "--check", "--offline", "--no-config"],
        root,
        lock_check_environment(os.environ),
    )
    target = work / CONSTRAINTS_NAME
    runner(
        [
            uv,
            "export",
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--no-hashes",
            "--no-header",
            "--format",
            "requirements.txt",
            "--output-file",
            str(target),
        ],
        root,
    )
    if not target.is_file():
        raise ReleaseError("uv export did not write constraints.txt")
    pins = constraint_pins(target.read_text(encoding="utf-8"))
    if not pins:
        raise ReleaseError("constraints.txt pins no packages")
    for line in target.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith(("-e", "--editable", "-r", "-c", "file:")) or " @ " in stripped:
            raise ReleaseError(f"constraints.txt must contain only version pins: {line!r}")
    return target


def constraint_pins(text: str) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in text.splitlines():
        requirement = line.split("#", 1)[0].split(";", 1)[0].strip()
        if not requirement:
            continue
        name, separator, version = requirement.partition("==")
        if not separator:
            raise ReleaseError(f"constraints.txt line is not an exact pin: {line!r}")
        pins[re.sub(r"[-_.]+", "-", name.strip()).lower()] = version.strip()
    return pins


def inspect_wheel(wheel: Path, *, product_version: str, dist_version: str) -> None:
    """Check what the installers rely on: the product package and its console script.

    Also check that every troubleshooting card listed in knowledge/index.json is
    packaged: the knowledge base skips a missing card without any error.
    """

    if not _WHEEL_NAME.fullmatch(wheel.name):
        raise ReleaseError(f"unexpected wheel file name: {wheel.name}")
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        dist_infos = {
            PurePosixPath(name).parts[0]
            for name in names
            if PurePosixPath(name).parts and PurePosixPath(name).parts[0].endswith(".dist-info")
        }
        if len(dist_infos) != 1:
            raise ReleaseError(f"wheel must contain one .dist-info directory, found {sorted(dist_infos)}")
        dist_info = dist_infos.pop()
        if not dist_info.endswith(f"-{dist_version}.dist-info"):
            raise ReleaseError(f"wheel metadata {dist_info} does not match version {dist_version}")
        module, _, _ = CONSOLE_TARGET.partition(":")
        module_path = module.replace(".", "/") + ".py"
        for required in (f"{PRODUCT_PACKAGE}/__init__.py", module_path):
            if required not in names:
                raise ReleaseError(
                    f"wheel lacks {required}; the {CONSOLE_SCRIPT} command would not start"
                )
        init_source = archive.read(f"{PRODUCT_PACKAGE}/__init__.py").decode("utf-8")
        match = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', init_source, re.MULTILINE)
        if match is None or match.group(1) != product_version:
            raise ReleaseError("wheel cod_agent.__version__ differs from the source tree")
        parser = ConfigParser(interpolation=None)
        parser.optionxform = str  # type: ignore[assignment,method-assign]
        parser.read_string(archive.read(f"{dist_info}/entry_points.txt").decode("utf-8"))
        scripts = dict(parser.items("console_scripts")) if parser.has_section("console_scripts") else {}
        if scripts.get(CONSOLE_SCRIPT) != CONSOLE_TARGET:
            raise ReleaseError(f"wheel does not declare {CONSOLE_SCRIPT} = {CONSOLE_TARGET}")
        knowledge = f"{PRODUCT_PACKAGE}/knowledge"
        if f"{knowledge}/index.json" not in names:
            raise ReleaseError(f"wheel lacks {knowledge}/index.json")
        try:
            cards = json.loads(archive.read(f"{knowledge}/index.json").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ReleaseError(f"wheel {knowledge}/index.json is not valid JSON: {exc}") from exc
        if not isinstance(cards, list):
            raise ReleaseError(f"wheel {knowledge}/index.json must be a list of cards")
        for card in cards:
            path = card.get("path") if isinstance(card, dict) else None
            if isinstance(path, str) and f"{knowledge}/{path}" not in names:
                raise ReleaseError(f"wheel lacks {knowledge}/{path}, which index.json lists")


def validate_wheel_contract(wheel: Path, dist_version: str) -> None:
    """Run the repository's full wheel contract (scripts/check_release_artifacts.py)."""

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    # Importing the release checker must not leave __pycache__ inside the repository.
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        from scripts.check_release_artifacts import _validate_wheel
    except ImportError as exc:  # packaging is a dev dependency
        raise ReleaseError(
            "cannot import scripts/check_release_artifacts.py "
            f"({exc}); run this script with `uv run`, or pass --skip-wheel-contract"
        ) from exc
    finally:
        sys.dont_write_bytecode = previous
    try:
        _validate_wheel(wheel, dist_version)
    except ValueError as exc:
        raise ReleaseError(f"wheel contract check failed: {exc}") from exc


def check_platform_wheels(
    uv: str,
    wheel: Path,
    constraints: Path,
    work: Path,
    runner: Runner = _run,
) -> list[str]:
    """Resolve the release for every student platform using binary wheels only.

    Needs network access to the package index (UV_DEFAULT_INDEX is honoured).
    Returns one summary line per platform; raises if a platform cannot resolve
    from wheels or resolves a package that constraints.txt does not pin.
    """

    pins = constraint_pins(constraints.read_text(encoding="utf-8"))
    requirement = work / "platform-check.in"
    requirement.write_text(f"{wheel.stem.split('-')[0]} @ {wheel.resolve().as_uri()}\n", encoding="utf-8")
    lines: list[str] = []
    for platform, python in PLATFORM_TARGETS:
        output = work / f"resolved-{platform}-{python}.txt"
        runner(
            [
                uv,
                "pip",
                "compile",
                str(requirement),
                "--constraints",
                str(constraints),
                "--python-platform",
                platform,
                "--python-version",
                python,
                "--only-binary",
                ":all:",
                "--no-header",
                "--no-annotate",
                "--quiet",
                "--output-file",
                str(output),
            ],
            ROOT,
        )
        resolved: dict[str, str] = {}
        for line in output.read_text(encoding="utf-8").splitlines():
            text = line.split("#", 1)[0].split(";", 1)[0].strip()
            if not text or " @ " in text:
                continue
            name, _, version = text.partition("==")
            resolved[re.sub(r"[-_.]+", "-", name.strip()).lower()] = version.strip()
        unpinned = sorted(name for name in resolved if name not in pins)
        drifted = sorted(name for name, version in resolved.items() if name in pins and pins[name] != version)
        if unpinned or drifted:
            raise ReleaseError(
                f"{platform} / Python {python}: unpinned={unpinned} drifted={drifted}"
            )
        lines.append(f"{platform} / Python {python}: {len(resolved)} packages, wheels only")
    return lines


# --------------------------------------------------------------------------
# Installer rendering


def render_template(template: str, values: Mapping[str, str], *, name: str) -> str:
    used = set(PLACEHOLDER.findall(template))
    missing = sorted(REQUIRED_PLACEHOLDERS - used)
    if missing:
        raise ReleaseError(f"{name} template lacks placeholders {missing}")
    unknown = sorted(used - set(values))
    if unknown:
        raise ReleaseError(f"{name} template uses unknown placeholders {unknown}")
    for key in used:
        if not _SAFE_VALUE.fullmatch(values[key]):
            raise ReleaseError(f"value for {key} contains characters unsafe in an installer: {values[key]!r}")
    rendered = PLACEHOLDER.sub(lambda match: values[match.group(1)], template)
    if "@@" in rendered:
        raise ReleaseError(f"{name} still contains '@@' after rendering")
    return rendered


def _escape_message_block(text: str, begin_marker: str, end_marker: str, *, name: str,
                          forbidden: str = "") -> str:
    """Rewrite non-ASCII text between the markers as \\uXXXX escapes.

    The installer applies [regex]::Unescape to the messages at run time, which
    restores the text, so the published script can be pure ASCII.
    """

    begin = text.find(begin_marker)
    end = text.find(end_marker)
    if begin < 0 or end < begin or text.count(begin_marker) != 1 or text.count(end_marker) != 1:
        raise ReleaseError(f"{name} needs exactly one messages block")
    head, block, tail = text[:begin], text[begin:end], text[end:]
    for label, part in (("before", head), ("after", tail)):
        if not part.isascii():
            raise ReleaseError(f"{name} has non-ASCII text {label} the messages block")
    if "\\" in block:
        raise ReleaseError(
            f"{name} messages must not contain backslashes ([regex]::Unescape would change them)"
        )
    for character in forbidden:
        if character in block:
            raise ReleaseError(f"{name} messages must not contain {character!r}")

    def escape(character: str) -> str:
        if character.isascii():
            return character
        encoded = character.encode("utf-16-le")
        return "".join(
            f"\\u{int.from_bytes(encoded[index:index + 2], 'little'):04x}"
            for index in range(0, len(encoded), 2)
        )

    return head + "".join(escape(character) for character in block) + tail


def escape_powershell_messages(text: str) -> str:
    """Escape the messages block of install.ps1 (see _escape_message_block)."""

    return _escape_message_block(text, PS_MESSAGES_BEGIN, PS_MESSAGES_END, name="install.ps1")


def unescape_powershell_messages(text: str) -> str:
    """The inverse of the message escaping for \\uXXXX escapes (tests, review)."""

    raw = re.sub(
        r"\\u([0-9a-fA-F]{4})",
        lambda match: chr(int(match.group(1), 16)),
        text,
    )
    return raw.encode("utf-16", "surrogatepass").decode("utf-16")


def render_install_sh(template: str, values: Mapping[str, str]) -> str:
    rendered = render_template(template.replace("\r\n", "\n"), values, name="install.sh")
    if not rendered.startswith("#!/bin/sh\n"):
        raise ReleaseError("install.sh must start with #!/bin/sh")
    if "\r" in rendered:
        raise ReleaseError("install.sh must use LF line endings")
    return rendered


def render_install_ps1(template: str, values: Mapping[str, str]) -> str:
    rendered = render_template(template.replace("\r\n", "\n"), values, name="install.ps1")
    rendered = escape_powershell_messages(rendered)
    if not rendered.isascii():
        raise ReleaseError("rendered install.ps1 must be pure ASCII")
    return rendered


def render_install_cmd(template: str) -> str:
    """install.cmd: ASCII with escaped messages and CRLF line endings.

    cmd.exe reads a batch file in the console code page, and with LF-only
    lines it can miss a `goto` label; `%` and `!` would be expanded inside
    the `set "NAME=..."` message lines.
    """

    text = template.replace("\r\n", "\n")
    if "@@" in text:
        raise ReleaseError("install.cmd must not contain '@@' placeholders")
    if not text.startswith("@echo off\n"):
        raise ReleaseError("install.cmd must start with @echo off")
    rendered = _escape_message_block(
        text, CMD_MESSAGES_BEGIN, CMD_MESSAGES_END, name="install.cmd", forbidden="%!"
    )
    if not rendered.isascii():
        raise ReleaseError("rendered install.cmd must be pure ASCII")
    return rendered.replace("\n", "\r\n")


def render_readme(template: str, *, version: str, docs_notice: str | None) -> str:
    """README.txt for the bundle: CRLF lines, so every Windows editor shows it."""

    text = template.replace("\r\n", "\n")
    for marker in ("@@VERSION@@", "@@DOCS_NOTICE@@"):
        if text.count(marker) != 1:
            raise ReleaseError(f"README.txt template must contain {marker} once")
    text = text.replace("@@VERSION@@", version)
    if docs_notice is None:
        # The docs section describes course-docs/, which this bundle does not have.
        head, _, _ = text.partition("\n课程文档索引\n")
        text = head.rstrip("\n") + "\n"
    else:
        text = text.replace("@@DOCS_NOTICE@@", docs_notice)
    if "@@" in text:
        raise ReleaseError("README.txt still contains '@@' after rendering")
    return text.replace("\n", "\r\n")


def check_shell_syntax(script: Path) -> list[str]:
    """Run `sh -n` (and dash/bash when present); return the shells that passed.

    Skipped on Windows, where `bash` on PATH is often the WSL launcher in
    System32, which cannot reliably read Windows paths.
    """

    passed: list[str] = []
    if os.name == "nt":
        return passed
    for shell in ("sh", "dash", "bash"):
        executable = shutil.which(shell)
        if executable is None:
            continue
        completed = subprocess.run(
            [executable, "-n", str(script)], capture_output=True, text=True, check=False
        )
        if completed.returncode != 0:
            raise ReleaseError(f"{shell} -n rejects install.sh: {completed.stderr.strip()}")
        passed.append(shell)
    return passed


# --------------------------------------------------------------------------
# Course docs index


@dataclass(frozen=True)
class BundleDocs:
    """The raw search index for course-docs/ and its source.json record."""

    body: bytes
    source: dict[str, Any]


def _docs_module() -> Any:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # no __pycache__ inside the repository
    try:
        from cod_agent import docs_index
    finally:
        sys.dont_write_bytecode = previous
    return docs_index


def fetch_docs(timeout: float = 60.0) -> BundleDocs:
    """Download the course site's search index (honours HTTPS_PROXY)."""

    docs_index = _docs_module()
    try:
        fetched = docs_index.fetch_search_index(timeout=timeout)
    except RuntimeError as exc:
        raise ReleaseError(
            f"cannot download the course docs index: {exc}; pass --docs-index FILE or --no-docs"
        ) from exc
    return BundleDocs(fetched.body, fetched.source_record())


def load_docs_file(path: Path) -> BundleDocs:
    """A saved copy of the search index; its modification time stands for the download time."""

    docs_index = _docs_module()
    try:
        body = path.read_bytes()
    except OSError as exc:
        raise ReleaseError(f"cannot read --docs-index {path}: {exc}") from exc
    if len(body) > docs_index.MAX_INDEX_BYTES:
        raise ReleaseError(f"--docs-index {path} is larger than {docs_index.MAX_INDEX_BYTES} bytes")
    try:
        index = docs_index.build_index(json.loads(body.decode("utf-8-sig")))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ReleaseError(f"--docs-index {path} is not a MkDocs search index: {exc}") from exc
    fetched_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    fetched = docs_index.FetchedIndex(
        body=body,
        fetched_at=fetched_at.isoformat(timespec="seconds"),
        source_url=docs_index.DEFAULT_URL,
        etag=None,
        last_modified=None,
        pages=len(index["pages"]),
        sections=sum(len(page["sections"]) for page in index["pages"]),
    )
    return BundleDocs(body, fetched.source_record())


# --------------------------------------------------------------------------
# Output


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare_output_dir(path: Path) -> Path:
    target = path.expanduser().resolve()
    root = ROOT.resolve()
    if target == root or root in target.parents:
        raise ReleaseError("--out must be outside the repository")
    if target.exists():
        if not target.is_dir():
            raise ReleaseError(f"--out exists and is not a directory: {target}")
        if any(target.iterdir()):
            raise ReleaseError(f"--out must be a new or empty directory: {target}")
    target.mkdir(parents=True, exist_ok=True)
    return target


def bundle_name(product_version: str) -> str:
    return f"{PRODUCT_NAME}-{product_version}"


def _bundle_files(bundle: Path) -> list[Path]:
    return sorted((path for path in bundle.rglob("*") if path.is_file()),
                  key=lambda path: path.relative_to(bundle).as_posix())


def write_bundle(
    bundle: Path,
    *,
    wheel: Path,
    constraints: Path,
    sh_template: str,
    ps1_template: str,
    cmd_template: str,
    readme_template: str,
    student_guide: str,
    docs: BundleDocs | None,
    product_version: str,
    dist_name: str,
    dist_version: str,
    git: GitState,
    build_info: Mapping[str, str],
    created_at: datetime,
) -> dict[str, Any]:
    """Fill the bundle folder: artifacts, rendered installers, docs, release.json + SHA256SUMS."""

    bundle.mkdir()
    wheel_target = bundle / wheel.name
    constraints_target = bundle / CONSTRAINTS_NAME
    shutil.copyfile(wheel, wheel_target)
    shutil.copyfile(constraints, constraints_target)
    wheel_sha256 = sha256_file(wheel_target)
    constraints_sha256 = sha256_file(constraints_target)
    values = {
        "VERSION": product_version,
        "AGENT_LIBOS_VERSION": dist_version,
        "TOOL_NAME": dist_name,
        "WHEEL_NAME": wheel.name,
        "WHEEL_SHA256": wheel_sha256,
        "CONSTRAINTS_SHA256": constraints_sha256,
        "DOCS_DIR": DOCS_DIR,
        "PYTHON": DEFAULT_PYTHON,
        "PYTHON_WINDOWS_ARM64": WINDOWS_ARM64_PYTHON,
        "DEFAULT_INDEX": DEFAULT_INDEX,
        "PYTHON_MIRROR": PYTHON_INSTALL_MIRROR,
        "UV_MIN_VERSION": UV_MIN_VERSION,
    }
    (bundle / "install.sh").write_bytes(render_install_sh(sh_template, values).encode("utf-8"))
    (bundle / "install.sh").chmod(0o755)
    (bundle / "install.ps1").write_bytes(render_install_ps1(ps1_template, values).encode("ascii"))
    (bundle / "install.cmd").write_bytes(render_install_cmd(cmd_template).encode("ascii"))
    notice = docs.source.get("notice") if docs is not None else None
    readme = render_readme(readme_template, version=product_version, docs_notice=notice)
    # A byte order mark lets older Notepad versions detect UTF-8.
    (bundle / README_NAME).write_bytes(b"\xef\xbb\xbf" + readme.encode("utf-8"))
    (bundle / STUDENT_GUIDE_NAME).write_bytes(student_guide.replace("\r\n", "\n").encode("utf-8"))
    docs_record: dict[str, Any] | None = None
    if docs is not None:
        if docs.source.get("sha256") != hashlib.sha256(docs.body).hexdigest():
            raise ReleaseError("the docs index does not match its source record")
        docs_dir = bundle / DOCS_DIR
        docs_dir.mkdir()
        (docs_dir / DOCS_INDEX_NAME).write_bytes(docs.body)
        (docs_dir / DOCS_SOURCE_NAME).write_bytes(
            (json.dumps(docs.source, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        )
        docs_record = {key: docs.source.get(key) for key in
                       ("source_url", "fetched_at", "etag", "last_modified", "bytes", "sha256", "pages", "sections")}

    roles = {
        wheel.name: "wheel",
        CONSTRAINTS_NAME: "constraints",
        "install.sh": "installer-posix",
        "install.ps1": "installer-windows",
        "install.cmd": "installer-windows-entry",
        README_NAME: "readme",
        STUDENT_GUIDE_NAME: "student-guide",
        f"{DOCS_DIR}/{DOCS_INDEX_NAME}": "course-docs-index",
        f"{DOCS_DIR}/{DOCS_SOURCE_NAME}": "course-docs-source",
    }
    files = []
    for path in _bundle_files(bundle):
        name = path.relative_to(bundle).as_posix()
        files.append({"name": name, "role": roles[name], "size": path.stat().st_size, "sha256": sha256_file(path)})
    manifest: dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "product": PRODUCT_NAME,
        "version": product_version,
        "agent_libos_version": dist_version,
        "created_at": created_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit": git.commit,
        "git_dirty": git.dirty,
        "bundle": bundle.name,
        "wheel": wheel.name,
        "wheel_sha256": wheel_sha256,
        "constraints_sha256": constraints_sha256,
        "constraints_pins": len(constraint_pins(constraints_target.read_text(encoding="utf-8"))),
        "course_docs": docs_record,
        "install": {
            "tool_name": dist_name,
            "console_script": CONSOLE_SCRIPT,
            "python": DEFAULT_PYTHON,
            "python_windows_arm64": WINDOWS_ARM64_PYTHON,
            "default_index": DEFAULT_INDEX,
            "python_install_mirror": PYTHON_INSTALL_MIRROR,
            "uv_min_version": UV_MIN_VERSION,
            "extras": [],
        },
        "build": dict(build_info),
        "files": files,
    }
    (bundle / MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    checksum_lines = [
        f"{sha256_file(path)}  {path.relative_to(bundle).as_posix()}"
        for path in _bundle_files(bundle)
        if path.relative_to(bundle).as_posix() != CHECKSUMS_NAME
    ]
    (bundle / CHECKSUMS_NAME).write_text("\n".join(checksum_lines) + "\n", encoding="ascii")
    return manifest


def write_zip(bundle: Path, target: Path, *, created_at: datetime) -> Path:
    """Zip ``bundle`` with its folder name as the only top-level entry.

    Entry names are ASCII (Windows Explorer may show UTF-8 names wrongly),
    install.sh keeps its executable bit, and timestamps are the build time.
    """

    stamp = created_at.astimezone(timezone.utc).timetuple()[:6]
    entries: list[tuple[str, Path | None]] = [(bundle.name + "/", None)]
    for path in sorted(bundle.rglob("*"), key=lambda item: item.relative_to(bundle).as_posix()):
        name = f"{bundle.name}/{path.relative_to(bundle).as_posix()}"
        entries.append((name + "/", None) if path.is_dir() else (name, path))
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, path in entries:
            if not name.isascii():
                raise ReleaseError(f"bundle file names must be ASCII: {name!r}")
            info = zipfile.ZipInfo(name, date_time=stamp)  # type: ignore[arg-type]
            info.create_system = 3  # Unix: unzip and Archive Utility apply the mode bits
            if path is None:
                info.external_attr = (0o40755 << 16) | 0x10
                archive.writestr(info, b"")
                continue
            mode = 0o755 if path.name == "install.sh" else 0o644
            info.external_attr = (0o100000 | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())
    return target


# --------------------------------------------------------------------------
# CLI


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the COD-Agent installation bundle (zip) for the course files.",
    )
    parser.add_argument("--out", required=True, type=Path, help="new or empty output directory")
    parser.add_argument("--uv", help="uv executable (default: $UV or uv on PATH)")
    docs = parser.add_mutually_exclusive_group()
    docs.add_argument(
        "--docs-index",
        type=Path,
        metavar="FILE",
        help="use this saved search_index.json instead of downloading it from the course site",
    )
    docs.add_argument(
        "--no-docs",
        action="store_true",
        help="leave the course docs index out (students then run `cod-agent docs update`)",
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="build even if git reports uncommitted or untracked files (recorded in release.json)",
    )
    parser.add_argument(
        "--skip-wheel-contract",
        action="store_true",
        help="skip scripts/check_release_artifacts.py's wheel checks (local experiments only)",
    )
    parser.add_argument(
        "--check-platforms",
        action="store_true",
        help="also resolve every student platform with binary wheels only (needs the package index)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        product_version, dist_name, dist_version = read_versions(ROOT)
        git = git_state(ROOT)
        if git.dirty is not False and not args.allow_dirty:
            reason = "is not a git checkout" if git.dirty is None else "has uncommitted or untracked files"
            raise ReleaseError(
                f"the source tree {reason}; commit first, or pass --allow-dirty for a test build"
            )
        uv = find_uv(args.uv)
        try:
            templates = {
                "sh_template": SH_TEMPLATE.read_text(encoding="utf-8"),
                "ps1_template": PS1_TEMPLATE.read_text(encoding="utf-8"),
                "cmd_template": CMD_TEMPLATE.read_text(encoding="utf-8"),
                "readme_template": README_TEMPLATE.read_text(encoding="utf-8"),
                "student_guide": STUDENT_GUIDE.read_text(encoding="utf-8"),
            }
        except OSError as exc:
            raise ReleaseError(f"cannot read a bundle template: {exc}") from exc
        out = prepare_output_dir(args.out)
        print(f"checking knowledge cards: {check_knowledge(ROOT)}")
        docs: BundleDocs | None = None
        if args.docs_index is not None:
            docs = load_docs_file(args.docs_index)
        elif not args.no_docs:
            print("downloading the course docs index ...")
            docs = fetch_docs()
        if docs is not None:
            print(f"  course docs: {docs.source['pages']} pages, {docs.source['sections']} sections, "
                  f"{docs.source['bytes']} bytes ({docs.source['fetched_at']})")
        with tempfile.TemporaryDirectory(prefix="cod-agent-release-") as scratch:
            work = Path(scratch)
            print(f"building {dist_name} {dist_version} wheel with {PRODUCT_NAME} {product_version} ...")
            wheel = build_wheel(uv, ROOT, work)
            inspect_wheel(wheel, product_version=product_version, dist_version=dist_version)
            if not args.skip_wheel_contract:
                validate_wheel_contract(wheel, dist_version)
            print("exporting constraints from uv.lock ...")
            constraints = export_constraints(uv, ROOT, work)
            if args.check_platforms:
                for line in check_platform_wheels(uv, wheel, constraints, work):
                    print(f"  {line}")
            build_info = {
                "uv": _run([uv, "--version"], ROOT).strip(),
                "python": ".".join(str(part) for part in sys.version_info[:3]),
                "wheel_contract": "skipped" if args.skip_wheel_contract else "passed",
                "platform_check": "passed" if args.check_platforms else "not run",
            }
            created_at = datetime.now(timezone.utc)
            bundle = out / bundle_name(product_version)
            manifest = write_bundle(
                bundle,
                wheel=wheel,
                constraints=constraints,
                **templates,
                docs=docs,
                product_version=product_version,
                dist_name=dist_name,
                dist_version=dist_version,
                git=git,
                build_info=build_info,
                created_at=created_at,
            )
        shells = check_shell_syntax(bundle / "install.sh")
        archive = write_zip(bundle, out / f"{bundle.name}.zip", created_at=created_at)
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{PRODUCT_NAME} {product_version} bundle written to {bundle}")
    for entry in manifest["files"]:
        print(f"  {entry['sha256']}  {entry['name']} ({entry['size']} bytes)")
    print(f"  install.sh syntax checked with: {', '.join(shells) or 'nothing (no POSIX shell, or Windows)'}")
    if docs is None:
        print("  no course docs index: students run `cod-agent docs update` after installing")
    if git.dirty:
        print("  warning: built from a dirty tree (git_dirty=true in release.json)")
    print(f"Upload {archive} ({archive.stat().st_size} bytes) to the course files.")
    print(f"  SHA-256: {sha256_file(archive)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
