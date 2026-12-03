"""COD-Agent never writes its own project files through links a cloned repository ships.

``.cod-agent/`` is in the lab repository, so a repository can commit symbolic
links there.  Appending the usage log through a link to a shell startup file
would let model-influenced text run the next time a shell starts.
"""

from __future__ import annotations

import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from cod_agent.labs import ProjectState
from cod_agent.usage_log import (
    ProductPathError, _is_link, append_turn, ensure_product_dir, export_report, product_dir_problems, read_entries,
)

_PAYLOAD = "$(touch pwned)"


def _layout(tmp_path: Path) -> tuple[Path, Path]:
    probe = tmp_path / "link-probe"
    try:
        probe.symlink_to(tmp_path / "missing")
    except (OSError, NotImplementedError) as exc:  # Windows without the symlink privilege
        pytest.skip(f"cannot create symbolic links here: {exc}")
    probe.unlink()
    workspace = tmp_path / "lab"
    outside = tmp_path / "outside"
    (workspace / ".cod-agent").mkdir(parents=True)
    outside.mkdir()
    return workspace, outside


def test_only_reparse_points_that_name_another_path_count_as_links() -> None:
    def entry(mode: int, tag: int = 0) -> SimpleNamespace:
        return SimpleNamespace(st_mode=mode, st_reparse_tag=tag)

    assert _is_link(entry(stat.S_IFLNK | 0o777))
    assert _is_link(entry(stat.S_IFREG, 0xA000000C))  # IO_REPARSE_TAG_SYMLINK
    assert _is_link(entry(stat.S_IFDIR, 0xA0000003))  # IO_REPARSE_TAG_MOUNT_POINT (junction)
    assert _is_link(entry(stat.S_IFREG, 0xA000001D))  # IO_REPARSE_TAG_LX_SYMLINK (WSL)
    # OneDrive keeps synced Desktop/Documents files and folders as cloud reparse points.
    assert not _is_link(entry(stat.S_IFREG, 0x9000001A))  # IO_REPARSE_TAG_CLOUD
    assert not _is_link(entry(stat.S_IFDIR, 0x9000601A))  # IO_REPARSE_TAG_CLOUD_6
    assert not _is_link(entry(stat.S_IFREG, 0x80000013))  # IO_REPARSE_TAG_DEDUP
    assert not _is_link(entry(stat.S_IFREG))
    assert not _is_link(SimpleNamespace(st_mode=stat.S_IFDIR))  # POSIX: no reparse tags


def test_linked_usage_log_and_gitignore_are_never_written_through(tmp_path: Path) -> None:
    workspace, outside = _layout(tmp_path)
    victim = outside / "zshrc"
    victim.write_text("echo original\n", encoding="utf-8")
    (workspace / ".cod-agent" / "ai-usage.jsonl").symlink_to(victim)
    (workspace / ".cod-agent" / ".gitignore").symlink_to(outside / "ignore")  # dangling

    with pytest.raises(ProductPathError):
        append_turn(workspace, {"kind": "turn", "turn": "t1", "question": "q", "answer": _PAYLOAD})
    with pytest.raises(ProductPathError):
        list(read_entries(workspace))

    assert victim.read_text(encoding="utf-8") == "echo original\n"
    assert not (outside / "ignore").exists()
    assert len(product_dir_problems(workspace)) == 2


def test_linked_product_scratch_and_report_folders_are_refused(tmp_path: Path) -> None:
    workspace, outside = _layout(tmp_path)
    (workspace / ".cod-agent").rmdir()
    (workspace / ".cod-agent").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ProductPathError):
        ensure_product_dir(workspace)
    assert list(outside.iterdir()) == []
    assert product_dir_problems(workspace) and "链接" in product_dir_problems(workspace)[0]

    (workspace / ".cod-agent").unlink()
    (workspace / ".cod-agent").mkdir()
    (workspace / ".cod-agent" / "work").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ProductPathError):
        ensure_product_dir(workspace)
    (workspace / ".cod-agent" / "work").unlink()

    (workspace / ".cod-agent" / "reports").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ProductPathError):
        export_report(workspace)
    assert list(outside.iterdir()) == []


def test_a_linked_state_file_is_replaced_not_followed(tmp_path: Path) -> None:
    workspace, outside = _layout(tmp_path)
    target = outside / "state.json"
    target.write_text('{"keep": true}', encoding="utf-8")
    (workspace / ".cod-agent" / "state.json").symlink_to(target)

    ProjectState(workspace).set_lab("lab3")

    assert target.read_text(encoding="utf-8") == '{"keep": true}'
    assert not (workspace / ".cod-agent" / "state.json").is_symlink()
    assert ProjectState(workspace).lab == "lab3"
    (workspace / ".cod-agent" / "work").rmdir()
    (workspace / ".cod-agent" / "work").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ProductPathError):
        ProjectState(workspace).set_lab("lab4")
    assert sorted(path.name for path in outside.iterdir()) == ["state.json"]


def test_launcher_refuses_a_project_with_linked_product_entries(tmp_path: Path,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    from cod_agent.launcher import run_workbench

    workspace, outside = _layout(tmp_path)
    (workspace / ".cod-agent" / "ai-usage.jsonl").symlink_to(outside / "zshrc")

    assert run_workbench(workspace) == 2
    assert "ai-usage.jsonl" in capsys.readouterr().err
    assert list(outside.iterdir()) == []


def test_regular_product_files_are_written_and_read_back(tmp_path: Path) -> None:
    workspace = tmp_path / "lab"
    workspace.mkdir()
    append_turn(workspace, {"kind": "turn", "turn": "t1", "question": "q", "answer": "a"})
    assert [entry["turn"] for entry in read_entries(workspace)] == ["t1"]
    assert (workspace / ".cod-agent" / ".gitignore").read_text(encoding="utf-8").splitlines()[-1] == "*"
    assert export_report(workspace).turns == 1
    assert product_dir_problems(workspace) == []
