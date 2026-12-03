"""Host-side environment report for ``cod-agent doctor`` and the /doctor command."""

from __future__ import annotations

import os
import platform
import shutil
import sys
from pathlib import Path

from cod_agent import PRODUCT_NAME, __version__
from cod_agent.modelcheck import check_model
from cod_agent.settings import Settings, load_api_key, mask_key

# Minimal fallback probes when the toolchain analysis module is unavailable.
_FALLBACK_TOOLS = (
    ("iverilog", "Icarus Verilog（lab2–lab5 仿真）"),
    ("verilator", "Verilator（lab3 仿真、Lint）"),
    ("qemu-system-riscv32", "QEMU（lab1、监控程序）"),
    ("riscv64-unknown-elf-gcc", "RISC-V GCC"),
    ("make", "make"),
    ("git", "git"),
)


def _libos_version() -> str:
    try:
        from importlib.metadata import version

        return version("agent-libos")
    except Exception:  # noqa: BLE001
        return "?"


def _toolchain_section(workspace: Path) -> list[str]:
    try:
        from cod_agent.analysis import toolchain
    except ImportError:
        toolchain = None
    report = getattr(toolchain, "host_report", None) if toolchain is not None else None
    if callable(report):
        try:
            text = report(workspace)
        except Exception as exc:  # noqa: BLE001 - keep the rest of the report
            return [f"工具链检查出错：{type(exc).__name__}: {exc}"]
        return [text.rstrip()]
    lines = ["工具链："]
    for exe, label in _FALLBACK_TOOLS:
        found = shutil.which(exe)
        lines.append(f"  {'✓' if found else '✗'} {label}：{found or '未找到'}")
    return lines


def _docs_section() -> list[str]:
    try:
        from cod_agent.docs_index import DocsIndex

        status = DocsIndex().status()
    except Exception:  # noqa: BLE001
        return ["课程文档索引：不可用"]
    fetched = status.get("fetched_at") if isinstance(status, dict) else getattr(status, "fetched_at", None)
    if fetched:
        return [f"课程文档索引：已缓存（{str(fetched)[:10]} 从课程网站获取）"]
    return ["课程文档索引：未导入（重新运行安装包里的安装程序，或运行 cod-agent docs update，或在界面里输入 /docs）"]


def run_doctor(workspace: Path, settings: Settings, *, live_model: bool = True) -> str:
    workspace = Path(workspace).resolve()
    lines = [
        f"{PRODUCT_NAME} {__version__}（agent-libos {_libos_version()}）",
        f"系统：{platform.system()} {platform.release()} · Python {sys.version.split()[0]}",
        f"项目目录：{workspace}",
        "",
        "模型：",
    ]
    if settings.model is None:
        lines.append("  ✗ 尚未配置：运行 cod-agent setup")
    else:
        model = settings.model
        key = load_api_key(model.provider) or os.environ.get("COD_AGENT_API_KEY")
        lines.append(f"  服务地址：{model.base_url}")
        lines.append(f"  模型：{model.model} · 上下文窗口：{model.context_window} · Key：{mask_key(key)}")
        if live_model:
            result = check_model(settings.model, key)
            lines.append(f"  {'✓' if result.ok else '✗'} {result.message}")
    proxies = [name for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy") if os.environ.get(name)]
    if proxies:
        lines.append(f"  已设置代理环境变量：{', '.join(proxies)}")
    lines.append("")
    lines.extend(_toolchain_section(workspace))
    lines.append("")
    lines.extend(_docs_section())
    return "\n".join(lines) + "\n"
