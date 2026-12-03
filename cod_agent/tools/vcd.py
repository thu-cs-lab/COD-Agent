"""vcd_inspect: answer waveform-debugging questions about a VCD in the workspace.

Reads the beginning of a ``.vcd`` file (up to the Host read limit, 32 MiB in
the tutor) through ``ctx.runtime.filesystem`` under ``ctx.pid`` and runs one
streaming query from :mod:`cod_agent.analysis.vcd`: list signals, show value
changes, count toggles, find the first X/Z, find Wishbone requests that never
get a response, decode a UART TX line, or list Wishbone transactions.  It
never writes and never runs a simulator.
"""

from __future__ import annotations

import posixpath
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent_libos.tools.base import SyncAgentTool, ToolContext, ToolPolicy
from cod_agent.analysis.vcd import VcdError, VcdFile, VcdVar
from cod_agent.paths import RUN_DIR
from cod_agent.tools.logs import (
    NOTE_RESERVE_CHARS,
    OUTPUT_BUDGET_CHARS,
    normalize_workspace_path,
    problem,
    read_workspace_file,
    trim_lists,
)

VCD_READ_MAX_BYTES = 32 * 1024 * 1024
MAX_LIMIT = 500
MAX_NOTES = 12
MODE_LIMITS: dict[str, int] = {
    "signals": 200, "values": 40, "toggles": 40, "first_x": 20, "stuck": 10, "uart": 64, "wishbone": 30,
}
_POLICY = ToolPolicy(side_effects=False, idempotent=True, timeout_s=120.0)
_TAGS = ["cod-agent", "course", "analysis", "read", "waveform"]
_TX_RE = re.compile(r"^(?:(?:uart|serial|rs232)_?)?tx_?d?(?:_o|_out|_pin)?$|^o_?(?:uart_?)?txd?$", re.IGNORECASE)
_XSIM_HINT = (
    "在 testbench 里加 initial begin $dumpfile(\"wave.vcd\"); $dumpvars(0, tb); end，"
    "或在 XSim 的 Tcl 控制台用 open_vcd、log_vcd、run、close_vcd 导出 VCD。"
)
_OTHER_FORMATS = {
    ".wdb": "这是 XSim 的波形数据库（.wdb），不是 VCD，无法直接分析。" + _XSIM_HINT,
    ".wcfg": "这是 Vivado 的波形窗口配置（.wcfg），只记录显示哪些信号，不含波形数据。" + _XSIM_HINT,
    ".fst": "这是 FST 格式的波形，不是 VCD；Verilator/Icarus 可以改用 VCD 输出（如 Icarus 用 $dumpfile(\"wave.vcd\")）。",
    ".ghw": "这是 GHDL 的 GHW 波形，不是 VCD；请改用 --vcd=wave.vcd 导出。",
    ".lxt": "这是 LXT 格式的波形，不是 VCD；请改用 VCD 输出。",
    ".lxt2": "这是 LXT2 格式的波形，不是 VCD；请改用 VCD 输出。",
    ".vpd": "这是 VCS 的 VPD 波形，不是 VCD；请改用 $dumpfile/$dumpvars 输出 VCD。",
    ".fsdb": "这是 FSDB 波形，不是 VCD；请改用 $dumpfile/$dumpvars 输出 VCD。",
    ".wlf": "这是 ModelSim/Questa 的 WLF 波形，不是 VCD；请用 vcd file/vcd add 命令导出 VCD。",
}
_WHERE_NOTE = (
    "XSim 仿真时 $dumpfile 写出的 VCD 默认在 <项目名>.sim/sim_1/behav/xsim/ 下；"
    f"hdl_simulate 的波形和日志在 {RUN_DIR}/ 下。"
)

Signal = Annotated[str, Field(min_length=1, max_length=300)]
TimeValue = int | Annotated[str, Field(min_length=1, max_length=64)]


class VcdInspectArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        min_length=1,
        max_length=400,
        description=(
            "Workspace-relative path of a .vcd file, e.g. 'thinpad_top.sim/sim_1/behav/xsim/wave.vcd' or "
            f"'{RUN_DIR}/wave.vcd'."
        ),
    )
    mode: Literal["signals", "values", "toggles", "first_x", "stuck", "uart", "wishbone"] = Field(
        default="signals",
        description=(
            "signals: list signals (filter with signals), time range, Wishbone/UART candidates. "
            "values: value changes of the given signals. toggles: change counts, signals that never change. "
            "first_x: earliest X/Z. stuck: requests (signals, e.g. cyc+stb) without response (response, e.g. ack) "
            "for min_cycles clock edges, or a Wishbone bus via prefix. uart: decode 8N1 frames on a TX line "
            "(signals[0], auto-detected if omitted). wishbone: list bus transactions (prefix)."
        ),
    )
    signals: list[Signal] = Field(
        default_factory=list,
        max_length=64,
        description=(
            "Signal paths, unique suffixes (e.g. 'dut.pc') or globs ('*ack*'); for mode signals, substring filters."
        ),
    )
    response: list[Signal] = Field(
        default_factory=list, max_length=16, description="stuck mode: response signals such as 'ack' and 'err'."
    )
    prefix: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="Wishbone signal-group prefix, e.g. 'tb.dut.wbm_' or 'tb.dut.u_sram.wb_' (modes stuck, wishbone).",
    )
    clock: str | None = Field(
        default=None, min_length=1, max_length=300, description="Clock signal; auto-detected if omitted."
    )
    context: list[Signal] = Field(
        default_factory=list,
        max_length=8,
        description="stuck mode: extra signals to show while waiting (e.g. address).",
    )
    start: TimeValue | None = Field(
        default=None, description="Window start: VCD ticks (e.g. 120000) or a time with unit (e.g. '120ns', '1.5us')."
    )
    end: TimeValue | None = Field(default=None, description="Window end, same forms as start.")
    limit: int | None = Field(
        default=None, ge=1, le=MAX_LIMIT, description="Most items to list (signals, changes per signal, frames, ...)."
    )
    min_cycles: int = Field(default=16, ge=1, le=1_000_000, description="stuck mode: clock edges without a response.")
    baud: float | None = Field(
        default=None, gt=0, le=20_000_000, description="uart mode: expected baud; estimated if omitted."
    )

    @field_validator("start", "end", mode="before")
    @classmethod
    def _no_booleans(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("times must be VCD ticks or strings such as '120ns', not booleans")
        return value


class VcdInspectOutput(BaseModel):
    path: str | None = None
    mode: str | None = None
    bytes_read: int | None = None
    file_truncated: bool = False
    summary: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    notes_zh: list[str] = Field(default_factory=list)
    output_trimmed: bool = False
    error: dict[str, Any] | None = None


def _summary(vcd: VcdFile) -> dict[str, Any]:
    return {key: value[:120] if isinstance(value, str) else value for key, value in vcd.summary().items()}


def _tx_lines(vcd: VcdFile) -> list[VcdVar]:
    """One TX-like 1-bit signal per distinct net (identifier code), shallowest first."""

    shallowest: dict[str, VcdVar] = {}
    for var in vcd.header.vars:
        if var.width == 1 and var.is_bits and _TX_RE.match(var.leaf):
            known = shallowest.get(var.code)
            if known is None or (var.depth, var.path) < (known.depth, known.path):
                shallowest[var.code] = var
    return sorted(shallowest.values(), key=lambda var: (var.depth, var.path))


def _uart_signal(vcd: VcdFile, args: VcdInspectArgs, notes: list[str]) -> str:
    if args.signals:
        if len(args.signals) > 1:
            notes.append(f"uart 模式一次只分析一条串口线，已分析 {args.signals[0]}。")
        return args.signals[0]
    lines = _tx_lines(vcd)
    if not lines:
        hints = [var.path for var in vcd.header.vars
                 if var.width == 1 and any(word in var.leaf.lower() for word in ("tx", "rx", "uart", "serial"))]
        raise VcdError("没有找到串口发送线（如 txd），请在 signals 中给出 1 位的串口信号。",
                       code="missing_signals", candidates=hints[:10])
    chosen = lines[0]
    others = [var.path for var in lines[1:6]]
    message = f"自动选择了串口线 {chosen.path}"
    notes.append(message + (f"；其他候选：{'、'.join(others)}，可以用 signals 指定。" if others else "。"))
    return chosen.path


def _query(vcd: VcdFile, args: VcdInspectArgs, notes: list[str]) -> dict[str, Any]:
    limit = args.limit or MODE_LIMITS[args.mode]
    window = {"start": args.start, "end": args.end}
    if args.mode == "signals":
        if args.start is not None or args.end is not None:
            notes.append("signals 模式列出全部信号，忽略 start/end。")
        result = vcd.list_signals(args.signals, limit=limit)
        span = vcd.time_range()
        result["time_range"] = {"start": span["start"], "end": span["end"]}
        result["scan"] = span["scan"]
        result["notes"] = [*result.get("notes", []), *span.get("notes", [])]
        if span["end"] is None:
            result["notes"].append("这个 VCD 只有头部，没有任何值变化：仿真可能在开始 dump 之前就结束了，或者 $dumpvars 没有执行。")
        result["wishbone_candidates"] = vcd.wishbone_candidates()[:8]
        result["uart_candidates"] = [var.path for var in _tx_lines(vcd)[:8]]
        return result
    if args.mode == "values":
        if not args.signals:
            raise VcdError("values 模式需要 signals（信号名或通配符，如 tb.dut.pc 或 *ack*）。", code="missing_signals")
        return vcd.values(args.signals, limit=limit, **window)
    if args.mode == "toggles":
        return vcd.toggles(args.signals or ["*"], limit=limit, **window)
    if args.mode == "first_x":
        return vcd.first_x(args.signals, limit=limit, **window)
    if args.mode == "stuck":
        return vcd.stuck(
            args.signals, args.response, prefix=args.prefix, clock=args.clock, context=args.context,
            min_cycles=args.min_cycles, limit=limit, **window,
        )
    if args.mode == "uart":
        return vcd.uart(_uart_signal(vcd, args, notes), baud=args.baud, limit=limit, **window)
    return vcd.wishbone(args.prefix, clock=args.clock, limit=limit, **window)


class VcdInspectTool(SyncAgentTool[VcdInspectArgs]):
    name = "vcd_inspect"
    description = (
        "Inspect a VCD waveform in the workspace without a GUI: list signals, show value changes in a time window, "
        "count toggles, find the earliest X/Z, find Wishbone requests stuck without ack, decode UART TX bytes, or "
        "list Wishbone transactions with latency. Times accept VCD ticks or units such as '1.5us'. Very large "
        "files are analysed up to the read limit. Read-only."
    )
    args_schema = VcdInspectArgs
    output_schema = VcdInspectOutput
    policy = _POLICY
    tags = _TAGS

    def run(self, args: VcdInspectArgs, ctx: ToolContext) -> dict[str, Any]:
        output = VcdInspectOutput(mode=args.mode)
        path, issue = normalize_workspace_path(args.path)
        if issue is not None or path is None:
            output.error = issue
            return output.model_dump()
        output.path = path
        message = _OTHER_FORMATS.get(posixpath.splitext(path)[1].lower())
        if message is not None:
            output.error = problem("unsupported_format", message)
            return output.model_dump()
        read, issue = read_workspace_file(ctx, path, VCD_READ_MAX_BYTES, suffixes=(".vcd",))
        if issue is not None or read is None:
            output.error = issue
            if issue is not None and issue["code"] == "not_found":
                output.notes_zh.append(_WHERE_NOTE)
            return output.model_dump()
        output.bytes_read = len(read.data)
        output.file_truncated = read.truncated
        notes: list[str] = []
        try:
            vcd = VcdFile(read.data, truncated=read.truncated)
            output.summary = _summary(vcd)
            result = _query(vcd, args, notes)
        except VcdError as exc:
            output.error = exc.to_dict()
            output.notes_zh = notes
            return output.model_dump()
        except Exception as exc:  # noqa: BLE001 - damaged bytes reach parser paths no rule anticipates
            output.error = problem(
                "invalid_vcd",
                f"无法分析这个 VCD（{type(exc).__name__}）：文件内容可能已损坏，或者是在仿真写入过程中读取的。"
                "请重新运行仿真生成完整的 VCD 后再试。",
            )
            output.notes_zh = notes
            return output.model_dump()
        notes.extend(result.pop("notes", []))
        if len(notes) > MAX_NOTES:  # keep the first notes and the scan notes (truncation, $dumpoff) at the end
            hidden = len(notes) - MAX_NOTES
            notes = [*notes[:MAX_NOTES - 4], f"另有 {hidden} 条说明省略。", *notes[-4:]]
        output.result = result
        output.notes_zh = notes
        dumped = output.model_dump()
        if trim_lists(dumped, "result", OUTPUT_BUDGET_CHARS - NOTE_RESERVE_CHARS):
            dumped["output_trimmed"] = True
            dumped["notes_zh"].append("结果过长，部分列表被截短；请缩小 signals、时间窗口（start/end）或 limit 后再查。")
        return dumped


TOOLS = (VcdInspectTool,)
