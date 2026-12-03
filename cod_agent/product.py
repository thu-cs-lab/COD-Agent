"""COD-Agent: the Computer Organization lab troubleshooting tutor as a workbench product."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path
from typing import Any

from agent_libos.api.tui.product import (
    ProductCommand, ProductUI, TurnFinished, TurnInput, TurnResources, WorkbenchProduct,
)

from cod_agent import PRODUCT_NAME, __version__
from cod_agent import config as cod_config
from cod_agent.image import register_tutor_image
from cod_agent.labs import LABS, ProjectState, lab as find_lab
from cod_agent.paths import SCRATCH_DIR, USAGE_LOG
from cod_agent.settings import Settings
from cod_agent.tools import course_shell_grants, register_course_tools
from cod_agent.usage_log import ProductPathError, append_turn, ensure_product_dir, export_report, read_entries

_LOG = logging.getLogger(__name__)

WORDMARK = (
    "  ____ ___  ____        _                    _   ",
    " / ___/ _ \\|  _ \\      / \\   __ _  ___ _ __ | |_ ",
    "| |  | | | | | | |___ / _ \\ / _` |/ _ \\ '_ \\| __|",
    "| |__| |_| | |_| |___/ ___ \\ (_| |  __/ | | | |_ ",
    " \\____\\___/|____/   /_/   \\_\\__, |\\___|_| |_|\\__|",
    "                            |___/                ",
)

COMMANDS = (
    ProductCommand("/lab", "Choose the lab you are working on", "选择当前实验", leader_key="e",
                   suggested=True, takes_argument=True),
    ProductCommand("/doctor", "Check the lab toolchain and the model connection", "检查实验工具链和模型连接",
                   leader_key="c", suggested=True),
    ProductCommand("/report", "Export the AI-usage record for your lab report", "导出 AI 使用记录（写实验报告用）",
                   leader_key="u", suggested=True),
    ProductCommand("/setup", "Configure the model provider and API key", "配置模型服务和 API Key", leader_key="k"),
    ProductCommand("/docs", "Download or refresh the course documentation index", "下载或更新课程文档索引"),
    ProductCommand("/policy", "What the tutor does and does not do", "助手能做什么、不能做什么"),
)


def _timestamp(value: str | None) -> float | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


class CodAgentProduct(WorkbenchProduct):
    name = PRODUCT_NAME
    commands = COMMANDS
    host_llm_profiles = False  # the model comes from `cod-agent setup` only

    def __init__(self, workspace: Path, settings: Settings, *, language: str | None = None) -> None:
        self.workspace = Path(workspace).resolve()
        self.settings = settings
        self.language = language or settings.language
        self.state = ProjectState(self.workspace)
        self._docs_status: str | None = None
        self.refresh_docs_status()

    # -- presentation ---------------------------------------------------------
    def home_title(self) -> list[str] | None:
        return list(WORDMARK)

    def home_text(self, chinese: bool) -> str | None:
        lab = find_lab(self.state.lab)
        if chinese:
            current = f"当前实验：{lab.title}" if lab else "还没有选择实验：输入 /lab 选择"
            return (
                f"计组实验排障助手 {__version__} · {current}\n"
                "描述现象、贴上报错或日志，或用 @文件 引用代码；助手帮你定位原因、解释原理，不代写实验代码。\n"
                "/lab 选择实验 · /doctor 检查环境 · /report 导出 AI 使用记录 · /policy 使用规则 · /help 全部命令"
            )
        current = f"Lab: {lab.id}" if lab else "No lab selected: use /lab"
        return (
            f"COD lab troubleshooting tutor {__version__} · {current}\n"
            "Describe the symptom, paste the error or log, or reference code with @file. "
            "The tutor locates causes and explains them; it does not write your lab code.\n"
            "/lab choose lab · /doctor check tools · /report export AI-usage record · /policy rules · /help"
        )

    def trust_detail(self, chinese: bool) -> str | None:
        if chinese:
            return (
                "信任后，COD-Agent 的助手可以：\n"
                "· 只读本目录下的文件（你的实验代码、日志、波形）；\n"
                f"· 只在 {SCRATCH_DIR}/ 中写入诊断文件（测试平台副本、仿真产物、笔记）；\n"
                "· 运行固定形式的仿真和检查命令（iverilog/vvp/verilator 等），输出只写到上述目录；\n"
                f"· 不会修改你的实验代码，也不会提交或推送。你的提问和助手回答会记录到 {USAGE_LOG}，"
                "用于实验报告中的 AI 使用说明。\n"
                "提问内容和助手读取的文件片段会发送给你配置的模型服务商。"
            )
        return (
            "When trusted, the COD-Agent tutor can read files in this folder, write diagnostic files only under "
            f"{SCRATCH_DIR}/, and run fixed simulation and lint commands whose outputs stay in that folder. "
            f"It never edits your lab code or commits. Questions and answers are recorded in {USAGE_LOG} for "
            "your lab report. Your messages and the file excerpts it reads are sent to your model provider."
        )

    def status_text(self, chinese: bool) -> str | None:
        lab = self.state.lab
        model = self.settings.model.model if self.settings.model else None
        parts = [lab or ("未选实验" if chinese else "no lab")]
        parts.append(model or ("未配置模型" if chinese else "no model"))
        return " · ".join(parts)

    def missing_model_hint(self, chinese: bool) -> str | None:
        if chinese:
            return "还没有配置模型或 API Key：输入 /setup 配置（界面会暂时退出运行设置向导），或退出后运行 cod-agent setup。"
        return "No model or API key configured: type /setup (the screen closes for the setup wizard) or run cod-agent setup."

    # -- runtime composition ------------------------------------------------
    def on_runtime_open(self, runtime: Any) -> None:
        register_course_tools(runtime)
        result = register_tutor_image(runtime)
        _LOG.info("tutor image %s", result)

    def trusted(self, runtime: Any) -> None:
        ensure_product_dir(self.workspace)

    def turn_manifest(self, resources_: TurnResources) -> dict[str, Any] | None:
        work = resources_.directory(SCRATCH_DIR)
        grants = [
            resources_.grant(resources_.human, "write"),
            resources_.grant(resources_.workspace, "read"),
            resources_.grant(work, "read", "write", "delete"),
            resources_.grant(resources_.git, "read", "diff"),
            *course_shell_grants(resources_),
        ]
        return {"authorized_capabilities": grants, "approval_policy": {"requestable_capabilities": []}}

    def turn_context(self) -> str | None:
        lab = find_lab(self.state.lab)
        lines = [
            "Course: Tsinghua Computer Organization (计算机组成原理), autumn 2026; Thinpad lab-2024 template; RV32I.",
            f"Today: {datetime.now().strftime('%Y-%m-%d')}.",
        ]
        if lab:
            lines.append(f"Selected lab: {lab.id} - {lab.title} ({lab.url}). Prefer lab_guide(lab=\"{lab.id}\") "
                         "for its known issues.")
        else:
            lines.append("Selected lab: none (the user can choose one with /lab); infer it from the question.")
        if self._docs_status:
            lines.append(self._docs_status)
        return "\n".join(lines)

    def owns_image(self, image_id: str) -> bool:
        # Every COD-Agent version registers its own "cod-tutor:<version>" image.
        prefix = cod_config.TUTOR_IMAGE_ID.partition(":")[0] + ":"
        return image_id.startswith(prefix) and image_id != cod_config.TUTOR_IMAGE_ID

    def _model_fields(self) -> dict[str, Any]:
        model = self.settings.model
        return {"provider": model.provider if model else None, "model": model.model if model else None}

    def on_turn_input(self, record: TurnInput) -> None:
        # Logged when sent: an unretained question may not survive a restart of its turn.
        entry: dict[str, Any] = {"kind": "input" if record.kind == "message" else "clarification",
                                 "session": record.session_id, "turn": record.turn_id, "at": record.submitted_at,
                                 **self._model_fields(), "lab": self.state.lab}
        if record.kind == "message":
            entry["question"] = record.text
        else:
            entry.update(prompt=record.prompt, answer=record.text or None, declined=record.kind == "decline")
        append_turn(self.workspace, entry)

    def _asked(self, turn_id: str) -> str:
        return "\n\n".join(entry["question"] for entry in read_entries(self.workspace)
                            if entry.get("kind") == "input" and entry.get("turn") == turn_id
                            and isinstance(entry.get("question"), str) and entry["question"])

    def on_turn_finished(self, record: TurnFinished) -> None:
        question = self._asked(record.turn_id) or record.user_text
        if not question and not record.outputs:
            return
        append_turn(self.workspace, {
            "kind": "turn",
            "session": record.session_id,
            "turn": record.turn_id,
            "status": record.status,
            "started_at": record.started_at,
            "finished_at": record.finished_at,
            "provider": self.settings.model.provider if self.settings.model else None,
            "model": record.model,
            "lab": self.state.lab,
            "question": question or None,
            "answer": "\n\n".join(record.outputs),
            "files_written": sorted(set(record.patch_paths) | set(self._scratch_writes(record))),
            "usage": record.usage,
        })

    _SCRATCH_SKIP = ("build", "run")
    _SCRATCH_SUFFIXES = frozenset({".v", ".sv", ".vh", ".svh", ".s", ".S", ".c", ".h", ".md", ".txt", ".py",
                                   ".tcl", ".xdc", ".mem", ".coe", ".json", ".ld", ".mk"})

    def _scratch_writes(self, record: TurnFinished, *, limit: int = 50) -> list[str]:
        """Text files under the scratch folder modified during the turn (build/run outputs excluded).

        ``.cod-agent/`` is ignored by Git, so turn patches never show these files.
        """
        start, end = _timestamp(record.started_at), _timestamp(record.finished_at)
        root = self.workspace / SCRATCH_DIR
        if start is None or not root.is_dir():
            return []
        found: list[str] = []
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            if relative.parts[0] in self._SCRATCH_SKIP or path.suffix not in self._SCRATCH_SUFFIXES:
                continue
            try:
                info = path.lstat()
            except OSError:
                continue
            if not path.is_file() or info.st_mtime < start - 1 or (end is not None and info.st_mtime > end + 5):
                continue
            found.append(path.relative_to(self.workspace).as_posix())
            if len(found) >= limit:
                break
        return found

    # -- commands -------------------------------------------------------------
    def refresh_docs_status(self) -> None:
        try:
            from cod_agent.docs_index import DocsIndex
            status = DocsIndex().status()
        except Exception:  # noqa: BLE001 - optional component
            self._docs_status = None
            return
        fetched = getattr(status, "fetched_at", None) if not isinstance(status, dict) else status.get("fetched_at")
        if fetched:
            self._docs_status = (f"Course docs index: cached (from the course site, {str(fetched)[:10]}); "
                                 "course_docs_search covers it.")
        else:
            self._docs_status = ("Course docs index: not on this computer; course_docs_search covers the packaged "
                                 "troubleshooting cards only (the user can run /docs).")

    def run_command(self, ui: ProductUI, name: str, argument: str) -> None:
        handler = {
            "/lab": self._lab, "/doctor": self._doctor, "/report": self._report, "/setup": self._setup,
            "/docs": self._docs, "/policy": self._policy,
        }.get(name)
        if handler is not None:
            handler(ui, argument.strip())

    def _lab(self, ui: ProductUI, argument: str) -> None:
        def choose(lab_id: str | None) -> None:
            if not lab_id:
                return
            try:
                self.state.set_lab(None if lab_id == "none" else lab_id)
            except ProductPathError as exc:
                ui.notify_text(str(exc), error=True)
                return
            chosen = find_lab(self.state.lab)
            ui.notify_text(ui.t(f"Lab set to {chosen.id}" if chosen else "Lab cleared",
                                f"当前实验：{chosen.title}" if chosen else "已清除当前实验"))
            ui.refresh_product()

        if argument:
            key = argument.lower()
            if find_lab(key) is None:
                ui.notify_text(ui.t(f"Unknown lab: {argument}", f"没有这个实验：{argument}"), error=True)
                return
            choose(key)
            return
        choices = [(item.id, f"{item.id:<5} {item.title} — {item.summary}") for item in LABS]
        choices.append(("none", ui.t("No specific lab", "不指定实验")))
        ui.pick_choice(ui.t("Choose the current lab", "选择当前实验"), choices, choose,
                       detail=ui.t("The tutor uses it as context.", "助手会把它作为排障的背景。"),
                       current=self.state.lab)

    def _doctor(self, ui: ProductUI, argument: str) -> None:
        from cod_agent.doctor import run_doctor

        ui.notify_text(ui.t("Checking tools and model…", "正在检查工具链和模型连接…"))
        ui.run_background(lambda: run_doctor(self.workspace, self.settings, live_model=True),
                          lambda report: ui.show_text(ui.t("Environment check", "环境检查"), report))

    def _report(self, ui: ProductUI, argument: str) -> None:
        lab = argument.lower() or None
        if lab is not None and find_lab(lab) is None:
            ui.notify_text(ui.t(f"Unknown lab: {argument}", f"没有这个实验：{argument}"), error=True)
            return
        try:
            report = export_report(self.workspace, lab=lab)
        except ProductPathError as exc:
            ui.notify_text(str(exc), error=True)
            return
        relative = report.path.relative_to(self.workspace).as_posix()
        notice = ui.t(f"Exported {report.turns} turns to {relative}", f"已导出 {report.turns} 轮记录到 {relative}")
        if report.other_labs:
            notice += ui.t(f"; {report.other_labs} turns of other labs were left out (/report without a lab "
                           "exports everything)",
                           f"；另有 {report.other_labs} 轮属于其他实验，未导出（/report 不带实验即可导出全部）")
        ui.notify_text(notice)
        ui.show_text(ui.t("AI-usage record", "AI 使用记录"), report.path.read_text(encoding="utf-8"))

    def _setup(self, ui: ProductUI, argument: str) -> None:
        ui.request_exit("setup")

    def _docs(self, ui: ProductUI, argument: str) -> None:
        from cod_agent.docs_index import DocsIndex

        ui.notify_text(ui.t("Downloading the course documentation index…", "正在下载课程文档索引…"))

        def done(result: Any) -> None:
            self.refresh_docs_status()
            ok = bool(getattr(result, "ok", False))
            ui.notify_text(result.describe(chinese=ui.chinese), error=not ok)

        ui.run_background(lambda: DocsIndex().update(), done)

    def _policy(self, ui: ProductUI, argument: str) -> None:
        try:
            text = resources.files("cod_agent").joinpath("knowledge", "policy.md").read_text(encoding="utf-8")
        except (FileNotFoundError, OSError):
            text = ui.t("Policy text is missing from this installation.", "安装包中缺少使用规则文本。")
        if text.startswith("---"):
            end = text.find("\n---", 3)
            if end != -1:
                text = text[end + 4:].lstrip()
        ui.show_text(ui.t("How to use the tutor", "使用规则"), text)
