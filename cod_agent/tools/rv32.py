"""rv32_decode: decode RISC-V instruction words for the COD-Agent tutor.

Pure computation over :mod:`cod_agent.analysis.rv32` (RV32I, M, Zicsr,
Zifencei, privileged instructions and the bit-manipulation instructions, with
the course's B extension draft 0.92 as the default reading).  No workspace or
network access.  Up to 64 words per call; results are sized to stay within the
model-facing tool output limit.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent_libos.tools.base import SyncAgentTool, ToolContext, ToolPolicy
from cod_agent.analysis.rv32 import COURSE_BITMANIP, MASK32, WordParseError, decode, parse_address
from cod_agent.tools.logs import NOTE_RESERVE_CHARS, OUTPUT_BUDGET_CHARS, json_chars, problem

MAX_WORDS = 64
_BUDGET = OUTPUT_BUDGET_CHARS - NOTE_RESERVE_CHARS
FULL_DETAIL_WORDS = 16
_SPLIT_RE = re.compile(r"[\s,;]+")
_POLICY = ToolPolicy(side_effects=False, idempotent=True, timeout_s=10.0)
_TAGS = ["cod-agent", "course", "analysis", "riscv"]


class Rv32DecodeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    words: list[int | str] = Field(
        min_length=1,
        max_length=MAX_WORDS,
        description=(
            "Up to 64 instruction words: hex such as '0x00a50533', '00a50533' or \"32'h00a50533\", binary '0b...', "
            "or integers. One string may hold several words separated by spaces or commas."
        ),
    )
    pc: int | str | None = Field(
        default=None,
        description=(
            "Address of the first word, e.g. '0x80000000'; later words get pc+4, pc+8, ... "
            "Resolves branch and jump targets."
        ),
    )
    bitmanip: Literal["0.92", "1.0"] = Field(
        default=COURSE_BITMANIP,
        description=(
            "Bit-manipulation encodings: '0.92' is the course's B extension draft (default); "
            "'1.0' is ratified Zba/Zbb/Zbc/Zbs."
        ),
    )

    @field_validator("words", "pc", mode="before")
    @classmethod
    def _no_booleans(cls, value: Any) -> Any:
        items = value if isinstance(value, list) else [value]
        if any(isinstance(item, bool) for item in items):
            raise ValueError("instruction words and pc must be integers or hex strings, not booleans")
        return value


class Rv32DecodeOutput(BaseModel):
    bitmanip: str = COURSE_BITMANIP
    count: int = 0
    valid: int = 0
    instructions: list[dict[str, Any]] = Field(default_factory=list)
    notes_zh: list[str] = Field(default_factory=list)
    detail_trimmed: bool = False
    omitted: int = 0
    error: dict[str, Any] | None = None


def _expand(words: list[int | str]) -> list[int | str]:
    expanded: list[int | str] = []
    for item in words:
        if isinstance(item, str):
            expanded.extend(part for part in _SPLIT_RE.split(item.strip()) if part)
        else:
            expanded.append(item)
    return expanded


def _fit(output: dict[str, Any]) -> None:
    instructions: list[dict[str, Any]] = output["instructions"]
    if json_chars(output) <= _BUDGET:
        return
    output["detail_trimmed"] = True
    seen: set[str] = set()
    for item in instructions:  # a repeated note is kept only where it first appears
        notes = item.get("notes_zh")
        if not notes:
            continue
        fresh = [note for note in notes if note not in seen]
        seen.update(notes)
        if fresh:
            item["notes_zh"] = fresh
        else:
            item.pop("notes_zh")
    if json_chars(output) > _BUDGET:
        for item in instructions:
            if item.get("valid"):
                item.pop("fields", None)
    if json_chars(output) > _BUDGET:
        for item in instructions[FULL_DETAIL_WORDS:]:
            item.pop("semantics_zh", None)
    while json_chars(output) > _BUDGET and len(instructions) > 1:
        instructions.pop()
        output["omitted"] += 1
    output["notes_zh"].append(
        "为控制输出长度，重复的说明只在第一次出现时给出，部分条目省略了字段拆分或语义；需要时可以少传几个字再解码。"
    )
    if output["omitted"]:
        output["notes_zh"].append(f"最后 {output['omitted']} 个字没有列出，请分批解码。")


class Rv32DecodeTool(SyncAgentTool[Rv32DecodeArgs]):
    name = "rv32_decode"
    description = (
        "Decode up to 64 RISC-V 32-bit instruction words (RV32I, M, Zicsr, Zifencei, privileged, bit-manipulation) "
        "into objdump-style assembly with fields, immediates, branch targets (given pc) and a Chinese one-line "
        "meaning. Bit-manipulation follows the course's B draft 0.92 and reports where ratified 1.0 differs "
        "(e.g. max/minu are swapped). Pure computation."
    )
    args_schema = Rv32DecodeArgs
    output_schema = Rv32DecodeOutput
    policy = _POLICY
    tags = _TAGS

    def run(self, args: Rv32DecodeArgs, ctx: ToolContext) -> dict[str, Any]:
        output = Rv32DecodeOutput(bitmanip=args.bitmanip)
        words = _expand(args.words)
        if not words:
            output.error = problem("missing_words", "没有给出要解码的指令字。")
            return output.model_dump()
        if len(words) > MAX_WORDS:
            output.error = problem(
                "too_many_words", f"一次最多解码 {MAX_WORDS} 个字（这次给了 {len(words)} 个），请分批调用。"
            )
            return output.model_dump()
        base: int | None = None
        if args.pc is not None:
            try:
                base = parse_address(args.pc)
            except WordParseError:
                output.error = problem("invalid_pc", f"无法识别的 pc“{args.pc}”：请写成 32 位十六进制地址（如 0x80000000）。")
                return output.model_dump()
        instructions: list[dict[str, Any]] = []
        for index, word in enumerate(words):
            address = None if base is None else (base + 4 * index) & MASK32
            try:
                instructions.append(decode(word, address, bitmanip=args.bitmanip))
            except WordParseError:
                entry: dict[str, Any] = {"input": str(word)[:80], "valid": False}
                if address is not None:
                    entry["pc"] = f"0x{address:08x}"
                entry["error_zh"] = "无法解析为 32 位指令字：请写成十六进制（如 0x00a50533）、0b 开头的二进制或整数。"
                instructions.append(entry)
        output.instructions = instructions
        output.count = len(instructions)
        output.valid = sum(1 for item in instructions if item.get("valid"))
        if any("error_zh" in item for item in instructions):
            output.notes_zh.append("有输入无法解析，对应条目带 error_zh；其余字照常解码。")
        result = output.model_dump()
        _fit(result)
        return result


TOOLS = (Rv32DecodeTool,)
