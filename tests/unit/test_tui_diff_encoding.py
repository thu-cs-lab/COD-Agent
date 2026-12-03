"""Turn diffs read GB 18030 sources (common on Chinese Windows) and say so in the header."""
import pytest

from agent_libos.api.tui.ui_review import ReviewDocument
from agent_libos.api.tui.workspace import Snapshot, _File, turn_diff


def _diff(old: bytes | None, new: bytes | None, path: str = "src/adder.v") -> str:
    before = Snapshot(files={path: _File(None, old)} if old is not None else {}, patch_limit=65_536)
    after = Snapshot(files={path: _File(None, new)} if new is not None else {}, patch_limit=65_536)
    return turn_diff(before, after).text


def test_gb18030_source_diff_is_decoded_and_labeled() -> None:
    old = "// 加法器\nmodule adder;\nendmodule\n".encode("gb18030")
    new = "// 加法器（修正进位）\nmodule adder;\nendmodule\n".encode("gb18030")
    text = _diff(old, new)
    assert text.startswith("[modified, encoding gb18030] src/adder.v\n")
    assert "-// 加法器\n" in text and "+// 加法器（修正进位）\n" in text
    document = ReviewDocument.parse(text, workspace=False)
    assert [(item.group, item.path) for item in document.files] == [("Turn", "src/adder.v")]


@pytest.mark.parametrize(("old", "new", "header"), [
    ("// 中文注释\n".encode(), "// 中文注释，已修改\n".encode(), "[modified] src/adder.v"),
    (b"module a;\n", "// 中文\n".encode(), "[modified] src/adder.v"),
    (b"module a;\n", "// 中文\n".encode("gb18030"), "[modified, encoding gb18030] src/adder.v"),
    ("// 中文\n".encode(), "// 中文\n".encode("gb18030"), "[modified, encoding utf-8 -> gb18030] src/adder.v"),
    (None, "// 新文件\n".encode("gb18030"), "[added, encoding gb18030] src/adder.v"),
    ("// 旧文件\n".encode("gb18030"), None, "[deleted, encoding gb18030] src/adder.v"),
])
def test_headers_name_only_legacy_encodings(old, new, header) -> None:
    text = _diff(old, new)
    assert text.split("\n", 1)[0] == header
    assert [item.path for item in ReviewDocument.parse(text, workspace=False).files] == ["src/adder.v"]


@pytest.mark.parametrize("data", [
    b"\x7fELF\x01\x01\x01\x00\x00",
    b"text then \xff\xfe bytes no encoding accepts\n",
    "中文".encode("gb18030") + b"\x02\x03 control bytes\n",
])
def test_binary_or_undecodable_content_is_not_shown_as_text(data) -> None:
    text = _diff(b"old\n", data, path="build/sim.vvp")
    assert text == "[binary changed] build/sim.vvp\n"
    assert [item.path for item in ReviewDocument.parse(text, workspace=False).files] == ["build/sim.vvp"]
