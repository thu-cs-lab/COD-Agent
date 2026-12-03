"""Constants in HDL files the model wrote: the parameter part of ``screen_hdl``.

Course testbenches open the files their parameters name (``BASE_RAM_INIT_FILE``,
``EXT_RAM_INIT_FILE`` and ``FLASH_INIT_FILE`` in ``tb.sv``, ``lab3_tb.sv`` and
``lab4_tb.sv``; ``FILENAME_MEM`` in the flash model), and student modules may
do the same.  A testbench copy the model wrote can override those parameters,
so every constant it can pass is either one string constant (screened like any
other string) or too narrow to spell a path: four bytes cannot name a file
outside the workspace.

Simulators derive wide values from very little (``A + A`` repeated on a wide
parameter, a part-select ``N[300:0]``, a constant function, a wide enum), so
the rules close each source of width instead of judging values:

* ``parameter``, ``localparam`` and ``specparam`` declarations and enum base
  types use built-in types of at most 32 bits (ranges written as numbers),
  ``real``/``realtime``/``shortreal`` or ``string``;
* a ``string`` parameter takes one string constant;
* an untyped parameter value and every instance parameter override are built
  from literals of at most 32 bits, one string constant, constants declared in
  the same file and plain operators;
* ``defparam`` and ``let`` are refused.

A typed parameter of at most 32 bits may hold any expression, because its type
truncates the value.  Real values stay allowed: Icarus refuses them as file
names, and the integer Verilator makes of one has at most 53 significant bits,
too few to spell a path that leaves the workspace from the run folder.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

# (offset in the screened text, rule, message)
Finding = tuple[int, str, str]

_PARAMETER_DECLARATION = re.compile(r"\b(?:parameter|localparam|specparam)\b")
_PARAMETER_LIST = re.compile(r"([A-Za-z_][\w$]*)\s*#\s*\(")
# ``name #(`` is a delay after these keywords, not a parameter list.
_DELAY_KEYWORDS = frozenset({
    "always", "always_comb", "always_ff", "always_latch", "initial", "final", "forever", "else", "assign",
    "begin", "fork", "join", "join_any", "join_none", "end", "do", "return", "default",
    "wire", "tri", "tri0", "tri1", "triand", "trior", "trireg", "wand", "wor", "uwire", "supply0", "supply1",
    "interconnect", "and", "nand", "or", "nor", "xor", "xnor", "buf", "not", "bufif0", "bufif1", "notif0",
    "notif1", "nmos", "pmos", "rnmos", "rpmos", "cmos", "rcmos", "tran", "rtran", "tranif0", "tranif1",
    "rtranif0", "rtranif1", "pullup", "pulldown",
})
_DEFPARAM = re.compile(r"\bdefparam\b")
_LET = re.compile(r"\blet\b")
_ENUM = re.compile(r"\benum\b([^{;]*)\{([^}]*)\}")
_GENVAR = re.compile(r"\bgenvar\s+([A-Za-z_][\w$]*(?:\s*,\s*[A-Za-z_][\w$]*)*)")

_FIXED_WIDTH_TYPES = frozenset({"integer", "int", "shortint", "byte"})
_VECTOR_TYPES = frozenset({"bit", "logic", "reg"})
_REAL_TYPES = frozenset({"real", "realtime", "shortreal"})
_BASE_TYPES = _FIXED_WIDTH_TYPES | _VECTOR_TYPES | _REAL_TYPES | {"string"}
_TYPE_WORDS = _BASE_TYPES | {"signed", "unsigned"}
_DECLARATION_KEYWORDS = frozenset({"parameter", "localparam", "specparam"})
_HEAD_TOKEN = re.compile(r"\s*(?:\[\s*(\d[\d_]*)\s*:\s*(\d[\d_]*)\s*\]|([A-Za-z_][\w$]*)|(\S))")

# Operators, casts, concatenation and system functions that can widen a value.
_WIDENING = re.compile(r"\*|<<|'\s*\(|\{|\$(?!(?:clog2|bits|signed|unsigned|size)\b)\w+")
# Selects, macros, package and hierarchical names, function and method calls.
_REFERENCE = re.compile(r"[\[`]|::|\.\s*[A-Za-z_$]|(?<![\w$'.])[A-Za-z_][\w$]*\s*\(")
_BASED_LITERAL = re.compile(r"(?:\b(\d[\d_]*)\s*)?'[sS]?([bBoOdDhH])\s*([0-9a-fA-FxXzZ?_]+)")
_DECIMAL_LITERAL = re.compile(r"(?<![\w.$'])\d[\d_]*(?![\w.'])")
_BASE_BITS = {"b": 1, "o": 3, "h": 4}
_IDENTIFIER = re.compile(r"(?<![\w$'.])[A-Za-z_][\w$]*")
_NAMED_OVERRIDE = re.compile(r"\s*\.\s*[A-Za-z_][\w$]*\s*\((.*)\)\s*", re.DOTALL)
_ONE_STRING = re.compile(r'\s*"[^"]*"\s*')

TYPE_MESSAGE = ("助手编写的文件中，参数（parameter/localparam/specparam）和枚举只能用不超过 32 位的内置类型声明："
                "int、integer、shortint、byte，位宽写成数字且总共不超过 32 位的 logic/bit/reg（如 [31:0]），"
                "或 real、realtime、string")
VALUE_MESSAGE = ("助手编写的文件中，不写类型的参数值和例化时覆盖的参数值只能由不超过 32 位的数字常量、单个字符串常量"
                 "和本文件声明的参数名构成（不能用 *、**、移位、位选、拼接、类型转换、函数或方法调用、层次名、包名、宏，"
                 "或除 $clog2/$bits 外的系统函数）；需要计算时先赋给带类型的 localparam，如 localparam int N = W * 4;")
STRING_MESSAGE = "助手编写的文件中，string 类型的参数只能取单个字符串常量"
DEFPARAM_MESSAGE = "助手编写的文件不能使用 defparam：请在例化时用 #(.NAME(value)) 覆盖参数"
LET_MESSAGE = "助手编写的文件不能使用 let 声明：请改用带类型的 localparam 或 function"


@dataclass(frozen=True)
class _Item:
    """One declaration or override inside a parameter declaration or ``#(...)`` list."""

    start: int  # offset of the first non-blank character
    head: str | None  # ``[keyword] [type] [ranges] name``; None for an override value
    value: str | None  # None for a declaration without a default


def _value_end(text: str, start: int) -> int:
    """End of a parameter declaration: ``;`` or the ``)`` closing an enclosing list."""

    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                return index
            depth -= 1
        elif char == ";" and depth == 0:
            return index
    return len(text)


def _spans(masked: str) -> list[tuple[int, int, bool]]:
    """``(start, end, declaration)`` for declarations and ``name #(...)`` lists."""

    spans = [(match.end(), _value_end(masked, match.end()), True)
             for match in _PARAMETER_DECLARATION.finditer(masked)]
    for match in _PARAMETER_LIST.finditer(masked):
        if match.group(1) not in _DELAY_KEYWORDS:
            spans.append((match.end(), _value_end(masked, match.end()), False))
    return spans


def _pieces(text: str, start: int, end: int) -> Iterator[tuple[int, int]]:
    """Top-level comma-separated pieces of ``text[start:end]``."""

    depth = 0
    piece = start
    for index in range(start, end):
        char = text[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            yield piece, index
            piece = index + 1
    yield piece, end


def _assignment(piece: str) -> int | None:
    """Index of the top-level ``=`` (not ``==``, ``<=``, ``>=``, ``!=``)."""

    depth = 0
    for index, char in enumerate(piece):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif (char == "=" and depth == 0 and piece[index - 1:index] not in ("=", "!", "<", ">")
              and piece[index + 1:index + 2] != "="):
            return index
    return None


def _starts_like_head(piece: str) -> bool:
    token = _HEAD_TOKEN.match(piece)
    if token is None:
        return False
    word = token.group(3)
    return token.group(1) is not None or word in _TYPE_WORDS or word in _DECLARATION_KEYWORDS


def _items(masked: str, start: int, end: int, declaration: bool) -> Iterator[_Item]:
    for piece_start, piece_end in _pieces(masked, start, end):
        piece = masked[piece_start:piece_end]
        if not piece.strip():
            continue
        offset = piece_start + len(piece) - len(piece.lstrip())
        assign = _assignment(piece)
        if assign is not None:
            yield _Item(offset, piece[:assign], piece[assign + 1:])
        elif declaration or _starts_like_head(piece):
            yield _Item(offset, piece, None)
        else:
            named = _NAMED_OVERRIDE.fullmatch(piece)
            yield _Item(offset, None, named.group(1) if named else piece)


def _head_kind(head: str, *, named: bool) -> tuple[str, str | None]:
    """``(kind, name)`` of ``[keyword] [type] [ranges] name`` (or of an enum base type).

    The kind is ``untyped``, ``narrow`` (at most 32 bits), ``real``, ``string``
    or ``refused`` (wider, user-defined or unreadable types).
    """

    words: list[str] = []
    width = 1
    ranged = False
    for token in _HEAD_TOKEN.finditer(head):
        low, high, word, other = token.groups()
        if other is not None:
            return "refused", None
        if word is not None:
            words.append(word)
            continue
        if words and words[-1] not in _TYPE_WORDS | _DECLARATION_KEYWORDS:
            return "refused", None  # unpacked dimensions after the name
        width *= abs(int(low.replace("_", "")) - int(high.replace("_", ""))) + 1
        ranged = True
    names = [word for word in words if word not in _TYPE_WORDS and word not in _DECLARATION_KEYWORDS]
    if (len(names) != 1 or words[-1] != names[0]) if named else names:
        return "refused", None
    name = names[0] if named else None
    bases = [word for word in words if word in _BASE_TYPES]
    if len(bases) > 1:
        return "refused", name
    base = bases[0] if bases else None
    if base is None and not ranged:
        return "untyped", name
    if base in _REAL_TYPES or base == "string" or base in _FIXED_WIDTH_TYPES:
        if ranged:
            return "refused", name
        return ("real" if base in _REAL_TYPES else "string" if base == "string" else "narrow"), name
    return ("narrow" if width <= 32 else "refused"), name


def _wide_literal(value: str) -> bool:
    """A literal in ``value`` holds more than 32 bits."""

    for match in _BASED_LITERAL.finditer(value):
        size, base, digits = match.group(1), match.group(2).lower(), match.group(3).replace("_", "")
        if size is not None and int(size.replace("_", "")) > 32:
            return True
        bits = _BASE_BITS.get(base)
        width = len(digits) * bits if bits else (int(digits) if digits.isdigit() else 0).bit_length()
        if width > 32:
            return True
    rest = _BASED_LITERAL.sub(" ", value)
    return any(int(digits.replace("_", "")) >= 1 << 32 for digits in _DECIMAL_LITERAL.findall(rest))


def _narrow_value(value: str, declared: frozenset[str]) -> bool:
    """An untyped value or an override built only from narrow literals and local constants."""

    if _WIDENING.search(value) or _REFERENCE.search(value) or _wide_literal(value):
        return False
    rest = _BASED_LITERAL.sub(" ", value)
    return all(name in declared or name in _TYPE_WORDS for name in _IDENTIFIER.findall(rest))


def _declared(items: Sequence[_Item], masked: str) -> frozenset[str]:
    """Constants declared in this file: parameters, genvars and enum constants."""

    names = {_head_kind(item.head, named=True)[1] for item in items if item.head is not None}
    for match in _GENVAR.finditer(masked):
        names.update(part.strip() for part in match.group(1).split(","))
    for match in _ENUM.finditer(masked):
        for piece in match.group(2).split(","):
            word = re.match(r"\s*([A-Za-z_][\w$]*)", piece)
            if word:
                names.add(word.group(1))
    names.discard(None)
    return frozenset(name for name in names if name)


def _lone_string(masked: str, start: int, end: int) -> bool:
    """A string constant that is a whole parameter value, not an operand."""

    before = masked[:start].rstrip()[-1:]
    after = masked[end:].lstrip()[:1]
    return before in ("(", ",", "=") and after in (")", ",", ";")


def _item_finding(item: _Item, declared: frozenset[str]) -> Finding | None:
    kind = "override"
    if item.head is not None:
        kind = _head_kind(item.head, named=True)[0]
        if kind == "refused":
            return item.start, "param-type", TYPE_MESSAGE
    if item.value is None or kind in ("narrow", "real"):
        return None
    if kind == "string":
        return None if _ONE_STRING.fullmatch(item.value) else (item.start, "param-value", STRING_MESSAGE)
    return None if _narrow_value(item.value, declared) else (item.start, "param-value", VALUE_MESSAGE)


def parameter_findings(masked: str, strings: Sequence[tuple[int, int]]) -> list[Finding]:
    """Parameter, enum, ``defparam`` and ``let`` problems in a model-written file.

    ``masked`` is the comment-free text with string contents blanked;
    ``strings`` are the ``(start, end)`` offsets of its string constants.
    """

    findings: list[Finding] = []
    spans = _spans(masked)
    items = [item for start, end, declaration in spans for item in _items(masked, start, end, declaration)]
    declared = _declared(items, masked)
    for start, end, _ in spans:
        if any(start <= first < end and not _lone_string(masked, first, last) for first, last in strings):
            findings.append((start, "param-value", VALUE_MESSAGE))
    for item in items:
        finding = _item_finding(item, declared)
        if finding is not None:
            findings.append(finding)
    for match in _ENUM.finditer(masked):
        if _head_kind(match.group(1), named=False)[0] not in ("untyped", "narrow"):
            findings.append((match.start(), "param-type", TYPE_MESSAGE))
    findings.extend((match.start(), "defparam", DEFPARAM_MESSAGE) for match in _DEFPARAM.finditer(masked))
    findings.extend((match.start(), "let", LET_MESSAGE) for match in _LET.finditer(masked))
    return findings
