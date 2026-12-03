"""HDL lint and simulation tools: ``hdl_lint`` and ``hdl_simulate``.

Commands run only through ``ctx.runtime.shell.run`` under the per-turn Task
Authority Manifest, and workspace I/O only through ``ctx.runtime.filesystem``.
``shell_grants`` returns the exact Host-issued authority these tools need:

* every output-naming flag is pinned inside an argv prefix (Icarus writes only
  ``.cod-agent/work/build/sim.vvp``; Verilator only ``.cod-agent/work/build/verilator``);
* a deny rule with a token-shape pattern accompanies each prefix, so a second
  ``-o``, ``--exe foo.cpp``, ``-CFLAGS`` or a plusarg carrying a path is refused
  even when the prefix matches;
* the working directory is pinned: ``vvp`` and the Verilator binary run only in
  ``.cod-agent/work/run`` (their relative outputs land there).

The simulators themselves are not sandboxed by the operating system.  Before
anything runs, every compiled file and every file the compiler could pull in
from ``.cod-agent/`` is screened for code-execution constructs (``$system``,
DPI, Verilator ``$c``); files the model wrote are further limited to literal
file names that read inside the workspace and write inside ``.cod-agent/work``.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_libos.models.exceptions import CapabilityDenied, ResourceLimitExceeded
from agent_libos.tools.base import SyncAgentTool, ToolContext, ToolPolicy
from cod_agent.analysis import toolchain as tc
from cod_agent.paths import BUILD_DIR, PRODUCT_DIR, RUN_DIR, SCRATCH_DIR
from cod_agent.tools.vcd import VCD_READ_MAX_BYTES

PresetName = Literal["ex0", "lab2", "lab3", "lab4", "cpu", "lab5", "lab6", "ex2"]

MAX_FILES = 200
MAX_INCLUDE_DIRS = 64
MAX_SCREENED_FILES = 600
MAX_SOURCE_BYTES = 1_048_576
MAX_TOTAL_BYTES = 32 * 1_048_576
MAX_PLUSARGS = 16
MAX_PATH_CHARS = 400
LINT_TIMEOUT_S = 120.0
COMPILE_TIMEOUT_S = 120.0
BUILD_TIMEOUT_S = 280.0
RUN_TIMEOUT_DEFAULT_S = 60
RUN_TIMEOUT_MAX_S = 300
LOG_READ_BYTES = 1_048_576
DEFAULT_STOP_NS = 1_000_000
MAX_STOP_NS = 10_000_000_000
LOG_PATH = f"{RUN_DIR}/{tc.VVP_LOG}"
STATUS_PATH = f"{RUN_DIR}/{tc.STATUS_FILE}"
WAVE_PATH = f"{RUN_DIR}/{tc.WAVE_FILE}"
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_SCOPE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}(?:\[\d{1,6}\])?(?:\.[A-Za-z_][A-Za-z0-9_]{0,127}(?:\[\d{1,6}\])?){0,31}\Z")
_FORBIDDEN_PATH_CHARS = set("\"'`$;|&<>*?")
_HEADER_SUFFIXES = (".vh", ".svh")

_TAGS = ["cod-agent", "course", "hdl"]
_POLICY_LINT = ToolPolicy(
    side_effects=True, idempotent=True,
    declared_permissions={"filesystem.read", "filesystem.write", "shell.execute"},
    timeout_s=LINT_TIMEOUT_S + 60,
)
_POLICY_SIM = ToolPolicy(
    side_effects=True, idempotent=False,
    declared_permissions={"filesystem.read", "filesystem.write", "filesystem.delete", "shell.execute"},
    timeout_s=BUILD_TIMEOUT_S + 2 * RUN_TIMEOUT_MAX_S + 120,
)


# ---------------------------------------------------------------------------
# Host-issued shell authority
# ---------------------------------------------------------------------------


def _allow(rule_id: str, prefix: tuple[str, ...], *, cwd: str, timeout_max: float, risk: str = "low",
           description: str = "") -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "operation": "shell.run",
        "effect": "allow",
        "risk": risk,
        "conditions": {"argv": list(prefix), "match": "prefix", "cwd": cwd, "timeout_max_s": timeout_max},
        "description": description,
    }


def _deny_shape(rule_id: str, prefix: tuple[str, ...], shape: str, description: str) -> dict[str, Any]:
    # Scoped by the same prefix: on a resource shared with other rules (env_check's
    # "vvp -V"), this deny must not fire for commands it does not govern.
    return {
        "rule_id": rule_id,
        "operation": "shell.run",
        "effect": "deny",
        "risk": "high",
        "conditions": {"argv": list(prefix), "match": "prefix", "regex_token": shape},
        "description": description,
    }


def verilator_binary_resource(windows: bool | None = None) -> str:
    """``shell:`` resource of the built Verilator binary as the shell primitive names it."""

    return "shell:" + tc.verilator_binary_from_run(windows).replace("\\", "/").casefold()


def shell_authority(windows: bool | None = None) -> list[tuple[str, list[dict[str, Any]]]]:
    """``(resource, authority_rules)`` pairs for hdl_lint and hdl_simulate."""

    binary = tc.verilator_binary_from_run(windows)
    return [
        ("shell:iverilog", [
            _allow("cod.hdl.iverilog.lint", tc.ICARUS_LINT_PREFIX, cwd=".", timeout_max=LINT_TIMEOUT_S,
                   risk="harmless", description="iverilog syntax/elaboration check without output"),
            _deny_shape("cod.hdl.iverilog.lint.shape", tc.ICARUS_LINT_PREFIX, tc.ICARUS_LINT_SHAPE,
                        "only -s<top>, -I./<dir> and workspace HDL files may follow the lint prefix"),
            _allow("cod.hdl.iverilog.compile", tc.ICARUS_COMPILE_PREFIX, cwd=".", timeout_max=COMPILE_TIMEOUT_S,
                   description=f"compile to {tc.ICARUS_VVP} only"),
            _deny_shape("cod.hdl.iverilog.compile.shape", tc.ICARUS_COMPILE_PREFIX, tc.ICARUS_COMPILE_SHAPE,
                        "only -s<top>, -I./<dir> and workspace HDL files may follow the compile prefix"),
        ]),
        ("shell:vvp", [
            _allow("cod.hdl.vvp.run", tc.VVP_RUN_PREFIX, cwd=RUN_DIR, timeout_max=RUN_TIMEOUT_MAX_S,
                   description=f"run {tc.ICARUS_VVP} in {RUN_DIR}, log to {LOG_PATH}"),
            _deny_shape("cod.hdl.vvp.run.shape", tc.VVP_RUN_PREFIX, tc.VVP_RUN_SHAPE,
                        "only +name[=value] plusargs without paths may follow the vvp prefix"),
            _allow("cod.hdl.vvp.run_compat", tc.VVP_RUN_COMPAT_PREFIX, cwd=RUN_DIR, timeout_max=RUN_TIMEOUT_MAX_S,
                   description=f"run {tc.ICARUS_VVP} in {RUN_DIR} with vvp 12 or older (no -q)"),
            _deny_shape("cod.hdl.vvp.run_compat.shape", tc.VVP_RUN_COMPAT_PREFIX, tc.VVP_RUN_COMPAT_SHAPE,
                        "only +name[=value] plusargs without paths may follow the vvp prefix"),
        ]),
        ("shell:verilator", [
            _allow("cod.hdl.verilator.lint", tc.VERILATOR_LINT_PREFIX, cwd=".", timeout_max=LINT_TIMEOUT_S,
                   risk="harmless", description="verilator lint without output"),
            _deny_shape("cod.hdl.verilator.lint.shape", tc.VERILATOR_LINT_PREFIX, tc.VERILATOR_LINT_SHAPE,
                        "only --top-module <name>, -I./<dir> and workspace HDL files may follow the lint prefix"),
            _allow("cod.hdl.verilator.build", tc.VERILATOR_BUILD_PREFIX, cwd=".", timeout_max=BUILD_TIMEOUT_S,
                   description=f"build the simulation binary in {tc.VERILATOR_MDIR} only"),
            _deny_shape("cod.hdl.verilator.build.shape", tc.VERILATOR_BUILD_PREFIX, tc.VERILATOR_BUILD_SHAPE,
                        f"only {tc.VERILATOR_TRACE_FILE}, -I./<dir> and workspace HDL files may follow the build "
                        "prefix"),
        ]),
        (verilator_binary_resource(windows), [
            _allow("cod.hdl.verilator.run", (binary,), cwd=RUN_DIR, timeout_max=RUN_TIMEOUT_MAX_S,
                   description=f"run the Verilator binary in {RUN_DIR}"),
            _deny_shape("cod.hdl.verilator.run.shape", (binary,), tc.verilator_run_shape(windows),
                        "only +name[=value] plusargs without paths may follow the binary"),
        ]),
    ]


def shell_grants(resources: Any) -> list[dict[str, Any]]:
    """Host-issued, non-delegable shell capabilities for hdl_lint and hdl_simulate."""

    return [
        resources.grant(resource, "execute", constraints={"authority_rules": rules})
        for resource, rules in shell_authority()
    ]


# ---------------------------------------------------------------------------
# Workspace access through runtime primitives
# ---------------------------------------------------------------------------


class _InputProblem(Exception):
    pass


class Workspace:
    """``FileView`` plus writes, backed by ``ctx.runtime.filesystem`` under ``ctx.pid``."""

    def __init__(self, ctx: ToolContext) -> None:
        runtime = ctx.runtime
        if runtime is None:
            raise RuntimeError("course tools need a runtime")
        self.fs = runtime.filesystem
        self.shell = runtime.shell
        self.pid = ctx.pid
        self._listings: dict[str, list[tuple[str, str]] | None] = {}

    def list_dir(self, rel: str) -> list[tuple[str, str]] | None:
        key = rel or "."
        if key not in self._listings:
            try:
                result = self.fs.read_directory(self.pid, key, limit=1024, cwd=".")
            except Exception:  # noqa: BLE001 - missing, not a directory or not permitted
                self._listings[key] = None
            else:
                self._listings[key] = [
                    (entry.name, entry.kind if entry.kind in {"file", "directory"} else "other")
                    for entry in result.entries
                ]
        return self._listings[key]

    def entry(self, rel: str) -> Any | None:
        parent, _, name = rel.rpartition("/")
        try:
            result = self.fs.read_directory(self.pid, parent or ".", limit=1024, cwd=".")
        except Exception:  # noqa: BLE001
            return None
        return next((item for item in result.entries if item.name == name), None)

    def read_bytes(self, rel: str, max_bytes: int) -> tuple[bytes, bool] | None:
        try:
            result = self.fs.read_bytes(self.pid, rel, max_bytes=max_bytes, cwd=".")
        except Exception:  # noqa: BLE001
            return None
        return bytes(result.content), bool(result.truncated)

    def read_text(self, rel: str, max_bytes: int = 262_144) -> str | None:
        data = self.read_bytes(rel, max_bytes)
        return None if data is None else tc.decode_text(data[0])

    def write_text(self, rel: str, text: str) -> str:
        self._listings.clear()
        self.fs.write_text(self.pid, rel, text, cwd=".")
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def ensure_dir(self, rel: str) -> None:
        if not self.is_dir(rel):
            self.write_text(f"{rel}/.keep", "")

    def delete_tree(self, rel: str) -> None:
        self._listings.clear()
        self.fs.delete_directory(self.pid, rel, recursive=True, missing_ok=True, cwd=".")

    def delete_file(self, rel: str) -> None:
        self._listings.clear()
        self.fs.delete_file(self.pid, rel, missing_ok=True, cwd=".")

    def exists(self, rel: str) -> bool:
        parent, _, name = rel.rpartition("/")
        return any(item[0] == name for item in self.list_dir(parent or ".") or [])

    def is_dir(self, rel: str) -> bool:
        parent, _, name = rel.rpartition("/")
        return any(item == (name, "directory") for item in self.list_dir(parent or ".") or [])


def normalize_workspace_path(value: str, *, what: str) -> str:
    """Workspace-relative POSIX path, or ``_InputProblem`` with a Chinese reason."""

    text = str(value).strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    text = re.sub(r"/{2,}", "/", text).rstrip("/")
    if not text:
        raise _InputProblem(f"{what}为空")
    if len(text) > MAX_PATH_CHARS:
        raise _InputProblem(f"{what}太长：{text[:60]}…")
    if text.startswith(("/", "-", "+", "~", "@")) or re.match(r"^[A-Za-z]:", text):
        raise _InputProblem(f"{what}必须是工作区内的相对路径：{text}")
    if any(ord(char) < 32 or ord(char) == 127 or char in _FORBIDDEN_PATH_CHARS for char in text):
        raise _InputProblem(f"{what}包含不允许的字符：{text}")
    parts = text.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise _InputProblem(f"{what}不能包含 . 或 .. 路径段：{text}")
    if any(tc.is_git_segment(part) for part in parts):
        raise _InputProblem(f"{what}不能指向 .git：{text}")
    if any(tc.protected_segment(part) for part in parts):
        # A case-insensitive or Windows file system opens these names as
        # .cod-agent (or another entry) while the screen sees a student path.
        raise _InputProblem(f"{what}只能用原样的名字指向 {PRODUCT_DIR}，不能用大小写变体、末尾的点或空格、"
                            f"~ 短名称：{text}")
    return text


def is_product_path(path: str) -> bool:
    """Files under a ``.cod-agent`` folder: written by the model (or the Host), never student sources.

    Any spelling a case-insensitive file system resolves to the folder counts,
    so a doubtful path gets the stricter model-file rules.
    """

    return any(tc.name_key(part) == PRODUCT_DIR for part in path.split("/")[:-1])


def _validate_plusargs(values: list[str]) -> list[str]:
    if len(values) > MAX_PLUSARGS:
        raise _InputProblem(f"plusargs 最多 {MAX_PLUSARGS} 个")
    checked = []
    for value in values:
        text = str(value).strip()
        if not tc.PLUSARG_RE.match(text):
            raise _InputProblem(
                f"plusarg 格式应为 +name 或 +name=value（value 只能含字母、数字和 _.:,-，不能是路径）：{text[:80]}")
        checked.append(text)
    return checked


# ---------------------------------------------------------------------------
# Command execution
# ---------------------------------------------------------------------------


@dataclass
class CommandOutcome:
    argv: list[str]
    cwd: str
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    seconds: float = 0.0
    timed_out: bool = False
    limit_exceeded: bool = False
    truncated: bool = False
    error: str | None = None
    missing: bool = False
    denied: bool = False

    @property
    def text(self) -> str:
        return "\n".join(part for part in (self.stdout, self.stderr) if part)


def _exception_chain(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and all(current is not item for item in chain):
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def _partial_result(exc: BaseException) -> Any:
    for item in _exception_chain(exc):
        result = getattr(item, "result", None)
        if result is not None and hasattr(result, "stdout"):
            return result
    return None


def missing_executable(exc: BaseException) -> bool:
    return any(isinstance(item, FileNotFoundError) or "not found on safe PATH" in str(item)
               for item in _exception_chain(exc))


def run_command(workspace: Workspace, argv: list[str], *, timeout: float, cwd: str) -> CommandOutcome:
    """Run one pinned command; failures come back as data, never as approval prompts."""

    outcome = CommandOutcome(argv=list(argv), cwd=cwd)
    started = time.monotonic()
    try:
        result = workspace.shell.run(workspace.pid, list(argv), timeout=timeout, cwd=cwd)
    except CapabilityDenied as exc:
        outcome.denied = True
        outcome.error = f"命令未获授权：{exc}"
    except TimeoutError as exc:
        partial = _partial_result(exc)
        outcome.timed_out = True
        outcome.stdout = getattr(partial, "stdout", "") or ""
        outcome.stderr = getattr(partial, "stderr", "") or ""
        outcome.error = f"超过 {timeout:g} 秒墙钟时间，已终止"
    except ResourceLimitExceeded as exc:
        partial = _partial_result(exc)
        outcome.limit_exceeded = True
        outcome.stdout = getattr(partial, "stdout", "") or ""
        outcome.stderr = getattr(partial, "stderr", "") or ""
        outcome.error = f"输出或资源超出限制：{exc}"
    except Exception as exc:  # noqa: BLE001 - reported to the model as data
        if missing_executable(exc):
            outcome.missing = True
            outcome.error = f"未找到 {argv[0]}（可以用 env_check 查看工具链）"
        else:
            outcome.error = f"{type(exc).__name__}: {exc}"
    else:
        outcome.exit_code = result.returncode
        outcome.stdout = result.stdout or ""
        outcome.stderr = result.stderr or ""
        outcome.truncated = bool(getattr(result, "stdout_truncated", False)
                                 or getattr(result, "stderr_truncated", False))
    outcome.seconds = round(time.monotonic() - started, 3)
    return outcome


# ---------------------------------------------------------------------------
# Shared planning: sources, includes, screening, shims
# ---------------------------------------------------------------------------


@dataclass
class SourcePlan:
    sources: list[str] = field(default_factory=list)  # compiled, in order
    headers: list[str] = field(default_factory=list)  # include-only files the caller named
    include_dirs: list[str] = field(default_factory=list)
    texts: dict[str, str] = field(default_factory=dict)
    truncated: set[str] = field(default_factory=set)
    generated: dict[str, str] = field(default_factory=dict)  # path -> sha256
    shims: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    screen: list[dict[str, Any]] = field(default_factory=list)


def shell_refuses_token(workspace: Workspace, token: str) -> bool:
    """True when the shell's built-in classifier denies any command carrying ``token``.

    The classifier treats every argv token whose base name is a destructive
    command (``reg``, ``rm``, ``del``, ...) as a nested executable, so an
    include directory named like that would make the whole command fail.
    """

    classify = getattr(getattr(workspace.shell, "rule_engine", None), "classify_builtin", None)
    if classify is None:
        return False
    try:
        match = classify(["iverilog", token])
    except Exception:  # noqa: BLE001
        return False
    effect = getattr(getattr(match, "rule", None), "effect", None)
    return getattr(effect, "value", effect) == "deny"


def project_srcs(workspace: Workspace) -> str:
    root = workspace.list_dir(".") or []
    names = {name for name, _kind in root}
    if tc.TEMPLATE_SRCS in names:
        return tc.TEMPLATE_SRCS
    for name in sorted(name for name, kind in root if kind == "file" and name.lower().endswith(".xpr")):
        if f"{name[:-4]}.srcs" in names:
            return f"{name[:-4]}.srcs"
    return tc.TEMPLATE_SRCS


def collect_sources(
    workspace: Workspace,
    *,
    preset: tc.SimPreset | None,
    files: list[str],
    exclude: list[str],
    include_dirs: list[str],
) -> SourcePlan:
    plan = SourcePlan()
    srcs = project_srcs(workspace)
    selected: list[str] = []
    if preset is not None:
        preset_files, missing = tc.preset_sources(workspace, preset, srcs)
        selected.extend(preset_files)
        if missing:
            plan.problems.append("预设需要的文件不存在：" + "、".join(missing[:6])
                                 + "（确认在 thinpad_top 工程根目录启动，或改用 files 指定文件）")
        if preset.note:
            plan.notes.append(preset.note)
    for raw in files:
        try:
            selected.append(normalize_workspace_path(raw, what="文件路径"))
        except _InputProblem as exc:
            plan.problems.append(str(exc))
    excluded = set()
    for raw in exclude:
        try:
            excluded.add(normalize_workspace_path(raw, what="排除路径"))
        except _InputProblem as exc:
            plan.problems.append(str(exc))
    for raw in include_dirs:
        try:
            directory = normalize_workspace_path(raw, what="include 目录")
        except _InputProblem as exc:
            plan.problems.append(str(exc))
            continue
        if not workspace.is_dir(directory):
            plan.problems.append(f"include 目录不存在：{directory}")
        elif shell_refuses_token(workspace, f"-I./{directory}"):
            plan.problems.append(f"include 目录 {directory} 的名字和受保护的系统命令相同，命令会被拒绝；请换一个目录")
        elif directory not in plan.include_dirs:
            plan.include_dirs.append(directory)
    ordered: list[str] = []
    for path in selected:
        if path in ordered or path in excluded or any(path.startswith(f"{item}/") for item in excluded):
            continue
        if not path.lower().endswith(tc.HDL_SUFFIXES):
            plan.problems.append(f"只接受 .v/.sv/.vh/.svh 文件：{path}")
            continue
        ordered.append(path)
    if len(ordered) > MAX_FILES:
        plan.problems.append(f"文件太多（{len(ordered)} 个，最多 {MAX_FILES} 个）")
        return plan
    total = 0
    for path in ordered:
        data = workspace.read_bytes(path, MAX_SOURCE_BYTES)
        if data is None:
            plan.problems.append(f"文件不存在或无法读取：{path}")
            continue
        content, truncated = data
        total += len(content)
        if total > MAX_TOTAL_BYTES:
            plan.problems.append("源文件总大小超过 32 MiB")
            break
        plan.texts[path] = tc.decode_text(content)
        if truncated:
            plan.truncated.add(path)
        if path.lower().endswith(_HEADER_SUFFIXES):
            plan.headers.append(path)
        else:
            plan.sources.append(path)
    # Include search order: named dirs, then the folders of student/course files,
    # then folders of .cod-agent files (a scratch header never shadows a student one).
    student_dirs: list[str] = []
    product_dirs: list[str] = []
    for path in [*plan.headers, *plan.sources]:
        directory = path.rpartition("/")[0]
        if not directory:
            continue
        target = product_dirs if is_product_path(path) else student_dirs
        if directory not in target:
            target.append(directory)
    for directory in [*student_dirs, *product_dirs]:
        if directory in plan.include_dirs:
            continue
        if shell_refuses_token(workspace, f"-I./{directory}"):
            plan.notes.append(f"目录 {directory} 的名字和受保护的系统命令相同，没有加入 include 搜索路径")
            continue
        plan.include_dirs.append(directory)
    if len(plan.include_dirs) > MAX_INCLUDE_DIRS:
        plan.problems.append(f"include 目录太多（最多 {MAX_INCLUDE_DIRS} 个）")
    return plan


def _join_include(directory: str, name: str) -> str | None:
    parts = [] if directory in {"", "."} else directory.split("/")
    for part in name.replace("\\", "/").split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    # Other unusual names stay candidates: they are screened, never skipped.
    return "/".join(parts) if parts and not any(tc.is_git_segment(part) for part in parts) else None


def include_candidates(workspace: Workspace, name: str, including_dir: str, include_dirs: list[str]) -> list[str]:
    """Every existing file an `include of ``name`` may resolve to (simulators differ in search order)."""

    if not name or name.startswith(("/", "\\", "~")) or re.match(r"^[A-Za-z]:", name):
        return []
    found: list[str] = []
    for directory in [including_dir, ".", *include_dirs]:
        candidate = _join_include(directory, name)
        if candidate is not None and candidate not in found and workspace.exists(candidate):
            found.append(candidate)
    return found


def screen_plan(workspace: Workspace, plan: SourcePlan, *, strict_student: bool) -> None:
    """Screen what the compiler may read.

    Compiled files are screened (student files only for code execution and only
    when ``strict_student``); so is every ``.cod-agent`` file that an
    ``include`` could resolve to, and every HDL file in a ``.cod-agent`` include
    directory, because Verilator also loads ``<module>.v``/``.sv`` from ``-I``
    directories for modules it cannot find.
    """

    pending: list[tuple[str, str | None]] = [(path, plan.texts.get(path)) for path in [*plan.headers, *plan.sources]]
    for directory in plan.include_dirs:
        if not is_product_path(f"{directory}/"):  # the folder itself may be .cod-agent
            continue
        listing = workspace.list_dir(directory) or []
        names = [name for name, kind in listing if kind == "file" and name.lower().endswith(tc.HDL_SUFFIXES)]
        pending.extend((f"{directory}/{name}", None) for name in sorted(names))
    screened: set[str] = set()
    while pending:
        path, text = pending.pop(0)
        if path in screened:
            continue
        screened.add(path)
        if len(screened) > MAX_SCREENED_FILES:
            plan.screen.append({"path": path, "line": 0, "rule": "too-many-files",
                                "message": f"需要检查的文件超过 {MAX_SCREENED_FILES} 个"})
            break
        product = is_product_path(path)
        if text is None:
            data = workspace.read_bytes(path, MAX_SOURCE_BYTES)
            if data is None:
                continue
            text = tc.decode_text(data[0])
            if data[1]:
                plan.truncated.add(path)
        if path in plan.truncated and (product or strict_student):
            plan.screen.append({"path": path, "line": 0, "rule": "too-large",
                                "message": "文件超过 1 MiB，COD-Agent 无法完整检查，不会编译运行它"})
            continue
        if product or strict_student:
            plan.screen.extend(issue.to_dict() for issue in tc.screen_hdl(text, path=path, model_authored=product))
        including_dir = path.rpartition("/")[0]
        for name in tc.include_targets(text):
            for candidate in include_candidates(workspace, name, including_dir, plan.include_dirs):
                if candidate not in screened:
                    pending.append((candidate, None))
    if plan.screen:
        plan.problems.append("文件中有 COD-Agent 不会编译运行的内容（见 screen）：助手编写的文件请按提示修改；"
                             "学生代码中的 $system、DPI 等请在 Vivado 中仿真")


def add_shims(workspace: Workspace, plan: SourcePlan) -> None:
    """Behavioral models for the PLL IP and the Flash chip when the design needs them."""

    texts = [plan.texts[path] for path in plan.sources if path in plan.texts]

    def needed(module: str) -> bool:
        return any(tc.instantiates_module(text, module) for text in texts) and not any(
            tc.defines_module(text, module) for text in texts)

    if needed("pll_example"):
        srcs = project_srcs(workspace)
        xci = workspace.read_text(f"{srcs}/sources_1/ip/pll_example/pll_example.xci", max_bytes=1_048_576)
        config = tc.parse_pll_xci(xci) if xci else tc.DEFAULT_PLL
        path = f"{BUILD_DIR}/pll_example_behav.sv"
        plan.generated[path] = workspace.write_text(path, tc.pll_shim_source(config))
        plan.sources.insert(0, path)
        plan.shims.append(path)
        rates = "、".join(f"{name} {mhz:g} MHz" for name, mhz in config.outputs)
        plan.notes.append(f"pll_example 用行为模型代替（{rates}；复位释放后约 {config.lock_ns} ns 锁定，"
                          "可用 +cod_pll_lock_ns=<ns> 调整）")
        if not xci:
            plan.notes.append("没有找到 pll_example.xci，PLL 行为模型使用模板默认频率")
    if needed("x28fxxxp30"):
        path = f"{BUILD_DIR}/x28fxxxp30_stub.sv"
        plan.generated[path] = workspace.write_text(path, tc.flash_stub_source())
        plan.sources.insert(0, path)
        plan.shims.append(path)
        plan.notes.append("Flash（x28fxxxp30）用桩模型代替：读出高阻，写入被忽略；需要 Flash 内容时请在 Vivado 中仿真")


def verify_generated(workspace: Workspace, generated: dict[str, str]) -> list[str]:
    problems = []
    for path, digest in generated.items():
        data = workspace.read_bytes(path, MAX_SOURCE_BYTES)
        if data is None or data[1] or hashlib.sha256(data[0]).hexdigest() != digest:
            problems.append(f"COD-Agent 生成的辅助文件在编译前被修改：{path}")
    return problems


def include_tokens(plan: SourcePlan) -> list[str]:
    return [f"-I./{directory}" for directory in plan.include_dirs]


def summarize_step(outcome: CommandOutcome, *, tool: str, tail: int, max_diagnostics: int) -> dict[str, Any]:
    diagnostics, counts = tc.parse_diagnostics(outcome.text, tool=tool, limit=max_diagnostics)
    step: dict[str, Any] = {
        "command": outcome.argv,
        "cwd": outcome.cwd,
        "exit_code": outcome.exit_code,
        "seconds": outcome.seconds,
        "timed_out": outcome.timed_out,
        "output_truncated": outcome.truncated,
        "diagnostics": diagnostics,
        "counts": counts,
        "output_tail": tc.tail_lines(outcome.text, tail),
    }
    if outcome.error:
        step["error"] = outcome.error
    return step


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    isoformat = getattr(value, "isoformat", None)
    return isoformat() if callable(isoformat) else str(value)


# ---------------------------------------------------------------------------
# hdl_lint
# ---------------------------------------------------------------------------


def _with_plan_notes(output: Any, plan: SourcePlan) -> dict[str, Any]:
    """Dump ``output`` with the plan's notes (preset, include dirs, shims) first."""

    output.notes = [*plan.notes, *(note for note in output.notes if note not in plan.notes)]
    return output.model_dump()


class HdlLintArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: list[str] = Field(
        default_factory=list, max_length=MAX_FILES,
        description="Workspace-relative .v/.sv/.vh/.svh files, e.g. thinpad_top.srcs/sources_1/new/lab4/lab4_top.sv. "
                    "With a preset these are added to the preset's files.")
    preset: PresetName | None = Field(
        default=None, description="Use a lab's file set (lab5/lab6/ex2 = the CPU tb.sv set).")
    top: str | None = Field(default=None, max_length=128, description="Top module to elaborate (optional).")
    include_dirs: list[str] = Field(default_factory=list, max_length=MAX_INCLUDE_DIRS,
                                    description="Extra workspace directories for `include.")
    linter: Literal["auto", "verilator", "icarus"] = Field(
        default="auto", description="auto = Verilator if installed, else Icarus.")
    max_diagnostics: int = Field(default=60, ge=5, le=200)


class HdlLintOutput(BaseModel):
    ok: bool
    linter: str | None = None
    top: str | None = None
    files: list[str] = Field(default_factory=list)
    shims: list[str] = Field(default_factory=list)
    step: dict[str, Any] | None = None
    problems: list[str] = Field(default_factory=list)
    screen: list[dict[str, Any]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    explanations: list[dict[str, Any]] = Field(default_factory=list)


class HdlLintTool(SyncAgentTool[HdlLintArgs]):
    name = "hdl_lint"
    description = (
        "Lint Verilog/SystemVerilog in the workspace with Verilator (--lint-only -Wall) or Icarus (-t null). "
        "Pass files and/or a lab preset; returns parsed warnings/errors with file, line, origin "
        "(student/course/scratch/cod-agent) and known-issue explanations. Never modifies sources."
    )
    args_schema = HdlLintArgs
    output_schema = HdlLintOutput
    policy = _POLICY_LINT
    tags = [*_TAGS, "lint"]

    def run(self, args: HdlLintArgs, ctx: ToolContext) -> dict[str, Any]:
        workspace = Workspace(ctx)
        output = HdlLintOutput(ok=False, top=args.top)
        preset = tc.resolve_preset(args.preset)
        if args.top is not None and not _IDENTIFIER.match(args.top):
            output.problems.append(f"top 必须是模块名：{args.top}")
            return output.model_dump()
        if preset is None and not args.files:
            output.problems.append("请指定 files 或 preset")
            return output.model_dump()
        plan = collect_sources(workspace, preset=preset, files=args.files, exclude=[], include_dirs=args.include_dirs)
        output.files = [*plan.sources, *plan.headers]
        if plan.problems:
            output.problems.extend(plan.problems)
            return _with_plan_notes(output, plan)
        screen_plan(workspace, plan, strict_student=False)
        if plan.screen:
            output.screen = plan.screen
            output.problems.extend(plan.problems)
            return _with_plan_notes(output, plan)
        try:
            add_shims(workspace, plan)
        except Exception as exc:  # noqa: BLE001
            output.problems.append(f"无法写入 {BUILD_DIR}：{type(exc).__name__}: {exc}")
            return _with_plan_notes(output, plan)
        output.files, output.shims = [*plan.sources, *plan.headers], plan.shims
        problems = verify_generated(workspace, plan.generated)
        if problems:
            output.problems.extend(problems)
            return _with_plan_notes(output, plan)
        top = args.top
        choices = ["verilator", "icarus"] if args.linter == "auto" else [args.linter]
        outcome: CommandOutcome | None = None
        for linter in choices:
            if linter == "verilator":
                argv = [*tc.VERILATOR_LINT_PREFIX, *(["--top-module", top] if top else []), *include_tokens(plan),
                        *plan.sources]
            else:
                argv = [*tc.ICARUS_LINT_PREFIX, *include_tokens(plan), *([f"-s{top}"] if top else []), *plan.sources]
            outcome = run_command(workspace, argv, timeout=LINT_TIMEOUT_S, cwd=".")
            output.linter = linter
            if outcome.missing and args.linter == "auto" and linter == "verilator":
                output.notes.append("未找到 Verilator，改用 Icarus 检查")
                continue
            break
        assert outcome is not None
        step = summarize_step(outcome, tool=output.linter or "icarus", tail=20, max_diagnostics=args.max_diagnostics)
        output.step = step
        if outcome.error:
            output.problems.append(outcome.error)
        output.ok = outcome.exit_code == 0 and step["counts"].get("error", 0) == 0
        if output.linter == "icarus" and any(path.endswith("common/lfsr_prng.sv") for path in plan.sources):
            output.notes.append("Icarus 不支持 common/lfsr_prng.sv（lab3），相关错误可以忽略；安装 Verilator 5 后再检查")
        output.explanations = tc.explain_text(outcome.text) if outcome.text else []
        return _with_plan_notes(output, plan)


# ---------------------------------------------------------------------------
# hdl_simulate
# ---------------------------------------------------------------------------


class HdlSimulateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset: PresetName | None = Field(
        default=None,
        description="Lab testbench preset: ex0 (lab0_tb), lab2, lab3 (Verilator), lab4, cpu/lab5/lab6/ex2 (tb.sv).")
    top: str | None = Field(default=None, max_length=128,
                            description="Testbench top module; required without a preset.")
    files: list[str] = Field(
        default_factory=list, max_length=MAX_FILES,
        description="Workspace-relative HDL files; added to the preset's set, or the whole set without a preset. "
                    "A modified testbench copy may live under .cod-agent/work/ (use exclude for the original).")
    exclude: list[str] = Field(default_factory=list, max_length=MAX_FILES,
                               description="Files or folders to drop from the preset's set.")
    include_dirs: list[str] = Field(default_factory=list, max_length=MAX_INCLUDE_DIRS)
    simulator: Literal["auto", "icarus", "verilator"] = Field(
        default="auto", description="auto = the preset's simulator (lab3: Verilator), else Icarus.")
    timeout_s: int = Field(default=RUN_TIMEOUT_DEFAULT_S, ge=5, le=RUN_TIMEOUT_MAX_S,
                           description="Wall-clock limit for running the simulation.")
    stop_ns: int | None = Field(default=None, ge=1, le=MAX_STOP_NS,
                                description="Simulated time limit in ns (default: preset value or 1 ms).")
    plusargs: list[str] = Field(default_factory=list, max_length=MAX_PLUSARGS,
                                description="+name or +name=value runtime arguments (no paths).")
    wave: bool = Field(default=False, description=f"Dump {WAVE_PATH}.")
    wave_scope: str | None = Field(default=None, max_length=1024,
                                   description="Hierarchy to dump, starting at the top (default: the top).")
    wave_depth: int = Field(default=0, ge=0, le=64, description="0 = all levels below the scope.")
    wave_start_ns: int = Field(default=0, ge=0, le=MAX_STOP_NS)
    wave_end_ns: int | None = Field(default=None, ge=1, le=MAX_STOP_NS)
    wave_max_mb: int = Field(default=16, ge=1, le=256, description="Icarus dump size limit.")
    tail_lines: int = Field(default=60, ge=10, le=400)


class HdlSimulateOutput(BaseModel):
    ok: bool
    phase: str
    simulator: str | None = None
    preset: str | None = None
    top: str | None = None
    stop_ns: int | None = None
    files: list[str] = Field(default_factory=list)
    shims: list[str] = Field(default_factory=list)
    compile: dict[str, Any] | None = None
    run: dict[str, Any] | None = None
    wave: dict[str, Any] | None = None
    problems: list[str] = Field(default_factory=list)
    screen: list[dict[str, Any]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    explanations: list[dict[str, Any]] = Field(default_factory=list)


def wave_options(args: HdlSimulateArgs, top: str, simulator: str) -> tuple[tc.WaveOptions | None, str | None]:
    """Dump settings and the VCD scope prefix the dumped signals will carry."""

    if not args.wave:
        return None, None
    scope = (args.wave_scope or top).strip()
    if not _SCOPE.match(scope):
        raise _InputProblem(f"wave_scope 必须是层次名（例如 {top}.dut）：{scope[:80]}")
    head, _, rest = scope.partition(".")
    if head != top:
        raise _InputProblem(f"wave_scope 必须以顶层 {top} 开头：{scope[:80]}")
    if args.wave_end_ns is not None and args.wave_end_ns <= args.wave_start_ns:
        raise _InputProblem("wave_end_ns 必须大于 wave_start_ns")
    if simulator == "verilator":
        # The wrapper instantiates the testbench as cod_sim_top.<top>; the VCD root scope is cod_sim_top.
        target = f"{tc.VERILATOR_TOP}.{top}" + (f".{rest}" if rest else "")
        prefix = f"{tc.VERILATOR_TOP}.{top}"
    else:
        target, prefix = scope, top
    return tc.WaveOptions(scope=target, depth=args.wave_depth, start_ns=args.wave_start_ns, end_ns=args.wave_end_ns,
                          max_bytes=args.wave_max_mb * 1024 * 1024), prefix


class HdlSimulateTool(SyncAgentTool[HdlSimulateArgs]):
    name = "hdl_simulate"
    description = (
        "Compile and run a Verilog testbench with Icarus Verilog (or Verilator 5 for lab3). Use a lab preset or "
        "files+top. Outputs go only to .cod-agent/work (build/, run/sim.log, optional run/wave.vcd). Returns "
        "compile diagnostics, whether the testbench reached $finish and when, suspicious log lines and the log "
        "tail. Diagnostic only: Vivado/XSim remains authoritative; the PLL and Flash use COD-Agent behavioral shims."
    )
    args_schema = HdlSimulateArgs
    output_schema = HdlSimulateOutput
    policy = _POLICY_SIM
    tags = [*_TAGS, "simulation"]

    def run(self, args: HdlSimulateArgs, ctx: ToolContext) -> dict[str, Any]:
        workspace = Workspace(ctx)
        preset = tc.resolve_preset(args.preset)
        output = HdlSimulateOutput(ok=False, phase="input", preset=preset.name if preset else None)
        simulator = args.simulator if args.simulator != "auto" else (preset.simulator if preset else "icarus")
        top = args.top or (preset.top if preset else None)
        stop_ns = args.stop_ns or (preset.stop_ns if preset else DEFAULT_STOP_NS)
        output.simulator, output.top, output.stop_ns = simulator, top, stop_ns
        if not top or not _IDENTIFIER.match(top):
            output.problems.append(f"top 必须是模块名：{top}" if top else "请指定 preset，或用 top 给出测试平台顶层模块名")
            return output.model_dump()
        try:
            plusargs = _validate_plusargs(args.plusargs)
            wave, wave_prefix = wave_options(args, top, simulator)
        except _InputProblem as exc:
            output.problems.append(str(exc))
            return output.model_dump()
        wave_stop_note: str | None = None
        if simulator == "verilator" and wave is not None and wave.end_ns is not None and wave.end_ns < stop_ns:
            # Verilator ignores $dumpoff: end the whole run at the end of the wave window instead.
            stop_ns = wave.end_ns
            output.stop_ns = stop_ns
            wave_stop_note = (f"Verilator 不支持 $dumpoff，仿真在 wave_end_ns={stop_ns} ns 处停止；"
                              "要看测试平台能否自己结束，请不带 wave 再运行一次")
        if preset is None and not args.files:
            output.problems.append("没有 preset 时需要用 files 列出测试平台和设计文件")
            return output.model_dump()
        plan = collect_sources(workspace, preset=preset, files=args.files, exclude=args.exclude,
                               include_dirs=args.include_dirs)
        output.files = [*plan.sources, *plan.headers]
        if plan.problems:
            output.problems.extend(plan.problems)
            return _with_plan_notes(output, plan)
        if simulator == "icarus" and any(path.endswith("common/lfsr_prng.sv") for path in plan.sources):
            output.notes.append("Icarus 无法编译 common/lfsr_prng.sv；lab3 请用 simulator=verilator（或 preset=lab3）")
        screen_plan(workspace, plan, strict_student=True)
        if plan.screen:
            output.screen = plan.screen
            output.problems.extend(plan.problems)
            return _with_plan_notes(output, plan)
        try:
            workspace.ensure_dir(BUILD_DIR)
            workspace.ensure_dir(RUN_DIR)
            add_shims(workspace, plan)
            if simulator == "icarus":
                roots = [top, tc.GUARD_MODULE]
                plan.generated[tc.GUARD_FILE] = workspace.write_text(tc.GUARD_FILE, tc.icarus_guard_source(stop_ns))
                generated = [tc.GUARD_FILE]
                if wave is not None:
                    plan.generated[tc.WAVE_MODULE_FILE] = workspace.write_text(
                        tc.WAVE_MODULE_FILE, tc.icarus_wave_source(wave))
                    generated.append(tc.WAVE_MODULE_FILE)
                    roots.append(tc.WAVE_MODULE)
            else:
                roots = []
                # make includes every *.d file in the Mdir: never let stale or planted inputs survive.
                workspace.delete_tree(tc.VERILATOR_MDIR)
                plan.generated[tc.VERILATOR_WRAPPER_FILE] = workspace.write_text(
                    tc.VERILATOR_WRAPPER_FILE, tc.verilator_wrapper_source(top, stop_ns, wave))
                generated = [tc.VERILATOR_WRAPPER_FILE]
                if wave is not None:
                    plan.generated[tc.VERILATOR_TRACE_FILE] = workspace.write_text(
                        tc.VERILATOR_TRACE_FILE, tc.verilator_trace_config(wave))
                    generated.insert(0, tc.VERILATOR_TRACE_FILE)
        except Exception as exc:  # noqa: BLE001
            output.problems.append(f"无法准备 {SCRATCH_DIR}：{type(exc).__name__}: {exc}")
            return _with_plan_notes(output, plan)
        output.files = [*plan.sources, *plan.headers]
        output.shims = plan.shims
        problems = verify_generated(workspace, plan.generated)
        if problems:
            output.problems.extend(problems)
            return _with_plan_notes(output, plan)

        output.phase = "compile"
        if simulator == "icarus":
            argv = [*tc.ICARUS_COMPILE_PREFIX, *include_tokens(plan), *[f"-s{root}" for root in roots],
                    *plan.sources, *generated]
            compiled = run_command(workspace, argv, timeout=COMPILE_TIMEOUT_S, cwd=".")
        else:
            config = [item for item in generated if item == tc.VERILATOR_TRACE_FILE]
            argv = [*tc.VERILATOR_BUILD_PREFIX, *include_tokens(plan), *config, *plan.sources,
                    *(item for item in generated if item not in config)]
            compiled = run_command(workspace, argv, timeout=BUILD_TIMEOUT_S, cwd=".")
        output.compile = summarize_step(compiled, tool=simulator, tail=min(args.tail_lines, 40), max_diagnostics=40)
        if compiled.error:
            output.problems.append(compiled.error)
        if compiled.exit_code != 0:
            output.explanations = tc.explain_text(compiled.text) if compiled.text else []
            if simulator == "verilator" and "tristate" in compiled.text.lower():
                output.notes.append("Verilator 不支持部分三态（inout/高阻）写法；可以改用 simulator=icarus")
            return _with_plan_notes(output, plan)

        output.phase = "run"
        try:
            workspace.write_text(STATUS_PATH, "running\n")
            workspace.delete_file(LOG_PATH)
            if wave is not None:
                workspace.delete_file(WAVE_PATH)
        except Exception as exc:  # noqa: BLE001
            output.problems.append(f"无法准备 {RUN_DIR}：{type(exc).__name__}: {exc}")
            return _with_plan_notes(output, plan)
        if simulator == "icarus":
            ran = run_command(workspace, [*tc.VVP_RUN_PREFIX, *plusargs], timeout=args.timeout_s, cwd=RUN_DIR)
            log_data = workspace.read_bytes(LOG_PATH, LOG_READ_BYTES)
            if log_data is None and ran.exit_code not in (None, 0) and tc.VVP_OPTION_REJECTED.search(ran.text):
                output.notes.append("这个版本的 vvp 没有 -q（Icarus 13 才有），已改用兼容方式运行：仿真打印会全部经过助手，"
                                    "打印特别多时本轮回答可能被中断；建议升级 Icarus Verilog")
                ran = run_command(workspace, [*tc.VVP_RUN_COMPAT_PREFIX, *plusargs], timeout=args.timeout_s,
                                  cwd=RUN_DIR)
                log_data = workspace.read_bytes(LOG_PATH, LOG_READ_BYTES)
            log_text = tc.decode_text(log_data[0]) if log_data else ""
            log_truncated = bool(log_data and log_data[1])
            combined = "\n".join(part for part in (log_text or ran.stdout, ran.stderr) if part)
        else:
            ran = run_command(workspace, [tc.verilator_binary_from_run(), *plusargs], timeout=args.timeout_s,
                              cwd=RUN_DIR)
            combined = ran.text
            log_truncated = ran.truncated
            try:
                workspace.write_text(LOG_PATH, combined)
            except Exception:  # noqa: BLE001 - the log copy is a convenience
                pass
        status = tc.parse_status_file(workspace.read_text(STATUS_PATH, max_bytes=4096))
        summary = tc.summarize_simulation(combined, simulator=simulator)
        stopped_by_guard = bool(status.get("stopped_by_guard")) or summary["stop_time_reached"]
        finish = summary["finish"]
        if finish and finish.get("time_ns") is None and status.get("end_time_ns") is not None:
            # Verilator rounds its report ("$finish at 11us"); the wrapper's final block saw $realtime.
            finish["time_ns"] = status["end_time_ns"]
        finished_by_testbench = bool(summary["finished"]) and not stopped_by_guard
        output.run = {
            "command": ran.argv,
            "cwd": ran.cwd,
            "exit_code": ran.exit_code,
            "seconds": ran.seconds,
            "timed_out": ran.timed_out,
            "finished_by_testbench": finished_by_testbench,
            "finish": finish,
            "stopped_by_guard": stopped_by_guard,
            "end_time_ns": status.get("end_time_ns"),
            "log": LOG_PATH,
            "log_truncated": log_truncated,
            "suspicious_lines": summary["errors"],
            "tail": tc.tail_lines(combined, args.tail_lines),
        }
        if ran.error:
            output.run["error"] = ran.error
            output.problems.append(ran.error)
        if ran.timed_out:
            output.notes.append(f"超时截断：仿真在 {args.timeout_s} 秒墙钟时间内没有结束，测试平台可能在等待永远不会出现的信号，"
                                "或者仿真时间太长；可以减小 stop_ns，或检查握手/完成信号")
        if log_truncated:
            output.notes.append("日志超过读取上限，只分析了开头部分；减少 $display 输出可以看到结尾")
        if stopped_by_guard and wave_stop_note:
            output.notes.append(wave_stop_note)
        elif stopped_by_guard:
            output.notes.append(f"超时截断：仿真运行到 stop_ns={stop_ns} ns 时被 COD-Agent 停止，测试平台自己没有结束仿真")
        if wave is not None:
            entry = workspace.entry(WAVE_PATH)
            output.wave = {
                "path": WAVE_PATH,
                "exists": entry is not None,
                "bytes": _jsonable(getattr(entry, "size_bytes", None)),
                "modified_at": _jsonable(getattr(entry, "modified_at", None)),
                "scope_prefix": wave_prefix,
                "note": f"VCD 分析工具最多读取文件开头 {VCD_READ_MAX_BYTES // 1_048_576} MiB；文件更大时缩小 wave_scope、wave_depth 或时间窗口",
            }
            if simulator == "verilator":
                output.wave["note"] += "（Verilator 不支持 $dumplimit，wave_max_mb 不起作用）"
        output.phase = "done"
        tb_stop = bool(finish and finish.get("kind") == "stop")
        output.ok = not ran.timed_out and (
            (ran.exit_code == 0 and (finished_by_testbench or stopped_by_guard)) or (tb_stop and not stopped_by_guard))
        output.explanations = tc.explain_text(combined) if combined else []
        if simulator == "verilator" and not any("两值" in note for note in [*plan.notes, *output.notes]):
            output.notes.append("Verilator 是两值仿真：X/Z 会变成 0/1，未初始化或未驱动的问题可能被掩盖，以 Vivado 结果为准")
        return _with_plan_notes(output, plan)


TOOLS = (HdlLintTool, HdlSimulateTool)
