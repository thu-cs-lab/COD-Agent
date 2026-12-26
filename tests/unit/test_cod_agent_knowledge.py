"""COD-Agent knowledge cards: the validator, the generated index and agreement
with the docs loader (offline and deterministic)."""

from __future__ import annotations

import codecs
import io
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from cod_agent import docs_index, knowledge, labs, paths
from cod_agent.docs_index import KnowledgeBase
from cod_agent.knowledge import (
    DOCS_URL_PREFIX,
    INDEX_FILE,
    KNOWLEDGE_DIR,
    LAB_IDS,
    REQUIRED_SYMPTOM_IDS,
    SIZE_LIMITS,
    SYMPTOM_COUNT_RANGE,
    build_index,
    docs_url_paths,
    load_cards,
    main,
    render_index,
    validate,
)

INDEX_KEYS = {"id", "title", "kind", "labs", "keywords", "verified", "path", "related"}
TARGET = "symptoms/signed-shift.md"  # a symptom card with room for the small additions below
GUIDE = "labs/lab3.md"
PROMPT = KNOWLEDGE_DIR.parent / "prompts" / "tutor_system.md"
TA_GUIDE = KNOWLEDGE_DIR.parents[1] / "docs" / "cod-agent" / "ta-guide.md"


def _file(root: Path, relative: str) -> Path:
    return root.joinpath(*relative.split("/"))


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def _write(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


def _index_ids(root: Path) -> list[str]:
    return [entry["id"] for entry in json.loads(_read(root / INDEX_FILE))]


def _section(markdown: str, heading: str) -> str:
    """The text under a level-2 heading, up to the next level-2 heading."""

    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", markdown, flags=re.MULTILINE | re.DOTALL)
    assert match is not None, heading
    return match.group(1)


@pytest.fixture
def knowledge_copy(tmp_path: Path) -> Path:
    root = tmp_path / "knowledge"
    shutil.copytree(KNOWLEDGE_DIR, root, ignore=shutil.ignore_patterns("__pycache__", "*.py", "*.pyc"))
    assert validate(root) == []
    return root


# -- the packaged cards -------------------------------------------------------------------


def test_packaged_cards_pass_the_validator() -> None:
    assert validate() == []


def test_committed_index_is_generated_from_the_cards() -> None:
    cards, errors = load_cards()
    committed = _read(KNOWLEDGE_DIR / INDEX_FILE)

    assert errors == []
    assert committed == render_index(build_index(cards))
    entries = json.loads(committed)
    assert [entry["id"] for entry in entries[: 1 + len(LAB_IDS)]] == ["policy", *LAB_IDS]
    symptom_ids = [entry["id"] for entry in entries if entry["kind"] == "symptom"]
    assert symptom_ids == sorted(symptom_ids)
    for entry in entries:
        assert set(entry) == INDEX_KEYS
        assert isinstance(entry["verified"], bool)
        assert _file(KNOWLEDGE_DIR, entry["path"]).is_file()


def test_every_lab_has_a_guide_and_the_required_symptom_cards_exist() -> None:
    cards, _ = load_cards()
    kinds = {card.id: card.kind for card in cards}
    symptoms = {card_id for card_id, kind in kinds.items() if kind == "symptom"}
    low, high = SYMPTOM_COUNT_RANGE

    assert kinds["policy"] == "policy"
    assert [lab for lab in LAB_IDS if kinds.get(lab) != "lab"] == []
    assert low <= len(symptoms) <= high
    assert sorted(set(REQUIRED_SYMPTOM_IDS) - symptoms) == []
    assert [card.path for card in cards if card.size > SIZE_LIMITS[card.kind]] == []


def test_lab_ids_mirror_the_product_lab_list() -> None:
    assert LAB_IDS == labs.LAB_IDS == docs_index.LAB_IDS


def test_lab3_diagnostics_distinguish_legacy_sampling_and_four_state_checks() -> None:
    cards = {card.id: card.body for card in load_cards()[0]}
    for name in ("lab3", "lab3-tb-false-pass", "sram-byte-word-address"):
        for term in ("817ccb0", "a6fe4ac", "ST_ERROR", "读 ACK", "test_error_addr"):
            assert term in cards[name], (name, term)
    for name in ("lab3", "lab3-tb-false-pass", "sram-tristate-xz"):
        for term in ("四态", "X/Z", "失配", "未选中字节"):
            assert term in cards[name], (name, term)


def test_2026_lab_guides_cover_interrupt_requirements_and_board_image_options() -> None:
    cards, _ = load_cards()
    guides = {card.id: card.body for card in cards if card.kind == "lab"}
    for name in ("CSRRW", "CSRRS", "CSRRC", "CSRRWI", "CSRRSI", "CSRRCI", "MIE", "MPIE", "MPP", "mtval"):
        assert re.search(rf"\b{name}\b", guides["ex2"]), name
    assert "mstatus.MIE=1" in guides["ex2"]
    assert "make EN_UART16550=n" in guides["lab6"] and "EN_FENCEI=y" in guides["lab6"]
    for flag in ("EN_UART16550=n", "EN_INT=y", "EN_PAGING=y", "EN_MTEST=y"):
        assert flag in guides["ex2"]


def test_lab_guides_distinguish_instruction_requirements_by_milestone() -> None:
    cards, _ = load_cards()
    goals = {card.id: _section(card.body, "目标与交付物") for card in cards if card.kind == "lab"}
    for lab_id in ("lab1", "lab5", "lab6"):
        for term in ("8 条指令", "实验 1", "实验 6", "额外", "验收"):
            assert term in goals[lab_id], (lab_id, term)
    for term in ("19 条", "3 条 RISC-V B", "0.92"):
        assert term in goals["lab6"], term


def test_npu_guide_distinguishes_report_scope_and_timer_frequencies() -> None:
    cards, _ = load_cards()
    goals = _section(next(card.body for card in cards if card.id == "ex2"), "目标与交付物")
    for term in (
        "选一个方向", "5 组不同规模", "图表可选", "汇总后最佳的一组",
        "连续运行 5 次", "前 2 次预热", "后 3 次总运算量除以总耗时",
        "`mtime` 用 10 MHz", "`rdcycle` 用 CPU 时钟频率",
    ):
        assert term in goals, term


def test_explain_log_patterns_link_to_existing_cards() -> None:
    from cod_agent.analysis import logpatterns

    cards, _ = load_cards()
    ids = {card.id for card in cards}
    linked = {card_id for pattern in logpatterns.PATTERNS for card_id in pattern.related_cards}

    assert sorted(set(logpatterns.CARD_IDS) - ids) == []
    assert sorted(linked - ids) == []


def test_lab_and_symptom_cards_cite_the_course_docs() -> None:
    cards, _ = load_cards()

    assert [card.path for card in cards if card.kind != "policy" and not docs_url_paths(card)] == []


def test_policy_names_the_host_files_and_the_report_command() -> None:
    cards, _ = load_cards()
    policy = next(card for card in cards if card.id == "policy")

    for text in (paths.USAGE_LOG, paths.REPORTS_DIR, paths.SCRATCH_DIR, "`/report`"):
        assert text in policy.body, text


def test_prompt_policy_and_lab_cards_keep_the_students_own_tests_off_limits() -> None:
    prompt = _read(PROMPT)
    red_line = _section(prompt, "红线（必须遵守）").split("\n2. ", 1)[0]
    scratch = next(line for line in _section(prompt, "工具要点").split("\n") if "副本" in line)
    cards = {card.id: card for card in load_cards()[0]}

    for term in ("测试平台", "测试序列", "测试程序"):
        assert term in red_line, term
    # Testbench copies under .cod-agent/work/ serve the tutor's own diagnosis;
    # they never fill in a test sequence that the lab leaves to the student.
    assert "测试序列" in scratch and "换激励" not in scratch
    assert "测试序列" in _section(cards["policy"].body, "助手不做什么")
    for lab, term in (("lab2", "测试序列"), ("lab6", "测试程序"), ("ex2", "汇编程序")):
        assert term in _section(cards[lab].body, "助手不代写的部分"), lab


def test_front_matter_reads_the_same_in_the_docs_loader() -> None:
    cards, _ = load_cards()

    for card in cards:
        loaded = docs_index.parse_card(_read(_file(KNOWLEDGE_DIR, card.path)), card.path)
        assert (loaded.id, loaded.title, loaded.kind, loaded.labs, loaded.keywords, loaded.verified) == (
            card.id,
            card.title,
            card.kind,
            card.labs,
            card.keywords,
            card.verified,
        ), card.path
        assert dict(loaded.extra) == {}, card.path


def test_knowledge_base_follows_the_index_and_the_guide_card_lists() -> None:
    base = KnowledgeBase(KNOWLEDGE_DIR)
    index_ids = _index_ids(KNOWLEDGE_DIR)

    assert base.errors == []
    assert [card.id for card in base.cards] == index_ids
    assert [card.id for card in KnowledgeBase().cards] == index_ids
    policy = base.get("policy")
    assert policy is not None and policy.kind == "policy" and policy.labs == ()
    for lab in LAB_IDS:
        guide = base.lab_card(lab)
        assert guide is not None and (guide.id, guide.kind) == (lab, "lab")
        assert guide.related, lab
        linked = [base.get(card_id) for card_id in guide.related]
        assert all(card is not None and card.kind == "symptom" for card in linked), lab
        related = [card.id for card in base.related_cards(lab, guide)]
        assert related[: len(guide.related)] == list(guide.related)


def test_module_entry_point_checks_the_packaged_cards() -> None:
    source_root = Path(knowledge.__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONPATH=str(source_root), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")

    result = subprocess.run(
        [sys.executable, "-m", "cod_agent.knowledge", "--check"],
        cwd=source_root,
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert result.stdout.decode("utf-8").startswith("ok: ")


# -- the validator rejects broken cards ---------------------------------------------------


def _replace(old: str, new: str, *, count: int = 1) -> Callable[[str], str]:
    def edit(text: str) -> str:
        assert old in text, old
        return text.replace(old, new, count)

    return edit


def _sub(pattern: str, new: str) -> Callable[[str], str]:
    def edit(text: str) -> str:
        changed, count = re.subn(pattern, new, text, count=1, flags=re.MULTILINE)
        assert count == 1, pattern
        return changed

    return edit


def _append(extra: str) -> Callable[[str], str]:
    return lambda text: text.rstrip("\n") + "\n\n" + extra


def _swap_id_and_title(text: str) -> str:
    lines = text.split("\n")
    lines[1], lines[2] = lines[2], lines[1]
    return "\n".join(lines)


def _case(case_id: str, edit: Callable[[str], str], expected: str, relative: str = TARGET) -> Any:
    return pytest.param(relative, edit, expected, id=case_id)


VERIFIED_LINE = r"^verified: (\w+)$"
LABS_LINE = r"^labs: .*$"
KEYWORDS = "keywords: ["
CARD_LIST = "- 卡片："

BROKEN_CARDS = [
    _case("key-order", _swap_id_and_title, "front matter keys must be"),
    _case("extra-key", _sub(VERIFIED_LINE, r"verified: \1\nrelated: [x-propagation]"), "front matter keys must be"),
    _case("kind-mismatch", _sub(VERIFIED_LINE, r"verified: \1\nkind: lab"), "does not match the folder kind"),
    _case("keyword-indicator", _replace(KEYWORDS, KEYWORDS + "*alias, "), "starts with a YAML indicator character"),
    _case("keyword-colon", _replace(KEYWORDS, KEYWORDS + "a:b, "), "contains one of"),
    _case("keyword-twice", _replace(KEYWORDS, KEYWORDS + "dup, DUP, "), "duplicate keywords"),
    _case("title-colon", _replace("title: ", "title: 报错: "), "contains ': '"),
    _case("title-language", _sub(r"^title: .*$", "title: English only"), "must be Chinese"),
    _case("verified-yes", _sub(VERIFIED_LINE, "verified: yes"), "verified must be true or false"),
    _case("unknown-lab", _replace("labs: [", "labs: [lab9, "), "unknown lab ids lab9"),
    _case("lab-order", _sub(LABS_LINE, "labs: [lab5, lab2]"), "list labs in course order"),
    _case("no-lab", _sub(LABS_LINE, "labs: []"), "needs at least one lab"),
    _case("section-renamed", _replace("## 如何确认\n", "## 怎样确认\n"), "level-2 sections must be exactly"),
    _case("fence-language", _append("```verilog\nwire probe;\n```\n"), "fenced block language 'verilog'"),
    _case("fence-hdl", _append("```text\nalways_ff @(posedge clk) q <= d;\n```\n"), "looks like HDL code"),
    _case("fence-open", _append("```text\nno closing line\n"), "fenced block is not closed"),
    _case("oversize", _append("填充" * 600 + "\n"), "the limit for symptom cards is 3072"),
    _case("docs-link-shape", _append(f"见 {DOCS_URL_PREFIX}labs/lab3/lab3 。\n"), "must look like"),
    _case("self-link", _sub(r"^- 卡片：", "- 卡片：signed-shift、"), "refers to the card itself"),
    _case("unknown-card", _replace(CARD_LIST, CARD_LIST + "no-such-card、"), "unknown card 'no-such-card'", GUIDE),
    _case("guide-links-guide", _replace(CARD_LIST, CARD_LIST + "lab4、"), "may list symptom cards only", GUIDE),
    _case("guide-labs", _sub(LABS_LINE, "labs: [lab3, lab4]"), "a lab guide must have labs: [lab3]", GUIDE),
    _case("policy-report", _replace("`/report`", "`/export`", count=-1), "must mention `/report`", "policy.md"),
    _case("stale-index", _sub(r"^title: ", "title: 新"), "index.json: out of date"),
]


@pytest.mark.parametrize(("relative", "edit", "expected"), BROKEN_CARDS)
def test_validator_rejects_broken_cards(
    knowledge_copy: Path, relative: str, edit: Callable[[str], str], expected: str
) -> None:
    path = _file(knowledge_copy, relative)
    _write(path, edit(_read(path)))

    errors = validate(knowledge_copy)

    assert any(expected in error for error in errors), errors


def test_validator_reports_misplaced_missing_and_stray_files(knowledge_copy: Path) -> None:
    _file(knowledge_copy, TARGET).rename(knowledge_copy / "symptoms" / "renamed-card.md")
    (knowledge_copy / "symptoms" / "xsim-antivirus.md").unlink()
    (knowledge_copy / "labs" / "ex2.md").unlink()
    (knowledge_copy / "policy.md").unlink()
    (knowledge_copy / INDEX_FILE).unlink()
    (knowledge_copy / "notes.txt").write_bytes(b"scratch\n")
    (knowledge_copy / "extra").mkdir()

    errors = validate(knowledge_copy)
    text = "\n".join(errors)

    assert "symptoms/renamed-card.md: id 'signed-shift' must equal the file stem 'renamed-card'" in text
    missing = next(error for error in errors if "missing required cards" in error)
    assert "signed-shift" in missing and "xsim-antivirus" in missing
    assert "labs/: missing guides for ex2" in text
    assert "policy.md: missing" in text
    assert "index.json: missing" in text
    assert "notes.txt: unexpected file" in text
    assert "extra/: unexpected folder" in text


def test_windows_line_endings_and_a_bom_still_validate_and_load(knowledge_copy: Path) -> None:
    for path in knowledge_copy.rglob("*"):
        if path.is_file():
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    policy = knowledge_copy / "policy.md"
    policy.write_bytes(codecs.BOM_UTF8 + policy.read_bytes())

    assert validate(knowledge_copy) == []
    base = KnowledgeBase(knowledge_copy)
    assert base.errors == []
    assert [card.id for card in base.cards] == _index_ids(knowledge_copy)


# -- python -m cod_agent.knowledge --------------------------------------------------------


def test_write_regenerates_a_stale_index(knowledge_copy: Path, capsys: pytest.CaptureFixture[str]) -> None:
    guide = _file(knowledge_copy, GUIDE)
    _write(guide, _read(guide).replace("title: ", "title: 新", 1))

    assert main(["--check", "--root", str(knowledge_copy)]) == 1
    assert "index.json: out of date" in capsys.readouterr().err
    assert main(["--write", "--root", str(knowledge_copy)]) == 0
    assert validate(knowledge_copy) == []
    entries = json.loads(_read(knowledge_copy / INDEX_FILE))
    assert next(entry for entry in entries if entry["id"] == "lab3")["title"].startswith("新")
    assert f"ok: {len(entries)} cards" in capsys.readouterr().out


def test_a_new_card_written_like_the_ta_guide_example_passes_after_write(knowledge_copy: Path) -> None:
    # docs/cod-agent/ta-guide.md section 5 shows the card format and tells TAs
    # to run --write; a new symptom card in that format must pass the same
    # --check that the release build runs, including the symptom-count limit.
    example = re.search(r"^```markdown\n(---\n.*?)^```$", _read(TA_GUIDE), flags=re.MULTILINE | re.DOTALL)
    assert example is not None
    card = re.sub(r"^id: .*$", "id: ta-guide-example", example.group(1), count=1, flags=re.MULTILINE)
    _write(knowledge_copy / "symptoms" / "ta-guide-example.md", card)

    assert main(["--write", "--root", str(knowledge_copy)]) == 0
    assert validate(knowledge_copy) == []
    assert "ta-guide-example" in _index_ids(knowledge_copy)


def test_write_keeps_the_index_when_a_card_does_not_load(
    knowledge_copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = knowledge_copy / INDEX_FILE
    before = index.read_bytes()
    card = _file(knowledge_copy, TARGET)
    _write(card, _read(card).replace("title: ", "title: 报错: ", 1))
    # A console code page without Chinese characters must not crash the report.
    console = io.TextIOWrapper(io.BytesIO(), encoding="cp437")
    monkeypatch.setattr(sys, "stderr", console)

    assert main(["--write", "--root", str(knowledge_copy)]) == 1

    console.flush()
    report = console.buffer.getvalue().decode("cp437")
    assert index.read_bytes() == before
    assert "symptoms/signed-shift.md" in report and "index.json was not written" in report
