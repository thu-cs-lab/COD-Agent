"""Shell approval previews show course tools and workspace paths; everything else stays redacted."""
import hashlib

import pytest

from agent_libos.semantic.preview import build_host_argument_projection


def _argv(argv: list[str], *, cwd: str = ".", root: str | None = "/work/lab") -> tuple[str, ...]:
    context = {"operation": "shell.run", "argv": argv, "cwd": cwd}
    if root is not None:
        context["workspace_root"] = root
    return build_host_argument_projection(action_id="shell.run", resource=f"shell:{argv[0]}",
                                          context=context).display_argv


@pytest.mark.parametrize(("executable", "shown"), [
    ("iverilog", "iverilog"), ("vvp", "vvp"), ("verilator", "verilator"), ("yosys", "yosys"),
    ("gtkwave", "gtkwave"), ("riscv64-unknown-elf-gcc", "riscv64-unknown-elf-gcc"),
    ("riscv64-elf-objdump", "riscv64-elf-objdump"), ("qemu-system-riscv32", "qemu-system-riscv32"),
    ("/usr/local/bin/verilator", "verilator"), ("C:\\iverilog\\bin\\iverilog.exe", "iverilog"),
    ("vvp.EXE", "vvp"), ("my-private-tool", "<redacted>"), ("IVERILOG", "<redacted>"),
])
def test_course_toolchain_executables_are_named(executable, shown) -> None:
    assert _argv([executable])[0] == shown


def test_workspace_relative_paths_are_shown_when_the_command_runs_in_the_workspace() -> None:
    argv = ["iverilog", "-g2012", "-o", ".cod-agent/work/build/sim.vvp", "src/top.sv", "tb/top_tb.sv",
            "./src/alu.v", "src/", "notes.txt", "--out=build/x.vvp", "12"]
    assert _argv(argv) == ("iverilog", "-g2012", "-o", ".cod-agent/work/build/sim.vvp", "src/top.sv",
                           "tb/top_tb.sv", "./src/alu.v", "src/", "notes.txt", "--out=build/x.vvp", "<number>")
    assert _argv(["make", "-C", "sim", "build/a.v"], cwd="sim") == ("make", "-C", "<redacted>", "build/a.v")


def test_absolute_paths_under_the_workspace_root_are_shown_relative_to_it() -> None:
    assert _argv(["make", "-C", "/work/lab/sim", "/work/lab", "--top=/work/lab/src/top.sv"]) == (
        "make", "-C", "<workspace>/sim", "<workspace>", "--top=<workspace>/src/top.sv")
    # The root is compared by path segments, not as a string prefix.
    assert _argv(["cat", "/work/lab2/secret.v", "/work/lab/../other/a.v"]) == ("cat", "<redacted>", "<redacted>")


@pytest.mark.parametrize("value", [
    "../secret/notes.txt", "src/../../etc/passwd", "/etc/passwd", "~/notes.txt", "~user/a.v", "customer123",
    "src/my file.v", "src/中文.v", "https://user:pw@example.org/repo.git", "src/sk-live-abcdefghijklmnop.v",
    "src/a\u202eb.v", "....../x.v", "src//a.v", "src\\a.v", "token=abcdefgh", "C:\\work\\lab\\a.v",
])
def test_other_arguments_stay_redacted(value) -> None:
    assert _argv(["cat", value]) == ("cat", "<redacted>")
    assert _argv(["cat", f"--input={value}"])[1] in {"--input=<redacted>", "<redacted>"}


def test_credentials_in_options_hide_the_whole_argument() -> None:
    assert _argv(["git", "push", "--token=abc123", "--password=hunter22"]) == ("git", "push", "<redacted>",
                                                                               "<redacted>")


@pytest.mark.parametrize(("cwd", "root"), [
    ("/home/other", "/work/lab"), ("../other", "/work/lab"), ("~/lab", "/work/lab"), ("C:\\lab", "/work/lab"),
    ("/work/lab/../x", "/work/lab"), ("/somewhere", None), ("sim/../..", "/work/lab"),
])
def test_relative_paths_are_hidden_when_the_folder_may_be_outside_the_workspace(cwd, root) -> None:
    assert _argv(["iverilog", "src/top.sv"], cwd=cwd, root=root) == ("iverilog", "<redacted>")


def test_without_a_workspace_root_only_paths_below_the_command_folder_are_shown() -> None:
    # "." is the shell provider's own folder; absolute paths cannot be placed without a root.
    assert _argv(["iverilog", "src/top.sv", "/work/lab/src/a.v"], cwd=".", root=None) == (
        "iverilog", "src/top.sv", "<redacted>")


def test_absolute_workspace_paths_stay_visible_from_any_folder() -> None:
    assert _argv(["iverilog", "/work/lab/src/top.sv"], cwd="/home/other") == ("iverilog", "<workspace>/src/top.sv")


def test_windows_workspace_paths() -> None:
    root = "C:\\Users\\stu\\lab"
    argv = ["iverilog.exe", "src\\a.sv", "C:\\Users\\stu\\lab\\src\\b.sv", "c:\\users\\stu\\lab\\tb\\c.sv",
            "D:\\other\\d.sv", "C:\\Users\\stu\\lab2\\e.sv", "src/f.sv"]
    assert _argv(argv, cwd=".", root=root) == ("iverilog", "src\\a.sv", "<workspace>/src/b.sv",
                                               "<workspace>/tb/c.sv", "<redacted>", "<redacted>", "src/f.sv")
    assert _argv(["iverilog", "src\\a.sv"], cwd="C:\\Users\\stu\\lab\\sim", root=root) == ("iverilog", "src\\a.sv")
    assert _argv(["iverilog", "src\\a.sv"], cwd="C:\\Users\\other", root=root) == ("iverilog", "<redacted>")


def test_display_changes_leave_the_argv_digest_and_bounds_intact() -> None:
    argv = ["iverilog", *(f"src/m{index}.v" for index in range(20))]
    projection = build_host_argument_projection(
        action_id="shell.run", resource="shell:iverilog",
        context={"operation": "shell.run", "argv": argv, "cwd": ".", "workspace_root": "/work/lab"},
    )
    assert projection.argv_sha256 == hashlib.sha256("\0".join(argv).encode("utf-8")).hexdigest()
    assert len(projection.display_argv) == 16 and projection.argv_truncated and projection.argv_count == 21
    assert projection.display_argv[1:3] == ("src/m0.v", "src/m1.v") and projection.safe_cwd == "."
