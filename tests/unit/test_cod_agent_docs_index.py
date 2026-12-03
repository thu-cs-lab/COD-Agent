"""Course docs index, search and knowledge cards (Host side, offline)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from cod_agent import docs_index
from cod_agent.docs_index import (
    DEFAULT_SITE_URL,
    DEFAULT_URL,
    SNIPPET_CHARS,
    DocsIndex,
    KnowledgeBase,
    build_index,
    html_to_text,
    inline_text,
    normalize_lab,
    tokenize,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "cod_agent"
DOCS_JSON = FIXTURES / "docs" / "search_index.json"
CARDS_DIR = FIXTURES / "knowledge"
ETAG = 'W/"fixture-1"'
LAST_MODIFIED = "Tue, 01 Dec 2026 03:04:18 GMT"
_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


@pytest.fixture(autouse=True)
def _isolated_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A proxy in the developer's environment would bypass the mock transport,
    # and the default cache directory must never be the real per-user one.
    for name in _PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))


def test_default_cache_directory_follows_the_host_override(tmp_path: Path) -> None:
    index = DocsIndex()

    assert index.cache_dir == tmp_path / "cod-home" / "cache" / "docs"
    assert not index.status().available
    assert not index.cache_dir.exists()


def _server(body: bytes, *, seen: list[httpx.Request] | None = None, etag: str = ETAG) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"etag": etag})
        return httpx.Response(
            200,
            content=body,
            headers={"etag": etag, "last-modified": LAST_MODIFIED, "content-type": "application/json"},
        )

    return httpx.MockTransport(handler)


def _failing(exc: Exception) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return httpx.MockTransport(handler)


def _index(tmp_path: Path, *, cards: Path | None = CARDS_DIR) -> DocsIndex:
    index = DocsIndex(tmp_path / "cache", cards=KnowledgeBase(cards if cards is not None else tmp_path / "no-cards"))
    result = index.update(transport=_server(DOCS_JSON.read_bytes()))
    assert result.ok, result.reason
    return index


# -- HTML conversion and tokens ------------------------------------------------


def test_html_to_text_keeps_lists_code_and_drops_scripts() -> None:
    html = (
        "<p>a</p> <ul> <li>x<ul> <li>y</li> </ul> </li> </ul> <ol> <li>one</li> <li>two</li> </ol>"
        "<pre><code>line1\n  line2 &lt;= 1;\n</code></pre><script>bad()</script><style>p{}</style>"
        "<p>&lt;tag&gt; &amp; <code>sig_o</code> x<code></code>y</p><h2>Head</h2><p>body</p>"
        "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"
    )

    assert html_to_text(html).split("\n") == [
        "a",
        "- x",
        "  - y",
        "1. one",
        "2. two",
        "```",
        "line1",
        "  line2 <= 1;",
        "```",
        "<tag> & `sig_o` xy",
        "## Head",
        "body",
        "A | B",
        "1 | 2",
    ]


def test_inline_text_flattens_heading_markup() -> None:
    assert inline_text("使用 <code>casez</code> 而不是 <code>casex</code>") == "使用 casez 而不是 casex"
    assert inline_text("plain &amp; simple") == "plain & simple"
    assert inline_text("") == ""


def test_tokenize_normalizes_hex_identifiers_and_cjk() -> None:
    assert tokenize("SRAM 的时序") == ["sram", "的时", "时序"]
    assert tokenize("wb_ack_o") == ["wb_ack_o", "wb", "ack"]
    assert tokenize("0x1000_0005") == ["0x10000005", "10000005"]
    assert tokenize("32'h1000_0005") == ["0x10000005", "10000005"]
    assert tokenize("0x0020") == ["0x20"]
    assert tokenize("SEL=4'b0010") == ["sel", "4'b0010"]
    assert tokenize("读") == ["读"]
    assert tokenize("how to fix the ACK") == ["fix", "ack"]
    assert tokenize("ＳＲＡＭ\u3000时序") == ["sram", "时序"]
    assert tokenize("？！") == []


def test_normalize_lab_accepts_loose_spellings() -> None:
    assert normalize_lab("Lab 3") == "lab3"
    assert normalize_lab("实验4") == "lab4"
    assert normalize_lab("lab0") == "ex0"
    assert normalize_lab("EX2") == "ex2"
    assert normalize_lab("lab9") is None
    assert normalize_lab(None) is None


# -- index construction ------------------------------------------------------------


def test_build_index_groups_sections_by_page() -> None:
    index = build_index(json.loads(DOCS_JSON.read_text(encoding="utf-8")))

    pages = {page["location"]: page for page in index["pages"]}
    assert index["skipped"] == 1  # the entry with a non-string location
    assert index["site_url"] == DEFAULT_SITE_URL
    assert pages[""]["title"] == "计组实验文档（测试样例）"
    assert [section["location"] for section in pages[""]["sections"]] == ["", "#_1"]
    sram = pages["labs/lab3/sram/"]
    assert sram["title"] == "SRAM"
    assert [section["title"] for section in sram["sections"]] == [
        "SRAM", "SRAM 的信号", "SRAM 的时序", "读时序", "写时序", "使用 casez 而不是 casex",
    ]
    write = sram["sections"][4]["text"]
    assert "```\nalways_ff @(posedge clk_i) begin" in write
    assert "sram_we_n <= 1'b0;" in write
    simulation = pages["labs/vivado/simulation/"]["sections"][0]["text"]
    assert simulation == "在 Vivado 中运行行为仿真&查看波形。"


@pytest.mark.parametrize("payload", [None, [], {"config": {}}, {"docs": "x"}, {"docs": [{"location": 1}]}])
def test_build_index_rejects_payloads_without_usable_entries(payload: object) -> None:
    with pytest.raises(ValueError):
        build_index(payload)


# -- update ------------------------------------------------------------------------


def test_update_writes_cache_atomically_with_metadata(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    index = DocsIndex(tmp_path / "cache", cards=KnowledgeBase(tmp_path / "no-cards"))

    result = index.update(transport=_server(DOCS_JSON.read_bytes(), seen=seen))

    assert result.ok and result.changed and not result.not_modified
    assert (result.pages, result.sections) == (9, 19)
    assert result.size_bytes == DOCS_JSON.stat().st_size
    assert "if-none-match" not in seen[0].headers
    assert seen[0].headers["user-agent"].startswith("COD-Agent")
    files = sorted(path.name for path in (tmp_path / "cache").iterdir())
    assert files == ["index.json", "meta.json"]
    meta = json.loads((tmp_path / "cache" / "meta.json").read_text(encoding="utf-8"))
    assert meta["source_url"] == DEFAULT_URL
    assert meta["etag"] == ETAG and meta["last_modified"] == LAST_MODIFIED
    assert (meta["pages"], meta["sections"]) == (9, 19)
    assert len(meta["sha256"]) == 64 and len(meta["index_sha256"]) == 64
    assert meta["fetched_at"] == meta["checked_at"] == result.fetched_at
    assert result.describe().startswith("已更新课程文档索引：9 页、19 节（")
    assert result.describe(chinese=False).startswith("Updated the course docs index: 9 pages, 19 sections (")
    status = index.status()
    assert status.available and not status.stale
    assert (status.pages, status.sections, status.etag) == (9, 19, ETAG)


def test_update_revalidates_with_etag_and_keeps_content(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    index = _index(tmp_path)
    before = (tmp_path / "cache" / "index.json").read_bytes()
    meta_path = tmp_path / "cache" / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["checked_at"] = "2026-11-01T00:00:00+00:00"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert index.is_stale()

    result = index.update(transport=_server(DOCS_JSON.read_bytes(), seen=seen))

    assert result.ok and result.not_modified and not result.changed
    assert result.describe() == "课程文档索引已是最新（9 页）"
    assert result.describe(chinese=False) == "The course docs index is up to date (9 pages)"
    assert seen[-1].headers["if-none-match"] == ETAG
    assert seen[-1].headers["if-modified-since"] == LAST_MODIFIED
    assert (tmp_path / "cache" / "index.json").read_bytes() == before
    refreshed = json.loads(meta_path.read_text(encoding="utf-8"))
    assert refreshed["fetched_at"] == meta["fetched_at"]
    assert refreshed["checked_at"] != meta["checked_at"]
    assert not index.is_stale()


def test_update_same_body_reports_unchanged(tmp_path: Path) -> None:
    index = _index(tmp_path)

    result = index.update(transport=_server(DOCS_JSON.read_bytes(), etag='W/"rotated"'))

    assert result.ok and not result.changed and not result.not_modified


@pytest.mark.parametrize(
    ("error", "expected", "expected_zh"),
    [
        (httpx.ConnectError("[Errno 61] Connection refused"), "cannot connect to the course site", "无法连接课程网站"),
        (httpx.ConnectTimeout("timed out"), "timed out after 5 s", "下载超时（5 秒）"),
        (httpx.ProxyError("refused by http://student:hunter2@127.0.0.1:7890"), "proxy error", "代理出错"),
    ],
)
def test_update_network_errors_return_reason_and_keep_cache(
    tmp_path: Path, error: Exception, expected: str, expected_zh: str
) -> None:
    index = _index(tmp_path)
    before = (tmp_path / "cache" / "index.json").read_bytes()

    result = index.update(timeout=5, transport=_failing(error))

    assert not result.ok and result.reason is not None and result.reason_zh is not None
    assert expected in result.reason and expected_zh in result.reason_zh
    assert "hunter2" not in result.reason and "hunter2" not in result.reason_zh
    assert result.describe().startswith("课程文档索引更新失败：" + expected_zh)
    english = result.describe(chinese=False)
    assert english.startswith("Could not update the course docs index: ") and expected in english
    assert (tmp_path / "cache" / "index.json").read_bytes() == before
    assert index.status().available
    assert index.search("SRAM 时序", sources=("docs",))


def test_update_rejects_http_errors_bad_bodies_and_downgrades(tmp_path: Path) -> None:
    index = DocsIndex(tmp_path / "cache", cards=KnowledgeBase(tmp_path / "no-cards"))

    not_found = index.update(transport=httpx.MockTransport(lambda request: httpx.Response(404)))
    html = index.update(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"<html>login</html>")))
    stray_304 = index.update(transport=httpx.MockTransport(lambda request: httpx.Response(304)))

    def redirect(request: httpx.Request) -> httpx.Response:
        if request.url.scheme == "https":
            return httpx.Response(302, headers={"location": "http://lab.cs.tsinghua.edu.cn/x.json"})
        return httpx.Response(200, content=DOCS_JSON.read_bytes())

    downgraded = index.update(transport=httpx.MockTransport(redirect))

    assert (not_found.ok, not_found.status_code) == (False, 404)
    assert not_found.reason == "HTTP 404 from the course site"
    assert not_found.reason_zh == "课程网站返回 HTTP 404"
    assert not_found.describe() == "课程文档索引更新失败：课程网站返回 HTTP 404"
    assert not html.ok and "not a valid search index" in (html.reason or "")
    assert "不是有效的课程文档搜索索引" in (html.reason_zh or "")
    assert not stray_304.ok and "304" in (stray_304.reason or "") and "304" in (stray_304.reason_zh or "")
    assert not downgraded.ok and "non-HTTPS" in (downgraded.reason or "")
    assert "非 HTTPS" in (downgraded.reason_zh or "")
    assert not (tmp_path / "cache" / "index.json").exists()
    assert not index.status().available


def test_update_caps_the_body_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_index, "MAX_INDEX_BYTES", 100)
    index = DocsIndex(tmp_path / "cache", cards=KnowledgeBase(tmp_path / "no-cards"))
    declared = index.update(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"x" * 101)))
    streamed = index.update(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=iter([b"{" * 60, b"}" * 60])))
    )

    assert not declared.ok and "larger than 100 B" in (declared.reason or "")
    assert "超过 100 B 上限" in (declared.reason_zh or "")
    assert not streamed.ok and "larger than 100 B" in (streamed.reason or "")
    assert not (tmp_path / "cache").exists() or not any((tmp_path / "cache").iterdir())


def test_update_with_progress_prints_and_returns_exit_codes(tmp_path: Path) -> None:
    index = DocsIndex(tmp_path / "cache", cards=KnowledgeBase(tmp_path / "no-cards"))
    lines: list[str] = []

    failed_first = index.update_with_progress(lines.append, transport=_failing(httpx.ConnectError("refused")))
    assert failed_first == 1
    assert "课程文档索引更新失败：无法连接课程网站：refused" in lines
    assert any("内置排障卡片" in line for line in lines)
    assert any("HTTPS_PROXY" in line for line in lines)

    lines.clear()
    assert index.update_with_progress(lines.append, transport=_server(DOCS_JSON.read_bytes())) == 0
    assert any("已更新课程文档索引：9 页、19 节" in line for line in lines)

    lines.clear()
    assert index.update_with_progress(lines.append, transport=_server(DOCS_JSON.read_bytes())) == 0
    assert any("已是最新" in line for line in lines)

    lines.clear()
    assert index.update_with_progress(lines.append, chinese=False, transport=_failing(httpx.ConnectError("x"))) == 1
    assert any(line.startswith("Could not update the course docs index") for line in lines)
    assert any("Keeping the cached copy" in line for line in lines)


# -- the copy in the course-files bundle ------------------------------------------------


def _bundle(directory: Path, *, fetched_at: str = "2026-12-01T00:00:00+00:00", body: bytes | None = None,
            source: bool = True) -> Path:
    """A course-docs/ folder as the release build writes it."""

    fetched = docs_index.fetch_search_index(transport=_server(body if body is not None else DOCS_JSON.read_bytes()))
    record = {**fetched.source_record(), "fetched_at": fetched_at}
    folder = directory / docs_index.BUNDLE_DOCS_DIR
    folder.mkdir(parents=True)
    (folder / docs_index.BUNDLE_INDEX_FILE).write_bytes(fetched.body)
    if source:
        (folder / docs_index.BUNDLE_SOURCE_FILE).write_text(json.dumps(record), encoding="utf-8")
    return folder


def test_fetch_for_the_bundle_records_where_and_when(tmp_path: Path) -> None:
    fetched = docs_index.fetch_search_index(transport=_server(DOCS_JSON.read_bytes()))

    record = fetched.source_record()
    assert fetched.body == DOCS_JSON.read_bytes()
    assert (fetched.pages, fetched.sections) == (9, 19)
    assert record["format"] == docs_index.BUNDLE_FORMAT
    assert record["source_url"] == DEFAULT_URL
    assert record["etag"] == ETAG and record["last_modified"] == LAST_MODIFIED
    assert record["sha256"] == docs_index.hashlib.sha256(fetched.body).hexdigest()
    assert "仅供本课程内部学习使用" in record["notice"] == docs_index.DOCS_NOTICE_ZH
    with pytest.raises(RuntimeError, match="HTTP 404"):
        docs_index.fetch_search_index(transport=httpx.MockTransport(lambda request: httpx.Response(404)))
    with pytest.raises(RuntimeError, match="not a valid search index"):
        docs_index.fetch_search_index(transport=_server(b'{"docs": []}'))


def test_import_fills_an_empty_cache_with_the_bundle_download_time(tmp_path: Path) -> None:
    folder = _bundle(tmp_path / "bundle")
    index = DocsIndex(tmp_path / "cache", cards=KnowledgeBase(tmp_path / "no-cards"))

    result = index.import_bundle(folder)

    assert result.ok and result.changed and (result.pages, result.sections) == (9, 19)
    status = index.status()
    assert status.available and status.fetched_at == "2026-12-01T00:00:00+00:00"
    assert status.source_url == DEFAULT_URL and status.etag == ETAG
    assert index.search("SRAM")[0].ref.startswith("labs/lab3/sram/")
    # The bundled ETag lets a later update revalidate instead of downloading again.
    seen: list[httpx.Request] = []
    refreshed = index.update(transport=_server(DOCS_JSON.read_bytes(), seen=seen))
    assert refreshed.ok and refreshed.not_modified
    assert seen[0].headers["if-none-match"] == ETAG
    assert index.status().fetched_at == "2026-12-01T00:00:00+00:00"


def test_import_keeps_a_newer_cache_and_replaces_an_older_one(tmp_path: Path) -> None:
    index = _index(tmp_path)  # downloaded now
    downloaded = index.status().fetched_at
    old = _bundle(tmp_path / "old", body=DOCS_JSON.read_bytes().replace(b"SRAM", b"SRAM2"))

    kept = index.import_bundle(old)

    assert kept.ok and kept.not_modified and not kept.changed
    assert index.status().fetched_at == downloaded
    newer = _bundle(tmp_path / "newer", fetched_at="2999-01-01T00:00:00+00:00",
                    body=DOCS_JSON.read_bytes().replace(b"SRAM", b"SRAM3"))
    replaced = index.import_bundle(newer)
    assert replaced.ok and replaced.changed
    assert index.status().fetched_at == "2999-01-01T00:00:00+00:00"
    # The same content is never imported twice.
    assert index.import_bundle(newer).not_modified


def test_import_refuses_damaged_or_missing_files_and_keeps_the_cache(tmp_path: Path) -> None:
    index = _index(tmp_path)
    before = index.index_path.read_bytes()
    damaged = _bundle(tmp_path / "damaged", fetched_at="2999-01-01T00:00:00+00:00")
    (damaged / docs_index.BUNDLE_INDEX_FILE).write_bytes(b"{}")
    invalid = _bundle(tmp_path / "invalid", fetched_at="2999-01-01T00:00:00+00:00", source=False)
    (invalid / docs_index.BUNDLE_INDEX_FILE).write_bytes(b"<html>proxy login</html>")
    # Without source.json the file time counts; make it newer than the cache so the file is read.
    docs_index.os.utime(invalid / docs_index.BUNDLE_INDEX_FILE, (4_102_444_800, 4_102_444_800))  # 2100

    results = {
        "damaged": index.import_bundle(damaged),
        "missing": index.import_bundle(tmp_path / "nowhere"),
        "invalid": index.import_bundle(invalid),
    }

    assert not any(result.ok for result in results.values())
    assert "损坏" in (results["damaged"].reason_zh or "")
    assert "无法读取" in (results["missing"].reason_zh or "")
    assert "不是有效的" in (results["invalid"].reason_zh or "")
    assert index.index_path.read_bytes() == before


def test_import_without_source_record_uses_the_file_time(tmp_path: Path) -> None:
    folder = _bundle(tmp_path / "bundle", source=False)
    file = folder / docs_index.BUNDLE_INDEX_FILE
    docs_index.os.utime(file, (1_764_547_200, 1_764_547_200))  # 2025-12-01T00:00:00Z
    index = DocsIndex(tmp_path / "cache", cards=KnowledgeBase(tmp_path / "no-cards"))

    assert index.import_bundle(file).ok

    status = index.status()
    assert status.fetched_at == "2025-12-01T00:00:00+00:00" and status.etag is None
    assert status.stale and status.source_url == DEFAULT_URL


def test_import_with_progress_prints_the_notice_and_exit_codes(tmp_path: Path) -> None:
    folder = _bundle(tmp_path / "bundle")
    index = DocsIndex(tmp_path / "cache", cards=KnowledgeBase(tmp_path / "no-cards"))
    lines: list[str] = []

    assert index.import_with_progress(folder, lines.append) == 0
    assert any("已导入课程文档索引：9 页、19 节（2026-12-01 从课程网站获取）" in line for line in lines)
    assert docs_index.DOCS_NOTICE_ZH in lines
    lines.clear()
    assert index.import_with_progress(folder, lines.append) == 0
    assert any("保留不变" in line for line in lines)
    lines.clear()
    assert index.import_with_progress(tmp_path / "nowhere", lines.append, chinese=False) == 1
    assert any(line.startswith("Could not import the course docs index") for line in lines)


def test_docs_import_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from cod_agent.cli import main

    folder = _bundle(tmp_path / "bundle")

    assert main(["docs", "import"]) == 2
    assert "用法：cod-agent docs import" in capsys.readouterr().err
    assert main(["docs", "status", str(folder)]) == 2
    assert main(["docs", "import", str(folder)]) == 0
    out = capsys.readouterr().out
    assert "已导入课程文档索引：9 页、19 节" in out and docs_index.DOCS_NOTICE_ZH in out
    assert main(["docs", "status"]) == 0
    assert "已缓存 9 页、19 节（2026-12-01 从课程网站获取）" in capsys.readouterr().out
    assert main(["docs", "import", str(tmp_path / "nowhere")]) == 1


# -- status --------------------------------------------------------------------------


def test_status_without_cache_points_to_the_update_command(tmp_path: Path) -> None:
    index = DocsIndex(tmp_path / "missing", cards=KnowledgeBase(tmp_path / "no-cards"))

    status = index.status()

    assert not status.available and status.stale and status.error is None
    assert index.is_stale()
    assert "cod-agent docs update" in status.describe(chinese=True)
    assert "cod-agent docs update" in status.describe(chinese=False)
    assert not (tmp_path / "missing").exists()


def test_status_marks_old_downloads_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    index = _index(tmp_path)
    fetched = docs_index._parse_iso(index.status().fetched_at)
    assert fetched is not None
    monkeypatch.setattr(docs_index, "_utc_now", lambda: fetched + timedelta(days=10))

    status = index.status()

    assert status.available and status.stale and status.age_days == 10.0
    assert not index.is_stale(days=30)
    assert "建议运行 cod-agent docs update" in status.describe(chinese=True)


def test_corrupt_cache_is_reported_and_search_falls_back_to_cards(tmp_path: Path) -> None:
    index = _index(tmp_path)
    (tmp_path / "cache" / "index.json").write_text("{not json", encoding="utf-8")

    status = index.status()
    hits = index.search("ACK 卡住")

    assert not status.available and status.error is not None
    assert "cod-agent docs update" in status.describe()
    assert hits and {hit.source for hit in hits} == {"card"}
    assert index.read("labs/lab3/sram/") is None


# -- search --------------------------------------------------------------------------


def test_search_ranks_title_matches_with_citations(tmp_path: Path) -> None:
    index = _index(tmp_path)

    hits = index.search("SRAM 时序", sources=("docs",))

    assert hits[0].ref == "labs/lab3/sram/#sram_2"
    assert hits[0].title == "SRAM 的时序" and hits[0].page_title == "SRAM"
    assert hits[0].url == DEFAULT_SITE_URL + "labs/lab3/sram/#sram_2"
    assert hits[0].lab == "lab3"
    assert sum(hit.ref.startswith("labs/lab3/sram/") for hit in hits) <= 2  # per-page cap
    assert all(len(hit.snippet) <= SNIPPET_CHARS + 2 for hit in hits)


def test_search_cards_rank_before_comparable_docs(tmp_path: Path) -> None:
    index = _index(tmp_path)

    hits = index.search("wishbone ACK 卡住")

    assert hits[0].source == "card" and hits[0].ref == "wb-no-ack"
    assert hits[0].url is None and hits[0].verified is True
    assert any(hit.source == "docs" and hit.ref == "labs/lab3/wishbone/#ack" for hit in hits)


def test_search_matches_address_spellings(tmp_path: Path) -> None:
    index = _index(tmp_path)

    for query in ("0x10000005", "0x1000_0005", "32'h10000005", "10000005", "状态寄存器"):
        refs = [hit.ref for hit in index.search(query)]
        assert "labs/lab4/uart_controller/#_2" in refs, query
    card = next(hit for hit in index.search("0x10000005") if hit.source == "card")
    assert card.ref == "uart-status-sel" and card.verified is False


def test_search_lab_filter_keeps_lab_pages_and_general_cards(tmp_path: Path) -> None:
    index = _index(tmp_path)

    lab4 = index.search("ACK Wishbone 串口", lab="lab4", limit=10)
    lab5 = index.search("路径 中文", lab="lab5")
    faq_all = index.search("Iteration limit")
    faq_lab3 = index.search("Iteration limit", lab="Lab 3")

    assert lab4 and all(
        hit.source == "card" or hit.ref.startswith(("labs/lab4/", "labs/ex3/qrc/")) for hit in lab4
    )
    assert {hit.ref for hit in lab4 if hit.source == "card"} <= {"lab4", "wb-no-ack", "uart-status-sel", "path-non-ascii"}
    assert [hit.ref for hit in lab5] == ["path-non-ascii"]
    assert faq_all[0].ref == "faq2025/"
    assert all(not hit.ref.startswith("faq") for hit in faq_lab3)
    with pytest.raises(ValueError):
        index.search("x", lab="lab9")


def test_search_without_terms_or_matches_is_empty(tmp_path: Path) -> None:
    index = _index(tmp_path)

    assert index.search("？！") == []
    assert index.search("nonexistentterm") == []
    assert len(index.search("的", limit=50)) <= docs_index.MAX_LIMIT


def test_page_outline_lists_lab_pages_then_shared_pages(tmp_path: Path) -> None:
    index = _index(tmp_path)

    assert [ref for ref, _, _ in index.page_outline("Lab 3")] == [
        "labs/lab3/sram/", "labs/lab3/wishbone/", "labs/ex3/qrc/",
    ]
    assert [ref for ref, _, _ in index.page_outline("ex0")] == ["labs/vivado/simulation/", "labs/ex3/qrc/"]
    assert index.page_outline("lab4")[0] == (
        "labs/lab4/uart_controller/", "Wishbone 串口控制器", DEFAULT_SITE_URL + "labs/lab4/uart_controller/",
    )
    assert index.page_outline("lab1") == [] and index.page_outline("lab9") == []
    assert DocsIndex(tmp_path / "empty", cards=KnowledgeBase(CARDS_DIR)).page_outline("lab3") == []


# -- read ------------------------------------------------------------------------------


def test_read_section_continues_through_the_page_and_paginates(tmp_path: Path) -> None:
    index = _index(tmp_path)

    section = index.read("labs/lab3/sram/#sram_2", max_chars=6000)

    assert section is not None and section.source == "docs"
    assert section.title == "SRAM 的时序" and section.page_title == "SRAM"
    assert section.url == DEFAULT_SITE_URL + "labs/lab3/sram/#sram_2"
    assert section.text.startswith("## SRAM 的时序\n")
    assert "## 读时序" in section.text and "## 写时序" in section.text
    assert "SRAM 的信号" not in section.text  # earlier sections are skipped
    assert section.next_offset is None and not section.truncated
    assert section.outline[0] == ("labs/lab3/sram/", "SRAM")
    assert section.labs == ("lab3",)

    pieces, offset = [], 0
    while True:
        window = index.read("labs/lab3/sram/#sram_2", max_chars=80, offset=offset)
        assert window is not None and len(window.text) <= 80
        pieces.append(window.text)
        if window.next_offset is None:
            break
        offset = window.next_offset
    assert "".join(pieces) == section.text
    assert index.read("labs/lab3/sram/#sram_2", offset=10_000).text == ""


@pytest.mark.parametrize(
    "ref",
    [
        "labs/lab3/sram/",
        "labs/lab3/sram",
        "/labs/lab3/sram/",
        "labs/lab3/sram.md",
        "docs/labs/lab3/sram.md",
        "docs:labs/lab3/sram/",
        "LABS/LAB3/SRAM/",
        "https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/sram/",
        "https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/sram/index.html",
        "https://LAB.CS.TSINGHUA.EDU.CN/cod-lab-docs/labs/lab3/sram/?from=search",
        "labs\\lab3\\sram\\",
    ],
)
def test_read_normalizes_page_refs(tmp_path: Path, ref: str) -> None:
    page = _index(tmp_path).read(ref)

    assert page is not None
    assert (page.ref, page.title) == ("labs/lab3/sram/", "SRAM")
    assert page.text.startswith("# SRAM\n")


def test_read_accepts_citation_urls_with_anchors(tmp_path: Path) -> None:
    index = _index(tmp_path)

    section = index.read(DEFAULT_SITE_URL + "labs/lab3/sram/#sram_2")
    home = index.read("https://lab.cs.tsinghua.edu.cn/cod-lab-docs")

    assert section is not None and section.ref == "labs/lab3/sram/#sram_2"
    assert section.url == DEFAULT_SITE_URL + "labs/lab3/sram/#sram_2"
    assert home is not None and home.ref == ""


def test_read_home_page_and_missing_anchor(tmp_path: Path) -> None:
    index = _index(tmp_path)

    home = index.read("index")
    anchor = index.read("#_1")
    fallback = index.read("labs/lab3/sram/#missing")

    assert home is not None and home.ref == "" and home.url == DEFAULT_SITE_URL
    assert anchor is not None and anchor.title == "课程资源"
    assert fallback is not None and fallback.ref == "labs/lab3/sram/"
    assert fallback.note is not None and "#missing" in fallback.note


def test_read_never_resolves_host_paths(tmp_path: Path) -> None:
    index = _index(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret", encoding="utf-8")

    for ref in (
        str(secret),
        secret.as_uri(),
        "../../etc/passwd",
        "labs/../../secret.txt",
        "/etc/passwd",
        "http://example.com/labs/lab3/sram/",
        "https://example.com/cod-lab-docs/labs/lab3/sram/",
        "ftp://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/sram/",
        "C:\\Users\\student\\labs\\lab3\\sram.md",
        "card:../secret",
        "labs/lab9/missing/",
    ):
        assert index.read(ref) is None, ref


def test_read_cards_by_id(tmp_path: Path) -> None:
    index = _index(tmp_path)

    card = index.read("wb-no-ack")
    prefixed = index.read("card:WB-NO-ACK")
    guide = index.read("lab4")

    assert card is not None and card.source == "card" and card.url is None
    assert card.text.startswith("# Wishbone 请求一直等不到 ACK（测试卡片）\n")
    assert card.labs == ("lab3", "lab4") and card.verified is True
    assert prefixed is not None and prefixed.ref == "wb-no-ack"
    assert guide is not None and guide.related == (("wb-no-ack", "Wishbone 请求一直等不到 ACK（测试卡片）"),)
    assert index.read("card:missing") is None


# -- knowledge cards ---------------------------------------------------------------------


def test_knowledge_cards_follow_index_order_and_fill_metadata() -> None:
    cards = KnowledgeBase(CARDS_DIR)

    assert [card.id for card in cards.cards] == ["lab4", "uart-status-sel", "path-non-ascii", "lab3", "wb-no-ack"]
    assert cards.errors == []
    uart = cards.get("uart-status-sel")
    assert uart is not None and uart.kind == "symptom" and uart.labs == ("lab4",)
    assert uart.keywords == ("0x10000005", "SEL", "4'b0010", "状态寄存器")
    assert uart.verified is False
    general = cards.get("path-non-ascii")
    assert general is not None and general.general and general.verified is True
    lab4 = cards.lab_card("lab4")
    assert lab4 is not None and lab4.kind == "lab" and lab4.related == ("wb-no-ack",)
    assert [card.id for card in cards.related_cards("lab4", lab4)] == ["wb-no-ack", "uart-status-sel", "path-non-ascii"]
    lab3 = cards.lab_card("lab3")
    assert lab3 is not None
    assert [card.id for card in cards.related_cards("lab3", lab3)] == ["wb-no-ack", "path-non-ascii"]
    assert cards.lab_card("lab6") is None


def test_related_cards_list_lab_specific_cards_first(tmp_path: Path) -> None:
    (tmp_path / "symptoms").mkdir()
    for card_id, labs in (
        ("generic", "[lab2, lab3, lab4, lab5]"),
        ("everywhere", "[all]"),
        ("only-lab3", "[lab3]"),
        ("lab3-lab4", "[lab3, lab4]"),
        ("lab5-only", "[lab5]"),
    ):
        (tmp_path / "symptoms" / f"{card_id}.md").write_text(
            f"---\nid: {card_id}\ntitle: {card_id}\nlabs: {labs}\n---\n正文\n", encoding="utf-8"
        )

    cards = KnowledgeBase(tmp_path)

    assert [card.id for card in cards.related_cards("lab3")] == ["only-lab3", "lab3-lab4", "generic", "everywhere"]
    assert [card.id for card in cards.related_cards("lab1")] == ["everywhere"]


def test_knowledge_cards_tolerate_windows_files_and_report_bad_cards(tmp_path: Path) -> None:
    (tmp_path / "symptoms").mkdir()
    (tmp_path / "labs").mkdir()
    (tmp_path / "README.md").write_text("# not a card\n", encoding="utf-8")
    (tmp_path / "labs" / "lab3.md").write_bytes(
        "\ufeff---\r\nid: lab3\r\ntitle: 实验 3\r\nlabs: lab3, lab4\r\nverified: yes\r\nkeywords: [0x10]\r\n---\r\n正文\r\n".encode()
    )
    (tmp_path / "symptoms" / "colon.md").write_text(
        "---\nid: colon\ntitle: 报错: 找不到文件\nlabs: [lab2]\n---\n内容\n", encoding="utf-8"
    )
    (tmp_path / "symptoms" / "no-front-matter.md").write_text("# 没有元数据\n", encoding="utf-8")
    (tmp_path / "symptoms" / "dup.md").write_text("---\nid: colon\ntitle: 重复\n---\nx\n", encoding="utf-8")
    (tmp_path / "symptoms" / "bad-id.md").write_text("---\nid: a/b\ntitle: 坏 id\n---\nx\n", encoding="utf-8")
    (tmp_path / "index.json").write_text("{broken", encoding="utf-8")

    cards = KnowledgeBase(tmp_path)

    assert [card.id for card in cards.cards] == ["lab3", "colon"]
    lab3 = cards.get("lab3")
    assert lab3 is not None
    assert (lab3.title, lab3.labs, lab3.verified, lab3.keywords, lab3.body) == (
        "实验 3", ("lab3", "lab4"), True, ("0x10",), "正文"
    )
    colon = cards.get("colon")
    assert colon is not None and colon.title == "报错: 找不到文件" and colon.labs == ("lab2",)
    errors = "\n".join(cards.errors)
    assert "no-front-matter.md" in errors and "dup.md" in errors and "bad-id.md" in errors
    assert "index.json" in errors and "README" not in errors


def test_packaged_knowledge_cards_load_cleanly() -> None:
    cards = KnowledgeBase()

    ids = [card.id for card in cards.cards]
    assert cards.errors == []
    assert len(ids) == len(set(ids))
    assert all(card.title for card in cards.cards)
