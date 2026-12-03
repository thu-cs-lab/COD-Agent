"""Decode 32-bit RISC-V instruction words for the Computer Organization labs.

Covered: RV32I, M, Zicsr, Zifencei, the privileged instructions (ecall, ebreak,
mret, sret, wfi, sfence.vma, plus uret/dret for recognition) and the
bit-manipulation instructions.

Bit-manipulation follows the course rule first: lab 6 assigns instructions from
the RISC-V B extension draft **0.92** and the course page states that newer or
older drafts encode some instructions differently.  0.92 and the ratified
Zba/Zbb/Zbc/Zbs 1.0 (plus Zbkb/Zbkx) disagree on a few encodings, most notably
``max``/``minu`` (funct3 101/110 are swapped) and the 1.0-only ``shNadd``
instructions.  :func:`decode` therefore decodes with one version and reports the
other version's reading whenever the two differ.

Operand formatting follows GNU objdump ``-M no-aliases`` (ABI register names,
decimal I/S immediates, hexadecimal shift amounts and U-type fields) so results
line up with what students see from the course toolchain; ``alias`` mirrors the
pseudo-instruction objdump prints by default.  Pure functions, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

BitmanipVersion = Literal["0.92", "1.0"]
COURSE_BITMANIP: BitmanipVersion = "0.92"
BITMANIP_VERSIONS: tuple[BitmanipVersion, ...] = ("0.92", "1.0")
MASK32 = 0xFFFF_FFFF

ABI_NAMES: tuple[str, ...] = (
    "zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2",
    "s0", "s1", "a0", "a1", "a2", "a3", "a4", "a5",
    "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7",
    "s8", "s9", "s10", "s11", "t3", "t4", "t5", "t6",
)

# CSR number -> (objdump name, short Chinese description).
CSR_INFO: dict[int, tuple[str, str]] = {
    0x001: ("fflags", "浮点异常标志"),
    0x002: ("frm", "浮点舍入模式"),
    0x003: ("fcsr", "浮点控制状态"),
    0xC00: ("cycle", "周期计数（只读，用户态）"),
    0xC01: ("time", "实时计时器（只读，用户态）"),
    0xC02: ("instret", "已退休指令数（只读，用户态）"),
    0xC80: ("cycleh", "cycle 高 32 位（只读）"),
    0xC81: ("timeh", "time 高 32 位（只读）"),
    0xC82: ("instreth", "instret 高 32 位（只读）"),
    0x100: ("sstatus", "S 态状态寄存器（mstatus 的子集）"),
    0x104: ("sie", "S 态中断使能"),
    0x105: ("stvec", "S 态陷入入口地址"),
    0x106: ("scounteren", "S 态计数器访问使能"),
    0x10A: ("senvcfg", "S 态环境配置"),
    0x140: ("sscratch", "S 态暂存寄存器"),
    0x141: ("sepc", "S 态异常返回地址"),
    0x142: ("scause", "S 态陷入原因"),
    0x143: ("stval", "S 态陷入附加信息（出错地址或指令）"),
    0x144: ("sip", "S 态中断挂起"),
    0x180: ("satp", "地址翻译与保护（RV32: MODE[31] ASID[30:22] PPN[21:0]）"),
    0xF11: ("mvendorid", "厂商 ID（只读）"),
    0xF12: ("marchid", "微架构 ID（只读）"),
    0xF13: ("mimpid", "实现版本（只读）"),
    0xF14: ("mhartid", "硬件线程 ID（只读）"),
    0xF15: ("mconfigptr", "配置结构指针（只读）"),
    0x300: ("mstatus", "M 态状态寄存器（MIE=bit3, MPIE=bit7, MPP=bit12:11）"),
    0x301: ("misa", "ISA 与扩展"),
    0x302: ("medeleg", "异常委托给 S 态"),
    0x303: ("mideleg", "中断委托给 S 态"),
    0x304: ("mie", "M 态中断使能（MSIE=3, MTIE=7, MEIE=11）"),
    0x305: ("mtvec", "M 态陷入入口地址（低 2 位为模式）"),
    0x306: ("mcounteren", "M 态计数器访问使能"),
    0x30A: ("menvcfg", "M 态环境配置"),
    0x310: ("mstatush", "mstatus 高 32 位（RV32）"),
    0x31A: ("menvcfgh", "menvcfg 高 32 位（RV32）"),
    0x320: ("mcountinhibit", "计数器禁止"),
    0x340: ("mscratch", "M 态暂存寄存器"),
    0x341: ("mepc", "M 态异常返回地址"),
    0x342: ("mcause", "M 态陷入原因（最高位=中断）"),
    0x343: ("mtval", "M 态陷入附加信息（出错地址或指令）"),
    0x344: ("mip", "M 态中断挂起（MSIP=3, MTIP=7, MEIP=11）"),
    0x34A: ("mtinst", "陷入指令（变换后）"),
    0x34B: ("mtval2", "陷入附加信息 2"),
    0xB00: ("mcycle", "M 态周期计数"),
    0xB02: ("minstret", "M 态已退休指令数"),
    0xB80: ("mcycleh", "mcycle 高 32 位"),
    0xB82: ("minstreth", "minstret 高 32 位"),
    0x7A0: ("tselect", "调试触发器选择"),
    0x7A1: ("tdata1", "调试触发器数据 1"),
    0x7A2: ("tdata2", "调试触发器数据 2"),
    0x7A3: ("tdata3", "调试触发器数据 3"),
    0x7B0: ("dcsr", "调试控制状态（仅调试模式）"),
    0x7B1: ("dpc", "调试 PC（仅调试模式）"),
    0x7B2: ("dscratch0", "调试暂存 0（仅调试模式）"),
    0x7B3: ("dscratch1", "调试暂存 1（仅调试模式）"),
}
for _n in range(3, 32):
    CSR_INFO.setdefault(0xC00 + _n, (f"hpmcounter{_n}", "性能计数器（只读）"))
    CSR_INFO.setdefault(0xC80 + _n, (f"hpmcounter{_n}h", "性能计数器高 32 位（只读）"))
    CSR_INFO.setdefault(0xB00 + _n, (f"mhpmcounter{_n}", "M 态性能计数器"))
    CSR_INFO.setdefault(0xB80 + _n, (f"mhpmcounter{_n}h", "M 态性能计数器高 32 位"))
    CSR_INFO.setdefault(0x320 + _n, (f"mhpmevent{_n}", "性能事件选择"))
for _n in range(16):
    CSR_INFO.setdefault(0x3A0 + _n, (f"pmpcfg{_n}", "物理内存保护配置"))
for _n in range(64):
    CSR_INFO.setdefault(0x3B0 + _n, (f"pmpaddr{_n}", "物理内存保护地址"))

# Named bits for the CSRs whose immediate forms students write most often.
_CSR_BITS: dict[str, dict[int, str]] = {
    "mstatus": {1: "SIE", 3: "MIE", 5: "SPIE", 7: "MPIE", 8: "SPP", 11: "MPP[0]", 12: "MPP[1]",
                17: "MPRV", 18: "SUM", 19: "MXR", 20: "TVM", 21: "TW", 22: "TSR"},
    "sstatus": {1: "SIE", 5: "SPIE", 8: "SPP", 18: "SUM", 19: "MXR"},
    "mie": {1: "SSIE", 3: "MSIE", 5: "STIE", 7: "MTIE", 9: "SEIE", 11: "MEIE"},
    "mip": {1: "SSIP", 3: "MSIP", 5: "STIP", 7: "MTIP", 9: "SEIP", 11: "MEIP"},
    "sie": {1: "SSIE", 5: "STIE", 9: "SEIE"},
    "sip": {1: "SSIP", 5: "STIP", 9: "SEIP"},
}

_OPCODE_NAMES: dict[int, str] = {
    0b0000011: "LOAD", 0b0000111: "LOAD-FP", 0b0001011: "custom-0", 0b0001111: "MISC-MEM",
    0b0010011: "OP-IMM", 0b0010111: "AUIPC", 0b0011011: "OP-IMM-32", 0b0100011: "STORE",
    0b0100111: "STORE-FP", 0b0101011: "custom-1", 0b0101111: "AMO", 0b0110011: "OP",
    0b0110111: "LUI", 0b0111011: "OP-32", 0b1000011: "MADD", 0b1000111: "MSUB",
    0b1001011: "NMSUB", 0b1001111: "NMADD", 0b1010011: "OP-FP", 0b1010111: "OP-V",
    0b1011011: "custom-2", 0b1100011: "BRANCH", 0b1100111: "JALR", 0b1101111: "JAL",
    0b1110011: "SYSTEM", 0b1111011: "custom-3",
}

_UNSUPPORTED_OPCODES: dict[int, str] = {
    0b0000111: "浮点访存指令（F/D 扩展），课程 CPU 不需要支持。",
    0b0100111: "浮点访存指令（F/D 扩展），课程 CPU 不需要支持。",
    0b1010011: "浮点运算指令（F/D 扩展），课程 CPU 不需要支持。",
    0b1000011: "浮点乘加指令（F/D 扩展），课程 CPU 不需要支持。",
    0b1000111: "浮点乘加指令（F/D 扩展），课程 CPU 不需要支持。",
    0b1001011: "浮点乘加指令（F/D 扩展），课程 CPU 不需要支持。",
    0b1001111: "浮点乘加指令（F/D 扩展），课程 CPU 不需要支持。",
    0b0101111: "原子指令（A 扩展），课程 CPU 不需要支持。",
    0b0011011: "RV64 才有的 OP-IMM-32 指令（如 addiw），RV32 中非法。",
    0b0111011: "RV64 才有的 OP-32 指令（如 addw），RV32 中非法。",
    0b1010111: "向量指令（V 扩展），课程 CPU 不需要支持。",
    0b0001011: "custom-0 自定义指令空间：如果是实验考试布置的自定义指令，请对照题目给出的编码。",
    0b0101011: "custom-1 自定义指令空间：如果是实验考试布置的自定义指令，请对照题目给出的编码。",
    0b1011011: "custom-2 自定义指令空间（RV32 可用）。",
    0b1111011: "custom-3 自定义指令空间（RV32 可用）。",
}


class WordParseError(ValueError):
    """Raised when an instruction word or address cannot be parsed."""


_HEX_RE = re.compile(r"^(?:0[xX])?([0-9a-fA-F]+)$")
_BIN_RE = re.compile(r"^0[bB]([01]+)$")
_VERILOG_RE = re.compile(r"^(?:\d+)?'([hHbBdD])([0-9a-fA-F]+)$")


def parse_word(value: int | str) -> int:
    """Parse ``0x00a00093``, ``00a00093``, ``32'h00a00093``, ``0b...`` or an int.

    Bare strings are hexadecimal because instruction words are written in hex.
    Underscores are ignored.  Negative ints are taken as two's complement.
    """

    if isinstance(value, bool):
        raise WordParseError("instruction word must be an integer or a hex string")
    if isinstance(value, int):
        if -(1 << 31) <= value < 0:
            return value & MASK32
        if 0 <= value <= MASK32:
            return value
        raise WordParseError(f"{value} does not fit in 32 bits")
    if not isinstance(value, str):
        raise WordParseError("instruction word must be an integer or a hex string")
    text = value.strip().replace("_", "")
    if not text:
        raise WordParseError("empty instruction word")
    result: int | None = None
    if match := _VERILOG_RE.match(text):
        base = {"h": 16, "b": 2, "d": 10}[match.group(1).lower()]
        try:
            result = int(match.group(2), base)
        except ValueError as exc:
            raise WordParseError(f"cannot parse {value!r}") from exc
    elif match := _BIN_RE.match(text):
        result = int(match.group(1), 2)
    elif match := _HEX_RE.match(text):
        result = int(match.group(1), 16)
    if result is None:
        raise WordParseError(f"cannot parse {value!r} as a 32-bit hex word")
    if result > MASK32:
        raise WordParseError(f"{value!r} does not fit in 32 bits")
    return result


def parse_address(value: int | str) -> int:
    """Parse a program-counter value (int or hex string such as ``0x80000000``)."""

    address = parse_word(value)
    return address


def sign_extend(value: int, bits: int) -> int:
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >> (bits - 1) else value


def _hex32(value: int) -> str:
    return f"0x{value & MASK32:08x}"


def _csr_name(number: int) -> str:
    info = CSR_INFO.get(number)
    return info[0] if info else f"0x{number:x}"


@dataclass
class _Insn:
    mnemonic: str
    operands: tuple[str, ...]
    extension: str
    fmt: str
    semantics_zh: str
    fields: dict[str, Any]
    imm: int | None = None
    target: int | None = None
    alias: str | None = None
    notes: list[str] = field(default_factory=list)
    valid: bool = True

    @property
    def asm(self) -> str:
        return self.mnemonic + (" " + ", ".join(self.operands) if self.operands else "")


def _reg(number: int) -> str:
    return ABI_NAMES[number]


def _split(word: int) -> dict[str, int]:
    return {
        "opcode": word & 0x7F,
        "rd": (word >> 7) & 0x1F,
        "funct3": (word >> 12) & 0x7,
        "rs1": (word >> 15) & 0x1F,
        "rs2": (word >> 20) & 0x1F,
        "funct7": (word >> 25) & 0x7F,
    }


def _imm_i(word: int) -> int:
    return sign_extend(word >> 20, 12)


def _imm_s(word: int) -> int:
    return sign_extend(((word >> 25) << 5) | ((word >> 7) & 0x1F), 12)


def _imm_b(word: int) -> int:
    value = (
        (((word >> 31) & 1) << 12)
        | (((word >> 7) & 1) << 11)
        | (((word >> 25) & 0x3F) << 5)
        | (((word >> 8) & 0xF) << 1)
    )
    return sign_extend(value, 13)


def _imm_j(word: int) -> int:
    value = (
        (((word >> 31) & 1) << 20)
        | (((word >> 12) & 0xFF) << 12)
        | (((word >> 20) & 1) << 11)
        | (((word >> 21) & 0x3FF) << 1)
    )
    return sign_extend(value, 21)


def _bits(value: int, width: int) -> str:
    return format(value, f"0{width}b")


def _target_text(pc: int | None, offset: int) -> tuple[str, int | None]:
    if pc is None:
        return (f".+{offset}" if offset >= 0 else f".{offset}"), None
    target = (pc + offset) & MASK32
    return _hex32(target), target


def _illegal(word: int, reason: str) -> _Insn:
    parts = _split(word)
    fields: dict[str, Any] = {
        "opcode": _bits(parts["opcode"], 7),
        "rd": parts["rd"],
        "funct3": _bits(parts["funct3"], 3),
        "rs1": parts["rs1"],
        "rs2": parts["rs2"],
        "funct7": _bits(parts["funct7"], 7),
        "imm_i": _imm_i(word),
    }
    kind = _OPCODE_NAMES.get(parts["opcode"])
    if kind:
        fields["opcode_name"] = kind
    return _Insn("unknown", (), "", "?", "无法识别：这不是 RV32IM/Zicsr/Zifencei/特权/位操作扩展中的合法编码。",
                 fields, notes=[reason], valid=False)


# ---------------------------------------------------------------------------
# Base integer ISA
# ---------------------------------------------------------------------------

def _decode_lui_auipc(word: int, pc: int | None) -> _Insn:
    parts = _split(word)
    rd = _reg(parts["rd"])
    upper = word >> 12
    value = (upper << 12) & MASK32
    fields = {"opcode": _bits(parts["opcode"], 7), "rd": parts["rd"], "imm": sign_extend(value, 32)}
    if parts["opcode"] == 0b0110111:
        sem = f"{rd} ← {_hex32(value)}（立即数 0x{upper:x} 左移 12 位，低 12 位为 0）"
        return _Insn("lui", (rd, f"0x{upper:x}"), "RV32I", "U", sem, fields, imm=sign_extend(value, 32))
    if pc is None:
        sem = f"{rd} ← pc + {_hex32(value)}（本条指令地址加上 0x{upper:x} << 12）"
    else:
        sem = f"{rd} ← pc + {_hex32(value)} = {_hex32(pc + value)}"
    return _Insn("auipc", (rd, f"0x{upper:x}"), "RV32I", "U", sem, fields, imm=sign_extend(value, 32))


def _decode_jal(word: int, pc: int | None) -> _Insn:
    parts = _split(word)
    rd_n = parts["rd"]
    rd = _reg(rd_n)
    offset = _imm_j(word)
    text, target = _target_text(pc, offset)
    fields = {"opcode": _bits(parts["opcode"], 7), "rd": rd_n, "imm": offset}
    if rd_n == 0:
        sem = f"跳转到 {text}（pc{offset:+d}），不保存返回地址"
        alias = f"j {text}"
    else:
        sem = f"{rd} ← pc + 4；跳转到 {text}（pc{offset:+d}）"
        alias = f"jal {text}" if rd_n == 1 else None
    insn = _Insn("jal", (rd, text), "RV32I", "J", sem, fields, imm=offset, target=target, alias=alias)
    if offset & 0x2:
        insn.notes.append("跳转目标不是 4 字节对齐：不支持 C 扩展的 CPU 会触发指令地址未对齐异常。")
    return insn


def _decode_jalr(word: int, pc: int | None) -> _Insn:
    parts = _split(word)
    if parts["funct3"] != 0:
        return _illegal(word, "JALR 的 funct3 必须为 000。")
    rd_n, rs1_n = parts["rd"], parts["rs1"]
    rd, rs1 = _reg(rd_n), _reg(rs1_n)
    imm = _imm_i(word)
    fields = {"opcode": _bits(parts["opcode"], 7), "rd": rd_n, "funct3": "000", "rs1": rs1_n, "imm": imm}
    alias: str | None = None
    if rd_n == 0 and imm == 0 and rs1_n == 1:
        alias = "ret"
    elif rd_n == 0:
        alias = f"jr {rs1}" if imm == 0 else f"jr {imm}({rs1})"
    elif rd_n == 1:
        alias = f"jalr {rs1}" if imm == 0 else f"jalr {imm}({rs1})"
    dest = f"({rs1} + {imm}) & ~1" if imm else f"{rs1} & ~1"
    if rd_n == 0:
        sem = f"跳转到 {dest}，不保存返回地址" + ("（函数返回）" if alias == "ret" else "")
    else:
        sem = f"{rd} ← pc + 4；跳转到 {dest}"
    return _Insn("jalr", (rd, f"{imm}({rs1})"), "RV32I", "I", sem, fields, imm=imm, alias=alias)


_BRANCHES = {
    0b000: ("beq", "==", ""),
    0b001: ("bne", "!=", ""),
    0b100: ("blt", "<", "（有符号比较）"),
    0b101: ("bge", ">=", "（有符号比较）"),
    0b110: ("bltu", "<", "（无符号比较）"),
    0b111: ("bgeu", ">=", "（无符号比较）"),
}


def _decode_branch(word: int, pc: int | None) -> _Insn:
    parts = _split(word)
    entry = _BRANCHES.get(parts["funct3"])
    if entry is None:
        return _illegal(word, "BRANCH 的 funct3=010/011 未定义。")
    name, op, kind = entry
    rs1_n, rs2_n = parts["rs1"], parts["rs2"]
    rs1, rs2 = _reg(rs1_n), _reg(rs2_n)
    offset = _imm_b(word)
    text, target = _target_text(pc, offset)
    fields = {"opcode": _bits(parts["opcode"], 7), "funct3": _bits(parts["funct3"], 3),
              "rs1": rs1_n, "rs2": rs2_n, "imm": offset}
    alias: str | None = None
    if name == "beq" and rs2_n == 0:
        alias = f"beqz {rs1}, {text}"
    elif name == "bne" and rs2_n == 0:
        alias = f"bnez {rs1}, {text}"
    elif name == "bge" and rs1_n == 0:
        alias = f"blez {rs2}, {text}"
    elif name == "blt" and rs1_n == 0:
        alias = f"bgtz {rs2}, {text}"
    elif name == "bge" and rs2_n == 0:
        alias = f"bgez {rs1}, {text}"
    elif name == "blt" and rs2_n == 0:
        alias = f"bltz {rs1}, {text}"
    sem = f"若 {rs1} {op} {rs2}{kind}则跳转到 {text}（pc{offset:+d}），否则执行下一条"
    insn = _Insn(name, (rs1, rs2, text), "RV32I", "B", sem, fields, imm=offset, target=target, alias=alias)
    if offset & 0x2:
        insn.notes.append("跳转目标不是 4 字节对齐：不支持 C 扩展的 CPU 会触发指令地址未对齐异常。")
    return insn


_LOADS = {
    0b000: ("lb", "sext(mem8[{a}])（读 1 字节，符号扩展到 32 位）"),
    0b001: ("lh", "sext(mem16[{a}])（读 2 字节，符号扩展到 32 位）"),
    0b010: ("lw", "mem32[{a}]（读 4 字节）"),
    0b100: ("lbu", "zext(mem8[{a}])（读 1 字节，零扩展到 32 位）"),
    0b101: ("lhu", "zext(mem16[{a}])（读 2 字节，零扩展到 32 位）"),
}
_STORES = {
    0b000: ("sb", "mem8[{a}] ← {r}[7:0]（写 1 字节）"),
    0b001: ("sh", "mem16[{a}] ← {r}[15:0]（写 2 字节）"),
    0b010: ("sw", "mem32[{a}] ← {r}（写 4 字节）"),
}


def _address_text(rs1: str, imm: int) -> str:
    if imm == 0:
        return rs1
    return f"{rs1} + {imm}" if imm > 0 else f"{rs1} - {-imm}"


def _decode_load(word: int) -> _Insn:
    parts = _split(word)
    entry = _LOADS.get(parts["funct3"])
    if entry is None:
        rv64 = {0b011: "ld", 0b110: "lwu"}.get(parts["funct3"])
        reason = f"{rv64} 是 RV64 才有的指令，RV32 中非法。" if rv64 else "LOAD 的 funct3=111 未定义。"
        return _illegal(word, reason)
    name, template = entry
    rd, rs1 = _reg(parts["rd"]), _reg(parts["rs1"])
    imm = _imm_i(word)
    fields = {"opcode": _bits(parts["opcode"], 7), "rd": parts["rd"], "funct3": _bits(parts["funct3"], 3),
              "rs1": parts["rs1"], "imm": imm}
    sem = f"{rd} ← " + template.format(a=_address_text(rs1, imm))
    insn = _Insn(name, (rd, f"{imm}({rs1})"), "RV32I", "I", sem, fields, imm=imm)
    if parts["rd"] == 0:
        insn.notes.append("rd 为 x0：读出的数据被丢弃（访存仍会发生）。")
    return insn


def _decode_store(word: int) -> _Insn:
    parts = _split(word)
    entry = _STORES.get(parts["funct3"])
    if entry is None:
        reason = "sd 是 RV64 才有的指令，RV32 中非法。" if parts["funct3"] == 0b011 else "STORE 的 funct3 未定义。"
        return _illegal(word, reason)
    name, template = entry
    rs1, rs2 = _reg(parts["rs1"]), _reg(parts["rs2"])
    imm = _imm_s(word)
    fields = {"opcode": _bits(parts["opcode"], 7), "funct3": _bits(parts["funct3"], 3),
              "rs1": parts["rs1"], "rs2": parts["rs2"], "imm": imm}
    sem = template.format(a=_address_text(rs1, imm), r=rs2)
    return _Insn(name, (rs2, f"{imm}({rs1})"), "RV32I", "S", sem, fields, imm=imm)


_OP_IMM = {
    0b000: ("addi", "{rd} ← {rs1} + {imm}"),
    0b010: ("slti", "{rd} ← ({rs1} < {imm}) ? 1 : 0（有符号比较）"),
    0b011: ("sltiu", "{rd} ← ({rs1} < {uimm}) ? 1 : 0（立即数符号扩展后按无符号比较）"),
    0b100: ("xori", "{rd} ← {rs1} ^ {himm}"),
    0b110: ("ori", "{rd} ← {rs1} | {himm}"),
    0b111: ("andi", "{rd} ← {rs1} & {himm}"),
}


def _decode_op_imm(word: int, version: BitmanipVersion) -> _Insn:
    parts = _split(word)
    funct3 = parts["funct3"]
    rd_n, rs1_n = parts["rd"], parts["rs1"]
    rd, rs1 = _reg(rd_n), _reg(rs1_n)
    if funct3 in (0b001, 0b101):
        return _decode_shift_imm(word, version)
    name, template = _OP_IMM[funct3]
    imm = _imm_i(word)
    fields = {"opcode": _bits(parts["opcode"], 7), "rd": rd_n, "funct3": _bits(funct3, 3), "rs1": rs1_n, "imm": imm}
    sem = template.format(rd=rd, rs1=rs1, imm=imm, uimm=_hex32(imm), himm=_hex32(imm))
    alias: str | None = None
    if name == "addi":
        if rd_n == 0 and rs1_n == 0 and imm == 0:
            alias, sem = "nop", "空操作（addi zero, zero, 0）"
        elif rs1_n == 0:
            alias, sem = f"li {rd}, {imm}", f"{rd} ← {imm}（{_hex32(imm)}）"
        elif imm == 0:
            alias, sem = f"mv {rd}, {rs1}", f"{rd} ← {rs1}"
    elif name == "sltiu" and imm == 1:
        alias, sem = f"seqz {rd}, {rs1}", f"{rd} ← ({rs1} == 0) ? 1 : 0"
    elif name == "xori" and imm == -1:
        alias, sem = f"not {rd}, {rs1}", f"{rd} ← ~{rs1}（按位取反）"
    elif name == "andi" and imm == 255:
        alias, sem = f"zext.b {rd}, {rs1}", f"{rd} ← {rs1} & 0xff（零扩展低 8 位）"
    insn = _Insn(name, (rd, rs1, str(imm)), "RV32I", "I", sem, fields, imm=imm, alias=alias)
    if rd_n == 0 and alias != "nop":
        insn.notes.append("rd 为 x0：结果被丢弃，这条指令相当于空操作（HINT）。")
    return insn


def _decode_op(word: int, version: BitmanipVersion) -> _Insn:
    parts = _split(word)
    funct7, funct3 = parts["funct7"], parts["funct3"]
    if funct7 in (0b0000000, 0b0100000) and (funct7, funct3) in _BASE_OP:
        return _base_op(word)
    if funct7 == 0b0000001:
        return _m_op(word)
    return _decode_bitmanip_op(word, version)


_BASE_OP = {
    (0b0000000, 0b000): ("add", "{rd} ← {rs1} + {rs2}"),
    (0b0100000, 0b000): ("sub", "{rd} ← {rs1} - {rs2}"),
    (0b0000000, 0b001): ("sll", "{rd} ← {rs1} << ({rs2} & 31)"),
    (0b0000000, 0b010): ("slt", "{rd} ← ({rs1} < {rs2}) ? 1 : 0（有符号比较）"),
    (0b0000000, 0b011): ("sltu", "{rd} ← ({rs1} < {rs2}) ? 1 : 0（无符号比较）"),
    (0b0000000, 0b100): ("xor", "{rd} ← {rs1} ^ {rs2}"),
    (0b0000000, 0b101): ("srl", "{rd} ← {rs1} >> ({rs2} & 31)（逻辑右移，高位补 0）"),
    (0b0100000, 0b101): ("sra", "{rd} ← {rs1} >>> ({rs2} & 31)（算术右移，高位补符号位）"),
    (0b0000000, 0b110): ("or", "{rd} ← {rs1} | {rs2}"),
    (0b0000000, 0b111): ("and", "{rd} ← {rs1} & {rs2}"),
}

_M_OP = {
    0b000: ("mul", "{rd} ← ({rs1} × {rs2}) 的低 32 位"),
    0b001: ("mulh", "{rd} ← ({rs1} × {rs2}) 的高 32 位（有符号 × 有符号）"),
    0b010: ("mulhsu", "{rd} ← ({rs1} × {rs2}) 的高 32 位（有符号 × 无符号）"),
    0b011: ("mulhu", "{rd} ← ({rs1} × {rs2}) 的高 32 位（无符号 × 无符号）"),
    0b100: ("div", "{rd} ← {rs1} ÷ {rs2}（有符号，向零取整；除数为 0 时结果为 -1）"),
    0b101: ("divu", "{rd} ← {rs1} ÷ {rs2}（无符号；除数为 0 时结果为 0xffffffff）"),
    0b110: ("rem", "{rd} ← {rs1} % {rs2}（有符号，余数与被除数同号；除数为 0 时结果为 {rs1}）"),
    0b111: ("remu", "{rd} ← {rs1} % {rs2}（无符号；除数为 0 时结果为 {rs1}）"),
}


def _r_fields(word: int) -> dict[str, Any]:
    parts = _split(word)
    return {
        "opcode": _bits(parts["opcode"], 7), "rd": parts["rd"], "funct3": _bits(parts["funct3"], 3),
        "rs1": parts["rs1"], "rs2": parts["rs2"], "funct7": _bits(parts["funct7"], 7),
    }


def _rrr(word: int) -> tuple[str, str, str]:
    parts = _split(word)
    return _reg(parts["rd"]), _reg(parts["rs1"]), _reg(parts["rs2"])


def _base_op(word: int) -> _Insn:
    parts = _split(word)
    name, template = _BASE_OP[(parts["funct7"], parts["funct3"])]
    rd, rs1, rs2 = _rrr(word)
    sem = template.format(rd=rd, rs1=rs1, rs2=rs2)
    alias: str | None = None
    if name == "sub" and parts["rs1"] == 0:
        alias, sem = f"neg {rd}, {rs2}", f"{rd} ← -{rs2}"
    elif name == "slt" and parts["rs2"] == 0:
        alias, sem = f"sltz {rd}, {rs1}", f"{rd} ← ({rs1} < 0) ? 1 : 0"
    elif name == "slt" and parts["rs1"] == 0:
        alias, sem = f"sgtz {rd}, {rs2}", f"{rd} ← ({rs2} > 0) ? 1 : 0"
    elif name == "sltu" and parts["rs1"] == 0:
        alias, sem = f"snez {rd}, {rs2}", f"{rd} ← ({rs2} != 0) ? 1 : 0"
    insn = _Insn(name, (rd, rs1, rs2), "RV32I", "R", sem, _r_fields(word), alias=alias)
    if parts["rd"] == 0:
        insn.notes.append("rd 为 x0：结果被丢弃，这条指令相当于空操作（HINT）。")
    return insn


def _m_op(word: int) -> _Insn:
    parts = _split(word)
    name, template = _M_OP[parts["funct3"]]
    rd, rs1, rs2 = _rrr(word)
    return _Insn(name, (rd, rs1, rs2), "M", "R", template.format(rd=rd, rs1=rs1, rs2=rs2), _r_fields(word))


# ---------------------------------------------------------------------------
# Bit manipulation (B 0.92 draft and ratified 1.0)
# ---------------------------------------------------------------------------

_BM_SEM: dict[str, str] = {
    "andn": "{rd} ← {rs1} & ~{rs2}",
    "orn": "{rd} ← {rs1} | ~{rs2}",
    "xnor": "{rd} ← ~({rs1} ^ {rs2})",
    "slo": "{rd} ← ~(~{rs1} << ({rs2} & 31))（左移，低位补 1）",
    "sro": "{rd} ← ~(~{rs1} >> ({rs2} & 31))（右移，高位补 1）",
    "rol": "{rd} ← {rs1} 循环左移 ({rs2} & 31) 位",
    "ror": "{rd} ← {rs1} 循环右移 ({rs2} & 31) 位",
    "sbclr": "{rd} ← {rs1} & ~(1 << ({rs2} & 31))（清除一位）",
    "bclr": "{rd} ← {rs1} & ~(1 << ({rs2} & 31))（清除一位）",
    "sbset": "{rd} ← {rs1} | (1 << ({rs2} & 31))（置位一位）",
    "bset": "{rd} ← {rs1} | (1 << ({rs2} & 31))（置位一位）",
    "sbinv": "{rd} ← {rs1} ^ (1 << ({rs2} & 31))（翻转一位）",
    "binv": "{rd} ← {rs1} ^ (1 << ({rs2} & 31))（翻转一位）",
    "sbext": "{rd} ← ({rs1} >> ({rs2} & 31)) & 1（取出一位）",
    "bext.1.0": "{rd} ← ({rs1} >> ({rs2} & 31)) & 1（取出一位）",
    "gorc": "{rd} ← 通用或合并（gorc）：按 {rs2}[4:0] 的各位在相应粒度上把相邻位/组“或”在一起",
    "grev": "{rd} ← 通用位反转（grev）：按 {rs2}[4:0] 的各位在相应粒度上交换相邻位/组",
    "clmul": "{rd} ← {rs1} 与 {rs2} 的无进位乘积（部分积用异或累加）的低 32 位",
    "clmulh": "{rd} ← {rs1} 与 {rs2} 的无进位乘积的高 32 位",
    "clmulr": "{rd} ← {rs1} 与 {rs2} 的无进位乘积的第 62..31 位（反转乘积）",
    "min": "{rd} ← min({rs1}, {rs2})（有符号比较取较小值）",
    "max": "{rd} ← max({rs1}, {rs2})（有符号比较取较大值）",
    "minu": "{rd} ← minu({rs1}, {rs2})（无符号比较取较小值）",
    "maxu": "{rd} ← maxu({rs1}, {rs2})（无符号比较取较大值）",
    "shfl": "{rd} ← 按 {rs2}[3:0] 对 {rs1} 做位交织（shuffle）",
    "unshfl": "{rd} ← 按 {rs2}[3:0] 对 {rs1} 做位解交织（unshuffle）",
    "bdep": "{rd} ← 把 {rs1} 的低位依次放到 {rs2} 中为 1 的位置上（bit deposit），其余位为 0",
    "bext.0.92": "{rd} ← 把 {rs1} 中 {rs2} 为 1 的位置上的位依次压缩到低位（bit extract）",
    "pack": "{rd} ← {{{rs2}[15:0], {rs1}[15:0]}}（{rs2} 的低半字放高 16 位，{rs1} 的低半字放低 16 位）",
    "packu": "{rd} ← {{{rs2}[31:16], {rs1}[31:16]}}（两个高半字拼接）",
    "packh": "{rd} ← {{16'b0, {rs2}[7:0], {rs1}[7:0]}}",
    "zext.h": "{rd} ← {{16'b0, {rs1}[15:0]}}（零扩展低半字）",
    "bfp": "{rd} ← 位域放置（bfp）：按 {rs2} 给出的长度与偏移，把 {rs2} 的低位放进 {rs1} 的位域",
    "sh1add": "{rd} ← ({rs1} << 1) + {rs2}",
    "sh2add": "{rd} ← ({rs1} << 2) + {rs2}",
    "sh3add": "{rd} ← ({rs1} << 3) + {rs2}",
    "xperm4": "{rd} ← 以 {rs2} 的每 4 位为下标查 {rs1} 的半字节表（越界为 0）",
    "xperm8": "{rd} ← 以 {rs2} 的每个字节为下标查 {rs1} 的字节表（越界为 0）",
    "clz": "{rd} ← {rs1} 的前导零个数（{rs1} 为 0 时结果为 32）",
    "ctz": "{rd} ← {rs1} 的末尾零个数（{rs1} 为 0 时结果为 32）",
    "pcnt": "{rd} ← {rs1} 中 1 的个数",
    "cpop": "{rd} ← {rs1} 中 1 的个数",
    "sext.b": "{rd} ← sext({rs1}[7:0])（低 8 位符号扩展）",
    "sext.h": "{rd} ← sext({rs1}[15:0])（低 16 位符号扩展）",
    "crc32.b": "{rd} ← 对 {rs1} 做 8 轮 CRC-32 更新",
    "crc32.h": "{rd} ← 对 {rs1} 做 16 轮 CRC-32 更新",
    "crc32.w": "{rd} ← 对 {rs1} 做 32 轮 CRC-32 更新",
    "crc32c.b": "{rd} ← 对 {rs1} 做 8 轮 CRC-32C 更新",
    "crc32c.h": "{rd} ← 对 {rs1} 做 16 轮 CRC-32C 更新",
    "crc32c.w": "{rd} ← 对 {rs1} 做 32 轮 CRC-32C 更新",
    "sloi": "{rd} ← ~(~{rs1} << {imm})（左移 {imm} 位，低位补 1）",
    "sroi": "{rd} ← ~(~{rs1} >> {imm})（右移 {imm} 位，高位补 1）",
    "rori": "{rd} ← {rs1} 循环右移 {imm} 位",
    "sbclri": "{rd} ← {rs1} & ~(1 << {imm})（清除第 {imm} 位）",
    "bclri": "{rd} ← {rs1} & ~(1 << {imm})（清除第 {imm} 位）",
    "sbseti": "{rd} ← {rs1} | (1 << {imm})（置位第 {imm} 位）",
    "bseti": "{rd} ← {rs1} | (1 << {imm})（置位第 {imm} 位）",
    "sbinvi": "{rd} ← {rs1} ^ (1 << {imm})（翻转第 {imm} 位）",
    "binvi": "{rd} ← {rs1} ^ (1 << {imm})（翻转第 {imm} 位）",
    "sbexti": "{rd} ← ({rs1} >> {imm}) & 1（取出第 {imm} 位）",
    "bexti": "{rd} ← ({rs1} >> {imm}) & 1（取出第 {imm} 位）",
    "grevi": "{rd} ← 通用位反转（grevi，控制字 {imm}）",
    "gorci": "{rd} ← 通用或合并（gorci，控制字 {imm}）",
    "shfli": "{rd} ← 位交织（shfli，控制字 {imm}）",
    "unshfli": "{rd} ← 位解交织（unshfli，控制字 {imm}）",
    "rev8": "{rd} ← {rs1} 的字节序反转（字节 3,2,1,0 → 0,1,2,3）",
    "orc.b": "{rd} 的每个字节 ← {rs1} 对应字节非 0 时为 0xff，否则为 0x00",
    "brev8": "{rd} ← {rs1} 每个字节内部的位顺序反转",
    "zip": "{rd} ← 把 {rs1} 的低半字与高半字的各位交错排列（zip）",
    "unzip": "{rd} ← 把 {rs1} 的偶数位收集到低半字、奇数位收集到高半字（unzip）",
    "cmix": "{rd} ← ({rs1} & {rs2}) | ({rs3} & ~{rs2})（按 {rs2} 逐位选择）",
    "cmov": "{rd} ← ({rs2} != 0) ? {rs1} : {rs3}",
    "fsl": "{rd} ← 漏斗左移：把 {{{rs1}, {rs3}}} 视为 64 位左移 ({rs2} & 63) 位后取高 32 位",
    "fsr": "{rd} ← 漏斗右移：把 {{{rs3}, {rs1}}} 视为 64 位右移 ({rs2} & 63) 位后取低 32 位",
    "fsri": "{rd} ← 漏斗右移：把 {{{rs3}, {rs1}}} 视为 64 位右移 {imm} 位后取低 32 位",
}

# (funct7, funct3) -> (mnemonic, sub-extension) for the OP major opcode.
_BM_OP: dict[BitmanipVersion, dict[tuple[int, int], tuple[str, str]]] = {
    "0.92": {
        (0b0100000, 0b111): ("andn", "Zbb"),
        (0b0100000, 0b110): ("orn", "Zbb"),
        (0b0100000, 0b100): ("xnor", "Zbb"),
        (0b0010000, 0b001): ("slo", "Zbb"),
        (0b0010000, 0b101): ("sro", "Zbb"),
        (0b0110000, 0b001): ("rol", "Zbb"),
        (0b0110000, 0b101): ("ror", "Zbb"),
        (0b0100100, 0b001): ("sbclr", "Zbs"),
        (0b0010100, 0b001): ("sbset", "Zbs"),
        (0b0110100, 0b001): ("sbinv", "Zbs"),
        (0b0100100, 0b101): ("sbext", "Zbs"),
        (0b0010100, 0b101): ("gorc", "Zbp"),
        (0b0110100, 0b101): ("grev", "Zbp"),
        (0b0000101, 0b001): ("clmul", "Zbc"),
        (0b0000101, 0b010): ("clmulr", "Zbc"),
        (0b0000101, 0b011): ("clmulh", "Zbc"),
        (0b0000101, 0b100): ("min", "Zbb"),
        (0b0000101, 0b101): ("max", "Zbb"),
        (0b0000101, 0b110): ("minu", "Zbb"),
        (0b0000101, 0b111): ("maxu", "Zbb"),
        (0b0000100, 0b001): ("shfl", "Zbp"),
        (0b0000100, 0b101): ("unshfl", "Zbp"),
        (0b0100100, 0b110): ("bdep", "Zbe"),
        (0b0000100, 0b110): ("bext", "Zbe"),
        (0b0000100, 0b100): ("pack", "Zbb"),
        (0b0100100, 0b100): ("packu", "Zbb"),
        (0b0000100, 0b111): ("packh", "Zbb"),
        (0b0100100, 0b111): ("bfp", "Zbf"),
    },
    "1.0": {
        (0b0100000, 0b111): ("andn", "Zbb"),
        (0b0100000, 0b110): ("orn", "Zbb"),
        (0b0100000, 0b100): ("xnor", "Zbb"),
        (0b0010000, 0b010): ("sh1add", "Zba"),
        (0b0010000, 0b100): ("sh2add", "Zba"),
        (0b0010000, 0b110): ("sh3add", "Zba"),
        (0b0110000, 0b001): ("rol", "Zbb"),
        (0b0110000, 0b101): ("ror", "Zbb"),
        (0b0100100, 0b001): ("bclr", "Zbs"),
        (0b0010100, 0b001): ("bset", "Zbs"),
        (0b0110100, 0b001): ("binv", "Zbs"),
        (0b0100100, 0b101): ("bext", "Zbs"),
        (0b0000101, 0b001): ("clmul", "Zbc"),
        (0b0000101, 0b010): ("clmulr", "Zbc"),
        (0b0000101, 0b011): ("clmulh", "Zbc"),
        (0b0000101, 0b100): ("min", "Zbb"),
        (0b0000101, 0b101): ("minu", "Zbb"),
        (0b0000101, 0b110): ("max", "Zbb"),
        (0b0000101, 0b111): ("maxu", "Zbb"),
        (0b0000100, 0b100): ("pack", "Zbkb"),
        (0b0000100, 0b111): ("packh", "Zbkb"),
        (0b0010100, 0b010): ("xperm4", "Zbkx"),
        (0b0010100, 0b100): ("xperm8", "Zbkx"),
    },
}

# 0.92 unary instructions: funct7 0110000, funct3 001, OP-IMM, selector in rs2.
_BM_UNARY: dict[BitmanipVersion, dict[int, tuple[str, str]]] = {
    "0.92": {
        0b00000: ("clz", "Zbb"), 0b00001: ("ctz", "Zbb"), 0b00010: ("pcnt", "Zbb"),
        0b00100: ("sext.b", "Zbb"), 0b00101: ("sext.h", "Zbb"),
        0b10000: ("crc32.b", "Zbr"), 0b10001: ("crc32.h", "Zbr"), 0b10010: ("crc32.w", "Zbr"),
        0b11000: ("crc32c.b", "Zbr"), 0b11001: ("crc32c.h", "Zbr"), 0b11010: ("crc32c.w", "Zbr"),
    },
    "1.0": {
        0b00000: ("clz", "Zbb"), 0b00001: ("ctz", "Zbb"), 0b00010: ("cpop", "Zbb"),
        0b00100: ("sext.b", "Zbb"), 0b00101: ("sext.h", "Zbb"),
    },
}
_RV64_ONLY_UNARY = {0b00011: "bmatflip", 0b10011: "crc32.d", 0b11011: "crc32c.d"}

# Immediate forms: (funct3, funct7) -> (mnemonic, sub-extension); RV32 shamt is bits 24:20.
_BM_SHIFT_IMM: dict[BitmanipVersion, dict[tuple[int, int], tuple[str, str]]] = {
    "0.92": {
        (0b001, 0b0010000): ("sloi", "Zbb"),
        (0b001, 0b0100100): ("sbclri", "Zbs"),
        (0b001, 0b0010100): ("sbseti", "Zbs"),
        (0b001, 0b0110100): ("sbinvi", "Zbs"),
        (0b101, 0b0010000): ("sroi", "Zbb"),
        (0b101, 0b0110000): ("rori", "Zbb"),
        (0b101, 0b0100100): ("sbexti", "Zbs"),
        (0b101, 0b0110100): ("grevi", "Zbp"),
        (0b101, 0b0010100): ("gorci", "Zbp"),
    },
    "1.0": {
        (0b001, 0b0100100): ("bclri", "Zbs"),
        (0b001, 0b0010100): ("bseti", "Zbs"),
        (0b001, 0b0110100): ("binvi", "Zbs"),
        (0b101, 0b0110000): ("rori", "Zbb"),
        (0b101, 0b0100100): ("bexti", "Zbs"),
    },
}
# Ratified single-encoding instructions inside the grevi/gorci/shfli spaces (RV32).
_RATIFIED_FIXED_IMM = {
    (0b101, 0b0110100, 24): ("rev8", "Zbb"),
    (0b101, 0b0110100, 7): ("brev8", "Zbkb"),
    (0b101, 0b0010100, 7): ("orc.b", "Zbb"),
    (0b001, 0b0000100, 15): ("zip", "Zbkb"),
    (0b101, 0b0000100, 15): ("unzip", "Zbkb"),
}
# 0.92 pseudo-instructions for common control words (RV32).
_GREVI_ALIAS = {31: "rev", 24: "rev8", 16: "rev16", 7: "rev.b", 8: "rev8.h", 15: "rev.h", 1: "rev.p"}
_GORCI_ALIAS = {31: "orc", 24: "orc8", 16: "orc16", 7: "orc.b", 8: "orc8.h", 15: "orc.h", 1: "orc.p"}
_SHFLI_ALIAS = {15: "zip", 8: "zip8", 12: "zip4", 14: "zip2", 1: "zip.n", 3: "zip.b", 7: "zip.h"}
_UNSHFLI_ALIAS = {15: "unzip", 8: "unzip8", 12: "unzip4", 14: "unzip2", 1: "unzip.n", 3: "unzip.b", 7: "unzip.h"}

# Encodings where the two versions only rename the instruction.
_SAME_MEANING = {
    frozenset(("pcnt", "cpop")), frozenset(("sbclr", "bclr")), frozenset(("sbset", "bset")),
    frozenset(("sbinv", "binv")), frozenset(("sbext", "bext")), frozenset(("sbclri", "bclri")),
    frozenset(("sbseti", "bseti")), frozenset(("sbinvi", "binvi")), frozenset(("sbexti", "bexti")),
    frozenset(("grevi", "rev8")), frozenset(("grevi", "brev8")), frozenset(("gorci", "orc.b")),
    frozenset(("shfli", "zip")), frozenset(("unshfli", "unzip")), frozenset(("pack", "zext.h")),
}


def _ext_label(version: BitmanipVersion, sub: str) -> str:
    return f"B 0.92 ({sub})" if version == "0.92" else sub


def _bm_r(word: int, name: str, sub: str, version: BitmanipVersion, sem_key: str | None = None) -> _Insn:
    rd, rs1, rs2 = _rrr(word)
    template = _BM_SEM[sem_key or name]
    sem = template.format(rd=rd, rs1=rs1, rs2=rs2)
    insn = _Insn(name, (rd, rs1, rs2), _ext_label(version, sub), "R", sem, _r_fields(word))
    return insn


def _decode_bitmanip_op(word: int, version: BitmanipVersion) -> _Insn:
    parts = _split(word)
    funct7, funct3 = parts["funct7"], parts["funct3"]
    if version == "0.92" and (funct7 >> 1) & 1 and funct3 in (0b001, 0b101):
        return _ternary(word)
    entry = _BM_OP[version].get((funct7, funct3))
    if entry is None:
        return _illegal(word, "OP 指令中没有这个 funct7/funct3 组合（RV32I、M 与所选版本的位操作扩展都不包含它）。")
    name, sub = entry
    if name == "bext":
        insn = _bm_r(word, name, sub, version, f"bext.{version}")
    elif name == "pack" and parts["rs2"] == 0:
        rd, rs1 = _reg(parts["rd"]), _reg(parts["rs1"])
        if version == "1.0":
            return _Insn("zext.h", (rd, rs1), "Zbb", "R", _BM_SEM["zext.h"].format(rd=rd, rs1=rs1), _r_fields(word))
        insn = _bm_r(word, name, sub, version)
        insn.alias = f"zext.h {rd}, {rs1}"
        insn.semantics_zh = _BM_SEM["zext.h"].format(rd=rd, rs1=rs1)
    else:
        insn = _bm_r(word, name, sub, version)
    return insn


def _ternary(word: int) -> _Insn:
    parts = _split(word)
    rs3_n = (word >> 27) & 0x1F
    funct2 = (word >> 25) & 0x3
    name = {(0b11, 0b001): "cmix", (0b11, 0b101): "cmov", (0b10, 0b001): "fsl", (0b10, 0b101): "fsr"}[
        (funct2, parts["funct3"])
    ]
    rd, rs1, rs2 = _rrr(word)
    rs3 = _reg(rs3_n)
    operands = (rd, rs2, rs1, rs3) if name in ("cmix", "cmov") else (rd, rs1, rs3, rs2)
    fields = {"opcode": _bits(parts["opcode"], 7), "rd": parts["rd"], "funct3": _bits(parts["funct3"], 3),
              "rs1": parts["rs1"], "rs2": parts["rs2"], "rs3": rs3_n, "funct2": _bits(funct2, 2)}
    sem = _BM_SEM[name].format(rd=rd, rs1=rs1, rs2=rs2, rs3=rs3)
    return _Insn(name, operands, _ext_label("0.92", "Zbt"), "R4", sem, fields)


def _decode_shift_imm(word: int, version: BitmanipVersion) -> _Insn:
    parts = _split(word)
    funct3, funct7 = parts["funct3"], parts["funct7"]
    rd_n, rs1_n = parts["rd"], parts["rs1"]
    rd, rs1 = _reg(rd_n), _reg(rs1_n)
    shamt = (word >> 20) & 0x1F
    fields = {"opcode": _bits(parts["opcode"], 7), "rd": rd_n, "funct3": _bits(funct3, 3), "rs1": rs1_n,
              "shamt": shamt, "funct7": _bits(funct7, 7)}
    base = {(0b001, 0b0000000): ("slli", "{rd} ← {rs1} << {imm}"),
            (0b101, 0b0000000): ("srli", "{rd} ← {rs1} >> {imm}（逻辑右移，高位补 0）"),
            (0b101, 0b0100000): ("srai", "{rd} ← {rs1} >>> {imm}（算术右移，高位补符号位）")}
    if (funct3, funct7) in base:
        name, template = base[(funct3, funct7)]
        insn = _Insn(name, (rd, rs1, f"0x{shamt:x}"), "RV32I", "I", template.format(rd=rd, rs1=rs1, imm=shamt),
                     fields, imm=shamt)
        if rd_n == 0:
            insn.notes.append("rd 为 x0：结果被丢弃，这条指令相当于空操作（HINT）。")
        return insn
    if (funct3, funct7) in ((0b001, 0b0000001), (0b101, 0b0000001), (0b101, 0b0100001)):
        return _illegal(word, "移位量第 5 位为 1：RV32 的 slli/srli/srai 只有 5 位移位量（这是 RV64 编码）。")
    if funct3 == 0b001 and funct7 == 0b0110000:
        table = _BM_UNARY[version]
        entry = table.get(parts["rs2"])
        if entry is None:
            rv64 = _RV64_ONLY_UNARY.get(parts["rs2"])
            if rv64 and version == "0.92":
                return _illegal(word, f"{rv64} 只在 RV64 上定义（B 0.92）。")
            return _illegal(word, "OP-IMM 的位操作单操作数指令中没有这个选择码。")
        name, sub = entry
        unary_fields = {"opcode": _bits(parts["opcode"], 7), "rd": rd_n, "funct3": _bits(funct3, 3),
                        "rs1": rs1_n, "funct5": _bits(parts["rs2"], 5), "funct7": _bits(funct7, 7)}
        return _Insn(name, (rd, rs1), _ext_label(version, sub), "I", _BM_SEM[name].format(rd=rd, rs1=rs1),
                     unary_fields)
    fixed = _RATIFIED_FIXED_IMM.get((funct3, funct7, shamt))
    if version == "1.0" and fixed is not None:
        name, sub = fixed
        return _Insn(name, (rd, rs1), sub, "I", _BM_SEM[name].format(rd=rd, rs1=rs1), fields)
    if version == "0.92":
        if (word >> 26) & 1 and funct3 == 0b101:
            return _fsri(word)
        if funct7 >> 1 == 0b000010:
            return _shfli(word, unshuffle=funct3 == 0b101)
    entry = _BM_SHIFT_IMM[version].get((funct3, funct7))
    if entry is None:
        return _illegal(word, "OP-IMM 移位类编码中没有这个 funct7（RV32I 与所选版本的位操作扩展都不包含它）。")
    name, sub = entry
    sem = _BM_SEM[name].format(rd=rd, rs1=rs1, imm=shamt)
    insn = _Insn(name, (rd, rs1, f"0x{shamt:x}"), _ext_label(version, sub), "I", sem, fields, imm=shamt)
    aliases = {"grevi": _GREVI_ALIAS, "gorci": _GORCI_ALIAS}.get(name)
    if aliases and shamt in aliases:
        alias_name = aliases[shamt]
        insn.alias = f"{alias_name} {rd}, {rs1}"
        if alias_name in _BM_SEM:
            insn.semantics_zh = _BM_SEM[alias_name].format(rd=rd, rs1=rs1)
    return insn


def _shfli(word: int, *, unshuffle: bool) -> _Insn:
    parts = _split(word)
    rd, rs1 = _reg(parts["rd"]), _reg(parts["rs1"])
    control = (word >> 20) & 0x3F
    if control > 0xF:
        return _illegal(word, "RV32 的 shfli/unshfli 控制字只有 4 位（第 24、25 位必须为 0）。")
    name = "unshfli" if unshuffle else "shfli"
    fields = {"opcode": _bits(parts["opcode"], 7), "rd": parts["rd"], "funct3": _bits(parts["funct3"], 3),
              "rs1": parts["rs1"], "imm": control, "funct6": _bits(word >> 26, 6)}
    insn = _Insn(name, (rd, rs1, f"0x{control:x}"), _ext_label("0.92", "Zbp"), "I",
                 _BM_SEM[name].format(rd=rd, rs1=rs1, imm=control), fields, imm=control)
    aliases = _UNSHFLI_ALIAS if unshuffle else _SHFLI_ALIAS
    if control in aliases:
        insn.alias = f"{aliases[control]} {rd}, {rs1}"
    return insn


def _fsri(word: int) -> _Insn:
    parts = _split(word)
    rd, rs1 = _reg(parts["rd"]), _reg(parts["rs1"])
    rs3_n = (word >> 27) & 0x1F
    rs3 = _reg(rs3_n)
    imm = (word >> 20) & 0x3F
    if imm > 31:
        return _illegal(word, "RV32 的 fsri 移位量只有 5 位（第 25 位必须为 0）。")
    fields = {"opcode": _bits(parts["opcode"], 7), "rd": parts["rd"], "funct3": _bits(parts["funct3"], 3),
              "rs1": parts["rs1"], "rs3": rs3_n, "imm": imm}
    return _Insn("fsri", (rd, rs1, rs3, f"0x{imm:x}"), _ext_label("0.92", "Zbt"), "R4",
                 _BM_SEM["fsri"].format(rd=rd, rs1=rs1, rs3=rs3, imm=imm), fields, imm=imm)


# ---------------------------------------------------------------------------
# MISC-MEM and SYSTEM
# ---------------------------------------------------------------------------

def _fence_set(bits: int) -> str:
    text = "".join(letter for letter, mask in zip("iorw", (8, 4, 2, 1)) if bits & mask)
    return text or "0"


def _decode_misc_mem(word: int) -> _Insn:
    parts = _split(word)
    funct3 = parts["funct3"]
    if funct3 == 0b001:
        fields = {"opcode": _bits(parts["opcode"], 7), "funct3": "001", "imm": _imm_i(word),
                  "rs1": parts["rs1"], "rd": parts["rd"]}
        sem = "指令流同步：保证之后的取指能看到本 hart 之前对指令内存的写入（有指令缓存时需要刷新）"
        return _Insn("fence.i", (), "Zifencei", "I", sem, fields)
    if funct3 != 0:
        return _illegal(word, "MISC-MEM 的 funct3 只有 000（fence）和 001（fence.i）。")
    fm = (word >> 28) & 0xF
    pred = (word >> 24) & 0xF
    succ = (word >> 20) & 0xF
    fields = {"opcode": _bits(parts["opcode"], 7), "funct3": "000", "fm": _bits(fm, 4), "pred": _bits(pred, 4),
              "succ": _bits(succ, 4), "rs1": parts["rs1"], "rd": parts["rd"]}
    if fm == 0b1000 and pred == 0b0011 and succ == 0b0011:
        return _Insn("fence.tso", (), "RV32I", "I", "TSO 内存屏障（单发射顺序执行的 CPU 可以当作空操作）", fields)
    insn = _Insn("fence", (_fence_set(pred), _fence_set(succ)), "RV32I", "I",
                 f"内存屏障：之前的 {_fence_set(pred)} 访问先于之后的 {_fence_set(succ)} 访问完成"
                 "（单发射顺序执行、无缓存的 CPU 可以当作空操作）", fields)
    if fm == 0 and pred == 0b1111 and succ == 0b1111:
        insn.alias = "fence"
    elif fm == 0 and pred == 0b0001 and succ == 0:
        insn.alias = "pause"
        insn.semantics_zh = "pause 提示（Zihintpause）：自旋等待时降低功耗，可当作空操作"
    if fm not in (0, 0b1000):
        insn.notes.append("fm 字段为保留值：按规范应当作普通 fence 处理。")
    return insn


_PRIV_EXACT = {
    0x00000073: ("ecall", "RV32I", "环境调用：产生 ecall 异常（M 态 mcause=11，S 态 9，U 态 8），pc 写入 mepc"),
    0x00100073: ("ebreak", "RV32I", "断点：产生断点异常（mcause=3），pc 写入 mepc"),
    0x30200073: ("mret", "特权指令",
                 "从 M 态陷入处理返回：pc ← mepc，特权级 ← mstatus.MPP，MIE ← MPIE，MPIE ← 1，MPP ← U"),
    0x10200073: ("sret", "特权指令", "从 S 态陷入处理返回：pc ← sepc，特权级 ← sstatus.SPP，SIE ← SPIE"),
    0x10500073: ("wfi", "特权指令", "等待中断：可以暂停到有中断挂起为止，简单实现可以当作空操作"),
    0x00200073: ("uret", "N 扩展（已废弃）", "从 U 态陷入处理返回（N 扩展已废弃，课程不使用）"),
    0x7B200073: ("dret", "调试模式", "从调试模式返回（仅调试模块使用）"),
}


def _decode_system(word: int) -> _Insn:
    parts = _split(word)
    funct3 = parts["funct3"]
    if funct3 == 0:
        exact = _PRIV_EXACT.get(word)
        fields = {"opcode": _bits(parts["opcode"], 7), "funct3": "000", "funct12": f"0x{word >> 20:03x}",
                  "rs1": parts["rs1"], "rd": parts["rd"]}
        if exact is not None:
            name, ext, sem = exact
            return _Insn(name, (), ext, "I", sem, fields)
        if parts["funct7"] == 0b0001001 and parts["rd"] == 0:
            rs1, rs2 = _reg(parts["rs1"]), _reg(parts["rs2"])
            sfence_fields = {"opcode": _bits(parts["opcode"], 7), "funct3": "000", "rs1": parts["rs1"],
                             "rs2": parts["rs2"], "funct7": "0001001", "rd": 0}
            scope = []
            scope.append("所有虚拟地址" if parts["rs1"] == 0 else f"虚拟地址 {rs1}")
            scope.append("所有地址空间" if parts["rs2"] == 0 else f"ASID {rs2}")
            sem = f"刷新地址翻译缓存（TLB）：{scope[0]}，{scope[1]}；修改页表或 satp 之后需要执行"
            insn = _Insn("sfence.vma", (rs1, rs2), "特权指令", "R", sem, sfence_fields)
            if parts["rs2"] == 0:
                insn.alias = "sfence.vma" if parts["rs1"] == 0 else f"sfence.vma {rs1}"
            return insn
        if word == 0x20200073:
            return _illegal(word, "hret 只存在于早期特权规范 1.9，现已删除。")
        return _illegal(word, "SYSTEM 指令中没有这个 funct12（不是 ecall/ebreak/mret/sret/wfi/sfence.vma）。")
    if funct3 == 0b100:
        return _illegal(word, "SYSTEM 的 funct3=100 在 RV32 中未定义（属于 H 扩展）。")
    return _decode_csr(word)


_CSR_OPS = {0b001: "csrrw", 0b010: "csrrs", 0b011: "csrrc", 0b101: "csrrwi", 0b110: "csrrsi", 0b111: "csrrci"}
_CSR_READ_ALIAS = {"cycle": "rdcycle", "time": "rdtime", "instret": "rdinstret", "cycleh": "rdcycleh",
                   "timeh": "rdtimeh", "instreth": "rdinstreth", "fflags": "frflags", "frm": "frrm", "fcsr": "frcsr"}
_CSR_WRITE_ALIAS = {"fflags": "fsflags", "frm": "fsrm", "fcsr": "fscsr"}


def _bit_names(csr: str, mask: int) -> str:
    names = _CSR_BITS.get(csr, {})
    labels = [names.get(bit, f"bit{bit}") for bit in range(32) if mask >> bit & 1]
    return "、".join(labels)


def _decode_csr(word: int) -> _Insn:
    parts = _split(word)
    name = _CSR_OPS[parts["funct3"]]
    csr_number = word >> 20
    csr = _csr_name(csr_number)
    rd_n = parts["rd"]
    rd = _reg(rd_n)
    immediate = name.endswith("i")
    source_n = parts["rs1"]
    source = str(source_n) if immediate else _reg(source_n)
    fields: dict[str, Any] = {"opcode": _bits(parts["opcode"], 7), "rd": rd_n, "funct3": _bits(parts["funct3"], 3),
                              "csr": f"0x{csr_number:03x}"}
    fields["uimm" if immediate else "rs1"] = source_n
    kind = name[4]  # w (read-write), s (set bits) or c (clear bits)
    read_text = f"{rd} ← CSR {csr}（旧值）" if rd_n != 0 else ""
    if kind == "w":
        write_text = f"CSR {csr} ← {source}"
    elif kind == "s":
        write_text = f"CSR {csr} |= {source}（置位）" if source_n else ""
    else:
        write_text = f"CSR {csr} &= ~{source}（清位）" if source_n else ""
    if immediate and source_n and kind in ("s", "c") and csr in _CSR_BITS:
        write_text += f"，涉及 {_bit_names(csr, source_n)}"
    elif immediate and kind == "w" and csr in _CSR_BITS and source_n:
        write_text += f"（置位 {_bit_names(csr, source_n)}，其余位清 0）"
    pieces = [part for part in (read_text, write_text) if part]
    if not write_text:
        pieces.append("不写 CSR")
    if rd_n == 0 and kind == "w":
        pieces.append("不读旧值")
    sem = "；".join(pieces)
    insn = _Insn(name, (rd, csr, source), "Zicsr", "I", sem, fields)
    info = CSR_INFO.get(csr_number)
    if info:
        insn.notes.append(f"{csr}：{info[1]}")
    else:
        insn.notes.append(f"CSR 0x{csr_number:03x} 不是常用的标准 CSR；访问不存在的 CSR 会触发非法指令异常。")
    writes = kind == "w" or source_n != 0
    if writes and csr_number >> 10 == 0b11:
        insn.notes.append("写只读 CSR（地址第 11:10 位为 11）会触发非法指令异常。")
    if word == 0xC0001073:
        insn.alias = "unimp"
        insn.semantics_zh = "unimp：标准的“未实现”指令（写只读 CSR cycle），执行时触发非法指令异常"
        return insn
    insn.alias = _csr_alias(name, rd_n, rd, csr, source_n, source)
    return insn


def _csr_alias(name: str, rd_n: int, rd: str, csr: str, source_n: int, source: str) -> str | None:
    if name == "csrrs" and source_n == 0:
        short = _CSR_READ_ALIAS.get(csr)
        return f"{short} {rd}" if short else f"csrr {rd}, {csr}"
    if name == "csrrw":
        short = _CSR_WRITE_ALIAS.get(csr)
        if short:
            return f"{short} {source}" if rd_n == 0 else f"{short} {rd}, {source}"
        return f"csrw {csr}, {source}" if rd_n == 0 else None
    if rd_n != 0:
        return None
    short_names = {"csrrs": "csrs", "csrrc": "csrc", "csrrwi": "csrwi", "csrrsi": "csrsi", "csrrci": "csrci"}
    return f"{short_names[name]} {csr}, {source}"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _decode_once(word: int, pc: int | None, version: BitmanipVersion) -> _Insn:
    if word == 0:
        return _illegal(0, "全 0 字是规范保证的非法指令：常见原因是取到了未初始化或未写入的内存，"
                           "或 PC/取指地址错误。")
    if word == MASK32:
        return _illegal(word, "全 1 字也是保证非法的编码：常见于读到未驱动的总线、未写入的 Flash，"
                              "或者 SRAM 读时序/片选错误。")
    if word & 0b11 != 0b11:
        return _illegal(word, "低 2 位不是 11：这是 16 位压缩指令（C 扩展）或者数据。课程 CPU 只支持 32 位"
                              "指令；请检查编译选项 -march=rv32i 以及取指地址是否对齐到 4 字节。")
    if (word >> 2) & 0b111 == 0b111:
        return _illegal(word, "第 4:2 位为 111：这是 48 位及以上长度指令的前缀，不是 32 位指令。")
    opcode = word & 0x7F
    if opcode in (0b0110111, 0b0010111):
        return _decode_lui_auipc(word, pc)
    if opcode == 0b1101111:
        return _decode_jal(word, pc)
    if opcode == 0b1100111:
        return _decode_jalr(word, pc)
    if opcode == 0b1100011:
        return _decode_branch(word, pc)
    if opcode == 0b0000011:
        return _decode_load(word)
    if opcode == 0b0100011:
        return _decode_store(word)
    if opcode == 0b0010011:
        return _decode_op_imm(word, version)
    if opcode == 0b0110011:
        return _decode_op(word, version)
    if opcode == 0b0001111:
        return _decode_misc_mem(word)
    if opcode == 0b1110011:
        return _decode_system(word)
    reason = _UNSUPPORTED_OPCODES.get(opcode, f"操作码 {_bits(opcode, 7)} 在 RV32 中未定义。")
    return _illegal(word, reason)


def _is_bitmanip(insn: _Insn) -> bool:
    return insn.extension.startswith("B 0.92") or insn.extension in {"Zba", "Zbb", "Zbc", "Zbs", "Zbkb", "Zbkx"}


def _render(insn: _Insn, word: int, pc: int | None) -> dict[str, Any]:
    result: dict[str, Any] = {"word": _hex32(word)}
    if pc is not None:
        result["pc"] = _hex32(pc)
    result["valid"] = insn.valid
    result["mnemonic"] = insn.mnemonic
    if insn.valid:
        result["asm"] = insn.asm
        if insn.alias:
            result["alias"] = insn.alias
        result["extension"] = insn.extension
        result["format"] = insn.fmt
    result["fields"] = insn.fields
    if insn.imm is not None:
        result["imm"] = insn.imm
    if insn.target is not None:
        result["target"] = _hex32(insn.target)
    result["semantics_zh"] = insn.semantics_zh
    if insn.notes:
        result["notes_zh"] = list(insn.notes)
    return result


def decode(
    value: int | str, pc: int | str | None = None, *, bitmanip: BitmanipVersion = COURSE_BITMANIP
) -> dict[str, Any]:
    """Decode one 32-bit word; ``pc`` (the word's address) resolves branch targets.

    When the bit-manipulation reading differs between B 0.92 and ratified 1.0,
    the result carries ``other_version`` describing the other reading.  In the
    course mode (0.92) an encoding that only the ratified extensions define is
    decoded with the ratified reading and flagged, instead of being reported as
    illegal.
    """

    if bitmanip not in BITMANIP_VERSIONS:
        raise ValueError(f"bitmanip must be one of {BITMANIP_VERSIONS}")
    word = parse_word(value)
    address = parse_address(pc) if pc is not None else None
    primary_version: BitmanipVersion = bitmanip
    other_version: BitmanipVersion = "1.0" if bitmanip == "0.92" else "0.92"
    primary = _decode_once(word, address, primary_version)
    other = _decode_once(word, address, other_version)
    if bitmanip == COURSE_BITMANIP and not primary.valid and other.valid and _is_bitmanip(other):
        primary, other = other, primary
        primary_version, other_version = other_version, primary_version
    result = _render(primary, word, address)
    if _is_bitmanip(primary):
        result["bitmanip_version"] = primary_version
    if (_is_bitmanip(primary) or _is_bitmanip(other)) and (
        primary.mnemonic != other.mnemonic or primary.valid != other.valid or primary.asm != other.asm
    ):
        same = primary.valid and other.valid and frozenset((primary.mnemonic, other.mnemonic)) in _SAME_MEANING
        alt: dict[str, Any] = {"version": other_version, "valid": other.valid}
        if other.valid:
            alt["asm"] = other.asm
            alt["extension"] = other.extension
            alt["same_semantics"] = same or primary.mnemonic == other.mnemonic
        result["other_version"] = alt
        note = _version_note(primary, primary_version, other)
        if note:
            result.setdefault("notes_zh", []).append(note)
    return result


def _version_note(primary: _Insn, version: BitmanipVersion, other: _Insn) -> str | None:
    pair = {primary.mnemonic, other.mnemonic}
    if pair == {"max", "minu"}:
        if version == "0.92":
            return (f"B 0.92 与已批准的 Zbb 1.0 交换了 max/minu 的 funct3：这个编码在 0.92 中是 {primary.mnemonic}，"
                    f"在 1.0 中是 {other.mnemonic}。课程以 0.92 为准；用新版工具链汇编的 '{other.mnemonic}' 会得到"
                    "这个编码，自测时请用 .word 直接写 0.92 的编码。")
        return (f"这个编码在已批准的 Zbb 1.0 中是 {primary.mnemonic}，在课程使用的 B 0.92 中是 {other.mnemonic}"
                "（两版交换了 max/minu 的 funct3）。")
    if primary.valid and not other.valid and version == "0.92" and primary.mnemonic == "bext":
        return ("这是 B 0.92 的 bext（按掩码压缩提取多位，Zbe），已批准的 1.0 删除了它；1.0 中同名的 bext "
                "是另一条编码不同的单个位提取指令（对应 0.92 的 sbext）。")
    if primary.valid and not other.valid and version == "0.92":
        return f"{primary.mnemonic} 只存在于 B 0.92 草案，已批准的 1.0 中没有这条指令（新版工具链不认识它）。"
    if primary.valid and not other.valid and version == "1.0":
        return (f"这个编码在课程使用的 B 0.92 中未定义；它是已批准的 {primary.extension} 1.0 指令 "
                f"{primary.mnemonic}。课程布置的 B 扩展指令以 0.92 为准。")
    if primary.valid and other.valid and primary.mnemonic != other.mnemonic:
        if version == "0.92":
            return f"同一编码在已批准的 1.0 中叫 {other.mnemonic}（语义相同）。"
        return f"同一编码在 B 0.92 中叫 {other.mnemonic}（语义相同）。"
    if not primary.valid and other.valid and version == "1.0":
        return f"这个编码只在 B 0.92 草案中定义为 {other.mnemonic}。"
    return None


def decode_words(
    values: Iterable[int | str], pc: int | str | None = None, *, bitmanip: BitmanipVersion = COURSE_BITMANIP
) -> list[dict[str, Any]]:
    """Decode consecutive words; ``pc`` is the address of the first word."""

    base = parse_address(pc) if pc is not None else None
    results = []
    for index, value in enumerate(values):
        address = None if base is None else (base + 4 * index) & MASK32
        results.append(decode(value, address, bitmanip=bitmanip))
    return results


__all__ = [
    "ABI_NAMES",
    "BITMANIP_VERSIONS",
    "COURSE_BITMANIP",
    "CSR_INFO",
    "BitmanipVersion",
    "WordParseError",
    "decode",
    "decode_words",
    "parse_address",
    "parse_word",
    "sign_extend",
]
