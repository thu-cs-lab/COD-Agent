"""COD-Agent analysis tools (explain_log, rv32_decode, vcd_inspect) through the Agent libOS tool broker.

Offline and deterministic: the tools read workspace files only through the
filesystem primitive under the calling process, so these tests cover the
granted path (audited reads), the correctable problems the model gets back as
structured errors, head-only reads beyond the Host read limit, output sizing,
and the denial path when the turn holds no (or a narrower) workspace grant.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from agent_libos import Runtime
from agent_libos.config import DEFAULT_CONFIG, AgentLibOSConfig
from agent_libos.substrate import LocalResourceProviderSubstrate

from cod_agent.tools import logs as logs_tools
from cod_agent.tools import rv32 as rv32_tools
from cod_agent.tools import vcd as vcd_tools
from cod_agent.tools.logs import OUTPUT_BUDGET_CHARS

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "cod_agent" / "analysis"
VCD_FIXTURE = FIXTURES / "wb_uart_icarus.vcd"
MODULES = (logs_tools, rv32_tools, vcd_tools)
TOOL_TYPES = [tool_type for module in MODULES for tool_type in module.TOOLS]
TOOL_NAMES = ["explain_log", "rv32_decode", "vcd_inspect"]
WORKSPACE_READ = {"resource": "filesystem:workspace:*", "rights": ["read"]}
SCRATCH_READ = {"resource": "filesystem:workspace:.cod-agent/work/*", "rights": ["read"]}
LOG_PATH = "thinpad_top.runs/synth_1/runme.log"
WAVE_PATH = ".cod-agent/work/sim/wave.vcd"
FS_READ = "primitive.filesystem.read_bytes"

SYNTH_LOG = (
    "#\n"
    "# Vivado v2019.2 (64-bit)\n"
    "#\n"
    "INFO: [Synth 8-6157] synthesizing module 'thinpad_top' "
    "[D:/cod/lab5/thinpad_top.srcs/sources_1/new/thinpad_top.sv:3]\n"
    "WARNING: [Synth 8-327] inferring latch for variable 'alu_result_reg' "
    "[D:/cod/lab5/thinpad_top.srcs/sources_1/new/alu.sv:21]\n"
    "WARNING: [Synth 8-327] inferring latch for variable 'flag_reg' "
    "[D:/cod/lab5/thinpad_top.srcs/sources_1/new/alu.sv:30]\n"
    "ERROR: [Synth 8-439] module 'pll_example' not found "
    "[D:/cod/lab5/thinpad_top.srcs/sources_1/new/thinpad_top.sv:117]\n"
    "ERROR: [Common 17-39] 'synth_design' failed due to earlier errors.\n"
)

# One line per distinct signature, enough to exceed the output budget at max_matches=30.
MANY_SIGNATURES = "\n".join([
    "WARNING: [Synth 8-327] inferring latch for variable 'alu_result_reg' [D:/cod/lab5/alu.sv:21]",
    "CRITICAL WARNING: [Synth 8-6859] multi-driven net on pin Q with 1st driver pin 'u_uart/txd_reg/Q' "
    "[D:/cod/uart.sv:57]",
    "ERROR: [DRC MDRV-1] Multiple Driver Nets: Net u_cpu/pc[3] has multiple drivers: "
    "u_cpu/pc_reg[3]/Q, u_cpu/n_reg[3]/Q.",
    "CRITICAL WARNING: [Synth 8-295] found timing loop. [D:/cod/lab4/wb_arbiter.sv:20]",
    "WARNING: [Synth 8-3848] Net leds in module/entity lab2_top does not have driver. [D:/cod/lab2/lab2_top.sv:12]",
    "ERROR: [VRFC 10-2989] 'alu_op' is not declared [D:/cod/lab2/alu.sv:30]",
    "ERROR: [VRFC 10-4982] syntax error near 'endmodule' [D:/cod/lab2/alu.sv:45]",
    "ERROR: [Synth 8-439] module 'pll_example' not found [D:/cod/lab6/thinpad_top.sv:117]",
    "ERROR: [DRC NSTD-1] Unspecified I/O Standard: 2 out of 118 logical ports use I/O standard (IOSTANDARD) value "
    "'DEFAULT', instead of a user assigned specific value. Problem ports: uart_tx, uart_rx.",
    "ERROR: [DRC UCIO-1] Unconstrained Logical Port: 2 out of 118 logical ports have no user assigned specific "
    "location constraint (LOC). Problem ports: uart_tx, uart_rx.",
    "CRITICAL WARNING: [Vivado 12-584] No ports matched 'clk_50M'. [D:/cod/lab6/thinpad_top.xdc:3]",
    "ERROR: [Place 30-494] The design is empty",
    "CRITICAL WARNING: [Timing 38-282] The design failed to meet the timing requirements. Please see the timing "
    "summary report for details on the timing violations.",
    "FATAL_ERROR: Iteration limit 10000 is reached. Possible zero delay oscillation detected where simulation time "
    "can not advance. Please check your source code.",
    "ERROR: [XSIM 43-3238] Failed to link the design.",
    "%Warning-LATCH: alu.sv:10:5: Latch inferred for signal 'alu.result' (not all control paths of combinational "
    "always assign a value)",
    "%Warning-UNOPTFLAT: wb_arbiter.sv:20:17: Signal unoptimizable: Circular combinational logic: 'wb_arbiter.grant'",
    "%Warning-BLKSEQ: regfile.sv:15:16: Blocking assignment '=' in sequential logic process",
    "%Warning-CASEINCOMPLETE: decoder.sv:30:5: Case values incompletely covered (example pattern 0x5)",
    "%Error: tb.sv:20:9: Can't find definition of variable: 'clk_cnt'",
    "thinpad_top.sv:117: error: Unknown module type: pll_example",
    "alu.v:20: error: result is not a valid l-value in tb.u_alu.",
    "lab3_top.sv:70: warning: Port 3 (addr) of sram_controller expects 20 bits, got 32.",
    "kern/trap.S:21: Error: unrecognized opcode `csrr t0,mcause', extension `zicsr' required",
    "kern/init.S:40: Error: unrecognized opcode `fence.i', extension `zifencei' required",
    "test/bitmanip.S:5: Error: unrecognized opcode `pcnt a0,a1'",
    "user/test.S:20: Error: illegal operands `addi a0,a0,4096'",
    "/bin/sh: 1: riscv64-unknown-elf-gcc: not found",
    "make: *** No rule to make target 'kern/utils.S', needed by 'kern/utils.o'.  Stop.",
    "make: *** [Makefile:39: kernel.elf] Error 1",
    "qemu-system-riscv32: -serial tcp::6666,server: Failed to find an available port: Address already in use",
    "ModuleNotFoundError: No module named 'serial'",
    "supervisor reported an exception during execution",
]) + "\n"


def _chars(payload: Any) -> int:
    return len(json.dumps(payload, ensure_ascii=True, default=str))


def _limited_config(limit: int) -> AgentLibOSConfig:
    tools = dataclasses.replace(
        DEFAULT_CONFIG.tools, filesystem_read_hard_limit_bytes=limit, filesystem_read_max_bytes=limit
    )
    return dataclasses.replace(DEFAULT_CONFIG, tools=tools)


@contextmanager
def _session(
    workspace: Path, grants: list[dict[str, Any]], *, config: AgentLibOSConfig | None = None
) -> Iterator[tuple[Runtime, str]]:
    """A process holding Human output authority, the given workspace grants and the analysis tools."""

    workspace.mkdir(parents=True, exist_ok=True)
    runtime = Runtime.open("local", substrate=LocalResourceProviderSubstrate(workspace), config=config)
    try:
        handles = [
            runtime.tools.register_tool(tool_type(), registered_by="cod-agent.host", ephemeral=True)
            for tool_type in TOOL_TYPES
        ]
        pid = runtime.process.spawn(
            image="base-agent:v0",
            goal="explain why the lab build fails",
            authority_manifest={
                "authorized_capabilities": [
                    *grants,
                    {"resource": DEFAULT_CONFIG.runtime.default_human_resource, "rights": ["write"]},
                ],
                "approval_policy": {"requestable_capabilities": []},
            },
        )
        runtime.tools.configure_process_tools(pid, handles, assigned_by="test")
        yield runtime, pid
    finally:
        runtime.close()


def _call(runtime: Runtime, pid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    result = runtime.tools.call(pid, name, args)
    assert result.ok, result.error
    assert _chars(result.payload) <= OUTPUT_BUDGET_CHARS
    return result.payload


def _actions(runtime: Runtime, since: int = 0) -> list[str]:
    return [record.action for record in runtime.audit.trace()[since:]]


def _lab(tmp_path: Path) -> Path:
    workspace = tmp_path / "lab"
    log = workspace / LOG_PATH
    log.parent.mkdir(parents=True)
    log.write_bytes(b"\xff\xfe" + SYNTH_LOG.replace("\n", "\r\n").encode("utf-16-le"))
    wave = workspace / WAVE_PATH
    wave.parent.mkdir(parents=True)
    shutil.copyfile(VCD_FIXTURE, wave)
    return workspace


def _ids(payload: dict[str, Any]) -> list[str]:
    return [item["id"] for item in payload["matches"]]


def test_analysis_tools_declare_read_only_policies_without_shell_grants() -> None:
    tools = [tool_type() for tool_type in TOOL_TYPES]

    assert [tool.name for tool in tools] == TOOL_NAMES
    for module in MODULES:
        assert len(module.TOOLS) == 1
        assert not hasattr(module, "shell_grants")
    for tool in tools:
        assert tool.policy.side_effects is False and tool.policy.idempotent is True
        assert tool.policy.declared_confirmation_required is False
        assert tool.policy.timeout_s is not None and tool.policy.timeout_s <= 120
        assert tool.args_schema.model_config.get("extra") == "forbid"
        assert {"cod-agent", "course", "analysis"} <= set(tool.tags)
        assert tool.description.isascii()


def test_analysis_tools_are_registered_with_the_course_tool_set() -> None:
    from cod_agent.tools import course_tool_names

    assert set(TOOL_NAMES) <= set(course_tool_names())


def test_rv32_decode_runs_without_any_workspace_authority(tmp_path: Path) -> None:
    with _session(tmp_path / "lab", []) as (runtime, pid):
        assert not any(cap.resource.startswith("filesystem:") for cap in runtime.capability.capabilities_for(pid))
        assert not any(runtime.tools.has_side_effects(name) for name in TOOL_NAMES)
        before = len(runtime.audit.trace())

        decoded = _call(runtime, pid, "rv32_decode", {
            "words": ["0x00a50533 0x34202573, 0x0a20d1b3", "zz", 0xFE5FF06F], "pc": "0x80000000",
        })
        ratified = _call(runtime, pid, "rv32_decode", {"words": ["0a20d1b3"], "bitmanip": "1.0"})

        actions = _actions(runtime, before)

    assert (decoded["count"], decoded["valid"], decoded["error"]) == (5, 4, None)
    add, csr, bitmanip, bad, jump = decoded["instructions"]
    assert (add["pc"], add["asm"], add["extension"]) == ("0x80000000", "add a0, a0, a0", "RV32I")
    assert (csr["pc"], csr["alias"]) == ("0x80000004", "csrr a0, mcause")
    assert (bitmanip["mnemonic"], bitmanip["bitmanip_version"]) == ("max", "0.92")
    assert bitmanip["other_version"]["asm"] == "minu gp, ra, sp"
    assert bad["input"] == "zz" and bad["valid"] is False and bad["pc"] == "0x8000000c" and bad["error_zh"]
    assert (jump["alias"], jump["target"]) == ("j 0x7ffffff4", "0x7ffffff4")
    assert any("error_zh" in note for note in decoded["notes_zh"])
    assert ratified["instructions"][0]["mnemonic"] == "minu"
    assert "tool.call" in actions
    assert not any(action.startswith("primitive.filesystem") for action in actions)


def test_rv32_decode_reports_correctable_problems_and_fits_the_output_budget(tmp_path: Path) -> None:
    with _session(tmp_path / "lab", []) as (runtime, pid):
        too_many = _call(runtime, pid, "rv32_decode", {"words": ["0x00a50533 0x00a50533"] * 33})
        bad_pc = _call(runtime, pid, "rv32_decode", {"words": ["0x00a50533"], "pc": "start"})
        full = _call(runtime, pid, "rv32_decode", {"words": ["0x0a20d1b3"] * 64, "pc": 0x80000000})
        unknown_arg = runtime.tools.call(pid, "rv32_decode", {"words": ["0x00a50533"], "radix": 16})
        empty = runtime.tools.call(pid, "rv32_decode", {"words": []})
        boolean = runtime.tools.call(pid, "rv32_decode", {"words": [True]})

    assert too_many["error"]["code"] == "too_many_words" and too_many["instructions"] == []
    assert "66" in too_many["error"]["message_zh"]
    assert bad_pc["error"]["code"] == "invalid_pc"
    assert (full["count"], full["valid"], full["omitted"], full["detail_trimmed"]) == (64, 64, 0, True)
    assert full["instructions"][63]["pc"] == "0x800000fc"
    assert "notes_zh" in full["instructions"][0]
    assert not any("notes_zh" in item for item in full["instructions"][1:])
    for rejected in (unknown_arg, empty, boolean):
        assert not rejected.ok
        assert rejected.payload["error"]["code"] == "validation_error"


def test_explain_log_text_mode_reads_no_workspace_files(tmp_path: Path) -> None:
    with _session(tmp_path / "lab", []) as (runtime, pid):
        before = len(runtime.audit.trace())
        explained = _call(runtime, pid, "explain_log", {"text": SYNTH_LOG})
        actions = _actions(runtime, before)

    assert explained["source"] == "text" and explained["path"] is None and explained["error"] is None
    assert _ids(explained) == ["vivado-module-not-found", "vivado-failed-earlier", "vivado-latch-inferred"]
    latch = explained["matches"][2]
    assert (latch["count"], latch["first_line"], latch["subjects"]) == (2, 5, ["alu_result_reg", "flag_reg"])
    assert latch["location"] == "new/alu.sv:21"
    assert explained["first_error"]["line"] == 7
    assert explained["first_error"]["id"] == "vivado-module-not-found"
    assert explained["detected"] == {"vivado": "2019.2"}
    assert not any(action.startswith("primitive.filesystem") for action in actions)


def test_explain_log_reads_a_utf16_workspace_log_through_the_filesystem_primitive(tmp_path: Path) -> None:
    with _session(_lab(tmp_path), [WORKSPACE_READ]) as (runtime, pid):
        before = len(runtime.audit.trace())
        explained = _call(
            runtime, pid, "explain_log", {"path": "thinpad_top.runs\\synth_1\\runme.log", "max_matches": 2}
        )
        actions = _actions(runtime, before)

    assert (explained["source"], explained["path"], explained["encoding"]) == ("file", LOG_PATH, "utf-16-le")
    assert explained["file_truncated"] is False and explained["bytes_read"] > 0
    assert _ids(explained) == ["vivado-module-not-found", "vivado-failed-earlier"]
    assert explained["omitted"] == 1
    assert any("1 类消息" in note for note in explained["notes_zh"])
    assert explained["first_error"]["line"] == 7
    assert FS_READ in actions


def test_explain_log_returns_correctable_path_problems(tmp_path: Path) -> None:
    workspace = _lab(tmp_path)
    (tmp_path / "outside.log").write_text("ERROR: secret outside the lab\n", encoding="utf-8")
    (workspace / "thinpad_top.runs/impl_1").mkdir(parents=True)
    (workspace / "thinpad_top.runs/impl_1/thinpad_top.bit").write_bytes(bytes(range(256)) * 8)
    with _session(workspace, [WORKSPACE_READ]) as (runtime, pid):
        before = len(runtime.audit.trace())
        typo = _call(runtime, pid, "explain_log", {"path": "thinpad_top.runs/synth_1/runme.lg"})
        folder = _call(runtime, pid, "explain_log", {"path": "thinpad_top.runs/synth_1/"})
        bitstream = _call(runtime, pid, "explain_log", {"path": "thinpad_top.runs/impl_1/thinpad_top.bit"})
        absolute = [
            _call(runtime, pid, "explain_log", {"path": path})
            for path in ("/etc/passwd", "C:\\Users\\student\\runme.log", "~/runme.log", "\\\\server\\share\\a.log")
        ]
        escaping = [
            _call(runtime, pid, "explain_log", {"path": path})
            for path in ("../outside.log", "a/../../outside.log", ".")
        ]
        neither = _call(runtime, pid, "explain_log", {})
        both = _call(runtime, pid, "explain_log", {"text": "ERROR: x", "path": LOG_PATH})
        actions = _actions(runtime, before)

    assert typo["error"]["code"] == "not_found"
    assert typo["error"]["candidates"][0] == LOG_PATH
    assert folder["error"]["code"] == "is_directory"
    assert folder["error"]["candidates"] == [LOG_PATH]
    assert bitstream["error"]["code"] == "not_text" and bitstream["bytes_read"] is None
    assert [item["error"]["code"] for item in absolute] == ["absolute_path"] * 4
    assert all(item["path"] is None for item in absolute)
    assert [item["error"]["code"] for item in escaping] == ["outside_workspace"] * 3
    assert neither["error"]["code"] == both["error"]["code"] == "need_text_or_path"
    assert all(item["matches"] == [] for item in (typo, folder, bitstream, *absolute, *escaping, neither, both))
    assert FS_READ not in actions


def test_explain_log_analyses_only_the_head_of_a_log_beyond_the_read_limit(tmp_path: Path) -> None:
    workspace = tmp_path / "lab"
    log = workspace / "build.log"
    log.parent.mkdir(parents=True)
    filler = "".join(f"INFO: [Synth 8-6155] done synthesizing module 'm{index}'\n" for index in range(400))
    log.write_text(
        "ERROR: [Synth 8-439] module 'pll_example' not found [D:/cod/lab6/thinpad_top.sv:117]\n"
        + filler + "ERROR: [Place 30-494] The design is empty\n",
        encoding="utf-8",
    )
    with _session(workspace, [WORKSPACE_READ], config=_limited_config(4096)) as (runtime, pid):
        explained = _call(runtime, pid, "explain_log", {"path": "build.log"})

    assert explained["file_truncated"] is True and explained["bytes_read"] == 4096
    assert _ids(explained) == ["vivado-module-not-found"]
    assert any("4 KiB" in note and "开头" in note for note in explained["notes_zh"])


def test_explain_log_fits_many_signatures_into_the_output_budget(tmp_path: Path) -> None:
    with _session(tmp_path / "lab", []) as (runtime, pid):
        explained = _call(runtime, pid, "explain_log", {"text": MANY_SIGNATURES, "max_matches": 30})

    signatures = explained["summary"]["signatures"]
    assert signatures > 30
    assert len(explained["matches"]) == 30
    assert len(explained["matches"]) + explained["omitted"] == signatures
    assert explained["matches"][0]["explain_zh"] and explained["matches"][0]["next_steps_zh"]
    assert "explain_zh" not in explained["matches"][-1]
    assert any("控制输出长度" in note for note in explained["notes_zh"])
    assert explained["first_error"] is not None


def test_analysis_tools_cannot_read_workspace_files_without_a_grant(tmp_path: Path) -> None:
    with _session(_lab(tmp_path), []) as (runtime, pid):
        before = len(runtime.audit.trace())
        log = runtime.tools.call(pid, "explain_log", {"path": LOG_PATH})
        wave = runtime.tools.call(pid, "vcd_inspect", {"path": WAVE_PATH, "mode": "uart"})
        missing = runtime.tools.call(pid, "explain_log", {"path": "thinpad_top.runs/synth_1/nothing.log"})
        actions = _actions(runtime, before)
        failures = [
            record for record in runtime.store.list_audit()
            if record.action == "tool.call" and record.decision.get("ok") is False
        ]

    for result in (log, wave, missing):
        assert not result.ok
        assert result.payload["error"]["code"] == "permission_denied"
        assert (result.error or "").startswith("permission_denied: CapabilityDenied")
        assert "pll_example" not in json.dumps(result.payload, ensure_ascii=False)
    assert FS_READ not in actions
    assert sorted(record.decision.get("tool") for record in failures) == ["explain_log", "explain_log", "vcd_inspect"]
    assert all(record.decision["error"]["error_type"] == "CapabilityDenied" for record in failures)


def test_analysis_tools_stay_inside_a_narrower_scratch_grant(tmp_path: Path) -> None:
    with _session(_lab(tmp_path), [SCRATCH_READ]) as (runtime, pid):
        wave = _call(runtime, pid, "vcd_inspect", {"path": WAVE_PATH, "mode": "uart"})
        log = runtime.tools.call(pid, "explain_log", {"path": LOG_PATH})
        missing = runtime.tools.call(pid, "explain_log", {"path": "thinpad_top.runs/synth_1/nothing.log"})

    assert wave["result"]["text"] == "OK"
    for denied in (log, missing):
        assert not denied.ok
        assert denied.payload["error"]["code"] == "permission_denied"


def test_vcd_inspect_answers_waveform_queries(tmp_path: Path) -> None:
    with _session(_lab(tmp_path), [WORKSPACE_READ]) as (runtime, pid):
        before = len(runtime.audit.trace())

        def inspect(mode: str, **extra: Any) -> dict[str, Any]:
            payload = _call(runtime, pid, "vcd_inspect", {"path": WAVE_PATH, "mode": mode, **extra})
            assert payload["error"] is None, payload["error"]
            assert (payload["path"], payload["mode"], payload["file_truncated"]) == (WAVE_PATH, mode, False)
            assert payload["summary"]["signals"] == 45
            return payload["result"] | {"notes_zh": payload["notes_zh"]}

        signals = inspect("signals", signals=["wbm_"])
        values = inspect("values", signals=["tb.wbm_stb_o"], start="300ns", end="1us")
        toggles = inspect("toggles")
        from_zero = inspect("toggles", start=0, end="10us")
        first_x = inspect("first_x")
        stuck = inspect("stuck", prefix="tb.wbm_")
        uart = inspect("uart")
        wishbone = inspect("wishbone", prefix="tb.wbm_", limit=3)
        actions = _actions(runtime, before)

    assert signals["total_signals"] == 45 and signals["matched"] == 8
    assert signals["time_range"] == {"start": "0", "end": "182.35 us"}
    assert {item["prefix"] for item in signals["wishbone_candidates"]} == {"tb.wbm_", "tb.u_ram.wb_"}
    assert signals["uart_candidates"][0] == "tb.uart_txd"
    stb = values["signals"][0]
    assert (stb["path"], stb["initial"]) == ("tb.wbm_stb_o", "0")
    assert stb["changes"] == [["350 ns", "1"], ["550 ns", "0"], ["650 ns", "1"], ["850 ns", "0"], ["950 ns", "1"]]
    assert any(item["path"] == "tb.dangling" for item in toggles["never_changed"])
    # A window from time 0 must not count the dumped initial values as changes.
    assert from_zero["never_changed_total"] == toggles["never_changed_total"] == 5
    assert any(item["path"] == "tb.dangling" for item in from_zero["never_changed"])
    reset = next(row for row in from_zero["changed"] if row["path"] == "tb.rst")
    assert (reset["changes"], reset["first_change"]) == (1, "250 ns")
    assert (first_x["became_x"][0]["path"], first_x["became_x"][0]["time"]) == ("tb.u_ram.wb_dat_o", "6.15 us")
    assert stuck["stuck_total"] == 1 and stuck["stuck"][0]["status"] == "request_dropped"
    assert (uart["signal"], uart["text"], uart["nearest_standard_baud"]) == ("tb.uart_txd", "OK", 115200)
    assert any("自动选择了串口线 tb.uart_txd" in note for note in uart["notes_zh"])
    summary = wishbone["summary"]
    assert (summary["transactions"], summary["reads"], summary["writes"], summary["aborted"]) == (8, 4, 4, 1)
    assert len(wishbone["transactions"]) == 3
    assert actions.count(FS_READ) == 8


def test_vcd_inspect_returns_correctable_query_problems(tmp_path: Path) -> None:
    workspace = _lab(tmp_path)
    (workspace / ".cod-agent/work/sim/wave.wdb").write_bytes(b"\x00wdb")
    (workspace / ".cod-agent/work/sim/header_only.vcd").write_text(
        "$timescale 1ns $end\n$scope module tb $end\n$var wire 1 ! clk $end\n$upscope $end\n$enddefinitions $end\n",
        encoding="utf-8",
    )
    with _session(workspace, [WORKSPACE_READ]) as (runtime, pid):
        def inspect(**args: Any) -> dict[str, Any]:
            payload = _call(runtime, pid, "vcd_inspect", {"path": WAVE_PATH, **args})
            assert payload["result"] == {}
            return payload["error"]

        typo = _call(runtime, pid, "vcd_inspect", {"path": ".cod-agent/work/sim/wav.vcd"})
        database = _call(runtime, pid, "vcd_inspect", {"path": ".cod-agent/work/sim/wave.wdb"})
        header_only = _call(runtime, pid, "vcd_inspect", {"path": ".cod-agent/work/sim/header_only.vcd"})
        not_vcd = inspect(path=LOG_PATH)
        absolute = inspect(path="D:/cod/lab/wave.vcd")
        unknown = inspect(mode="values", signals=["wbm_stb"])
        no_signals = inspect(mode="values")
        two_buses = inspect(mode="stuck")
        bad_time = inspect(mode="values", signals=["*stb*"], start="soon")
        reversed_window = inspect(mode="values", signals=["*stb*"], start="2us", end="1us")
        not_a_mode = runtime.tools.call(pid, "vcd_inspect", {"path": WAVE_PATH, "mode": "spectrum"})
        boolean_time = runtime.tools.call(pid, "vcd_inspect", {"path": WAVE_PATH, "mode": "values", "start": True})

    assert typo["error"]["code"] == "not_found" and typo["error"]["candidates"][0] == WAVE_PATH
    assert any(".sim/sim_1/behav/xsim/" in note for note in typo["notes_zh"])
    assert database["error"]["code"] == "unsupported_format" and "$dumpfile" in database["error"]["message_zh"]
    assert database["bytes_read"] is None
    assert header_only["error"] is None and header_only["result"]["time_range"] == {"start": None, "end": None}
    assert any("只有头部" in note for note in header_only["notes_zh"])
    assert not_vcd["code"] == "not_vcd"
    assert absolute["code"] == "absolute_path"
    assert unknown["code"] == "signal_not_found" and "tb.wbm_stb_o" in unknown["candidates"]
    assert no_signals["code"] == "missing_signals"
    assert two_buses["code"] == "ambiguous_bus"
    assert two_buses["candidates"] == ["tb.wbm_ (master)", "tb.u_ram.wb_ (slave)"]
    assert bad_time["code"] == reversed_window["code"] == "invalid_time"
    for rejected in (not_a_mode, boolean_time):
        assert not rejected.ok and rejected.payload["error"]["code"] == "validation_error"


def test_vcd_inspect_answers_extreme_times_and_damaged_waveforms_with_problems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _lab(tmp_path)
    (workspace / ".cod-agent/work/sim/damaged.vcd").write_bytes(
        b"$timescale 1ns $end\n$scope module tb $end\n$var wire 1 ! clk $end\n$var wire 8 # data [7:0] $end\n"
        b"$upscope $end\n$enddefinitions $end\n#0\n$dumpvars\n0!\nb00000000 #\n$end\n#10\n1!\nb1010\x0001 #\n"
    )
    with _session(workspace, [WORKSPACE_READ]) as (runtime, pid):
        extreme = [
            _call(runtime, pid, "vcd_inspect", {"path": WAVE_PATH, "mode": "toggles", "start": start})
            for start in ("1e999999ns", "1e100000", 2**64)
        ]
        damaged = {
            mode: _call(runtime, pid, "vcd_inspect", {
                "path": ".cod-agent/work/sim/damaged.vcd", "mode": mode, "signals": ["data"],
            })
            for mode in ("values", "toggles")
        }

        def broken(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("unexpected analyser failure")

        monkeypatch.setattr(vcd_tools.VcdFile, "first_x", broken)
        failed = _call(runtime, pid, "vcd_inspect", {"path": WAVE_PATH, "mode": "first_x"})

    for payload in extreme:
        assert payload["error"]["code"] == "invalid_time" and payload["result"] == {}
    assert damaged["values"]["error"] is None
    assert damaged["values"]["result"]["signals"][0]["changes"] == [["10 ns", "0b01010x01"]]
    assert damaged["toggles"]["result"]["changed"][0]["final"] == "0b01010x01"
    assert failed["error"]["code"] == "invalid_vcd" and "RuntimeError" in failed["error"]["message_zh"]
    assert failed["result"] == {} and failed["summary"]["signals"] == 45


def test_vcd_inspect_analyses_the_head_of_a_waveform_beyond_the_read_limit(tmp_path: Path) -> None:
    with _session(_lab(tmp_path), [WORKSPACE_READ], config=_limited_config(16_384)) as (runtime, pid):
        head = _call(runtime, pid, "vcd_inspect", {"path": WAVE_PATH, "mode": "toggles", "limit": 3})

    assert head["error"] is None
    assert head["file_truncated"] is True and head["bytes_read"] == 16_384
    assert head["result"]["scan"]["input_truncated"] is True
    assert any("只读取了 VCD 文件的前一部分" in note for note in head["notes_zh"])


def _wide_vcd(signal_count: int, toggles: int) -> str:
    def code(index: int) -> str:
        text = ""
        index += 1
        while index:
            index, digit = divmod(index - 1, 94)
            text += chr(33 + digit)
        return text

    lines = ["$timescale 1ns $end", "$scope module tb $end"]
    lines.append("$scope module u_very_long_instance_name_for_trimming $end")
    lines += [f"$var wire 1 {code(i)} signal_with_a_long_descriptive_name_{i:04d} $end" for i in range(signal_count)]
    lines += ["$upscope $end", "$upscope $end", "$enddefinitions $end", "#0", "$dumpvars"]
    lines += [f"0{code(i)}" for i in range(signal_count)]
    lines.append("$end")
    for step in range(1, toggles + 1):
        lines.append(f"#{step * 10}")
        lines += [f"{step % 2}{code(i)}" for i in range(signal_count)]
    return "\n".join(lines) + "\n"


def test_vcd_inspect_trims_large_results_to_the_output_budget(tmp_path: Path) -> None:
    workspace = tmp_path / "lab"
    wave = workspace / ".cod-agent/work/wide.vcd"
    wave.parent.mkdir(parents=True)
    wave.write_text(_wide_vcd(400, 120), encoding="utf-8")
    with _session(workspace, [WORKSPACE_READ]) as (runtime, pid):
        listing = _call(runtime, pid, "vcd_inspect", {"path": ".cod-agent/work/wide.vcd", "limit": 500})
        values = _call(runtime, pid, "vcd_inspect", {
            "path": ".cod-agent/work/wide.vcd", "mode": "values", "signals": ["*signal_with*"], "limit": 500,
        })

    for payload in (listing, values):
        assert payload["error"] is None and payload["output_trimmed"] is True
        assert any("结果过长" in note for note in payload["notes_zh"])
    assert listing["result"]["matched"] == 400
    assert 1 <= len(listing["result"]["signals"]) < 400
    first = values["result"]["signals"][0]
    assert first["change_count"] == 120
    assert all(len(pair) == 2 for pair in first["changes"])
    assert any("只分析前 64 个" in note for note in values["notes_zh"])


def test_vcd_inspect_caps_notes_but_keeps_the_scan_notes(tmp_path: Path) -> None:
    lines = ["$timescale 1ns $end", "$scope module tb $end", "$scope module u_a $end"]
    lines += [f"$var wire 1 a{i} sig_{i} $end" for i in range(20)]
    lines += ["$scope module u_b $end"]
    lines += [f"$var wire 1 b{i} sig_{i} $end" for i in range(20)]
    lines += ["$upscope $end", "$upscope $end", "$upscope $end", "$enddefinitions $end", "#0", "$dumpvars"]
    lines += [f"0a{i}" for i in range(20)] + [f"0b{i}" for i in range(20)]
    lines += ["$end", "#10", "$dumpoff", "#20", "$dumpon"]
    workspace = tmp_path / "lab"
    wave = workspace / ".cod-agent/work/nested.vcd"
    wave.parent.mkdir(parents=True)
    wave.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with _session(workspace, [WORKSPACE_READ]) as (runtime, pid):
        values = _call(runtime, pid, "vcd_inspect", {
            "path": ".cod-agent/work/nested.vcd", "mode": "values", "signals": [f"sig_{i}" for i in range(20)],
        })

    notes = values["notes_zh"]
    assert values["error"] is None and len(values["result"]["signals"]) == 20
    assert len(notes) == vcd_tools.MAX_NOTES + 1
    assert any("条说明省略" in note for note in notes)
    assert "$dumpoff" in notes[-1]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("thinpad_top.runs/synth_1/runme.log", "thinpad_top.runs/synth_1/runme.log"),
        ("./thinpad_top.runs\\synth_1\\runme.log", "thinpad_top.runs/synth_1/runme.log"),
        ("  'logs/build.log' ", "logs/build.log"),
        ("a/b/../c.log", "a/c.log"),
    ],
)
def test_workspace_paths_are_normalized_to_relative_posix_paths(raw: str, expected: str) -> None:
    assert logs_tools.normalize_workspace_path(raw) == (expected, None)
