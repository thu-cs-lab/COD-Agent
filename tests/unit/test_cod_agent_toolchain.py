"""Pure-Python checks for the COD-Agent toolchain analysis (no runtime, no real tools)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from cod_agent.analysis import toolchain as tc
from cod_agent.paths import BUILD_DIR, RUN_DIR
from cod_agent.tools import doctor, hdl


class FakeRunner:
    """``toolchain.Runner`` answering from a table keyed by executable name."""

    def __init__(self, table: dict[str, object], *, which: dict[str, str] | None = None) -> None:
        self.table = table
        self.calls: list[tuple[str, ...]] = []
        self._which = which or {}

    def which(self, name: str) -> str | None:
        return self._which.get(name)

    def run(self, argv: Sequence[str], timeout: float, cwd: str | None = None) -> tuple[int, str, str]:
        self.calls.append(tuple(argv))
        answer = self.table.get(argv[0], FileNotFoundError)
        if isinstance(answer, type) and issubclass(answer, BaseException):
            raise answer(argv[0])
        assert isinstance(answer, tuple)
        return answer  # type: ignore[return-value]


VERSIONS: dict[str, object] = {
    "iverilog": (0, "Icarus Verilog version 13.0 (stable) ()\n", ""),
    "vvp": (0, "Icarus Verilog runtime version 13.0 (stable) ()\n", ""),
    "verilator": (0, "Verilator 5.054 2026-11-01 rev v5.054\n", ""),
    "qemu-system-riscv32": (0, "QEMU emulator version 9.2.0\n", ""),
    "riscv64-unknown-elf-gcc": (0, "riscv64-unknown-elf-gcc () 10.2.0\nCopyright\n", ""),
    "make": (0, "GNU Make 4.3\n", ""),
    "git": (0, "git version 2.45.1\n", ""),
    "gtkwave": (0, "GTKWave Analyzer v3.3.118 (w)1999-2023 BSI\n", ""),
    "vivado": (0, "vivado v2024.2 (64-bit)\nVivado v2024.2 (64-bit)\n", ""),
}


def _keys(findings: list[tc.Finding]) -> dict[str, tc.Finding]:
    return {item.id: item for item in findings}


def _results(**overrides: object) -> list[tc.ProbeResult]:
    table = dict(VERSIONS)
    table.update(overrides)
    return tc.probe_tools(FakeRunner(table))


# ---------------------------------------------------------------------------
# Probes and version pitfalls
# ---------------------------------------------------------------------------


def test_probe_tools_reports_each_status_without_raising() -> None:
    runner = FakeRunner({
        "iverilog": VERSIONS["iverilog"],
        "vvp": PermissionError,
        "verilator": TimeoutError,
        "make": (2, "", "make: weird failure\n"),
    })
    results = {item.key: item for item in tc.probe_tools(runner, include_vivado=False)}

    assert results["iverilog"].status == "found" and results["iverilog"].version == "13.0"
    assert results["vvp"].status == "unavailable" and results["vvp"].detail.startswith("不可用")
    assert results["verilator"].status == "timeout"
    assert results["qemu"].status == "missing" and results["qemu"].detail == "未找到"
    assert results["make"].status == "error" and "weird failure" in results["make"].detail
    assert "vivado" not in results
    assert all(call[0] != "vivado" for call in runner.calls)


def test_current_toolchain_has_no_warnings_except_known_pitfalls() -> None:
    findings = _keys(tc.toolchain_findings(_results(), system="Linux"))

    assert {"icarus-ok", "verilator-ok", "gcc-ok", "vivado-ok", "icarus-lab3"} <= set(findings)
    assert not [item for item in findings.values() if item.severity in {"warning", "error"}]
    assert "icarus-no-quiet" not in findings


def test_old_icarus_and_verilator_are_explained_in_chinese() -> None:
    old = _results(
        iverilog=(0, "Icarus Verilog version 10.3 (stable)\n", ""),
        vvp=(0, "Icarus Verilog runtime version 10.3 (stable)\n", ""),
        verilator=(0, "Verilator 4.038 2020-07-11\n", ""),
    )
    findings = _keys(tc.toolchain_findings(old, system="Linux"))

    assert findings["icarus-old"].severity == "warning"
    assert "13" in findings["icarus-old"].fix
    assert findings["verilator-old"].severity == "warning"
    assert "--binary" in findings["verilator-old"].detail


def test_icarus_before_13_gets_a_no_quiet_hint() -> None:
    twelve = _results(
        iverilog=(0, "Icarus Verilog version 12.0 (stable)\n", ""),
        vvp=(0, "Icarus Verilog runtime version 12.0 (stable)\n", ""),
    )
    findings = _keys(tc.toolchain_findings(twelve, system="Darwin"))

    assert findings["icarus-no-quiet"].severity == "info"
    assert "-q" in findings["icarus-no-quiet"].detail
    assert findings["vivado-macos"].severity == "info"


def test_new_gcc_needs_misa_spec_and_prefix_hint() -> None:
    results = _results(**{
        "riscv64-unknown-elf-gcc": FileNotFoundError,
        "riscv64-elf-gcc": (0, "riscv64-elf-gcc (GCC) 14.2.0\n", ""),
    })
    findings = _keys(tc.toolchain_findings(results, system="Darwin"))

    assert findings["gcc-misa-spec"].severity == "warning"
    assert "-misa-spec=2.2" in findings["gcc-misa-spec"].fix
    assert findings["gcc-prefix"].fix == "编译时指定前缀：make GCCPREFIX=riscv64-elf-"
    assert "gcc-missing" not in findings


def test_wrong_architecture_gcc_is_an_error_not_missing() -> None:
    results = _results(**{
        "riscv64-unknown-elf-gcc": (2, "", "riscv64-unknown-elf-gcc: 1: Syntax error: \")\" unexpected\n"),
    })
    findings = _keys(tc.toolchain_findings(results, system="Linux"))

    assert findings["gcc-wrong-arch"].severity == "error"
    assert "gcc-missing" not in findings


def test_gcc_prefixes_count_as_one_tool_and_missing_prefixes_fold() -> None:
    results = _results(**{
        "riscv64-unknown-elf-gcc": FileNotFoundError,
        "riscv64-elf-gcc": (0, "riscv64-elf-gcc (GCC) 14.2.0\n", ""),
    })
    shown = [item.key for item in tc.compact_results(results)]
    assert shown.count("gcc:riscv64-elf-") == 1 and not [key for key in shown if key.startswith("gcc:riscv64-u")]
    found, total = tc.tool_counts(results)
    assert total == len({item.key.partition(":")[0] for item in results}) and found == total

    nothing = _results(**{f"{prefix}gcc": FileNotFoundError for prefix in tc.GCC_PREFIXES})
    compact = tc.compact_results(nothing)
    gcc_rows = [item for item in compact if item.key.startswith("gcc")]
    assert [item.key for item in gcc_rows] == ["gcc"] and gcc_rows[0].status == "missing"
    assert all(f"{prefix}gcc" in gcc_rows[0].detail for prefix in tc.GCC_PREFIXES)
    assert [item.key for item in compact].index("gcc") == [item.key for item in nothing].index(
        f"gcc:{tc.GCC_PREFIXES[0]}")
    assert tc.tool_counts(nothing) == (total - 1, total)
    assert "gcc-missing" in _keys(tc.toolchain_findings(nothing, system="Linux"))

    broken = _results(**{f"{prefix}gcc": FileNotFoundError for prefix in tc.GCC_PREFIXES[1:]}, **{
        f"{tc.GCC_PREFIXES[0]}gcc": (2, "", "Syntax error: \")\" unexpected\n")})
    keys = [item.key for item in tc.compact_results(broken)]
    assert f"gcc:{tc.GCC_PREFIXES[0]}" in keys and "gcc" in keys


def test_unavailable_probes_are_not_reported_as_missing() -> None:
    blocked = {name: PermissionError for name in (
        "qemu-system-riscv32", "make", "git", "gtkwave", "vivado", *[f"{prefix}gcc" for prefix in tc.GCC_PREFIXES])}
    findings = _keys(tc.toolchain_findings(_results(**blocked), system="Linux"))

    for key in ("qemu-missing", "make-missing", "git-missing", "gtkwave-missing", "vivado-missing", "gcc-missing"):
        assert key not in findings


def test_missing_tools_get_platform_install_hints() -> None:
    gone = {name: FileNotFoundError for name in (
        "iverilog", "vvp", "verilator", "qemu-system-riscv32", "make", "git", "gtkwave", "vivado",
        *[f"{prefix}gcc" for prefix in tc.GCC_PREFIXES])}
    findings = _keys(tc.toolchain_findings(_results(**gone), system="Windows"))

    assert findings["icarus-missing"].severity == "warning"
    assert "bleyer.org" in findings["icarus-missing"].fix
    assert findings["git-missing"].fix.startswith("安装 Git for Windows")
    assert {"verilator-missing", "qemu-missing", "gcc-missing", "make-missing", "gtkwave-missing",
            "vivado-missing"} <= set(findings)
    assert "icarus-lab3" not in findings


def test_wrong_vivado_version_is_a_warning() -> None:
    findings = _keys(tc.toolchain_findings(_results(vivado=(0, "Vivado v2019.2 (64-bit)\n", "")), system="Linux"))

    assert findings["vivado-version"].severity == "warning"
    assert tc.COURSE_VIVADO in findings["vivado-version"].title


def test_macos_clt_skip_only_applies_to_usr_bin_stubs() -> None:
    git = next(spec for spec in tc.PROBE_SPECS if spec.key == "git")
    icarus = next(spec for spec in tc.PROBE_SPECS if spec.key == "iverilog")
    stub = {"git": "/usr/bin/git", "iverilog": "/usr/bin/iverilog"}.get

    skip = tc.macos_clt_skip(stub, system="Darwin", developer_tools_present=lambda: False)
    assert skip(git) == tc.MACOS_CLT_DETAIL
    assert skip(icarus) is None
    assert tc.macos_clt_skip(stub, system="Darwin", developer_tools_present=lambda: True)(git) is None
    assert tc.macos_clt_skip(stub, system="Linux", developer_tools_present=lambda: False)(git) is None
    brew = tc.macos_clt_skip({"git": "/opt/homebrew/bin/git"}.get, system="Darwin",
                             developer_tools_present=lambda: False)
    assert brew(git) is None

    runner = FakeRunner(dict(VERSIONS))
    results = {item.key: item for item in tc.probe_tools(runner, include_vivado=False, skip=skip)}
    assert results["git"].status == "missing" and results["git"].detail == tc.MACOS_CLT_DETAIL
    assert ("git", "--version") not in runner.calls


def test_probe_resources_follow_shell_naming() -> None:
    assert doctor.probe_resource("vivado.bat") == "shell:vivado"
    assert doctor.probe_resource("Riscv64-Unknown-Elf-GCC.EXE") == "shell:riscv64-unknown-elf-gcc"
    grouped = dict(doctor.probe_authority())
    assert "shell:git" not in grouped
    rules = grouped["shell:iverilog"]
    assert rules[0]["conditions"] == {"argv": ["iverilog", "-V"], "match": "exact", "cwd": ".",
                                      "timeout_max_s": doctor.PROBE_TIMEOUT_MAX_S}
    assert grouped["shell:vivado"][0]["conditions"]["timeout_max_s"] == doctor.VIVADO_TIMEOUT_MAX_S


# ---------------------------------------------------------------------------
# Paths and identity
# ---------------------------------------------------------------------------


def test_redact_path_hides_the_home_folder() -> None:
    assert tc.redact_path("/Users/alice/cod/thinpad_top", "/Users/alice") == "~/cod/thinpad_top"
    assert tc.redact_path("C:\\Users\\Bob\\Desktop\\lab", None) == "~/Desktop/lab"
    assert tc.redact_path("/home/carol/x", None) == "~/x"
    assert tc.redact_path("/opt/cod/lab", "/Users/alice") == "/opt/cod/lab"


def test_workspace_path_findings_cover_course_pitfalls() -> None:
    home = "/Users/张三"
    in_home = _keys(tc.workspace_path_findings("/Users/张三/cod/thinpad_top", system="Darwin", home=home))
    assert in_home["path-non-ascii"].severity == "error"
    assert in_home["path-non-ascii"].evidence == ""
    assert "用户目录" in in_home["path-non-ascii"].detail

    project = _keys(tc.workspace_path_findings("/Users/alice/实验 2/thinpad_top", system="Darwin",
                                               home="/Users/alice"))
    assert project["path-non-ascii"].evidence == "~/实验 2/thinpad_top"
    assert project["path-space"].severity == "warning"

    cloud = _keys(tc.workspace_path_findings("C:\\Users\\bob\\OneDrive\\cod\\" + "x" * 90, system="Windows"))
    assert cloud["path-cloud-sync"].title == "项目在 OneDrive 同步目录中"
    assert cloud["path-too-long"].severity == "warning"

    wsl = _keys(tc.workspace_path_findings("\\\\wsl$\\Ubuntu\\home\\bob\\cod", system="Windows"))
    assert wsl["path-network"].title == "项目在 WSL 或网络共享目录中"
    mnt = _keys(tc.workspace_path_findings("/mnt/c/cod/thinpad_top", system="Linux"))
    assert mnt["path-wsl-mnt"].severity == "info"
    assert tc.workspace_path_findings("/home/bob/cod/thinpad_top", system="Linux", home="/home/bob") == []


def test_host_identity_findings_report_booleans_only() -> None:
    findings = tc.host_identity_findings("张三的电脑", "张三")
    assert [item.id for item in findings] == ["hostname-non-ascii", "username-non-ascii"]
    assert all("张三" not in item.detail + item.evidence + item.title for item in findings)
    assert tc.host_identity_findings("lab-pc", "student") == []


# ---------------------------------------------------------------------------
# Project layout
# ---------------------------------------------------------------------------


class FakeView:
    """In-memory ``FileView`` built from ``{path: text}``."""

    def __init__(self, files: dict[str, str]) -> None:
        self.files = files

    def list_dir(self, rel: str) -> list[tuple[str, str]] | None:
        prefix = "" if rel in {"", "."} else rel.rstrip("/") + "/"
        entries: dict[str, str] = {}
        for path in self.files:
            if not path.startswith(prefix):
                continue
            head, sep, _rest = path[len(prefix):].partition("/")
            entries[head] = "directory" if sep else "file"
        if not entries and prefix:
            return None
        return sorted(entries.items())

    def read_text(self, rel: str, max_bytes: int = 262_144) -> str | None:
        return self.files.get(rel)


XPR = """<?xml version="1.0" encoding="UTF-8"?>
<Project Version="7" Path="thinpad_top.xpr">
  <FileSets Version="1" Minor="32">
    <FileSet Name="sources_1" Type="DesignSrcs" RelSrcDir="$PSRCDIR/sources_1" RelGenDir="$PGENDIR/sources_1">
      <File Path="$PSRCDIR/sources_1/new/thinpad_top.sv"/>
      <File Path="$PSRCDIR/sources_1/new/alu.sv"/>
      <File Path="$PSRCDIR/sources_1/new/gone.sv"/>
      <File Path="D:/Users/stu/Desktop/regfile.sv"/>
      <Config><Option Name="TopModule" Val="thinpad_top"/></Config>
    </FileSet>
    <FileSet Name="sim_1" Type="SimulationSrcs" RelSrcDir="$PSRCDIR/sim_1" RelGenDir="$PGENDIR/sim_1">
      <File Path="$PSRCDIR/sim_1/new/tb.sv"/>
      <Config><Option Name="TopModule" Val="tb"/></Config>
    </FileSet>
  </FileSets>
</Project>
"""


def _template(**extra: str) -> dict[str, str]:
    files = {
        "thinpad_top.xpr": XPR,
        "thinpad_top.srcs/sources_1/new/thinpad_top.sv": "module thinpad_top(); endmodule\n",
        "thinpad_top.srcs/sources_1/new/alu.sv": "module alu(); endmodule\n",
        "thinpad_top.srcs/sim_1/new/tb.sv": "module tb(); endmodule\n",
    }
    files.update(extra)
    return files


def test_project_findings_recognise_the_template_and_xpr_problems() -> None:
    view = FakeView(_template(**{
        "thinpad_top.srcs/sources_1/new/alu_old.sv": "// copy\nmodule alu(); endmodule\n",
    }))
    info, findings = tc.project_findings(view)
    by_id = _keys(findings)

    assert info.kind == "thinpad_top" and info.design_top == "thinpad_top" and info.sim_top == "tb"
    assert by_id["project-layout"].title == "识别到 thinpad_top 模板工程：thinpad_top.xpr"
    assert by_id["xpr-absolute-path"].evidence == "~/Desktop/regfile.sv"
    assert by_id["xpr-missing-file"].evidence == "thinpad_top.srcs/sources_1/new/gone.sv"
    assert by_id["xpr-unlisted-source"].evidence == "thinpad_top.srcs/sources_1/new/alu_old.sv"
    assert by_id["duplicate-module"].evidence.startswith("alu: ")
    assert info.to_dict()["source_files"] == 3


def test_project_findings_for_nested_and_missing_projects() -> None:
    nested_info, nested = tc.project_findings(FakeView({"lab/thinpad_top.xpr": XPR, "README.md": "x"}))
    assert nested_info.kind == "nested" and nested[0].id == "project-nested"
    # Two steps with a quoted folder: Windows PowerShell 5.1 has no "&&".
    assert 'cd "lab"' in nested[0].fix and "&&" not in nested[0].fix

    none_info, none = tc.project_findings(FakeView({"README.md": "x", "kernel/start.S": "x"}))
    assert none_info.kind == "none" and [item.id for item in none] == ["project-no-xpr"]


# ---------------------------------------------------------------------------
# PLL and Flash shims
# ---------------------------------------------------------------------------


def _xci(**values: str) -> str:
    items = ", ".join(f'"{key}": [ {{ "value": "{value}", "resolve_type": "user" }} ]' for key, value in values.items())
    return '{ "schema": "xilinx.com:schema:json_instance:1.0", "ip_inst": { "parameters": { ' + items + " } } }"


TEMPLATE_XCI = _xci(
    PRIMARY_PORT="clk_in1", PRIM_IN_FREQ="50", NUM_OUT_CLKS="2", CLK_OUT1_PORT="clk_out1",
    CLKOUT1_REQUESTED_OUT_FREQ="10", CLKOUT2_USED="true", CLK_OUT2_PORT="clk_out2",
    CLKOUT2_REQUESTED_OUT_FREQ="20", USE_RESET="true", RESET_TYPE="ACTIVE_HIGH", RESET_PORT="reset",
    USE_LOCKED="true", LOCKED_PORT="locked",
)


def test_template_pll_xci_uses_the_packaged_shim() -> None:
    config = tc.parse_pll_xci(TEMPLATE_XCI)

    assert config == tc.DEFAULT_PLL
    assert tc.pll_shim_source(config) == tc.sim_asset(tc.PLL_SHIM_ASSET)
    assert "module pll_example" in tc.sim_asset(tc.PLL_SHIM_ASSET)
    assert "module x28fxxxp30" in tc.flash_stub_source()


def test_custom_pll_xci_generates_matching_ports_and_rejects_odd_names() -> None:
    xci = _xci(PRIM_IN_FREQ="100", NUM_OUT_CLKS="1", CLKOUT1_REQUESTED_OUT_FREQ="25", RESET_TYPE="ACTIVE_LOW",
               RESET_PORT="resetn", USE_LOCKED="false", PRIMARY_PORT='clk; initial $system("x")')
    config = tc.parse_pll_xci(xci)
    source = tc.pll_shim_source(config)

    assert config.clk_in_port == "clk_in1" and config.clk_in_mhz == 100.0
    assert config.outputs == (("clk_out1", 25.0),)
    assert config.reset_active_low and config.locked_port is None
    assert "always #(20.0) clk_out1 = ~clk_out1;" in source
    assert "input  wire resetn" in source and "locked" not in source
    assert "$system" not in source
    assert tc.parse_pll_xci(_xci(PRIM_IN_FREQ="inf")).clk_in_mhz == 50.0


def test_module_detection_ignores_comments_and_declarations() -> None:
    text = "// pll_example old (\nmodule top; pll_example clocks (.clk_in1(c)); endmodule\n"
    assert tc.instantiates_module(text, "pll_example")
    assert not tc.instantiates_module("module pll_example (input a); endmodule", "pll_example")
    assert not tc.instantiates_module("/* x28fxxxp30 flash ( */ module t; endmodule", "x28fxxxp30")
    assert tc.defines_module("module pll_example #(parameter X = 1) (input a); endmodule", "pll_example")


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------


def test_presets_resolve_aliases_and_list_template_files() -> None:
    assert tc.resolve_preset("LAB5") is tc.PRESETS["cpu"]
    assert tc.resolve_preset("lab0") is tc.PRESETS["ex0"]
    assert tc.resolve_preset("lab9") is None
    assert tc.PRESETS["lab3"].simulator == "verilator"

    view = FakeView({
        "thinpad_top.srcs/sim_1/new/tb/lab2_tb.sv": "module lab2_tb; endmodule\n",
        "thinpad_top.srcs/sources_1/new/lab2/alu.sv": "module alu; endmodule\n",
        "thinpad_top.srcs/sources_1/new/lab2/notes.txt": "x",
    })
    files, missing = tc.preset_sources(view, tc.PRESETS["lab2"])
    assert files == ["thinpad_top.srcs/sim_1/new/tb/lab2_tb.sv", "thinpad_top.srcs/sources_1/new/lab2/alu.sv"]
    assert missing == ["thinpad_top.srcs/sim_1/new/clock.v"]


# ---------------------------------------------------------------------------
# Screening HDL before it is compiled and run
# ---------------------------------------------------------------------------


def _rules(text: str, *, model: bool = True) -> list[str]:
    return [issue.rule for issue in tc.screen_hdl(text, path=f"{BUILD_DIR}/tb.sv", model_authored=model)]


def test_code_execution_is_refused_in_every_file() -> None:
    assert _rules('initial $system("rm -rf ~");', model=False) == ["system-task"]
    assert _rules('import "DPI-C" function int f();', model=False) == ["dpi"]
    assert _rules("initial $c(\"system(0);\");", model=False) == ["verilator-c"]
    assert _rules("integer x; initial x = $c32(\"system(0)\");", model=False) == ["verilator-c"]
    assert _rules("`define C $c\nmodule m; initial `C(\"1;\"); endmodule", model=False) == ["verilator-c"]
    assert _rules("`define S(x) `\"x`\"\nimport `S(DPI-C) function int f();", model=False) == ["dpi"]
    assert _rules("`systemc_header\n#include <x>\n`verilog", model=False) == ["verilator-systemc"]
    assert _rules('// $system("x")\n/* $system */ initial $display("hello");', model=False) == []
    assert _rules("import pkg::*; initial x = $clog2(8) + $countones(y) + $cast(a, b);", model=False) == []


def test_escaped_identifiers_cannot_hide_code_behind_comment_markers() -> None:
    hidden = 'reg \\x//y ; initial begin \\x//y = 1; $system("rm -rf ~"); end'
    assert _rules(hidden, model=False) == ["system-task"]
    assert _rules('reg \\a/*b ; initial $system("x"); // */', model=False) == ["system-task"]
    assert tc.strip_comments("a \\b//c d // e") == "a \\b//c d     "


def test_model_files_may_not_define_macros_or_import_foreign_code() -> None:
    assert _rules("`define W 8\nmodule t; endmodule") == ["define"]
    assert _rules("module t; import pkg::*; import other::name; endmodule") == []
    assert _rules("module t; import `PKG; endmodule") == ["dpi", "import"]
    assert _rules("module t; reg \\odd.name ; endmodule") == ["escaped-identifier"]
    assert _rules('module t; initial $display("a\\tb\\n"); endmodule') == []
    assert _rules('module t; initial $display("import x"); endmodule') == []


def test_model_files_may_read_the_workspace_but_write_only_scratch() -> None:
    assert _rules('initial $readmemh("../../../thinpad_top.srcs/sim_1/new/main.mem", mem);') == []
    assert _rules('initial fd = $fopen("../../../kernel.bin", "rb");') == []
    assert _rules('initial fd = $fopen("trace.txt", "w"); initial $dumpfile("my.vcd");') == []
    assert _rules('initial $writememh("../build/dump.hex", mem);') == []

    assert _rules('initial $readmemh("/etc/passwd", mem);') == ["file-path"]
    assert _rules('initial $readmemh("../../../.git/config", mem);') == ["file-path"]
    assert _rules('initial fd = $fopen("../../../thinpad_top.srcs/sources_1/new/alu.sv", "w");') == ["file-path"]
    assert _rules('initial fd = $fopen("../../../x.sv");') == ["file-path"]
    assert _rules('initial $writememh("../../../alu.sv", mem);') == ["file-path"]
    assert _rules('initial $dumpfile("../../x.vcd");') == ["file-path"]
    assert _rules("initial fd = $fopen(name, \"w\");") == ["computed-file-name"]
    assert sorted(_rules('initial fd = $fopen({"a", "b"}, "w");')) == ["computed-file-name", "string-build"]
    assert _rules("initial $dumpfile;") == []


def test_model_files_cannot_smuggle_paths_or_internal_tasks() -> None:
    assert _rules('sram_model #(.FILE("/tmp/x.bin")) ram();') == ["path-string"]
    assert _rules('localparam P = "../../../../outside.bin";') == ["path-string"]
    assert _rules('localparam P = "\\057etc\\057passwd";') == ["path-string"]
    assert _rules('initial $display("../build is fine");') == []
    assert _rules("initial $ivl_darray_method$delete(x);") == ["internal-task"]
    assert _rules('initial $sdf_annotate("x.sdf");') == ["file-task"]
    assert _rules('initial $dumpports(top, "x.evcd");') == ["file-task"]
    assert _rules('`include "defs.vh"\n`include "sub/defs.vh"') == []
    assert _rules('`include "../../../defs.vh"') == ["include"]
    assert _rules("`include <defs.vh>") == ["include"]
    assert _rules("`include `HEADER") == ["include"]
    assert tc.include_targets('`include "a.vh"\n// `include "b.vh"\n`include <c.vh>') == ["a.vh"]


def test_run_relative_targets_are_resolved_from_the_run_folder() -> None:
    assert tc.run_relative_target("sim.log") == f"{RUN_DIR}/sim.log"
    assert tc.run_relative_target("../build/x.hex") == f"{BUILD_DIR}/x.hex"
    assert tc.run_relative_target("../../../src/alu.v") == "src/alu.v"
    for name in ("/etc/passwd", "~/x", "C:/x", "a\\b", "../../../../x", "../../../.git/HEAD", ""):
        assert tc.run_relative_target(name) is None, name


# ---------------------------------------------------------------------------
# Command shapes behind the Host-issued authority
# ---------------------------------------------------------------------------

SHAPES = {
    "icarus_lint": tc.ICARUS_LINT_SHAPE,
    "icarus_compile": tc.ICARUS_COMPILE_SHAPE,
    "vvp_run": tc.VVP_RUN_SHAPE,
    "vvp_run_compat": tc.VVP_RUN_COMPAT_SHAPE,
    "verilator_lint": tc.VERILATOR_LINT_SHAPE,
    "verilator_build": tc.VERILATOR_BUILD_SHAPE,
    "verilator_run": tc.verilator_run_shape(False),
    "verilator_run_windows": tc.verilator_run_shape(True),
}


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_command_shapes_stay_small(name: str) -> None:
    assert len(SHAPES[name].encode("utf-8")) < 1024


def test_compile_shape_rejects_extra_outputs_and_paths() -> None:
    shape = tc.ICARUS_COMPILE_SHAPE
    for token in (*tc.ICARUS_COMPILE_PREFIX, "-stb", "-I./thinpad_top.srcs/sim_1/new", "src/alu.v",
                  "thinpad_top.srcs/sources_1/new/lab 2/alu.sv", f"{BUILD_DIR}/cod_sim_guard.v"):
        assert tc.token_allowed(shape, token), token
    for token in ("-o", "-osrc/alu.v", "-o./src/alu.v", "src/alu.c", "../alu.v", "/tmp/alu.v", "C:/x.v",
                  "-I/etc", "-I../x", "-Wall", "-DX=1", "-y.", "-c", "src/$x.v", "-"):
        assert not tc.token_allowed(shape, token), token


def test_verilator_shapes_reject_cxx_inputs_and_runtime_options() -> None:
    build = tc.VERILATOR_BUILD_SHAPE
    assert tc.token_allowed(build, tc.VERILATOR_TRACE_FILE)
    for token in ("--exe", "main.cpp", "-CFLAGS", "-LDFLAGS", "--Mdir", "src/x.vlt", f"{BUILD_DIR}/other.vlt",
                  "-f", "args.f", "--trace-fst"):
        if token in tc.VERILATOR_BUILD_PREFIX:
            continue
        assert not tc.token_allowed(build, token), token
    assert not tc.token_allowed(tc.VERILATOR_LINT_SHAPE, tc.VERILATOR_TRACE_FILE)
    run = tc.verilator_run_shape(False)
    assert tc.token_allowed(run, "+cod_pll_lock_ns=100")
    for token in ("+verilator+seed+1", "+VERILATOR+debug", "+trace=../../x", "+file=/etc/passwd", "-x"):
        assert not tc.token_allowed(run, token), token


def test_plusarg_pattern_rejects_paths_and_simulator_options() -> None:
    assert tc.PLUSARG_RE.match("+TRACE")
    assert tc.PLUSARG_RE.match("+cod_pll_lock_ns=2000")
    assert tc.PLUSARG_RE.match("+seed=1,2:3.5-x")
    for value in ("+verilator+rand+reset+2", "+Verilator+x", "+a=/b", "+a=b/c", "+a b", "+", "trace", "+1x"):
        assert not tc.PLUSARG_RE.match(value), value
    assert hdl._validate_plusargs(["+a", "+b=1"]) == ["+a", "+b=1"]
    with pytest.raises(hdl._InputProblem):
        hdl._validate_plusargs(["+a=../x"])


def test_workspace_paths_are_normalised_or_refused() -> None:
    assert hdl.normalize_workspace_path(".\\src\\\\alu.v", what="文件路径") == "src/alu.v"
    for value in ("/etc/passwd", "../x.v", "src/../x.v", "C:/x.v", "-I.", "+x", ".git/config", "a;b.v", "~/x.v"):
        with pytest.raises(hdl._InputProblem):
            hdl.normalize_workspace_path(value, what="文件路径")


def test_authority_rules_pin_outputs_and_working_folders() -> None:
    rules = {rule["rule_id"]: (resource, rule) for resource, items in hdl.shell_authority(False) for rule in items}

    _, compile_rule = rules["cod.hdl.iverilog.compile"]
    assert compile_rule["conditions"]["argv"] == ["iverilog", "-g2012", f"-o./{BUILD_DIR}/sim.vvp"]
    assert compile_rule["conditions"]["cwd"] == "."
    assert rules["cod.hdl.vvp.run"][1]["conditions"]["cwd"] == RUN_DIR
    assert rules["cod.hdl.verilator.run"][1]["conditions"]["cwd"] == RUN_DIR
    assert rules["cod.hdl.verilator.run"][0] == "shell:../build/verilator/vcod_sim_top"
    assert hdl.verilator_binary_resource(True) == "shell:../build/verilator/vcod_sim_top.exe"
    for rule_id, (_resource, rule) in rules.items():
        if rule["effect"] == "deny":
            assert rule["conditions"]["match"] == "prefix" and rule["conditions"]["regex_token"], rule_id
        else:
            assert rule["conditions"]["timeout_max_s"] <= hdl.RUN_TIMEOUT_MAX_S, rule_id


# ---------------------------------------------------------------------------
# Output parsing
# ---------------------------------------------------------------------------

VERILATOR_LINT = """\
%Warning-EOFNEWLINE: thinpad_top.srcs/sim_1/new/sram_model.v:472:22: Missing newline at end of file
%Warning-UNUSEDSIGNAL: thinpad_top.srcs/sim_1/new/sram_model.v:69:6: Signal is not used: 'tblz'
                                                                   : ... note: In instance 'tb.ext2'
%Warning-WIDTHTRUNC: thinpad_top.srcs/sources_1/new/lab2/alu.sv:12:15: Operator ASSIGN expects 4 bits
%Error: thinpad_top.srcs/sources_1/new/lab2/regfile.sv:7:3: syntax error, unexpected end
%Error: Exiting due to 1 error(s)
"""


def test_verilator_diagnostics_put_errors_then_student_files_first() -> None:
    diagnostics, counts = tc.parse_diagnostics(VERILATOR_LINT, tool="verilator", limit=3)

    assert counts == {"error": 1, "warning": 3}
    assert [(item["severity"], item["origin"]) for item in diagnostics] == [
        ("error", "student"), ("warning", "student"), ("warning", "course")]
    assert diagnostics[0]["line"] == 7 and diagnostics[0]["column"] == 3
    assert diagnostics[1]["code"] == "WIDTHTRUNC"


def test_icarus_diagnostics_classify_syntax_errors_and_sorry() -> None:
    text = (
        "thinpad_top.srcs/sources_1/new/lab2/alu.sv:5: syntax error\n"
        "thinpad_top.srcs/sources_1/new/lab2/alu.sv:5: error: Invalid module item.\n"
        "thinpad_top.srcs/sim_1/new/tb.sv:9: sorry: constant selects in always_* processes are not supported\n"
        ".cod-agent/work/build/pll_example_behav.sv:3: warning: timescale inherited\n"
        "I give up.\n"
    )
    diagnostics, counts = tc.parse_diagnostics(text, tool="icarus")

    assert counts == {"error": 2, "warning": 2}
    assert diagnostics[0]["message"] == "syntax error"
    assert diagnostics[2]["message"].startswith("sorry（Icarus 不支持）")
    assert {item["origin"] for item in diagnostics} == {"student", "course", "cod-agent"}


def test_simulation_summary_reads_finish_and_suspicious_lines() -> None:
    icarus_log = (
        "BaseRAM Init Size(words): 0\n"
        "ERROR: expected 0x5 got 0x4\n"
        "[cod-agent] stop time reached (1000 ns)\n"
        "thinpad_top.srcs/sim_1/new/tb/lab4_tb.sv:72: $finish called at 198032549 (1ps)\n"
    )
    summary = tc.summarize_simulation(icarus_log, simulator="icarus")
    assert summary["finish"] == {"kind": "finish", "file": "thinpad_top.srcs/sim_1/new/tb/lab4_tb.sv", "line": 72,
                                 "time": "198032549 (1ps)", "time_ns": 198032.549}
    assert summary["stop_time_reached"] is True
    assert summary["errors"] == ["ERROR: expected 0x5 got 0x4"]

    verilator_log = (
        "- thinpad_top.srcs/sim_1/new/tb/lab3_tb.sv:62: Verilog $finish\n"
        "- Verilator: $finish at 11us; walltime 0.007 s; speed 1.555 ms/s\n"
    )
    summary = tc.summarize_simulation(verilator_log, simulator="verilator")
    assert summary["finished"] is True
    assert summary["finish"]["line"] == 62 and summary["finish"]["time"] == "11us"
    assert tc.summarize_simulation("nothing", simulator="icarus")["finished"] is False


def test_status_file_parsing() -> None:
    assert tc.parse_status_file(None) == {"written": False}
    assert tc.parse_status_file("end_time_ns=11200.000\nstopped_by_guard=0\n") == {
        "written": True, "end_time_ns": 11200.0, "stopped_by_guard": False}
    assert tc.parse_status_file("end_time_ns=5.5\nstopped_by_guard=1\n")["stopped_by_guard"] is True
    assert tc.tail_lines("a\nb\nc\n", 2) == "b\nc"


def test_generated_helpers_embed_stop_time_status_and_trace_scope() -> None:
    guard = tc.icarus_guard_source(5000)
    assert "#(5000);" in guard and f'$fopen("{tc.STATUS_FILE}", "w")' in guard
    assert tc.screen_hdl(guard, path=tc.GUARD_FILE, model_authored=True) == []

    wave = tc.WaveOptions(scope="cod_sim_top.tb.dut", depth=2, start_ns=100, end_ns=900, max_bytes=1 << 20)
    wrapper = tc.verilator_wrapper_source("tb", 1000, wave)
    assert "tb tb ();" in wrapper and "#(100);" in wrapper and "$dumpvars(2, cod_sim_top.tb.dut);" in wrapper
    assert "$dumpoff" not in wrapper and "$dumplimit" not in wrapper
    config = tc.verilator_trace_config(wave)
    assert config.splitlines()[0] == "`verilator_config"
    assert 'tracing_on -scope "cod_sim_top.tb.dut" -levels 2' in config
    assert 'tracing_on -scope "cod_sim_top.tb" \n' not in config
    assert "-levels" not in tc.verilator_trace_config(tc.WaveOptions(scope="cod_sim_top.tb"))
    with pytest.raises(ValueError):
        tc.verilator_trace_config(tc.WaveOptions(scope='tb" -levels 0\ntracing_on -scope "*'))

    icarus_wave = tc.icarus_wave_source(tc.WaveOptions(scope="tb", depth=0, end_ns=50, max_bytes=4096))
    assert "$dumplimit(4096);" in icarus_wave and "$dumpoff;" in icarus_wave


def test_explanations_follow_the_logpatterns_dict_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    from cod_agent.analysis import logpatterns

    seen: dict[str, object] = {}

    def fake_explain(text: str, *, max_matches: int = 30) -> dict[str, object]:
        seen["chars"], seen["max"] = len(text), max_matches
        match = {"id": "x", "tool": "icarus", "severity": "error", "title_zh": "标题", "explain_zh": "解" * 2000,
                 "next_steps_zh": ["a", "b", "c", "d", "e"], "related_cards": [], "count": 2, "first_line": 3,
                 "line": "ERROR", "subjects": ["s"], "private": object()}
        return {"summary": {}, "matches": [match, "junk", match], "omitted": 0, "first_error": None, "detected": {}}

    monkeypatch.setattr(logpatterns, "explain", fake_explain)
    items = tc.explain_text("ERROR\n", limit=2)
    assert seen["max"] == 2
    assert len(items) == 1 and "private" not in items[0]
    assert len(items[0]["explain_zh"]) == 600 and items[0]["next_steps_zh"] == ["a", "b", "c", "d"]
    assert items[0]["first_line"] == 3

    long = tc.explain_text("x" * (tc.EXPLAIN_MAX_CHARS + 10))
    assert seen["chars"] == tc.EXPLAIN_MAX_CHARS + 1 and "first_line" not in long[0]
    assert tc.explain_text("") == []

    monkeypatch.setattr(logpatterns, "explain", lambda text, max_matches=30: ["not", "a", "dict"])
    assert tc.explain_text("ERROR") == []


# ---------------------------------------------------------------------------
# Host doctor report
# ---------------------------------------------------------------------------


def test_host_doctor_reports_tools_findings_and_project(tmp_path: Path) -> None:
    project = tmp_path / "thinpad_top"
    (project / "thinpad_top.srcs" / "sources_1" / "new").mkdir(parents=True)
    (project / "thinpad_top.srcs" / "sim_1" / "new").mkdir(parents=True)
    (project / "thinpad_top.xpr").write_text(XPR, encoding="utf-8")
    runner = FakeRunner(dict(VERSIONS, git=FileNotFoundError))

    report = tc.host_doctor(project, runner=runner, include_vivado=False, system="Linux")
    assert [item["key"] for item in report["tools"]][:3] == ["iverilog", "vvp", "verilator"]
    assert report["project"]["kind"] == "thinpad_top"
    ids = {item["id"] for item in report["findings"]}
    assert {"git-missing", "project-layout", "xpr-missing-file"} <= ids
    text = tc.format_report(report)
    assert "Icarus Verilog：13.0" in text and "没有找到 git" in text and "建议：" in text
    assert all(call[0] != "vivado" for call in runner.calls)


# Folder names that a case-insensitive or Windows file system resolves to
# ``.cod-agent`` or ``.git``: case, ignorable format characters, trailing dots or
# spaces, 8.3 short names and characters whose upper case is ASCII.
_PRODUCT_ALIASES = (".COD-AGENT/work/tb.v", ".Cod-Agent/work/tb.v", ".cod-agent./work/tb.v",
                    ".cod-agent /work/tb.v", "COD-AG~1/work/tb.v", ".cod-ag\u200cent/work/tb.v")
_GIT_ALIASES = (".GIT/config", ".Git/HEAD", "src/.g\u0131t/config", ".gi\u200ct/config", ".git./config", "GIT~1/config")


def test_alias_spellings_of_product_and_git_folders_are_refused() -> None:
    assert hdl.normalize_workspace_path(".cod-agent/work/tb.v", what="文件路径") == ".cod-agent/work/tb.v"
    for value in (*_PRODUCT_ALIASES, *_GIT_ALIASES):
        with pytest.raises(hdl._InputProblem):
            hdl.normalize_workspace_path(value, what="文件路径")


def test_any_spelling_of_the_product_folder_counts_as_model_written() -> None:
    for path in (".cod-agent/work/tb.v", ".Cod-Agent/work/tb.v", "lab/.cod-agent/work/tb.v", ".COD-AGENT/x.v"):
        assert hdl.is_product_path(path), path
    for path in ("src/alu.v", "cod-agent/x.v", ".cod-agents/x.v"):
        assert not hdl.is_product_path(path), path


def test_run_relative_targets_refuse_git_in_any_spelling() -> None:
    for name in ("../../../.GIT/config", "../../../.Git/HEAD", "../../../src/.g\u0131t/x", "../../../.git./config",
                 "../../../GIT~1/config", "../../../.gi\u200ct/config"):
        assert tc.run_relative_target(name) is None, name
    screen = tc.screen_hdl('module t; reg [7:0] m [0:3]; initial $readmemh("../../../.GIT/config", m); endmodule\n',
                           path=".cod-agent/work/t.v", model_authored=True)
    assert [issue.rule for issue in screen] == ["file-path"]


def test_model_include_of_git_or_product_aliases_is_refused() -> None:
    for name in (".GIT/config", "x/.Git/HEAD", ".COD-AGENT/home/x.vh", "GIT~1/config"):
        screen = tc.screen_hdl(f'`include "{name}"\nmodule t; endmodule\n', path=".cod-agent/work/t.v",
                               model_authored=True)
        assert [issue.rule for issue in screen] == ["include"], name


def _model_rules(text: str) -> list[str]:
    return [issue.rule for issue in tc.screen_hdl(text, path=".cod-agent/work/w.v", model_authored=True)]


def test_model_files_cannot_build_strings() -> None:
    concatenated = 'module w; ram #(.INIT_FILE({"/", "tmp/x.bin"})) u(); endmodule\n'
    replicated = 'module w; localparam P = {2{"../"}}; endmodule\n'
    formatted = 'module w; string s; initial s = $sformatf("%s/%s", "a", "b"); endmodule\n'
    legacy = 'module w; reg [8*16:1] s; initial $swrite(s, "%s", "a"); endmodule\n'
    assert sorted(_model_rules(concatenated)) == ["param-value", "string-build"]
    assert sorted(_model_rules(replicated)) == ["param-value", "path-string", "string-build"]
    assert _model_rules(formatted) == ["string-build"]
    assert _model_rules(legacy) == ["string-build"]


def test_model_parameter_values_are_bounded_to_small_numbers() -> None:
    refused = (
        'module w; ram #(.INIT_FILE(64\'h2f746d702f78)) u(); endmodule\n',
        "module w; ram #(.INIT_FILE('h2f746d702f78)) u(); endmodule\n",
        "module w; ram #(.INIT_FILE(65536 * 65536)) u(); endmodule\n",
        "module w; ram #(.INIT_FILE(2 ** 40)) u(); endmodule\n",
        "module w; ram #(.INIT_FILE(1 << 40)) u(); endmodule\n",
        "module w; ram #(.INIT_FILE(64'(1))) u(); endmodule\n",
        "module w; ram #(.INIT_FILE(123456789012)) u(); endmodule\n",
        "module w; ram #(.INIT_FILE($realtobits(1.5e300))) u(); endmodule\n",
        "module w; ram #(64'h2f746d702f78) u(); endmodule\n",
        "module w #(parameter P = 48'h2f746d702f78) (); endmodule\n",
    )
    for text in refused:
        assert _model_rules(text) == ["param-value"], text
    assert _model_rules("module w; ram u(); defparam u.INIT_FILE = 1; endmodule\n") == ["defparam"]
    assert _model_rules('module w; ram #(.INIT_FILE("\\000/tmp/x.bin")) u(); endmodule\n') == ["path-string"]
    assert _model_rules('module w; ram #(.INIT_FILE("a" + "b")) u(); endmodule\n') == ["param-value"]


def test_model_constants_cannot_be_widened_through_types_selects_or_calls() -> None:
    # Each of these made a course-style module open an absolute path outside the
    # workspace in Icarus 13 before the rules closed it (a 32-bit cap on values
    # alone did not stop them).
    chain = "module w; localparam [63:0] Z = 0; localparam [63:0] A = Z + Z; ram #(.INIT_FILE(A)) u(); endmodule\n"
    select = ("module w; localparam N = 1; localparam Z = N[63:0] & 0; localparam A = Z + Z;\n"
              "  ram #(.INIT_FILE(A)) u(); endmodule\n")
    function = ("module w; function automatic [63:0] f(input integer d); f = 64'h2f746d702f78; endfunction\n"
                "  localparam P = f(0);\n  ram #(.INIT_FILE(P)) u(); endmodule\n")
    enum = "module w; typedef enum logic [63:0] {E = 64'h2f746d702f78} e_t; ram #(.INIT_FILE(E)) u(); endmodule\n"
    assert _model_rules(chain) == ["param-type"]
    assert _model_rules(select) == ["param-value"]
    assert _model_rules(function) == ["param-value"]
    assert _model_rules(enum) == ["param-type"]
    wide_types = (
        "module w; localparam [511:0] P = 32'h2f2f2f2f << 400; endmodule\n",
        "module w; localparam [31:0][1:0] X = 0; endmodule\n",
        "module w; localparam time T = 10; endmodule\n",
        "module w; localparam longint T = 10; endmodule\n",
        "module w; localparam wide_t X = 0; endmodule\n",
        "module w; localparam [W-1:0] X = 0; endmodule\n",
        "module w; localparam int X [0:1] = '{1, 2}; endmodule\n",
        "module w #(parameter type T = logic [63:0]) (); endmodule\n",
        "module w; enum bit [32:0] {A} s; endmodule\n",
    )
    for text in wide_types:
        assert _model_rules(text) == ["param-type"], text
    computed = (
        "module w; specparam S = 64'h2f746d702f78; endmodule\n",
        'module w; localparam string S = "x/tmp/x.bin"; localparam string P = S.substr(1, 10); endmodule\n',
        "module w; ram #(.INIT_FILE(pkg::WIDE)) u(); endmodule\n",
        "module w; ram #(.INIT_FILE(other.P)) u(); endmodule\n",
        "module w; ram #(.INIT_FILE(`ROM_FILE)) u(); endmodule\n",
        "module w; ram #(.INIT_FILE(IMPORTED_NAME)) u(); endmodule\n",
        "module w; ram #(.INIT_FILE(type(x))) u(); endmodule\n",
    )
    for text in computed:
        assert _model_rules(text) == ["param-value"], text
    assert sorted(_model_rules("module w; let W = 64'h2f746d702f78; ram #(.INIT_FILE(W)) u(); endmodule\n")) == [
        "let", "param-value"]


def test_typed_narrow_parameters_may_hold_any_expression() -> None:
    text = (
        "module w; import pkg::*;\n"
        "  localparam int N = pkg::DEPTH * 4;\n"
        "  localparam [6:0] OP = OP_IMM;\n"
        "  localparam logic signed [15:0] OFFSET = -16'sd4;\n"
        "  localparam real T = 10.0;\n"
        "  parameter realtime HALF = 5ns;\n"
        '  localparam string F = "main.bin";\n'
        "  typedef enum logic [1:0] {IDLE, RUN} st_t;\n"
        "  genvar i;\n"
        "  dut #(.N(N), .OP(OP), .OFFSET(OFFSET), .T(T), .F(F), .S(RUN)) u();\n"
        "  generate for (i = 0; i < 2; i = i + 1) begin : g dut #(.ID(i)) v(); end endgenerate\n"
        "endmodule\n"
    )
    assert _model_rules(text) == []


def test_drive_relative_device_and_padded_parent_paths_count_as_leaving_the_scratch() -> None:
    for name in (r"C:..\\..\\x.bin", r"\\\\?\\C:\\x.bin", "//?/C:/x.bin", ".. /.. /.. /x.bin", "../... /x"):
        assert _model_rules(f'module w; ram #(.INIT_FILE("{name}")) u(); endmodule\n') == ["path-string"], name
    for text in ("...", "/", "// ----", "a / b", "50% ... done", "x/y.bin"):
        assert _model_rules(f'module w; initial $display("{text}"); endmodule\n') == [], text


def test_ordinary_model_testbench_parameters_and_delays_are_accepted() -> None:
    text = (
        "module w #(parameter PERIOD = 20, parameter WIDTH = 32) ();\n"
        "  localparam HALF = PERIOD / 2;\n"
        "  localparam AW = $clog2(1024) + 1;\n"
        "  localparam [31:0] BASE = 32'h8000_0000;\n"
        "  reg clk = 0;\n"
        "  always #(HALF) clk = ~clk;\n"
        "  dut #(.WIDTH(WIDTH), .BASE(BASE), .FREQ(50_000_000), .INIT_FILE(\"main.bin\"), .PERIOD(20.0)) u(.clk(clk));\n"
        "  initial begin #(PERIOD * 10); $display(\"%0d\", WIDTH); $finish; end\n"
        "endmodule\n"
    )
    assert _model_rules(text) == []
