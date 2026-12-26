"""Unit tests for the curated log signatures (cod_agent.analysis.logpatterns)."""

from __future__ import annotations

import codecs
import re
from pathlib import Path

import pytest

from cod_agent.analysis import logpatterns as lp
from cod_agent.analysis.logpatterns import (
    CARD_IDS,
    PATTERNS,
    SEVERITIES,
    TRIGGER_WORDS,
    decode_log_bytes,
    explain,
    get_pattern,
)

ROOT = Path(__file__).resolve().parents[2]
SYMPTOMS = ROOT / "cod_agent" / "knowledge" / "symptoms"
TOOLS = {"vivado", "xsim", "verilator", "icarus", "gcc", "make", "qemu", "term", "python", "gitlab-ci",
         "environment", "other"}
CJK = re.compile(r"[\u4e00-\u9fff]")

# One original line per signature (written for these tests, modelled on the tools' message formats).
SAMPLES: dict[str, str] = {
    "vivado-latch-inferred": "WARNING: [Synth 8-327] inferring latch for variable 'alu_result_reg' "
                             "[D:/cod/lab5/thinpad_top.srcs/sources_1/new/alu.sv:21]",
    "vivado-always-comb-not-comb": "WARNING: [Synth 8-87] always_comb on 'next_state_reg' did not result in "
                                   "combinational logic [D:/cod/lab4/sram_ctrl.sv:40]",
    "vivado-multi-driven": "CRITICAL WARNING: [Synth 8-6859] multi-driven net on pin Q with 1st driver pin "
                           "'u_uart/txd_reg/Q' [D:/cod/lab5/uart_ctrl.sv:57]",
    "vivado-drc-multiple-drivers": "ERROR: [DRC MDRV-1] Multiple Driver Nets: Net u_cpu/pc[3] has multiple drivers: "
                                   "u_cpu/pc_reg[3]/Q, u_cpu/pc_next_reg[3]/Q.",
    "xsim-multiple-procedural-drivers": "ERROR: [VRFC 10-3818] variable 'count' is driven by invalid combination of "
                                        "procedural drivers [D:/cod/lab2/counter.sv:15]",
    "vivado-mixed-assignments": "WARNING: [Synth 8-6090] variable 'state' is written by both blocking and "
                                "non-blocking assignments, entire logic could be removed [D:/cod/lab4/sram_ctrl.sv:33]",
    "vivado-timing-loop": "CRITICAL WARNING: [Synth 8-295] found timing loop. [D:/cod/lab4/wb_arbiter.sv:20]",
    "vivado-undriven-net": "WARNING: [Synth 8-3848] Net leds in module/entity lab2_top does not have driver. "
                           "[D:/cod/lab2/lab2_top.sv:12]",
    "vivado-port-width-mismatch": "WARNING: [VRFC 10-3091] actual bit length 16 differs from formal bit length 32 "
                                  "for port 'addr' [D:/cod/lab3/tb.sv:60]",
    "vivado-implicit-net": "INFO: [Synth 8-11241] undeclared symbol 'ram_ready', assumed default net type 'wire' "
                           "[D:/cod/lab3/lab3_top.sv:88]",
    "vivado-index-out-of-range": "WARNING: [VRFC 10-3283] element index 64 into 'regs' is out of bounds "
                                 "[D:/cod/lab3/regfile.sv:18]",
    "vivado-logic-removed": "INFO: [Synth 8-3332] Sequential element (u_cpu/pc_reg[0]) is unused and will be removed "
                            "from module thinpad_top.",
    "vivado-port-no-load": "WARNING: [Synth 8-7129] Port clk_11M0592 in module thinpad_top is either unconnected "
                           "or has no load",
    "vivado-port-unconnected": "WARNING: [Synth 8-7071] port 'wb_ack_i' of module 'wb_master' is unconnected for "
                               "instance 'u_master' [D:/cod/lab4/lab4_top.sv:120]",
    "vivado-not-declared": "ERROR: [VRFC 10-2989] 'alu_op' is not declared [D:/cod/lab2/alu.sv:30]",
    "vivado-port-redeclared": "ERROR: [Synth 8-2611] redeclaration of ansi port result is not allowed "
                              "[D:/cod/lab2/alu.sv:9]",
    "vivado-missing-port": "ERROR: [Synth 8-448] named port connection 'rst_n' does not exist for instance "
                           "'u_counter' of module 'counter' [D:/cod/lab2/lab2_top.sv:70]",
    "vivado-syntax-error": "ERROR: [VRFC 10-4982] syntax error near 'endmodule' [D:/cod/lab2/alu.sv:45]",
    "vivado-procedural-assign-to-wire": "ERROR: [VRFC 10-2951] 'result' is not a valid left-hand side of a "
                                        "procedural assignment [D:/cod/lab2/alu.sv:20]",
    "vivado-assign-to-reg": "ERROR: [VRFC 10-3236] concurrent assignment to a non-net 'leds' is not permitted "
                            "[D:/cod/lab2/lab2_top.sv:40]",
    "vivado-ambiguous-clock": "ERROR: [Synth 8-91] ambiguous clock in event control [D:/cod/lab2/counter.sv:8]",
    "vivado-loop-limit": "ERROR: [Synth 8-403] loop limit (65536) exceeded [D:/cod/lab3/tester.sv:52]",
    "vivado-module-not-found": "ERROR: [Synth 8-439] module 'pll_example' not found [D:/cod/lab6/thinpad_top.sv:117]",
    "vivado-ip-locked": "CRITICAL WARNING: [IP_Flow 19-2162] IP 'pll_example' is locked:",
    "vivado-nstd-1": "ERROR: [DRC NSTD-1] Unspecified I/O Standard: 2 out of 118 logical ports use I/O standard "
                     "(IOSTANDARD) value 'DEFAULT', instead of a user assigned specific value. "
                     "Problem ports: uart_tx, uart_rx.",
    "vivado-ucio-1": "ERROR: [DRC UCIO-1] Unconstrained Logical Port: 2 out of 118 logical ports have no user "
                     "assigned specific location constraint (LOC). Problem ports: uart_tx, uart_rx.",
    "vivado-xdc-port-missing": "CRITICAL WARNING: [Vivado 12-584] No ports matched 'clk_50M'. "
                               "[D:/cod/lab6/thinpad_top.srcs/constrs_1/new/thinpad_top.xdc:3]",
    "vivado-drc-blocked": "ERROR: [Vivado 12-1345] Error(s) found during DRC. Bitgen not run.",
    "vivado-io-overutilized": "ERROR: [Place 30-415] IO Placement failed due to overutilization. This design "
                              "contains 410 I/O ports while the target device has 400 usable I/O pins.",
    "vivado-design-empty": "ERROR: [Place 30-494] The design is empty",
    "vivado-lut-missing-input": "ERROR: [Opt 31-67] Problem: A LUT3 cell in the design is missing a connection on "
                                "input pin I2, which is used by the LUT equation.",
    "vivado-timing-not-met": "CRITICAL WARNING: [Timing 38-282] The design failed to meet the timing requirements. "
                             "Please see the timing summary report for details on the timing violations.",
    "vivado-gated-clock": "WARNING: [DRC PDRC-153] Gated clock check: Net u_div/slow_clk is a gated clock net "
                          "sourced by a combinational pin u_div/slow_clk_i_1/O, cell u_div/slow_clk_i_1.",
    "vivado-clock-dedicated-route": "ERROR: [Place 30-574] Poor placement for routing between an IO pin and BUFG. "
                                    "If this sub optimal condition is acceptable for this design, you may use the "
                                    "CLOCK_DEDICATED_ROUTE constraint in the .xdc file to demote this message.",
    "vivado-inout-buffer": "WARNING: [DRC RPBF-3] IO port buffering is incomplete: Device port base_ram_data[0] "
                           "expects both input and output buffering but the buffers are incomplete.",
    "vivado-dcp-missing": "ERROR: [Runs 36-527] DCP does not exist: "
                          "D:/cod/lab4/thinpad_top.runs/pll_example_synth_1/pll_example.dcp",
    "vivado-file-missing": "CRITICAL WARNING: [Project 1-19] Could not find the file "
                           "'D:/cod/lab3/thinpad_top.srcs/sources_1/new/old_alu.sv'.",
    "vivado-run-dir-locked": "ERROR: Failed to delete one or more files in run directory "
                             "D:/cod/lab5/thinpad_top.runs/synth_1",
    "vivado-spawn-failed": "ERROR: [Common 17-180] Spawn failed: No error",
    "vivado-path-too-long": "WARNING: The path length of 'D:/downloads/extracted/course/lab6/thinpad_top.gen' "
                            "exceeds the Windows 260 character limit",
    "vivado-failed-earlier": "ERROR: [Common 17-39] 'synth_design' failed due to earlier errors.",
    "vivado-run-failed": "ERROR: [Vivado 12-13638] Failed runs(s) : 'synth_1'",
    "xsim-iteration-limit": "FATAL_ERROR: Iteration limit 10000 is reached. Possible zero delay oscillation "
                            "detected where simulation time can not advance. Please check your source code.",
    "xsim-elaboration-failed": "ERROR: [XSIM 43-3322] Static elaboration of top level Verilog design unit(s) in "
                               "library work failed.",
    "xsim-design-unit-missing": "ERROR: [XSIM 43-3225] Cannot find design unit xil_defaultlib.lab3_tb in library "
                                "work located at xsim.dir/work.",
    "xsim-link-failed": "ERROR: [XSIM 43-3238] Failed to link the design.",
    "xsim-step-failed": "ERROR: [USF-XSim-62] 'elaborate' step failed with error(s). Please check the Tcl console "
                        "output or 'D:/cod/lab3/lab3.sim/sim_1/behav/xsim/elaborate.log' file for more information.",
    "xsim-readmem-file": "WARNING: File D:/cod/lab6/inst.mem referenced on D:/cod/lab6/tb.sv at line 30 cannot be "
                         "opened for reading. Please ensure that this file is available in the current working "
                         "directory.",
    "xsim-timescale-missing": "WARNING: [XSIM 43-4099] \"D:/cod/lab4/tb.sv\" Line 1. Module tb has a timescale but "
                              "at least one module in design doesn't have timescale.",
    "tb-ram-init-file": "Failed to open BaseRAM init file",
    "xsim-kernel-crash": "FATAL_ERROR: Vivado Simulator kernel has discovered an exceptional condition from which "
                         "it cannot recover. Process will terminate.",
    "xsim-engine-failed": "ERROR: [Simtcl 6-50] Simulation engine failed to start: Failed to launch child process "
                          "(child exe not found).",
    "verilator-latch": "%Warning-LATCH: alu.sv:10:5: Latch inferred for signal 'alu.result' (not all control paths "
                       "of combinational always assign a value)",
    "verilator-multidriven": "%Warning-MULTIDRIVEN: counter.sv:12:9: Signal has multiple driving blocks with "
                             "different clocking: 'counter.cnt'",
    "verilator-unoptflat": "%Warning-UNOPTFLAT: wb_arbiter.sv:20:17: Signal unoptimizable: Circular combinational "
                           "logic: 'wb_arbiter.grant'",
    "verilator-not-converge": "%Error: lab4_top.sv:5: Verilated model didn't converge",
    "verilator-blkseq": "%Warning-BLKSEQ: regfile.sv:15:16: Blocking assignment '=' in sequential logic process",
    "verilator-combdly": "%Warning-COMBDLY: alu.sv:22:14: Non-blocking assignment '<=' in combinational logic process",
    "verilator-caseincomplete": "%Warning-CASEINCOMPLETE: decoder.sv:30:5: Case values incompletely covered "
                                "(example pattern 0x5)",
    "verilator-width": "%Warning-WIDTHTRUNC: alu.sv:18:20: Operator ASSIGNW expects 32 bits on the Assign RHS, but "
                       "Assign RHS's ADD generates 33 bits.",
    "verilator-undriven": "%Warning-UNDRIVEN: lab3_top.sv:40:17: Signal is not driven: 'sram_done'",
    "verilator-pinmissing": "%Warning-PINMISSING: lab4_top.sv:60:5: Cell has missing pin: 'wb_err_o'",
    "verilator-implicit": "%Warning-IMPLICIT: lab3_top.sv:88:12: Signal definition not found, creating implicitly: "
                          "'ram_ready'",
    "verilator-timing": "%Warning-STMTDLY: tb.sv:25:9: Ignoring delay on this statement due to --no-timing",
    "verilator-undeclared": "%Error: tb.sv:20:9: Can't find definition of variable: 'clk_cnt'",
    "verilator-pin-not-found": "%Error-PINNOTFOUND: lab4_top.sv:61:10: Pin not found: 'wb_cyc'",
    "verilator-missing-module": "%Error: thinpad_top.sv:117:5: Cannot find file containing module: 'pll_example'",
    "verilator-syntax-error": "%Error: alu.sv:12:5: syntax error, unexpected endmodule",
    "verilator-warnings-as-errors": "%Error: Exiting due to 5 warning(s)",
    "icarus-unpacked-array-param": "lfsr_prng.sv:71: sorry: unpacked array parameters are not supported yet.",
    "icarus-unknown-module": "thinpad_top.sv:117: error: Unknown module type: pll_example",
    "icarus-invalid-lvalue": "alu.v:20: error: result is not a valid l-value in tb.u_alu.",
    "icarus-unable-to-bind": "tb.v:12: error: Unable to bind wire/reg/memory `clk_cnt' in `tb'",
    "icarus-not-a-port": "lab4_top.sv:61: error: port ``wb_cyc'' is not a port of u_master.",
    "icarus-port-width": "lab3_top.sv:70: warning: Port 3 (addr) of sram_controller expects 20 bits, got 32.",
    "icarus-implicit-wire": "lab3_top.sv:88: warning: implicit definition of wire 'lab3_top.ram_ready'.",
    "icarus-syntax-error": "alu.v:12: syntax error",
    "icarus-no-top": "error: Unable to find the root module \"tb\" in the Verilog source.",
    "icarus-sorry": "tb.sv:30: sorry: constant selects in always_* processes are not currently supported "
                    "(all bits will be included).",
    "gcc-zicsr-required": "kern/trap.S:21: Error: unrecognized opcode `csrr t0,mcause', extension `zicsr' required",
    "gcc-zifencei-required": "kern/init.S:40: Error: unrecognized opcode `fence.i', extension `zifencei' required",
    "gcc-b092-mnemonic": "test/bitmanip.S:5: Error: unrecognized opcode `pcnt a0,a1'",
    "gcc-bitmanip-required": "test/bitmanip.S:6: Error: unrecognized opcode `clz a0,a1', extension `zbb' required",
    "gcc-extension-required": "user/test.S:12: Error: unrecognized opcode `mul a0,a1,a2', extension `m' required",
    "gcc-unrecognized-opcode": "user/test.S:15: Error: unrecognized opcode `lwz a0,0(sp)'",
    "gcc-illegal-operands": "user/test.S:20: Error: illegal operands `addi a0,a0,4096'",
    "gcc-isa-string": "riscv64-unknown-elf-gcc: error: unrecognized command-line option '-misa-spec=2.2'",
    "command-not-found": "/bin/sh: 1: riscv64-unknown-elf-gcc: not found",
    "ld-relocation-truncated": "kern/init.S:90:(.text+0x24): relocation truncated to fit: R_RISCV_JAL against "
                               "symbol `trap_handler' defined in .text section in kern/trap.o",
    "ld-undefined-reference": "riscv64-unknown-elf-ld: test.c:(.text+0x10): undefined reference to `printf'",
    "make-no-rule": "make: *** No rule to make target 'kern/utils.S', needed by 'kern/utils.o'.  Stop.",
    "make-recipe-failed": "make: *** [Makefile:39: kernel.elf] Error 1",
    "port-in-use": "qemu-system-riscv32: -serial tcp::6666,server: Failed to find an available port: "
                   "Address already in use",
    "connection-refused": "ConnectionRefusedError: [WinError 10061] 由于目标计算机积极拒绝，无法连接。",
    "qemu-load-failed": "qemu-system-riscv32: could not load kernel 'kernel/kernel.bin': No such file or directory",
    "serial-port-open-failed": "serial.serialutil.SerialException: could not open port 'COM3': "
                               "PermissionError(13, '拒绝访问。', None, 5)",
    "term-supervisor-exception": "supervisor reported an exception during execution",
    "python-module-missing": "ModuleNotFoundError: No module named 'serial'",
    "ci-no-bitstream": "WARNING: thinpad_top.runs/impl_1/*.bit: no matching files. Ensure that the artifact path is "
                       "relative to the working directory",
    "ci-job-failed": "ERROR: Job failed: exit code 1",
    "ci-linter-log": "Linter output saved to linter.log (download the job artifacts to read it)",
    "non-ascii-path": "INFO: [Synth 8-6157] synthesizing module 'lab2_top' "
                      "[D:/计算机组成/lab2/thinpad_top.srcs/sources_1/new/lab2_top.sv:3]",
    "vivado-other": "WARNING: [Synth 8-7137] Register state_reg in module uart_ctrl has both Set and reset with same "
                    "priority. This may cause simulation mismatches. [D:/cod/lab5/uart_ctrl.sv:44]",
    "verilator-other": "%Warning-UNUSEDSIGNAL: lab3_top.sv:20:17: Signal is not used: 'dip_sw'",
    "compiler-other": "user/test.c:7:5: error: expected ';' before 'return'",
    "python-exception": "FileNotFoundError: [Errno 2] No such file or directory: 'kernel.bin'",
    "other-error": "Error: unexpected end of program, check the ready signal",
}


def _ids(report: dict) -> list[str]:
    return [item["id"] for item in report["matches"]]


def _match(report: dict, pattern_id: str) -> dict:
    found = [item for item in report["matches"] if item["id"] == pattern_id]
    assert found, (pattern_id, _ids(report))
    return found[0]


# ---------------------------------------------------------------------------- database integrity


def test_every_pattern_has_a_sample_and_unique_id() -> None:
    ids = [pattern.id for pattern in PATTERNS]
    assert len(ids) == len(set(ids))
    assert set(SAMPLES) == set(ids)


@pytest.mark.parametrize("pattern", PATTERNS, ids=lambda pattern: pattern.id)
def test_pattern_metadata_is_complete(pattern: lp.LogPattern) -> None:
    assert pattern.tool in TOOLS
    assert pattern.severity in SEVERITIES
    assert CJK.search(pattern.title_zh)
    assert CJK.search(pattern.explain_zh) and pattern.explain_zh.endswith("。")
    assert 2 <= pattern.explain_zh.count("。") <= 4, pattern.explain_zh
    assert pattern.next_steps_zh and all(step.endswith("。") and CJK.search(step) for step in pattern.next_steps_zh)
    assert set(pattern.related_cards) <= CARD_IDS
    assert all(needle == needle.lower() for needle in pattern.needles)
    if pattern.exclusive:
        assert pattern.needles
    assert get_pattern(pattern.id) is pattern
    assert pattern.describe()["id"] == pattern.id


def test_card_ids_exist_in_the_knowledge_base() -> None:
    for card in CARD_IDS:
        assert (SYMPTOMS / f"{card}.md").is_file(), card
    referenced = {card for pattern in PATTERNS for card in pattern.related_cards}
    assert referenced <= CARD_IDS


def test_every_needle_contains_a_trigger_word() -> None:
    for pattern in PATTERNS:
        if pattern.exclusive:
            for needle in pattern.needles:
                assert any(word in needle for word in TRIGGER_WORDS), (pattern.id, needle)


def test_unknown_pattern_id_raises() -> None:
    with pytest.raises(KeyError):
        get_pattern("no-such-pattern")


@pytest.mark.parametrize("pattern_id", sorted(SAMPLES))
def test_sample_line_matches_its_signature(pattern_id: str) -> None:
    report = explain(SAMPLES[pattern_id])
    ids = _ids(report)
    if pattern_id == "non-ascii-path":
        assert ids == ["non-ascii-path"]
        assert report["summary"]["matched_lines"] == 0 and report["summary"]["by_tool"] == {}
        return
    assert ids[0] == pattern_id, ids
    assert report["summary"]["matched_lines"] == 1
    item = report["matches"][0]
    assert item["count"] == 1 and item["first_line"] == 1
    assert item["title_zh"] == get_pattern(pattern_id).title_zh
    assert len(item["line"]) <= lp.SHOWN_LINE_CHARS


# ---------------------------------------------------------------------------- composite logs

VIVADO_SYNTH = """\
#-----------------------------------------------------------
# Vivado v2024.2 (64-bit)
#-----------------------------------------------------------
INFO: [Synth 8-6157] synthesizing module 'thinpad_top' [D:/cod/lab5/thinpad_top.srcs/sources_1/new/thinpad_top.sv:3]
WARNING: [Synth 8-327] inferring latch for variable 'alu_y_reg' [D:/cod/lab5/thinpad_top.srcs/sources_1/new/alu.sv:21]
WARNING: [Synth 8-327] inferring latch for variable 'alu_y_reg' [D:/cod/lab5/thinpad_top.srcs/sources_1/new/alu.sv:21]
WARNING: [Synth 8-327] inferring latch for variable 'flag_reg' [D:/cod/lab5/thinpad_top.srcs/sources_1/new/alu.sv:30]
CRITICAL WARNING: [Synth 8-6859] multi-driven net on pin Q with 1st driver pin 'u_uart/txd_reg/Q' [D:/cod/lab5/thinpad_top.srcs/sources_1/new/uart.sv:57]
WARNING: [Synth 8-7137] Register a_reg in module m has both Set and reset with same priority. [D:/cod/lab5/m.sv:4]
WARNING: [Synth 8-7137] Register b_reg in module m has both Set and reset with same priority. [D:/cod/lab5/m.sv:9]
INFO: [Synth 8-3332] Sequential element (u_cpu/pc_reg[0]) is unused and will be removed from module thinpad_top.
ERROR: [Synth 8-439] module 'pll_example' not found [D:/cod/lab5/thinpad_top.srcs/sources_1/new/thinpad_top.sv:117]
INFO: [Synth 8-6155] done synthesizing module 'thinpad_top' (0#1) [D:/cod/lab5/thinpad_top.srcs/sources_1/new/thinpad_top.sv:3]
ERROR: [Common 17-39] 'synth_design' failed due to earlier errors.
"""


def test_vivado_synthesis_log_is_grouped_ordered_and_counted() -> None:
    report = explain(VIVADO_SYNTH)
    assert report["detected"] == {"vivado": "2024.2"}
    assert _ids(report) == [
        "vivado-module-not-found", "vivado-failed-earlier", "vivado-multi-driven", "vivado-latch-inferred",
        "vivado-other", "vivado-logic-removed",
    ]
    summary = report["summary"]
    assert summary["lines"] == 14 and summary["matched_lines"] == 9 and summary["signatures"] == 6
    assert summary["by_severity"] == {"error": 2, "critical_warning": 1, "warning": 5, "info": 1}
    assert summary["by_tool"] == {"vivado": {"error": 2, "critical_warning": 1, "warning": 5, "info": 1}}
    assert list(summary["by_severity"]) == ["error", "critical_warning", "warning", "info"]

    latch = _match(report, "vivado-latch-inferred")
    assert latch["count"] == 3 and latch["first_line"] == 5 and latch["severity"] == "warning"
    assert latch["subjects"] == ["alu_y_reg", "flag_reg"]
    assert latch["location"] == "new/alu.sv:21" and latch["locations"] == ["new/alu.sv:21", "new/alu.sv:30"]
    assert len(latch["examples"]) == 1 and "flag_reg" in latch["examples"][0]
    assert latch["related_cards"] == ["latch-inferred"]
    assert latch["explain_zh"] == get_pattern("vivado-latch-inferred").explain_zh

    other = _match(report, "vivado-other")
    assert other["count"] == 2 and other["subjects"] == ["Synth 8-7137"]
    assert _match(report, "vivado-multi-driven")["subjects"] == ["u_uart/txd_reg/Q"]
    assert _match(report, "vivado-module-not-found")["subjects"] == ["pll_example"]
    assert _match(report, "vivado-failed-earlier")["subjects"] == ["synth_design"]
    assert _match(report, "vivado-logic-removed")["severity"] == "info"
    assert report["first_error"] == {
        "line": 12,
        "text": "ERROR: [Synth 8-439] module 'pll_example' not found "
                "[D:/cod/lab5/thinpad_top.srcs/sources_1/new/thinpad_top.sv:117]",
        "id": "vivado-module-not-found",
    }
    assert report["omitted"] == 0


VERILATOR_LINT = """\
%Warning-LATCH: alu.sv:10:5: Latch inferred for signal 'alu.result' (not all control paths of combinational always assign a value)
                                            : ... Suggest use of always_latch for intentional latches
   10 |     always_comb begin
      |     ^~~~~~~~~~~
                    ... For warning description see https://verilator.org/warn/LATCH?v=5.030
                    ... Use "/* verilator lint_off LATCH */" and lint_on around source to disable this message.
%Warning-WIDTHEXPAND: alu.sv:18:20: Operator ADD expects 33 bits on the RHS, but RHS's VARREF 'a' generates 32 bits.
%Warning-UNUSEDSIGNAL: top.sv:20:17: Signal is not used: 'dip_sw'
%Warning-UNUSEDSIGNAL: top.sv:21:17: Signal is not used: 'touch_btn'
%Error: Exiting due to 4 warning(s)
"""


def test_verilator_lint_log() -> None:
    report = explain(VERILATOR_LINT)
    assert _ids(report) == ["verilator-warnings-as-errors", "verilator-latch", "verilator-width", "verilator-other"]
    assert report["summary"]["by_tool"] == {"verilator": {"error": 1, "warning": 4}}
    latch = _match(report, "verilator-latch")
    assert latch["subjects"] == ["alu.result"] and latch["location"] == "alu.sv:10"
    other = _match(report, "verilator-other")
    assert other["count"] == 2 and other["subjects"] == ["UNUSEDSIGNAL"]
    assert other["locations"] == ["top.sv:20", "top.sv:21"]
    assert _match(report, "verilator-width")["subjects"] == ["WIDTHEXPAND"]
    assert report["first_error"]["line"] == 10 and report["first_error"]["id"] == "verilator-warnings-as-errors"
    assert report["detected"] == {}


ICARUS = """\
lfsr_prng.sv:71: sorry: unpacked array parameters are not supported yet.
tb.sv:30: sorry: constant selects in always_* processes are not currently supported (all bits will be included).
tb.sv:31: sorry: constant selects in always_* processes are not currently supported (all bits will be included).
thinpad_top.sv:117: error: Unknown module type: pll_example
3 error(s) during elaboration.
*** These modules were missing:
        pll_example referenced 1 times.
***
"""


def test_icarus_log() -> None:
    report = explain(ICARUS)
    assert _ids(report) == ["icarus-unpacked-array-param", "icarus-unknown-module", "icarus-sorry"]
    sorry = _match(report, "icarus-sorry")
    assert sorry["count"] == 2 and sorry["severity"] == "warning" and sorry["locations"] == ["tb.sv:30", "tb.sv:31"]
    assert sorry["subjects"][0].startswith("constant selects in always_*")
    assert _match(report, "icarus-unknown-module")["subjects"] == ["pll_example"]
    assert _match(report, "icarus-unpacked-array-param")["related_cards"] == ["icarus-unpacked-array-param"]
    assert report["first_error"]["line"] == 1 and report["first_error"]["id"] == "icarus-unpacked-array-param"
    assert report["summary"]["by_tool"] == {"icarus": {"error": 2, "warning": 2}}


GCC_MAKE = """\
riscv64-unknown-elf-gcc -march=rv32i -mabi=ilp32 -c kern/trap.S -o kern/trap.o
kern/trap.S: Assembler messages:
kern/trap.S:21: Error: unrecognized opcode `csrr t0,mcause', extension `zicsr' required
kern/trap.S:22: Error: unrecognized opcode `csrw mepc,t0', extension `zicsr' required
make: *** [Makefile:39: kern/trap.o] Error 1
"""


def test_gcc_and_make_log() -> None:
    report = explain(GCC_MAKE)
    assert _ids(report) == ["gcc-zicsr-required", "make-recipe-failed"]
    zicsr = _match(report, "gcc-zicsr-required")
    assert zicsr["count"] == 2 and zicsr["subjects"] == ["csrr t0,mcause", "csrw mepc,t0"]
    assert zicsr["locations"] == ["kern/trap.S:21", "kern/trap.S:22"]
    assert zicsr["related_cards"] == ["gcc-zicsr-misa-spec"]
    assert _match(report, "make-recipe-failed")["subjects"] == ["trap.o"]
    assert report["first_error"]["line"] == 3 and report["first_error"]["id"] == "gcc-zicsr-required"
    assert report["summary"]["by_tool"] == {"gcc": {"error": 2}, "make": {"error": 1}}


GITLAB_CI = (
    "\x1b[0KRunning with gitlab-runner 17.5.2 (c6eae8d7)\x1b[0;m\n"
    "\x1b[0K  on cod-runner-1 abcdef12, system ID: s_0123456789ab\x1b[0;m\n"
    "section_start:1733212800:prepare_executor\r\x1b[0K\x1b[0K\x1b[36;1mPreparing the \"shell\" executor\x1b[0;m\n"
    "section_end:1733212801:prepare_executor\r\x1b[0K\n"
    "2026-12-03T08:00:01.123456Z 01O $ vivado -mode batch -source build.tcl\n"
    "2026-12-03T08:00:59.000000Z 01O ERROR: [DRC NSTD-1] Unspecified I/O Standard: 1 out of 118 logical ports use "
    "I/O standard (IOSTANDARD) value 'DEFAULT', instead of a user assigned specific value. Problem ports: dbg_led.\n"
    "2026-12-03T08:01:00.000000Z 01O ERROR: [Vivado 12-1345] Error(s) found during DRC. Bitgen not run.\n"
    "\x1b[0;33mWARNING: thinpad_top.runs/impl_1/*.bit: no matching files. Ensure that the artifact path is relative "
    "to the working directory\x1b[0;m\n"
    "\x1b[31;1mERROR: No files to upload                         \x1b[0;m\n"
    "Uploading artifacts...\n"
    "linter.log: found 1 matching artifact files and directories\n"
    "\x1b[31;1mERROR: Job failed: exit code 1\n"
    "\x1b[0;m\n"
)


def test_ci_guidance_handles_missing_artifacts_and_version_specific_lint_failures() -> None:
    steps = " ".join(get_pattern("ci-no-bitstream").next_steps_zh)
    assert "控制台" in steps and "可能没有 runs" in steps and "本地复现" in steps
    for name in ("verilator-warnings-as-errors", "ci-linter-log"):
        text = get_pattern(name).explain_zh
        assert "旧模板" in text and "修订版" in text and "不会让任务失败" not in text


def test_gitlab_ci_log_with_ansi_sections_and_timestamps() -> None:
    report = explain(GITLAB_CI)
    assert report["detected"] == {"gitlab-runner": "17.5.2"}
    assert _ids(report) == ["vivado-nstd-1", "vivado-drc-blocked", "ci-no-bitstream", "ci-job-failed", "ci-linter-log"]
    nstd = _match(report, "vivado-nstd-1")
    assert nstd["first_line"] == 6 and nstd["subjects"] == ["dbg_led"] and nstd["line"].startswith("ERROR: [DRC NSTD-1]")
    assert nstd["related_cards"] == ["nstd-1-io-standard"]
    bitstream = _match(report, "ci-no-bitstream")
    assert bitstream["count"] == 2 and bitstream["severity"] == "error" and bitstream["first_line"] == 8
    assert _match(report, "ci-job-failed")["subjects"] == ["exit code 1"]
    assert _match(report, "ci-linter-log")["severity"] == "info"
    assert report["first_error"]["line"] == 6 and report["first_error"]["id"] == "vivado-nstd-1"
    assert report["summary"]["by_tool"] == {
        "gitlab-ci": {"error": 2, "warning": 1, "info": 1},
        "vivado": {"error": 2},
    }
    assert "\x1b" not in str(report)


# ---------------------------------------------------------------------------- behaviour details


def test_crlf_and_cr_only_line_numbers() -> None:
    report = explain("first line\r\nsecond line\r\nERROR: [Synth 8-439] module 'x' not found\r\n")
    assert report["first_error"]["line"] == 3 and report["summary"]["lines"] == 3
    assert report["matches"][0]["line"] == "ERROR: [Synth 8-439] module 'x' not found"
    classic = explain("a\rb\rERROR: [Synth 8-439] module 'x' not found")
    assert classic["first_error"]["line"] == 3


def test_progress_overwrites_keep_the_last_segment() -> None:
    report = explain("10%\r50%\rERROR: [Common 17-180] Spawn failed: No error\n")
    assert _ids(report) == ["vivado-spawn-failed"]


def test_max_matches_and_omitted() -> None:
    text = "\n".join(f"WARNING: [Synth 8-{9000 + index}] message number {index}" for index in range(40))
    report = explain(text, max_matches=30)
    assert len(report["matches"]) == 30 and report["omitted"] == 10
    assert report["summary"]["signatures"] == 40 and report["summary"]["by_severity"] == {"warning": 40}
    assert report["matches"][0]["subjects"] == ["Synth 8-9000"]
    assert explain(text, max_matches=0)["matches"] == []


def test_long_lines_are_truncated() -> None:
    report = explain("ERROR: [Synth 8-9999] " + "x" * 5000)
    line = report["matches"][0]["line"]
    assert len(line) == lp.SHOWN_LINE_CHARS and line.endswith("…")
    assert len(report["first_error"]["text"]) == lp.SHOWN_LINE_CHARS


def test_home_directories_are_scrubbed() -> None:
    text = (
        "ERROR: [Synth 8-439] module 'pll' not found [C:/Users/zhangsan/alu.sv:3]\n"
        "ERROR: [Runs 36-527] DCP does not exist: /home/student7/lab4/pll_example.dcp\n"
    )
    report = explain(text)
    assert "zhangsan" not in str(report) and "student7" not in str(report)
    module = _match(report, "vivado-module-not-found")
    assert module["location"] == "~/alu.sv:3" and module["line"].endswith("[~/alu.sv:3]")
    assert _match(report, "vivado-dcp-missing")["subjects"] == ["pll_example.dcp"]


def test_non_ascii_path_is_an_extra_hint_on_matched_lines() -> None:
    line = "ERROR: [Synth 8-439] module 'pll_example' not found [D:/计算机组成/lab5/thinpad_top.sv:117]"
    report = explain(line)
    assert _ids(report) == ["vivado-module-not-found", "non-ascii-path"]
    assert report["summary"]["by_severity"] == {"error": 1} and report["summary"]["matched_lines"] == 1
    hint = _match(report, "non-ascii-path")
    assert hint["tool"] == "environment" and hint["related_cards"] == ["vivado-path-issues"]
    assert explain("ConnectionRefusedError: [WinError 10061] 由于目标计算机积极拒绝，无法连接。")["matches"][0]["id"] == (
        "connection-refused")
    assert "non-ascii-path" not in _ids(explain("综合报错：路径/目录不对"))


@pytest.mark.parametrize(
    ("line", "pattern_id", "tool"),
    [
        ("riscv64-unknown-elf-gcc: error: no input files", "other-error", "gcc"),
        ("fatal: unable to access 'https://example.invalid/x/': Could not resolve host", "other-error", "other"),
        ("zsh: command not found: iverilog", "command-not-found", "icarus"),
        ("'make' 不是内部或外部命令，也不是可运行的程序", "command-not-found", "make"),
        ("make : 无法将“make”项识别为 cmdlet、函数、脚本文件或可运行程序的名称。", "command-not-found", "make"),
        ("make : The term 'make' is not recognized as the name of a cmdlet, function, script file, or operable program.",
         "command-not-found", "make"),
        ("bash: vivado: command not found", "command-not-found", "vivado"),
        ("Couldn't run riscv64-unknown-elf-as", "command-not-found", "gcc"),
        ("make: riscv64-unknown-elf-gcc: No such file or directory", "command-not-found", "gcc"),
        ("/bin/sh: 1: mytool: not found", "command-not-found", "environment"),
        ("tb.v:5: error: something odd happened", "compiler-other", "icarus"),
        ("user/test.c:7:5: error: expected ';' before 'return'", "compiler-other", "gcc"),
        ("OSError: [Errno 98] Address already in use", "port-in-use", "term"),
        ("ERROR: tb.v:30: $readmemh: Unable to open inst.mem for reading.", "xsim-readmem-file", "icarus"),
        ("ERROR: [VRFC 10-2989] 'alu_op' is not declared [D:/cod/lab2/alu.sv:30]", "vivado-not-declared", "xsim"),
        ("%Warning-SELRANGE: regfile.sv:18:12: Selection index out of range: 32:32 outside 31:0",
         "vivado-index-out-of-range", "verilator"),
        ("ERROR: [Synth 8-2715] syntax error near 'endmodule' [D:/cod/lab2/alu.sv:45]", "vivado-syntax-error",
         "vivado"),
    ],
)
def test_tool_attribution(line: str, pattern_id: str, tool: str) -> None:
    item = explain(line)["matches"][0]
    assert (item["id"], item["tool"]) == (pattern_id, tool)


def test_subjects_for_common_messages() -> None:
    cases = {
        "/bin/sh: 1: riscv64-unknown-elf-gcc: not found": "riscv64-unknown-elf-gcc",
        "make : The term 'make' is not recognized as the name of a cmdlet": "make",
        "qemu-system-riscv32: could not load kernel 'kernel/kernel.bin': No such file or directory": "kernel.bin",
        "WARNING: File D:/cod/lab6/inst.mem referenced on D:/cod/lab6/tb.sv at line 30 cannot be opened for reading.":
            "inst.mem",
        "BaseRAM Init Size(words):           0": "BaseRAM",
        "ERROR: [DRC NSTD-1] Unspecified I/O Standard: x. Problem ports: led[0], led[1].": "led[0], led[1]",
        "user/test.S:12: Error: unrecognized opcode `mul a0,a1,a2', extension `m' required": "m",
    }
    for line, subject in cases.items():
        assert explain(line)["matches"][0]["subjects"] == [subject], line


def test_ram_init_size_only_flags_zero_words() -> None:
    assert _ids(explain("BaseRAM Init Size(words):           0")) == ["tb-ram-init-file"]
    assert _ids(explain("BaseRAM Init Size(words):        1024")) == []


def test_unmatched_error_lines_still_set_first_error() -> None:
    report = explain("Simulation running\nSimulation failed: expected 0x1234, got 0x0000\n")
    assert report["matches"] == [] and report["first_error"] == {
        "line": 2, "text": "Simulation failed: expected 0x1234, got 0x0000", "id": None}
    for quiet in ("Tests: 10 passed, 0 failed", "Compilation finished with 0 errors", "INFO: Placement failed? no",
                  "uart_error <= 1'b0;", "CFLAGS += -Werror"):
        assert explain(quiet)["first_error"] is None, quiet


def test_python_exception_needs_camel_case() -> None:
    assert _ids(explain("TypeError: unsupported operand type(s)")) == ["python-exception"]
    assert _ids(explain("FATAL_ERROR: something unexpected")) == ["other-error"]
    assert _ids(explain("Error: [Errno 2] not a vivado message")) == ["other-error"]


@pytest.mark.parametrize(
    "line",
    [
        "IndexError: list index out of range",
        "IndexError: string index out of range",
        "IndexError: list assignment index out of range",
        "IndexError: index 8 is out of bounds for axis 0 with size 8",
        "RuntimeError: index out of range in self",
    ],
)
def test_python_index_errors_are_exceptions_not_hdl_range_warnings(line: str) -> None:
    report = explain(line)
    assert _ids(report) == ["python-exception"]
    assert report["first_error"] == {"line": 1, "text": line, "id": "python-exception"}


@pytest.mark.parametrize(
    "line",
    [
        "WARNING: [Synth 8-524] part-select [7:0] out of range of prefix 'data' [D:/cod/lab3/regfile.sv:18]",
        SAMPLES["vivado-index-out-of-range"],
        "%Warning-SELRANGE: regfile.sv:18:12: Selection index out of range: 32:32 outside 31:0",
        "ERROR: Index 40 out of bound [0:31]",
    ],
)
def test_hdl_index_messages_keep_the_range_signature(line: str) -> None:
    assert _ids(explain(line))[0] == "vivado-index-out-of-range"


def test_a_traceback_ending_in_an_index_error_is_the_first_error() -> None:
    report = explain(
        "python3 term.py -t 127.0.0.1:6666\n"
        "Traceback (most recent call last):\n"
        '  File "term.py", line 199, in main\n'
        "    port = sys.argv[1]\n"
        "IndexError: list index out of range\n"
        "make: *** [Makefile:20: run] Error 1\n"
    )
    assert _ids(report) == ["python-exception", "make-recipe-failed"]
    assert report["first_error"] == {"line": 5, "text": "IndexError: list index out of range", "id": "python-exception"}
    assert report["summary"]["by_severity"] == {"error": 2}


def test_other_error_groups_by_normalized_text() -> None:
    report = explain("Error: test 1 failed at 100 ns\nError: test 2 failed at 250 ns\nError: totally different\n")
    groups = [item for item in report["matches"] if item["id"] == "other-error"]
    assert [group["count"] for group in groups] == [2, 1]


def test_empty_and_blank_input() -> None:
    for text in ("", "\n\n", "   \n\t\n"):
        report = explain(text)
        assert report["matches"] == [] and report["first_error"] is None and report["omitted"] == 0
        assert report["summary"]["matched_lines"] == 0


def test_banner_detection() -> None:
    text = (
        "riscv64-unknown-elf-gcc (SiFive GCC-Metal 10.2.0-2020.12.8) 10.2.0\n"
        "Icarus Verilog version 12.0 (stable) (s20221226-498-g52d049b51)\n"
        "Verilator 5.030 2024-10-27 rev v5.030\n"
        "QEMU emulator version 8.2.2 (Debian 1:8.2.2+ds-0ubuntu1)\n"
        "****** xvlog v2024.2 (64-bit)\n"
    )
    assert explain(text)["detected"] == {
        "gcc": "10.2.0", "icarus": "12.0", "verilator": "5.030", "qemu": "8.2.2", "vivado": "2024.2"}


# ---------------------------------------------------------------------------- decoding


def test_decode_utf8_and_bom() -> None:
    text = "ERROR: 路径 D:/计算机组成"
    assert decode_log_bytes(text.encode("utf-8")) == (text, "utf-8")
    assert decode_log_bytes(codecs.BOM_UTF8 + text.encode("utf-8")) == (text, "utf-8-sig")


def test_decode_utf16_with_and_without_bom() -> None:
    text = "ERROR: [Synth 8-439] module 'x' not found\r\n"
    assert decode_log_bytes(codecs.BOM_UTF16_LE + text.encode("utf-16-le")) == (text, "utf-16-le")
    assert decode_log_bytes(codecs.BOM_UTF16_BE + text.encode("utf-16-be")) == (text, "utf-16-be")
    assert decode_log_bytes(text.encode("utf-16-le")) == (text, "utf-16-le")
    assert decode_log_bytes(text.encode("utf-16-be")) == (text, "utf-16-be")
    odd = codecs.BOM_UTF16_LE + text.encode("utf-16-le") + b"\x41"
    assert decode_log_bytes(odd) == (text, "utf-16-le")


def test_decode_gbk_console_output() -> None:
    text = "'riscv64-unknown-elf-gcc' 不是内部或外部命令，也不是可运行的程序"
    decoded, encoding = decode_log_bytes(text.encode("gbk"))
    assert (decoded, encoding) == (text, "gb18030")
    assert _ids(explain(decoded)) == ["command-not-found"]


def test_decode_drops_a_truncated_trailing_character() -> None:
    data = "ERROR: 路径".encode("utf-8")
    assert decode_log_bytes(data[:-1]) == ("ERROR: 路", "utf-8")
    assert decode_log_bytes(data[:-2]) == ("ERROR: 路", "utf-8")


def test_decode_never_raises() -> None:
    decoded, encoding = decode_log_bytes(b"abc\x80\xff\xfe\xfd")
    assert encoding == "utf-8" and decoded.startswith("abc") and "\ufffd" in decoded
    assert decode_log_bytes(b"") == ("", "utf-8")
