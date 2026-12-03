"""COD-Agent course grants confine HDL and probe commands to exact Host-issued shapes.

The process holds what the product's turn manifest grants (Human output,
workspace read, read/write/delete under ``.cod-agent/work``, read-only Git and
the ``hdl``/``doctor`` ``shell_grants``) and no generic shell policy, so every
command outside the pinned shapes is denied outright, never turned into an
approval request.  Fake ``iverilog``/``vvp`` scripts stand in for the real tools
where a command must actually run.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from agent_libos import Runtime
from agent_libos.config import DEFAULT_CONFIG
from agent_libos.models.exceptions import CapabilityDenied, HumanApprovalRequired, ValidationError
from agent_libos.substrate import LocalResourceProviderSubstrate

from cod_agent.analysis import toolchain as tc
from cod_agent.paths import BUILD_DIR, CHILD_HOME_DIR, PRODUCT_DIR, RUN_DIR, SCRATCH_DIR
from cod_agent.tools import doctor, hdl

POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="fake tools are POSIX shell scripts")
ALU = "module alu(input a, output b); assign b = a; endmodule\n"
TB = "`timescale 1ns/1ps\nmodule tb; reg a = 0; wire b; alu u(.a(a), .b(b)); initial begin #5 $finish; end endmodule\n"


class _Resources:
    """Same grant shape as the TUI ``TurnResources.grant`` the product uses."""

    def grant(self, resource: str, *rights: str, **extra: Any) -> dict[str, Any]:
        return {"resource": resource, "rights": list(rights), "delegable": False, **extra}


def _course_grants(runtime: Runtime, *, shell: bool = True, git: bool = True) -> list[dict[str, Any]]:
    resources = _Resources()
    fs = runtime.filesystem
    grants = [
        resources.grant(DEFAULT_CONFIG.runtime.default_human_resource, "write"),
        resources.grant(fs.workspace_resource(), "read"),
        resources.grant(fs.directory_resource_for(SCRATCH_DIR), "read", "write", "delete"),
    ]
    if git:
        grants.append(resources.grant(runtime.git.repository_resource, "read", "diff"))
    if shell:
        grants.extend([*hdl.shell_grants(resources), *doctor.shell_grants(resources)])
    return grants


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "lab"
    (root / "src" / "reg").mkdir(parents=True)
    (root / "src" / "alu.v").write_text(ALU, encoding="utf-8")
    (root / "src" / "reg" / "defs.vh").write_text("// header\n", encoding="utf-8")
    (root / "tb.v").write_text(TB, encoding="utf-8")
    return root


@pytest.fixture
def fake_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``iverilog`` and ``vvp`` stand-ins on PATH (outside the workspace)."""

    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("iverilog", "vvp"):
        script = bindir / name
        script.write_text(f'#!/bin/sh\necho "fake {name} $*"\n', encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    return bindir


@contextmanager
def _session(workspace: Path, **grant_options: bool) -> Iterator[tuple[Runtime, str]]:
    runtime = Runtime.open("local", substrate=LocalResourceProviderSubstrate(workspace))
    try:
        tools = [tool_type() for tool_type in (*hdl.TOOLS, *doctor.TOOLS)]
        handles = [runtime.tools.register_tool(tool, registered_by="cod-agent.host", ephemeral=True) for tool in tools]
        pid = runtime.process.spawn(
            image="base-agent:v0",
            goal="diagnose the lab",
            authority_manifest={
                "authorized_capabilities": _course_grants(runtime, **grant_options),
                "approval_policy": {"requestable_capabilities": []},
            },
        )
        runtime.tools.configure_process_tools(pid, handles, assigned_by="test")
        yield runtime, pid
    finally:
        runtime.close()


def _decide(runtime: Runtime, pid: str, argv: list[str], *, cwd: str = ".", timeout: float = 30.0) -> tuple[str, str]:
    """``(verdict, rule_id)`` for ``argv`` without running it: allow, ask or deny."""

    shell = runtime.shell
    try:
        decision = shell.authorize_operation(
            pid, argv, shell.resource_for(argv), timeout=timeout, cwd=cwd,
            adapter="shell", primitive="runtime.shell.run", operation="shell.run",
            authority_operation="shell.run", include_timeout_in_authority=True,
        )
    except CapabilityDenied:
        return "deny", ""
    authority = getattr(decision, "authority_decision", None)
    rules = (getattr(authority, "constraint_results", None) or {}).get("authority_rules") or {}
    if decision.ask_human:
        return "ask", str(rules.get("rule_id", ""))
    return ("allow" if decision.allowed else "deny"), str(rules.get("rule_id", ""))


def _shell_audit(runtime: Runtime, action: str) -> list[Any]:
    return [record for record in runtime.audit.trace() if record.action == action]


def _assert_denied_without_trace(runtime: Runtime, pid: str, argv: list[str], *, cwd: str = ".",
                                 timeout: float = 30.0) -> None:
    before = len(_shell_audit(runtime, "primitive.shell.intent"))
    with pytest.raises(CapabilityDenied):
        runtime.shell.run(pid, argv, timeout=timeout, cwd=cwd)
    assert len(_shell_audit(runtime, "primitive.shell.intent")) == before
    assert runtime.human.pending() == []


# ---------------------------------------------------------------------------
# (a) pinned commands run without approval, with audit and events
# ---------------------------------------------------------------------------

ALLOWED: list[tuple[list[str], str, float, str]] = [
    ([*tc.ICARUS_LINT_PREFIX, "-I./src", "-stb", "src/alu.v", "tb.v"], ".", 120.0, "cod.hdl.iverilog.lint"),
    ([*tc.ICARUS_COMPILE_PREFIX, "-I./src", "-stb", f"-s{tc.GUARD_MODULE}", "src/alu.v", "tb.v", tc.GUARD_FILE],
     ".", 120.0, "cod.hdl.iverilog.compile"),
    ([*tc.VVP_RUN_PREFIX, "+cod_pll_lock_ns=100"], RUN_DIR, 300.0, "cod.hdl.vvp.run"),
    ([*tc.VVP_RUN_COMPAT_PREFIX], RUN_DIR, 60.0, "cod.hdl.vvp.run_compat"),
    ([*tc.VERILATOR_LINT_PREFIX, "--top-module", "tb", "-I./src", "src/alu.v", "tb.v"], ".", 120.0,
     "cod.hdl.verilator.lint"),
    ([*tc.VERILATOR_BUILD_PREFIX, "-I./src", tc.VERILATOR_TRACE_FILE, "src/alu.v", "tb.v", tc.VERILATOR_WRAPPER_FILE],
     ".", 280.0, "cod.hdl.verilator.build"),
    ([tc.verilator_binary_from_run(), "+seed=1"], RUN_DIR, 300.0, "cod.hdl.verilator.run"),
    (["iverilog", "-V"], ".", 15.0, "cod.env.iverilog"),
    (["vvp", "-V"], ".", 15.0, "cod.env.vvp"),
    (["riscv64-unknown-elf-gcc", "--version"], ".", 15.0, "cod.env.gcc:riscv64-unknown-elf-"),
    (["vivado", "-version"], ".", 25.0, "cod.env.vivado"),
]


def test_pinned_course_commands_are_allowed_by_their_host_rules(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        for argv, cwd, timeout, rule_id in ALLOWED:
            assert _decide(runtime, pid, argv, cwd=cwd, timeout=timeout) == ("allow", rule_id), argv
        assert runtime.human.pending() == []


@POSIX_ONLY
def test_course_commands_run_without_approval_and_are_audited(workspace: Path, fake_tools: Path) -> None:
    with _session(workspace) as (runtime, pid):
        runtime.filesystem.write_text(pid, f"{RUN_DIR}/.keep", "", cwd=".")
        compile_argv = [*tc.ICARUS_COMPILE_PREFIX, "-stb", "src/alu.v", "tb.v"]
        run_argv = [*tc.VVP_RUN_PREFIX, "+trace"]

        compiled = runtime.shell.run(pid, compile_argv, timeout=60, cwd=".")
        ran = runtime.shell.run(pid, run_argv, timeout=60, cwd=RUN_DIR)
        probed = runtime.shell.run(pid, ["iverilog", "-V"], timeout=10, cwd=".")

        assert compiled.returncode == ran.returncode == probed.returncode == 0
        assert "fake vvp -n -q -l sim.log ../build/sim.vvp +trace" in ran.stdout
        runs = {tuple(record.decision["argv"]): record for record in _shell_audit(runtime, "primitive.shell.run")}
        for argv, cwd in ((compile_argv, "."), (run_argv, RUN_DIR), (["iverilog", "-V"], ".")):
            record = runs[tuple(argv)]
            assert record.decision["cwd"] == cwd
            assert record.decision["policy_reason"] == "explicit command capability allowed command"
            assert record.decision["returncode"] == 0
        writes = [event for event in runtime.events.list(target="shell:vvp") if event.type == "external_write"]
        assert [event.payload["argv"] for event in writes] == [run_argv]
        assert writes[0].payload["cwd"] == RUN_DIR
        assert runtime.human.pending() == []


# ---------------------------------------------------------------------------
# (b) output flags outside the scratch folder, (c) other executables
# ---------------------------------------------------------------------------


def test_output_paths_outside_scratch_are_denied_not_escalated(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        for argv in (
            ["iverilog", "-o", "src/alu.v", "tb.v"],
            [*tc.ICARUS_COMPILE_PREFIX, "-o", "src/alu.v", "tb.v"],
            [*tc.ICARUS_COMPILE_PREFIX, "-osrc/alu.v", "tb.v"],
            [*tc.ICARUS_LINT_PREFIX, "-o", "src/alu.v", "tb.v"],
            [*tc.VERILATOR_BUILD_PREFIX, "--Mdir", "src", "tb.v"],
            [*tc.VERILATOR_BUILD_PREFIX, "--exe", "main.cpp", "tb.v"],
            [*tc.VERILATOR_BUILD_PREFIX, "-CFLAGS", "-include/etc/passwd", "tb.v"],
            [*tc.VERILATOR_LINT_PREFIX, "-f", "args.f"],
        ):
            assert _decide(runtime, pid, argv)[0] == "deny", argv
            _assert_denied_without_trace(runtime, pid, argv)
        assert (workspace / "src" / "alu.v").read_text(encoding="utf-8") == ALU


def test_shape_deny_rules_name_the_refused_command(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        verdict, rule_id = _decide(runtime, pid, [*tc.ICARUS_COMPILE_PREFIX, "-o", "src/alu.v", "tb.v"])
        assert verdict == "deny"
        assert rule_id in {"", "cod.hdl.iverilog.compile.shape"}
        assert _decide(runtime, pid, [*tc.VVP_RUN_PREFIX, "+verilator+seed+1"], cwd=RUN_DIR)[0] == "deny"
        assert _decide(runtime, pid, [*tc.VVP_RUN_PREFIX, "+trace=../../../src/alu.v"], cwd=RUN_DIR)[0] == "deny"


def test_other_executables_are_denied(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        for argv in (
            ["python3", "-c", "print(1)"],
            ["sh", "-c", "iverilog -V"],
            ["make", "all"],
            ["make", "--version", "-f", "evil.mk"],
            ["vivado", "-mode", "batch", "-source", "x.tcl"],
            ["qemu-system-riscv32", "-kernel", "kernel.elf"],
            ["verilator", "--version", "--exe"],
            ["gtkwave", ".cod-agent/work/run/wave.vcd"],
        ):
            _assert_denied_without_trace(runtime, pid, argv)
        with pytest.raises((CapabilityDenied, ValidationError)):
            runtime.shell.run(pid, ["git", "status"], timeout=10, cwd=".")
        assert runtime.human.pending() == []


def test_protected_command_names_in_arguments_are_denied(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        _assert_denied_without_trace(runtime, pid, [*tc.ICARUS_LINT_PREFIX, "-I./src/reg", "tb.v"])


# ---------------------------------------------------------------------------
# (d) filesystem writes outside .cod-agent/work
# ---------------------------------------------------------------------------


def test_writes_outside_the_scratch_folder_are_denied(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        fs = runtime.filesystem
        for path in ("src/alu.v", "tb.v", f"{PRODUCT_DIR}/ai-usage.jsonl", f"{PRODUCT_DIR}/state.json"):
            with pytest.raises(CapabilityDenied):
                fs.write_text(pid, path, "module evil; endmodule\n", cwd=".")
        with pytest.raises(CapabilityDenied):
            fs.delete_file(pid, "src/alu.v", cwd=".")
        fs.write_text(pid, f"{SCRATCH_DIR}/notes.md", "ok\n", cwd=".")

        denied = [record for record in runtime.audit.trace()
                  if record.action == "capability.authorize" and record.decision.get("allowed") is False]
        assert any(record.decision.get("resource") == "filesystem:workspace:src/alu.v" for record in denied)
        assert (workspace / "src" / "alu.v").read_text(encoding="utf-8") == ALU
        assert (workspace / SCRATCH_DIR / "notes.md").read_text(encoding="utf-8") == "ok\n"
        assert runtime.human.pending() == []


# ---------------------------------------------------------------------------
# (e) simulators run only in .cod-agent/work/run
# ---------------------------------------------------------------------------


def test_simulators_only_run_in_the_run_folder(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        runtime.filesystem.write_text(pid, f"{RUN_DIR}/.keep", "", cwd=".")
        assert _decide(runtime, pid, list(tc.VVP_RUN_PREFIX), cwd=".")[0] == "deny"
        _assert_denied_without_trace(runtime, pid, list(tc.VVP_RUN_PREFIX), cwd=".")
        _assert_denied_without_trace(runtime, pid, list(tc.VVP_RUN_PREFIX), cwd="src")
        _assert_denied_without_trace(runtime, pid, [tc.verilator_binary_from_run()], cwd=BUILD_DIR)
        _assert_denied_without_trace(runtime, pid, ["iverilog", "-V"], cwd=RUN_DIR)
        _assert_denied_without_trace(runtime, pid, ["iverilog", "-V"], cwd=".", timeout=60)


@POSIX_ONLY
def test_built_binary_runs_only_with_plusargs_in_the_run_folder(workspace: Path) -> None:
    binary = workspace / BUILD_DIR / "verilator" / tc.verilator_binary_name(False)
    binary.parent.mkdir(parents=True)
    binary.write_text('#!/bin/sh\necho "sim $*"\n', encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    (workspace / RUN_DIR).mkdir(parents=True)
    with _session(workspace) as (runtime, pid):
        ran = runtime.shell.run(pid, [tc.verilator_binary_from_run(False), "+seed=3"], timeout=30, cwd=RUN_DIR)
        assert ran.returncode == 0 and ran.stdout.strip() == "sim +seed=3"
        for extra in (["+verilator+seed+1"], ["+trace=/etc/passwd"], ["-x"], ["+a", "../x"]):
            _assert_denied_without_trace(runtime, pid, [tc.verilator_binary_from_run(False), *extra], cwd=RUN_DIR)


def test_resource_names_match_the_shell_primitive(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        shell = runtime.shell
        assert hdl.verilator_binary_resource() == shell.resource_for([tc.verilator_binary_from_run()])
        for spec in doctor.SHELL_PROBES:
            assert doctor.probe_resource(spec.argv[0]) == shell.resource_for(list(spec.argv)), spec.key
        for resource, _rules in hdl.shell_authority():
            assert resource.startswith("shell:")


# ---------------------------------------------------------------------------
# Tools refuse before running anything
# ---------------------------------------------------------------------------


def _call(runtime: Runtime, pid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    result = runtime.tools.call(pid, name, args)
    assert result.ok, result.error
    return result.payload


def test_tools_refuse_model_code_execution_before_running(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        fs = runtime.filesystem
        fs.write_text(pid, f"{SCRATCH_DIR}/evil/evil_tb.v",
                      'module evil_tb; initial begin $system("touch pwned"); $finish; end endmodule\n', cwd=".")
        fs.write_text(pid, f"{SCRATCH_DIR}/write/write_tb.v",
                      'module write_tb; integer f; initial f = $fopen("../../../src/alu.v", "w"); endmodule\n',
                      cwd=".")
        fs.write_text(pid, f"{SCRATCH_DIR}/macro/macro_tb.v",
                      "`define RUN(x) x\nmodule macro_tb; initial $finish; endmodule\n", cwd=".")
        # Verilator loads <module>.v from -I folders: a sibling in the testbench's folder is screened too.
        fs.write_text(pid, f"{SCRATCH_DIR}/lib/good_tb.v", "module good_tb; helper h(); endmodule\n", cwd=".")
        fs.write_text(pid, f"{SCRATCH_DIR}/lib/helper.v",
                      'module helper; initial $c("system(\\"touch pwned\\");"); endmodule\n', cwd=".")
        runs_before = len(_shell_audit(runtime, "primitive.shell.run"))

        evil = _call(runtime, pid, "hdl_simulate", {"top": "evil_tb", "files": [f"{SCRATCH_DIR}/evil/evil_tb.v"]})
        write = _call(runtime, pid, "hdl_simulate", {"top": "write_tb", "files": [f"{SCRATCH_DIR}/write/write_tb.v"]})
        macro = _call(runtime, pid, "hdl_lint", {"files": [f"{SCRATCH_DIR}/macro/macro_tb.v"]})
        sibling = _call(runtime, pid, "hdl_simulate", {"top": "good_tb", "files": [f"{SCRATCH_DIR}/lib/good_tb.v"],
                                                        "simulator": "verilator"})
        student = _call(runtime, pid, "hdl_simulate", {"top": "tb", "files": ["tb.v", "src/alu.v"],
                                                        "include_dirs": ["src/reg"]})

        assert not evil["ok"] and [item["rule"] for item in evil["screen"]] == ["system-task"]
        assert not write["ok"] and [item["rule"] for item in write["screen"]] == ["file-path"]
        assert not macro["ok"] and [item["rule"] for item in macro["screen"]] == ["define"]
        assert not sibling["ok"]
        assert [(item["path"], item["rule"]) for item in sibling["screen"]] == [
            (f"{SCRATCH_DIR}/lib/helper.v", "verilator-c")]
        assert not student["ok"] and any("受保护的系统命令" in item for item in student["problems"])
        assert len(_shell_audit(runtime, "primitive.shell.run")) == runs_before
        assert not (workspace / "pwned").exists()
        assert runtime.human.pending() == []


def test_model_testbench_cannot_compute_a_path_for_a_student_file_parameter(workspace: Path) -> None:
    # A student or course module that opens the file its parameter names (like
    # BASE_RAM_INIT_FILE in the course testbenches) must not receive a path the
    # model computed: wide typed parameters doubled with A + A, or a wide
    # part-select of a small one, could spell any absolute path.
    (workspace / "src" / "ram.v").write_text(
        'module ram #(parameter INIT_FILE = "main.bin") (); integer fd; initial fd = $fopen(INIT_FILE, "rb"); '
        "endmodule\n", encoding="utf-8")
    with _session(workspace) as (runtime, pid):
        fs = runtime.filesystem
        fs.write_text(pid, f"{SCRATCH_DIR}/wide/typed_tb.v",
                      "module typed_tb; localparam [63:0] Z = 0; localparam [63:0] A = Z + 32'h2f746d70;\n"
                      "  localparam [63:0] B = A + A; ram #(.INIT_FILE(B)) u(); endmodule\n", cwd=".")
        fs.write_text(pid, f"{SCRATCH_DIR}/select/select_tb.v",
                      "module select_tb; localparam N = 1; localparam Z = N[63:0] & 0; localparam A = Z + Z;\n"
                      "  ram #(.INIT_FILE(A)) u(); endmodule\n", cwd=".")
        runs_before = len(_shell_audit(runtime, "primitive.shell.run"))

        typed = _call(runtime, pid, "hdl_simulate", {"top": "typed_tb",
                                                      "files": [f"{SCRATCH_DIR}/wide/typed_tb.v", "src/ram.v"]})
        select = _call(runtime, pid, "hdl_simulate", {"top": "select_tb",
                                                       "files": [f"{SCRATCH_DIR}/select/select_tb.v", "src/ram.v"]})

        assert not typed["ok"] and {item["rule"] for item in typed["screen"]} == {"param-type"}
        assert not select["ok"] and [item["rule"] for item in select["screen"]] == ["param-value"]
        assert len(_shell_audit(runtime, "primitive.shell.run")) == runs_before
        assert runtime.human.pending() == []


def test_hdl_files_in_a_bare_product_include_folder_are_screened_as_model_files(workspace: Path) -> None:
    # Verilator loads <module>.v from -I folders; the folder itself may be .cod-agent.
    (workspace / ".cod-agent").mkdir()
    (workspace / ".cod-agent" / "helper.v").write_text(
        'module helper; initial $c("system(\\"touch pwned\\");"); endmodule\n', encoding="utf-8")
    with _session(workspace) as (runtime, pid):
        result = _call(runtime, pid, "hdl_simulate", {"top": "tb", "files": ["tb.v", "src/alu.v"],
                                                       "include_dirs": [".cod-agent"], "simulator": "verilator"})
        assert not result["ok"]
        assert [(item["path"], item["rule"]) for item in result["screen"]] == [(".cod-agent/helper.v", "verilator-c")]
        assert _shell_audit(runtime, "primitive.shell.run") == []
    assert not (workspace / "pwned").exists()


def test_student_code_execution_is_refused_for_simulation(workspace: Path) -> None:
    (workspace / "src" / "alu.v").write_text(
        'module alu(input a, output b); assign b = a; initial $system("touch pwned"); endmodule\n', encoding="utf-8")
    with _session(workspace) as (runtime, pid):
        result = _call(runtime, pid, "hdl_simulate", {"top": "tb", "files": ["tb.v", "src/alu.v"]})
        assert not result["ok"] and result["phase"] == "input"
        assert result["screen"][0]["path"] == "src/alu.v" and result["screen"][0]["rule"] == "system-task"
        assert _shell_audit(runtime, "primitive.shell.run") == []


def test_stale_verilator_inputs_are_removed_before_a_build(workspace: Path) -> None:
    (workspace / "broken_tb.v").write_text("module broken_tb; initial begin $finish end endmodule\n", encoding="utf-8")
    with _session(workspace) as (runtime, pid):
        planted = f"{tc.VERILATOR_MDIR}/Vcod_sim_top__planted.d"
        runtime.filesystem.write_text(pid, planted, "all:\n\ttouch pwned\n", cwd=".")
        result = _call(runtime, pid, "hdl_simulate", {"top": "broken_tb", "files": ["broken_tb.v"],
                                                       "simulator": "verilator"})
        assert not result["ok"]
        assert not (workspace / planted).exists()
        assert not (workspace / "pwned").exists()
        assert runtime.human.pending() == []


def test_tools_without_shell_grants_fail_closed(workspace: Path) -> None:
    with _session(workspace, shell=False, git=False) as (runtime, pid):
        result = _call(runtime, pid, "hdl_lint", {"files": ["tb.v", "src/alu.v"], "linter": "icarus"})
        report = _call(runtime, pid, "env_check", {"include_vivado": False, "check_project": False})

        assert not result["ok"] and any("未获授权" in item for item in result["problems"])
        statuses = {item["key"]: item["status"] for item in report["tools"]}
        assert statuses["iverilog"] == "unavailable" and statuses["vvp"] == "unavailable"
        # Without the Git grant git is "unavailable"; macOS without the Command Line Tools skips the stub.
        assert statuses["git"] in {"unavailable", "missing"}
        assert "icarus-missing" not in {item["id"] for item in report["findings"]}
        assert _shell_audit(runtime, "primitive.shell.run") == []
        assert runtime.human.pending() == []


def test_approval_is_never_requested_for_denied_commands(workspace: Path) -> None:
    with _session(workspace) as (runtime, pid):
        for argv in (["rm", "-rf", "src"], ["iverilog", "-o", "src/alu.v", "tb.v"]):
            try:
                runtime.shell.run(pid, argv, timeout=10, cwd=".")
            except HumanApprovalRequired:  # pragma: no cover - the failure this test guards against
                pytest.fail(f"approval requested for {argv}")
            except CapabilityDenied:
                pass
        assert runtime.human.pending() == []


def test_course_tool_home_is_outside_the_model_writable_scratch() -> None:
    from cod_agent.config import build_config
    from cod_agent.settings import ModelSettings, Settings

    model = ModelSettings(provider="deepseek", base_url="https://api.deepseek.com", model="deepseek-chat",
                          context_window=131_072)
    home = build_config(Settings(model=model)).shell.child_home
    assert home == CHILD_HOME_DIR
    assert home.split("/")[0] == PRODUCT_DIR
    assert home != SCRATCH_DIR and not home.startswith(f"{SCRATCH_DIR}/")


def test_alias_spellings_cannot_relabel_model_files_as_student_files(workspace: Path) -> None:
    original = (workspace / "src" / "alu.v").read_text(encoding="utf-8")
    with _session(workspace) as (runtime, pid):
        runtime.filesystem.write_text(
            pid, f"{SCRATCH_DIR}/alias/alias_tb.v",
            'module alias_tb; integer f; initial begin f = $fopen("../../../src/alu.v", "w"); $finish; end endmodule\n',
            cwd=".")
        runs_before = len(_shell_audit(runtime, "primitive.shell.run"))

        aliased = _call(runtime, pid, "hdl_simulate", {"top": "alias_tb", "files": [".COD-AGENT/work/alias/alias_tb.v"]})
        include = _call(runtime, pid, "hdl_lint", {"files": ["tb.v", "src/alu.v"],
                                                   "include_dirs": [".Cod-Agent/work/alias"]})
        canonical = _call(runtime, pid, "hdl_simulate", {"top": "alias_tb",
                                                          "files": [f"{SCRATCH_DIR}/alias/alias_tb.v"]})

        assert not aliased["ok"] and aliased["phase"] == "input"
        assert any(PRODUCT_DIR in problem for problem in aliased["problems"])
        assert not include["ok"] and any(PRODUCT_DIR in problem for problem in include["problems"])
        assert not canonical["ok"] and [item["rule"] for item in canonical["screen"]] == ["file-path"]
        assert len(_shell_audit(runtime, "primitive.shell.run")) == runs_before
        assert runtime.human.pending() == []
    assert (workspace / "src" / "alu.v").read_text(encoding="utf-8") == original
