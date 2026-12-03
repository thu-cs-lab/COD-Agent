"""Toolchain probes, project checks and HDL simulation plans for COD-Agent.

Pure helpers shared by the Host ``cod-agent doctor`` report and the course
tools.  Nothing here touches the Agent libOS runtime: callers pass a ``Runner``
for version probes and a ``FileView`` for workspace reads.  ``HostRunner`` and
``HostFileView`` use ``subprocess``/``pathlib`` directly and exist only for the
Host CLI; course tools adapt runtime primitives to the same two protocols.

Student-facing text (findings, hints) is Simplified Chinese.  Paths shown to
the model or printed in reports never contain the user's home directory,
user name or host name.
"""

from __future__ import annotations

import dataclasses
import math
import os
import platform
import re
import shutil
import subprocess
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, Protocol

from cod_agent.analysis.hdl_params import parameter_findings
from cod_agent.paths import BUILD_DIR, PRODUCT_DIR, RUN_DIR, SCRATCH_DIR

# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------

SEVERITIES = ("ok", "info", "warning", "error")


@dataclass(frozen=True)
class Finding:
    """One diagnosis with a Chinese title, detail and suggested fix."""

    id: str
    severity: str
    title: str
    detail: str = ""
    fix: str = ""
    evidence: str = ""

    def to_dict(self) -> dict[str, str]:
        return dataclasses.asdict(self)


def worst_severity(findings: Iterable[Finding]) -> str:
    rank = {name: index for index, name in enumerate(SEVERITIES)}
    worst = "ok"
    for item in findings:
        if rank.get(item.severity, 0) > rank[worst]:
            worst = item.severity
    return worst


# ---------------------------------------------------------------------------
# Command runner protocol (version probes)
# ---------------------------------------------------------------------------


class Runner(Protocol):
    """Runs one command.

    ``run`` returns ``(exit_code, stdout, stderr)``.  It raises
    ``FileNotFoundError`` when the executable is missing, ``PermissionError``
    when the command is not permitted and ``TimeoutError`` on timeout.
    """

    def run(self, argv: Sequence[str], timeout: float, cwd: str | None = None) -> tuple[int, str, str]: ...


def _windows() -> bool:
    return os.name == "nt"


class HostRunner:
    """``subprocess`` runner used only by the Host ``cod-agent doctor`` command.

    Course tools never use it: they run commands through ``runtime.shell``.
    ``extra_dirs`` maps an executable name to additional directories searched
    after ``PATH`` (the typical Vivado install folders).
    """

    def __init__(self, extra_dirs: Mapping[str, Sequence[Path]] | None = None) -> None:
        self.extra_dirs = {key: list(value) for key, value in (extra_dirs or {}).items()}

    def which(self, name: str) -> str | None:
        found = shutil.which(name)
        if found:
            return found
        for directory in self.extra_dirs.get(name, ()):
            for suffix in (".bat", ".exe", ".cmd", "") if _windows() else ("",):
                candidate = Path(directory) / f"{name}{suffix}"
                if candidate.is_file():
                    return str(candidate)
        return None

    def run(self, argv: Sequence[str], timeout: float, cwd: str | None = None) -> tuple[int, str, str]:
        if not argv:
            raise ValueError("empty argv")
        executable = self.which(argv[0])
        if executable is None:
            raise FileNotFoundError(argv[0])
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if _windows() else 0
        try:
            completed = subprocess.run(  # noqa: S603 - fixed probe argv, no shell
                [executable, *argv[1:]],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"{argv[0]} timed out after {timeout:g}s") from exc
        except OSError as exc:  # e.g. "Exec format error" for a wrong-architecture binary
            return 126, "", f"{type(exc).__name__}: {exc}"
        return completed.returncode, completed.stdout or "", completed.stderr or ""


def vivado_install_dirs(system: str | None = None, home: Path | None = None) -> list[Path]:
    """Typical Vivado ``bin`` folders on this Host, course version (2024.2) first."""

    system = system or platform.system()
    candidates: list[Path] = []
    if system == "Windows":
        roots = [Path(f"{drive}:/") for drive in "CDE"]
        patterns = ("Xilinx/Vivado/*/bin", "Xilinx/*/Vivado/bin", "AMDDesignTools/*/Vivado/bin")
    else:
        base_home = home or Path.home()
        roots = [Path("/tools/Xilinx"), Path("/opt/Xilinx"), base_home / "Xilinx", Path("/tools/AMD"), Path("/opt/AMD")]
        patterns = ("Vivado/*/bin", "*/Vivado/bin")
    for root in roots:
        try:
            if not root.is_dir():
                continue
            for pattern in patterns:
                candidates.extend(path for path in root.glob(pattern) if path.is_dir())
        except OSError:
            continue

    def order(path: Path) -> tuple[int, str]:
        text = path.as_posix()
        return (0 if "2024.2" in text else 1, "".join(reversed(text)))

    unique = sorted({path for path in candidates}, key=order)
    return unique


# ---------------------------------------------------------------------------
# Version probes
# ---------------------------------------------------------------------------

_VERSION_TOKEN = re.compile(r"\d+\.\d+(?:\.\d+)?")


def _parse_regex(pattern: str) -> Callable[[str], str | None]:
    compiled = re.compile(pattern)

    def parse(text: str) -> str | None:
        match = compiled.search(text)
        return match.group(1) if match else None

    return parse


def _parse_gcc(text: str) -> str | None:
    for line in text.splitlines():
        if "gcc" in line.lower() or "GCC" in line:
            versions = _VERSION_TOKEN.findall(line)
            if versions:
                return versions[-1]
    return None


@dataclass(frozen=True)
class ProbeSpec:
    key: str
    argv: tuple[str, ...]
    label: str
    purpose: str
    parse: Callable[[str], str | None]
    timeout: float = 10.0
    group: str = ""


GCC_PREFIXES: tuple[str, ...] = (
    "riscv64-unknown-elf-",
    "riscv64-elf-",
    "riscv32-unknown-elf-",
    "riscv-none-elf-",
    "riscv64-linux-gnu-",
)
VIVADO_TIMEOUT_S = 20.0
COURSE_VIVADO = "2024.2"

PROBE_SPECS: tuple[ProbeSpec, ...] = (
    ProbeSpec("iverilog", ("iverilog", "-V"), "Icarus Verilog", "ex0/lab2/lab4/CPU 仿真（hdl_simulate 默认）、Lint",
              _parse_regex(r"Icarus Verilog version (\d+(?:\.\d+)*)")),
    ProbeSpec("vvp", ("vvp", "-V"), "Icarus 运行时 vvp", "运行 Icarus 编译出的仿真",
              _parse_regex(r"Icarus Verilog runtime version (\d+(?:\.\d+)*)")),
    ProbeSpec("verilator", ("verilator", "--version"), "Verilator", "lab3 仿真（需要 5.x）、Lint",
              _parse_regex(r"Verilator (\d+\.\d+)")),
    ProbeSpec("qemu", ("qemu-system-riscv32", "--version"), "QEMU（RISC-V 32 位）", "lab1、在 QEMU 上运行监控程序",
              _parse_regex(r"QEMU emulator version (\d+(?:\.\d+)*)")),
    *(
        ProbeSpec(f"gcc:{prefix}", (f"{prefix}gcc", "--version"), f"RISC-V GCC（{prefix}）",
                  "lab1/lab5 汇编与监控程序编译", _parse_gcc, group="gcc")
        for prefix in GCC_PREFIXES
    ),
    ProbeSpec("make", ("make", "--version"), "GNU Make", "编译监控程序和测试程序",
              _parse_regex(r"GNU Make (\d+(?:\.\d+)*)")),
    ProbeSpec("git", ("git", "--version"), "Git", "提交实验代码",
              _parse_regex(r"git version (\d+(?:\.\d+)*)")),
    ProbeSpec("gtkwave", ("gtkwave", "--version"), "GTKWave", "查看 wave.vcd 波形（可选）",
              _parse_regex(r"GTKWave Analyzer v(\d+(?:\.\d+)*)")),
    ProbeSpec("vivado", ("vivado", "-version"), "Vivado", f"综合、实现、生成比特流（课程要求 {COURSE_VIVADO}）",
              _parse_regex(r"Vivado v(\d{4}\.\d+)"), timeout=VIVADO_TIMEOUT_S),
)


@dataclass(frozen=True)
class ProbeResult:
    key: str
    label: str
    status: str  # found | missing | unavailable | timeout | error
    version: str | None = None
    detail: str = ""
    command: str = ""

    @property
    def found(self) -> bool:
        return self.status == "found"

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


_WRONG_ARCH = re.compile(r"exec format error|cannot execute binary|syntax error: .\)|ELF: not found|not found.*ELF",
                         re.IGNORECASE)


def _first_line(text: str, limit: int = 160) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:limit]
    return ""


def run_probe(runner: Runner, spec: ProbeSpec, *, cwd: str | None = None) -> ProbeResult:
    command = " ".join(spec.argv)
    try:
        code, stdout, stderr = runner.run(spec.argv, spec.timeout, cwd)
    except FileNotFoundError:
        return ProbeResult(spec.key, spec.label, "missing", detail="未找到", command=command)
    except PermissionError as exc:
        return ProbeResult(spec.key, spec.label, "unavailable", detail=f"不可用：{_first_line(str(exc))}",
                           command=command)
    except TimeoutError:
        return ProbeResult(spec.key, spec.label, "timeout", detail=f"{spec.timeout:g} 秒内没有响应", command=command)
    except Exception as exc:  # noqa: BLE001 - one broken probe must not hide the rest
        return ProbeResult(spec.key, spec.label, "error", detail=f"{type(exc).__name__}: {_first_line(str(exc))}",
                           command=command)
    text = f"{stdout}\n{stderr}"
    version = spec.parse(text)
    if version:
        return ProbeResult(spec.key, spec.label, "found", version=version, detail=_first_line(stdout or stderr),
                           command=command)
    detail = _first_line(stderr) or _first_line(stdout) or f"退出码 {code}"
    if _WRONG_ARCH.search(text):
        detail = f"无法执行（可能是其他 CPU 架构的程序）：{detail}"
    return ProbeResult(spec.key, spec.label, "error", detail=detail, command=command)


def probe_tools(
    runner: Runner,
    specs: Sequence[ProbeSpec] = PROBE_SPECS,
    *,
    include_vivado: bool = True,
    cwd: str | None = None,
    skip: Callable[[ProbeSpec], str | None] | None = None,
) -> list[ProbeResult]:
    """Run ``specs``; ``skip`` may return a reason to report a tool as missing without running it."""

    results = []
    for spec in specs:
        if spec.key == "vivado" and not include_vivado:
            continue
        reason = skip(spec) if skip is not None else None
        if reason:
            results.append(ProbeResult(spec.key, spec.label, "missing", detail=reason, command=" ".join(spec.argv)))
            continue
        results.append(run_probe(runner, spec, cwd=cwd))
    return results


_MACOS_CLT_STUBS = frozenset({"git", "make"})
MACOS_CLT_DETAIL = "未安装 Xcode 命令行工具（运行 xcode-select --install 安装）"


def macos_developer_tools_present() -> bool:
    if os.environ.get("DEVELOPER_DIR"):
        return True
    if Path("/Library/Developer/CommandLineTools/usr/bin").is_dir():
        return True
    try:
        return any(Path("/Applications").glob("Xcode*.app/Contents/Developer"))
    except OSError:
        return False


def macos_clt_skip(
    which: Callable[[str], str | None],
    *,
    system: str | None = None,
    developer_tools_present: Callable[[], bool] = macos_developer_tools_present,
) -> Callable[[ProbeSpec], str | None]:
    """Skip ``/usr/bin/git``/``make`` on macOS without the Command Line Tools.

    Those stubs only open the "install developer tools" dialog, so probing
    them would pop up a window instead of printing a version.
    """

    system = system or platform.system()

    def skip(spec: ProbeSpec) -> str | None:
        name = spec.argv[0]
        if system != "Darwin" or name not in _MACOS_CLT_STUBS:
            return None
        resolved = which(name)
        if resolved is None or Path(resolved).parent.as_posix() != "/usr/bin":
            return None
        return None if developer_tools_present() else MACOS_CLT_DETAIL

    return skip


def version_tuple(version: str | None) -> tuple[int, ...]:
    if not version:
        return ()
    parts = []
    for item in version.split("."):
        digits = re.match(r"\d+", item)
        if not digits:
            break
        parts.append(int(digits.group(0)))
    return tuple(parts)


def _by_key(results: Iterable[ProbeResult]) -> dict[str, ProbeResult]:
    return {item.key: item for item in results}


def _absent(result: ProbeResult | None) -> bool:
    """Missing or broken; "unavailable" (not permitted here) is not evidence of absence."""

    return result is not None and result.status in {"missing", "error", "timeout"}


def detected_gcc_prefixes(results: Iterable[ProbeResult]) -> list[tuple[str, str]]:
    """``(prefix, version)`` for every working RISC-V GCC, in probe order."""

    found = []
    for item in results:
        if item.key.startswith("gcc:") and item.found:
            found.append((item.key[4:], item.version or ""))
    return found


def compact_results(results: Sequence[ProbeResult]) -> list[ProbeResult]:
    """Results for display, with the RISC-V GCC prefixes that were not found folded away.

    Once one prefix works the missing prefixes are dropped; when none works they
    become one ``gcc`` row that names the commands tried.  Broken, timed-out or
    not-permitted prefixes stay visible.  ``toolchain_findings`` takes the full list.
    """

    missing = [item for item in results if item.key.startswith("gcc:") and item.status == "missing"]
    if not missing:
        return list(results)
    merged: ProbeResult | None = None
    if not detected_gcc_prefixes(results):
        tried = "、".join(f"{item.key[4:]}gcc" for item in missing)
        merged = ProbeResult("gcc", "RISC-V GCC", "missing", detail=f"未找到（试过 {tried}）")
    folded = {id(item) for item in missing}
    compact: list[ProbeResult] = []
    for item in results:
        if id(item) not in folded:
            compact.append(item)
        elif merged is not None:
            compact.append(merged)
            merged = None
    return compact


def tool_counts(results: Iterable[ProbeResult]) -> tuple[int, int]:
    """``(found, total)`` counting the RISC-V GCC prefixes as one tool."""

    groups: dict[str, bool] = {}
    for item in results:
        group = item.key.partition(":")[0]
        groups[group] = groups.get(group, False) or item.found
    return sum(groups.values()), len(groups)


def _install_hint(tool: str, system: str) -> str:
    hints = {
        "iverilog": {
            "Darwin": "brew install icarus-verilog",
            "Linux": "sudo apt install iverilog（Ubuntu/Debian/WSL）",
            "Windows": "从 bleyer.org/icarus 安装 Icarus Verilog，安装时勾选加入 PATH；或在 WSL 中 sudo apt install iverilog",
        },
        "verilator": {
            "Darwin": "brew install verilator",
            "Linux": "Ubuntu 24.04：sudo apt install verilator（5.x）；更老的发行版请从源码安装 5.x",
            "Windows": "在 WSL（Ubuntu 24.04）中 sudo apt install verilator；Windows 原生环境不推荐",
        },
        "qemu": {
            "Darwin": "brew install qemu",
            "Linux": "sudo apt install qemu-system-misc",
            "Windows": "在 WSL 中 sudo apt install qemu-system-misc，或安装 Windows 版 QEMU 并加入 PATH",
        },
        "gcc": {
            "Darwin": "brew install riscv64-elf-gcc（前缀 riscv64-elf-）",
            "Linux": "sudo apt install gcc-riscv64-unknown-elf",
            "Windows": "在 WSL 中 sudo apt install gcc-riscv64-unknown-elf，或使用课程提供的工具链压缩包",
        },
        "make": {
            "Darwin": "xcode-select --install（或 brew install make）",
            "Linux": "sudo apt install make",
            "Windows": "在 WSL 或 MSYS2 中编译监控程序（pacman -S make）",
        },
        "git": {
            "Darwin": "xcode-select --install（或 brew install git）",
            "Linux": "sudo apt install git",
            "Windows": "安装 Git for Windows（git-scm.com）",
        },
    }
    table = hints.get(tool, {})
    return table.get(system) or table.get("Linux", "")


def toolchain_findings(results: Sequence[ProbeResult], *, system: str | None = None) -> list[Finding]:
    """Turn probe results into findings, including the known version pitfalls."""

    system = system or platform.system()
    found = _by_key(results)
    findings: list[Finding] = []

    icarus, vvp = found.get("iverilog"), found.get("vvp")
    if icarus is not None:
        if icarus.found:
            if vvp is not None and not vvp.found:
                findings.append(Finding(
                    "icarus-vvp-missing", "error", "找到了 iverilog，但没有找到 vvp",
                    "Icarus 编译出的仿真需要 vvp 运行；两者应来自同一次安装。",
                    f"重新安装 Icarus Verilog：{_install_hint('iverilog', system)}"))
            elif version_tuple(icarus.version) and version_tuple(icarus.version) < (11,):
                findings.append(Finding(
                    "icarus-old", "warning", f"Icarus Verilog {icarus.version} 太旧",
                    "老版本对 SystemVerilog（logic、always_ff、typedef、final 等）支持不完整，模板代码和"
                    " hdl_simulate 的辅助模块都可能编译失败。",
                    f"升级到 13：{_install_hint('iverilog', system)}"))
            else:
                findings.append(Finding("icarus-ok", "ok", f"Icarus Verilog {icarus.version} 可用"))
                runtime_version = version_tuple(vvp.version if vvp is not None and vvp.found else icarus.version)
                if runtime_version and runtime_version < (13,):
                    findings.append(Finding(
                        "icarus-no-quiet", "info", f"Icarus Verilog {icarus.version} 的 vvp 不能关闭屏幕输出",
                        "vvp 13 起才有 -q；更早的版本由 hdl_simulate 以兼容方式运行，仿真打印的内容会全部经过助手，"
                        "打印特别多时本轮回答可能被中断。",
                        f"升级到 Icarus Verilog 13（{_install_hint('iverilog', system)}），或减少测试平台中的 $display"))
        elif icarus.status in {"missing", "error", "timeout"}:
            findings.append(Finding(
                "icarus-missing", "warning", "没有可用的 Icarus Verilog（iverilog）",
                "本地仿真（lab0/lab2/lab4 和 CPU 测试平台）默认使用 Icarus。",
                _install_hint("iverilog", system), evidence=icarus.detail))

    verilator = found.get("verilator")
    if verilator is not None:
        if verilator.found:
            if version_tuple(verilator.version) < (5,):
                findings.append(Finding(
                    "verilator-old", "warning", f"Verilator {verilator.version} 太旧",
                    "lab3 仿真需要 Verilator 5 的 --binary --timing（支持测试平台中的 # 延时）；4.x 只能做 Lint。",
                    _install_hint("verilator", system)))
            else:
                findings.append(Finding("verilator-ok", "ok", f"Verilator {verilator.version} 可用"))
        elif verilator.status in {"missing", "error", "timeout"}:
            findings.append(Finding(
                "verilator-missing", "info", "没有可用的 Verilator",
                "lab3 的 lfsr_prng.sv 不能用 Icarus 编译，本地仿真 lab3 需要 Verilator 5；其他实验可以只用 Icarus。",
                _install_hint("verilator", system), evidence=verilator.detail))

    if icarus is not None and icarus.found:
        findings.append(Finding(
            "icarus-lab3", "info", "lab3 不能用 Icarus 仿真",
            "Icarus 无法编译 lab3 的 common/lfsr_prng.sv，所以 lab3 预设使用 Verilator；Icarus 仍可用于其他实验。"))

    qemu = found.get("qemu")
    if _absent(qemu):
        findings.append(Finding(
            "qemu-missing", "info", "没有可用的 qemu-system-riscv32",
            "lab1 以及在 QEMU 上调试监控程序需要它。", _install_hint("qemu", system), evidence=qemu.detail))

    gccs = detected_gcc_prefixes(results)
    broken = [item for item in results if item.key.startswith("gcc:") and item.status == "error"]
    wrong_arch = [item for item in broken if "其他 CPU 架构" in item.detail]
    for item in wrong_arch:
        findings.append(Finding(
            "gcc-wrong-arch", "error", f"{item.key[4:]}gcc 无法运行（架构不匹配）",
            "下载的工具链是其他 CPU 架构（例如 x86_64）的程序，当前系统（例如 aarch64）无法执行，"
            "shell 尝试把它当脚本运行，于是出现 “ELF: not found”“Syntax error” 等错误（课程 FAQ 2023）。",
            f"改用发行版自带的工具链：{_install_hint('gcc', system)}", evidence=item.detail))
    gcc_results = [item for item in results if item.key.startswith("gcc:")]
    if not gccs and not wrong_arch and gcc_results and all(_absent(item) for item in gcc_results):
        findings.append(Finding(
            "gcc-missing", "info", "没有找到 RISC-V GCC 工具链",
            "lab1、lab5 测试程序和监控程序需要 riscv64-unknown-elf-gcc（或其他前缀的同类工具链）。",
            _install_hint("gcc", system)))
    elif gccs:
        prefix, version = gccs[0]
        prefixes = [item[0] for item in gccs]
        if "riscv64-unknown-elf-" not in prefixes:
            findings.append(Finding(
                "gcc-prefix", "info", f"工具链前缀是 {prefix}",
                "监控程序 Makefile 默认 GCCPREFIX=riscv64-unknown-elf-。",
                f"编译时指定前缀：make GCCPREFIX={prefix}"))
        if prefix == "riscv64-linux-gnu-":
            findings.append(Finding(
                "gcc-linux-gnu", "info", "使用的是 riscv64-linux-gnu- 工具链",
                "裸机程序可以使用（课程文档说明这些前缀都可以），但需要 -nostdlib 等选项，监控程序 Makefile 已经带上。"))
        major = version_tuple(version)[:1]
        if major and major[0] >= 12:
            findings.append(Finding(
                "gcc-misa-spec", "warning", f"GCC {version} ≥ 12：编译带中断/页表的监控程序要加 -misa-spec=2.2",
                "GCC 12 起默认使用新版 ISA 规范，CSR 指令（csrr/csrw）和 fence.i 不再属于基础指令集，"
                "EN_INT/EN_PAGING 版本的监控程序会报 “extension `zicsr' required” 一类的汇编错误。",
                f"make GCCPREFIX={prefix} CC='{prefix}gcc -misa-spec=2.2' EN_INT=y EN_PAGING=y"))
        else:
            findings.append(Finding("gcc-ok", "ok", f"RISC-V GCC {version}（{prefix}）可用"))

    make = found.get("make")
    if _absent(make):
        findings.append(Finding("make-missing", "info", "没有找到 make", "编译监控程序和测试程序需要 make。",
                                _install_hint("make", system), evidence=make.detail))
    git = found.get("git")
    if _absent(git):
        findings.append(Finding("git-missing", "warning", "没有找到 git", "提交实验代码需要 git。",
                                _install_hint("git", system), evidence=git.detail))
    gtkwave = found.get("gtkwave")
    if _absent(gtkwave):
        findings.append(Finding(
            "gtkwave-missing", "info", "没有找到 GTKWave（可选）",
            "hdl_simulate 生成的 .cod-agent/work/run/wave.vcd 也可以用 Surfer 或 VS Code 波形插件打开。"))

    vivado = found.get("vivado")
    if system == "Darwin":
        findings.append(Finding(
            "vivado-macos", "info", "macOS 不能安装 Vivado",
            "综合、实现、生成比特流和上板需要 Windows/Linux 上的 Vivado 2024.2，或课程的在线 Vivado / 远程实验平台；"
            "本机可以用 Icarus/Verilator 做仿真和 Lint。"))
    elif vivado is not None:
        if vivado.found and vivado.version != COURSE_VIVADO:
            findings.append(Finding(
                "vivado-version", "warning", f"Vivado 版本是 {vivado.version}，课程只支持 {COURSE_VIVADO}",
                "其他版本打开模板工程会升级 IP（pll_example），提交后 CI 与本地结果可能不一致。",
                f"安装 Vivado {COURSE_VIVADO}（安装路径、计算机名、用户名都不要有中文）"))
        elif vivado.found:
            findings.append(Finding("vivado-ok", "ok", f"Vivado {vivado.version} 可用"))
        elif vivado.status == "timeout":
            findings.append(Finding("vivado-timeout", "info", "Vivado 启动超时",
                                    f"vivado -version 在 {VIVADO_TIMEOUT_S:g} 秒内没有返回。"))
        elif _absent(vivado):
            findings.append(Finding(
                "vivado-missing", "info", f"没有在 PATH 中找到 Vivado {COURSE_VIVADO}",
                "综合、实现和生成比特流需要 Vivado；仿真可以先用 Icarus/Verilator。",
                "如已安装，从 Vivado 的 settings64 脚本或开始菜单的 Vivado 命令行启动，或把 Vivado 的 bin 目录加入 PATH"))
    return findings


# ---------------------------------------------------------------------------
# Paths: privacy-preserving display and Vivado-hostile locations
# ---------------------------------------------------------------------------

_HOME_PREFIX = re.compile(r"^(?:[A-Za-z]:)?[\\/](?:Users|home)[\\/][^\\/]+", re.IGNORECASE)


def redact_path(path: str, home: str | None = None) -> str:
    """Show ``path`` without the user's home folder (``~/...``) or user name."""

    text = str(path)
    if home:
        home_norm = str(home).rstrip("\\/")
        if home_norm and (text == home_norm or text.startswith(home_norm + os.sep) or text.startswith(home_norm + "/")):
            return "~" + text[len(home_norm):].replace("\\", "/")
    replaced = _HOME_PREFIX.sub("~", text)
    return replaced.replace("\\", "/") if replaced != text else text


def _has_non_ascii(text: str) -> bool:
    return any(ord(char) > 127 for char in text)


_CLOUD_MARKERS: tuple[tuple[str, str], ...] = (
    ("onedrive", "OneDrive"),
    ("icloud", "iCloud"),
    ("mobile documents", "iCloud"),
    ("library/cloudstorage", "云盘同步目录"),
    ("dropbox", "Dropbox"),
    ("google drive", "Google Drive"),
    ("googledrive", "Google Drive"),
    ("nutstore", "坚果云"),
    ("坚果云", "坚果云"),
    ("baidunetdisk", "百度网盘"),
    ("百度网盘", "百度网盘"),
)


def workspace_path_findings(path: str, *, system: str | None = None, home: str | None = None) -> list[Finding]:
    """Check the project folder against Vivado and course FAQ path pitfalls."""

    system = system or platform.system()
    text = str(path)
    shown = redact_path(text, home)
    findings: list[Finding] = []
    home_text = str(home or "")
    if _has_non_ascii(text):
        in_home = bool(home_text) and _has_non_ascii(home_text) and text.startswith(home_text)
        findings.append(Finding(
            "path-non-ascii", "error", "项目路径中有中文或其他非 ASCII 字符",
            ("用户目录（用户名）本身含有非 ASCII 字符；" if in_home else "")
            + "Vivado 遇到这类路径会出现打不开工程、仿真或综合失败等问题（课程文档要求路径和用户名都不含中文）。",
            "把工程放到纯英文路径下，例如 C:\\cod\\thinpad_top 或 ~/cod/thinpad_top",
            evidence="" if in_home else shown))
    if " " in text:
        findings.append(Finding(
            "path-space", "warning", "项目路径中有空格",
            "Vivado 和一些脚本处理带空格的路径时会出错。", "把工程移到不含空格的目录", evidence=shown))
    if system == "Windows" and len(text) > 100:
        findings.append(Finding(
            "path-too-long", "warning", f"项目路径较长（{len(text)} 个字符）",
            "Vivado 会在工程下生成很深的目录，总长度超过 Windows 260 字符限制时综合或仿真会失败。",
            "把工程移到较短的路径，例如 C:\\cod\\thinpad_top"))
    lowered = text.replace("\\", "/").lower()
    for marker, name in _CLOUD_MARKERS:
        if marker in lowered:
            findings.append(Finding(
                "path-cloud-sync", "warning", f"项目在 {name} 同步目录中",
                "同步软件会锁定或回滚 Vivado 正在写的文件，导致工程损坏、编译结果混乱。",
                "把工程放到不被同步的本地目录，用 Git 备份", evidence=shown))
            break
    if text.startswith(("\\\\", "//")):
        wsl = "wsl$" in lowered or "wsl.localhost" in lowered
        findings.append(Finding(
            "path-network", "warning", "项目在 WSL 或网络共享目录中" if wsl else "项目在网络共享目录中",
            "Vivado 和仿真器读写网络路径很慢，文件锁也不可靠。",
            "把工程复制到本地磁盘再打开", evidence=shown))
    elif system == "Linux" and re.match(r"^/mnt/[a-z]/", text):
        findings.append(Finding(
            "path-wsl-mnt", "info", "在 WSL 中访问 Windows 磁盘（/mnt/…）",
            "跨系统访问文件较慢；仿真大工程时可能明显变慢。",
            "在 WSL 中仿真时把工程放在 WSL 的 ~ 下，在 Windows 中用 Vivado 时放在 Windows 本地磁盘"))
    return findings


def host_identity_findings(hostname: str, username: str) -> list[Finding]:
    """Non-ASCII computer or user names break Vivado (reported as booleans only)."""

    findings = []
    if _has_non_ascii(hostname):
        findings.append(Finding(
            "hostname-non-ascii", "warning", "计算机名包含中文或其他非 ASCII 字符",
            "Vivado 要求计算机名不含中文，否则启动、综合或仿真时可能报错。",
            "在系统设置中把计算机名改成英文后重启"))
    if _has_non_ascii(username):
        findings.append(Finding(
            "username-non-ascii", "warning", "用户名包含中文或其他非 ASCII 字符",
            "Vivado 的临时目录和日志在用户目录下，用户名含中文会导致各种奇怪的错误。",
            "新建一个英文用户名的系统账户使用 Vivado，或在课程在线 Vivado 平台上综合"))
    return findings


# ---------------------------------------------------------------------------
# Workspace views and the thinpad_top project layout
# ---------------------------------------------------------------------------


class FileView(Protocol):
    """Read-only view of the workspace with POSIX-style relative paths."""

    def list_dir(self, rel: str) -> list[tuple[str, str]] | None:
        """``(name, kind)`` entries (kind: file, directory or other); ``None`` if unreadable."""

    def read_text(self, rel: str, max_bytes: int = 262_144) -> str | None:
        """Decoded text (invalid bytes replaced); ``None`` if missing or unreadable."""


def decode_text(data: bytes) -> str:
    """Decode a source file: UTF-8 first, then GB18030 (common on Chinese Windows)."""

    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("gb18030")
    except UnicodeDecodeError:
        return data.decode("utf-8", errors="replace")


class HostFileView:
    """pathlib-backed ``FileView`` for the Host doctor; refuses paths outside ``root``."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def _target(self, rel: str) -> Path | None:
        target = (self.root / rel).resolve()
        if target != self.root and self.root not in target.parents:
            return None
        return target

    def list_dir(self, rel: str) -> list[tuple[str, str]] | None:
        target = self._target(rel)
        if target is None:
            return None
        try:
            entries = []
            for child in sorted(target.iterdir(), key=lambda item: item.name)[:2048]:
                kind = "directory" if child.is_dir() else "file" if child.is_file() else "other"
                entries.append((child.name, kind))
            return entries
        except OSError:
            return None

    def read_text(self, rel: str, max_bytes: int = 262_144) -> str | None:
        target = self._target(rel)
        if target is None:
            return None
        try:
            with target.open("rb") as handle:
                return decode_text(handle.read(max_bytes))
        except OSError:
            return None


HDL_SUFFIXES = (".v", ".sv", ".vh", ".svh")
SOURCE_SUFFIXES = (".v", ".sv")
TEMPLATE_PROJECT = "thinpad_top"
TEMPLATE_SRCS = "thinpad_top.srcs"


def _join(*parts: str) -> str:
    return "/".join(part.strip("/") for part in parts if part and part != ".")


def _entries(view: FileView, rel: str) -> list[tuple[str, str]]:
    return view.list_dir(rel) or []


def _exists(view: FileView, rel: str, cache: dict[str, set[str]] | None = None) -> bool:
    parent, _, name = rel.rpartition("/")
    parent = parent or "."
    if cache is not None and parent in cache:
        return name in cache[parent]
    names = {item[0] for item in _entries(view, parent)}
    if cache is not None:
        cache[parent] = names
    return name in names


def walk_files(view: FileView, rel: str, *, suffixes: tuple[str, ...], limit: int = 400,
               depth: int = 6) -> list[str]:
    """Files below ``rel`` with one of ``suffixes`` (sorted, bounded, no hidden folders)."""

    found: list[str] = []
    pending = [(rel, 0)]
    while pending and len(found) < limit:
        current, level = pending.pop(0)
        for name, kind in _entries(view, current):
            if name.startswith("."):
                continue
            child = _join(current, name)
            if kind == "directory" and level < depth:
                pending.append((child, level + 1))
            elif kind == "file" and name.lower().endswith(suffixes):
                found.append(child)
                if len(found) >= limit:
                    break
    return sorted(found)


@dataclass
class XprInfo:
    files: list[str] = field(default_factory=list)  # raw File Path values
    design_top: str | None = None
    sim_top: str | None = None


_XPR_FILE = re.compile(r"<File\s+Path=\"([^\"]+)\"")
_XPR_FILESET = re.compile(r"<FileSet\s+Name=\"([^\"]+)\"[^>]*Type=\"([^\"]+)\"")
_XPR_TOP = re.compile(r"<Option\s+Name=\"TopModule\"\s+Val=\"([^\"]+)\"")


def parse_xpr(text: str) -> XprInfo:
    info = XprInfo(files=[match.group(1) for match in _XPR_FILE.finditer(text)])
    for match in _XPR_FILESET.finditer(text):
        name, kind = match.group(1), match.group(2)
        end = text.find("</FileSet>", match.end())
        block = text[match.end(): end if end != -1 else len(text)]
        top = _XPR_TOP.search(block)
        if top is None:
            continue
        if kind == "DesignSrcs" and info.design_top is None:
            info.design_top = top.group(1)
        elif kind == "SimulationSrcs" and info.sim_top is None:
            info.sim_top = top.group(1)
    return info


_XPR_VARIABLES = ("$PSRCDIR", "$PPRDIR", "$PGENDIR", "$PIPUSERFILESDIR", "$PCACHEDIR", "$PRUNSDIR", "$PSIMDIR")


def _is_absolute_text(path: str) -> bool:
    return path.startswith(("/", "\\")) or bool(re.match(r"^[A-Za-z]:[\\/]", path))


def xpr_relative_path(value: str, project: str) -> str | None:
    """Workspace path for an xpr ``File Path`` (``None`` for absolute or unknown variables)."""

    normalized = value.replace("\\", "/")
    if normalized.startswith("$PSRCDIR/"):
        return _join(f"{project}.srcs", normalized[len("$PSRCDIR/"):])
    if normalized.startswith("$PPRDIR/"):
        rest = normalized[len("$PPRDIR/"):]
        return None if rest.startswith("../") else _join(rest)
    return None


@dataclass
class ProjectInfo:
    kind: str = "none"  # thinpad_top | vivado | nested | none
    xpr: str | None = None
    srcs: str | None = None
    design_top: str | None = None
    sim_top: str | None = None
    source_files: int = 0
    sim_files: int = 0
    nested_dir: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


MODULE_DECLARATION = re.compile(r"(?m)^[ \t]*(?:macromodule|module)\s+(?:(?:automatic|static)\s+)?([A-Za-z_][\w$]*)")


def strip_comments(text: str) -> str:
    """Blank out ``//`` and ``/* */`` comments, keeping strings and line numbers.

    Escaped identifiers (``\\name`` up to the next white space) are kept whole,
    as the compilers lex them: ``\\a//b`` is an identifier, not a comment.
    """

    out: list[str] = []
    index, length = 0, len(text)
    while index < length:
        char = text[index]
        if char == '"':
            end = index + 1
            while end < length and text[end] != '"' and text[end] != "\n":
                end += 2 if text[end] == "\\" else 1
            end = min(end + 1, length)
            out.append(text[index:end])
            index = end
        elif char == "\\":
            end = index + 1
            while end < length and not text[end].isspace():
                end += 1
            out.append(text[index:end])
            index = end
        elif text.startswith("//", index):
            end = text.find("\n", index)
            end = length if end == -1 else end
            out.append(" " * (end - index))
            index = end
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            end = length if end == -1 else end + 2
            out.append("".join("\n" if item == "\n" else " " for item in text[index:end]))
            index = end
        else:
            out.append(char)
            index += 1
    return "".join(out)


def declared_modules(text: str) -> list[str]:
    return MODULE_DECLARATION.findall(strip_comments(text))


def project_findings(view: FileView, *, max_scan_files: int = 200) -> tuple[ProjectInfo, list[Finding]]:
    """Inspect the Vivado project in the workspace root (template layout, xpr health)."""

    info = ProjectInfo()
    findings: list[Finding] = []
    root = view.list_dir(".")
    if root is None:
        return info, [Finding("project-unreadable", "warning", "无法读取项目目录")]
    xprs = sorted(name for name, kind in root if kind == "file" and name.lower().endswith(".xpr"))
    if not xprs:
        for name, kind in root:
            if kind != "directory" or name.startswith("."):
                continue
            nested = [child for child, child_kind in _entries(view, name)
                      if child_kind == "file" and child.lower().endswith(".xpr")]
            if nested:
                info.kind, info.nested_dir = "nested", name
                findings.append(Finding(
                    "project-nested", "warning", f"Vivado 工程在子目录 {name}/ 中",
                    "COD-Agent 以启动时所在目录作为项目根目录，仿真预设和工程检查都按根目录下的 thinpad_top.xpr 定位文件。",
                    f'退出后先运行 cd "{name}"，再运行 cod-agent', evidence=f"{name}/{nested[0]}"))
                return info, findings
        findings.append(Finding(
            "project-no-xpr", "info", "当前目录没有 Vivado 工程（.xpr）",
            "如果这是 lab1 汇编或监控程序仓库可以忽略；硬件实验请在 thinpad_top 工程目录中启动。"))
        return info, findings

    xpr = TEMPLATE_PROJECT + ".xpr" if TEMPLATE_PROJECT + ".xpr" in xprs else xprs[0]
    project = xpr[:-4]
    info.xpr, info.srcs = xpr, f"{project}.srcs"
    info.kind = "thinpad_top" if project == TEMPLATE_PROJECT else "vivado"
    if len(xprs) > 1:
        findings.append(Finding(
            "project-multiple-xpr", "warning", "目录中有多个 .xpr 工程文件",
            "CI 和助手默认使用 thinpad_top.xpr；多余的工程文件容易让人改错工程。", evidence=", ".join(xprs[:5])))
    sources_dir = _join(info.srcs, "sources_1/new")
    sim_dir = _join(info.srcs, "sim_1/new")
    listing_cache: dict[str, set[str]] = {}
    have_sources = _exists(view, sources_dir, listing_cache)
    have_sim = _exists(view, sim_dir, listing_cache)
    if have_sources and have_sim:
        findings.append(Finding("project-layout", "ok",
                                f"识别到 {'thinpad_top 模板工程' if info.kind == 'thinpad_top' else 'Vivado 工程'}：{xpr}"))
    else:
        missing = [item for item, ok in ((sources_dir, have_sources), (sim_dir, have_sim)) if not ok]
        findings.append(Finding(
            "project-layout-missing", "warning", "工程目录结构不完整",
            "thinpad_top 模板的源文件在 thinpad_top.srcs/sources_1/new，测试平台在 thinpad_top.srcs/sim_1/new。",
            "确认仓库完整（git status），不要只复制 .xpr 文件", evidence=", ".join(missing)))

    text = view.read_text(xpr, max_bytes=1_048_576)
    xpr_info = parse_xpr(text) if text else XprInfo()
    info.design_top, info.sim_top = xpr_info.design_top, xpr_info.sim_top
    absolute = [item for item in xpr_info.files if _is_absolute_text(item)]
    if absolute:
        findings.append(Finding(
            "xpr-absolute-path", "warning", f"工程文件引用了 {len(absolute)} 个绝对路径",
            "这些文件不在工程目录里（添加文件时没有勾选 “Copy sources into project”），"
            "在 CI 或其他电脑上找不到，常见现象是“本地综合正确，CI 出错”（课程 FAQ 2025）。",
            "把文件复制到 thinpad_top.srcs/sources_1/new（或 sim_1/new）后在 Vivado 中重新添加，"
            "并移除旧的绝对路径条目；然后提交 .xpr 和新文件",
            evidence="; ".join(redact_path(item) for item in absolute[:5])))
    referenced: set[str] = set()
    missing_files: list[str] = []
    for item in xpr_info.files:
        relative = xpr_relative_path(item, project)
        if relative is None:
            continue
        referenced.add(relative)
        if not _exists(view, relative, listing_cache):
            missing_files.append(relative)
    if missing_files:
        findings.append(Finding(
            "xpr-missing-file", "warning", f"工程引用的 {len(missing_files)} 个文件不存在",
            "可能是文件没有提交到 Git、被移动或改名；Vivado 和 CI 会报找不到文件。",
            "用 git status 确认文件已提交，或在 Vivado 中移除失效的条目",
            evidence="; ".join(missing_files[:8])))

    sources = walk_files(view, sources_dir, suffixes=HDL_SUFFIXES) if have_sources else []
    sims = walk_files(view, sim_dir, suffixes=HDL_SUFFIXES) if have_sim else []
    info.source_files, info.sim_files = len(sources), len(sims)
    if text:
        unlisted = [item for item in sources if item not in referenced]
        if unlisted:
            findings.append(Finding(
                "xpr-unlisted-source", "info", f"{len(unlisted)} 个源文件没有加入 Vivado 工程",
                "它们在 sources_1/new 目录中，但 .xpr 没有引用，Vivado 和 CI 都不会编译它们。",
                "如果需要，在 Vivado 中 Add Sources 添加（或删除不用的文件）",
                evidence="; ".join(unlisted[:8])))

    owners: dict[str, list[str]] = {}
    for path in [*sources, *sims][:max_scan_files]:
        if not path.lower().endswith(SOURCE_SUFFIXES):
            continue
        content = view.read_text(path, max_bytes=262_144)
        if not content:
            continue
        for name in set(declared_modules(content)):
            owners.setdefault(name, []).append(path)
    duplicates = {name: paths for name, paths in owners.items() if len(paths) > 1}
    if duplicates:
        evidence = "; ".join(f"{name}: {', '.join(paths[:3])}" for name, paths in sorted(duplicates.items())[:6])
        findings.append(Finding(
            "duplicate-module", "warning", f"{len(duplicates)} 个模块在多个文件中重复定义",
            "同名 module 会让 Vivado/CI 选用其中一个，本地与 CI 结果可能不同（课程 FAQ 2025 “同名 module”）。",
            "删除或改名多余的副本（例如复制出来的 _old/_bak 文件）", evidence=evidence))
    return info, findings


# ---------------------------------------------------------------------------
# Simulation shims (pll_example, Flash model)
# ---------------------------------------------------------------------------

SIM_ASSET_PACKAGE = "cod_agent"
PLL_SHIM_ASSET = "pll_example_behav.sv"
FLASH_STUB_ASSET = "x28fxxxp30_stub.sv"
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def sim_asset(name: str) -> str:
    """Packaged simulation shim text (``cod_agent/assets/sim/<name>``)."""

    return resources.files(SIM_ASSET_PACKAGE).joinpath("assets", "sim", name).read_text(encoding="utf-8")


@dataclass(frozen=True)
class PllConfig:
    clk_in_port: str = "clk_in1"
    clk_in_mhz: float = 50.0
    outputs: tuple[tuple[str, float], ...] = (("clk_out1", 10.0), ("clk_out2", 20.0))
    reset_port: str | None = "reset"
    reset_active_low: bool = False
    locked_port: str | None = "locked"
    lock_ns: int = 2000


DEFAULT_PLL = PllConfig()


def _xci_value(text: str, name: str) -> str | None:
    json_match = re.search(r'"' + re.escape(name) + r'"\s*:\s*\[\s*\{\s*"value"\s*:\s*"([^"]*)"', text)
    if json_match:
        return json_match.group(1)
    xml_match = re.search(r'referenceId="(?:PARAM_VALUE|MODELPARAM_VALUE)\.' + re.escape(name) + r'">([^<]*)<', text)
    return xml_match.group(1) if xml_match else None


def _xci_frequency(text: str, name: str, default: float) -> float:
    raw = _xci_value(text, name)
    try:
        value = float(raw) if raw is not None else default
    except ValueError:
        return default
    return value if math.isfinite(value) and 0.1 <= value <= 2000.0 else default


def _xci_port(text: str, name: str, default: str) -> str:
    raw = _xci_value(text, name)
    return raw if raw and _IDENTIFIER.match(raw) else default


def parse_pll_xci(text: str) -> PllConfig:
    """Clocking Wizard settings from a JSON (Vivado 2022+) or XML ``.xci`` file."""

    count_raw = _xci_value(text, "NUM_OUT_CLKS")
    try:
        count = int(count_raw) if count_raw else 2
    except ValueError:
        count = 2
    count = max(1, min(count, 7))
    outputs = []
    for index in range(1, count + 1):
        used = _xci_value(text, f"CLKOUT{index}_USED")
        if used is not None and used.lower() != "true" and index > 1:
            continue
        default_mhz = dict(DEFAULT_PLL.outputs).get(f"clk_out{index}", 100.0)
        outputs.append((
            _xci_port(text, f"CLK_OUT{index}_PORT", f"clk_out{index}"),
            _xci_frequency(text, f"CLKOUT{index}_REQUESTED_OUT_FREQ", default_mhz),
        ))
    use_reset = (_xci_value(text, "USE_RESET") or "true").lower() == "true"
    use_locked = (_xci_value(text, "USE_LOCKED") or "true").lower() == "true"
    reset_type = (_xci_value(text, "RESET_TYPE") or "ACTIVE_HIGH").upper()
    return PllConfig(
        clk_in_port=_xci_port(text, "PRIMARY_PORT", "clk_in1"),
        clk_in_mhz=_xci_frequency(text, "PRIM_IN_FREQ", 50.0),
        outputs=tuple(outputs),
        reset_port=_xci_port(text, "RESET_PORT", "resetn" if reset_type == "ACTIVE_LOW" else "reset") if use_reset
        else None,
        reset_active_low=reset_type == "ACTIVE_LOW",
        locked_port=_xci_port(text, "LOCKED_PORT", "locked") if use_locked else None,
    )


def _real(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text if "." in text else f"{text}.0"


def pll_shim_source(config: PllConfig = DEFAULT_PLL) -> str:
    """Behavioral ``pll_example`` for Icarus/Verilator matching the student's ``.xci``."""

    if config == DEFAULT_PLL:
        return sim_asset(PLL_SHIM_ASSET)
    ports = [f"    input  wire {config.clk_in_port}"]
    if config.reset_port:
        ports.append(f"    input  wire {config.reset_port}")
    ports.extend(f"    output reg  {name} = 1'b0" for name, _mhz in config.outputs)
    if config.locked_port:
        ports.append(f"    output reg  {config.locked_port} = 1'b0")
    lines = [
        "// COD-Agent simulation shim generated from the student's pll_example.xci -- diagnostic use only,",
        "// never part of a lab submission.  Results are not XSim results; confirm in Vivado.",
        "`timescale 1ns / 1ps",
        f"module pll_example #(parameter integer LOCK_NS = {config.lock_ns}) (",
        ",\n".join(ports),
        ");",
    ]
    for name, mhz in config.outputs:
        lines.append(f"  always #({_real(500.0 / mhz)}) {name} = ~{name};")
    if config.locked_port:
        if config.reset_port:
            level = "1'b0" if config.reset_active_low else "1'b1"
            lines.append(f"  wire in_reset = ({config.reset_port} === {level});")
        else:
            lines.append("  wire in_reset = 1'b0;")
        lines.extend([
            "  integer lock_ns = LOCK_NS;",
            "  integer lock_cycles = 0;",
            "  integer cycles_since_reset = 0;",
            "  initial begin",
            '    if (!$value$plusargs("cod_pll_lock_ns=%d", lock_ns)) lock_ns = LOCK_NS;',
            f"    lock_cycles = (lock_ns * {_real(config.clk_in_mhz)}) / 1000.0;",
            "  end",
            f"  always @(posedge {config.clk_in_port} or posedge in_reset) begin",
            "    if (in_reset) begin",
            "      cycles_since_reset <= 0;",
            f"      {config.locked_port} <= 1'b0;",
            "    end else if (cycles_since_reset < lock_cycles) begin",
            "      cycles_since_reset <= cycles_since_reset + 1;",
            "    end else begin",
            f"      {config.locked_port} <= 1'b1;",
            "    end",
            "  end",
        ])
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


def flash_stub_source() -> str:
    return sim_asset(FLASH_STUB_ASSET)


def instantiates_module(text: str, name: str) -> bool:
    pattern = re.compile(r"(?<![\w$.`])" + re.escape(name) + r"\s*(?:#\s*\(|[A-Za-z_\\])")
    stripped = strip_comments(text)
    for match in pattern.finditer(stripped):
        before = stripped[max(0, match.start() - 40): match.start()]
        if re.search(r"(?:module|macromodule)\s+$", before):
            continue
        return True
    return False


def defines_module(text: str, name: str) -> bool:
    return name in declared_modules(text)


# ---------------------------------------------------------------------------
# Lab simulation presets
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SimPreset:
    name: str
    title: str
    top: str
    simulator: str  # icarus | verilator
    files: tuple[str, ...]  # relative to the project's .srcs folder
    source_dirs: tuple[str, ...] = ()  # every .v/.sv directly inside (relative to .srcs)
    recursive_dirs: tuple[str, ...] = ()  # every .v/.sv below (relative to .srcs)
    exclude: tuple[str, ...] = ()  # relative to .srcs
    flash_stub: bool = False
    stop_ns: int = 1_000_000
    note: str = ""


_SIM = "sim_1/new"
_SRC = "sources_1/new"
_BOARD_MODELS = (f"{_SIM}/clock.v", f"{_SIM}/sram_model.v", f"{_SIM}/cpld_model.v", f"{_SIM}/flag_sync_cpld.v",
                 f"{_SIM}/uart_model.sv")

PRESETS: dict[str, SimPreset] = {
    "ex0": SimPreset(
        "ex0", "选做实验 0：lab0_tb", "lab0_tb", "icarus",
        (f"{_SIM}/tb/lab0_tb.sv", f"{_SIM}/clock.v"), source_dirs=(f"{_SRC}/lab0",), stop_ns=100_000,
        note="counter、trigger 等模块需放在 sources_1/new/lab0/ 中，或用 files 参数补充"),
    "lab2": SimPreset(
        "lab2", "实验 2：lab2_tb", "lab2_tb", "icarus",
        (f"{_SIM}/tb/lab2_tb.sv", f"{_SIM}/clock.v"), source_dirs=(f"{_SRC}/lab2",), stop_ns=100_000,
        note="ALU、寄存器堆等模块需放在 sources_1/new/lab2/ 中，或用 files 参数补充"),
    "lab3": SimPreset(
        "lab3", "实验 3：lab3_tb（Verilator）", "lab3_tb", "verilator",
        (f"{_SIM}/tb/lab3_tb.sv", *_BOARD_MODELS, f"{_SRC}/async.v", f"{_SRC}/common/lfsr_prng.sv",
         f"{_SRC}/common/lfsr.v"),
        source_dirs=(f"{_SRC}/lab3",), stop_ns=1_000_000,
        note="Icarus 无法编译 common/lfsr_prng.sv，lab3 使用 Verilator 5（两值逻辑：未驱动的信号读作 0 而不是 X）"),
    "lab4": SimPreset(
        "lab4", "实验 4：lab4_tb", "lab4_tb", "icarus",
        (f"{_SIM}/tb/lab4_tb.sv", *_BOARD_MODELS, f"{_SRC}/async.v", f"{_SRC}/lab3/sram_controller.sv"),
        source_dirs=(f"{_SRC}/lab4",), stop_ns=1_000_000,
        note="复用 lab3/sram_controller.sv"),
    "cpu": SimPreset(
        "cpu", "CPU 实验（lab5/lab6/ex2）：tb", "tb", "icarus",
        (f"{_SIM}/tb.sv", *_BOARD_MODELS),
        recursive_dirs=(_SRC,),
        exclude=(f"{_SRC}/common/lfsr_prng.sv", f"{_SRC}/lab3/sram_tester.sv", f"{_SRC}/lab3/lab3_top.sv"),
        flash_stub=True, stop_ns=2_000_000,
        note="BaseRAM/ExtRAM 初始化文件按 tb.sv 中 BASE_RAM_INIT_FILE、EXT_RAM_INIT_FILE 的路径读取（相对路径从 "
             ".cod-agent/work/run 算起）；日志里的 Failed to open ... init file 表示没有找到这个文件"),
}
PRESET_ALIASES = {"lab0": "ex0", "lab5": "cpu", "lab6": "cpu", "ex2": "cpu"}


def resolve_preset(name: str | None) -> SimPreset | None:
    if not name:
        return None
    key = PRESET_ALIASES.get(name.lower(), name.lower())
    return PRESETS.get(key)


def preset_sources(view: FileView, preset: SimPreset, srcs: str = TEMPLATE_SRCS) -> tuple[list[str], list[str]]:
    """Workspace files for ``preset`` and the fixed files that are missing."""

    files: list[str] = []
    missing: list[str] = []
    excluded = {_join(srcs, item) for item in preset.exclude}
    cache: dict[str, set[str]] = {}
    for item in preset.files:
        path = _join(srcs, item)
        if _exists(view, path, cache):
            files.append(path)
        else:
            missing.append(path)
    for directory in preset.source_dirs:
        for name, kind in _entries(view, _join(srcs, directory)):
            if kind == "file" and name.lower().endswith(SOURCE_SUFFIXES):
                files.append(_join(srcs, directory, name))
    for directory in preset.recursive_dirs:
        files.extend(walk_files(view, _join(srcs, directory), suffixes=SOURCE_SUFFIXES))
    ordered: list[str] = []
    for path in files:
        if path not in excluded and path not in ordered:
            ordered.append(path)
    return ordered, missing


# ---------------------------------------------------------------------------
# Static screening of HDL that the simulator will compile and run
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScreenIssue:
    path: str
    line: int
    rule: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


_CODE_EXECUTION = (
    (re.compile(r"\$system\b"), "system-task", "$system 会执行系统命令"),
    # $c, $cpure and the sized forms ($c8, $c32, ...), also as a bare macro body.
    (re.compile(r"\$c(?:pure)?\d*\b"), "verilator-c", "Verilator 的 $c 系列会嵌入任意 C++ 代码"),
    (re.compile(r"\"DPI(?:-C|-SC)?\"|\b(?:import|export)\s*(?=[\"`])"), "dpi", "DPI 导入/导出会调用外部 C 代码"),
    (re.compile(r"`systemc_\w+"), "verilator-systemc", "`systemc_* 会嵌入任意 C++ 代码"),
)
# Extra rules for files the model wrote: no macros (they could assemble the
# constructs above), only package imports, and no escaped identifiers (which
# could hide code from this lexical screen).
_MODEL_ONLY = (
    (re.compile(r"`define\b"), "define",
     "助手编写的文件不能定义宏（`define）：复制测试平台时请把宏展开成普通表达式"),
    (re.compile(r"\b(?:import|export)\b(?!\s*(?:[A-Za-z_][\w$]*|\*)\s*::)"), "import",
     "助手编写的文件只能 import 包（例如 import pkg::*;）"),
    (re.compile(r"\\"), "escaped-identifier", "助手编写的文件不能使用转义标识符（\\name）"),
)
_FILE_TASKS = re.compile(
    r"\$(fopen[rwa]?|readmem[hb]|writemem[hb]|dumpfile|dumpports\w*|sdf_annotate|fsdbDumpfile|readmempath)\b"
)
_REFUSED_FILE_TASKS = ("sdf_annotate", "fsdbDumpfile", "readmempath", "dumpports")
_READ_FILE_TASKS = frozenset({"readmemh", "readmemb", "fopenr"})
_ICARUS_INTERNAL = re.compile(r"\$ivl\w*")
_STRING = re.compile(r'"((?:[^"\\\n]|\\.)*)"')
# Absolute paths (also ``//?/C:/``), drive-relative names such as ``C:..``, and ``~``.
_ABSOLUTE_LITERAL = re.compile(r"^(?:[A-Za-z]:|[\\/]+[^\s\\/]|~)")
# ``..`` as a segment, also followed by dots and spaces that Windows drops.
_PARENT_SEGMENT = re.compile(r"(?:^|[\\/])\.\.(?:\.*[ ][. ]*)?(?:[\\/]|$)")
_UNSAFE_INCLUDE = re.compile(r"^(?:[A-Za-z]:|[\\/]|~)|(?:^|[\\/])\.\.(?:[\\/]|$)|[:\\]")
_INCLUDE = re.compile(r"`include\s+(\"[^\"\n]*\"|<[^>\n]*>|`?\w+)")


def unescape_string(body: str) -> str:
    """Decode Verilog string escapes (``\\n``, ``\\\\``, octal ``\\ddd``, ``\\xhh``)."""

    out: list[str] = []
    index = 0
    simple = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "v": "\v", "f": "\f", "a": "\a"}
    while index < len(body):
        char = body[index]
        if char != "\\" or index + 1 >= len(body):
            out.append(char)
            index += 1
            continue
        nxt = body[index + 1]
        if nxt in simple:
            out.append(simple[nxt])
            index += 2
        elif nxt in "01234567":
            digits = re.match(r"[0-7]{1,3}", body[index + 1:])
            assert digits is not None
            out.append(chr(int(digits.group(0), 8)))
            index += 1 + len(digits.group(0))
        elif nxt in "xX":
            digits = re.match(r"[0-9A-Fa-f]{1,2}", body[index + 2:])
            if digits:
                out.append(chr(int(digits.group(0), 16)))
                index += 2 + len(digits.group(0))
            else:
                out.append(nxt)
                index += 2
        else:
            out.append(nxt)
            index += 2
    return "".join(out)


# Spellings that Windows resolves to a differently named entry: trailing dots or
# spaces (dropped by Win32 path parsing) and 8.3 short names such as GIT~1.
_ALIAS_SEGMENT = re.compile(r"[. ]$|~\d")


def name_key(part: str) -> str:
    """A path segment as case-insensitive file systems compare it.

    Format characters are dropped (HFS+ ignores them); upper-casing first maps
    letters such as dotless i to ASCII the way NTFS does, then case folding
    matches APFS.
    """

    text = "".join(char for char in unicodedata.normalize("NFC", part) if unicodedata.category(char) != "Cf")
    return text.upper().casefold()


def is_git_segment(part: str) -> bool:
    return name_key(part) == ".git"


def protected_segment(part: str) -> bool:
    """``.git`` in any spelling, a non-canonical ``.cod-agent``, or a Windows alias spelling."""

    if part in (".", ".."):
        return False
    key = name_key(part)
    return key == ".git" or (key == PRODUCT_DIR and part != PRODUCT_DIR) or bool(_ALIAS_SEGMENT.search(part))


def run_relative_target(name: str) -> str | None:
    """Workspace path a simulator running in ``RUN_DIR`` opens for ``name``.

    ``None`` when the name is absolute, uses a drive letter, ``~`` or
    backslashes, leaves the workspace through ``..`` or enters ``.git`` (in
    any spelling a case-insensitive or Windows file system resolves to it).
    """

    if not name or name.startswith(("/", "~")) or ":" in name or "\\" in name or "\x00" in name:
        return None
    stack = RUN_DIR.split("/")
    for part in name.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not stack:
                return None
            stack.pop()
        else:
            stack.append(part)
    if not stack or any(protected_segment(part) for part in stack):
        return None
    return "/".join(stack)


def _in_scratch(target: str | None) -> bool:
    return target is not None and target.startswith(f"{SCRATCH_DIR}/")


def _literal_escapes_scratch(value: str) -> bool:
    """True for absolute paths and ``..`` paths that leave ``.cod-agent/work`` (seen from the run folder)."""

    if _ABSOLUTE_LITERAL.search(value):
        return True
    if not _PARENT_SEGMENT.search(value):
        return False
    return not _in_scratch(run_relative_target(value.replace("\\", "/")))


def _line_of(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def _call_arguments(text: str, position: int, count: int = 2) -> list[tuple[int, str]] | None:
    """Up to ``count`` top-level call arguments after ``position`` as ``(start, text)``.

    ``position`` is just after a task name; ``None`` when no ``(`` follows.
    """

    match = re.match(r"\s*\(", text[position:])
    if not match:
        return None
    index = start = position + match.end()
    depth = 0
    arguments: list[tuple[int, str]] = []

    def add(stop: int) -> None:
        raw = text[start:stop]
        stripped = raw.strip()
        arguments.append((start + len(raw) - len(raw.lstrip()), stripped))

    while index < len(text) and len(arguments) < count:
        char = text[index]
        if char == '"':
            string = _STRING.match(text, index)
            index = string.end() if string else index + 1
            continue
        if char in "({[":
            depth += 1
        elif char in ")}]":
            if depth == 0:
                add(index)
                return arguments
            depth -= 1
        elif char == "," and depth == 0:
            add(index)
            start = index + 1
        index += 1
    if len(arguments) < count and index >= len(text):
        add(len(text))
    return arguments


def _string_literal(argument: str) -> str | None:
    """The text of a lone string constant as a simulator uses it for a file name.

    Simulators skip NUL bytes when they turn a string value into a file name.
    """

    if len(argument) >= 2 and argument.startswith('"') and argument.endswith('"') and _STRING.fullmatch(argument):
        return unescape_string(argument[1:-1]).replace("\x00", "")
    return None


def _read_only_mode(argument: str | None) -> bool:
    mode = _string_literal(argument) if argument is not None else None
    return mode is not None and mode.strip() in {"r", "rb"}


_STRING_BUILDERS = re.compile(r"\$(?:sformatf?|psprintf|swrite[bho]?)\b")


def _parameter_issues(stripped: str, masked: str, path: str) -> list[ScreenIssue]:
    strings = [(match.start(), match.end()) for match in _STRING.finditer(stripped)]
    return [ScreenIssue(path, _line_of(masked, offset), rule, message)
            for offset, rule, message in parameter_findings(masked, strings)]


def _string_building(stripped: str, masked: str, path: str) -> list[ScreenIssue]:
    message = ("助手编写的文件不能拼接或格式化出字符串（{…} 中的字符串常量、$sformat/$sformatf/$psprintf/$swrite）；"
               "输出请直接用 $display 的格式参数")
    issues = [ScreenIssue(path, _line_of(masked, match.start()), "string-build", message)
              for match in _STRING_BUILDERS.finditer(masked)]
    starts = {match.start() for match in _STRING.finditer(stripped)}
    depth = 0
    for index, char in enumerate(masked):
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        elif depth and index in starts:
            issues.append(ScreenIssue(path, _line_of(masked, index), "string-build", message))
    return issues


def screen_hdl(text: str, *, path: str, model_authored: bool) -> list[ScreenIssue]:
    """Refuse constructs that escape the simulation sandbox COD-Agent can offer.

    Every file is checked for code-execution constructs (``$system``, DPI,
    Verilator ``$c``/``systemc``).  Files the model wrote (anything under
    ``.cod-agent/``) are further limited: no macro definitions, package
    imports only, no escaped identifiers; file names must be string constants
    seen from the run folder; reads may reach any workspace file except
    ``.git``; writes (``$fopen`` without a literal ``"r"``/``"rb"`` mode,
    ``$writemem*``, ``$dumpfile``) must stay under ``.cod-agent/work``; other
    string constants may not hold absolute paths or ``..`` paths leaving
    ``.cod-agent/work`` (they could reach a course module's file parameter);
    strings are never built (concatenation, ``$sformatf``), parameter values
    are one string constant or fit in 32 bits, ``defparam`` is refused;
    and ``` `include ``` takes only plain relative names.  Computed file names
    are not provably safe and are refused.  The screen is lexical: student
    files could still assemble such constructs with their own macros, and the
    simulators are not sandboxed by the operating system.
    """

    stripped = strip_comments(text)
    issues: list[ScreenIssue] = []
    for pattern, rule, message in _CODE_EXECUTION:
        for match in pattern.finditer(stripped):
            issues.append(ScreenIssue(path, _line_of(stripped, match.start()), rule, message))
    if not model_authored:
        return _unique(issues)
    masked = _STRING.sub(lambda match: '"' + " " * (len(match.group(0)) - 2) + '"', stripped)
    for pattern, rule, message in _MODEL_ONLY:
        for match in pattern.finditer(masked):
            issues.append(ScreenIssue(path, _line_of(masked, match.start()), rule, message))
    for match in _ICARUS_INTERNAL.finditer(stripped):
        issues.append(ScreenIssue(path, _line_of(stripped, match.start()), "internal-task",
                                  f"{match.group(0)} 是 Icarus 内部系统任务，不能用于助手编写的文件"))
    issues.extend(_string_building(stripped, masked, path))
    issues.extend(_parameter_issues(stripped, masked, path))
    handled: set[int] = set()  # literals already judged as file names
    for match in _FILE_TASKS.finditer(stripped):
        task = match.group(1)
        line = _line_of(stripped, match.start())
        if task.startswith(_REFUSED_FILE_TASKS):
            issues.append(ScreenIssue(path, line, "file-task", f"${task} 不能用于助手编写的文件"))
            continue
        arguments = _call_arguments(stripped, match.end())
        if not arguments or not arguments[0][1]:
            if task == "dumpfile" and arguments is None:
                continue  # default dump.vcd in the run folder
            issues.append(ScreenIssue(path, line, "file-name", f"${task} 缺少文件名参数"))
            continue
        name_start, name_argument = arguments[0]
        name = _string_literal(name_argument)
        if name is None:
            issues.append(ScreenIssue(path, line, "computed-file-name",
                                      f"${task} 的文件名必须是字符串常量（相对 {RUN_DIR} 的路径）"))
            continue
        target = run_relative_target(name)
        handled.add(name_start)
        if task == "fopen":
            reading = _read_only_mode(arguments[1][1] if len(arguments) > 1 else None)
        else:
            reading = task in _READ_FILE_TASKS
        if reading:
            if target is None:
                issues.append(ScreenIssue(path, line, "file-path",
                                          f"${task} 只能读取工作区内的文件（相对 {RUN_DIR}；不能是绝对路径、~ 或 .git）"))
        elif not _in_scratch(target):
            issues.append(ScreenIssue(path, line, "file-path",
                                      f"${task} 只能写入 {SCRATCH_DIR}/ 下的文件（文件名相对 {RUN_DIR}）"))
    handled.update(match.start(1) for match in _INCLUDE.finditer(stripped))
    for match in _STRING.finditer(stripped):
        if match.start() in handled:
            continue
        if _literal_escapes_scratch(_string_literal(match.group(0)) or ""):
            issues.append(ScreenIssue(path, _line_of(stripped, match.start()), "path-string",
                                      f"字符串中有绝对路径、~ 或离开 {SCRATCH_DIR} 的 ..；读取工作区文件请直接写在 "
                                      "$readmemh/$readmemb 或 $fopen(…, \"r\") 的文件名参数里"))
    for match in _INCLUDE.finditer(stripped):
        target = match.group(1)
        line = _line_of(stripped, match.start())
        if not target.startswith('"'):
            issues.append(ScreenIssue(path, line, "include", "`include 只能使用字符串形式的相对路径"))
            continue
        name = target[1:-1]
        if not name or _UNSAFE_INCLUDE.search(name) or any(protected_segment(part) for part in name.split("/")):
            issues.append(ScreenIssue(path, line, "include", "`include 只能使用不含 .. 的相对路径（用 include_dirs 指定目录）"))
    return _unique(issues)


def _unique(issues: list[ScreenIssue]) -> list[ScreenIssue]:
    seen: set[tuple[int, str]] = set()
    unique = []
    for issue in issues:
        if (issue.line, issue.rule) not in seen:
            seen.add((issue.line, issue.rule))
            unique.append(issue)
    return unique


def include_targets(text: str) -> list[str]:
    return [match.group(1)[1:-1] for match in _INCLUDE.finditer(strip_comments(text)) if match.group(1).startswith('"')]


# ---------------------------------------------------------------------------
# Fixed command shapes (shared by the tools and their Host-issued grants)
# ---------------------------------------------------------------------------

ICARUS_VVP = f"{BUILD_DIR}/sim.vvp"
ICARUS_OUTPUT_TOKEN = f"-o./{ICARUS_VVP}"
VVP_LOG = "sim.log"
VVP_FROM_RUN = "../build/sim.vvp"
STATUS_FILE = "cod_sim_status.txt"
WAVE_FILE = "wave.vcd"
GUARD_MODULE = "cod_sim_guard"
GUARD_FILE = f"{BUILD_DIR}/{GUARD_MODULE}.v"
WAVE_MODULE = "cod_wave_dump"
WAVE_MODULE_FILE = f"{BUILD_DIR}/{WAVE_MODULE}.v"
VERILATOR_TOP = "cod_sim_top"
VERILATOR_WRAPPER_FILE = f"{BUILD_DIR}/{VERILATOR_TOP}.sv"
VERILATOR_MDIR = f"{BUILD_DIR}/verilator"
# Verilator 5 ignores the $dumpvars scope/depth arguments; a configuration file restricts tracing instead.
VERILATOR_TRACE_FILE = f"{BUILD_DIR}/cod_trace.vlt"


def verilator_binary_name(windows: bool | None = None) -> str:
    windows = _windows() if windows is None else windows
    return f"V{VERILATOR_TOP}" + (".exe" if windows else "")


def verilator_binary_from_run(windows: bool | None = None) -> str:
    return f"../build/verilator/{verilator_binary_name(windows)}"


ICARUS_LINT_PREFIX: tuple[str, ...] = ("iverilog", "-g2012", "-tnull")
ICARUS_COMPILE_PREFIX: tuple[str, ...] = ("iverilog", "-g2012", ICARUS_OUTPUT_TOKEN)
VVP_RUN_PREFIX: tuple[str, ...] = ("vvp", "-n", "-q", "-l", VVP_LOG, VVP_FROM_RUN)
# Icarus 12 and older have no -q: output also goes to stdout (bounded by the shell output limit).
VVP_RUN_COMPAT_PREFIX: tuple[str, ...] = ("vvp", "-n", "-l", VVP_LOG, VVP_FROM_RUN)
VVP_OPTION_REJECTED = re.compile(r"(?i)(?:invalid|illegal|unknown|unrecognized) option")
VERILATOR_LINT_PREFIX: tuple[str, ...] = ("verilator", "--lint-only", "-Wall", "-Wno-fatal")
VERILATOR_BUILD_PREFIX: tuple[str, ...] = (
    "verilator", "--binary", "--timing", "--trace", "-Wno-fatal", "-Wno-lint", "-Wno-style",
    "--timescale", "1ns/1ps", "-j", "0", "-MAKEFLAGS", "OBJCACHE=",
    "--Mdir", VERILATOR_MDIR, "--top-module", VERILATOR_TOP,
)

# Token shapes for the deny rules that accompany each allow prefix.  A token
# outside its shape set denies the whole command even when the prefix matches,
# so an appended second "-o" or "--exe foo.cpp" never runs.
_REL_PATH = r"(?![-+/~@])(?![A-Za-z]:)(?!(?:.*/)?\.\.(?:/|\Z))[^\x00-\x1f\x7f\\\"'`$;|&<>*?]{1,1000}"
_HDL_FILE = _REL_PATH + r"\.(?:v|sv|vh|svh)"
_INCLUDE_DIR = r"-I\./" + _REL_PATH
_TOP_OPTION = r"-s[A-Za-z_][A-Za-z0-9_]{0,127}"
PLUSARG = r"\+(?!(?i:verilator))[A-Za-z_][A-Za-z0-9_]{0,63}(?:=[A-Za-z0-9_.:,-]{0,128})?"
PLUSARG_RE = re.compile(PLUSARG + r"\Z")


def _deny_unless(*allowed: str) -> str:
    return r"(?s)(?!(?:" + "|".join(allowed) + r")\Z).*"


def _literal(*tokens: str) -> str:
    return "|".join(re.escape(token) for token in tokens)


ICARUS_LINT_SHAPE = _deny_unless(_literal(*ICARUS_LINT_PREFIX), _TOP_OPTION, _INCLUDE_DIR, _HDL_FILE)
ICARUS_COMPILE_SHAPE = _deny_unless(_literal(*ICARUS_COMPILE_PREFIX), _TOP_OPTION, _INCLUDE_DIR, _HDL_FILE)
VVP_RUN_SHAPE = _deny_unless(_literal(*VVP_RUN_PREFIX), PLUSARG)
VVP_RUN_COMPAT_SHAPE = _deny_unless(_literal(*VVP_RUN_COMPAT_PREFIX), PLUSARG)
VERILATOR_LINT_SHAPE = _deny_unless(_literal(*VERILATOR_LINT_PREFIX, "--top-module"), r"[A-Za-z_][A-Za-z0-9_]{0,127}",
                                    _INCLUDE_DIR, _HDL_FILE)
VERILATOR_BUILD_SHAPE = _deny_unless(_literal(*VERILATOR_BUILD_PREFIX, VERILATOR_TRACE_FILE), _INCLUDE_DIR, _HDL_FILE)


def verilator_run_shape(windows: bool | None = None) -> str:
    return _deny_unless(_literal(verilator_binary_from_run(windows)), PLUSARG)


def token_allowed(shape: str, token: str) -> bool:
    """True when ``token`` is inside the shape set (the deny rule does not fire)."""

    import regex  # same engine as the capability evaluator

    return regex.fullmatch(shape, token) is None


# ---------------------------------------------------------------------------
# Generated simulation helpers (written by the tool under .cod-agent/work/build)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WaveOptions:
    scope: str
    depth: int = 0
    start_ns: int = 0
    end_ns: int | None = None
    max_bytes: int = 16 * 1024 * 1024


def _wave_body(wave: WaveOptions, indent: str = "    ") -> list[str]:
    lines = [f'{indent}$dumpfile("{WAVE_FILE}");']
    lines.append(f"{indent}$dumplimit({wave.max_bytes});")
    if wave.start_ns > 0:
        lines.append(f"{indent}#({wave.start_ns});")
    lines.append(f"{indent}$dumpvars({wave.depth}, {wave.scope});")
    if wave.end_ns is not None and wave.end_ns > wave.start_ns:
        lines.append(f"{indent}#({wave.end_ns - wave.start_ns});")
        lines.append(f"{indent}$dumpoff;")
    return lines


_GUARD_FOOTER = (
    "  integer cod_status_fd;",
    "  reg cod_stop_hit = 1'b0;",
    "  final begin",
    f'    cod_status_fd = $fopen("{STATUS_FILE}", "w");',
    "    if (cod_status_fd != 0) begin",
    '      $fdisplay(cod_status_fd, "end_time_ns=%0.3f", $realtime);',
    '      $fdisplay(cod_status_fd, "stopped_by_guard=%0d", cod_stop_hit);',
    "      $fclose(cod_status_fd);",
    "    end",
    "  end",
)


def icarus_guard_source(stop_ns: int, flush_ns: int = 10_000) -> str:
    """Extra root module: stop time, periodic flush and an end-of-run status file."""

    return "\n".join([
        "// Generated by COD-Agent for one simulation run; not part of any lab submission.",
        "`timescale 1ns / 1ps",
        f"module {GUARD_MODULE};",
        *_GUARD_FOOTER,
        "  initial begin",
        f"    #({stop_ns});",
        "    cod_stop_hit = 1'b1;",
        f'    $display("[cod-agent] stop time reached ({stop_ns} ns)");',
        "    $finish;",
        "  end",
        f"  always #({flush_ns}) $fflush;",
        "endmodule",
        "",
    ])


def icarus_wave_source(wave: WaveOptions) -> str:
    return "\n".join([
        "// Generated by COD-Agent for one simulation run; not part of any lab submission.",
        "`timescale 1ns / 1ps",
        f"module {WAVE_MODULE};",
        "  initial begin",
        *_wave_body(wave),
        "  end",
        "endmodule",
        "",
    ])


def verilator_trace_config(wave: WaveOptions) -> str:
    """Verilator configuration file that traces only ``wave.scope`` (``wave.depth`` levels, 0 = all)."""

    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", wave.scope):
        raise ValueError(f"invalid trace scope: {wave.scope!r}")
    levels = f" -levels {wave.depth}" if wave.depth > 0 else ""
    return "\n".join([
        "`verilator_config",
        "// Generated by COD-Agent for one simulation run; not part of any lab submission.",
        'tracing_off -scope "*"',
        f'tracing_on -scope "{wave.scope}"{levels}',
        "",
    ])


def verilator_wrapper_source(top: str, stop_ns: int, wave: WaveOptions | None, flush_ns: int = 10_000) -> str:
    """Top module for Verilator: instantiates the testbench, stop time, flush, waves, status.

    Verilator 5 does not honour ``$dumplimit`` or ``$dumpoff`` and ignores the
    ``$dumpvars`` arguments (``verilator_trace_config`` restricts the scope), so
    the dump only gets a start delay; the caller ends the run at the window end.
    """

    lines = [
        "// Generated by COD-Agent for one simulation run; not part of any lab submission.",
        "`timescale 1ns / 1ps",
        f"module {VERILATOR_TOP};",
        f"  {top} {top} ();",
        *_GUARD_FOOTER,
        "  initial begin",
        f"    #({stop_ns});",
        "    cod_stop_hit = 1'b1;",
        f'    $display("[cod-agent] stop time reached ({stop_ns} ns)");',
        "    $finish;",
        "  end",
        f"  always #({flush_ns}) $fflush;",
    ]
    if wave is not None:
        lines.extend(["  initial begin", f'    $dumpfile("{WAVE_FILE}");'])
        if wave.start_ns > 0:
            lines.append(f"    #({wave.start_ns});")
        lines.extend([f"    $dumpvars({wave.depth}, {wave.scope});", "  end"])
    lines.extend(["endmodule", ""])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Output parsing
# ---------------------------------------------------------------------------

_VERILATOR_DIAG = re.compile(
    r"^%(?P<severity>Warning|Error)(?:-(?P<code>[A-Z0-9_]+))?:\s*(?:(?P<file>[^:\s][^:]*):(?P<line>\d+):(?:(?P<col>\d+):)?)?\s*(?P<msg>.*)$"
)
_ICARUS_DIAG = re.compile(
    r"^(?P<file>[^:\s][^:]*):(?P<line>\d+):\s*(?:(?P<severity>error|warning|sorry|syntax error)\b:?\s*)?(?P<msg>.*)$"
)
_COURSE_SOURCE_FILES = (
    "sources_1/new/async.v", "sources_1/new/vga.v", "sources_1/new/SEG7_LUT.sv", "sources_1/new/lab3/wb_mux_2.v",
    "sources_1/new/lab4/wb_mux_3.v", "sources_1/new/lab3/sram_tester.sv",
)


def origin_of(path: str | None) -> str:
    """Who owns a file: cod-agent (generated shims), scratch (model), course or student."""

    if not path:
        return "unknown"
    normalized = path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized.startswith((f"{BUILD_DIR}/", "../build/")):
        return "cod-agent"
    if normalized.startswith(f"{SCRATCH_DIR}/") or normalized.startswith(".cod-agent/"):
        return "scratch"
    anchored = f"/{normalized}"
    if "/sim_1/" in anchored or "/sources_1/new/common/" in anchored:
        return "course"
    if any(anchored.endswith(f"/{item}") for item in _COURSE_SOURCE_FILES):
        return "course"
    return "student"


_DIAGNOSTIC_SCAN_LIMIT = 5000
_ORIGIN_RANK = {"student": 0, "scratch": 1, "unknown": 2, "course": 3, "cod-agent": 4}


def parse_diagnostics(text: str, *, tool: str, limit: int = 50) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Structured warnings/errors from Verilator or Icarus output (bounded).

    ``counts`` covers every diagnostic; the returned list keeps all errors in
    order first, then the other diagnostics with the student's files first.
    """

    diagnostics: list[dict[str, Any]] = []
    counts = {"error": 0, "warning": 0}
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line or line.startswith(" "):
            continue
        item: dict[str, Any] | None = None
        if tool == "verilator":
            match = _VERILATOR_DIAG.match(line)
            if match:
                severity = "error" if match.group("severity") == "Error" else "warning"
                message = match.group("msg").strip()
                if severity == "error" and message.startswith("Exiting due to"):
                    continue
                item = {
                    "severity": severity,
                    "code": match.group("code") or "",
                    "file": match.group("file"),
                    "line": int(match.group("line")) if match.group("line") else None,
                    "column": int(match.group("col")) if match.group("col") else None,
                    "message": message[:400],
                }
        else:
            match = _ICARUS_DIAG.match(line)
            if match and not line.startswith("I give up"):
                label = (match.group("severity") or "").lower()
                message = match.group("msg").strip()
                if label in {"error", "syntax error"} or message.lower().startswith(("error", "unknown module")):
                    severity = "error"
                elif label in {"warning", "sorry"}:
                    severity = "warning"
                else:
                    severity = "error" if "error" in message.lower() else "note"
                if label == "syntax error":
                    message = "syntax error" + (f": {message}" if message else "")
                elif label == "sorry":
                    message = f"sorry（Icarus 不支持）: {message}"
                item = {
                    "severity": severity,
                    "code": "",
                    "file": match.group("file"),
                    "line": int(match.group("line")),
                    "column": None,
                    "message": message[:400],
                }
        if item is None:
            continue
        if item["severity"] in counts:
            counts[item["severity"]] += 1
        item["origin"] = origin_of(item["file"])
        if len(diagnostics) < _DIAGNOSTIC_SCAN_LIMIT:
            diagnostics.append(item)
    # Errors keep their order (later ones often cascade); among the rest the
    # student's own files come first so course-model warnings do not crowd them out.
    diagnostics.sort(key=lambda item: (item["severity"] != "error",
                                       0 if item["severity"] == "error" else _ORIGIN_RANK.get(item["origin"], 2)))
    return diagnostics[:limit], counts


def tail_lines(text: str, count: int, *, max_chars: int = 12_000) -> str:
    lines = text.splitlines()[-count:]
    tail = "\n".join(lines)
    return tail[-max_chars:]


_ICARUS_FINISH = re.compile(r"^(?P<file>\S+):(?P<line>\d+): \$(?P<kind>finish|stop) called at (?P<time>\d+) \((?P<unit>[^)]+)\)",
                            re.MULTILINE)
_VERILATOR_FINISH = re.compile(r"^- (?P<file>\S+):(?P<line>\d+): Verilog \$(?P<kind>finish|stop)", re.MULTILINE)
_VERILATOR_REPORT = re.compile(r"\$finish at (?P<time>[\d.]+\s*\w+)")
_ERROR_LINE = re.compile(r"(?i)\b(error|fail(?:ed|ure)?|assert(?:ion)?|fatal|mismatch|timeout)\b|%Error|\$fatal")


def parse_status_file(text: str | None) -> dict[str, Any]:
    status: dict[str, Any] = {"written": False}
    if not text or "end_time_ns=" not in text:
        return status
    status["written"] = True
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key == "end_time_ns":
            try:
                status["end_time_ns"] = float(value)
            except ValueError:
                pass
        elif key == "stopped_by_guard":
            status["stopped_by_guard"] = value.strip() == "1"
    return status


def summarize_simulation(log: str, *, simulator: str, error_limit: int = 20) -> dict[str, Any]:
    """Finish location/time and suspicious lines from a simulator log."""

    summary: dict[str, Any] = {"finished": False, "finish": None, "stop_time_reached": False, "errors": []}
    if simulator == "icarus":
        match = None
        for match in _ICARUS_FINISH.finditer(log):
            pass
        if match is not None:
            unit = match.group("unit")
            scale = {"1ps": 1, "1ns": 1000, "1fs": 0.001, "1us": 10**6}.get(unit.replace(" ", ""), None)
            time_value = int(match.group("time"))
            summary["finished"] = True
            summary["finish"] = {
                "kind": match.group("kind"),
                "file": match.group("file"),
                "line": int(match.group("line")),
                "time": f"{time_value} ({unit})",
                "time_ns": time_value * scale / 1000 if scale is not None else None,
            }
    else:
        match = None
        for match in _VERILATOR_FINISH.finditer(log):
            pass
        report = _VERILATOR_REPORT.search(log)
        if match is not None or report is not None:
            summary["finished"] = True
            summary["finish"] = {
                "kind": match.group("kind") if match else "finish",
                "file": match.group("file") if match else None,
                "line": int(match.group("line")) if match else None,
                "time": report.group("time") if report else None,
                "time_ns": None,
            }
    summary["stop_time_reached"] = "[cod-agent] stop time reached" in log
    errors = []
    for line in log.splitlines():
        if _ERROR_LINE.search(line) and "[cod-agent]" not in line:
            errors.append(line.strip()[:300])
            if len(errors) >= error_limit:
                break
    summary["errors"] = errors
    return summary


EXPLAIN_MAX_CHARS = 256 * 1024
_EXPLAIN_STR_LIMIT = 600
_EXPLAIN_LIST_LIMIT = 4
_EXPLAIN_KEYS = (
    "id", "tool", "severity", "title_zh", "explain_zh", "next_steps_zh", "related_cards",
    "count", "first_line", "line", "location", "subjects", "examples",
)


def _explain_value(value: Any) -> Any:
    if isinstance(value, str):
        return value if len(value) <= _EXPLAIN_STR_LIMIT else value[: _EXPLAIN_STR_LIMIT - 1] + "…"
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [_explain_value(item) for item in list(value)[:_EXPLAIN_LIST_LIMIT]]
    return _explain_value(str(value))


def explain_text(text: str, limit: int = 5) -> list[dict[str, Any]]:
    """Known-issue explanations for tool output, from ``cod_agent.analysis.logpatterns``.

    ``logpatterns.explain`` returns a dict whose ``matches`` list (most severe
    first) carries the curated Chinese title, explanation and next steps.  At
    most ``limit`` matches are kept, with bounded strings and lists.  Long text
    is analysed as head plus tail (``EXPLAIN_MAX_CHARS``); ``first_line`` is
    dropped then because it would refer to the excerpt.  Best effort: returns
    an empty list when the sibling module is missing or fails.
    """

    if not text or limit <= 0:
        return []
    try:
        from cod_agent.analysis.logpatterns import explain  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - optional sibling module
        return []
    trimmed = len(text) > EXPLAIN_MAX_CHARS
    if trimmed:
        head = EXPLAIN_MAX_CHARS * 3 // 4
        text = text[:head] + "\n" + text[-(EXPLAIN_MAX_CHARS - head):]
    try:
        report = explain(text, max_matches=limit)
    except Exception:  # noqa: BLE001 - explanations are best effort
        return []
    matches = report.get("matches") if isinstance(report, Mapping) else None
    if not isinstance(matches, (list, tuple)):
        return []
    converted: list[dict[str, Any]] = []
    for item in matches[:limit]:
        if not isinstance(item, Mapping):
            continue
        value = {key: _explain_value(item[key]) for key in _EXPLAIN_KEYS if key in item}
        if trimmed:
            value.pop("first_line", None)
        converted.append(value)
    return converted


# ---------------------------------------------------------------------------
# Host report for ``cod-agent doctor`` (Host process only)
# ---------------------------------------------------------------------------

_MARKS = {"ok": "✓", "info": "·", "warning": "!", "error": "✗"}


def host_doctor(
    workspace: Path,
    *,
    runner: Runner | None = None,
    include_vivado: bool = True,
    system: str | None = None,
) -> dict[str, Any]:
    """Probe the Host toolchain and inspect ``workspace`` (Host CLI only)."""

    system = system or platform.system()
    workspace = Path(workspace)
    home = str(Path.home())
    if runner is None:
        runner = HostRunner({"vivado": vivado_install_dirs(system)})
    which = getattr(runner, "which", None) or shutil.which
    results = probe_tools(runner, include_vivado=include_vivado, skip=macos_clt_skip(which, system=system))
    findings = toolchain_findings(results, system=system)
    findings.extend(workspace_path_findings(str(workspace.resolve()), system=system, home=home))
    try:
        username = os.environ.get("USERNAME") or os.environ.get("USER") or Path.home().name
    except Exception:  # noqa: BLE001
        username = ""
    findings.extend(host_identity_findings(platform.node(), username))
    project, project_issues = project_findings(HostFileView(workspace))
    findings.extend(project_issues)
    return {
        "tools": [item.to_dict() for item in compact_results(results)],
        "findings": [item.to_dict() for item in findings],
        "project": project.to_dict(),
        "workspace": redact_path(str(workspace.resolve()), home),
    }


def format_report(report: Mapping[str, Any]) -> str:
    lines = ["工具链："]
    for item in report.get("tools", []):
        status = item.get("status")
        mark = "✓" if status == "found" else "✗"
        value = item.get("version") if status == "found" else item.get("detail")
        lines.append(f"  {mark} {item.get('label')}：{value}")
    project = report.get("project") or {}
    if project.get("xpr"):
        lines.append(f"工程：{project.get('xpr')}（设计顶层 {project.get('design_top') or '?'}，"
                     f"仿真顶层 {project.get('sim_top') or '?'}）")
    issues = [item for item in report.get("findings", []) if item.get("severity") != "ok"]
    if issues:
        lines.append("")
        lines.append("需要注意：")
        for item in issues:
            lines.append(f"  {_MARKS.get(item.get('severity'), '·')} {item.get('title')}")
            if item.get("detail"):
                lines.append(f"      {item['detail']}")
            if item.get("evidence"):
                lines.append(f"      涉及：{item['evidence']}")
            if item.get("fix"):
                lines.append(f"      建议：{item['fix']}")
    return "\n".join(lines) + "\n"


def host_report(workspace: Path, *, runner: Runner | None = None, include_vivado: bool = True) -> str:
    """Text section for ``cod_agent.doctor.run_doctor``."""

    return format_report(host_doctor(workspace, runner=runner, include_vivado=include_vivado))


__all__ = [
    "DEFAULT_PLL", "Finding", "FileView", "HostFileView", "HostRunner", "PRESETS", "PROBE_SPECS", "PllConfig",
    "ProbeResult", "ProbeSpec", "ProjectInfo", "Runner", "ScreenIssue", "SimPreset", "WaveOptions",
    "format_report", "host_doctor", "host_report", "parse_diagnostics", "parse_pll_xci", "pll_shim_source",
    "probe_tools", "project_findings", "resolve_preset", "screen_hdl", "summarize_simulation", "toolchain_findings",
    "workspace_path_findings",
]
