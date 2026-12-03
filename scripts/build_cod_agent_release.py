"""Build a COD-Agent release directory for the course download site.

Run it from a clean checkout of the repository (no network upload happens)::

    uv run python scripts/build_cod_agent_release.py \\
        --base-url https://lab.cs.tsinghua.edu.cn/cod-agent/releases/2026.12.0 \\
        --out /tmp/cod-agent-2026.12.0

``--base-url`` is the exact URL of the folder where the TA will host the
output files.  The script builds the wheel with ``uv build --wheel`` into a
temporary directory, exports ``constraints.txt`` from ``uv.lock`` (``uv export
--frozen --no-dev --no-emit-project --no-hashes``, no extras), renders
``install/install.sh`` and ``install/install.ps1`` with the URL, file names,
versions and SHA-256 digests baked in, and writes ``release.json`` plus
``SHA256SUMS``.  Nothing is written inside the repository; ``--out`` must be a
new or empty directory.  Upload is left to the TA (see
docs/cod-agent/ta-guide.md).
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
from urllib.parse import urlsplit
import zipfile

ROOT = Path(__file__).resolve().parents[1]
INSTALL_DIR = ROOT / "install"
SH_TEMPLATE = INSTALL_DIR / "install.sh"
PS1_TEMPLATE = INSTALL_DIR / "install.ps1"

PRODUCT_NAME = "COD-Agent"
PRODUCT_PACKAGE = "cod_agent"
CONSOLE_SCRIPT = "cod-agent"
CONSOLE_TARGET = "cod_agent.cli:main"
CONSTRAINTS_NAME = "constraints.txt"
MANIFEST_NAME = "release.json"
CHECKSUMS_NAME = "SHA256SUMS"
MANIFEST_SCHEMA = "cod-agent-release/1"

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
        "BASE_URL",
        "WHEEL_NAME",
        "WHEEL_SHA256",
        "CONSTRAINTS_SHA256",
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
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\Z")
_URL_PATH = re.compile(r"[A-Za-z0-9._~/%+-]*\Z")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})

PS_MESSAGES_BEGIN = "# BEGIN COD-AGENT MESSAGES"
PS_MESSAGES_END = "# END COD-AGENT MESSAGES"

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


def normalize_base_url(value: str) -> str:
    """Return the release folder URL without a trailing slash, or raise."""

    text = value.strip()
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if scheme not in {"https", "http"}:
        raise ReleaseError("--base-url must start with https://")
    if scheme == "http" and host not in _LOOPBACK_HOSTS:
        raise ReleaseError("--base-url must use https:// (http:// is only for 127.0.0.1 tests)")
    if parts.username is not None or parts.password is not None:
        raise ReleaseError("--base-url must not contain credentials")
    if parts.query or parts.fragment or "?" in text or "#" in text:
        raise ReleaseError("--base-url must not contain a query or fragment")
    if not _HOST.fullmatch(host):
        raise ReleaseError(f"--base-url host is not a plain DNS name or IPv4 address: {host!r}")
    try:
        port = parts.port
    except ValueError as exc:
        raise ReleaseError("--base-url has an invalid port") from exc
    path = parts.path.rstrip("/")
    if not _URL_PATH.fullmatch(path) or any(
        segment in {".", ".."} for segment in path.split("/")
    ):
        raise ReleaseError(f"--base-url path contains unsupported characters: {path!r}")
    netloc = host if port is None else f"{host}:{port}"
    return f"{scheme}://{netloc}{path}"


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


def escape_powershell_messages(text: str) -> str:
    """Rewrite non-ASCII text in the messages block as \\uXXXX escapes.

    The template applies [regex]::Unescape to every message at run time, which
    restores the text, so the published script can be pure ASCII.
    """

    begin = text.find(PS_MESSAGES_BEGIN)
    end = text.find(PS_MESSAGES_END)
    if begin < 0 or end < begin or text.count(PS_MESSAGES_BEGIN) != 1 or text.count(PS_MESSAGES_END) != 1:
        raise ReleaseError("install.ps1 needs exactly one messages block")
    head, block, tail = text[:begin], text[begin:end], text[end:]
    for label, part in (("before", head), ("after", tail)):
        if not part.isascii():
            raise ReleaseError(f"install.ps1 has non-ASCII text {label} the messages block")
    if "\\" in block:
        raise ReleaseError(
            "install.ps1 messages must not contain backslashes ([regex]::Unescape would change them)"
        )

    def escape(character: str) -> str:
        if character.isascii():
            return character
        encoded = character.encode("utf-16-le")
        return "".join(
            f"\\u{int.from_bytes(encoded[index:index + 2], 'little'):04x}"
            for index in range(0, len(encoded), 2)
        )

    return head + "".join(escape(character) for character in block) + tail


def unescape_powershell_messages(text: str) -> str:
    """The inverse of escape_powershell_messages for \\uXXXX escapes (tests, review)."""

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


def write_release(
    out: Path,
    *,
    wheel: Path,
    constraints: Path,
    sh_template: str,
    ps1_template: str,
    product_version: str,
    dist_name: str,
    dist_version: str,
    base_url: str,
    git: GitState,
    build_info: Mapping[str, str],
    created_at: datetime,
) -> dict[str, Any]:
    """Copy artifacts, render the installers and write release.json + SHA256SUMS."""

    wheel_target = out / wheel.name
    constraints_target = out / CONSTRAINTS_NAME
    shutil.copyfile(wheel, wheel_target)
    shutil.copyfile(constraints, constraints_target)
    wheel_sha256 = sha256_file(wheel_target)
    constraints_sha256 = sha256_file(constraints_target)
    values = {
        "VERSION": product_version,
        "AGENT_LIBOS_VERSION": dist_version,
        "TOOL_NAME": dist_name,
        "BASE_URL": base_url,
        "WHEEL_NAME": wheel.name,
        "WHEEL_SHA256": wheel_sha256,
        "CONSTRAINTS_SHA256": constraints_sha256,
        "PYTHON": DEFAULT_PYTHON,
        "PYTHON_WINDOWS_ARM64": WINDOWS_ARM64_PYTHON,
        "DEFAULT_INDEX": DEFAULT_INDEX,
        "PYTHON_MIRROR": PYTHON_INSTALL_MIRROR,
        "UV_MIN_VERSION": UV_MIN_VERSION,
    }
    (out / "install.sh").write_bytes(render_install_sh(sh_template, values).encode("utf-8"))
    (out / "install.sh").chmod(0o755)
    (out / "install.ps1").write_bytes(render_install_ps1(ps1_template, values).encode("ascii"))

    files = []
    for name, role in (
        (wheel.name, "wheel"),
        (CONSTRAINTS_NAME, "constraints"),
        ("install.sh", "installer-posix"),
        ("install.ps1", "installer-windows"),
    ):
        path = out / name
        files.append({"name": name, "role": role, "size": path.stat().st_size, "sha256": sha256_file(path)})
    manifest: dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "product": PRODUCT_NAME,
        "version": product_version,
        "agent_libos_version": dist_version,
        "created_at": created_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit": git.commit,
        "git_dirty": git.dirty,
        "base_url": base_url,
        "wheel": wheel.name,
        "wheel_sha256": wheel_sha256,
        "constraints_sha256": constraints_sha256,
        "constraints_pins": len(constraint_pins(constraints_target.read_text(encoding="utf-8"))),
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
    (out / MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    checksum_lines = [
        f"{sha256_file(path)}  {path.name}"
        for path in sorted(out.iterdir(), key=lambda item: item.name)
        if path.is_file() and path.name != CHECKSUMS_NAME
    ]
    (out / CHECKSUMS_NAME).write_text("\n".join(checksum_lines) + "\n", encoding="ascii")
    return manifest


# --------------------------------------------------------------------------
# CLI


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the COD-Agent wheel, constraints and installers for the course site.",
    )
    parser.add_argument(
        "--base-url",
        required=True,
        help="https URL of the folder that will host the release files (no trailing slash needed)",
    )
    parser.add_argument("--out", required=True, type=Path, help="new or empty output directory")
    parser.add_argument("--uv", help="uv executable (default: $UV or uv on PATH)")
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
        base_url = normalize_base_url(args.base_url)
        product_version, dist_name, dist_version = read_versions(ROOT)
        if product_version not in base_url:
            print(
                f"warning: --base-url does not contain the release version {product_version}; "
                "browsers and proxies may cache files at a fixed URL",
                file=sys.stderr,
            )
        git = git_state(ROOT)
        if git.dirty is not False and not args.allow_dirty:
            reason = "is not a git checkout" if git.dirty is None else "has uncommitted or untracked files"
            raise ReleaseError(
                f"the source tree {reason}; commit first, or pass --allow-dirty for a test build"
            )
        uv = find_uv(args.uv)
        out = prepare_output_dir(args.out)
        sh_template = SH_TEMPLATE.read_text(encoding="utf-8")
        ps1_template = PS1_TEMPLATE.read_text(encoding="utf-8")
        print(f"checking knowledge cards: {check_knowledge(ROOT)}")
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
            manifest = write_release(
                out,
                wheel=wheel,
                constraints=constraints,
                sh_template=sh_template,
                ps1_template=ps1_template,
                product_version=product_version,
                dist_name=dist_name,
                dist_version=dist_version,
                base_url=base_url,
                git=git,
                build_info=build_info,
                created_at=datetime.now(timezone.utc),
            )
        shells = check_shell_syntax(out / "install.sh")
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{PRODUCT_NAME} {product_version} release written to {out}")
    for entry in manifest["files"]:
        print(f"  {entry['sha256']}  {entry['name']} ({entry['size']} bytes)")
    print(f"  install.sh syntax checked with: {', '.join(shells) or 'nothing (no POSIX shell, or Windows)'}")
    if git.dirty:
        print("  warning: built from a dirty tree (git_dirty=true in release.json)")
    print("Upload every file in that folder to", base_url + "/")
    print("Student commands (after copying the installers to the stable URL, see the TA guide):")
    print(f"  curl -fsSL {base_url}/install.sh | sh")
    print(f'  powershell -ExecutionPolicy ByPass -c "irm {base_url}/install.ps1 | iex"')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
