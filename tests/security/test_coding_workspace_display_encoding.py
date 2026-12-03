from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from agent_libos import Runtime
from agent_libos.substrate import LocalResourceProviderSubstrate
from agent_libos.tools.coding_workspace import (
    DISPLAY_FALLBACK_ENCODING,
    BinaryFile,
    FileIsNotUTF8,
    edit_source,
    read_coding_source,
    read_source,
)

_LEGACY_TEXT = "// 错误：找不到文件\nassign led = 1'b0;\n"


@pytest.fixture
def work(tmp_path: Path):
    root = tmp_path / "src"
    root.mkdir()
    runtime = Runtime.open(":memory:", substrate=LocalResourceProviderSubstrate(root), module_manifests=())
    try:
        pid = runtime.process.spawn(image=runtime.config.runtime.coding_image_id, goal="Read legacy sources")
        runtime.filesystem.grant_workspace(pid, ["read", "write"], issued_by="host")
        yield root, runtime, pid
    finally:
        runtime.shutdown()


def test_gbk_source_is_refused_without_the_display_fallback(work) -> None:
    root, runtime, pid = work
    (root / "top.v").write_bytes(_LEGACY_TEXT.encode("gbk"))

    with pytest.raises(FileIsNotUTF8, match="file is not UTF-8 text"):
        read_source(runtime.filesystem, pid, "top.v", ".", 1_000)
    with pytest.raises(FileIsNotUTF8):
        read_coding_source(runtime, pid, "top.v", ".")


def test_gbk_source_is_displayed_with_a_decoded_as_marker(work) -> None:
    root, runtime, pid = work
    raw = _LEGACY_TEXT.encode("gbk")
    (root / "top.v").write_bytes(raw)

    direct = read_source(runtime.filesystem, pid, "top.v", ".", 1_000, display_fallback=True)
    governed = read_coding_source(runtime, pid, "top.v", ".", display_fallback=True)

    for source in (direct, governed):
        assert source.text == _LEGACY_TEXT
        assert source.encoding == DISPLAY_FALLBACK_ENCODING == "gb18030"
        assert source.decoded_as == "gb18030"
        assert source.sha256 == hashlib.sha256(raw).hexdigest()


def test_utf8_source_has_no_decoded_as_marker(work) -> None:
    root, runtime, pid = work
    (root / "top.v").write_bytes(_LEGACY_TEXT.encode("utf-8"))  # write_text would add \r on Windows

    source = read_coding_source(runtime, pid, "top.v", ".", display_fallback=True)

    assert source.text == _LEGACY_TEXT
    assert source.encoding == "utf-8"
    assert source.decoded_as is None


def test_editing_a_gbk_source_is_still_refused(work) -> None:
    root, runtime, pid = work
    raw = _LEGACY_TEXT.encode("gbk")
    target = root / "top.v"
    target.write_bytes(raw)
    displayed = read_coding_source(runtime, pid, "top.v", ".", display_fallback=True)

    with pytest.raises(FileIsNotUTF8):
        edit_source(runtime, pid, ".", "top.v", displayed.sha256, "1'b0", "1'b1")

    assert target.read_bytes() == raw


def test_display_fallback_does_not_admit_binary_or_undecodable_files(work) -> None:
    root, runtime, pid = work
    (root / "image.bin").write_bytes(b"\x89PNG\x00\x01")
    (root / "noise.txt").write_bytes(b"ok \xff\xfe\xff")

    with pytest.raises(BinaryFile):
        read_source(runtime.filesystem, pid, "image.bin", ".", 1_000, display_fallback=True)
    with pytest.raises(FileIsNotUTF8):
        read_source(runtime.filesystem, pid, "noise.txt", ".", 1_000, display_fallback=True)


def test_read_file_lines_tool_shows_gbk_source_and_edit_stays_refused(work) -> None:
    root, runtime, pid = work
    raw = _LEGACY_TEXT.encode("gbk")
    (root / "top.v").write_bytes(raw)

    read = runtime.tools.call(pid, "read_file_lines", {"path": "top.v", "start_line": 1, "count": 10})

    assert read.ok, read.error
    assert read.payload["decoded_as"] == "gb18030"
    assert read.payload["content_sha256"] == hashlib.sha256(raw).hexdigest()
    assert [row["text"] for row in read.payload["lines"]] == ["// 错误：找不到文件\n", "assign led = 1'b0;\n"]
    edit = runtime.tools.call(pid, "edit_text_file", {
        "path": "top.v", "expected_content_sha256": read.payload["content_sha256"],
        "old_text": "1'b0", "new_text": "1'b1",
    })
    assert not edit.ok
    assert (root / "top.v").read_bytes() == raw


def test_read_file_lines_tool_omits_decoded_as_for_utf8(work) -> None:
    root, runtime, pid = work
    (root / "top.v").write_text(_LEGACY_TEXT, encoding="utf-8")

    read = runtime.tools.call(pid, "read_file_lines", {"path": "top.v", "start_line": 1, "count": 10})

    assert read.ok, read.error
    assert read.payload["decoded_as"] is None
