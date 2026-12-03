"""COD-Agent RV32 decoder: GNU-frozen vectors, course B 0.92 encodings and input parsing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cod_agent.analysis import rv32

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "cod_agent" / "analysis"
# CSR numbers the decoder names but GNU objdump 2.47 prints numerically by default.
_OBJDUMP_UNNAMED_CSRS = {"mstatush": "0x310"}


def _vectors() -> list[dict[str, str]]:
    data = json.loads((FIXTURES / "rv32_gnu_vectors.json").read_text(encoding="utf-8"))
    assert data["toolchain"].startswith("GNU assembler")
    return data["vectors"]


def _objdump_form(text: str) -> str:
    text = text.replace(", ", ",")
    for name, number in _OBJDUMP_UNNAMED_CSRS.items():
        text = text.replace(name, number)
    return text


def _r_type(funct7: int, rs2: int, rs1: int, funct3: int, rd: int, opcode: int = 0b0110011) -> int:
    return (funct7 << 25) | (rs2 << 20) | (rs1 << 15) | (funct3 << 12) | (rd << 7) | opcode


def _i_type(imm12: int, rs1: int, funct3: int, rd: int, opcode: int = 0b0010011) -> int:
    return ((imm12 & 0xFFF) << 20) | (rs1 << 15) | (funct3 << 12) | (rd << 7) | opcode


def test_ratified_decoding_matches_frozen_gnu_objdump_vectors() -> None:
    vectors = _vectors()
    assert len(vectors) > 150
    for vector in vectors:
        result = rv32.decode(vector["word"], vector["pc"], bitmanip="1.0")
        assert result["valid"], vector
        assert _objdump_form(result["asm"]) == vector["objdump"], vector


def test_aliases_match_frozen_gnu_objdump_default_output() -> None:
    for vector in _vectors():
        result = rv32.decode(vector["word"], vector["pc"], bitmanip="1.0")
        shown = result.get("alias") or result["asm"]
        assert _objdump_form(shown) == vector["objdump_alias"], vector


def test_course_judge_program_words_decode_as_b092_instructions() -> None:
    # Encodings taken from the lab 6 judge's B-extension test program.
    expected = {
        "0x60231313": "pcnt t1, t1",
        "0x40637333": "andn t1, t1, t1",
        "0x40634333": "xnor t1, t1, t1",
        "0x60031313": "clz t1, t1",
        "0x60131313": "ctz t1, t1",
        "0x08734333": "pack t1, t1, t2",
        "0x0a734333": "min t1, t1, t2",
        "0x0a736333": "minu t1, t1, t2",
        "0x28731333": "sbset t1, t1, t2",
        "0x48731333": "sbclr t1, t1, t2",
    }
    for word, asm in expected.items():
        result = rv32.decode(word)
        assert result["valid"] and result["asm"] == asm, result
        assert result["extension"].startswith("B 0.92"), result
        assert result["bitmanip_version"] == "0.92"


@pytest.mark.parametrize(
    ("word", "mnemonic"),
    [
        (_r_type(0b0010000, 7, 6, 0b001, 5), "slo"),
        (_r_type(0b0010000, 7, 6, 0b101, 5), "sro"),
        (_r_type(0b0110000, 7, 6, 0b001, 5), "rol"),
        (_r_type(0b0110000, 7, 6, 0b101, 5), "ror"),
        (_r_type(0b0110100, 7, 6, 0b001, 5), "sbinv"),
        (_r_type(0b0100100, 7, 6, 0b101, 5), "sbext"),
        (_r_type(0b0010100, 7, 6, 0b101, 5), "gorc"),
        (_r_type(0b0110100, 7, 6, 0b101, 5), "grev"),
        (_r_type(0b0000101, 7, 6, 0b001, 5), "clmul"),
        (_r_type(0b0000101, 7, 6, 0b010, 5), "clmulr"),
        (_r_type(0b0000101, 7, 6, 0b011, 5), "clmulh"),
        (_r_type(0b0000101, 7, 6, 0b101, 5), "max"),
        (_r_type(0b0000101, 7, 6, 0b111, 5), "maxu"),
        (_r_type(0b0000100, 7, 6, 0b001, 5), "shfl"),
        (_r_type(0b0000100, 7, 6, 0b101, 5), "unshfl"),
        (_r_type(0b0100100, 7, 6, 0b110, 5), "bdep"),
        (_r_type(0b0000100, 7, 6, 0b110, 5), "bext"),
        (_r_type(0b0100100, 7, 6, 0b100, 5), "packu"),
        (_r_type(0b0000100, 7, 6, 0b111, 5), "packh"),
        (_r_type(0b0100100, 7, 6, 0b111, 5), "bfp"),
        (_r_type(0b0000111, 7, 6, 0b001, 5), "cmix"),
        (_r_type(0b0000111, 7, 6, 0b101, 5), "cmov"),
        (_r_type(0b0000110, 7, 6, 0b001, 5), "fsl"),
        (_r_type(0b0000110, 7, 6, 0b101, 5), "fsr"),
        (_i_type(0b0110000_00100, 6, 0b001, 5), "sext.b"),
        (_i_type(0b0110000_00101, 6, 0b001, 5), "sext.h"),
        (_i_type(0b0110000_10000, 6, 0b001, 5), "crc32.b"),
        (_i_type(0b0110000_11010, 6, 0b001, 5), "crc32c.w"),
        (_i_type(0b0010000_00011, 6, 0b001, 5), "sloi"),
        (_i_type(0b0010000_00011, 6, 0b101, 5), "sroi"),
        (_i_type(0b0110000_00011, 6, 0b101, 5), "rori"),
        (_i_type(0b0100100_00011, 6, 0b001, 5), "sbclri"),
        (_i_type(0b0010100_00011, 6, 0b001, 5), "sbseti"),
        (_i_type(0b0110100_00011, 6, 0b001, 5), "sbinvi"),
        (_i_type(0b0100100_00011, 6, 0b101, 5), "sbexti"),
        (_i_type(0b0110100_00011, 6, 0b101, 5), "grevi"),
        (_i_type(0b0010100_00011, 6, 0b101, 5), "gorci"),
        (_i_type(0b0000100_00011, 6, 0b001, 5), "shfli"),
        (_i_type(0b0000100_00011, 6, 0b101, 5), "unshfli"),
        (_i_type(0b0000010_00011, 6, 0b101, 5) | (7 << 27), "fsri"),
    ],
)
def test_b092_encoding_table(word: int, mnemonic: str) -> None:
    result = rv32.decode(word)
    assert result["valid"], result
    assert result["mnemonic"] == mnemonic
    assert result["bitmanip_version"] == "0.92"
    assert result["semantics_zh"]


def test_max_minu_swap_reports_both_readings() -> None:
    course = rv32.decode("0x0a735333")
    assert course["asm"] == "max t1, t1, t2"
    assert course["other_version"] == {
        "version": "1.0", "valid": True, "asm": "minu t1, t1, t2", "extension": "Zbb", "same_semantics": False,
    }
    assert any("交换了 max/minu" in note for note in course["notes_zh"])
    ratified = rv32.decode("0x0a735333", bitmanip="1.0")
    assert ratified["asm"] == "minu t1, t1, t2"
    assert ratified["other_version"]["asm"] == "max t1, t1, t2"


def test_renamed_bitmanip_instructions_keep_same_semantics_flag() -> None:
    result = rv32.decode("0x60231313")
    assert result["other_version"]["asm"] == "cpop t1, t1"
    assert result["other_version"]["same_semantics"] is True
    rev8 = rv32.decode("0x6989d913")
    assert rev8["asm"] == "grevi s2, s3, 0x18" and rev8["alias"] == "rev8 s2, s3"


def test_ratified_only_encoding_is_decoded_and_flagged_in_course_mode() -> None:
    result = rv32.decode("0x20c5a533")
    assert result["valid"] and result["asm"] == "sh1add a0, a1, a2"
    assert result["bitmanip_version"] == "1.0"
    assert result["other_version"] == {"version": "0.92", "valid": False}
    assert any("B 0.92 中未定义" in note for note in result["notes_zh"])


def test_draft_only_encoding_is_illegal_in_ratified_mode_with_draft_reading() -> None:
    result = rv32.decode(_r_type(0b0010000, 7, 6, 0b001, 5), bitmanip="1.0")
    assert not result["valid"]
    assert result["other_version"]["asm"] == "slo t0, t1, t2"


def test_parse_word_formats() -> None:
    assert rv32.parse_word("0x00a00093") == 0x00A00093
    assert rv32.parse_word("00a00093") == 0x00A00093
    assert rv32.parse_word(" 0X00A0_0093 ") == 0x00A00093
    assert rv32.parse_word("32'h00a00093") == 0x00A00093
    assert rv32.parse_word("'b1") == 1
    assert rv32.parse_word("0b00000000101000000000000010010011") == 0x00A00093
    assert rv32.parse_word(0x00A00093) == 0x00A00093
    assert rv32.parse_word(-1) == 0xFFFFFFFF
    for bad in ("", "xyz", "0x100000000", True, 1 << 32, 1.5):
        with pytest.raises(rv32.WordParseError):
            rv32.parse_word(bad)  # type: ignore[arg-type]


def test_li_example_and_fields() -> None:
    result = rv32.decode("00a00093")
    assert result["asm"] == "addi ra, zero, 10"
    assert result["alias"] == "li ra, 10"
    assert result["fields"] == {"opcode": "0010011", "rd": 1, "funct3": "000", "rs1": 0, "imm": 10}
    assert result["imm"] == 10
    assert "ra ← 10" in result["semantics_zh"]


def test_branch_target_uses_pc_when_given() -> None:
    relative = rv32.decode("0x02730863")
    assert relative["asm"] == "beq t1, t2, .+48"
    assert "target" not in relative and relative["imm"] == 48
    absolute = rv32.decode("0x02730863", "0x80000038")
    assert absolute["asm"] == "beq t1, t2, 0x80000068"
    assert absolute["target"] == "0x80000068"
    backward = rv32.decode("0xffdff06f", 0x8000001C)
    assert backward["alias"] == "j 0x80000018"
    assert backward["imm"] == -4


def test_decode_words_assigns_consecutive_addresses() -> None:
    results = rv32.decode_words(["0x00000013", "0x0000006f"], pc="0x80000000")
    assert [item["pc"] for item in results] == ["0x80000000", "0x80000004"]
    assert results[0]["alias"] == "nop"
    assert results[1]["target"] == "0x80000004"


@pytest.mark.parametrize(
    ("word", "fragment"),
    [
        (0x00000000, "全 0"),
        (0xFFFFFFFF, "全 1"),
        (0x00004501, "压缩指令"),
        (0x0000B003, "RV64"),
        (0x02059513, "RV32"),
        (0x00002007, "浮点"),
        (0x0000202F, "原子"),
        (0x0000000B, "custom-0"),
        (0x00002063, "funct3=010"),
    ],
)
def test_illegal_words_explain_why(word: int, fragment: str) -> None:
    result = rv32.decode(word)
    assert result["valid"] is False
    assert result["mnemonic"] == "unknown"
    assert "opcode" in result["fields"]
    assert any(fragment in note for note in result["notes_zh"]), result["notes_zh"]


def test_privileged_and_csr_semantics() -> None:
    assert rv32.decode("0x30200073")["mnemonic"] == "mret"
    assert "mepc" in rv32.decode("0x30200073")["semantics_zh"]
    assert rv32.decode("0x12050073")["alias"] == "sfence.vma a0"
    enable = rv32.decode("0x30046073")
    assert enable["asm"] == "csrrsi zero, mstatus, 8" and enable["alias"] == "csrsi mstatus, 8"
    assert "MIE" in enable["semantics_zh"]
    unimp = rv32.decode("0xc0001073")
    assert unimp["alias"] == "unimp"
    assert any("只读" in note for note in unimp["notes_zh"])


def test_unknown_bitmanip_version_is_rejected() -> None:
    with pytest.raises(ValueError):
        rv32.decode("0x00000013", bitmanip="0.93")  # type: ignore[arg-type]
