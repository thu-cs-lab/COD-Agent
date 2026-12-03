"""hdl_lint, hdl_simulate and env_check called through the Agent libOS tool broker.

Real Icarus Verilog and Verilator runs are skipped when the tools are not
installed; fake POSIX scripts cover the vvp compatibility path.  Everything
runs inside a temporary workspace with the product's course grants and writes
only under ``.cod-agent/work``.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from agent_libos import Runtime
from agent_libos.config import DEFAULT_CONFIG
from agent_libos.substrate import LocalResourceProviderSubstrate

from cod_agent.analysis import toolchain as tc
from cod_agent.paths import RUN_DIR, SCRATCH_DIR
from cod_agent.tools import doctor, hdl

HAS_ICARUS = shutil.which("iverilog") is not None and shutil.which("vvp") is not None
HAS_VERILATOR = shutil.which("verilator") is not None
needs_icarus = pytest.mark.skipif(not HAS_ICARUS, reason="Icarus Verilog is not installed")
needs_verilator = pytest.mark.skipif(not HAS_VERILATOR, reason="Verilator is not installed")
POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="fake tools are POSIX shell scripts")

ALU = """\
module alu(input [3:0] a, input [3:0] b, output [3:0] y);
  assign y = a + b;
endmodule
"""
TB = """\
`timescale 1ns/1ps
module tb;
  reg clk = 0;
  reg [3:0] a = 4'd2, b = 4'd3;
  wire [3:0] y;
  integer n = 0;
  alu u(.a(a), .b(b), .y(y));
  always #5 clk = ~clk;
  initial begin
    if ($test$plusargs("hello")) $display("hello from plusargs");
    if ($value$plusargs("n=%d", n)) $display("n=%0d", n);
    #20 $display("y=%0d", y);
    #80 $finish;
  end
endmodule
"""
FOREVER_TB = """\
`timescale 1ns/1ps
module forever_tb;
  reg clk = 0;
  always #5 clk = ~clk;
endmodule
"""


class _Resources:
    def grant(self, resource: str, *rights: str, **extra: Any) -> dict[str, Any]:
        return {"resource": resource, "rights": list(rights), "delegable": False, **extra}


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "lab"
    (root / "src").mkdir(parents=True)
    (root / "src" / "alu.v").write_text(ALU, encoding="utf-8")
    (root / "tb.v").write_text(TB, encoding="utf-8")
    (root / "forever_tb.v").write_text(FOREVER_TB, encoding="utf-8")
    return root


@contextmanager
def _session(workspace: Path) -> Iterator[tuple[Runtime, str]]:
    runtime = Runtime.open("local", substrate=LocalResourceProviderSubstrate(workspace))
    try:
        resources = _Resources()
        fs = runtime.filesystem
        grants = [
            resources.grant(DEFAULT_CONFIG.runtime.default_human_resource, "write"),
            resources.grant(fs.workspace_resource(), "read"),
            resources.grant(fs.directory_resource_for(SCRATCH_DIR), "read", "write", "delete"),
            resources.grant(runtime.git.repository_resource, "read", "diff"),
            *hdl.shell_grants(resources),
            *doctor.shell_grants(resources),
        ]
        tools = [tool_type() for tool_type in (*hdl.TOOLS, *doctor.TOOLS)]
        handles = [runtime.tools.register_tool(tool, registered_by="cod-agent.host", ephemeral=True) for tool in tools]
        pid = runtime.process.spawn(
            image="base-agent:v0",
            goal="diagnose the lab",
            authority_manifest={"authorized_capabilities": grants, "approval_policy": {"requestable_capabilities": []}},
        )
        runtime.tools.configure_process_tools(pid, handles, assigned_by="test")
        yield runtime, pid
    finally:
        runtime.close()


def _call(runtime: Runtime, pid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    result = runtime.tools.call(pid, name, args)
    assert result.ok, result.error
    assert runtime.human.pending() == []
    return result.payload


def _files_outside_scratch(workspace: Path) -> set[str]:
    return {path.relative_to(workspace).as_posix() for path in workspace.rglob("*")
            if path.is_file() and not path.relative_to(workspace).as_posix().startswith(f"{SCRATCH_DIR}/")}


# ---------------------------------------------------------------------------
# Icarus Verilog
# ---------------------------------------------------------------------------


@needs_icarus
def test_icarus_simulation_reports_the_testbench_finish(workspace: Path) -> None:
    before = _files_outside_scratch(workspace)
    with _session(workspace) as (runtime, pid):
        result = _call(runtime, pid, "hdl_simulate", {
            "top": "tb", "files": ["tb.v", "src/alu.v"], "plusargs": ["+hello", "+n=7"]})

    assert result["ok"] and result["phase"] == "done" and result["simulator"] == "icarus"
    run = result["run"]
    assert run["cwd"] == RUN_DIR and run["exit_code"] == 0
    assert run["finished_by_testbench"] and not run["stopped_by_guard"]
    assert run["finish"]["file"] == "tb.v" and run["finish"]["time_ns"] == 100.0
    assert run["end_time_ns"] == 100.0
    assert "hello from plusargs" in run["tail"] and "n=7" in run["tail"] and "y=5" in run["tail"]
    assert (workspace / RUN_DIR / "sim.log").read_text(encoding="utf-8").count("y=5") == 1
    assert _files_outside_scratch(workspace) == before


@needs_icarus
def test_icarus_guard_stops_a_testbench_that_never_finishes(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        result = _call(runtime, pid, "hdl_simulate", {"top": "forever_tb", "files": ["forever_tb.v"], "stop_ns": 500})

    run = result["run"]
    assert result["ok"] and run["stopped_by_guard"] and not run["finished_by_testbench"]
    assert run["end_time_ns"] == 500.0
    assert any("stop_ns=500" in note and note.startswith("超时截断") for note in result["notes"])


@needs_icarus
def test_icarus_compile_errors_point_at_the_student_file(workspace: Path) -> None:
    (workspace / "src" / "alu.v").write_text("module alu(input a, output y)\n  assign y = a;\nendmodule\n",
                                             encoding="utf-8")
    with _session(workspace) as (runtime, pid):
        result = _call(runtime, pid, "hdl_simulate", {"top": "tb", "files": ["tb.v", "src/alu.v"]})

    assert not result["ok"] and result["phase"] == "compile" and result["run"] is None
    first = result["compile"]["diagnostics"][0]
    assert first["severity"] == "error" and first["file"] == "src/alu.v" and first["origin"] == "student"


@needs_icarus
def test_icarus_wave_dump_stays_in_the_run_folder(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        result = _call(runtime, pid, "hdl_simulate", {
            "top": "tb", "files": ["tb.v", "src/alu.v"], "wave": True, "wave_scope": "tb.u", "wave_depth": 1})

    wave = result["wave"]
    assert result["ok"] and wave["exists"] and wave["path"] == f"{RUN_DIR}/wave.vcd" and wave["scope_prefix"] == "tb"
    text = (workspace / RUN_DIR / "wave.vcd").read_text(encoding="utf-8")
    assert "$scope module u $end" in text and " clk $end" not in text


@needs_icarus
def test_icarus_lint_reports_diagnostics(workspace: Path) -> None:
    (workspace / "src" / "bad.v").write_text("module bad(input a, output y);\n  assign y = a +;\nendmodule\n",
                                             encoding="utf-8")
    with _session(workspace) as (runtime, pid):
        clean = _call(runtime, pid, "hdl_lint", {"files": ["src/alu.v"], "linter": "icarus"})
        broken = _call(runtime, pid, "hdl_lint", {"files": ["src/bad.v"], "linter": "icarus"})

    assert clean["ok"] and clean["linter"] == "icarus" and clean["step"]["counts"]["error"] == 0
    assert not broken["ok"] and broken["step"]["diagnostics"][0]["file"] == "src/bad.v"
    assert not (workspace / ".cod-agent" / "work" / "build" / "sim.vvp").exists()


# ---------------------------------------------------------------------------
# Verilator
# ---------------------------------------------------------------------------


@needs_verilator
def test_verilator_simulation_traces_only_the_requested_scope(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        result = _call(runtime, pid, "hdl_simulate", {
            "top": "tb", "files": ["tb.v", "src/alu.v"], "simulator": "verilator", "plusargs": ["+n=3"],
            "wave": True, "wave_scope": "tb.u", "wave_depth": 1})

    assert result["ok"], result["problems"] or result["compile"]
    run = result["run"]
    assert run["finished_by_testbench"] and run["finish"]["file"] == "tb.v"
    assert run["finish"]["time_ns"] == 100.0 and "n=3" in run["tail"]
    assert result["wave"]["scope_prefix"] == f"{tc.VERILATOR_TOP}.tb"
    text = (workspace / RUN_DIR / "wave.vcd").read_text(encoding="utf-8")
    assert "$scope module cod_sim_top $end" in text and "$scope module u $end" in text
    assert " clk $end" not in text and " a [3:0] $end" in text
    assert any("两值" in note for note in result["notes"])


@needs_verilator
def test_verilator_lint_marks_student_warnings(workspace: Path) -> None:
    (workspace / "src" / "narrow.v").write_text(
        "module narrow(input [7:0] a, output [3:0] y);\n  assign y = a;\nendmodule\n", encoding="utf-8")
    with _session(workspace) as (runtime, pid):
        result = _call(runtime, pid, "hdl_lint", {"files": ["src/narrow.v"]})

    assert result["linter"] == "verilator"
    warnings = [item for item in result["step"]["diagnostics"] if item["severity"] == "warning"]
    assert any(item["code"].startswith("WIDTH") and item["origin"] == "student" for item in warnings)


# ---------------------------------------------------------------------------
# Tool-independent paths
# ---------------------------------------------------------------------------


@POSIX_ONLY
def test_vvp_without_quiet_flag_is_retried_in_compatibility_mode(
        workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "old-icarus"
    bindir.mkdir()
    scripts = {
        "iverilog": "#!/bin/sh\nexit 0\n",
        "vvp": (
            "#!/bin/sh\n"
            "if [ \"$2\" = \"-q\" ]; then echo \"vvp: invalid option -- 'q'\" >&2; exit 1; fi\n"
            "printf 'tb.v:13: $finish called at 100000 (1ps)\\n' > sim.log\n"
            "printf 'end_time_ns=100.000\\nstopped_by_guard=0\\n' > cod_sim_status.txt\n"
            "cat sim.log\n"
        ),
    }
    for name, body in scripts.items():
        script = bindir / name
        script.write_text(body, encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    with _session(workspace) as (runtime, pid):
        result = _call(runtime, pid, "hdl_simulate", {"top": "tb", "files": ["tb.v", "src/alu.v"]})

    assert result["ok"] and result["run"]["command"] == [*tc.VVP_RUN_COMPAT_PREFIX]
    assert result["run"]["finish"]["time_ns"] == 100.0
    assert any("没有 -q" in note for note in result["notes"])


def test_missing_simulators_are_reported_as_data(workspace: Path, tmp_path: Path,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with _session(workspace) as (runtime, pid):
        lint = _call(runtime, pid, "hdl_lint", {"files": ["src/alu.v"]})
        sim = _call(runtime, pid, "hdl_simulate", {"top": "tb", "files": ["tb.v", "src/alu.v"]})
        report = _call(runtime, pid, "env_check", {"include_vivado": False, "check_project": False})

    assert not lint["ok"] and "未找到 Verilator，改用 Icarus 检查" in lint["notes"]
    assert any("未找到 iverilog" in item for item in lint["problems"])
    assert not sim["ok"] and sim["phase"] == "compile" and any("env_check" in item for item in sim["problems"])
    statuses = {item["key"]: item["status"] for item in report["tools"]}
    assert statuses["iverilog"] == "missing" and statuses["verilator"] == "missing"
    assert "icarus-missing" in {item["id"] for item in report["findings"]}


def test_env_check_reports_tools_project_and_redacted_workspace(workspace: Path) -> None:
    (workspace / "thinpad_top.srcs" / "sources_1" / "new").mkdir(parents=True)
    (workspace / "thinpad_top.srcs" / "sim_1" / "new").mkdir(parents=True)
    (workspace / "thinpad_top.xpr").write_text("<Project/>\n", encoding="utf-8")
    with _session(workspace) as (runtime, pid):
        report = _call(runtime, pid, "env_check", {"include_vivado": False})

    keys = [item["key"] for item in report["tools"]]
    assert keys[:3] == ["iverilog", "vvp", "verilator"] and "git" in keys and "vivado" not in keys
    assert keys.index("git") < keys.index("gtkwave")
    assert report["summary"].startswith("找到 ")
    assert report["project"]["kind"] == "thinpad_top"
    assert "project-layout" in {item["id"] for item in report["findings"]}
    home = str(Path.home())
    assert report["workspace"] and home not in report["workspace"]
    if HAS_ICARUS:
        icarus = next(item for item in report["tools"] if item["key"] == "iverilog")
        assert icarus["status"] == "found" and icarus["version"]
    git = next(item for item in report["tools"] if item["key"] == "git")
    if git["status"] == "found":
        assert git["detail"] == "已安装；当前目录不是 Git 仓库"
        assert "project-not-git" in {item["id"] for item in report["findings"]}
