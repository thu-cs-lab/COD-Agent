"""explain_log: explain build, simulation and toolchain logs for the COD-Agent tutor.

The tool matches pasted text, or the beginning of a log file in the student's
workspace, against the curated signatures in
:mod:`cod_agent.analysis.logpatterns` (Vivado, XSim, Verilator, Icarus, the
RISC-V GNU toolchain, make, QEMU, term and GitLab CI) and returns grouped
matches with original Chinese explanations, next steps and related
troubleshooting cards.  It never runs commands and never writes.

Workspace files are read only through ``ctx.runtime.filesystem`` under
``ctx.pid`` (the turn's ``filesystem:workspace:*`` read grant decides), up to
the Host read limit.  The helpers below are shared with ``vcd_inspect``:
path normalization, bounded reads with structured, correctable errors, and
output sizing for the model-facing tool result.
"""

from __future__ import annotations

import difflib
import json
import posixpath
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_libos.config import DEFAULT_CONFIG
from agent_libos.models.exceptions import FilesystemPathRejected, NotFound
from agent_libos.tools.base import SyncAgentTool, ToolContext, ToolPolicy
from cod_agent.analysis.logpatterns import decode_log_bytes, explain
from cod_agent.paths import RUN_DIR

OUTPUT_BUDGET_CHARS = 24_000
"""Upper bound for one tool result as ASCII-escaped JSON (the runtime cuts model-facing tool output at 32 KiB)."""
LOG_READ_MAX_BYTES = 8 * 1024 * 1024
TEXT_MAX_CHARS = 65_536
DEFAULT_MAX_MATCHES = 12
MAX_MATCHES = 30
FULL_DETAIL_MATCHES = 6
NOTE_RESERVE_CHARS = 400
_LISTING_LIMIT = 500
_CANDIDATES = 8
LOG_SUFFIXES = (".log", ".txt", ".jou", ".rpt", ".out")
_BINARY_SUFFIXES = (".bit", ".bin", ".dcp", ".elf", ".o", ".a", ".zip", ".gz", ".7z", ".wdb", ".pb", ".exe", ".dll")
_POLICY = ToolPolicy(side_effects=False, idempotent=True, timeout_s=60.0)
_TAGS = ["cod-agent", "course", "analysis", "read"]
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_NOT_TEXT = "{path} 不是文本日志（可能是比特流、检查点、波形数据库、可执行文件或压缩包）。"


# ---------------------------------------------------------------------------
# Shared helpers (also used by vcd_inspect)
# ---------------------------------------------------------------------------


def problem(code: str, message_zh: str, *, candidates: list[str] | None = None) -> dict[str, Any]:
    """A correctable problem returned inside an ok tool result."""

    error: dict[str, Any] = {"code": code, "message_zh": message_zh}
    if candidates:
        error["candidates"] = candidates
    return error


def json_chars(value: Any) -> int:
    """Length of ``value`` as the model sees it (ASCII-escaped JSON)."""

    return len(json.dumps(value, ensure_ascii=True, default=str))


def normalize_workspace_path(raw: str) -> tuple[str | None, dict[str, Any] | None]:
    """Turn a model-supplied path into a clean workspace-relative POSIX path.

    Backslashes count as separators (students paste Windows paths).  Absolute
    paths and paths leaving the workspace are returned as problems; the
    filesystem primitive still enforces the real boundary.
    """

    text = raw.strip().strip("'\"`").strip().replace("\\", "/")
    if not text:
        return None, problem("invalid_path", "路径为空。")
    if text.startswith(("/", "~")) or _DRIVE_RE.match(text):
        return None, problem(
            "absolute_path",
            "请使用相对于实验仓库根目录的路径（例如 thinpad_top.runs/synth_1/runme.log），不要使用绝对路径。",
        )
    normalized = posixpath.normpath(text)
    if normalized in (".", "") or normalized == ".." or normalized.startswith("../"):
        return None, problem("outside_workspace", "路径必须指向实验仓库中的一个文件。")
    return normalized, None


def _hard_read_limit(ctx: ToolContext) -> int:
    filesystem = getattr(ctx.runtime, "filesystem", None)
    tools_config = getattr(getattr(filesystem, "config", None), "tools", None)
    limit = getattr(tools_config, "filesystem_read_hard_limit_bytes", None)
    if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
        return limit
    return DEFAULT_CONFIG.tools.filesystem_read_hard_limit_bytes


@dataclass(frozen=True)
class WorkspaceRead:
    path: str
    data: bytes
    truncated: bool
    limit: int


def _listing(ctx: ToolContext, directory: str) -> list[Any] | None:
    try:
        result = ctx.runtime.filesystem.read_directory(ctx.pid, directory or ".", limit=_LISTING_LIMIT, cwd=".")
    except Exception:  # noqa: BLE001 - candidates are best effort (missing, not a directory, not permitted)
        return None
    return list(result.entries)


def _join(directory: str, name: str) -> str:
    return name if directory in ("", ".") else f"{directory}/{name}"


def _file_candidates(ctx: ToolContext, directory: str, *, wanted: str, suffixes: tuple[str, ...]) -> list[str]:
    entries = _listing(ctx, directory)
    while entries is None and directory not in ("", "."):
        directory = posixpath.dirname(directory)
        entries = _listing(ctx, directory)
    if not entries:
        return []
    files = [entry.name for entry in entries if entry.kind == "file"]
    folders = [entry.name + "/" for entry in entries if entry.kind == "directory"]
    close = difflib.get_close_matches(wanted, files + folders, n=_CANDIDATES, cutoff=0.5) if wanted else []
    typed = [name for name in files if name.lower().endswith(suffixes)]
    ordered = list(dict.fromkeys([*close, *typed, *folders]))
    return [_join(directory, name) for name in ordered[:_CANDIDATES]]


def read_workspace_file(
    ctx: ToolContext, path: str, cap_bytes: int, *, suffixes: tuple[str, ...]
) -> tuple[WorkspaceRead | None, dict[str, Any] | None]:
    """Read the head of a workspace file (at most ``cap_bytes`` and the Host hard limit).

    A missing file or a directory comes back as a problem with nearby
    candidates.  Capability denials and other path rejections propagate so the
    broker reports ``permission_denied`` and the audit keeps the denial.
    """

    if ctx.runtime is None:
        raise RuntimeError("course tools need a runtime")
    limit = max(1, min(int(cap_bytes), _hard_read_limit(ctx)))
    try:
        result = ctx.runtime.filesystem.read_bytes(ctx.pid, path, max_bytes=limit, cwd=".")
    except NotFound:
        directory, name = posixpath.split(path)
        return None, problem(
            "not_found",
            f"工作区中没有文件 {path}。",
            candidates=_file_candidates(ctx, directory, wanted=name, suffixes=suffixes),
        )
    except FilesystemPathRejected:
        entries = _listing(ctx, path)
        if entries is None:
            raise
        return None, problem(
            "is_directory",
            f"{path} 是一个目录，请指定其中的文件。",
            candidates=_file_candidates(ctx, path, wanted="", suffixes=suffixes),
        )
    content = result.content if isinstance(result.content, bytes) else bytes(result.content)
    return WorkspaceRead(path=path, data=content, truncated=bool(result.truncated), limit=limit), None


def mib(limit: int) -> str:
    value = limit / (1024 * 1024)
    return f"{value:.0f} MiB" if value >= 1 else f"{limit // 1024} KiB"


def _trimmable(items: list[Any]) -> bool:
    # Short lists of scalars are records such as [time, value] pairs, not lists of findings.
    return len(items) > 4 or (len(items) > 1 and any(isinstance(item, (dict, list)) for item in items))


def trim_lists(output: dict[str, Any], key: str, budget: int = OUTPUT_BUDGET_CHARS) -> bool:
    """Halve the largest list nested under ``output[key]`` until ``output`` fits ``budget``."""

    trimmed = False
    while json_chars(output) > budget:
        best: tuple[int, Any, Any] | None = None
        stack: list[Any] = [output.get(key)]
        while stack:
            node = stack.pop()
            children = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
            for child_key, child in children:
                if isinstance(child, list) and _trimmable(child):
                    size = json_chars(child)
                    if best is None or size > best[0]:
                        best = (size, node, child_key)
                if isinstance(child, (dict, list)):
                    stack.append(child)
        if best is None:
            break
        _, parent, child_key = best
        items = parent[child_key]
        parent[child_key] = items[: max(1, len(items) // 2)]
        trimmed = True
    return trimmed


def _looks_binary(text: str) -> bool:
    sample = text[:8000]
    if not sample:
        return False
    odd = sum(1 for char in sample if char == "\ufffd" or (ord(char) < 32 and char not in "\t\n\r\f\x1b\x08"))
    return odd * 50 > len(sample)


# ---------------------------------------------------------------------------
# explain_log
# ---------------------------------------------------------------------------


class ExplainLogArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str | None = Field(
        default=None,
        min_length=1,
        max_length=TEXT_MAX_CHARS,
        description="Log text pasted by the student (up to 64K characters). Give text or path, not both.",
    )
    path: str | None = Field(
        default=None,
        min_length=1,
        max_length=400,
        description=(
            "Workspace-relative path of a log file, e.g. 'thinpad_top.runs/synth_1/runme.log', "
            f"'thinpad_top.sim/sim_1/behav/xsim/elaborate.log' or '{RUN_DIR}/sim.log'. "
            "Only the beginning of very large files is read."
        ),
    )
    max_matches: int = Field(
        default=DEFAULT_MAX_MATCHES, ge=1, le=MAX_MATCHES, description="Most signatures to return, most severe first."
    )


class ExplainLogOutput(BaseModel):
    source: Literal["text", "file"] | None = None
    path: str | None = None
    encoding: str | None = None
    bytes_read: int | None = None
    file_truncated: bool = False
    summary: dict[str, Any] = Field(default_factory=dict)
    matches: list[dict[str, Any]] = Field(default_factory=list)
    omitted: int = 0
    first_error: dict[str, Any] | None = None
    detected: dict[str, str] = Field(default_factory=dict)
    notes_zh: list[str] = Field(default_factory=list)
    error: dict[str, Any] | None = None


def _fit_explain(output: dict[str, Any], budget: int = OUTPUT_BUDGET_CHARS - NOTE_RESERVE_CHARS) -> None:
    if json_chars(output) <= budget:
        return
    matches: list[dict[str, Any]] = output["matches"]
    for item in matches:
        item.pop("examples", None)
        item.pop("locations", None)
        if isinstance(item.get("subjects"), list):
            item["subjects"] = item["subjects"][:3]
    shortened = False
    for item in reversed(matches[FULL_DETAIL_MATCHES:]):
        if json_chars(output) <= budget:
            break
        item.pop("explain_zh", None)
        item.pop("next_steps_zh", None)
        shortened = True
    for item in reversed(matches[:FULL_DETAIL_MATCHES]):
        if json_chars(output) <= budget:
            break
        item.pop("next_steps_zh", None)
        shortened = True
    while json_chars(output) > budget and len(matches) > 1:
        matches.pop()
        output["omitted"] += 1
    if shortened:
        output["notes_zh"].append(
            "为控制输出长度，部分条目省略了解释或后续步骤；可以减小 max_matches 再调用，"
            "或用 course_docs_read 读取 related_cards 中的卡片。"
        )


class ExplainLogTool(SyncAgentTool[ExplainLogArgs]):
    name = "explain_log"
    description = (
        "Explain a Vivado / XSim / Verilator / Icarus / RISC-V GCC / make / QEMU / term / GitLab CI log: pass the "
        "student's pasted text, or the workspace path of a log file. Returns known error and warning signatures "
        "(grouped, counted, most severe first) with the first line number, Chinese explanation, next steps and "
        "related troubleshooting card ids, plus the first error line. Read-only."
    )
    args_schema = ExplainLogArgs
    output_schema = ExplainLogOutput
    policy = _POLICY
    tags = [*_TAGS, "logs"]

    def run(self, args: ExplainLogArgs, ctx: ToolContext) -> dict[str, Any]:
        if (args.text is None) == (args.path is None):
            return ExplainLogOutput(error=problem(
                "need_text_or_path", "请只提供 text（粘贴的日志）或 path（工作区中的日志文件）其中之一。"
            )).model_dump()
        notes: list[str] = []
        output = ExplainLogOutput()
        if args.text is not None:
            output.source = "text"
            text = args.text
        else:
            output.source = "file"
            path, issue = normalize_workspace_path(args.path or "")
            if issue is not None or path is None:
                output.error = issue
                return output.model_dump()
            output.path = path
            if path.lower().endswith(_BINARY_SUFFIXES):
                output.error = problem("not_text", _NOT_TEXT.format(path=path))
                return output.model_dump()
            read, issue = read_workspace_file(ctx, path, LOG_READ_MAX_BYTES, suffixes=LOG_SUFFIXES)
            if issue is not None or read is None:
                output.error = issue
                return output.model_dump()
            text, encoding = decode_log_bytes(read.data)
            output.encoding = encoding
            output.bytes_read = len(read.data)
            output.file_truncated = read.truncated
            if _looks_binary(text):
                output.error = problem("not_text", _NOT_TEXT.format(path=path))
                return output.model_dump()
            if read.truncated:
                notes.append(
                    f"文件超过 {mib(read.limit)}，只分析了开头部分；结尾处的错误可能不在结果中，"
                    "可以请学生把出错前后的几十行贴出来。"
                )
        report = explain(text, max_matches=args.max_matches)
        output.summary = report["summary"]
        output.matches = report["matches"]
        output.omitted = report["omitted"]
        output.first_error = report["first_error"]
        output.detected = report["detected"]
        if not output.matches and output.first_error is None:
            notes.append("没有识别出已知的错误或警告；请确认日志包含出错时的完整输出（不只是最后的总结行）。")
        if any(item.get("related_cards") for item in output.matches):
            notes.append("related_cards 中的排障卡片可以用 course_docs_read 读取完整说明。")
        output.notes_zh = notes
        result = output.model_dump()
        _fit_explain(result)
        if result["omitted"]:
            result["notes_zh"].append(f"还有 {result['omitted']} 类消息没有列出（按严重程度排在后面）。")
        return result


TOOLS = (ExplainLogTool,)
