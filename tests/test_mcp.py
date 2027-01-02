"""The MCP tools, called in-process (full text search only: no vector packages needed)."""

import asyncio
import json

import pytest

pytest.importorskip("mcp")

from abw_memory import mcp_server  # noqa: E402
from abw_memory.store import Store  # noqa: E402


def call(_tool, **args):
    res = asyncio.run(mcp_server.server.call_tool(_tool, args))
    return res.structured_content if res.structured_content is not None else json.loads(res.content[0].text)


@pytest.fixture
def root(tmp_path, monkeypatch):
    Store(tmp_path / "m").init()
    monkeypatch.setenv("AMEM_ROOT", str(tmp_path / "m"))
    monkeypatch.setattr(mcp_server, "_models", {"loaded": True, "embedder": None, "reranker": None})
    return tmp_path / "m"


def test_mcp_reads_and_is_read_only(root):
    from abw_memory.ops import Memory
    m = Memory(str(root)).open()
    m.entity_add("person", "佐藤さん", id="person/sato", description="ひだまりの人")
    rid = m.add(type="decision", summary="佐藤さんと MVP の範囲を決めた", body="理由: 期限を決めない",
                mentions=["佐藤さん"], origin="user_stated", scope="abw/x", topics=["決定"])["id"]
    long_id = m.add(type="fact", summary="長い記録", body="あ" * 400, mentions=["佐藤さん"], scope="abw/x")["id"]
    for i in range(3):
        m.add(type="event", summary=f"佐藤さんと話した {i}", mentions=["佐藤さん"], scope="abw/x",
              occurred_at=f"2026-11-0{i + 1}")
    names = [t.name for t in asyncio.run(mcp_server.server.list_tools())]
    assert "memory_add" not in names and "memory_timeline" in names  # read-only unless AMEM_MCP_WRITE=1
    assert call("memory_resolve", name="佐藤さん")["resolved"] == "person/sato"
    page = call("memory_timeline", entity="person/sato", limit=2)
    assert page["total"] == 5 and page["truncated"] and page["next_offset"] == 2
    assert [r["date"] for r in page["results"]] == ["2026-11-01", "2026-11-02"]  # the oldest, not the newest
    rest = call("memory_timeline", entity="person/sato", limit=10, offset=2)
    assert rest["truncated"] is False and len(rest["results"]) == 3
    got = {r["id"]: r for r in rest["results"]}
    assert got[rid]["text"].startswith("理由") and got[rid]["context"] == "x › 決定"
    assert got[long_id]["long"] is True and got[rid]["origin"] == "user_stated" and "recorded_at" not in got[rid]
    assert call("memory_timeline", entity="person/sato", type="decision")["total"] == 1
    shown = call("memory_show", ids=[long_id, "nosuch"])["results"]
    assert shown[0]["record"]["body"].strip() == "あ" * 400 and shown[1]["error"]
    pin = {"repo": "github.com/acme/env", "commit": "a" * 40, "path": "log.md", "line": 3}
    pinned = m.add(type="fact", summary="元の場所が分かる記録", scope="abw/pinned", source="w/log.md#L3", pin=pin)["id"]
    assert call("memory_show", ids=[pinned])["results"][0]["record"]["pin"] == pin
    assert call("memory_recent", scope="abw/pinned", full=True)["results"][0]["pin"] == pin
    assert "pin" not in call("memory_recent", scope="abw/pinned")["results"][0]  # lists stay small
    assert call("memory_explain", record="nosuch")["error"] == "unknown_record"  # errors come back as data
