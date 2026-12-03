"""Host-written record of AI use, for the lab report's AI-usage statement.

The tutor has no write authority outside ``.cod-agent/work/``, so this log is
written only by the Host.  ``.cod-agent/`` carries its own ``.gitignore`` so the
log never lands in a submission by accident.

Each line is one step of a turn, in order: ``"kind": "input"`` when a message
reaches the tutor, ``"kind": "clarification"`` when the student answers or
declines the tutor's question, and ``"kind": "turn"`` with the answer when the
turn ends.  Lines without ``kind`` (older logs) are turn results.  A question
is recorded when it is sent, so it survives a turn that never finishes.
"""

from __future__ import annotations

import errno
import json
import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cod_agent import PRODUCT_NAME, __version__
from cod_agent.paths import PRODUCT_DIR, REPORTS_DIR, SCRATCH_DIR, USAGE_LOG

LOG_VERSION = 1
GITIGNORE_TEXT = "# COD-Agent 本地文件：诊断产物和 AI 使用记录，不要提交\n*\n"
_STEPS = ("input", "clarification")
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_OPEN_FLAGS = _NOFOLLOW | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)


class ProductPathError(OSError):
    """A file or folder COD-Agent writes in the project is a link or the wrong kind of entry.

    A cloned repository can contain such entries under ``.cod-agent/``: writing
    through a link would append to a file elsewhere (for example a shell
    startup file), so COD-Agent refuses instead.
    """


def _refused(path: Path) -> ProductPathError:
    return ProductPathError(f"{path} 是链接或类型不对，COD-Agent 不会通过它写入；请删除它后重试")


# Windows reparse points that stand for another path (symbolic links, junctions,
# WSL links) carry this "name surrogate" bit.  Others, such as the cloud tags
# OneDrive puts on every file and folder of a synced Desktop or Documents, are
# ordinary entries: refusing them would refuse labs kept there.
_NAME_SURROGATE = 0x20000000


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0) & _NAME_SURROGATE)


def _real_dirs(workspace: Path, relative: str, *, create: bool = True) -> Path:
    """``workspace/relative`` with every component a real folder (created on demand)."""
    current = Path(workspace)
    for part in relative.split("/"):
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if not create:
                raise
            current.mkdir()
            info = current.lstat()
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise _refused(current)
    return current


def _open_file(path: Path, flags: int) -> int:
    """``os.open`` that never follows a link at ``path`` (its folders are checked by the caller)."""
    if not _NOFOLLOW:  # Windows: refuse an existing link or junction first
        try:
            if _is_link(path.lstat()):
                raise _refused(path)
        except FileNotFoundError:
            pass
    try:
        return os.open(path, flags | _OPEN_FLAGS, 0o644)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EMLINK):
            raise _refused(path) from exc
        raise


# Entries COD-Agent itself writes under .cod-agent/, and whether each is a folder.
_PRODUCT_ENTRIES = ((".gitignore", False), ("ai-usage.jsonl", False), ("state.json", False), ("reports", True),
                    ("work", True), ("home", True))


def product_dir_problems(workspace: Path) -> list[str]:
    """Links or wrong-kind entries where COD-Agent writes; checks only, creates nothing."""
    root = Path(workspace) / PRODUCT_DIR
    entries = [(root, True)] + [(root / name, folder) for name, folder in _PRODUCT_ENTRIES]
    problems = []
    for path, folder in entries:
        try:
            info = path.lstat()
        except FileNotFoundError:
            if path == root:
                return []
            continue
        if _is_link(info) or stat.S_ISDIR(info.st_mode) != folder or not (folder or stat.S_ISREG(info.st_mode)):
            problems.append(str(_refused(path)))
            if path == root:
                break
    return problems


def ensure_product_dir(workspace: Path) -> Path:
    """Create ``.cod-agent/`` with a catch-all ``.gitignore`` and the scratch folder."""
    root = _real_dirs(workspace, PRODUCT_DIR)
    try:
        fd = _open_file(root / ".gitignore", os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    except FileExistsError:
        pass  # an existing entry is left alone; O_EXCL never writes through a link
    else:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(GITIGNORE_TEXT)
    _real_dirs(workspace, SCRATCH_DIR)
    return root


def append_turn(workspace: Path, entry: dict[str, Any]) -> Path:
    """Append one log line (a turn result, or an input or clarification step)."""
    ensure_product_dir(workspace)
    path = Path(workspace) / USAGE_LOG
    line = json.dumps({"v": LOG_VERSION, "tool": f"{PRODUCT_NAME} {__version__}", **entry}, ensure_ascii=False)
    fd = _open_file(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return path


def read_entries(workspace: Path) -> Iterator[dict[str, Any]]:
    try:
        _real_dirs(workspace, PRODUCT_DIR, create=False)
        fd = _open_file(Path(workspace) / USAGE_LOG, os.O_RDONLY)
    except FileNotFoundError:
        return
    handle = os.fdopen(fd, encoding="utf-8")
    with handle:
        for raw in handle:
            raw = raw.strip()
            if not raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield entry


@dataclass
class _Turn:
    steps: list[dict[str, Any]] = field(default_factory=list)  # inputs and clarifications, in order
    result: dict[str, Any] | None = None

    @property
    def lab(self) -> str | None:
        for entry in ([self.result] if self.result else []) + self.steps:
            if entry.get("lab"):
                return str(entry["lab"])
        return None

    @property
    def model(self) -> str | None:
        for entry in ([self.result] if self.result else []) + self.steps:
            if entry.get("model"):
                return str(entry["model"])
        return None


def _turns(entries: list[dict[str, Any]]) -> list[_Turn]:
    """Group log lines by turn, in the order each turn first appears."""
    turns: dict[str, _Turn] = {}
    for index, entry in enumerate(entries):
        key = entry.get("turn")
        if not isinstance(key, str) or not key:
            key = f"\0line {index}"
        kind = entry.get("kind", "turn")
        if kind in _STEPS:
            turns.setdefault(key, _Turn()).steps.append(entry)
        elif kind == "turn":
            turns.setdefault(key, _Turn()).result = entry
    return list(turns.values())


@dataclass(frozen=True)
class _Selection:
    turns: list[_Turn]
    other_labs: int  # turns of other labs left out
    unlabelled: int  # included turns recorded without a lab


def _select(entries: list[dict[str, Any]], lab: str | None) -> _Selection:
    turns = _turns(entries)
    if lab is None:
        return _Selection(turns, 0, 0)
    # A turn asked before choosing a lab may belong to this one: keep it, marked.
    selected = [turn for turn in turns if turn.lab in (lab, None)]
    return _Selection(selected, len(turns) - len(selected), sum(turn.lab is None for turn in selected))


def _local_time(value: str | None) -> str:
    if not value:
        return "?"
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone().strftime("%Y-%m-%d %H:%M")


def _quote(text: str) -> str:
    lines = (text or "").strip().splitlines() or [""]
    return "\n".join("> " + line if line else ">" for line in lines)


def _block(title: str, text: str) -> list[str]:
    return [f"**{title}**", "", _quote(text), ""]


def _render_turn(number: int, turn: _Turn) -> list[str]:
    result = turn.result or {}
    first = turn.steps[0] if turn.steps else {}
    out = [f"## 第 {number} 轮 · {_local_time(result.get('finished_at') or result.get('started_at') or first.get('at'))}",
           ""]
    meta = [f"模型：{turn.model or '未知'}", f"实验：{turn.lab or '未标注实验'}"]
    if turn.result is None:
        meta.append("状态：未完成（没有收到回答）")
    elif result.get("status") and result.get("status") not in {"awaiting_input", "exited"}:
        meta.append(f"状态：{result['status']}")
    out += ["；".join(meta), ""]
    questions = 0
    if not any(step.get("kind") == "input" for step in turn.steps):
        out += _block("提问", result.get("question") or "（这一轮的提问没有保存下来）")
        questions = 1
    for step in turn.steps:
        if step.get("kind") == "input":
            # Messages sent while the tutor was still working add to the question.
            out += _block("补充提问" if questions else "提问", step.get("question") or "")
            questions += 1
            continue
        reply = step.get("answer") or ("（你选择了不回答）" if step.get("declined") else "（空白回答）")
        out += _block("助手追问", step.get("prompt") or "") + _block("你的回答", reply)
    out += _block("助手回答", result.get("answer") or "（本轮没有输出回答）")
    files = result.get("files_written") or []
    if files:
        out.append("助手写入的诊断文件（均在 .cod-agent/work/ 下，不属于提交内容）：" + "、".join(f"`{f}`" for f in files))
        out.append("")
    return out


def render_markdown(entries: list[dict[str, Any]], *, lab: str | None = None) -> str:
    return _render(_select(entries, lab), lab)


def _render(selection: _Selection, lab: str | None) -> str:
    selected = selection.turns
    models = sorted({turn.model for turn in selected if turn.model})
    tokens = sum(int(((turn.result or {}).get("usage") or {}).get("total_tokens") or 0) for turn in selected)
    out = [
        "# AI 使用记录（COD-Agent 导出）",
        "",
        f"- 导出时间：{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M')}",
        f"- 工具：{PRODUCT_NAME} {__version__}（排障助手，不代写实验代码）",
        f"- 使用的模型：{', '.join(models) if models else '（无记录）'}",
        f"- 对话轮数：{len(selected)}，模型报告的 token 总数：{tokens}",
    ]
    if lab:
        out.append(f"- 实验：{lab}")
        if selection.unlabelled:
            out.append(f"- 其中 {selection.unlabelled} 轮提问时没有选择实验（标为“未标注实验”），也列在下面。")
        if selection.other_labs:
            out.append(f"- 另有 {selection.other_labs} 轮属于其他实验，没有包含在内；要导出全部记录，"
                       "运行 /report 或 cod-agent report 时不指定实验。")
    out += [
        "",
        "按课程要求，实验报告中需要说明使用的模型、提问（prompt）和得到的结果；如果采纳了 AI 生成的代码，"
        "需要放在单独的 Git 提交中。下面的记录可直接摘录，请删去与本实验无关的部分。",
        "",
    ]
    for number, turn in enumerate(selected, 1):
        out += _render_turn(number, turn)
    return "\n".join(out).rstrip() + "\n"


@dataclass(frozen=True)
class UsageExport:
    """One exported report: its path, the turns it lists and what a lab filter left out."""

    path: Path
    turns: int
    other_labs: int = 0
    unlabelled: int = 0


def export_report(workspace: Path, *, lab: str | None = None) -> UsageExport:
    entries = list(read_entries(workspace))
    ensure_product_dir(workspace)
    directory = _real_dirs(workspace, REPORTS_DIR)
    name = f"ai-usage-{datetime.now().strftime('%Y%m%d-%H%M%S')}{'-' + lab if lab else ''}.md"
    path = directory / name
    selection = _select(entries, lab)
    with os.fdopen(_open_file(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), "w", encoding="utf-8") as handle:
        handle.write(_render(selection, lab))
    return UsageExport(path, len(selection.turns), selection.other_labs, selection.unlabelled)


def export_markdown(workspace: Path, *, lab: str | None = None) -> tuple[Path, int]:
    report = export_report(workspace, lab=lab)
    return report.path, report.turns
