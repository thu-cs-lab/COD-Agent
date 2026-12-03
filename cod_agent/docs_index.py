"""Course documentation index and troubleshooting knowledge cards (Host side).

The course site is "All Rights Reserved", so neither the repository nor the
wheel contains its text.  The course-files bundle carries a copy of the
site's public MkDocs search index for internal course use; its installer
imports that copy (``cod-agent docs import``), and the Host refreshes it on
request (``cod-agent docs update``).  Both write the per-user cache, which
holds the HTML fragments converted to plain text; it is searched locally
together with the packaged troubleshooting cards in ``cod_agent/knowledge``
(original work).

Nothing in this module touches the student's workspace or an Agent libOS
Runtime; the course tools in ``cod_agent.tools.docs`` only read its results.
Network access happens only in :meth:`DocsIndex.update` and
:func:`fetch_search_index`, which use a fixed URL; the model never supplies
URLs.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

from cod_agent.paths import docs_cache_dir

if TYPE_CHECKING:
    import httpx
    from importlib.resources.abc import Traversable

__all__ = [
    "BUNDLE_DOCS_DIR",
    "BUNDLE_INDEX_FILE",
    "BUNDLE_SOURCE_FILE",
    "CACHE_FORMAT",
    "DEFAULT_SITE_URL",
    "DEFAULT_URL",
    "DOCS_NOTICE_EN",
    "DOCS_NOTICE_ZH",
    "LAB_DOC_PREFIXES",
    "LAB_IDS",
    "MAX_INDEX_BYTES",
    "DocHit",
    "DocSection",
    "DocsIndex",
    "DocsStatus",
    "KnowledgeBase",
    "KnowledgeCard",
    "UpdateResult",
    "FetchedIndex",
    "build_index",
    "citation_url",
    "fetch_search_index",
    "html_to_text",
    "inline_text",
    "lab_of_location",
    "normalize_lab",
    "parse_card",
    "tokenize",
]

DEFAULT_SITE_URL = "https://lab.cs.tsinghua.edu.cn/cod-lab-docs/"
DEFAULT_URL = DEFAULT_SITE_URL + "search/search_index.json"
_INDEX_SUFFIX = "search/search_index.json"
INDEX_FILE = "index.json"
META_FILE = "meta.json"
# Bump when the cache layout changes; older caches are rebuilt on the next update.
CACHE_FORMAT = 1
# The public index is about 1.4 MB (2026-12); refuse anything far larger.
MAX_INDEX_BYTES = 8 * 1024 * 1024
MAX_INDEX_ENTRIES = 20_000
DEFAULT_TIMEOUT_S = 20.0
STALE_AFTER_DAYS = 7
USER_AGENT = "COD-Agent docs-index"
# The copy in the course-files bundle: <bundle>/course-docs/search_index.json
# plus source.json (where and when the release build downloaded it).
BUNDLE_DOCS_DIR = "course-docs"
BUNDLE_INDEX_FILE = "search_index.json"
BUNDLE_SOURCE_FILE = "source.json"
BUNDLE_FORMAT = 1
DOCS_NOTICE_ZH = (
    "课程文档索引来自计算机组成原理课程实验文档网站（" + DEFAULT_SITE_URL + "），"
    "版权归课程所有，仅供本课程内部学习使用，请勿转发到课程以外。"
)
DOCS_NOTICE_EN = (
    "The course docs index comes from the Computer Organization lab docs site (" + DEFAULT_SITE_URL + "); "
    "it is for internal use within the course only. Do not share it outside the course."
)

# Lab ids used across COD-Agent (选做实验0, 实验1-6, 大实验进阶).
LAB_IDS: tuple[str, ...] = ("ex0", "lab1", "lab2", "lab3", "lab4", "lab5", "lab6", "ex2")
_QRC = "labs/ex3/qrc/"  # 错误速查检查单 applies to every HDL lab.
_VIVADO = "labs/vivado/"  # Vivado, simulation and SystemVerilog primers.
# Docs pages that belong to each lab, the lab's own pages first.  The first
# HDL labs also cover the Vivado primers; processor labs also cover the
# pipeline design pages (lab5) and the processor-debugging appendix (ex3).
LAB_DOC_PREFIXES: dict[str, tuple[str, ...]] = {
    "ex0": ("labs/ex0/", _VIVADO, _QRC),
    "lab1": ("labs/lab1/",),
    "lab2": ("labs/lab2/", _QRC, _VIVADO),
    "lab3": ("labs/lab3/", _QRC),
    "lab4": ("labs/lab4/", _QRC),
    "lab5": ("labs/lab5/", "labs/ex3/"),
    "lab6": ("labs/lab6/", "labs/lab5/", "labs/ex3/"),
    "ex2": ("labs/ex2/",),
}
_LAB_ALIASES = {
    "lab0": "ex0",
    "ex0": "ex0",
    "实验0": "ex0",
    "选做实验0": "ex0",
    "大实验": "lab6",
    "ex2": "ex2",
    "进阶": "ex2",
    "大实验进阶": "ex2",
}

# Ranking.  BM25F over (title, aux, body); aux is the page title for docs
# sections and the keywords for cards.
_BM25_K1 = 1.2
_TITLE_WEIGHT, _TITLE_B = 5.0, 0.4
_PAGE_TITLE_WEIGHT = 1.5
_KEYWORD_WEIGHT = 2.5
_AUX_B = 0.3
_BODY_WEIGHT, _BODY_B = 1.0, 0.75
# Cards are short, reviewed, course-specific answers: rank them slightly higher.
CARD_BOOST = 1.3
# Share of the score that depends on matching every query term.
_COVERAGE_SHARE = 0.4
_MAX_HITS_PER_PAGE = 2
SNIPPET_CHARS = 240
MAX_LIMIT = 10

_MAX_CARDS = 1000
_MAX_CARD_BYTES = 256 * 1024


# ---------------------------------------------------------------------------
# HTML to text
# ---------------------------------------------------------------------------

_SKIP_TAGS = frozenset({"script", "style", "template", "noscript", "svg", "head", "title"})
_BLOCK_TAGS = frozenset(
    {
        "address", "article", "aside", "blockquote", "caption", "dd", "details", "div", "dl", "dt",
        "figcaption", "figure", "footer", "form", "header", "hr", "main", "nav", "p", "section",
        "summary", "table", "tbody", "tfoot", "thead", "tr",
    }
)
_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_SPACE_RE = re.compile("[ \t\r\n\f\v\u00a0\u3000]+")
_ZERO_WIDTH_RE = re.compile("[\u200b\u200c\u200d\u2060\ufeff]")


def _collapse(text: str) -> str:
    return _SPACE_RE.sub(" ", _ZERO_WIDTH_RE.sub("", text)).strip()


class _HtmlText(HTMLParser):
    """Turn MkDocs search-index HTML into compact Markdown-like text."""

    def __init__(self, *, inline: bool) -> None:
        super().__init__(convert_charrefs=True)
        self._inline = inline
        self._blocks: list[str] = []
        self._line: list[str] = []
        self._skip = 0
        self._pre = 0
        self._pre_parts: list[str] = []
        self._lists: list[list[Any]] = []
        self._marker: str | None = None
        self._heading = 0
        self._code_marks: list[int] = []

    # -- output helpers -------------------------------------------------
    def _flush(self) -> None:
        text = _collapse("".join(self._line))
        self._line = []
        if not text:
            return
        if self._heading and not self._inline:
            text = "#" * self._heading + " " + text
        if self._marker is not None:
            text = self._marker + text
            self._marker = None
        elif self._lists and not self._inline:
            text = "  " * len(self._lists) + text
        self._blocks.append(text)

    def _emit_code(self, code: str) -> None:
        code = _ZERO_WIDTH_RE.sub("", code.replace("\r\n", "\n").replace("\r", "\n"))
        lines = [row.rstrip() for row in code.split("\n")]
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        if not lines:
            return
        if self._inline:
            self._line.append(" " + " ".join(row.strip() for row in lines) + " ")
            return
        self._flush()
        self._blocks.append("```\n" + "\n".join(lines) + "\n```")

    def _break(self) -> None:
        """End the current line (a space when rendering one inline line)."""
        if self._inline:
            self._line.append(" ")
        else:
            self._flush()

    # -- HTMLParser hooks -----------------------------------------------
    # The default handle_startendtag calls both hooks below, which is right
    # for <br/>, <img/> and an empty <code/>.
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        if self._skip or self._pre:
            return
        if tag == "pre":
            if not self._inline:
                self._flush()
            self._pre = 1
            self._pre_parts = []
        elif tag == "br":
            self._break()
        elif tag in ("ul", "ol"):
            if not self._inline:
                self._flush()
            self._lists.append([tag, 0])
        elif tag == "li":
            if self._inline:
                self._line.append(" ")
                return
            self._flush()
            current = self._lists[-1] if self._lists else ["ul", 0]
            if current[0] == "ol":
                current[1] += 1
                marker = f"{current[1]}. "
            else:
                marker = "- "
            self._marker = "  " * max(0, len(self._lists) - 1) + marker
        elif tag in _HEADINGS:
            if not self._inline:
                self._flush()
                self._heading = _HEADINGS[tag]
        elif tag == "code":
            if not self._inline:
                self._code_marks.append(len(self._line))
                self._line.append("`")
        elif tag in ("td", "th"):
            if self._line and "".join(self._line).strip():
                self._line.append(" | ")
        elif tag == "img":
            alt = dict(attrs).get("alt")
            if alt and alt.strip():
                self._line.append(f"[{alt.strip()}]")
        elif tag in _BLOCK_TAGS:
            self._break()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if self._pre:
            if tag == "pre":
                self._pre = 0
                self._emit_code("".join(self._pre_parts))
            return
        if tag in ("ul", "ol"):
            if not self._inline:
                self._flush()
            if self._lists:
                self._lists.pop()
        elif tag == "li":
            if not self._inline:
                self._flush()
            self._marker = None
        elif tag in _HEADINGS:
            if not self._inline:
                self._flush()
                self._heading = 0
        elif tag == "code":
            if self._inline or not self._code_marks:
                return
            start = self._code_marks.pop()
            if "".join(self._line[start + 1 :]).strip():
                self._line.append("`")
            elif start < len(self._line):
                del self._line[start]
        elif tag in _BLOCK_TAGS:
            self._break()

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._pre:
            self._pre_parts.append(data)
        else:
            self._line.append(data)

    def result(self) -> str:
        if self._pre:
            self._pre = 0
            self._emit_code("".join(self._pre_parts))
        self._flush()
        if self._inline:
            return _collapse(" ".join(self._blocks))
        return "\n".join(self._blocks)


def _convert(fragment: str, *, inline: bool) -> str:
    if not fragment:
        return ""
    if "<" not in fragment and "&" not in fragment:
        return _collapse(fragment)
    parser = _HtmlText(inline=inline)
    try:
        parser.feed(fragment)
        parser.close()
        return parser.result()
    except Exception:  # pragma: no cover - html.parser is lenient; keep a plain fallback
        return _collapse(unescape(re.sub(r"<[^>]*>", " ", fragment)))


def html_to_text(fragment: str) -> str:
    """Convert an HTML fragment to compact text with headings, lists and code fences."""
    return _convert(fragment, inline=False)


def inline_text(fragment: str) -> str:
    """Convert an HTML fragment (for example a heading) to a single plain line."""
    return _convert(fragment, inline=True)


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

_CJK_RANGES = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_TOKEN_RE = re.compile(
    r"(?P<vlit>\d*'[sS]?[bBoOdDhH][0-9A-Fa-f_xXzZ?]+)"
    r"|(?P<hex>0[xX][0-9A-Fa-f_]+)"
    r"|(?P<word>[A-Za-z0-9_]+)"
    rf"|(?P<cjk>[{_CJK_RANGES}]+)"
)
_STOP_WORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "do", "does", "for", "from", "how", "i",
        "in", "is", "it", "my", "of", "on", "or", "the", "this", "that", "to", "we", "what",
        "when", "why", "with",
    }
)


def _hex_tokens(digits: str) -> list[str]:
    """``0x`` + digits without leading zeros; addresses (5+ digits) also give the
    bare digits so ``80000000`` and ``0x8000_0000`` match each other."""

    digits = digits.replace("_", "").lower()
    if not digits or any(ch not in "0123456789abcdef" for ch in digits):
        return [digits] if digits else []
    value = digits.lstrip("0") or "0"
    return ["0x" + value, value] if len(value) >= 5 else ["0x" + value]


def tokenize(text: str) -> list[str]:
    """Search tokens: lowercase ASCII words/numbers/identifiers, normalized hex
    literals (``0x1000_0005`` and ``32'h10000005`` both give ``0x10000005``)
    and CJK character bigrams (a lone CJK character is kept as a unigram)."""

    if not text:
        return []
    text = unicodedata.normalize("NFKC", text)
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(text):
        kind = match.lastgroup
        value = match.group(0)
        if kind == "cjk":
            if len(value) == 1:
                tokens.append(value)
            else:
                tokens.extend(value[i : i + 2] for i in range(len(value) - 1))
        elif kind == "hex":
            tokens.extend(_hex_tokens(value[2:]))
        elif kind == "vlit":
            width, _, rest = value.partition("'")
            rest = rest.lstrip("sS")
            base, digits = rest[0].lower(), rest[1:]
            if base == "h":
                tokens.extend(_hex_tokens(digits))
            else:
                tokens.append(f"{width}'{base}{digits.replace('_', '').lower()}")
        else:
            word = value.lower()
            if word in _STOP_WORDS:
                continue
            tokens.append(word)
            if "_" in word:
                tokens.extend(part for part in word.split("_") if len(part) > 1 and part != word)
    return tokens


# ---------------------------------------------------------------------------
# Labs and locations
# ---------------------------------------------------------------------------

_LAB_LOCATION_RE = re.compile(r"^labs/((?:lab|ex)\d+)/")


def normalize_lab(value: str | None) -> str | None:
    """Map loose spellings ('Lab 3', '实验3', 'lab0') to a lab id, or None."""

    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value)).strip().lower().replace(" ", "")
    if not text:
        return None
    if text in LAB_IDS:
        return text
    if text in _LAB_ALIASES:
        return _LAB_ALIASES[text]
    match = re.fullmatch(r"(?:lab|实验)([1-6])", text)
    if match:
        return f"lab{match.group(1)}"
    return None


def lab_of_location(location: str) -> str | None:
    match = _LAB_LOCATION_RE.match(location)
    return match.group(1) if match else None


def _labs_for_location(location: str) -> frozenset[str]:
    return frozenset(
        lab for lab, prefixes in LAB_DOC_PREFIXES.items() if location.startswith(prefixes)
    )


def _site_url_for(url: str) -> str:
    if url.endswith(_INDEX_SUFFIX):
        return url[: -len(_INDEX_SUFFIX)]
    return DEFAULT_SITE_URL


def citation_url(location: str, site_url: str = DEFAULT_SITE_URL) -> str:
    """Public URL of a docs location such as ``labs/lab3/sram/#_2``."""
    base = site_url if site_url.endswith("/") else site_url + "/"
    return base + location.lstrip("/")


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UpdateResult:
    """Outcome of :meth:`DocsIndex.update`; never raised as an exception.

    ``reason`` is the English failure text (logs, model-facing notes) and
    ``reason_zh`` the same failure for students; :meth:`describe` renders a
    one-line message for the CLI or the TUI.
    """

    ok: bool
    changed: bool = False
    not_modified: bool = False
    reason: str | None = None
    reason_zh: str | None = None
    status_code: int | None = None
    pages: int = 0
    sections: int = 0
    size_bytes: int = 0
    elapsed_s: float = 0.0
    fetched_at: str | None = None
    source_url: str = DEFAULT_URL

    def describe(self, chinese: bool = True) -> str:
        if self.ok and self.not_modified:
            return (
                f"课程文档索引已是最新（{self.pages} 页）"
                if chinese
                else f"The course docs index is up to date ({self.pages} pages)"
            )
        if self.ok:
            return (
                f"已更新课程文档索引：{self.pages} 页、{self.sections} 节（{_format_bytes(self.size_bytes)}）"
                if chinese
                else f"Updated the course docs index: {self.pages} pages, {self.sections} sections "
                f"({_format_bytes(self.size_bytes)})"
            )
        if chinese:
            return f"课程文档索引更新失败：{self.reason_zh or self.reason or '未知原因'}"
        return f"Could not update the course docs index: {self.reason or 'unknown reason'}"


@dataclass(frozen=True)
class DocsStatus:
    available: bool
    cache_dir: str
    source_url: str | None = None
    fetched_at: str | None = None
    checked_at: str | None = None
    age_days: float | None = None
    stale: bool = True
    pages: int = 0
    sections: int = 0
    size_bytes: int = 0
    etag: str | None = None
    error: str | None = None

    def describe(self, chinese: bool = True) -> str:
        """One student-facing status line for the CLI or the TUI."""

        if not self.available:
            if self.error:
                return (
                    "课程文档缓存无法读取，请运行 cod-agent docs update 重新下载"
                    if chinese
                    else "The course docs cache is unreadable; run `cod-agent docs update` again"
                )
            return (
                "课程文档：本机还没有课程文档索引（运行 cod-agent docs update 从课程网站下载）"
                if chinese
                else "Course docs: no index on this computer (run `cod-agent docs update`)"
            )
        day = (self.fetched_at or "")[:10]
        if chinese:
            text = f"课程文档：已缓存 {self.pages} 页、{self.sections} 节（{day} 从课程网站获取）"
            if self.stale:
                text += "，已较旧，建议运行 cod-agent docs update 更新"
            return text
        text = f"Course docs: {self.pages} pages, {self.sections} sections cached (from the course site, {day})"
        if self.stale:
            text += "; consider `cod-agent docs update`"
        return text


@dataclass(frozen=True)
class DocHit:
    source: str  # "card" | "docs"
    ref: str
    title: str
    snippet: str
    url: str | None
    score: float
    page_title: str | None = None
    lab: str | None = None
    verified: bool | None = None


@dataclass(frozen=True)
class DocSection:
    """Text returned by :meth:`DocsIndex.read` for a card or a docs location."""

    source: str  # "card" | "docs"
    ref: str
    title: str
    text: str
    url: str | None
    page_title: str | None = None
    offset: int = 0
    next_offset: int | None = None
    total_chars: int = 0
    labs: tuple[str, ...] = ()
    verified: bool | None = None
    outline: tuple[tuple[str, str], ...] = ()
    related: tuple[tuple[str, str], ...] = ()
    note: str | None = None

    @property
    def truncated(self) -> bool:
        return self.next_offset is not None


@dataclass(frozen=True)
class KnowledgeCard:
    id: str
    title: str
    kind: str  # "lab", "symptom" or another folder/front-matter kind
    body: str
    path: str
    labs: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    verified: bool | None = None
    related: tuple[str, ...] = ()
    summary: str = ""
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def general(self) -> bool:
        return not self.labs or "all" in self.labs


# ---------------------------------------------------------------------------
# Knowledge cards
# ---------------------------------------------------------------------------

_CARD_ID_RE = re.compile(r"^[^\s/#\\]{1,96}$")
_KIND_BY_FOLDER = {"labs": "lab", "lab": "lab", "symptoms": "symptom", "symptom": "symptom"}
_SKIPPED_CARD_FILES = frozenset({"readme.md", "notice.md", "license.md", "contributing.md"})
_TRUE = frozenset({"true", "yes", "y", "on", "1"})
_FALSE = frozenset({"false", "no", "n", "off", "0"})


def _split_front_matter(text: str) -> tuple[str, str] | None:
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    for index in range(1, len(lines)):
        if lines[index].strip() in ("---", "..."):
            return "\n".join(lines[1:index]), "\n".join(lines[index + 1 :]).strip("\n")
    return None


def _simple_front_matter(raw: str) -> dict[str, Any]:
    """Fallback for front matter that is not valid YAML (for example unquoted colons)."""

    data: dict[str, Any] = {}
    for line in raw.split("\n"):
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            data[key.strip()] = [item.strip().strip("'\"") for item in value[1:-1].split(",") if item.strip()]
        else:
            data[key.strip()] = value.strip("'\"")
    return data


def _load_front_matter(raw: str) -> dict[str, Any]:
    import yaml

    try:
        # BaseLoader keeps every scalar a string, so keywords such as
        # 0x10000005 or 4'b0010 are not turned into integers.
        data = yaml.load(raw, Loader=yaml.BaseLoader)  # noqa: S506 - BaseLoader builds no objects
    except yaml.YAMLError:
        data = _simple_front_matter(raw)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("front matter is not a mapping")
    return data


def _str_list(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        items: Iterable[Any] = [part for part in re.split(r"[,，]", value)] if "," in value or "，" in value else [value]
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        items = [value]
    result: list[str] = []
    for item in items:
        if isinstance(item, (dict, list, tuple)):
            continue
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return tuple(result)


def _bool_or_none(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return None


def _first_heading(body: str) -> str | None:
    for line in body.split("\n"):
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            if title:
                return title
    return None


def _norm_labs(values: Iterable[str]) -> tuple[str, ...]:
    labs: list[str] = []
    for value in values:
        text = value.strip().lower()
        lab = "all" if text in ("all", "*", "any", "通用") else (normalize_lab(text) or text)
        if lab and lab not in labs:
            labs.append(lab)
    return tuple(labs)


def _merged(*groups: Iterable[str]) -> tuple[str, ...]:
    result: list[str] = []
    for group in groups:
        for item in group:
            if item not in result:
                result.append(item)
    return tuple(result)


def parse_card(text: str, path: str) -> KnowledgeCard:
    """Parse one card file: YAML front matter (id, title, labs, keywords,
    verified, optional kind/related/summary) followed by Markdown."""

    parts = _split_front_matter(text)
    if parts is None:
        raise ValueError("missing front matter ('---' block)")
    raw, body = parts
    meta = _load_front_matter(raw)
    stem = path.rsplit("/", 1)[-1]
    stem = stem[:-3] if stem.lower().endswith(".md") else stem
    card_id = str(meta.get("id") or stem).strip()
    if not _CARD_ID_RE.match(card_id):
        raise ValueError(f"invalid card id {card_id!r}")
    folder = path.rsplit("/", 2)[-2].lower() if "/" in path else ""
    kind = str(meta.get("kind") or meta.get("type") or _KIND_BY_FOLDER.get(folder, "card")).strip().lower()
    title = str(meta.get("title") or _first_heading(body) or card_id).strip()
    known = {
        "id", "title", "kind", "type", "labs", "lab", "keywords", "tags", "verified", "related", "symptoms", "summary",
    }
    return KnowledgeCard(
        id=card_id,
        title=title,
        kind=kind,
        body=body,
        path=path,
        labs=_norm_labs(_merged(_str_list(meta.get("labs")), _str_list(meta.get("lab")))),
        keywords=_merged(_str_list(meta.get("keywords")), _str_list(meta.get("tags"))),
        verified=_bool_or_none(meta.get("verified")),
        related=_merged(_str_list(meta.get("related")), _str_list(meta.get("symptoms"))),
        summary=str(meta.get("summary") or "").strip(),
        extra={key: value for key, value in meta.items() if key not in known},
    )


def _packaged_knowledge_root() -> Traversable | None:
    try:
        return resources.files("cod_agent").joinpath("knowledge")
    except (ModuleNotFoundError, FileNotFoundError, TypeError):
        return None


def _walk_cards(root: Traversable, prefix: str = "", depth: int = 0) -> Iterator[tuple[str, Traversable]]:
    if depth > 4:
        return
    try:
        children = sorted(root.iterdir(), key=lambda child: child.name)
    except (FileNotFoundError, NotADirectoryError, OSError):
        return
    for child in children:
        name = child.name
        if name.startswith((".", "_")):
            continue
        relative = f"{prefix}{name}"
        try:
            if child.is_dir():
                yield from _walk_cards(child, relative + "/", depth + 1)
            elif child.is_file() and name.lower().endswith(".md") and name.lower() not in _SKIPPED_CARD_FILES:
                yield relative, child
        except OSError:
            continue


class KnowledgeBase:
    """Troubleshooting cards read with importlib.resources (or from a directory).

    Malformed cards are skipped and described in :attr:`errors`, so a broken
    card never disables the tools.  An optional ``index.json`` next to the
    folders may list ``cards`` (or be a list / an id mapping) to set the order
    and fill metadata missing from front matter, and may map ``labs`` to
    related card ids.
    """

    def __init__(self, root: Traversable | Path | str | None = None) -> None:
        if isinstance(root, str):
            root = Path(root)
        self._root = root
        self._lock = threading.Lock()
        self._cards: tuple[KnowledgeCard, ...] | None = None
        self._by_id: dict[str, KnowledgeCard] = {}
        self._lab_links: dict[str, tuple[str, ...]] = {}
        self.errors: list[str] = []

    @property
    def cards(self) -> tuple[KnowledgeCard, ...]:
        self._ensure_loaded()
        assert self._cards is not None
        return self._cards

    def get(self, card_id: str) -> KnowledgeCard | None:
        self._ensure_loaded()
        card = self._by_id.get(card_id.strip())
        if card is None:
            lowered = card_id.strip().lower()
            card = next((item for item in self._by_id.values() if item.id.lower() == lowered), None)
        return card

    def lab_card(self, lab: str) -> KnowledgeCard | None:
        cards = self.cards
        aliases = (lab, f"{lab}-guide", f"lab-{lab}", f"{lab}-overview", f"guide-{lab}")
        for candidate_id in aliases:
            card = self._by_id.get(candidate_id)
            if card is not None and card.kind == "lab":
                return card
        for card in cards:
            if card.kind == "lab" and lab in card.labs:
                return card
        return self._by_id.get(lab)

    def related_cards(self, lab: str, guide: KnowledgeCard | None = None) -> list[KnowledgeCard]:
        """Cards linked to a lab: the guide's ``related`` list first, then
        index links, then every other non-guide card tagged with the lab,
        the most lab-specific (fewest labs) first and ``all`` cards last."""

        self._ensure_loaded()
        ordered: list[KnowledgeCard] = []
        seen = {guide.id} if guide is not None else set()
        linked = list(guide.related if guide is not None else ()) + list(self._lab_links.get(lab, ()))
        for card_id in linked:
            card = self._by_id.get(card_id)
            if card is not None and card.id not in seen:
                ordered.append(card)
                seen.add(card.id)
        tagged = [
            card
            for card in self.cards
            if card.id not in seen and card.kind != "lab" and (lab in card.labs or "all" in card.labs)
        ]
        # sort() is stable, so ties keep the index.json (or path) order.
        tagged.sort(key=lambda card: ("all" in card.labs, len(card.labs)))
        ordered.extend(tagged)
        return ordered

    # -- loading ----------------------------------------------------------
    def _ensure_loaded(self) -> None:
        if self._cards is not None:
            return
        with self._lock:
            if self._cards is None:
                self._load()

    def _load(self) -> None:
        errors: list[str] = []
        root = self._root if self._root is not None else _packaged_knowledge_root()
        cards: list[KnowledgeCard] = []
        by_id: dict[str, KnowledgeCard] = {}
        if root is not None:
            for relative, resource in _walk_cards(root):
                if len(cards) >= _MAX_CARDS:
                    errors.append(f"more than {_MAX_CARDS} cards; the rest were ignored")
                    break
                try:
                    data = resource.read_bytes()
                    if len(data) > _MAX_CARD_BYTES:
                        raise ValueError(f"card is larger than {_MAX_CARD_BYTES} bytes")
                    card = parse_card(data.decode("utf-8-sig"), relative)
                except (OSError, UnicodeDecodeError, ValueError) as exc:
                    # Files next to the card folders (for example policy.md)
                    # are cards only when they carry valid front matter.
                    if "/" in relative:
                        errors.append(f"{relative}: {exc}")
                    continue
                if card.id in by_id:
                    errors.append(f"{relative}: duplicate card id {card.id!r} (first in {by_id[card.id].path})")
                    continue
                by_id[card.id] = card
                cards.append(card)
            cards, lab_links = self._apply_index(root, cards, by_id, errors)
        else:
            lab_links = {}
        self._by_id = {card.id: card for card in cards}
        self._lab_links = lab_links
        self.errors = errors
        self._cards = tuple(cards)

    @staticmethod
    def _apply_index(
        root: Traversable,
        cards: list[KnowledgeCard],
        by_id: dict[str, KnowledgeCard],
        errors: list[str],
    ) -> tuple[list[KnowledgeCard], dict[str, tuple[str, ...]]]:
        """Order cards and fill missing metadata from an optional index.json."""

        try:
            resource = root.joinpath("index.json")
            if not resource.is_file():
                return cards, {}
            payload = json.loads(resource.read_bytes().decode("utf-8-sig"))
        except (OSError, ValueError) as exc:
            errors.append(f"index.json: {exc}")
            return cards, {}
        raw_entries: Any = payload.get("cards") if isinstance(payload, dict) else payload
        if isinstance(payload, dict) and raw_entries is None:
            raw_entries = {
                key: value
                for key, value in payload.items()
                if isinstance(value, dict) and key not in ("labs", "version", "format")
            }
        if isinstance(raw_entries, dict):
            raw_entries = [{"id": key, **value} for key, value in raw_entries.items() if isinstance(value, dict)]
        entries = [
            entry
            for entry in (raw_entries if isinstance(raw_entries, list) else [])
            if isinstance(entry, dict) and isinstance(entry.get("id"), str)
        ]
        lab_links: dict[str, tuple[str, ...]] = {}
        labs = payload.get("labs") if isinstance(payload, dict) else None
        if isinstance(labs, dict):
            for key, value in labs.items():
                lab = normalize_lab(str(key)) or str(key)
                if isinstance(value, dict):
                    lab_links[lab] = _merged(
                        _str_list(value.get("guide") or value.get("card")),
                        _str_list(value.get("symptoms") or value.get("related") or value.get("cards")),
                    )
                else:
                    lab_links[lab] = _str_list(value)
        # Index order first, then the remaining cards in path order.  Front
        # matter wins; the index only fills fields the card left empty.
        ordered: dict[str, KnowledgeCard] = {}
        for entry in entries:
            card = by_id.get(entry["id"])
            if card is None or card.id in ordered:
                continue
            updates: dict[str, Any] = {}
            if not card.labs and entry.get("labs") is not None:
                updates["labs"] = _norm_labs(_str_list(entry.get("labs")))
            if not card.keywords and entry.get("keywords") is not None:
                updates["keywords"] = _str_list(entry.get("keywords"))
            if not card.related and (entry.get("related") or entry.get("symptoms")):
                updates["related"] = _str_list(entry.get("related") or entry.get("symptoms"))
            if card.verified is None and entry.get("verified") is not None:
                updates["verified"] = _bool_or_none(entry.get("verified"))
            if not card.summary and isinstance(entry.get("summary"), str):
                updates["summary"] = entry["summary"].strip()
            ordered[card.id] = replace(card, **updates) if updates else card
        for card in cards:
            ordered.setdefault(card.id, card)
        return list(ordered.values()), lab_links


# ---------------------------------------------------------------------------
# Search index (BM25F)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Entry:
    source: str
    ref: str
    title: str
    body: str
    url: str | None
    labs: frozenset[str]
    page: str | None = None
    page_title: str | None = None
    verified: bool | None = None
    aux: str = ""
    aux_weight: float = _PAGE_TITLE_WEIGHT
    lab: str | None = None


class _Searcher:
    def __init__(self, entries: list[_Entry]) -> None:
        self.entries = entries
        fields: list[tuple[Counter[str], Counter[str], Counter[str]]] = []
        lengths = [0.0, 0.0, 0.0]
        for entry in entries:
            title = Counter(tokenize(entry.title))
            aux = Counter(tokenize(entry.aux))
            body = Counter(tokenize(entry.body))
            fields.append((title, aux, body))
            lengths[0] += sum(title.values())
            lengths[1] += sum(aux.values())
            lengths[2] += sum(body.values())
        count = max(1, len(entries))
        averages = [max(1.0, total / count) for total in lengths]
        self.postings: dict[str, list[tuple[int, float]]] = {}
        for index, (title, aux, body) in enumerate(fields):
            entry = entries[index]
            norms = (
                1 - _TITLE_B + _TITLE_B * sum(title.values()) / averages[0],
                1 - _AUX_B + _AUX_B * sum(aux.values()) / averages[1],
                1 - _BODY_B + _BODY_B * sum(body.values()) / averages[2],
            )
            weights = (_TITLE_WEIGHT, entry.aux_weight, _BODY_WEIGHT)
            combined: dict[str, float] = {}
            for counter, weight, norm in zip((title, aux, body), weights, norms):
                for token, tf in counter.items():
                    combined[token] = combined.get(token, 0.0) + weight * tf / norm
            for token, value in combined.items():
                self.postings.setdefault(token, []).append((index, value))
        total = len(entries)
        self.idf = {
            token: math.log(1 + (total - len(posting) + 0.5) / (len(posting) + 0.5))
            for token, posting in self.postings.items()
        }

    def search(
        self, query: str, *, limit: int, lab: str | None, sources: frozenset[str]
    ) -> list[tuple[_Entry, float, list[str]]]:
        terms = list(dict.fromkeys(tokenize(query)))
        if not terms:
            return []
        total_idf = 0.0
        scores: dict[int, float] = {}
        matched: dict[int, float] = {}
        for term in terms:
            idf = self.idf.get(term)
            if idf is None:
                # Unknown terms still count against coverage.
                total_idf += math.log(1 + (len(self.entries) + 0.5) / 0.5)
                continue
            total_idf += idf
            for index, tf in self.postings[term]:
                entry = self.entries[index]
                if entry.source not in sources:
                    continue
                if lab is not None and lab not in entry.labs and "*" not in entry.labs:
                    continue
                scores[index] = scores.get(index, 0.0) + idf * tf * (_BM25_K1 + 1) / (tf + _BM25_K1)
                matched[index] = matched.get(index, 0.0) + idf
        ranked: list[tuple[float, int]] = []
        for index, score in scores.items():
            coverage = matched[index] / total_idf if total_idf else 1.0
            score *= (1 - _COVERAGE_SHARE) + _COVERAGE_SHARE * coverage
            if self.entries[index].source == "card":
                score *= CARD_BOOST
            ranked.append((score, index))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        results: list[tuple[_Entry, float, list[str]]] = []
        per_page: Counter[str] = Counter()
        for score, index in ranked:
            entry = self.entries[index]
            if entry.page is not None:
                if per_page[entry.page] >= _MAX_HITS_PER_PAGE:
                    continue
                per_page[entry.page] += 1
            results.append((entry, score, terms))
            if len(results) >= limit:
                break
        return results


def _snippet(text: str, terms: list[str], width: int = SNIPPET_CHARS) -> str:
    flat = _collapse(text.replace("```", " "))
    if len(flat) <= width:
        return flat
    lowered = flat.lower()
    positions: list[tuple[int, str]] = []
    for term in terms:
        if len(term) < 2 and not ("\u3400" <= term <= "\ufaff"):
            continue
        start = 0
        found = 0
        while found < 50:
            index = lowered.find(term, start)
            if index < 0:
                break
            positions.append((index, term))
            start = index + len(term)
            found += 1
    if not positions:
        cut = flat[:width].rstrip()
        return cut + "…"
    positions.sort()
    best_start, best_count = positions[0][0], 0
    right = 0
    window: Counter[str] = Counter()
    for left in range(len(positions)):
        while right < len(positions) and positions[right][0] - positions[left][0] <= width * 0.7:
            window[positions[right][1]] += 1
            right += 1
        distinct = len(window)
        if distinct > best_count:
            best_count, best_start = distinct, positions[left][0]
        window[positions[left][1]] -= 1
        if window[positions[left][1]] <= 0:
            del window[positions[left][1]]
    start = max(0, best_start - width // 5)
    if start > 0:
        space = flat.rfind(" ", max(0, start - 15), start + 1)
        if space >= 0:
            start = space + 1
    end = min(len(flat), start + width)
    if end < len(flat):
        space = flat.find(" ", end - 15, end)
        if space > start:
            end = space
    snippet = flat[start:end].strip()
    return ("…" if start > 0 else "") + snippet + ("…" if end < len(flat) else "")


# ---------------------------------------------------------------------------
# Index construction from the MkDocs search index
# ---------------------------------------------------------------------------


def build_index(payload: Any, *, source_url: str = DEFAULT_URL) -> dict[str, Any]:
    """Convert a parsed MkDocs ``search_index.json`` into the cache layout.

    Entries are grouped by page (the location before ``#``) in their original
    order; the anchor-less entry of a page becomes its first section.
    Raises ValueError when the payload is not a usable search index.
    """

    if not isinstance(payload, dict) or not isinstance(payload.get("docs"), list):
        raise ValueError("not a MkDocs search index (missing 'docs' list)")
    raw_docs = payload["docs"]
    if len(raw_docs) > MAX_INDEX_ENTRIES:
        raise ValueError(f"search index has more than {MAX_INDEX_ENTRIES} entries")
    pages: dict[str, dict[str, Any]] = {}
    skipped = 0
    for raw in raw_docs:
        if not isinstance(raw, dict):
            skipped += 1
            continue
        location, title, text = raw.get("location"), raw.get("title"), raw.get("text", "")
        if not isinstance(location, str) or not isinstance(title, str) or not isinstance(text, str):
            skipped += 1
            continue
        location = location.strip().lstrip("/")
        if location.startswith("./"):
            location = location[2:]
        page_location, _, anchor = location.partition("#")
        page = pages.get(page_location)
        if page is None:
            page = pages[page_location] = {"location": page_location, "title": "", "sections": []}
        clean_title = inline_text(title)
        section = {"location": location, "title": clean_title, "text": html_to_text(text)}
        if not anchor and not page["title"]:
            page["title"] = clean_title
            page["sections"].insert(0, section)
        else:
            page["sections"].append(section)
    result_pages = []
    for page in pages.values():
        if not page["title"]:
            titles = (section["title"] for section in page["sections"] if section["title"])
            page["title"] = next(titles, page["location"])
        result_pages.append(page)
    if not result_pages:
        raise ValueError("search index has no usable entries")
    return {
        "format": CACHE_FORMAT,
        "source_url": source_url,
        "site_url": _site_url_for(source_url),
        "pages": result_pages,
        "skipped": skipped,
    }


# ---------------------------------------------------------------------------
# Cache files
# ---------------------------------------------------------------------------


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _replace(source: str, target: Path) -> None:
    # Windows refuses to replace a file another process has open; retry briefly.
    for attempt in range(10):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05 * (attempt + 1))


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


_SECRET_URL_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/@\s:]+:[^/@\s]*@")


def _public_reason(text: str) -> str:
    """Error text without proxy credentials, bounded in length."""

    text = _SECRET_URL_RE.sub(r"\1***@", text)
    return text if len(text) <= 300 else text[:297] + "..."


def _format_bytes(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"


@dataclass(frozen=True)
class _Download:
    status_code: int | None = None
    body: bytes = b""
    etag: str | None = None
    last_modified: str | None = None
    error: str | None = None
    error_zh: str | None = None


def _download(
    url: str,
    headers: dict[str, str],
    *,
    timeout: float,
    transport: httpx.BaseTransport | None,
) -> _Download:
    """GET ``url`` with a body cap and an overall deadline; errors become text."""

    import httpx

    limit = _format_bytes(MAX_INDEX_BYTES)

    def too_large(status: int) -> _Download:
        return _Download(status, error=f"the index is larger than {limit}", error_zh=f"索引文件超过 {limit} 上限")

    def timed_out(status: int | None = None) -> _Download:
        return _Download(
            status, error=f"download timed out after {timeout:g} s", error_zh=f"下载超时（{timeout:g} 秒）"
        )

    deadline = time.monotonic() + timeout
    try:
        with httpx.Client(
            trust_env=True,
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            transport=transport,
        ) as client:
            with client.stream("GET", url, headers=headers) as response:
                status = response.status_code
                if url.startswith("https://") and response.url.scheme != "https":
                    return _Download(
                        status,
                        error="the server redirected to a non-HTTPS address",
                        error_zh="服务器把请求重定向到了非 HTTPS 地址",
                    )
                if status == 304:
                    return _Download(status)
                if status != 200:
                    return _Download(
                        status, error=f"HTTP {status} from the course site", error_zh=f"课程网站返回 HTTP {status}"
                    )
                declared = response.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > MAX_INDEX_BYTES:
                    return too_large(status)
                chunks: list[bytes] = []
                size = 0
                # iter_bytes() yields decoded bytes, so the cap also bounds gzip expansion.
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > MAX_INDEX_BYTES:
                        return too_large(status)
                    if time.monotonic() > deadline:
                        return timed_out(status)
                    chunks.append(chunk)
                return _Download(
                    status,
                    body=b"".join(chunks),
                    etag=response.headers.get("etag"),
                    last_modified=response.headers.get("last-modified"),
                )
    except httpx.TimeoutException:
        return timed_out()
    except httpx.ProxyError as exc:
        return _Download(error=f"proxy error: {exc}", error_zh=f"代理出错：{exc}")
    except httpx.ConnectError as exc:
        return _Download(error=f"cannot connect to the course site: {exc}", error_zh=f"无法连接课程网站：{exc}")
    except httpx.HTTPError as exc:
        return _Download(
            error=f"network error: {type(exc).__name__}: {exc}", error_zh=f"网络错误：{type(exc).__name__}: {exc}"
        )
    except ImportError as exc:
        # For example a socks:// proxy in the environment without socksio.
        return _Download(
            error=f"the proxy configuration is not supported: {exc}", error_zh=f"不支持当前的代理设置：{exc}"
        )
    except (OSError, ValueError) as exc:
        return _Download(
            error=f"network error: {type(exc).__name__}: {exc}", error_zh=f"网络错误：{type(exc).__name__}: {exc}"
        )


def _parse_search_index(body: bytes, source_url: str) -> dict[str, Any]:
    """Parse a raw ``search_index.json`` and convert it; raises ValueError/UnicodeDecodeError/RecursionError."""

    return build_index(json.loads(body.decode("utf-8-sig")), source_url=source_url)


def _read_bundle_source(index_file: Path) -> dict[str, Any]:
    """The ``source.json`` beside a bundled index, with a usable source URL and
    download time even when it is missing (then the file's modification time)."""

    try:
        raw = json.loads((index_file.parent / BUNDLE_SOURCE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    source: dict[str, Any] = dict(raw) if isinstance(raw, dict) and raw.get("format") == BUNDLE_FORMAT else {}
    url = source.get("source_url")
    source["source_url"] = url if isinstance(url, str) and url.startswith("https://") else DEFAULT_URL
    fetched = _parse_iso(source.get("fetched_at"))
    if fetched is None:
        try:
            fetched = datetime.fromtimestamp(index_file.stat().st_mtime, timezone.utc)
        except OSError:
            fetched = _utc_now()
    source["fetched_at"] = _iso(fetched)
    for name in ("checked_at", "etag", "last_modified", "sha256"):
        if not isinstance(source.get(name), str):
            source[name] = None
    return source


@dataclass(frozen=True)
class FetchedIndex:
    """A raw search index downloaded for the course-files bundle."""

    body: bytes
    fetched_at: str
    source_url: str
    etag: str | None
    last_modified: str | None
    pages: int
    sections: int

    def source_record(self) -> dict[str, Any]:
        """The bundle's ``source.json``."""

        return {
            "format": BUNDLE_FORMAT,
            "source_url": self.source_url,
            "fetched_at": self.fetched_at,
            "etag": self.etag,
            "last_modified": self.last_modified,
            "bytes": len(self.body),
            "sha256": hashlib.sha256(self.body).hexdigest(),
            "pages": self.pages,
            "sections": self.sections,
            "notice": DOCS_NOTICE_ZH,
        }


def fetch_search_index(url: str = DEFAULT_URL, *, timeout: float = 60.0,
                       transport: httpx.BaseTransport | None = None) -> FetchedIndex:
    """Download and validate the search index for a release bundle; raises RuntimeError."""

    download = _download(url, {"Accept": "application/json", "User-Agent": USER_AGENT}, timeout=timeout,
                         transport=transport)
    if download.error is not None or download.status_code != 200:
        raise RuntimeError(download.error or f"HTTP {download.status_code} from the course site")
    try:
        index = _parse_search_index(download.body, url)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise RuntimeError(f"the downloaded file is not a valid search index: {exc}") from exc
    return FetchedIndex(
        body=download.body,
        fetched_at=_iso(_utc_now()),
        source_url=url,
        etag=download.etag,
        last_modified=download.last_modified,
        pages=len(index["pages"]),
        sections=sum(len(page["sections"]) for page in index["pages"]),
    )


@dataclass(frozen=True)
class _Section:
    location: str
    title: str
    text: str


@dataclass(frozen=True)
class _Page:
    location: str
    title: str
    sections: tuple[_Section, ...]


@dataclass(frozen=True)
class _DocsData:
    stamp: tuple[int, int]
    site_url: str
    source_url: str
    meta: Mapping[str, Any]
    pages: tuple[_Page, ...]
    by_page: dict[str, _Page]
    by_section: dict[str, tuple[_Page, int]]


# ---------------------------------------------------------------------------
# DocsIndex
# ---------------------------------------------------------------------------


class DocsIndex:
    """Per-user cache of the course docs plus the packaged knowledge cards.

    Reads are cheap and thread-safe; the parsed index and the search
    structures are rebuilt only when ``index.json`` changes on disk (for
    example after ``cod-agent docs update`` while the TUI is running).
    """

    def __init__(self, cache_dir: Path | str | None = None, *, cards: KnowledgeBase | None = None) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir is not None else docs_cache_dir()
        self.cards = cards if cards is not None else KnowledgeBase()
        self._lock = threading.RLock()
        self._docs: _DocsData | None = None
        self._docs_error: str | None = None
        self._docs_error_stamp: tuple[int, int] | None = None
        self._searcher: _Searcher | None = None
        self._searcher_stamp: tuple[int, int] | None = None

    # -- paths ------------------------------------------------------------
    @property
    def index_path(self) -> Path:
        return self.cache_dir / INDEX_FILE

    @property
    def meta_path(self) -> Path:
        return self.cache_dir / META_FILE

    def _stamp(self) -> tuple[int, int] | None:
        try:
            info = self.index_path.stat()
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _read_meta(self) -> dict[str, Any] | None:
        try:
            meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(meta, dict) or meta.get("format") != CACHE_FORMAT:
            return None
        return meta

    def _current_meta(self, data: _DocsData) -> dict[str, Any]:
        """Metadata of the loaded index; meta.json also records 304
        revalidations, so it wins when it describes the same download."""

        meta = dict(data.meta)
        side = self._read_meta()
        if side is not None and side.get("sha256") == meta.get("sha256"):
            meta.update(side)
        return meta

    # -- status -------------------------------------------------------------
    def status(self, *, stale_days: float = STALE_AFTER_DAYS) -> DocsStatus:
        """Describe the docs cache; loads (and caches) the index to validate it."""

        data = self._load_docs()
        if data is None:
            error = self._docs_error if self._stamp() is not None else None
            return DocsStatus(available=False, cache_dir=str(self.cache_dir), error=error)
        meta = self._current_meta(data)
        checked = _parse_iso(meta.get("checked_at")) or _parse_iso(meta.get("fetched_at"))
        age = (_utc_now() - checked).total_seconds() / 86400 if checked else None
        return DocsStatus(
            available=True,
            cache_dir=str(self.cache_dir),
            source_url=meta.get("source_url") or data.source_url,
            fetched_at=meta.get("fetched_at"),
            checked_at=meta.get("checked_at"),
            age_days=None if age is None else round(age, 2),
            stale=age is None or age > stale_days,
            pages=len(data.pages),
            sections=len(data.by_section),
            size_bytes=int(meta.get("bytes") or 0),
            etag=meta.get("etag"),
        )

    def is_stale(self, days: float = STALE_AFTER_DAYS) -> bool:
        return self.status(stale_days=days).stale

    # -- loading ------------------------------------------------------------
    def _load_docs(self) -> _DocsData | None:
        stamp = self._stamp()
        with self._lock:
            if stamp is None:
                self._docs = None
                return None
            if self._docs is not None and self._docs.stamp == stamp:
                return self._docs
            if self._docs_error is not None and self._docs_error_stamp == stamp:
                return None
            try:
                payload = json.loads(self.index_path.read_bytes().decode("utf-8"))
                data = self._parse_cache(payload, stamp)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self._docs = None
                self._docs_error = f"cache is unreadable: {type(exc).__name__}"
                self._docs_error_stamp = stamp
                return None
            self._docs = data
            self._docs_error = None
            self._docs_error_stamp = None
            return data

    @staticmethod
    def _parse_cache(payload: Any, stamp: tuple[int, int]) -> _DocsData:
        if not isinstance(payload, dict) or payload.get("format") != CACHE_FORMAT:
            raise ValueError("unsupported cache format")
        site_url = payload.get("site_url") if isinstance(payload.get("site_url"), str) else DEFAULT_SITE_URL
        source_url = payload.get("source_url") if isinstance(payload.get("source_url"), str) else DEFAULT_URL
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        pages: list[_Page] = []
        by_page: dict[str, _Page] = {}
        by_section: dict[str, tuple[_Page, int]] = {}
        for raw_page in payload["pages"]:
            sections = tuple(
                _Section(location=str(raw["location"]), title=str(raw["title"]), text=str(raw["text"]))
                for raw in raw_page["sections"]
            )
            page = _Page(location=str(raw_page["location"]), title=str(raw_page["title"]), sections=sections)
            pages.append(page)
            by_page.setdefault(page.location, page)
            for index, section in enumerate(sections):
                by_section.setdefault(section.location, (page, index))
        return _DocsData(
            stamp=stamp,
            site_url=site_url,
            source_url=source_url,
            meta=meta,
            pages=tuple(pages),
            by_page=by_page,
            by_section=by_section,
        )

    def _get_searcher(self) -> tuple[_Searcher, _DocsData | None]:
        data = self._load_docs()
        stamp = data.stamp if data is not None else (0, 0)
        with self._lock:
            if self._searcher is not None and self._searcher_stamp == stamp:
                return self._searcher, data
            entries: list[_Entry] = []
            for card in self.cards.cards:
                entries.append(
                    _Entry(
                        source="card",
                        ref=card.id,
                        title=card.title,
                        body=(card.summary + "\n" + card.body) if card.summary else card.body,
                        url=None,
                        labs=frozenset(card.labs) | (frozenset({"*"}) if card.general else frozenset()),
                        verified=card.verified,
                        aux=" ".join(card.keywords),
                        aux_weight=_KEYWORD_WEIGHT,
                        lab=next((lab for lab in card.labs if lab in LAB_IDS), None),
                    )
                )
            if data is not None:
                for page in data.pages:
                    labs = _labs_for_location(page.location)
                    for section in page.sections:
                        entries.append(
                            _Entry(
                                source="docs",
                                ref=section.location,
                                title=section.title,
                                body=section.text,
                                url=citation_url(section.location, data.site_url),
                                labs=labs,
                                page=page.location,
                                page_title=page.title,
                                aux=page.title if section.title != page.title else "",
                                aux_weight=_PAGE_TITLE_WEIGHT,
                                lab=lab_of_location(page.location),
                            )
                        )
            self._searcher = _Searcher(entries)
            self._searcher_stamp = stamp
            return self._searcher, data

    # -- search -------------------------------------------------------------
    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        lab: str | None = None,
        sources: Iterable[str] = ("card", "docs"),
    ) -> list[DocHit]:
        """Rank cards and docs sections for ``query`` (BM25F; cards boosted)."""

        limit = max(1, min(int(limit), MAX_LIMIT))
        lab_id = normalize_lab(lab) if lab is not None else None
        if lab is not None and lab_id is None:
            raise ValueError(f"unknown lab {lab!r}; expected one of {', '.join(LAB_IDS)}")
        searcher, _ = self._get_searcher()
        hits: list[DocHit] = []
        for entry, score, terms in searcher.search(query, limit=limit, lab=lab_id, sources=frozenset(sources)):
            body = entry.body if entry.body.strip() else entry.title
            hits.append(
                DocHit(
                    source=entry.source,
                    ref=entry.ref,
                    title=entry.title,
                    snippet=_snippet(body, terms),
                    url=entry.url,
                    score=round(score, 4),
                    page_title=entry.page_title,
                    lab=entry.lab,
                    verified=entry.verified,
                )
            )
        return hits

    # -- read ---------------------------------------------------------------
    def read(self, ref: str, *, max_chars: int = 6000, offset: int = 0) -> DocSection | None:
        """Read a card (``card:<id>`` or a bare id) or a docs location.

        A docs section ref returns that section followed by the rest of its
        page; a page ref returns the whole page.  ``offset`` continues a
        truncated read (use ``next_offset``).  Unknown refs return None.
        """

        max_chars = max(1, int(max_chars))
        offset = max(0, int(offset))
        text = (ref or "").strip()
        if not text:
            return None
        lowered = text.lower()
        if lowered.startswith("card:"):
            return self._read_card(text[5:].strip(), max_chars, offset)
        if not lowered.startswith("docs:") and "/" not in text and "#" not in text:
            card = self.cards.get(text)
            if card is not None:
                return self._read_card(card.id, max_chars, offset)
        return self._read_docs(text[5:] if lowered.startswith("docs:") else text, max_chars, offset)

    def _read_card(self, card_id: str, max_chars: int, offset: int) -> DocSection | None:
        card = self.cards.get(card_id)
        if card is None:
            return None
        full = f"# {card.title}\n\n{card.body}".strip()
        window, next_offset = _window(full, offset, max_chars)
        linked = (self.cards.get(related_id) for related_id in card.related)
        related = tuple((item.id, item.title) for item in linked if item is not None)
        return DocSection(
            source="card",
            ref=card.id,
            title=card.title,
            text=window,
            url=None,
            offset=offset,
            next_offset=next_offset,
            total_chars=len(full),
            labs=card.labs,
            verified=card.verified,
            related=related,
        )

    def _read_docs(self, ref: str, max_chars: int, offset: int) -> DocSection | None:
        data = self._load_docs()
        if data is None:
            return None
        location = _normalize_location(ref, dict.fromkeys((data.site_url, DEFAULT_SITE_URL)))
        if location is None:
            return None
        page_location, _, anchor = location.partition("#")
        note = None
        target = data.by_section.get(location) if anchor else None
        if target is None and anchor:
            lowered = location.lower()
            target = next((value for key, value in data.by_section.items() if key.lower() == lowered), None)
        if target is not None:
            page, start = target
        else:
            page = data.by_page.get(page_location)
            if page is None:
                lowered = page_location.lower()
                page = next((value for key, value in data.by_page.items() if key.lower() == lowered), None)
            if page is None:
                return None
            start = 0
            if anchor:
                note = f"Anchor #{anchor} was not found; showing the whole page."
        full = _render_page(page, start)
        window, next_offset = _window(full, offset, max_chars)
        section = page.sections[start] if page.sections else None
        canonical = section.location if (section is not None and start > 0) else page.location
        return DocSection(
            source="docs",
            ref=canonical,
            title=section.title if section is not None else page.title,
            text=window,
            url=citation_url(canonical, data.site_url),
            page_title=page.title,
            offset=offset,
            next_offset=next_offset,
            total_chars=len(full),
            labs=tuple(sorted(_labs_for_location(page.location))),
            outline=tuple((item.location, item.title) for item in page.sections),
            note=note,
        )

    def page_outline(self, lab: str) -> list[tuple[str, str, str]]:
        """(location, title, url) of the docs pages that belong to a lab, the
        lab's own pages first and then shared pages, each in site order."""

        lab_id = normalize_lab(lab)
        data = self._load_docs()
        if lab_id is None or data is None:
            return []
        prefixes = LAB_DOC_PREFIXES.get(lab_id, ())
        ranked = []
        for position, page in enumerate(data.pages):
            rank = next((index for index, prefix in enumerate(prefixes) if page.location.startswith(prefix)), None)
            if rank is not None:
                ranked.append((rank, position, page))
        ranked.sort(key=lambda item: (item[0], item[1]))
        return [(page.location, page.title, citation_url(page.location, data.site_url)) for _, _, page in ranked]

    # -- update ---------------------------------------------------------------
    def update(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT_S,
        url: str = DEFAULT_URL,
        transport: httpx.BaseTransport | None = None,
    ) -> UpdateResult:
        """Download the public search index into the cache (never raises).

        Sends ``If-None-Match``/``If-Modified-Since`` from the previous
        download, caps the body at :data:`MAX_INDEX_BYTES`, enforces an
        overall ``timeout`` and replaces the cache files atomically.  The
        proxy comes from the environment (``trust_env``).  ``transport`` is
        for tests.
        """

        started = time.monotonic()

        def failed(reason: str, reason_zh: str, status_code: int | None = None) -> UpdateResult:
            return UpdateResult(
                ok=False,
                reason=_public_reason(reason),
                reason_zh=_public_reason(reason_zh),
                status_code=status_code,
                elapsed_s=round(time.monotonic() - started, 3),
                source_url=url,
            )

        current = self._load_docs()
        previous = self._current_meta(current) if current is not None else None
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if previous is not None and previous.get("source_url") == url:
            if isinstance(previous.get("etag"), str):
                headers["If-None-Match"] = previous["etag"]
            if isinstance(previous.get("last_modified"), str):
                headers["If-Modified-Since"] = previous["last_modified"]
        download = _download(url, headers, timeout=max(1.0, float(timeout)), transport=transport)
        if download.error is not None:
            return failed(download.error, download.error_zh or download.error, download.status_code)
        if download.status_code == 304:
            if previous is None:
                return failed("unexpected HTTP 304 without a cached copy", "服务器返回 HTTP 304，但本机还没有缓存", 304)
            try:
                _atomic_write(self.meta_path, _json_bytes({**previous, "checked_at": _iso(_utc_now())}))
            except OSError as exc:
                return failed(
                    f"cannot write the docs cache in {self.cache_dir}: {exc}",
                    f"无法写入课程文档缓存（{self.cache_dir}）：{exc}",
                    304,
                )
            return UpdateResult(
                ok=True,
                not_modified=True,
                status_code=304,
                pages=int(previous.get("pages") or 0),
                sections=int(previous.get("sections") or 0),
                elapsed_s=round(time.monotonic() - started, 3),
                fetched_at=previous.get("fetched_at"),
                source_url=url,
            )
        body = download.body
        try:
            index = _parse_search_index(body, url)
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            return failed(
                f"the downloaded file is not a valid search index: {exc}",
                f"下载的文件不是有效的课程文档搜索索引：{exc}",
                200,
            )
        fetched_at = _iso(_utc_now())
        try:
            meta = self._write_cache(index, body, source_url=url, fetched_at=fetched_at, checked_at=fetched_at,
                                     etag=download.etag, last_modified=download.last_modified)
        except OSError as exc:
            return failed(
                f"cannot write the docs cache in {self.cache_dir}: {exc}",
                f"无法写入课程文档缓存（{self.cache_dir}）：{exc}",
                200,
            )
        return UpdateResult(
            ok=True,
            changed=previous is None or previous.get("sha256") != meta["sha256"],
            status_code=200,
            pages=meta["pages"],
            sections=meta["sections"],
            size_bytes=len(body),
            elapsed_s=round(time.monotonic() - started, 3),
            fetched_at=fetched_at,
            source_url=url,
        )

    def _write_cache(self, index: dict[str, Any], body: bytes, *, source_url: str, fetched_at: str,
                     checked_at: str, etag: str | None, last_modified: str | None) -> dict[str, Any]:
        """Replace the cache files with ``index`` (converted from ``body``); raises OSError."""

        meta: dict[str, Any] = {
            "format": CACHE_FORMAT,
            "fetched_at": fetched_at,
            "checked_at": checked_at,
            "source_url": source_url,
            "etag": etag,
            "last_modified": last_modified,
            "pages": len(index["pages"]),
            "sections": sum(len(page["sections"]) for page in index["pages"]),
            "bytes": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
        }
        index_bytes = _json_bytes({**index, "meta": meta})
        meta["index_sha256"] = hashlib.sha256(index_bytes).hexdigest()
        meta["index_bytes"] = len(index_bytes)
        # index.json first: it carries its own copy of the metadata, so a
        # crash between the two writes leaves a usable cache.
        _atomic_write(self.index_path, index_bytes)
        _atomic_write(self.meta_path, _json_bytes(meta))
        with self._lock:
            self._docs = None
            self._searcher = None
        return meta

    # -- import from the course-files bundle -----------------------------------
    def import_bundle(self, path: Path | str) -> UpdateResult:
        """Copy the search index shipped in the course-files bundle into the cache (never raises).

        ``path`` is the bundle's ``course-docs`` folder or its
        ``search_index.json``; ``source.json`` beside it says where and when
        the release build downloaded the index, so a later ``docs update``
        can revalidate it and its age shows in ``docs status``.  A cache
        downloaded after the bundled copy is kept.
        """

        started = time.monotonic()
        target = Path(path)
        file = target / BUNDLE_INDEX_FILE if target.is_dir() else target

        def failed(reason: str, reason_zh: str) -> UpdateResult:
            return UpdateResult(ok=False, reason=_public_reason(reason), reason_zh=_public_reason(reason_zh),
                                elapsed_s=round(time.monotonic() - started, 3))

        try:
            size = file.stat().st_size
            if size > MAX_INDEX_BYTES:
                return failed(f"{file.name} is larger than {_format_bytes(MAX_INDEX_BYTES)}",
                              f"{file.name} 超过 {_format_bytes(MAX_INDEX_BYTES)} 上限")
            body = file.read_bytes()
        except OSError as exc:
            return failed(f"cannot read {file}: {exc}", f"无法读取 {file}：{exc}")
        source = _read_bundle_source(file)
        digest = hashlib.sha256(body).hexdigest()
        if source["sha256"] is not None and source["sha256"] != digest:
            return failed(f"{file.name} does not match {BUNDLE_SOURCE_FILE}; the bundle is damaged",
                          f"{file.name} 与 {BUNDLE_SOURCE_FILE} 记录的校验值不符，安装包可能已损坏")
        url = source["source_url"]
        fetched_at = source["fetched_at"]
        current = self._load_docs()
        if current is not None:
            meta = self._current_meta(current)
            cached = _parse_iso(meta.get("fetched_at"))
            bundled = _parse_iso(fetched_at)
            if meta.get("sha256") == digest or (cached and bundled and cached >= bundled):
                return UpdateResult(ok=True, not_modified=True, pages=len(current.pages),
                                    sections=len(current.by_section), fetched_at=meta.get("fetched_at"),
                                    source_url=meta.get("source_url") or url,
                                    elapsed_s=round(time.monotonic() - started, 3))
        try:
            index = _parse_search_index(body, url)
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            return failed(f"{file.name} is not a valid search index: {exc}",
                          f"{file.name} 不是有效的课程文档搜索索引：{exc}")
        try:
            meta = self._write_cache(index, body, source_url=url, fetched_at=fetched_at,
                                     checked_at=source.get("checked_at") or fetched_at,
                                     etag=source.get("etag"), last_modified=source.get("last_modified"))
        except OSError as exc:
            return failed(f"cannot write the docs cache in {self.cache_dir}: {exc}",
                          f"无法写入课程文档缓存（{self.cache_dir}）：{exc}")
        return UpdateResult(ok=True, changed=True, pages=meta["pages"], sections=meta["sections"],
                            size_bytes=len(body), elapsed_s=round(time.monotonic() - started, 3),
                            fetched_at=fetched_at, source_url=url)

    def import_with_progress(self, path: Path | str, print_fn: Callable[[str], Any] = print, *,
                             chinese: bool = True) -> int:
        """CLI helper for ``cod-agent docs import``; returns the exit code."""

        def say(english: str, chinese_text: str) -> None:
            print_fn(chinese_text if chinese else english)

        result = self.import_bundle(path)
        day = (result.fetched_at or "")[:10]
        if result.ok and result.not_modified:
            say(f"This computer already has the course docs index from {day} ({result.pages} pages); kept it.",
                f"本机已有 {day} 获取的课程文档索引（{result.pages} 页），保留不变。")
            return 0
        if result.ok:
            say(f"Imported the course docs index: {result.pages} pages, {result.sections} sections "
                f"(downloaded from the course site on {day}). Cache: {self.cache_dir}",
                f"已导入课程文档索引：{result.pages} 页、{result.sections} 节（{day} 从课程网站获取）。"
                f"缓存位置：{self.cache_dir}")
            say(DOCS_NOTICE_EN, DOCS_NOTICE_ZH)
            return 0
        say(f"Could not import the course docs index: {result.reason}",
            f"导入课程文档索引失败：{result.reason_zh or result.reason}")
        say("The tutor still works with its built-in troubleshooting cards; `cod-agent docs update` "
            "downloads the index from the course site.",
            "排障助手仍可使用内置排障卡片；也可以运行 cod-agent docs update 从课程网站下载。")
        return 1

    def update_with_progress(
        self,
        print_fn: Callable[[str], Any] = print,
        *,
        chinese: bool = True,
        timeout: float = DEFAULT_TIMEOUT_S,
        url: str = DEFAULT_URL,
        transport: httpx.BaseTransport | None = None,
    ) -> int:
        """CLI helper for ``cod-agent docs update``; returns the exit code."""

        def say(english: str, chinese_text: str) -> None:
            print_fn(chinese_text if chinese else english)

        site = _site_url_for(url)
        say(f"Downloading the course docs index from {site} ...", f"正在从 {site} 下载课程文档索引……")
        result = self.update(timeout=timeout, url=url, transport=transport)
        if result.ok and result.not_modified:
            say(
                f"The course docs index is up to date ({result.pages} pages).",
                f"课程文档索引已是最新（{result.pages} 页，服务器内容没有变化）。",
            )
            return 0
        if result.ok:
            size = _format_bytes(result.size_bytes)
            say(
                f"Updated the course docs index: {result.pages} pages, {result.sections} sections, "
                f"{size}, {result.elapsed_s:.1f} s. Cache: {self.cache_dir}",
                f"已更新课程文档索引：{result.pages} 页、{result.sections} 节，{size}，"
                f"用时 {result.elapsed_s:.1f} 秒。缓存位置：{self.cache_dir}",
            )
            return 0
        say(
            f"Could not update the course docs index: {result.reason}",
            f"课程文档索引更新失败：{result.reason_zh or result.reason}",
        )
        current = self.status()
        if current.available:
            day = (current.fetched_at or "")[:10]
            say(f"Keeping the cached copy from {day}.", f"继续使用 {day} 下载的已有缓存。")
        else:
            say(
                "The tutor still works with its built-in troubleshooting cards; run "
                "`cod-agent docs update` again when the network is available.",
                "排障助手仍可使用内置排障卡片；联网后请重新运行 cod-agent docs update。",
            )
        say(
            "Behind a proxy? Set HTTPS_PROXY (for example http://127.0.0.1:7890) and try again.",
            "如需通过代理访问，请设置 HTTPS_PROXY 环境变量（例如 http://127.0.0.1:7890）后重试。",
        )
        return 1


def _window(text: str, offset: int, max_chars: int) -> tuple[str, int | None]:
    if offset >= len(text):
        return "", None
    end = offset + max_chars
    if end >= len(text):
        return text[offset:], None
    # Prefer to stop at a line break near the limit.
    cut = text.rfind("\n", offset + max_chars // 2, end)
    if cut > offset:
        end = cut + 1
    return text[offset:end], end


def _render_page(page: _Page, start: int) -> str:
    parts: list[str] = []
    for index in range(start, len(page.sections)):
        section = page.sections[index]
        is_page_entry = index == 0 and section.location == page.location
        heading = ("# " if is_page_entry else "## ") + (section.title or page.title)
        parts.append(heading if not section.text else f"{heading}\n{section.text}")
    if not parts:
        parts.append(f"# {page.title}")
    return "\n\n".join(parts)


_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)


def _strip_site_url(text: str, site_urls: Iterable[str]) -> str | None:
    """The part of a course site URL after the site root (``labs/lab3/sram/#_2``),
    or None for any other URL, scheme or Windows drive path."""

    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host:
        return None
    path = unquote(parts.path or "/")
    for site_url in site_urls:
        site = urlsplit(site_url)
        root = site.path if site.path.endswith("/") else site.path + "/"
        if host != (site.hostname or "").lower():
            continue
        if path.rstrip("/").lower() == root.rstrip("/").lower():
            rest = ""
        elif path.lower().startswith(root.lower()):
            rest = path[len(root):]
        else:
            continue
        fragment = unquote(parts.fragment)
        return f"{rest}#{fragment}" if fragment else rest
    return None


def _normalize_location(ref: str, site_urls: Iterable[str] = (DEFAULT_SITE_URL,)) -> str | None:
    """Map refs such as ``labs/lab3/sram``, ``docs/labs/lab3/sram.md`` or a full
    course site URL to the MkDocs location ``labs/lab3/sram/`` (anchor kept).
    URLs of other sites and other schemes map to None."""

    text = unicodedata.normalize("NFKC", ref).strip()
    if _SCHEME_RE.match(text):
        stripped = _strip_site_url(text, site_urls)
        if stripped is None:
            return None
        text = stripped
    text = text.replace("\\", "/")
    page, _, anchor = text.partition("#")
    page = page.split("?", 1)[0].strip()
    while page.startswith("./"):
        page = page[2:]
    page = page.lstrip("/")
    if page.startswith("docs/"):
        page = page[5:]
    segments = [segment for segment in page.split("/") if segment]
    if any(segment in ("..", ".") for segment in segments):
        return None
    if segments and segments[-1].lower() in ("index.md", "index.html"):
        segments.pop()
    elif segments and segments[-1].lower().endswith((".md", ".html")):
        segments[-1] = segments[-1].rsplit(".", 1)[0]
    if segments == ["index"]:
        segments = []
    location = "/".join(segments) + ("/" if segments else "")
    return f"{location}#{anchor}" if anchor else location
