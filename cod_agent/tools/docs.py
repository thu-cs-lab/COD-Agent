"""Course documentation tools: course_docs_search, course_docs_read, lab_guide.

These tools read only the packaged troubleshooting cards (``cod_agent/knowledge``)
and the Host-side course docs cache that ``cod-agent docs update`` (or ``/docs``)
writes into the per-user cache directory.  They never touch the student's
workspace, run commands or use the network, so they need no capability grant
and export no ``shell_grants``.  Refs are looked up in the loaded index, never
joined onto file paths.
"""

from __future__ import annotations

import threading
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent_libos.tools.base import SyncAgentTool, ToolContext, ToolPolicy
from cod_agent.docs_index import DocsIndex, DocsStatus, normalize_lab
from cod_agent.paths import docs_cache_dir

LabId = Literal["ex0", "lab1", "lab2", "lab3", "lab4", "lab5", "lab6", "ex2"]

_POLICY = ToolPolicy(side_effects=False, idempotent=True, timeout_s=10.0)
_TAGS = ["cod-agent", "course", "docs"]
READ_MAX_CHARS = 12_000
GUIDE_MAX_CHARS = 8_000
_OUTLINE_LIMIT = 40
_UPDATE_HINT = "`cod-agent docs update` in a terminal (or /docs in the tutor)"

_shared: dict[str, DocsIndex] = {}
_shared_lock = threading.Lock()


def shared_index() -> DocsIndex:
    """One DocsIndex per cache directory for every tool in this process."""

    directory = docs_cache_dir()
    key = str(directory)
    with _shared_lock:
        index = _shared.get(key)
        if index is None:
            index = _shared[key] = DocsIndex(directory)
        return index


def _lab_before(value: Any) -> Any:
    if isinstance(value, str):
        return normalize_lab(value) or value
    return value


# ---------------------------------------------------------------------------
# Shared output models
# ---------------------------------------------------------------------------


class IndexStatus(BaseModel):
    docs_available: bool
    docs_fetched_at: str | None = None
    docs_pages: int = 0
    docs_stale: bool = False
    cards: int = 0
    note: str | None = None


class RefTitle(BaseModel):
    ref: str
    title: str


class CardSummary(BaseModel):
    id: str
    title: str
    verified: bool | None = None


class DocPage(BaseModel):
    ref: str
    title: str
    url: str


def _index_status(index: DocsIndex, *, searched_docs: bool = True) -> IndexStatus:
    status: DocsStatus = index.status()
    note = None
    if not status.available:
        if status.error:
            note = (
                "The course docs cache on this computer is unreadable"
                + (", so only the built-in troubleshooting cards were searched" if searched_docs else "")
                + f". The student can download it again with {_UPDATE_HINT}."
            )
        else:
            note = (
                "The course docs index is not on this computer"
                + (", so only the built-in troubleshooting cards were searched" if searched_docs else "")
                + f". The student can rerun the installer from the course-files bundle, or download the "
                f"course docs index with {_UPDATE_HINT}."
            )
    elif status.stale:
        age = f"{status.age_days:.0f} days ago" if status.age_days is not None else "a while ago"
        note = f"The course docs cache was last updated {age}; suggest {_UPDATE_HINT} if something looks outdated."
    return IndexStatus(
        docs_available=status.available,
        docs_fetched_at=status.fetched_at,
        docs_pages=status.pages,
        docs_stale=status.available and status.stale,
        cards=len(index.cards.cards),
        note=note,
    )


class _IndexedTool:
    """Mixin: tools use an injected index (tests) or the process-wide one."""

    def __init__(self, index: DocsIndex | None = None) -> None:
        self._index = index

    @property
    def index(self) -> DocsIndex:
        return self._index if self._index is not None else shared_index()


# ---------------------------------------------------------------------------
# course_docs_search
# ---------------------------------------------------------------------------


class CourseDocsSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        min_length=1,
        max_length=200,
        description="Keywords or a short question in Chinese or English, e.g. 'SRAM 读时序' or 'wishbone ack 不返回'.",
    )
    lab: LabId | None = Field(
        default=None,
        description="Only that lab's doc pages and cards. Omit to also search the FAQ and appendix pages.",
    )
    limit: int = Field(default=5, ge=1, le=10)

    _normalize_lab = field_validator("lab", mode="before")(_lab_before)


class SearchHit(BaseModel):
    source: Literal["card", "docs"]
    ref: str
    title: str
    page: str | None = None
    snippet: str
    url: str | None = None
    lab: str | None = None
    verified: bool | None = None


class CourseDocsSearchOutput(BaseModel):
    hits: list[SearchHit]
    index: IndexStatus


class CourseDocsSearchTool(_IndexedTool, SyncAgentTool[CourseDocsSearchArgs]):
    name = "course_docs_search"
    description = (
        "Search the Computer Organization course docs (public lab site, cached on this computer) and the "
        "built-in troubleshooting cards. Returns ranked hits with ref, title, snippet and citation url; "
        "cards rank first. Read a hit in full with course_docs_read."
    )
    args_schema = CourseDocsSearchArgs
    output_schema = CourseDocsSearchOutput
    policy = _POLICY
    tags = [*_TAGS, "search"]

    def run(self, args: CourseDocsSearchArgs, ctx: ToolContext) -> dict[str, Any]:
        index = self.index
        hits = index.search(args.query, limit=args.limit, lab=args.lab)
        status = _index_status(index)
        if not hits:
            hint = (
                "No matches. Try fewer or other keywords (terms used in the lab docs, signal names, addresses)"
                + (" or search without the lab filter." if args.lab else ".")
            )
            status.note = f"{hint} {status.note}" if status.note else hint
        return CourseDocsSearchOutput(
            hits=[
                SearchHit(
                    source="card" if hit.source == "card" else "docs",
                    ref=hit.ref,
                    title=hit.title,
                    page=hit.page_title if hit.page_title and hit.page_title != hit.title else None,
                    snippet=hit.snippet,
                    url=hit.url,
                    lab=hit.lab,
                    verified=hit.verified,
                )
                for hit in hits
            ],
            index=status,
        ).model_dump()


# ---------------------------------------------------------------------------
# course_docs_read
# ---------------------------------------------------------------------------


class CourseDocsReadArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: str = Field(
        min_length=1,
        max_length=300,
        description="A hit's ref: a card id, or a docs location such as 'labs/lab3/sram/#_2' or 'faq2025/'.",
    )
    max_chars: int = Field(default=6000, ge=200, le=READ_MAX_CHARS)
    offset: int = Field(default=0, ge=0, le=10_000_000, description="Continue a truncated read from next_offset.")


class CourseDocsReadOutput(BaseModel):
    found: bool
    source: Literal["card", "docs"] | None = None
    ref: str | None = None
    title: str | None = None
    page: str | None = None
    url: str | None = None
    text: str = ""
    offset: int = 0
    next_offset: int | None = None
    total_chars: int = 0
    labs: list[str] = Field(default_factory=list)
    verified: bool | None = None
    outline: list[RefTitle] = Field(default_factory=list)
    related: list[RefTitle] = Field(default_factory=list)
    note: str | None = None


class CourseDocsReadTool(_IndexedTool, SyncAgentTool[CourseDocsReadArgs]):
    name = "course_docs_read"
    description = (
        "Read a troubleshooting card (by id) or a course docs page or section (by ref from course_docs_search). "
        "A section ref returns that section and the rest of its page; continue long text with "
        "offset=next_offset. Cite the returned url."
    )
    args_schema = CourseDocsReadArgs
    output_schema = CourseDocsReadOutput
    policy = _POLICY
    tags = [*_TAGS, "read"]

    def run(self, args: CourseDocsReadArgs, ctx: ToolContext) -> dict[str, Any]:
        index = self.index
        section = index.read(args.ref, max_chars=args.max_chars, offset=args.offset)
        if section is None:
            status = _index_status(index, searched_docs=False)
            note = "No card or course docs page matches this ref; use a ref returned by course_docs_search."
            if not status.docs_available and status.note:
                note = f"{note} {status.note}"
            return CourseDocsReadOutput(found=False, ref=args.ref, note=note).model_dump()
        note = section.note
        if section.next_offset is not None:
            more = f"Truncated; call again with offset={section.next_offset} to continue."
            note = f"{note} {more}" if note else more
        if section.source == "card" and section.verified is False:
            unverified = "This card is marked unverified; check it against the student's evidence."
            note = f"{note} {unverified}" if note else unverified
        return CourseDocsReadOutput(
            found=True,
            source="card" if section.source == "card" else "docs",
            ref=section.ref,
            title=section.title,
            page=section.page_title if section.page_title and section.page_title != section.title else None,
            url=section.url,
            text=section.text,
            offset=section.offset,
            next_offset=section.next_offset,
            total_chars=section.total_chars,
            labs=list(section.labs),
            verified=section.verified,
            outline=[RefTitle(ref=ref, title=title) for ref, title in section.outline[:_OUTLINE_LIMIT]],
            related=[RefTitle(ref=ref, title=title) for ref, title in section.related],
            note=note,
        ).model_dump()


# ---------------------------------------------------------------------------
# lab_guide
# ---------------------------------------------------------------------------


class LabGuideArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lab: LabId = Field(description="ex0, lab1-lab6 or ex2 (大实验进阶).")

    _normalize_lab = field_validator("lab", mode="before")(_lab_before)


class GuideCard(BaseModel):
    id: str
    title: str
    text: str
    verified: bool | None = None
    truncated: bool = False


class LabGuideOutput(BaseModel):
    lab: str
    found: bool
    card: GuideCard | None = None
    symptoms: list[CardSummary] = Field(default_factory=list)
    doc_pages: list[DocPage] = Field(default_factory=list)
    index: IndexStatus
    note: str | None = None


class LabGuideTool(_IndexedTool, SyncAgentTool[LabGuideArgs]):
    name = "lab_guide"
    description = (
        "Get the troubleshooting guide card for one lab (ex0, lab1-lab6, ex2): known pitfalls and checks, "
        "related symptom cards (read them with course_docs_read) and the lab's course doc pages."
    )
    args_schema = LabGuideArgs
    output_schema = LabGuideOutput
    policy = _POLICY
    tags = [*_TAGS, "guide"]

    def run(self, args: LabGuideArgs, ctx: ToolContext) -> dict[str, Any]:
        index = self.index
        cards = index.cards
        guide = cards.lab_card(args.lab)
        related = cards.related_cards(args.lab, guide)
        pages = index.page_outline(args.lab)
        status = _index_status(index, searched_docs=False)
        card = None
        note = None
        if guide is not None:
            full = f"# {guide.title}\n\n{guide.body}".strip()
            truncated = len(full) > GUIDE_MAX_CHARS
            card = GuideCard(
                id=guide.id,
                title=guide.title,
                text=full[:GUIDE_MAX_CHARS],
                verified=guide.verified,
                truncated=truncated,
            )
            if truncated:
                note = (
                    f"Guide truncated; read the rest with "
                    f"course_docs_read(ref='{guide.id}', offset={GUIDE_MAX_CHARS})."
                )
        else:
            note = "No guide card for this lab in this build; use course_docs_search and the lab's doc pages."
        return LabGuideOutput(
            lab=args.lab,
            found=guide is not None,
            card=card,
            symptoms=[CardSummary(id=item.id, title=item.title, verified=item.verified) for item in related],
            doc_pages=[DocPage(ref=ref, title=title, url=url) for ref, title, url in pages],
            index=status,
            note=note,
        ).model_dump()


TOOLS = (CourseDocsSearchTool, CourseDocsReadTool, LabGuideTool)
