"""Streaming VCD reader and waveform debugging queries for the COD-Agent tutor.

Pure Python, no runtime access.  :class:`VcdFile` parses the header (timescale,
scopes, variables) once and answers each query by streaming the value-change
section again: it keeps state only for the watched signals, stops at the end of
the requested time window or after ``max_changes`` value changes, and never
materialises the whole waveform.  Sources are ``bytes`` (what the tool read
through the runtime filesystem primitive), ``str`` VCD text, a path on disk
(``os.PathLike``), or a one-shot iterable of lines.

Queries:

* :meth:`VcdFile.list_signals` -- signals by substring or glob, with scopes;
* :meth:`VcdFile.values` -- compact change lists of selected signals in a window;
* :meth:`VcdFile.toggles` -- change counts (signals that never move);
* :meth:`VcdFile.first_x` -- first X/Z, and the first known-to-X transition;
* :meth:`VcdFile.stuck` -- request held without a response for N clock edges;
* :meth:`VcdFile.uart` -- bit time / baud estimate and 8N1 decoding of a TX line;
* :meth:`VcdFile.wishbone` -- classic Wishbone transactions with latency.

Times are integer VCD ticks internally.  Queries render them as text such as
``"1.25 us"`` (``time_format="text"``, the default) or return the raw ticks
(``time_format="ticks"``); window arguments accept either form.  Multi-bit
values are shown in hex (``0x00ab``), with ``x``/``z`` nibbles when a whole
nibble is unknown, and in binary (``0b...``) when a nibble is partly unknown.
Student-facing messages and notes are Simplified Chinese.
"""

from __future__ import annotations

import difflib
import fnmatch
import io
import os
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

__all__ = [
    "DEFAULT_MAX_CHANGES",
    "STANDARD_BAUDS",
    "UNIT_FS",
    "ScanStats",
    "TimeFormat",
    "VcdError",
    "VcdFile",
    "VcdHeader",
    "VcdVar",
    "format_time",
]

TimeFormat = Literal["text", "ticks"]
TimeArg = int | str | None

DEFAULT_MAX_CHANGES = 20_000_000
"""Value changes (of any signal) one query may scan before it stops early."""
MAX_QUERY_SIGNALS = 64
MAX_FIRST_X_SIGNALS = 50_000
MAX_UART_EDGES = 500_000
MAX_TICKS = 2**64 - 1
"""Latest time a query accepts: simulators write VCD time as an unsigned 64-bit integer."""
MAX_VECTOR_WIDTH = 4096
"""Widest ``$var`` honoured; a damaged header must not make one short value expand to gigabytes."""
_HEADER_CHUNK = 1 << 20
_HEADER_MAX_BYTES = 64 << 20

UNIT_FS: dict[str, int] = {"s": 10**15, "ms": 10**12, "us": 10**9, "ns": 10**6, "ps": 10**3, "fs": 1}
_UNIT_ALIASES = {"µs": "us", "μs": "us", "sec": "s", "tick": "", "ticks": ""}
STANDARD_BAUDS = (
    300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600,
    115200, 230400, 460800, 921600, 1_000_000, 1_500_000, 2_000_000, 3_000_000,
)

_SCALAR_CHARS = frozenset("01xXzZuUwWlLhH-")
_NORM = str.maketrans("XZUWLH-uwlh", "xzxx01xxx01")
_NOT_BITS_RE = re.compile(r"[^01xz]")
_NON_BIT_KINDS = frozenset({"real", "realtime", "shortreal", "string", "event"})
_CONSTANT_KINDS = frozenset({"parameter", "localparam"})
_TIMESCALE_RE = re.compile(r"^(1|10|100)(s|ms|us|ns|ps|fs)$")
_TIME_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE]([-+]?[0-9]+))?\s*([A-Za-zµμ]*)\s*$")
_FULL_RANGE_RE = re.compile(r"^(.*?)\[(-?\d{1,9}):(-?\d{1,9})\]$")  # bounded: int() refuses huge digit strings
_CLOCK_EXACT = (
    "clk", "clock", "clk_i", "i_clk", "clk_in", "clock_i", "wb_clk_i", "sys_clk", "clk_sys", "aclk",
)
_CLOCK_LOOSE_RE = re.compile(r"^(?:clk|clock)_?\d+(?:m|mhz)\w*$", re.IGNORECASE)

# Wishbone role -> leaf-name suffixes, per naming perspective.
_WB_PERSPECTIVES: dict[str, dict[str, tuple[str, ...]]] = {
    "master": {
        "cyc": ("cyc_o",), "stb": ("stb_o",), "we": ("we_o",), "adr": ("adr_o", "addr_o"),
        "sel": ("sel_o",), "dat_w": ("dat_o",), "dat_r": ("dat_i",), "ack": ("ack_i",),
        "err": ("err_i",), "rty": ("rty_i",), "stall": ("stall_i",),
    },
    "slave": {
        "cyc": ("cyc_i",), "stb": ("stb_i",), "we": ("we_i",), "adr": ("adr_i", "addr_i"),
        "sel": ("sel_i",), "dat_w": ("dat_i",), "dat_r": ("dat_o",), "ack": ("ack_o",),
        "err": ("err_o",), "rty": ("rty_o",), "stall": ("stall_o",),
    },
    "plain": {
        "cyc": ("cyc",), "stb": ("stb",), "we": ("we",), "adr": ("adr", "addr"), "sel": ("sel",),
        "dat_w": ("dat_w", "wdata", "dat_wr"), "dat_r": ("dat_r", "rdata", "dat_rd"), "ack": ("ack",),
        "err": ("err",), "rty": ("rty",), "stall": ("stall",),
    },
}
_WB_CYC_RE = re.compile(r"^(?P<pre>.*?)cyc(?P<suf>_[io])?$", re.IGNORECASE)


class VcdError(ValueError):
    """A malformed VCD or a query that cannot be answered (Chinese, student-facing message)."""

    def __init__(self, message: str, *, code: str = "invalid_vcd", candidates: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.code = code
        self.candidates = list(candidates)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"code": self.code, "message_zh": str(self)}
        if self.candidates:
            data["candidates"] = list(self.candidates)
        return data


@dataclass(frozen=True, slots=True)
class VcdVar:
    """One ``$var`` declaration.  Several vars may share a ``code`` (aliased nets)."""

    code: str
    kind: str
    width: int
    path: str
    name: str
    range: str = ""

    @property
    def scope(self) -> str:
        return self.path.rpartition(".")[0]

    @property
    def leaf(self) -> str:
        return self.path.rpartition(".")[2]

    @property
    def depth(self) -> int:
        return self.path.count(".")

    @property
    def is_bits(self) -> bool:
        return self.kind not in _NON_BIT_KINDS

    def describe(self) -> dict[str, Any]:
        item: dict[str, Any] = {"path": self.path, "width": self.width, "kind": self.kind}
        if self.range:
            item["range"] = self.range
        return item


@dataclass
class VcdHeader:
    timescale: str | None
    timescale_fs: int | None
    date: str | None
    version: str | None
    vars: list[VcdVar]
    scopes: list[str]
    by_code: dict[str, list[VcdVar]]
    by_path: dict[str, VcdVar]


@dataclass
class ScanStats:
    """How far one streaming pass got and why it stopped."""

    first_time: int | None = None
    last_time: int | None = None
    changes: int = 0
    stopped: str | None = None  # time_window_end | max_changes | query_complete
    dumpoff: list[list[int | None]] = field(default_factory=list)
    input_truncated: bool = False


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def format_time(ticks: int | None, timescale_fs: int | None) -> str | None:
    """Exact human-readable time, e.g. ``198032549`` ticks of 1 ps -> ``"198.032549 us"``."""

    if ticks is None:
        return None
    if timescale_fs is None:
        return str(ticks)
    fs = ticks * timescale_fs
    if fs == 0:
        return "0"
    sign = "-" if fs < 0 else ""
    fs = abs(fs)
    for unit in ("s", "ms", "us", "ns", "ps", "fs"):
        scale = UNIT_FS[unit]
        if fs >= scale:
            value = Decimal(fs) / Decimal(scale)
            return f"{sign}{format(value.normalize(), 'f')} {unit}"
    return f"{sign}{fs} fs"  # pragma: no cover - fs >= 1 always matches above


def _norm_bits(raw: str, width: int) -> str:
    bits = raw.translate(_NORM)
    size = len(bits)
    if size < width:
        lead = bits[0] if bits and bits[0] in "xz" else "0"
        bits = lead * (width - size) + bits
    elif size > width > 0:
        bits = bits[-width:]
    return bits


def _normalizer(var: VcdVar) -> Callable[[str], str]:
    if not var.is_bits:
        return lambda raw: raw
    if var.width <= 1:
        return lambda raw: raw[-1:].translate(_NORM) or "x"
    width = var.width
    return lambda raw: raw if raw[:1] in ("r", "s") else _norm_bits(raw, width)


def _has_xz(value: str) -> bool:
    return "x" in value or "z" in value


def _time_out_of_range(value: int | str) -> str:
    # str() refuses ints over 4300 digits, so a huge one is not echoed.
    shown = f"“{value}”" if isinstance(value, str) or value.bit_length() <= 128 else ""
    return f"时间{shown}超出了范围：VCD 的时间是 64 位无符号整数，请写成仿真中实际出现的时间（如 120ns、1.5us）。"


def _format_bits(value: str | None, width: int) -> str | None:
    """Render a normalised value of ``width`` bits for people and models."""

    if value is None:
        return None
    if value[:1] in ("r", "s"):
        return value[1:]
    if _NOT_BITS_RE.search(value):  # bytes of a damaged VCD are unknown bits
        value = _NOT_BITS_RE.sub("x", value)
    if width <= 1 or len(value) <= 1:
        return value
    if not _has_xz(value):
        return f"0x{int(value, 2):0{(width + 3) // 4}x}"
    if value.count("x") == len(value):
        return "x"
    if value.count("z") == len(value):
        return "z"
    pad = (-len(value)) % 4
    padded = (value[0] if value[0] in "xz" else "0") * pad + value
    digits = []
    for i in range(0, len(padded), 4):
        nibble = padded[i:i + 4]
        if not _has_xz(nibble):
            digits.append(format(int(nibble, 2), "x"))
        elif nibble == "xxxx":
            digits.append("x")
        elif nibble == "zzzz":
            digits.append("z")
        else:
            return "0b" + value
    return "0x" + "".join(digits)


def _split_range(name: str, extra: str, width: int) -> tuple[str, str]:
    if extra:
        return name, extra
    match = _FULL_RANGE_RE.match(name)
    if match and width > 1 and abs(int(match.group(2)) - int(match.group(3))) + 1 == width:
        return match.group(1), f"[{match.group(2)}:{match.group(3)}]"
    return name, ""


def _strip_full_range(spec: str) -> str:
    match = _FULL_RANGE_RE.match(spec.strip())
    return match.group(1).rstrip() if match else spec.strip()


def _parse_timescale(text: str | None) -> int | None:
    if not text:
        return None
    compact = text.replace(" ", "")
    match = _TIMESCALE_RE.match(compact)
    if match:
        return int(match.group(1)) * UNIT_FS[match.group(2)]
    loose = _TIME_RE.match(text)
    if loose and loose.group(3) in UNIT_FS:
        try:
            value = Decimal(loose.group(1)) * UNIT_FS[loose.group(3)]
        except InvalidOperation:  # pragma: no cover - regex guarantees a number
            return None
        # Above 100 s it is not a timescale, and int() of a huge value would run for minutes.
        if 1 <= value <= 100 * UNIT_FS["s"] and value == value.to_integral_value():
            return int(value)
    return None


def _parse_header(text: str) -> VcdHeader:
    tokens = text.split()
    count = len(tokens)
    stack: list[str] = []
    scopes: list[str] = []
    variables: list[VcdVar] = []
    timescale = date = version = None
    index = 0
    while index < count:
        token = tokens[index]
        if token == "$enddefinitions":
            break
        if not token.startswith("$"):
            index += 1
            continue
        end = index + 1
        while end < count and tokens[end] != "$end":
            end += 1
        body = tokens[index + 1:end]
        index = end + 1
        if token == "$scope":
            name = body[1] if len(body) >= 2 else (body[0] if body else "?")
            stack.append(name)
            scopes.append(".".join(stack))
        elif token == "$upscope":
            if stack:
                stack.pop()
        elif token == "$var":
            if len(body) < 4:
                continue
            kind, size, code, name = body[0].lower(), body[1], body[2], body[3]
            try:
                width = max(1, min(int(size), MAX_VECTOR_WIDTH))
            except ValueError:
                width = 1
            name, bit_range = _split_range(name, "".join(body[4:]), width)
            variables.append(VcdVar(code, kind, width, ".".join([*stack, name]), name, bit_range))
        elif token == "$timescale":
            timescale = " ".join(body)
        elif token == "$date":
            date = " ".join(body)
        elif token == "$version":
            version = " ".join(body)
    by_code: dict[str, list[VcdVar]] = {}
    by_path: dict[str, VcdVar] = {}
    for var in variables:
        by_code.setdefault(var.code, []).append(var)
        by_path.setdefault(var.path, var)
    return VcdHeader(
        timescale=timescale.replace(" ", "") if timescale else None,
        timescale_fs=_parse_timescale(timescale),
        date=date,
        version=version,
        vars=variables,
        scopes=scopes,
        by_code=by_code,
        by_path=by_path,
    )


def _header_end(text: str) -> int:
    """Index just past ``$enddefinitions ... $end`` in ``text``, or -1."""

    start = text.find("$enddefinitions")
    if start < 0:
        return -1
    end = text.find("$end", start + len("$enddefinitions"))
    return -1 if end < 0 else end + len("$end")


def _header_end_bytes(data: bytes | bytearray) -> int:
    start = data.find(b"$enddefinitions", 0, _HEADER_MAX_BYTES)
    if start < 0:
        return -1
    end = data.find(b"$end", start + len(b"$enddefinitions"))
    return -1 if end < 0 else end + len(b"$end")


_HEADER_MISSING = (
    "没有找到 VCD 头部的 $enddefinitions：文件可能不是 VCD（例如 Vivado 的 .wdb、GTKWave 的 .fst），"
    "或者只读到了头部的一部分。"
)


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------


class VcdFile:
    """A VCD source plus its parsed header; every query streams the body once.

    ``truncated=True`` marks input that is only the beginning of a larger file
    (the tool read up to the Host limit): a partial last line is dropped and the
    results say that the waveform after the scanned time was not analysed.
    """

    def __init__(
        self,
        source: bytes | bytearray | memoryview | str | os.PathLike[str] | Iterable[str] | Iterable[bytes],
        *,
        truncated: bool = False,
    ) -> None:
        self.truncated = truncated
        self._data: bytes | None = None
        self._text: str | None = None
        self._path: str | None = None
        self._lines: Iterator[str] | None = None
        self._consumed = False
        self._body_offset = 0
        self._body_prefix = ""
        if isinstance(source, (bytes, bytearray, memoryview)):
            data = bytes(source)
            if truncated and not data.endswith(b"\n"):
                data = data[: data.rfind(b"\n") + 1]
            self._data = data
            end = _header_end_bytes(data)
            if end < 0:
                raise VcdError(_HEADER_MISSING, code="not_vcd")
            self._body_offset = end
            header_text = data[:end].decode("utf-8", "replace")
        elif isinstance(source, str):
            text = source
            if truncated and not text.endswith("\n"):
                text = text[: text.rfind("\n") + 1]
            self._text = text
            end = _header_end(text)
            if end < 0:
                raise VcdError(_HEADER_MISSING, code="not_vcd")
            self._body_offset = end
            header_text = text[:end]
        elif isinstance(source, os.PathLike):
            self._path = os.fspath(source)
            header_text, self._body_offset = self._read_path_header(self._path)
        else:
            header_text = self._read_iter_header(iter(source))
        self.header = _parse_header(header_text)
        if not self.header.vars:
            raise VcdError("VCD 头部没有声明任何信号（$var）。检查 $dumpvars 的参数是否指向了正确的模块。",
                           code="no_signals")

    # -- sources ------------------------------------------------------------

    @staticmethod
    def _read_path_header(path: str) -> tuple[str, int]:
        buffer = bytearray()
        with open(path, "rb") as handle:
            while len(buffer) < _HEADER_MAX_BYTES:
                chunk = handle.read(_HEADER_CHUNK)
                if not chunk:
                    break
                buffer += chunk
                end = _header_end_bytes(buffer)
                if end >= 0:
                    return bytes(buffer[:end]).decode("utf-8", "replace"), end
        raise VcdError(_HEADER_MISSING, code="not_vcd")

    def _read_iter_header(self, lines: Iterator[str] | Iterator[bytes]) -> str:
        parts: list[str] = []
        for item in lines:
            line = item.decode("utf-8", "replace") if isinstance(item, (bytes, bytearray)) else item
            parts.append(line if line.endswith("\n") else line + "\n")
            if "$end" in line:
                joined = "".join(parts)
                end = _header_end(joined)
                if end >= 0:
                    self._body_prefix = joined[end:]
                    self._lines = (
                        (x.decode("utf-8", "replace") if isinstance(x, (bytes, bytearray)) else x) for x in lines
                    )
                    return joined[:end]
        raise VcdError(_HEADER_MISSING, code="not_vcd")

    @contextmanager
    def _body(self) -> Iterator[Iterable[str]]:
        if self._data is not None:
            raw = io.BytesIO(self._data)
            raw.seek(self._body_offset)
            yield io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline=None)
        elif self._text is not None:
            yield io.StringIO(self._text[self._body_offset:])
        elif self._path is not None:
            with open(self._path, "rb") as handle:
                handle.seek(self._body_offset)
                yield io.TextIOWrapper(handle, encoding="utf-8", errors="replace", newline=None)
        else:
            if self._consumed or self._lines is None:
                raise VcdError("这个 VCD 输入只能按行读取一次；需要多次查询时请传入 bytes、文本或文件路径。",
                               code="consumed")
            self._consumed = True
            prefix = [self._body_prefix] if self._body_prefix.strip() else []
            yield _chain(prefix, self._lines)

    # -- the streaming engine -----------------------------------------------

    def scan(
        self,
        watch: Iterable[str],
        on_group: Callable[[int, list[tuple[str, str]]], bool | None] | None = None,
        *,
        end: int | None = None,
        max_changes: int | None = None,
    ) -> ScanStats:
        """Stream the value changes once.

        ``on_group(time, changes)`` receives, per timestamp, the raw ``(code,
        value)`` changes of the watched identifier codes in file order (vectors
        without the ``b`` prefix, reals prefixed with ``r``).  Returning ``True``
        stops the scan.  Values inside ``$dumpoff`` blocks are not real changes
        and are skipped; the off intervals are reported in the stats.
        """

        watched = set(watch)
        budget = DEFAULT_MAX_CHANGES if max_changes is None else max(1, int(max_changes))
        stats = ScanStats(input_truncated=self.truncated)
        callback = on_group or (lambda _time, _group: None)
        group: list[tuple[str, str]] = []
        time = 0
        pending: str | None = None
        skipping = False
        dump_off = False
        changes = 0
        scalar = _SCALAR_CHARS

        def finish(reason: str | None) -> ScanStats:
            stats.changes = changes
            stats.stopped = reason
            return stats

        with self._body() as lines:
            for line in lines:
                for token in line.split():
                    if skipping:
                        if token == "$end":
                            skipping = False
                        continue
                    if pending is not None:
                        changes += 1
                        if not dump_off and token in watched:
                            group.append((token, pending))
                        pending = None
                        continue
                    head = token[0]
                    if head == "#":
                        try:
                            stamp = int(token[1:])
                        except ValueError:
                            continue
                        if stats.first_time is None:
                            stats.first_time = stamp
                        if stamp != time:
                            if group:
                                stop = callback(time, group)
                                group = []
                                if stop:
                                    return finish("query_complete")
                            if end is not None and stamp > end:
                                return finish("time_window_end")
                            if changes >= budget:
                                return finish("max_changes")
                            time = stamp
                        stats.last_time = stamp
                    elif head in scalar:
                        changes += 1
                        if not dump_off and len(token) > 1:
                            code = token[1:]
                            if code in watched:
                                group.append((code, head))
                    elif head in "bB":
                        pending = token[1:]
                    elif head in "rR":
                        pending = "r" + token[1:]
                    elif head in "sS":
                        pending = "s" + token[1:]
                    elif head == "$":
                        if token == "$dumpoff":
                            if not dump_off:
                                dump_off = True
                                stats.dumpoff.append([time, None])
                        elif token == "$dumpon":
                            if dump_off:
                                dump_off = False
                                stats.dumpoff[-1][1] = time
                        elif token not in ("$end", "$dumpvars", "$dumpall"):
                            skipping = True  # $comment and unknown blocks run until $end
        if group and callback(time, group):
            return finish("query_complete")
        if stats.last_time is None and stats.first_time is None and changes:
            stats.first_time = stats.last_time = 0
        return finish(None)

    # -- time and naming helpers ----------------------------------------------

    @property
    def timescale_fs(self) -> int | None:
        return self.header.timescale_fs

    def parse_time(self, value: TimeArg) -> int | None:
        """``120000`` (ticks), ``"120000"``, ``"120ns"`` or ``"1.5 us"`` -> ticks."""

        if value is None:
            return None
        if isinstance(value, bool):
            raise VcdError("时间不能是布尔值。", code="invalid_time")
        if isinstance(value, int):
            if value < 0:
                raise VcdError("时间不能是负数。", code="invalid_time")
            if value > MAX_TICKS:
                raise VcdError(_time_out_of_range(value), code="invalid_time")
            return value
        text = str(value).strip()
        match = _TIME_RE.match(text)
        if not match:
            raise VcdError(
                f"无法识别的时间“{value}”：请写成 VCD 时间单位的整数（如 120000）或带单位的时间（如 120ns、1.5us）。",
                code="invalid_time",
            )
        # The exponent is unbounded: decimal signals Overflow beyond its range, and the
        # range check comes before int() because int() of a huge Decimal runs for seconds.
        try:
            number = Decimal(match.group(1) + (f"e{match.group(2)}" if match.group(2) else ""))
            unit = match.group(3)
            unit = _UNIT_ALIASES.get(unit, _UNIT_ALIASES.get(unit.lower(), unit.lower()))
            if unit:
                if unit not in UNIT_FS:
                    raise VcdError(f"不认识的时间单位“{match.group(3)}”，可用 s、ms、us、ns、ps、fs。", code="invalid_time")
                if self.timescale_fs is None:
                    raise VcdError("这个 VCD 没有 $timescale，只能用原始时间单位（整数）指定时间。", code="invalid_time")
                number = number * UNIT_FS[unit] / self.timescale_fs
            ticks = number.to_integral_value(rounding=ROUND_HALF_UP)
        except ArithmeticError:
            raise VcdError(_time_out_of_range(value), code="invalid_time") from None
        if ticks > MAX_TICKS:
            raise VcdError(_time_out_of_range(value), code="invalid_time")
        return int(ticks)

    def format_time(self, ticks: int | None) -> str | None:
        return format_time(ticks, self.timescale_fs)

    def _t(self, ticks: int | None, time_format: TimeFormat) -> int | str | None:
        if ticks is None or time_format == "ticks":
            return ticks
        return format_time(ticks, self.timescale_fs)

    def _window(self, start: TimeArg, end: TimeArg) -> tuple[int | None, int | None]:
        start_t, end_t = self.parse_time(start), self.parse_time(end)
        if start_t is not None and end_t is not None and end_t < start_t:
            raise VcdError("时间窗口的结束时间早于开始时间。", code="invalid_time")
        return start_t, end_t

    def _suggest(self, spec: str, limit: int = 8) -> list[str]:
        leaf = _strip_full_range(spec).rpartition(".")[2].strip("*?").lower()
        if not leaf:
            return []
        by_leaf: dict[str, list[str]] = {}
        for var in self.header.vars:
            by_leaf.setdefault(var.leaf.lower(), []).append(var.path)
        found: list[str] = []
        for close in difflib.get_close_matches(leaf, list(by_leaf), n=limit, cutoff=0.6):
            found.extend(by_leaf[close])
        for var in self.header.vars:
            if leaf in var.leaf.lower() and var.path not in found:
                found.append(var.path)
        return found[:limit]

    def resolve(self, spec: str, notes: list[str] | None = None) -> VcdVar:
        """Exact path, the path without a full bit range, or a unique ``.suffix``."""

        text = spec.strip()
        if not text:
            raise VcdError("信号名为空。", code="signal_not_found")
        header = self.header
        for candidate in (text, _strip_full_range(text)):
            if candidate in header.by_path:
                return header.by_path[candidate]
        bare = _strip_full_range(text)
        suffix = "." + bare
        matches = [var for var in header.vars if var.path.endswith(suffix)]
        if not matches:
            lowered = suffix.lower()
            matches = [
                var for var in header.vars
                if var.path.lower().endswith(lowered) or var.path.lower() == bare.lower()
            ]
        if len(matches) == 1:
            return matches[0]
        if matches:
            shallow = min(var.depth for var in matches)
            top = [var for var in matches if var.depth == shallow]
            if len({var.code for var in matches}) == 1 or len(top) == 1:
                chosen = top[0]
                others = [var.path for var in matches if var is not chosen]
                if notes is not None and len({var.code for var in matches}) > 1:
                    notes.append(f"“{text}”匹配到多个信号，已选层次最浅的 {chosen.path}；其他：{'、'.join(others[:5])}。")
                return chosen
            raise VcdError(
                f"信号名“{text}”不唯一，请写出更完整的层次路径。",
                code="ambiguous_signal",
                candidates=[var.path for var in matches[:12]],
            )
        raise VcdError(f"在 VCD 中找不到信号“{text}”。", code="signal_not_found", candidates=self._suggest(text))

    def _glob(self, pattern: str) -> list[VcdVar]:
        lowered = pattern.strip().lower()
        return [
            var for var in self.header.vars
            if fnmatch.fnmatchcase(var.path.lower(), lowered) or fnmatch.fnmatchcase(var.leaf.lower(), lowered)
        ]

    def resolve_many(
        self, specs: Sequence[str], notes: list[str] | None = None, *, max_signals: int = MAX_QUERY_SIGNALS
    ) -> list[VcdVar]:
        """Resolve names and ``*``/``?`` globs (matched on the full path or the leaf name)."""

        found: list[VcdVar] = []
        seen: set[str] = set()
        for spec in specs:
            if "*" in spec or "?" in spec:
                matched = self._glob(spec)
                if not matched:
                    raise VcdError(f"没有信号匹配“{spec}”。", code="signal_not_found", candidates=self._suggest(spec))
            else:
                matched = [self.resolve(spec, notes)]
            for var in matched:
                if var.path not in seen:
                    seen.add(var.path)
                    found.append(var)
        if not found:
            raise VcdError("没有指定要分析的信号。", code="signal_not_found")
        if len(found) > max_signals:
            if notes is not None:
                notes.append(f"匹配到 {len(found)} 个信号，只分析前 {max_signals} 个；请缩小名称或通配符范围。")
            found = found[:max_signals]
        return found

    def find_clock(self, spec: str | None = None, *, near: str = "", notes: list[str] | None = None) -> VcdVar:
        """The named clock, or a 1-bit clock-like signal closest to scope ``near``."""

        if spec:
            var = self.resolve(spec, notes)
            if var.width != 1 or not var.is_bits:
                raise VcdError(f"{var.path} 是 {var.width} 位信号，不能作为时钟。", code="invalid_clock")
            return var
        exact = {name: rank for rank, name in enumerate(_CLOCK_EXACT)}
        candidates = []
        for var in self.header.vars:
            if var.width != 1 or not var.is_bits or var.kind in _CONSTANT_KINDS:
                continue
            leaf = var.leaf.lower()
            if leaf in exact:
                candidates.append((exact[leaf], var))
            elif _CLOCK_LOOSE_RE.match(leaf):
                candidates.append((len(exact), var))
        if not candidates:
            hints = [var.path for var in self.header.vars if "clk" in var.leaf.lower() or "clock" in var.leaf.lower()]
            raise VcdError("没有找到时钟信号，请用 clock 参数指定。", code="clock_not_found", candidates=hints[:10])
        scope = near
        while True:
            local = [(rank, var) for rank, var in candidates if var.scope == scope]
            if local:
                return min(local, key=lambda item: (item[0], item[1].path))[1]
            if not scope:
                break
            scope = scope.rpartition(".")[0]
        return min(candidates, key=lambda item: (item[1].depth, item[0], item[1].path))[1]

    # -- shared reporting -------------------------------------------------------

    def _scan_info(self, stats: ScanStats, time_format: TimeFormat, notes: list[str]) -> dict[str, Any]:
        info: dict[str, Any] = {
            "first_time": self._t(stats.first_time, time_format),
            "scanned_until": self._t(stats.last_time, time_format),
            "changes_scanned": stats.changes,
        }
        if stats.stopped:
            info["stopped"] = stats.stopped
        if stats.stopped == "max_changes":
            notes.append(
                f"为控制耗时，扫描处理了 {stats.changes} 个值变化后在 {self.format_time(stats.last_time)} 停止；"
                "可以用 start/end 缩小时间窗口后再查。"
            )
        if stats.input_truncated and stats.stopped is None:
            info["input_truncated"] = True
            notes.append(
                f"只读取了 VCD 文件的前一部分，分析截止到 {self.format_time(stats.last_time)}，之后的波形没有看到。"
                "可以缩短仿真时间、只 dump 关心的模块（如 $dumpvars(1, tb.dut)），或提高读取上限。"
            )
        if stats.dumpoff:
            info["dumpoff"] = [[self._t(a, time_format), self._t(b, time_format)] for a, b in stats.dumpoff]
            for a, b in stats.dumpoff:
                until = self.format_time(b) if b is not None else "文件末尾"
                notes.append(f"{self.format_time(a)} 到 {until} 之间关闭了 dump（$dumpoff），这段时间没有波形数据。")
        return info

    def _value_text(self, value: str | None, var: VcdVar) -> str | None:
        return _format_bits(value, var.width if var.is_bits else 0)

    # -- queries ---------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        header = self.header
        return {
            "timescale": header.timescale,
            "date": header.date,
            "version": header.version,
            "signals": len(header.vars),
            "scopes": len(header.scopes),
        }

    def time_range(self, *, max_changes: int | None = None, time_format: TimeFormat = "text") -> dict[str, Any]:
        notes: list[str] = []
        stats = self.scan((), None, max_changes=max_changes)
        info = self._scan_info(stats, time_format, notes)
        return {"start": info["first_time"], "end": info["scanned_until"], "scan": info, "notes": notes}

    def list_signals(self, patterns: Sequence[str] = (), *, limit: int = 200) -> dict[str, Any]:
        """Signals whose path contains a pattern (case-insensitive) or matches a ``*``/``?`` glob."""

        header = self.header
        lowered = [pattern.strip().lower() for pattern in patterns if pattern.strip()]
        if lowered:
            matched = []
            for var in header.vars:
                path, leaf = var.path.lower(), var.leaf.lower()
                for pattern in lowered:
                    if ("*" in pattern or "?" in pattern):
                        if fnmatch.fnmatchcase(path, pattern) or fnmatch.fnmatchcase(leaf, pattern):
                            matched.append(var)
                            break
                    elif pattern in path:
                        matched.append(var)
                        break
        else:
            matched = list(header.vars)
        counts: dict[str, int] = {}
        for var in header.vars:
            counts[var.scope] = counts.get(var.scope, 0) + 1
        scopes = [{"scope": scope, "signals": counts.get(scope, 0)} for scope in header.scopes[:60]]
        notes = []
        if len(header.scopes) > 60:
            notes.append(f"共有 {len(header.scopes)} 个作用域，只列出前 60 个。")
        if len(matched) > limit:
            notes.append(f"匹配到 {len(matched)} 个信号，只列出前 {limit} 个；可以加过滤条件。")
        if lowered and not matched:
            notes.append("没有信号匹配这些过滤条件；不带 signals 参数可以列出全部信号。")
        return {
            "total_signals": len(header.vars),
            "matched": len(matched),
            "signals": [var.describe() for var in matched[:limit]],
            "scopes": scopes,
            "notes": notes,
        }

    def values(
        self,
        signals: Sequence[str],
        *,
        start: TimeArg = None,
        end: TimeArg = None,
        limit: int = 100,
        max_changes: int | None = None,
        time_format: TimeFormat = "text",
    ) -> dict[str, Any]:
        """Value at the window start and the change list of each signal inside the window.

        ``initial`` is the dumped value when the window opens at the first
        timestamp (no ``start``, or ``start`` at or before it), else the value
        just before ``start``.  A signal's first value (a late ``$dumpvars``)
        is its ``initial`` value, not a change.
        """

        notes: list[str] = []
        variables = self.resolve_many(signals, notes)
        start_t, end_t = self._window(start, end)
        codes = {var.code: var for var in variables}
        norm = {code: _normalizer(var) for code, var in codes.items()}
        current: dict[str, str | None] = dict.fromkeys(codes)
        initial: dict[str, str | None] = {}
        changes: dict[str, list[tuple[int, str]]] = {code: [] for code in codes}
        counts = dict.fromkeys(codes, 0)
        rises = dict.fromkeys(codes, 0)
        falls = dict.fromkeys(codes, 0)
        last_change: dict[str, int | None] = dict.fromkeys(codes)
        opened = seen = False

        def apply(group: list[tuple[str, str]]) -> None:
            for code, raw in group:
                current[code] = norm[code](raw)

        def on_group(time: int, group: list[tuple[str, str]]) -> None:
            nonlocal opened, seen
            if not opened:
                first, seen = not seen, True
                if start_t is not None and time < start_t:
                    apply(group)
                    return
                opened = True
                if first:  # the first timestamp holds the dumped initial values
                    apply(group)
                    initial.update(current)
                    return
                initial.update(current)
            for code, raw in group:
                value = norm[code](raw)
                previous = current[code]
                if value == previous:
                    continue
                current[code] = value
                if previous is None:
                    initial[code] = value
                    continue
                counts[code] += 1
                last_change[code] = time
                if previous == "0" and value == "1":
                    rises[code] += 1
                elif previous == "1" and value == "0":
                    falls[code] += 1
                if len(changes[code]) < limit:
                    changes[code].append((time, value))

        stats = self.scan(codes, on_group, end=end_t, max_changes=max_changes)
        if not opened:
            initial.update(current)
        result = []
        for var in variables:
            code = var.code
            item: dict[str, Any] = {
                "path": var.path,
                "width": var.width,
                "initial": self._value_text(initial.get(code), var),
                "changes": [[self._t(t, time_format), self._value_text(v, var)] for t, v in changes[code]],
                "change_count": counts[code],
                "final": self._value_text(current[code], var),
            }
            if var.width == 1 and var.is_bits:
                item["rises"] = rises[code]
                item["falls"] = falls[code]
            if counts[code] > len(changes[code]):
                item["omitted_changes"] = counts[code] - len(changes[code])
                item["last_change"] = self._t(last_change[code], time_format)
            if initial.get(code) is None and current[code] is None:
                notes.append(f"{var.path} 在这段时间里没有任何值（可能没有被 dump）。")
            result.append(item)
        if any("omitted_changes" in item for item in result):
            notes.append(f"每个信号最多列出 {limit} 个变化；可以缩小时间窗口查看后面的变化。")
        return {
            "window": {"start": self._t(start_t, time_format), "end": self._t(end_t, time_format)},
            "signals": result,
            "scan": self._scan_info(stats, time_format, notes),
            "notes": notes,
        }

    def toggles(
        self,
        signals: Sequence[str],
        *,
        start: TimeArg = None,
        end: TimeArg = None,
        limit: int = 100,
        max_signals: int = 2000,
        max_changes: int | None = None,
        time_format: TimeFormat = "text",
    ) -> dict[str, Any]:
        """Change counts per signal in the window; lists the signals that never changed."""

        notes: list[str] = []
        variables = self.resolve_many(signals, notes, max_signals=max_signals)
        start_t, end_t = self._window(start, end)
        codes: dict[str, VcdVar] = {}
        aliases: dict[str, list[str]] = {}
        for var in variables:  # aliased nets (same identifier code) are reported once
            if var.code in codes:
                aliases.setdefault(var.code, []).append(var.path)
            else:
                codes[var.code] = var
        norm = {code: _normalizer(var) for code, var in codes.items()}
        current: dict[str, str | None] = dict.fromkeys(codes)
        counts = dict.fromkeys(codes, 0)
        rises = dict.fromkeys(codes, 0)
        first_change: dict[str, int | None] = dict.fromkeys(codes)
        last_change: dict[str, int | None] = dict.fromkeys(codes)
        opened = False

        def on_group(time: int, group: list[tuple[str, str]]) -> None:
            nonlocal opened
            # The first timestamp holds the dumped initial values, and a signal's first value
            # (a late $dumpvars) is where it starts: neither is a change.
            counting = opened and (start_t is None or time >= start_t)
            opened = True
            for code, raw in group:
                value = norm[code](raw)
                previous = current[code]
                current[code] = value
                if not counting or previous is None or value == previous:
                    continue
                counts[code] += 1
                if previous == "0" and value == "1":
                    rises[code] += 1
                if first_change[code] is None:
                    first_change[code] = time
                last_change[code] = time

        stats = self.scan(codes, on_group, end=end_t, max_changes=max_changes)
        rows = []
        never = []
        for code, var in codes.items():
            alias = {"aliases": aliases[code][:4]} if code in aliases else {}
            if counts[code] == 0:
                never.append({"path": var.path, "value": self._value_text(current[code], var), **alias})
                continue
            row: dict[str, Any] = {
                "path": var.path,
                "width": var.width,
                "changes": counts[code],
                "first_change": self._t(first_change[code], time_format),
                "last_change": self._t(last_change[code], time_format),
                "final": self._value_text(current[code], var),
                **alias,
            }
            if var.width == 1 and var.is_bits:
                row["rises"] = rises[code]
            rows.append(row)
        rows.sort(key=lambda row: (-row["changes"], row["path"]))
        if len(rows) > limit:
            notes.append(f"有变化的信号共 {len(rows)} 个，只列出变化最多的 {limit} 个。")
        if len(never) > limit:
            notes.append(f"没有变化的信号共 {len(never)} 个，只列出前 {limit} 个。")
        return {
            "window": {"start": self._t(start_t, time_format), "end": self._t(end_t, time_format)},
            "checked": len(variables),
            "changed": rows[:limit],
            "never_changed": never[:limit],
            "never_changed_total": len(never),
            "scan": self._scan_info(stats, time_format, notes),
            "notes": notes,
        }

    def first_x(
        self,
        signals: Sequence[str] = (),
        *,
        start: TimeArg = None,
        end: TimeArg = None,
        limit: int = 30,
        max_changes: int | None = None,
        time_format: TimeFormat = "text",
    ) -> dict[str, Any]:
        """Where X/Z first appears.

        ``became_x`` lists known -> X transitions (values with an x bit) in time
        order: the earliest one is the best root-cause candidate for X
        propagation.  ``became_z`` lists known -> Z transitions (z bits, no x)
        apart from them: a tri-state bus releasing after an access, or a signal
        that lost its driver.  ``never_known`` lists signals that are X/Z for the
        whole window (never reset or never driven); ``x_at_end`` the ones that
        were known once and end with an x bit.  Without ``signals`` every
        bit-valued, non-parameter signal is checked.
        """

        notes: list[str] = []
        explicit = bool(signals)
        if explicit:
            variables = self.resolve_many(signals, notes)
        else:
            variables = [var for var in self.header.vars if var.is_bits and var.kind not in _CONSTANT_KINDS]
            if len(variables) > MAX_FIRST_X_SIGNALS:
                notes.append(f"信号太多，只检查前 {MAX_FIRST_X_SIGNALS} 个。")
                variables = variables[:MAX_FIRST_X_SIGNALS]
        start_t, end_t = self._window(start, end)
        codes: dict[str, VcdVar] = {}
        for var in variables:
            codes.setdefault(var.code, var)
        norm = {code: _normalizer(var) for code, var in codes.items()}
        current: dict[str, str | None] = dict.fromkeys(codes)
        first_xz: dict[str, tuple[int, str]] = {}
        first_known: dict[str, int] = {}
        # Kept apart because a bus released to z is routine, while an x is a fault to trace.
        became: dict[str, dict[str, tuple[int, str, str]]] = {"x": {}, "z": {}}
        became_count = {"x": dict.fromkeys(codes, 0), "z": dict.fromkeys(codes, 0)}
        opened = start_t is None

        def seed(time: int) -> None:
            for code, value in current.items():
                if value is None:
                    continue
                if _has_xz(value):
                    first_xz.setdefault(code, (time, value))
                else:
                    first_known.setdefault(code, time)

        def on_group(time: int, group: list[tuple[str, str]]) -> None:
            nonlocal opened
            if not opened:
                if time < start_t:  # type: ignore[operator]
                    for code, raw in group:
                        current[code] = norm[code](raw)
                    return
                seed(start_t)  # type: ignore[arg-type]
                opened = True
            for code, raw in group:
                value = norm[code](raw)
                previous = current[code]
                if value == previous:
                    continue
                current[code] = value
                if _has_xz(value):
                    first_xz.setdefault(code, (time, value))
                    if previous is not None and not _has_xz(previous):
                        kind = "x" if "x" in value else "z"
                        became_count[kind][code] += 1
                        became[kind].setdefault(code, (time, value, previous))
                else:
                    first_known.setdefault(code, time)

        stats = self.scan(codes, on_group, end=end_t, max_changes=max_changes)
        if not opened and start_t is not None:
            seed(start_t)

        def names(code: str) -> dict[str, Any]:
            var = codes[code]
            aliases = [alias.path for alias in self.header.by_code.get(code, []) if alias.path != var.path]
            item: dict[str, Any] = {"path": var.path, "width": var.width}
            if aliases:
                item["aliases"] = aliases[:4]
            return item

        def change(kind: str, var: VcdVar) -> dict[str, Any]:
            t, v, p = became[kind][var.code]
            time_text = self._t(t, time_format)
            return {"time": time_text, "value": self._value_text(v, var), "previous": self._value_text(p, var)}

        def counted(kind: str, var: VcdVar) -> dict[str, Any] | None:
            if var.code not in became[kind]:
                return None
            return {**change(kind, var), "count": became_count[kind][var.code]}

        result: dict[str, Any] = {
            "window": {"start": self._t(start_t, time_format), "end": self._t(end_t, time_format)},
            "checked": len(codes),
        }
        became_rows = {
            kind: sorted(found, key=lambda code: (found[code][0], codes[code].path)) for kind, found in became.items()
        }
        if explicit:
            rows = []
            for var in variables:
                code = var.code
                row: dict[str, Any] = {"path": var.path, "width": var.width}
                if code in first_xz:
                    t, v = first_xz[code]
                    row["first_xz"] = {"time": self._t(t, time_format), "value": self._value_text(v, var)}
                else:
                    row["first_xz"] = None
                row["first_known"] = self._t(first_known.get(code), time_format)
                row["became_x"] = counted("x", var)
                row["became_z"] = counted("z", var)
                row["final"] = self._value_text(current[code], var)
                rows.append(row)
            result["signals"] = rows
        else:
            for kind in ("x", "z"):
                ordered = became_rows[kind]
                result[f"became_{kind}"] = [{**names(code), **change(kind, codes[code])} for code in ordered[:limit]]
                result[f"became_{kind}_total"] = len(ordered)
            never = [code for code in codes if code not in first_known and current[code] is not None]
            never.sort(key=lambda code: codes[code].path)
            result["never_known"] = [
                {**names(code), "value": self._value_text(current[code], codes[code])} for code in never[:limit]
            ]
            result["never_known_total"] = len(never)
            stuck_x = [code for code in codes if code in first_known and "x" in (current[code] or "")]
            stuck_x.sort(key=lambda code: codes[code].path)
            result["x_at_end"] = [codes[code].path for code in stuck_x[:limit]]
            late = [  # a bus that starts undriven (z) is not initialized from X
                (first_known[code], code) for code in codes
                if code in first_known and code in first_xz and first_xz[code][0] <= first_known[code]
                and "x" in first_xz[code][1]
            ]
            if late:
                time, code = max(late)
                result["initialized_from_x"] = {
                    "count": len(late),
                    "last": {"path": codes[code].path, "time": self._t(time, time_format)},
                }
        if became_rows["x"]:
            code = became_rows["x"][0]
            notes.append(
                f"最早由已知值变成 X 的是 {codes[code].path}（{self.format_time(became['x'][code][0])}）。"
                "X 会沿组合逻辑和寄存器向后传播，"
                "应从最早出现 X 的信号往前查它的驱动源：未初始化的存储器、没有复位的寄存器、悬空的输入或多驱动冲突。"
            )
        elif became_rows["z"]:
            code = became_rows["z"][0]
            notes.append(
                f"没有信号由已知值变成 X；最早由已知值变成高阻 Z 的是 {codes[code].path}"
                f"（{self.format_time(became['z'][code][0])}）。三态总线（如 base_ram_data）在访问结束后释放成 z 是正常的；"
                "普通信号变成 z 说明它失去了驱动，检查驱动它的 assign 和端口连接。"
            )
        floating = [code for code in codes if current[code] is not None and set(current[code] or "") == {"z"}]
        if floating and not explicit:
            sample = "、".join(sorted(codes[code].path for code in floating)[:5])
            notes.append(
                f"有 {len(floating)} 个信号最后是高阻 z（如 {sample}）：没有任何驱动。三态总线空闲时是正常的，"
                "普通 wire 出现 z 通常说明端口没连上或驱动语句被删掉了。"
            )
        result["scan"] = self._scan_info(stats, time_format, notes)
        result["notes"] = notes
        return result

    # -- clocked queries ----------------------------------------------------------

    def _clocked_scan(
        self,
        clock: VcdVar,
        variables: Sequence[VcdVar],
        on_edge: Callable[[int, dict[str, str]], bool | None],
        *,
        start: int | None,
        end: int | None,
        max_changes: int | None,
    ) -> tuple[ScanStats, int]:
        """Call ``on_edge(time, state)`` at each rising clock edge with the pre-edge values."""

        codes: dict[str, VcdVar] = {clock.code: clock}
        for var in variables:
            codes.setdefault(var.code, var)
        norm = {code: _normalizer(var) for code, var in codes.items()}
        state: dict[str, str] = dict.fromkeys(codes, "x")
        clock_code = clock.code
        edges = 0

        def on_group(time: int, group: list[tuple[str, str]]) -> bool | None:
            nonlocal edges
            new_clock = None
            for code, raw in group:
                if code == clock_code:
                    new_clock = norm[code](raw)
            if new_clock == "1" and state[clock_code] != "1" and (start is None or time >= start):
                edges += 1
                if on_edge(time, state):
                    return True
            for code, raw in group:
                state[code] = norm[code](raw)
            return None

        stats = self.scan(codes, on_group, end=end, max_changes=max_changes)
        return stats, edges

    def stuck(
        self,
        request: Sequence[str] = (),
        response: Sequence[str] = (),
        *,
        prefix: str | None = None,
        clock: str | None = None,
        context: Sequence[str] = (),
        min_cycles: int = 16,
        start: TimeArg = None,
        end: TimeArg = None,
        limit: int = 20,
        max_changes: int | None = None,
        time_format: TimeFormat = "text",
    ) -> dict[str, Any]:
        """Find requests held high without a response for at least ``min_cycles`` rising edges.

        ``request`` signals must all be 1 (e.g. ``cyc`` and ``stb``); any
        ``response`` signal at 1 ends the wait (e.g. ``ack``, ``err``).  With a
        Wishbone ``prefix`` those lists and the context (address, write enable,
        byte select) are filled in automatically.
        """

        notes: list[str] = []
        min_cycles = max(1, int(min_cycles))
        bus: dict[str, VcdVar] | None = None
        if prefix is not None or not request:
            bus, perspective = self._wishbone_bus(prefix, notes)
            request_vars = [bus[role] for role in ("cyc", "stb") if role in bus]
            response_vars = [bus[role] for role in ("ack", "err", "rty") if role in bus]
            context_vars = [bus[role] for role in ("adr", "we", "sel") if role in bus]
        else:
            request_vars = self.resolve_many(request, notes, max_signals=8)
            if not response:
                raise VcdError("stuck 模式需要 response（应答信号，如 ack）。", code="missing_signals")
            response_vars = self.resolve_many(response, notes, max_signals=8)
            context_vars = []
        if context:
            context_vars = [*context_vars, *self.resolve_many(context, notes, max_signals=8)]
        start_t, end_t = self._window(start, end)
        clk = self.find_clock(clock, near=request_vars[0].scope, notes=notes)
        request_codes = [var.code for var in request_vars]
        response_codes = [var.code for var in response_vars]
        intervals: list[dict[str, Any]] = []
        totals = {"handshakes": 0, "max_latency": 0, "stuck": 0}
        waiting = {"cycles": 0, "start": None, "context": None, "seen": None}

        def snapshot(state: dict[str, str]) -> dict[str, Any]:
            return {var.path: self._value_text(state[var.code], var) for var in context_vars}

        def close(time: int | None, status: str) -> None:
            cycles = waiting["cycles"]  # rising edges that saw the request without a response
            if cycles >= min_cycles:
                totals["stuck"] += 1
                if len(intervals) < limit:
                    seen = waiting["seen"] or {}
                    intervals.append({
                        "start": self._t(waiting["start"], time_format),
                        "end": self._t(time, time_format),
                        "cycles": cycles,
                        "status": status,
                        "context": waiting["context"],
                        "response_values": {
                            var.path: sorted(seen.get(var.code, set())) for var in response_vars
                        },
                    })
            waiting.update(cycles=0, start=None, context=None, seen=None)

        def on_edge(time: int, state: dict[str, str]) -> None:
            active = all(state[code] == "1" for code in request_codes)
            answered = any(state[code] == "1" for code in response_codes)
            if active and not answered:
                if waiting["cycles"] == 0:
                    waiting.update(start=time, context=snapshot(state), seen={code: set() for code in response_codes})
                waiting["cycles"] += 1
                for code in response_codes:
                    waiting["seen"][code].add(_format_bits(state[code], 1))
            elif active:
                totals["handshakes"] += 1
                totals["max_latency"] = max(totals["max_latency"], waiting["cycles"] + 1)
                close(time, "answered_late")
            elif waiting["cycles"]:
                close(time, "request_dropped")

        stats, edges = self._clocked_scan(
            clk, [*request_vars, *response_vars, *context_vars], on_edge,
            start=start_t, end=end_t, max_changes=max_changes,
        )
        pending = waiting["cycles"]
        if pending:
            close(None, "still_waiting")
            if pending < min_cycles:
                notes.append(f"波形结束时还有一个请求在等待（{pending} 个周期），仿真可能停得太早。")
        if edges == 0:
            notes.append(f"时钟 {clk.path} 在这段时间里没有上升沿，无法按周期分析。")
        for item in intervals:
            for path, values in item["response_values"].items():
                if any(value in ("x", "z") for value in values):
                    notes.append(
                        f"等待期间 {path} 是 X/Z：应答信号没有被驱动或没有复位，请检查从设备的 ack 逻辑和复位。"
                    )
                    break
        if any(item["status"] == "still_waiting" for item in intervals):
            notes.append("有请求一直等到波形结束都没有应答：检查地址译码是否选中了从设备、从设备是否看到了 stb、ack 是否会拉高。")
        return {
            "clock": clk.path,
            "request": [var.path for var in request_vars],
            "response": [var.path for var in response_vars],
            "min_cycles": min_cycles,
            "rising_edges": edges,
            "handshakes": totals["handshakes"],
            "max_latency_cycles": totals["max_latency"],
            "stuck_total": totals["stuck"],
            "stuck": intervals,
            "scan": self._scan_info(stats, time_format, notes),
            "notes": notes,
        }

    def uart(
        self,
        signal: str,
        *,
        baud: float | None = None,
        start: TimeArg = None,
        end: TimeArg = None,
        limit: int = 64,
        max_changes: int | None = None,
        time_format: TimeFormat = "text",
    ) -> dict[str, Any]:
        """Estimate the bit time of a UART TX line and decode 8N1 frames (LSB first)."""

        notes: list[str] = []
        var = self.resolve(signal, notes)
        if var.width != 1 or not var.is_bits:
            raise VcdError(f"{var.path} 是 {var.width} 位信号；UART 分析需要 1 位的串口线（如 txd）。", code="invalid_signal")
        start_t, end_t = self._window(start, end)
        norm = _normalizer(var)
        times: list[int] = []
        values: list[str] = []
        state = {"value": None}
        overflow = {"hit": False}

        def on_group(time: int, group: list[tuple[str, str]]) -> bool | None:
            value = norm(group[-1][1])
            if start_t is not None and time < start_t:
                state["value"] = value
                return None
            if not times and state["value"] is not None and start_t is not None:
                times.append(start_t)
                values.append(state["value"])
            if values and values[-1] == value:
                return None
            times.append(time)
            values.append(value)
            if len(times) >= MAX_UART_EDGES:
                overflow["hit"] = True
                return True
            return None

        stats = self.scan({var.code}, on_group, end=end_t, max_changes=max_changes)
        if overflow["hit"]:
            notes.append(f"跳变太多，只分析了前 {MAX_UART_EDGES} 个；可以用 start/end 缩小时间窗口。")
        scale = self.timescale_fs
        result: dict[str, Any] = {"signal": var.path}
        # Low pulses lie inside a frame (start bit, zero data bits); high pulses may
        # include the idle gap between frames, so they are only a fallback.
        widths = [
            times[i + 1] - times[i]
            for i in range(1, len(times) - 1)
            if values[i] == "0" and times[i + 1] > times[i]
        ]
        if len(widths) < 2:
            widths = [
                times[i + 1] - times[i]
                for i in range(1, len(times) - 1)
                if values[i] in ("0", "1") and times[i + 1] > times[i]
            ]
        bit_time = _estimate_bit_time(widths)
        expected_ticks = None
        if baud and scale:
            expected_ticks = Decimal(UNIT_FS["s"]) / Decimal(str(baud)) / scale
        decode_ticks: Decimal | None = None
        if bit_time is not None:
            result["bit_time"] = self._t(int(bit_time.to_integral_value(ROUND_HALF_UP)), time_format)
            if scale:
                estimated = Decimal(UNIT_FS["s"]) / (bit_time * scale)
                nearest = min(STANDARD_BAUDS, key=lambda rate: abs(float(estimated) / rate - 1))
                error = (float(estimated) / nearest - 1) * 100
                result["estimated_baud"] = round(float(estimated), 1)
                result["nearest_standard_baud"] = nearest
                result["error_percent"] = round(error, 2)
                if abs(error) > 2.5:
                    notes.append(
                        f"估计的波特率 {float(estimated):.0f} 与最接近的标准值 {nearest} 相差 {error:+.1f}%，"
                        "超出了串口通常能容忍的范围（约 ±2%~3%）：检查分频系数是否按实际时钟频率计算。"
                    )
                elif abs(error) > 0.5:
                    notes.append(
                        f"估计的波特率与 {nearest} 相差 {error:+.2f}%（分频取整造成），通常仍能正常收发。"
                    )
            decode_ticks = bit_time
            if expected_ticks is not None:
                ratio = bit_time / expected_ticks
                nearest_multiple = ratio.to_integral_value(ROUND_HALF_UP)
                if abs(ratio - 1) <= Decimal("0.03"):
                    pass
                elif nearest_multiple >= 2 and abs(ratio - nearest_multiple) < Decimal("0.1"):
                    decode_ticks = expected_ticks
                    notes.append("线上的脉冲都是期望位宽的整数倍，按给定的 baud 解码。")
                else:
                    notes.append(
                        f"实际位宽对应约 {result.get('estimated_baud', '?')} baud，与期望的 {baud:g} 不符："
                        "接收端按期望波特率会收到乱码，请检查波特率分频。下面按实际位宽解码。"
                    )
            if len(widths) < 4:
                notes.append("跳变很少，位宽估计可能不准；最好让波形包含几个完整字节。")
        elif expected_ticks is not None:
            decode_ticks = expected_ticks
        if decode_ticks is None:
            notes.append(
                "这段时间里线上没有足够的跳变：可能一直空闲为 1、一直是 X/Z，或者根本没有发送数据。"
                "也请确认选的是发送线（txd），而不是接收线。"
            )
            result.update(frames=[], text="", frame_errors=0)
        else:
            frames, frame_errors = _decode_frames(times, values, decode_ticks, limit, stats.last_time)
            result["frames"] = [
                {
                    "time": self._t(frame["time"], time_format),
                    "byte": frame["byte"],
                    **({"error": frame["error"]} if frame.get("error") else {}),
                }
                for frame in frames
            ]
            result["text"] = "".join(frame["char"] for frame in frames)
            result["frame_errors"] = frame_errors
            if frame_errors:
                notes.append(f"{frame_errors} 帧的停止位不是 1 或数据位不确定（帧错误）：波特率不对、帧格式不同或发送逻辑有误。")
            if len(frames) >= limit:
                notes.append(f"只解码了前 {limit} 个字节。")
            elif not frames:
                notes.append("这段时间里没有完整的 UART 帧（起始位到停止位）；帧可能跨越了时间窗口的边界。")
        if values and values[0] not in ("0", "1"):
            notes.append(f"{var.path} 一开始是 {values[0]}：复位前串口线不确定，发送模块应在复位时把 txd 置 1（空闲）。")
        result["changes"] = len(times)
        result["scan"] = self._scan_info(stats, time_format, notes)
        result["notes"] = notes
        return result

    # -- Wishbone ---------------------------------------------------------------

    def _lookup(self, name: str) -> VcdVar | None:
        var = self.header.by_path.get(name)
        if var is not None:
            return var
        try:
            return self.resolve(name)
        except VcdError:
            return None

    def _bus_from_prefix(self, prefix: str) -> tuple[dict[str, VcdVar], str] | None:
        prefixes = [prefix]
        scoped = prefix.rstrip(".")
        for scope in self.header.scopes:  # a module instance: look for wb_* ports inside it
            if scope == scoped or scope.endswith("." + scoped):
                prefixes += [scope + ".wb_", scope + "."]
        for candidate in prefixes:
            for perspective, roles in _WB_PERSPECTIVES.items():
                bus: dict[str, VcdVar] = {}
                for role, suffixes in roles.items():
                    for suffix in suffixes:
                        var = self._lookup(candidate + suffix)
                        if var is not None:
                            bus[role] = var
                            break
                if "stb" in bus and "ack" in bus:
                    return bus, perspective
        return None

    def wishbone_candidates(self) -> list[dict[str, str]]:
        found: list[dict[str, str]] = []
        seen: set[str] = set()
        for var in self.header.vars:
            if var.width != 1:
                continue
            match = _WB_CYC_RE.match(var.leaf)
            if not match:
                continue
            prefix = (var.scope + "." if var.scope else "") + match.group("pre")
            if prefix in seen:
                continue
            located = self._bus_from_prefix(prefix)
            if located is None:
                continue
            seen.add(prefix)
            found.append({"prefix": prefix, "perspective": located[1]})
        return found

    def _wishbone_bus(self, prefix: str | None, notes: list[str]) -> tuple[dict[str, VcdVar], str]:
        if prefix:
            located = self._bus_from_prefix(prefix.strip())
            if located is None:
                raise VcdError(
                    f"按前缀“{prefix}”找不到 Wishbone 的 stb/ack 信号（例如 {prefix}stb_o 和 {prefix}ack_i，"
                    "或者该模块实例里的 wb_stb_i 和 wb_ack_o）。",
                    code="bus_not_found",
                    candidates=[item["prefix"] for item in self.wishbone_candidates()],
                )
            return located
        candidates = self.wishbone_candidates()
        if not candidates:
            raise VcdError(
                "没有找到 Wishbone 总线信号（cyc/stb/ack）。请用 prefix 指定，或在 stuck 模式里直接给出请求和应答信号。",
                code="bus_not_found",
            )
        if len(candidates) > 1:
            raise VcdError(
                "VCD 里有多组 Wishbone 信号，请用 prefix 选择一组（主设备一侧如 tb.dut.wbm_，从设备一侧如 tb.dut.u_sram.wb_）。",
                code="ambiguous_bus",
                candidates=[f"{item['prefix']} ({item['perspective']})" for item in candidates],
            )
        located = self._bus_from_prefix(candidates[0]["prefix"])
        assert located is not None
        notes.append(f"自动选择了 Wishbone 信号组 {candidates[0]['prefix']}。")
        return located

    def wishbone(
        self,
        prefix: str | None = None,
        *,
        clock: str | None = None,
        start: TimeArg = None,
        end: TimeArg = None,
        limit: int = 50,
        max_changes: int | None = None,
        time_format: TimeFormat = "text",
    ) -> dict[str, Any]:
        """Classic Wishbone transactions sampled at rising clock edges (pre-edge values)."""

        notes: list[str] = []
        bus, perspective = self._wishbone_bus(prefix, notes)
        start_t, end_t = self._window(start, end)
        clk = self.find_clock(clock, near=bus["stb"].scope, notes=notes)
        transactions: list[dict[str, Any]] = []
        summary = {
            "transactions": 0, "reads": 0, "writes": 0, "errors": 0, "aborted": 0, "pending": 0,
            "max_latency_cycles": 0, "ack_without_request": 0, "ack_unknown_edges": 0,
            "changed_while_waiting": 0, "ack_held_over": 0,
        }
        slowest: dict[str, Any] = {}
        current: dict[str, Any] | None = None
        previous_ack = {"value": "0"}

        def value(role: str, state: dict[str, str]) -> str | None:
            var = bus.get(role)
            return None if var is None else state[var.code]

        def text(role: str, state: dict[str, str]) -> str | None:
            var = bus.get(role)
            return None if var is None else self._value_text(state[var.code], var)

        def _hold_key(state: dict[str, str]) -> tuple[str | None, ...]:
            writing = value("we", state) == "1"
            return (value("adr", state), value("we", state), value("sel", state),
                    value("dat_w", state) if writing else None)

        def finish(item: dict[str, Any], status: str, time: int | None) -> None:
            item["status"] = status
            item["end"] = time
            summary["transactions"] += 1
            if status == "err":
                summary["errors"] += 1
            elif status == "aborted":
                summary["aborted"] += 1
            elif status == "pending":
                summary["pending"] += 1
            if item["op"] == "W":
                summary["writes"] += 1
            elif item["op"] == "R":
                summary["reads"] += 1
            if status in ("ack", "err") and item["latency"] > summary["max_latency_cycles"]:
                summary["max_latency_cycles"] = item["latency"]
                slowest.update(start=item["start"], adr=item["adr"], latency=item["latency"])
            if len(transactions) < limit:
                transactions.append(item)

        def on_edge(time: int, state: dict[str, str]) -> None:
            nonlocal current
            cyc = value("cyc", state) if "cyc" in bus else "1"
            stb = value("stb", state)
            ack = value("ack", state) or "0"
            err = value("err", state) or "0"
            requesting = cyc == "1" and stb == "1"
            if requesting:
                if current is None:
                    we = value("we", state)
                    current = {
                        "start": time,
                        "op": "W" if we == "1" else ("R" if we == "0" else "?"),
                        "adr": text("adr", state),
                        "sel": text("sel", state),
                        "latency": 0,
                        "flags": [],
                        "_key": _hold_key(state),
                    }
                    if ack == "1" and previous_ack["value"] == "1":
                        current["flags"].append("ack_held_over")
                        summary["ack_held_over"] += 1
                current["latency"] += 1
                key = _hold_key(state)
                if key != current["_key"] and "changed_while_waiting" not in current["flags"]:
                    current["flags"].append("changed_while_waiting")
                    summary["changed_while_waiting"] += 1
                if ack == "1" or err == "1":
                    item = current
                    item["data"] = text("dat_w", state) if item["op"] == "W" else text("dat_r", state)
                    finish(item, "err" if err == "1" else "ack", time)
                    current = None
                elif ack not in ("0", "1") and "ack_unknown" not in current["flags"]:
                    current["flags"].append("ack_unknown")
                    summary["ack_unknown_edges"] += 1
            else:
                if current is not None:
                    finish(current, "aborted", time)
                    current = None
                if ack == "1" and previous_ack["value"] != "1":
                    summary["ack_without_request"] += 1
            previous_ack["value"] = ack

        roles = [var for var in bus.values()]
        stats, edges = self._clocked_scan(clk, roles, on_edge, start=start_t, end=end_t, max_changes=max_changes)
        if current is not None:
            finish(current, "pending", None)
        rendered = []
        for item in transactions:
            row = {
                "start": self._t(item["start"], time_format),
                "end": self._t(item["end"], time_format),
                "op": item["op"],
                "adr": item["adr"],
                "data": item.get("data"),
                "sel": item["sel"],
                "latency": item["latency"],
                "status": item["status"],
            }
            if item["flags"]:
                row["flags"] = item["flags"]
            rendered.append(row)
        if slowest:
            summary["slowest"] = {**slowest, "start": self._t(slowest["start"], time_format)}
        if edges == 0:
            notes.append(f"时钟 {clk.path} 在这段时间里没有上升沿，无法按周期分析。")
        if summary["pending"]:
            notes.append("最后一次传输一直没有收到 ack/err（波形结束时仍在等待）：从设备可能没有响应这个地址。")
        if summary["aborted"]:
            notes.append(f"{summary['aborted']} 次传输在收到 ack 之前 cyc/stb 就撤销了（主设备超时放弃或状态机提前跳走）。")
        if summary["ack_unknown_edges"]:
            notes.append("等待期间 ack 是 X/Z：从设备的 ack 没有复位或没有驱动。")
        if summary["ack_held_over"]:
            notes.append(
                "有传输在第一个周期就看到了上一笔留下的 ack（ack 连续两个周期为 1）：从设备的 ack 应只拉高一个周期，"
                "否则主设备会把下一笔请求当作已完成。"
            )
        if summary["changed_while_waiting"]:
            notes.append("有传输在等待 ack 期间地址/写数据/写使能变了：经典 Wishbone 要求主设备在 ack 之前保持这些信号不变。")
        if summary["ack_without_request"]:
            notes.append(
                f"有 {summary['ack_without_request']} 次 ack 在没有请求（cyc&stb）时拉高：从设备的 ack 逻辑可能没有用 stb 作条件，"
                "或者总线是流水线（pipelined）模式，需要按流水线规则看。"
            )
        if len(rendered) < summary["transactions"]:
            notes.append(f"共 {summary['transactions']} 次传输，只列出前 {limit} 次；可以用 start/end 查看后面的。")
        return {
            "bus": {
                "perspective": perspective,
                "signals": {role: var.path for role, var in bus.items()},
            },
            "clock": clk.path,
            "rising_edges": edges,
            "summary": summary,
            "transactions": rendered,
            "scan": self._scan_info(stats, time_format, notes),
            "notes": notes,
        }


# ---------------------------------------------------------------------------
# UART helpers
# ---------------------------------------------------------------------------


def _chain(first: Iterable[str], rest: Iterable[str]) -> Iterator[str]:
    yield from first
    yield from rest


def _estimate_bit_time(widths: Sequence[int]) -> Decimal | None:
    """One bit time from pulse widths: the shortest repeated pulse, refined by all multiples."""

    if not widths:
        return None
    ordered = sorted(widths)
    base = ordered[0]
    for width in ordered:  # the shortest width seen at least twice (a lone glitch is ignored)
        if bisect_right(ordered, width * 1.1) - bisect_left(ordered, width * 0.9) >= 2:
            base = width
            break
    total = Decimal(0)
    bits = 0
    for width in ordered:
        multiple = round(width / base)
        if 1 <= multiple <= 12 and abs(width / base - multiple) < 0.2:
            total += width
            bits += multiple
    if bits == 0:
        return Decimal(base)
    return total / bits


def _decode_frames(
    times: Sequence[int], values: Sequence[str], bit: Decimal, limit: int, scanned_until: int | None,
) -> tuple[list[dict[str, Any]], int]:
    def level(at: Decimal) -> str:
        index = bisect_right(times, int(at)) - 1
        return values[index] if index >= 0 else "x"

    frames: list[dict[str, Any]] = []
    errors = 0
    index = 1
    horizon = times[-1] if scanned_until is None else max(scanned_until, times[-1])
    while index < len(times) and len(frames) < limit:
        if not (values[index] == "0" and values[index - 1] == "1"):
            index += 1
            continue
        begin = Decimal(times[index])
        if level(begin + bit / 2) != "0":
            index += 1
            continue
        if begin + bit * Decimal("9.5") > horizon:
            break
        bits = [level(begin + bit * (Decimal(n) + Decimal("1.5"))) for n in range(8)]
        stop = level(begin + bit * Decimal("9.5"))
        frame: dict[str, Any] = {"time": times[index]}
        if all(item in ("0", "1") for item in bits):
            byte = sum(1 << n for n, item in enumerate(bits) if item == "1")
            frame["byte"] = f"0x{byte:02x}"
            frame["char"] = _printable(byte)
        else:
            frame["byte"] = "0b" + "".join(reversed(bits))
            frame["char"] = "?"
            frame["error"] = "unknown_bits"
        if stop != "1":
            frame["error"] = "framing"
        if frame.get("error"):
            errors += 1
        frames.append(frame)
        resume = begin + bit * Decimal("9.5")
        index = bisect_right(times, int(resume))
    return frames, errors


def _printable(byte: int) -> str:
    if 32 <= byte < 127:
        return chr(byte)
    return {10: "\\n", 13: "\\r", 9: "\\t"}.get(byte, f"\\x{byte:02x}")
