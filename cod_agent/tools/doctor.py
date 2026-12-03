"""Environment check tool: ``env_check``.

Runs the toolchain version probes from ``cod_agent.analysis.toolchain`` through
``ctx.runtime.shell.run`` (one exact, Host-issued authority rule per probe in
``shell_grants``) and inspects the project through filesystem primitives.  A
probe that is missing, not granted or would need approval is reported as
"未找到/不可用" instead of prompting the student.  Git is checked through the
typed Git primitive (the shell refuses raw ``git`` argv).  Vivado is searched
on the safe ``PATH`` only; the Host ``cod-agent doctor`` command also searches
the usual install folders.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agent_libos.models.exceptions import CapabilityDenied, GitError, ResourceLimitExceeded
from agent_libos.tools.base import SyncAgentTool, ToolContext, ToolPolicy
from cod_agent.analysis import toolchain as tc
from cod_agent.tools.hdl import Workspace, missing_executable

PROBE_TIMEOUT_MAX_S = 15.0
VIVADO_TIMEOUT_MAX_S = 25.0
GIT_SPEC = next(spec for spec in tc.PROBE_SPECS if spec.key == "git")
# Probes that run through the shell primitive (raw git argv is refused there).
SHELL_PROBES: tuple[tc.ProbeSpec, ...] = tuple(spec for spec in tc.PROBE_SPECS if spec.key != "git")
_GIT_VERSION = re.compile(r"(\d+(?:\.\d+)+)")
_TAGS = ["cod-agent", "course", "environment"]
_POLICY = ToolPolicy(
    side_effects=False, idempotent=True,
    declared_permissions={"filesystem.read", "git.read", "shell.execute"},
    timeout_s=sum(spec.timeout for spec in tc.PROBE_SPECS) + 30,
)


def probe_resource(executable: str) -> str:
    """``shell:`` resource for a bare executable name, as the shell primitive names it."""

    name = executable.strip().casefold()
    for suffix in (".exe", ".cmd", ".bat", ".com", ".ps1"):
        if name.endswith(suffix):
            return f"shell:{name[: -len(suffix)]}"
    return f"shell:{name}"


def probe_authority(specs: Sequence[tc.ProbeSpec] = SHELL_PROBES) -> list[tuple[str, list[dict[str, Any]]]]:
    """One exact-argv allow rule per probe, grouped by executable resource."""

    grouped: dict[str, list[dict[str, Any]]] = {}
    for spec in specs:
        limit = VIVADO_TIMEOUT_MAX_S if spec.key == "vivado" else PROBE_TIMEOUT_MAX_S
        grouped.setdefault(probe_resource(spec.argv[0]), []).append({
            "rule_id": f"cod.env.{spec.key}",
            "operation": "shell.run",
            "effect": "allow",
            "risk": "harmless",
            "conditions": {"argv": list(spec.argv), "match": "exact", "cwd": ".", "timeout_max_s": limit},
            "description": f"version probe: {' '.join(spec.argv)}",
        })
    return list(grouped.items())


def shell_grants(resources: Any) -> list[dict[str, Any]]:
    """Host-issued, non-delegable capabilities for the env_check version probes."""

    return [
        resources.grant(resource, "execute", constraints={"authority_rules": rules})
        for resource, rules in probe_authority()
    ]


class RuntimeProbeRunner:
    """``toolchain.Runner`` over ``ctx.runtime.shell``; never asks for approval."""

    def __init__(self, ctx: ToolContext) -> None:
        if ctx.runtime is None:
            raise RuntimeError("course tools need a runtime")
        self.shell = ctx.runtime.shell
        self.pid = ctx.pid

    def run(self, argv: Sequence[str], timeout: float, cwd: str | None = None) -> tuple[int, str, str]:
        command = [str(item) for item in argv]
        try:
            decision = self.shell.authorize_operation(
                self.pid, command, self.shell.resource_for(command), timeout=float(timeout), cwd=".",
                adapter="shell", primitive="runtime.shell.run", operation="shell.run",
                authority_operation="shell.run", include_timeout_in_authority=True,
            )
        except CapabilityDenied as exc:
            raise PermissionError("未获授权") from exc
        if decision.ask_human or not decision.allowed:
            raise PermissionError("未获授权（env_check 不会请求人工批准）")
        try:
            result = self.shell.run(self.pid, command, timeout=float(timeout), cwd=".")
        except CapabilityDenied as exc:
            raise PermissionError("未获授权") from exc
        except (TimeoutError, ResourceLimitExceeded):
            raise
        except Exception as exc:  # noqa: BLE001 - classify the provider failure
            if missing_executable(exc):
                raise FileNotFoundError(command[0]) from exc
            raise
        return result.returncode, result.stdout or "", result.stderr or ""


def git_probe(ctx: ToolContext, skip_reason: str | None = None) -> tuple[tc.ProbeResult, list[tc.Finding]]:
    """Git availability through the typed Git primitive (``repository_info``)."""

    def result(status: str, version: str | None = None, detail: str = "") -> tc.ProbeResult:
        return tc.ProbeResult(GIT_SPEC.key, GIT_SPEC.label, status, version=version, detail=detail,
                              command="git_repository_info")

    if skip_reason:
        return result("missing", detail=skip_reason), []
    git = getattr(ctx.runtime, "git", None)
    if git is None:
        return result("unavailable", detail="不可用：运行时没有 Git 接口"), []
    try:
        info = git.repository_info(ctx.pid)
    except CapabilityDenied:
        return result("unavailable", detail="不可用：未获授权"), []
    except GitError as exc:
        if exc.code == "git_unavailable":
            return result("missing", detail="未找到"), []
        if exc.code == "not_repository":
            return result("found", detail="已安装；当前目录不是 Git 仓库"), [tc.Finding(
                "project-not-git", "info", "当前目录不是 Git 仓库",
                "实验代码要通过 Git 提交到课程 GitLab；从压缩包解压的工程不能直接提交。",
                "用 git clone 获取自己的实验仓库，在克隆出的目录中工作")]
        if exc.code == "unsupported_git_version":
            return result("error", detail="Git 版本太旧"), []
        return result("error", detail=f"{exc.code}"), []
    except Exception as exc:  # noqa: BLE001 - one broken probe must not hide the rest
        return result("error", detail=type(exc).__name__), []
    match = _GIT_VERSION.search(str(getattr(info, "git_version", "") or ""))
    return result("found", version=match.group(1) if match else None, detail="可用"), []


class EnvCheckArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_vivado: bool = Field(default=True, description="Also probe `vivado -version` (can take ~20 s).")
    check_project: bool = Field(default=True, description="Also check the thinpad_top project layout and .xpr.")


class EnvCheckOutput(BaseModel):
    summary: str
    tools: list[dict[str, Any]] = Field(default_factory=list)
    findings: list[dict[str, Any]] = Field(default_factory=list)
    project: dict[str, Any] | None = None
    workspace: str | None = None
    notes: list[str] = Field(default_factory=list)


def _username() -> str:
    return os.environ.get("USERNAME") or os.environ.get("USER") or ""


class EnvCheckTool(SyncAgentTool[EnvCheckArgs]):
    name = "env_check"
    description = (
        "Check the student's lab environment: versions of Icarus Verilog, Verilator, QEMU, RISC-V GCC, make, git, "
        "GTKWave and Vivado, known version pitfalls (GCC >= 12 needs -misa-spec=2.2 for EN_INT/EN_PAGING; lab3 "
        "needs Verilator 5), project path problems (non-ASCII, spaces, cloud-sync folders) and the thinpad_top "
        "project layout (.xpr absolute paths, missing or unlisted files, duplicate modules). Read-only."
    )
    args_schema = EnvCheckArgs
    output_schema = EnvCheckOutput
    policy = _POLICY
    tags = _TAGS

    def run(self, args: EnvCheckArgs, ctx: ToolContext) -> dict[str, Any]:
        system = platform.system()
        notes: list[str] = []
        runner = RuntimeProbeRunner(ctx)
        skip = tc.macos_clt_skip(shutil.which, system=system)
        results = tc.probe_tools(runner, SHELL_PROBES, include_vivado=args.include_vivado, cwd=".", skip=skip)
        git, git_findings = git_probe(ctx, skip(GIT_SPEC))
        position = next((index for index, item in enumerate(results) if item.key == "gtkwave"), len(results))
        results.insert(position, git)
        findings = tc.toolchain_findings(results, system=system)
        findings.extend(git_findings)
        if args.include_vivado and system != "Darwin":
            notes.append("这里只在 PATH 中查找 Vivado；在终端运行 cod-agent doctor 还会搜索常见安装目录")
        root = getattr(ctx.runtime, "workspace_root", None)
        shown: str | None = None
        if root is not None:
            home = str(Path.home())
            findings.extend(tc.workspace_path_findings(str(root), system=system, home=home))
            shown = tc.redact_path(str(root), home)
        else:
            notes.append("没有工作区路径信息，跳过路径检查")
        findings.extend(tc.host_identity_findings(platform.node(), _username()))
        project: dict[str, Any] | None = None
        if args.check_project:
            info, issues = tc.project_findings(Workspace(ctx))
            findings.extend(issues)
            project = info.to_dict()
        found, total = tc.tool_counts(results)
        attention = [item for item in findings if item.severity in {"warning", "error"}]
        errors = sum(1 for item in attention if item.severity == "error")
        summary = f"找到 {found}/{total} 个工具；需要注意 {len(attention)} 项"
        if errors:
            summary += f"（其中 {errors} 项会直接导致失败）"
        return EnvCheckOutput(
            summary=summary,
            tools=[item.to_dict() for item in tc.compact_results(results)],
            findings=[item.to_dict() for item in findings],
            project=project,
            workspace=shown,
            notes=notes,
        ).model_dump()


TOOLS = (EnvCheckTool,)
