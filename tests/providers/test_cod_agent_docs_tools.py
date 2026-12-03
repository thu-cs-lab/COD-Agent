"""COD-Agent course docs tools called through the Agent libOS tool broker (offline)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_libos import Runtime
from agent_libos.config import DEFAULT_CONFIG
from agent_libos.substrate import LocalResourceProviderSubstrate
from agent_libos.tools.base import BaseAgentTool

from cod_agent.docs_index import DEFAULT_SITE_URL, DocsIndex, KnowledgeBase
from cod_agent.paths import docs_cache_dir
from cod_agent.tools import docs as docs_tools
from cod_agent.tools.docs import TOOLS

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "cod_agent"
DOCS_BODY = (FIXTURES / "docs" / "search_index.json").read_bytes()
TOOL_NAMES = ["course_docs_search", "course_docs_read", "lab_guide"]
UPDATE_HINT = "cod-agent docs update"
_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


@pytest.fixture(autouse=True)
def _isolated_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COD_AGENT_HOME", str(tmp_path / "cod-home"))
    monkeypatch.setattr(docs_tools, "_shared", {})


def _serve_fixture() -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(200, content=DOCS_BODY, headers={"etag": '"t1"'}))


@pytest.fixture
def fixture_index(tmp_path: Path) -> DocsIndex:
    index = DocsIndex(tmp_path / "docs-cache", cards=KnowledgeBase(FIXTURES / "knowledge"))
    result = index.update(transport=_serve_fixture())
    assert result.ok, result.reason
    return index


@contextmanager
def _session(workspace: Path, tools: list[BaseAgentTool[Any]]) -> Iterator[tuple[Runtime, str]]:
    """A process that holds only Human output authority and the three docs tools."""

    workspace.mkdir(exist_ok=True)
    runtime = Runtime.open("local", substrate=LocalResourceProviderSubstrate(workspace))
    try:
        handles = [runtime.tools.register_tool(tool, registered_by="cod-agent.host", ephemeral=True) for tool in tools]
        pid = runtime.process.spawn(
            image="base-agent:v0",
            goal="look up the course docs",
            authority_manifest={
                "authorized_capabilities": [
                    {"resource": DEFAULT_CONFIG.runtime.default_human_resource, "rights": ["write"]},
                ],
                "approval_policy": {"requestable_capabilities": []},
            },
        )
        runtime.tools.configure_process_tools(pid, handles, assigned_by="test")
        yield runtime, pid
    finally:
        runtime.close()


def _call(runtime: Runtime, pid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    result = runtime.tools.call(pid, name, args)
    assert result.ok, result.error
    return result.payload


def test_docs_tools_declare_read_only_offline_policies() -> None:
    tools = [tool_type() for tool_type in TOOLS]

    assert [tool.name for tool in tools] == TOOL_NAMES
    for tool in tools:
        assert tool.policy.side_effects is False and tool.policy.idempotent is True
        assert tool.policy.timeout_s is not None and tool.policy.timeout_s <= 10
        assert tool.args_schema.model_config.get("extra") == "forbid"
        assert "cod-agent" in tool.tags
    assert not hasattr(docs_tools, "shell_grants")


def test_docs_tools_answer_through_the_broker_without_workspace_authority(
    tmp_path: Path, fixture_index: DocsIndex
) -> None:
    with _session(tmp_path / "lab", [tool_type(fixture_index) for tool_type in TOOLS]) as (runtime, pid):
        assert not any(cap.resource.startswith("filesystem:") for cap in runtime.capability.capabilities_for(pid))
        assert not any(runtime.tools.has_side_effects(name) for name in TOOL_NAMES)
        audit_before = len(runtime.audit.trace())

        search = _call(runtime, pid, "course_docs_search", {"query": "wishbone ACK 卡住", "lab": "Lab 3"})
        docs_ref = next(hit["ref"] for hit in search["hits"] if hit["source"] == "docs")
        first = _call(runtime, pid, "course_docs_read", {"ref": "labs/lab3/sram/#sram_2", "max_chars": 200})
        second = _call(
            runtime, pid, "course_docs_read",
            {"ref": "labs/lab3/sram/#sram_2", "max_chars": 200, "offset": first["next_offset"]},
        )
        card = _call(runtime, pid, "course_docs_read", {"ref": "uart-status-sel"})
        guide = _call(runtime, pid, "lab_guide", {"lab": "实验4"})

        new_records = runtime.audit.trace()[audit_before:]

    hit = search["hits"][0]
    assert (hit["source"], hit["ref"], hit["url"], hit["verified"]) == ("card", "wb-no-ack", None, True)
    assert docs_ref.startswith("labs/lab3/")
    assert all(item["source"] == "card" or item["url"].startswith(DEFAULT_SITE_URL + "labs/lab3/")
               for item in search["hits"])
    assert search["index"] == {
        "docs_available": True, "docs_fetched_at": search["index"]["docs_fetched_at"], "docs_pages": 9,
        "docs_stale": False, "cards": 5, "note": None,
    }

    assert first["found"] and first["source"] == "docs"
    assert (first["title"], first["page"]) == ("SRAM 的时序", "SRAM")
    assert first["url"] == DEFAULT_SITE_URL + "labs/lab3/sram/#sram_2"
    assert len(first["text"]) <= 200 and first["next_offset"] is not None
    assert f"offset={first['next_offset']}" in first["note"]
    assert {"ref": "labs/lab3/sram/", "title": "SRAM"} in first["outline"]
    assert second["offset"] == first["next_offset"] and second["text"]
    assert second["total_chars"] == first["total_chars"]

    assert (card["found"], card["source"], card["url"], card["verified"]) == (True, "card", None, False)
    assert "0x10000005" in card["text"] and "unverified" in card["note"]

    assert guide["lab"] == "lab4" and guide["found"]
    assert guide["card"]["id"] == "lab4" and guide["card"]["text"].startswith("# ")
    assert [(item["id"], item["verified"]) for item in guide["symptoms"]] == [
        ("wb-no-ack", True), ("uart-status-sel", False), ("path-non-ascii", True),
    ]
    refs = [page["ref"] for page in guide["doc_pages"]]
    assert refs == ["labs/lab4/uart_controller/", "labs/ex3/qrc/"]
    assert all(page["url"] == DEFAULT_SITE_URL + page["ref"] for page in guide["doc_pages"])

    # Only broker bookkeeping: no filesystem, shell, network or other primitive effects.
    assert not [record.action for record in new_records if record.action.startswith("primitive.")]
    calls = [record for record in new_records if record.action == "tool.call"]
    assert [record.decision["tool"] for record in calls] == [
        "course_docs_search", "course_docs_read", "course_docs_read", "course_docs_read", "lab_guide",
    ]
    assert all(record.decision["ok"] is True and record.decision["policy_decision"] == "allow" for record in calls)


def test_docs_tools_reject_invalid_arguments(tmp_path: Path, fixture_index: DocsIndex) -> None:
    invalid = [
        ("course_docs_search", {"query": ""}, "query"),
        ("course_docs_search", {"query": "x" * 201}, "query"),
        ("course_docs_search", {"query": "sram", "lab": "lab9"}, "lab"),
        ("course_docs_search", {"query": "sram", "limit": 11}, "limit"),
        ("course_docs_search", {"query": "sram", "path": "/etc"}, "path"),
        ("course_docs_read", {"ref": ""}, "ref"),
        ("course_docs_read", {"ref": "labs/lab3/sram/", "max_chars": 20_000}, "max_chars"),
        ("course_docs_read", {"ref": "labs/lab3/sram/", "offset": -1}, "offset"),
        ("lab_guide", {"lab": "lab7"}, "lab"),
        ("lab_guide", {}, "lab"),
    ]
    with _session(tmp_path / "lab", [tool_type(fixture_index) for tool_type in TOOLS]) as (runtime, pid):
        for name, args, field in invalid:
            result = runtime.tools.call(pid, name, args)
            assert not result.ok, (name, args)
            error = result.payload["error"]
            assert error["code"] == "validation_error", (name, args, error)
            assert [item["loc"] for item in error["errors"]] == [[field]], (name, args, error)


def test_docs_read_never_opens_workspace_or_host_files(tmp_path: Path, fixture_index: DocsIndex) -> None:
    workspace = tmp_path / "lab"
    workspace.mkdir()
    (workspace / "alu.sv").write_text("module secret_alu; endmodule\n", encoding="utf-8")
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET\n", encoding="utf-8")
    refs = [
        "alu.sv",
        str(workspace / "alu.sv"),
        str(secret),
        secret.as_uri(),
        "../secret.txt",
        "labs/../../secret.txt",
        "card:../secret",
        "https://example.com/cod-lab-docs/labs/lab3/sram/",
    ]

    with _session(workspace, [tool_type(fixture_index) for tool_type in TOOLS]) as (runtime, pid):
        payloads = [_call(runtime, pid, "course_docs_read", {"ref": ref}) for ref in refs]

    for ref, payload in zip(refs, payloads, strict=True):
        assert payload["found"] is False, ref
        assert payload["text"] == "" and "course_docs_search" in payload["note"]
        dumped = json.dumps(payload, ensure_ascii=False)
        assert "TOPSECRET" not in dumped and "secret_alu" not in dumped


def test_default_tools_without_docs_cache_point_to_the_update_command(tmp_path: Path) -> None:
    with _session(tmp_path / "lab", [tool_type() for tool_type in TOOLS]) as (runtime, pid):
        search = _call(runtime, pid, "course_docs_search", {"query": "SRAM 时序"})
        read = _call(runtime, pid, "course_docs_read", {"ref": "labs/lab3/sram/"})
        guide = _call(runtime, pid, "lab_guide", {"lab": "lab3"})

    assert all(hit["source"] == "card" for hit in search["hits"])
    assert search["index"]["docs_available"] is False
    assert UPDATE_HINT in search["index"]["note"]
    assert read["found"] is False and UPDATE_HINT in read["note"]
    assert guide["doc_pages"] == [] and guide["index"]["docs_available"] is False
    assert UPDATE_HINT in guide["index"]["note"]
    assert not docs_cache_dir().exists()  # the tools never create the Host cache


def test_default_tools_see_a_cache_updated_by_the_host_later(tmp_path: Path) -> None:
    # The default tools search the packaged cards, whose content changes as
    # cards are added; the assertions below depend only on the docs cache.
    with _session(tmp_path / "lab", [tool_type() for tool_type in TOOLS]) as (runtime, pid):
        before = _call(runtime, pid, "course_docs_read", {"ref": "labs/lab3/sram/#sram_2"})
        # `cod-agent docs update` runs in another process with its own DocsIndex.
        result = DocsIndex(docs_cache_dir()).update(transport=_serve_fixture())
        assert result.ok, result.reason
        after = _call(runtime, pid, "course_docs_read", {"ref": "labs/lab3/sram/#sram_2"})
        search = _call(runtime, pid, "course_docs_search", {"query": "SRAM 时序", "lab": "lab3", "limit": 10})
        guide = _call(runtime, pid, "lab_guide", {"lab": "lab3"})

    assert before["found"] is False and UPDATE_HINT in before["note"]
    assert after["found"] is True and after["title"] == "SRAM 的时序"
    assert search["index"]["docs_available"] is True and search["index"]["docs_pages"] == 9
    assert any(hit["source"] == "docs" and hit["ref"].startswith("labs/lab3/") for hit in search["hits"])
    assert [page["ref"] for page in guide["doc_pages"]][:2] == ["labs/lab3/sram/", "labs/lab3/wishbone/"]


def test_search_without_hits_suggests_dropping_the_lab_filter(tmp_path: Path, fixture_index: DocsIndex) -> None:
    with _session(tmp_path / "lab", [tool_type(fixture_index) for tool_type in TOOLS]) as (runtime, pid):
        filtered = _call(runtime, pid, "course_docs_search", {"query": "Iteration limit", "lab": "lab1"})
        unfiltered = _call(runtime, pid, "course_docs_search", {"query": "Iteration limit"})

    assert filtered["hits"] == []
    assert "without the lab filter" in filtered["index"]["note"]
    assert unfiltered["hits"][0]["ref"] == "faq2025/"
    assert unfiltered["index"]["note"] is None


def test_lab_guide_truncates_long_cards_and_read_continues(tmp_path: Path) -> None:
    knowledge = tmp_path / "knowledge"
    (knowledge / "labs").mkdir(parents=True)
    body = "\n".join(f"- 检查第 {number} 项：信号 sig_{number} 的复位值。" for number in range(600))
    (knowledge / "labs" / "lab5.md").write_text(
        f"---\nid: lab5\ntitle: 实验 5 排障\nlabs: [lab5]\n---\n{body}\n", encoding="utf-8"
    )
    index = DocsIndex(tmp_path / "no-docs", cards=KnowledgeBase(knowledge))

    with _session(tmp_path / "lab", [tool_type(index) for tool_type in TOOLS]) as (runtime, pid):
        guide = _call(runtime, pid, "lab_guide", {"lab": "lab5"})
        rest = _call(runtime, pid, "course_docs_read", {"ref": "lab5", "offset": 8000, "max_chars": 12_000})

    assert guide["card"]["truncated"] is True and len(guide["card"]["text"]) == 8000
    assert "offset=8000" in guide["note"]
    assert rest["found"] and rest["next_offset"] is None
    assert guide["card"]["text"] + rest["text"] == f"# 实验 5 排障\n\n{body}"
    assert guide["doc_pages"] == [] and UPDATE_HINT in guide["index"]["note"]
