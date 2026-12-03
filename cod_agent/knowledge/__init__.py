"""Course troubleshooting knowledge shipped with COD-Agent.

The folder holds Simplified Chinese Markdown cards that the course tools
(``course_docs_search``, ``course_docs_read``, ``lab_guide``) load through
``cod_agent.docs_index.KnowledgeBase``:

- ``policy.md``: what the assistant does, the course AI rules and how to report
  AI use (kind ``policy``).
- ``labs/<lab-id>.md``: one guide per id in :data:`LAB_IDS` (kind ``lab``).
- ``symptoms/<card-id>.md``: one symptom per card (kind ``symptom``).
- ``index.json``: generated from the front matter; never edit it by hand.

Every card starts with front matter in exactly this shape (``kind`` may follow
as a sixth key and must then match the folder)::

    ---
    id: <kebab id = file stem>
    title: <中文标题>
    labs: [lab3, lab4]
    keywords: [关键词, english-term, signal_name, error-id]
    verified: true
    ---

``python -m cod_agent.knowledge --check`` validates the cards and the index;
``--write`` regenerates ``index.json``.  The module uses only the standard
library so release tooling and tests can run it without the TUI.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

__all__ = [
    "ALLOWED_FENCE_LANGUAGES",
    "Card",
    "CardError",
    "DOCS_URL_PREFIX",
    "INDEX_FILE",
    "KINDS",
    "KNOWLEDGE_DIR",
    "LAB_IDS",
    "POLICY_REQUIRED_MENTIONS",
    "REQUIRED_SECTIONS",
    "REQUIRED_SYMPTOM_IDS",
    "SIZE_LIMITS",
    "SYMPTOM_COUNT_RANGE",
    "build_index",
    "card_kind_for",
    "docs_url_paths",
    "load_cards",
    "main",
    "parse_card",
    "parse_front_matter",
    "render_index",
    "validate",
]

KNOWLEDGE_DIR: Path = Path(__file__).resolve().parent
INDEX_FILE = "index.json"
POLICY_FILE = "policy.md"

# Mirrors cod_agent.labs.LAB_IDS (a test keeps the two equal).  A local copy
# keeps this validator importable on its own.
LAB_IDS: tuple[str, ...] = ("ex0", "lab1", "lab2", "lab3", "lab4", "lab5", "lab6", "ex2")

KINDS: tuple[str, ...] = ("policy", "lab", "symptom")
_FOLDER_KINDS: dict[str, str] = {"labs": "lab", "symptoms": "symptom"}

# Byte limits per kind, measured after removing a BOM and normalising CRLF.
SIZE_LIMITS: dict[str, int] = {"policy": 2048, "lab": 6144, "symptom": 3072}

REQUIRED_SECTIONS: dict[str, tuple[str, ...]] = {
    "policy": (),
    "lab": (
        "目标与交付物",
        "关键文件与信号",
        "常见症状 → 可能原因 → 如何取证",
        "本地复现建议",
        "助手不代写的部分",
        "相关文档",
    ),
    "symptom": ("症状", "原因", "如何确认", "怎么改的方向（不给代码）", "相关"),
}

# The upper bound keeps the set curated but must leave room for the cards TAs
# add during the semester (docs/cod-agent/ta-guide.md, section 5).
SYMPTOM_COUNT_RANGE: tuple[int, int] = (20, 40)
REQUIRED_SYMPTOM_IDS: tuple[str, ...] = (
    "pll-lock-reset",
    "tb-uart-baud-mismatch",
    "lab4-tb-unmapped-addr",
    "lab3-tb-false-pass",
    "icarus-unpacked-array-param",
    "gcc-zicsr-misa-spec",
    "supervisor-version-mismatch",
    "term-port-in-use",
    "latch-inferred",
    "multi-driven",
    "wishbone-stuck-no-ack",
    "sram-tristate-xz",
    "uart-status-byte-lane",
    "signed-shift",
    "load-use-hazard",
    "forwarding-x0",
    "branch-flush",
    "ci-vs-local",
    "vivado-path-issues",
    "base-ram-init-file",
    "xsim-antivirus",
    "combinational-loop-iteration-limit",
    "dcp-missing",
    "nstd-1-io-standard",
    "timing-not-met",
    "sim-vs-board",
    "x-propagation",
    "reset-polarity",
)

# The policy card must point students at the Host-written log and the export
# command (cod_agent.paths.USAGE_LOG and the /report product command).  The
# command is matched with its backticks, because ".cod-agent/reports/" alone
# would otherwise satisfy a plain "/report" search.
POLICY_REQUIRED_MENTIONS: tuple[str, ...] = (".cod-agent/ai-usage.jsonl", "`/report`")

DOCS_URL_PREFIX = "https://lab.cs.tsinghua.edu.cn/cod-lab-docs/"
# Fenced blocks may show logs and commands only, never HDL or assembly.
ALLOWED_FENCE_LANGUAGES: tuple[str, ...] = ("text", "shell", "console", "powershell", "tcl")

_FRONT_MATTER_KEYS: tuple[str, ...] = ("id", "title", "labs", "keywords", "verified")
_OPTIONAL_KEYS: tuple[str, ...] = ("kind",)
_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_KEY_LINE_RE = re.compile(r"^([a-z]+): (.*)$")
_CJK_RE = re.compile("[" + chr(0x3400) + "-" + chr(0x9FFF) + "]")
_BOM = chr(0xFEFF)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_URL_RE = re.compile("https?://[^\\s)<>\\]），、。；,]+")
_DOCS_PATH_RE = re.compile(r"^(?:[a-z0-9][a-z0-9_-]*/)+$")
_CARD_LINK_RE = re.compile("^-\\s*卡片：(.*)$")  # "- 卡片：id、id"
# Plain YAML scalars must not start with an indicator character.
_YAML_LEADING = frozenset("-?:,[]{}#&*!|>'\"%@`")
_FORBIDDEN_IN_ITEM = frozenset(",[]{}:?#")
_HDL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\balways_(?:ff|comb|latch)\b"),
    re.compile(r"\balways\s*@"),
    re.compile(r"^\s*assign\s+[\w\[\]{}.:' ]+=", re.MULTILINE),
    re.compile(r"^\s*module\s+\w+\s*[#(;]", re.MULTILINE),
    re.compile(r"^\s*endmodule\b", re.MULTILINE),
    re.compile(r"\w\s*<=\s*[^;\n]*;\s*$", re.MULTILINE),
)

_TITLE_MAX_CHARS = 64
_KEYWORDS_RANGE = (3, 24)
_KEYWORD_MAX_CHARS = 48
_SKIPPED_FILES = frozenset({"readme.md"})


class CardError(ValueError):
    """A card that cannot be parsed."""


@dataclass(frozen=True)
class Card:
    """One parsed knowledge card."""

    id: str
    title: str
    kind: str
    labs: tuple[str, ...]
    keywords: tuple[str, ...]
    verified: bool
    path: str  # POSIX path relative to the knowledge root, e.g. "labs/lab3.md"
    body: str
    size: int  # bytes of the normalised file
    related: tuple[str, ...] = ()  # card ids from the "- 卡片：" line

    def index_entry(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "kind": self.kind,
            "labs": list(self.labs),
            "keywords": list(self.keywords),
            "verified": self.verified,
            "path": self.path,
            "related": list(self.related),
        }


def _normalise(text: str) -> str:
    if text.startswith(_BOM):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def card_kind_for(relative_path: str) -> str | None:
    """Kind implied by a POSIX path relative to the knowledge root."""

    parts = relative_path.split("/")
    if parts == [POLICY_FILE]:
        return "policy"
    if len(parts) == 2 and parts[0] in _FOLDER_KINDS and parts[1].endswith(".md"):
        return _FOLDER_KINDS[parts[0]]
    return None


def _check_plain_scalar(value: str, what: str, *, flow: bool) -> None:
    if not value:
        raise CardError(f"{what} is empty")
    if value != value.strip():
        raise CardError(f"{what} {value!r} has leading or trailing spaces")
    if value[0] in _YAML_LEADING:
        raise CardError(f"{what} {value!r} starts with a YAML indicator character")
    if ": " in value or " #" in value or value.endswith(":"):
        raise CardError(f"{what} {value!r} contains ': ', ' #' or a trailing ':'")
    if flow and any(char in _FORBIDDEN_IN_ITEM for char in value):
        raise CardError(f"{what} {value!r} contains one of , [ ] {{ }} : ? #")
    if any(ord(char) < 32 for char in value):
        raise CardError(f"{what} {value!r} contains a control character")


def _parse_flow_list(value: str, what: str) -> tuple[str, ...]:
    if not (value.startswith("[") and value.endswith("]")):
        raise CardError(f"{what} must be a flow list like [a, b]")
    inner = value[1:-1].strip()
    if not inner:
        return ()
    items = tuple(item.strip() for item in inner.split(","))
    for item in items:
        _check_plain_scalar(item, f"{what} item", flow=True)
    return items


def parse_front_matter(text: str) -> tuple[dict[str, Any], str]:
    """Split a card into strictly validated front matter and its Markdown body.

    Returns ``(meta, body)`` where ``meta`` has ``id`` and ``title`` (str),
    ``labs`` and ``keywords`` (tuples of str), ``verified`` (bool) and, when
    present, ``kind`` (str).  Raises :class:`CardError` on any deviation from
    the documented shape, so the YAML loader in ``docs_index`` and this parser
    always agree.
    """

    lines = _normalise(text).split("\n")
    if not lines or lines[0] != "---":
        raise CardError("front matter must start with a '---' line")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise CardError("front matter is not closed by a '---' line") from None
    raw_lines = lines[1:end]
    expected = list(_FRONT_MATTER_KEYS)
    if len(raw_lines) > len(expected):
        expected += list(_OPTIONAL_KEYS[: len(raw_lines) - len(expected)])
    keys: list[str] = []
    values: dict[str, str] = {}
    for line in raw_lines:
        match = _KEY_LINE_RE.match(line)
        if match is None:
            raise CardError(f"front matter line {line!r} is not 'key: value'")
        keys.append(match.group(1))
        values[match.group(1)] = match.group(2)
    if keys != expected:
        raise CardError(
            f"front matter keys must be {', '.join(_FRONT_MATTER_KEYS)} (optionally followed by kind) "
            f"in this order, found {', '.join(keys) or 'none'}"
        )
    card_id = values["id"]
    if not _ID_RE.match(card_id):
        raise CardError(f"id {card_id!r} is not a lower-case kebab-case id")
    title = values["title"]
    _check_plain_scalar(title, "title", flow=False)
    if not _CJK_RE.search(title):
        raise CardError(f"title {title!r} must be Chinese")
    if len(title) > _TITLE_MAX_CHARS:
        raise CardError(f"title is longer than {_TITLE_MAX_CHARS} characters")
    verified = values["verified"]
    if verified not in ("true", "false"):
        raise CardError(f"verified must be true or false, found {verified!r}")
    meta: dict[str, Any] = {
        "id": card_id,
        "title": title,
        "labs": _parse_flow_list(values["labs"], "labs"),
        "keywords": _parse_flow_list(values["keywords"], "keywords"),
        "verified": verified == "true",
    }
    if "kind" in values:
        kind = values["kind"]
        if kind not in KINDS:
            raise CardError(f"kind {kind!r} is not one of {', '.join(KINDS)}")
        meta["kind"] = kind
    body = "\n".join(lines[end + 1 :]).strip("\n")
    return meta, body


def _related_ids(body: str) -> tuple[str, ...]:
    related: list[str] = []
    for line in body.split("\n"):
        match = _CARD_LINK_RE.match(line.strip())
        if match is None:
            continue
        for item in re.split("[、,，]", match.group(1)):
            card_id = item.strip()
            if card_id and card_id not in related:
                related.append(card_id)
    return tuple(related)


def parse_card(text: str, relative_path: str) -> Card:
    """Parse one card; ``relative_path`` is POSIX and relative to the root."""

    kind = card_kind_for(relative_path)
    if kind is None:
        raise CardError("cards belong in policy.md, labs/<lab>.md or symptoms/<id>.md")
    meta, body = parse_front_matter(text)
    if meta.get("kind", kind) != kind:
        raise CardError(f"kind {meta['kind']!r} does not match the folder kind {kind!r}")
    stem = relative_path.rsplit("/", 1)[-1][: -len(".md")]
    if meta["id"] != stem:
        raise CardError(f"id {meta['id']!r} must equal the file stem {stem!r}")
    return Card(
        id=meta["id"],
        title=meta["title"],
        kind=kind,
        labs=meta["labs"],
        keywords=meta["keywords"],
        verified=meta["verified"],
        path=relative_path,
        body=body,
        size=len(_normalise(text).encode("utf-8")),
        related=_related_ids(body),
    )


def _card_files(root: Path, errors: list[str]) -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix()
        if any(part.startswith((".", "_")) for part in relative.split("/")):
            continue
        if path.is_dir():
            if relative not in _FOLDER_KINDS:
                errors.append(f"{relative}/: unexpected folder (use labs/ or symptoms/)")
            continue
        if relative == INDEX_FILE or path.name.lower() in _SKIPPED_FILES:
            continue
        if path.suffix == ".md" and card_kind_for(relative) is not None:
            files.append((relative, path))
        elif not (path.suffix == ".py" and "/" not in relative):
            errors.append(f"{relative}: unexpected file in the knowledge folder")
    return files


def load_cards(root: Path | str = KNOWLEDGE_DIR) -> tuple[list[Card], list[str]]:
    """Parse every card below ``root``; returns ``(cards, errors)``."""

    root = Path(root)
    errors: list[str] = []
    cards: list[Card] = []
    if not root.is_dir():
        return cards, [f"{root}: knowledge folder does not exist"]
    for relative, path in _card_files(root, errors):
        try:
            text = path.read_bytes().decode("utf-8")
            cards.append(parse_card(text, relative))
        except (OSError, UnicodeDecodeError, CardError) as exc:
            errors.append(f"{relative}: {exc}")
    return cards, errors


def _order_key(card: Card) -> tuple[int, int, str]:
    kind_rank = KINDS.index(card.kind)
    lab_rank = LAB_IDS.index(card.id) if card.kind == "lab" and card.id in LAB_IDS else len(LAB_IDS)
    return kind_rank, lab_rank, card.id


def build_index(cards: Sequence[Card]) -> list[dict[str, Any]]:
    """Index entries: policy first, then lab guides in LAB_IDS order, then
    symptom cards sorted by id."""

    return [card.index_entry() for card in sorted(cards, key=_order_key)]


def render_index(entries: Sequence[dict[str, Any]]) -> str:
    return json.dumps(list(entries), ensure_ascii=False, indent=2) + "\n"


def docs_url_paths(card: Card) -> list[str]:
    """Course documentation paths cited by a card, e.g. ``labs/lab3/lab3/``."""

    paths: list[str] = []
    for url in _URL_RE.findall(card.body):
        if url.startswith(DOCS_URL_PREFIX):
            path = url[len(DOCS_URL_PREFIX) :]
            if path not in paths:
                paths.append(path)
    return paths


def _sections(body: str) -> list[str]:
    headings: list[str] = []
    in_fence = False
    for line in body.split("\n"):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        match = _HEADING_RE.match(line)
        if not in_fence and match is not None and len(match.group(1)) == 2:
            headings.append(match.group(2))
    return headings


def _check_fences(card: Card) -> list[str]:
    errors: list[str] = []
    opening: str | None = None
    block: list[str] = []
    for number, line in enumerate(card.body.split("\n"), start=1):
        match = _FENCE_RE.match(line)
        if match is None:
            if opening is not None:
                block.append(line)
            continue
        fence, info = match.group(1), match.group(2).strip()
        if opening is None:
            opening = fence
            block = []
            language = info.lower()
            if language not in ALLOWED_FENCE_LANGUAGES:
                errors.append(
                    f"{card.path}: body line {number}: fenced block language {language or '(none)'!r} "
                    f"is not one of {', '.join(ALLOWED_FENCE_LANGUAGES)}"
                )
        elif fence[0] == opening[0] and len(fence) >= len(opening) and not info:
            text = "\n".join(block)
            if any(pattern.search(text) for pattern in _HDL_PATTERNS):
                errors.append(f"{card.path}: fenced block ending at body line {number} looks like HDL code")
            opening = None
        else:
            block.append(line)
    if opening is not None:
        errors.append(f"{card.path}: fenced block is not closed")
    return errors


def _check_card(card: Card) -> list[str]:
    errors: list[str] = []
    where = card.path
    limit = SIZE_LIMITS[card.kind]
    if card.size > limit:
        errors.append(f"{where}: {card.size} bytes, the limit for {card.kind} cards is {limit}")
    if card.kind == "policy" and card.id != "policy":
        errors.append(f"{where}: the policy card id must be 'policy'")
    if card.kind == "lab" and card.labs != (card.id,):
        errors.append(f"{where}: a lab guide must have labs: [{card.id}]")
    if card.kind == "symptom" and not card.labs:
        errors.append(f"{where}: a symptom card needs at least one lab")
    unknown = [lab for lab in card.labs if lab not in LAB_IDS]
    if unknown:
        errors.append(f"{where}: unknown lab ids {', '.join(unknown)} (known: {', '.join(LAB_IDS)})")
    if len(set(card.labs)) != len(card.labs):
        errors.append(f"{where}: duplicate lab ids")
    elif not unknown and list(card.labs) != sorted(card.labs, key=LAB_IDS.index):
        errors.append(f"{where}: list labs in course order ({', '.join(LAB_IDS)})")
    low, high = _KEYWORDS_RANGE
    if not low <= len(card.keywords) <= high:
        errors.append(f"{where}: {len(card.keywords)} keywords, expected {low} to {high}")
    folded = [keyword.casefold() for keyword in card.keywords]
    if len(set(folded)) != len(folded):
        errors.append(f"{where}: duplicate keywords")
    long_keywords = [keyword for keyword in card.keywords if len(keyword) > _KEYWORD_MAX_CHARS]
    if long_keywords:
        errors.append(f"{where}: keywords longer than {_KEYWORD_MAX_CHARS} characters: {long_keywords}")
    required = REQUIRED_SECTIONS[card.kind]
    if required:
        found = _sections(card.body)
        if found != list(required):
            errors.append(f"{where}: level-2 sections must be exactly {list(required)}, found {found}")
    if card.kind == "policy":
        missing = [text for text in POLICY_REQUIRED_MENTIONS if text not in card.body]
        if missing:
            errors.append(f"{where}: the policy must mention {', '.join(missing)}")
    errors.extend(_check_fences(card))
    for url in _URL_RE.findall(card.body):
        if url.startswith(DOCS_URL_PREFIX) and not _DOCS_PATH_RE.match(url[len(DOCS_URL_PREFIX) :]):
            errors.append(f"{where}: course docs link {url} must look like {DOCS_URL_PREFIX}<path>/")
    if card.id in card.related:
        errors.append(f"{where}: the card list refers to the card itself")
    return errors


def validate(root: Path | str = KNOWLEDGE_DIR) -> list[str]:
    """Check every card and the committed index; returns readable errors."""

    root = Path(root)
    cards, errors = load_cards(root)
    by_id: dict[str, Card] = {}
    for card in cards:
        if card.id in by_id:
            errors.append(f"{card.path}: duplicate id {card.id!r} (also in {by_id[card.id].path})")
            continue
        by_id[card.id] = card
        errors.extend(_check_card(card))
    for card in by_id.values():
        for related_id in card.related:
            target = by_id.get(related_id)
            if target is None:
                errors.append(f"{card.path}: the card list names unknown card {related_id!r}")
            elif card.kind == "lab" and target.kind != "symptom":
                errors.append(f"{card.path}: a lab guide may list symptom cards only, not {related_id!r}")
    if POLICY_FILE not in {card.path for card in cards}:
        errors.append(f"{POLICY_FILE}: missing")
    guides = {card.id for card in by_id.values() if card.kind == "lab"}
    missing_guides = [lab for lab in LAB_IDS if lab not in guides]
    if missing_guides:
        errors.append(f"labs/: missing guides for {', '.join(missing_guides)}")
    symptoms = {card.id for card in by_id.values() if card.kind == "symptom"}
    low, high = SYMPTOM_COUNT_RANGE
    if not low <= len(symptoms) <= high:
        errors.append(f"symptoms/: {len(symptoms)} cards, expected {low} to {high}")
    missing_symptoms = [card_id for card_id in REQUIRED_SYMPTOM_IDS if card_id not in symptoms]
    if missing_symptoms:
        errors.append(f"symptoms/: missing required cards {', '.join(missing_symptoms)}")
    expected = render_index(build_index(list(by_id.values())))
    try:
        committed = _normalise((root / INDEX_FILE).read_bytes().decode("utf-8"))
    except FileNotFoundError:
        errors.append(f"{INDEX_FILE}: missing; run python -m cod_agent.knowledge --write")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"{INDEX_FILE}: {exc}")
    else:
        if committed != expected:
            errors.append(f"{INDEX_FILE}: out of date; run python -m cod_agent.knowledge --write")
    return errors


def _emit(text: str, stream: TextIO | None = None) -> None:
    target = stream if stream is not None else sys.stdout
    encoding = getattr(target, "encoding", None) or "utf-8"
    target.write(text.encode(encoding, errors="backslashreplace").decode(encoding, errors="replace") + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m cod_agent.knowledge",
        description="Validate the COD-Agent knowledge cards or regenerate index.json.",
    )
    parser.add_argument("--root", type=Path, default=KNOWLEDGE_DIR, help="knowledge folder (default: the packaged one)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="validate the cards and index.json (default)")
    mode.add_argument("--write", action="store_true", help="regenerate index.json, then validate")
    args = parser.parse_args(list(argv) if argv is not None else None)
    root: Path = args.root
    if args.write:
        cards, errors = load_cards(root)
        ids = [card.id for card in cards]
        if not errors and len(ids) != len(set(ids)):
            errors = ["duplicate card ids"]
        if errors:
            for error in errors:
                _emit(f"error: {error}", sys.stderr)
            _emit(f"{INDEX_FILE} was not written", sys.stderr)
            return 1
        (root / INDEX_FILE).write_bytes(render_index(build_index(cards)).encode("utf-8"))
        _emit(f"wrote {root / INDEX_FILE} ({len(cards)} cards)")
    errors = validate(root)
    for error in errors:
        _emit(f"error: {error}", sys.stderr)
    if errors:
        return 1
    cards, _ = load_cards(root)
    counts = ", ".join(f"{kind} {sum(1 for card in cards if card.kind == kind)}" for kind in KINDS)
    _emit(f"ok: {len(cards)} cards ({counts})")
    return 0
