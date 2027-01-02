"""MCP server: the memory as tools for an agent (stdio).

  AMEM_ROOT=<memory dir> amem-mcp            (needs the 'mcp' extra; the 'vector' extra for meaning search)

Read-only by default. AMEM_MCP_WRITE=1 adds memory_add (for users that write to the memory directly; in abw
the memory is filled by importing the works' own records, so agents do not write to it).

The models for search are loaded once and kept, so a search takes about a second after the first.
Every call opens the memory again, so records, ledger and journal changes made by others are picked up.
Results are kept small: fields that are the same for nearly every record are left out, and a long record
comes as its summary with `long: true` (memory_show gives the whole text).
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import MCPServer

from .ops import Memory
from .store import MemoryError_

INSTRUCTIONS = """\
過去の作業の長期記憶（作業をまたいだ記録）。記録は決定・事実・つまずき・出来事で、台帳のエンティティ
（人、組織、プロジェクト、システム、場所、もの、概念）に結び付いている。

- 持っているのは経緯で、今の状態ではない。今の状態は各作業の status.md を見る。記録は書いた当時の事実で、
  あとの記録が前の記録を変えていることがある。日付（occurred_at）を比べて、今も有効かを自分で判断する。
- 名前は先に memory_resolve で ID にする（「佐藤さん」「本社」「acmebooks」）。tier C/D は候補が出るので、
  文脈で選ぶか、決めずに進める。
- 漏れなく集めるとき（ある API の注意点すべて、ある人との決定すべて）は memory_timeline を使う。
  件数が多いときは total と truncated を見て、type・since・until で絞るか offset で続きを取る。
  質問文の検索（memory_search）は並べ替えなので、短い事実を上位に出さないことがある。
- memory_search の match が none なら「メモリに記録はない」と答える。weak なら fts_hits（質問の語を
  すべて含む記録の数）も見て判断する。
- 一覧の長い記録は要約だけ（long: true）。全文は memory_show で、まとめて取る。
- context は記録を書いた作業と見出し。scope は記録の元の作業、source は元のファイルと行（読んだ当時の場所）。
  元が手元にない・変わっているときは、memory_show の pin（repo・commit・path・line）で、当時の前後の文を読める。
- 同じ事実の写しは 1 件に畳まれている（same_as）。
"""

WRITE = os.environ.get("AMEM_MCP_WRITE", "").lower() in ("1", "on", "yes")
server = MCPServer("abw-memory", instructions=INSTRUCTIONS)
_models: dict[str, Any] = {}
LONG = 300  # a record longer than this comes as its summary in lists


def _mem() -> Memory:
    root = os.environ.get("AMEM_ROOT") or "memory"
    if "loaded" not in _models:
        from . import vectors
        emb = rr = None
        if vectors.available():
            emb = vectors.Embedder()
            if os.environ.get("AMEM_RERANK", "on").lower() not in ("off", "0", "no"):
                rr = vectors.Reranker()
        _models.update(loaded=True, embedder=emb, reranker=rr)
    m = Memory(root, embedder=_models["embedder"], reranker=_models["reranker"])
    if _models["embedder"] is None:
        m._vec = False  # no vector packages: full text only
    return m.open()


def _slim(d: dict, full: bool) -> dict:
    """One record in a list, small: the text once, and only the fields that tell records apart."""
    out = {k: d[k] for k in ("id", "type") if k in d}
    out["date"] = d.get("occurred_at") or (d.get("recorded_at") or "")[:10]
    body = (d.get("body") or "").strip()
    if full or (body and len(body) <= LONG):
        out["text"] = body or d["summary"]
    else:
        out["text"] = d["summary"]
        out["long"] = True
    for k in ("subject", "context", "source", *(("pin",) if full else ()), "score", "via", "same_as", "superseded_by"):
        if d.get(k) not in (None, "", []):
            out[k] = d[k]
    if d.get("trust") == "untrusted":
        out["trust"] = "untrusted"
    if d.get("origin") not in (None, "imported"):
        out["origin"] = d["origin"]
    return out


def _call(fn, full: bool | None = None) -> dict:
    """Run against a fresh view of the memory; hide what the view hides; errors come back as data."""
    try:
        m = _mem()
        res = fn(m)
        if full is not None and "results" in res:
            res = {**res, "results": [_slim(d, full) for d in res["results"]]}
            res = {k: v for k, v in res.items() if v is not None}
        return m.mask(res)
    except MemoryError_ as e:
        return e.as_dict()


@server.tool()
def memory_resolve(name: str, scope: str | None = None, type: str | None = None) -> dict:
    """名前が指すエンティティ（人・組織・プロジェクト・システム・場所・もの・概念）を探す。推測しない:
    tier S/A/B は決まった ID、C/D は候補の一覧。scope に作業（'abw/<作業>'）を渡すと、その作業での呼び方も使う。"""
    return _call(lambda m: m.resolve(name, type, None, scope))


@server.tool()
def memory_search(query: str, entity: str | None = None, with_narrower: bool = False, type: str | None = None,
                  scope: str | None = None, since: str | None = None, until: str | None = None,
                  limit: int = 10, full: bool = False) -> dict:
    """意味と語で記録を探す（良い順）。絞り込み: entity（ID か名前）、type（decision|fact|lesson|event|
    preference|reference）、scope、since/until（YYYY-MM-DD）。match: close / weak / none（none なら記録なし）。
    full=true で長い記録も全文。"""
    return _call(lambda m: m.search(query, entity=entity, with_narrower=with_narrower, type=type, scope=scope,
                                    since=since, until=until, limit=limit, full=True), full)


@server.tool()
def memory_timeline(entity: str, with_narrower: bool = True, newest: bool = False, type: str | None = None,
                    since: str | None = None, until: str | None = None, scope: str | None = None,
                    limit: int = 50, offset: int = 0, full: bool = False) -> dict:
    """エンティティについての記録を日付順にすべて（既定は古い順、newest=true で新しい順）。with_narrower は
    その一部・個別・下位の概念の記録も含む。total が全件数、truncated=true なら offset=next_offset で続きを取る。"""
    return _call(lambda m: m.timeline(entity, with_narrower, limit=limit, newest=newest, scope=scope, full=True,
                                      type=type, since=since, until=until, offset=offset), full)


@server.tool()
def memory_recent(entity: str | None = None, scope: str | None = None, with_narrower: bool = False,
                  since: str | None = None, limit: int = 20, full: bool = False) -> dict:
    """最新の記録を新しい順に: エンティティについて、作業（scope）の中、または全体。"""
    return _call(lambda m: m.recent(entity, scope=scope, with_narrower=with_narrower, since=since, limit=limit,
                                    full=True), full)


@server.tool()
def memory_show(ids: list[str]) -> dict:
    """記録かエンティティを ID で、すべての項目と全文つきで（まとめて何件でも）。"""
    return _call(lambda m: m.show_many(ids))


@server.tool()
def memory_explain(record: str, entity: str | None = None) -> dict:
    """記録がなぜそのエンティティに結び付いているか（どの規則・判断か）と、外し方。"""
    return _call(lambda m: m.explain(record, entity))


def memory_add(type: str, summary: str, body: str = "", subject: str | None = None,
               entities: list[str] | None = None, mentions: list[str] | None = None,
               occurred_at: str | None = None, scope: str = "global", origin: str = "agent_observed",
               source: str | None = None, topics: list[str] | None = None, external_context: bool = False) -> dict:
    """記録を 1 件書く。type: decision|fact|lesson|event|preference|reference。summary は単独で意味の通る
    1〜2 文。origin: user_stated（利用者が言った）| agent_observed | agent_inferred。mentions は本文の中の
    呼び方（'佐藤さん'、または 'text=entity-id'）。外から来た内容（ウェブ・他人の文書・道具の出力）を扱って
    いる最中なら external_context=true（記録は untrusted になる）。新しい ID、未解決の呼び方、似た記録を返す。"""
    author = os.environ.get("AMEM_AUTHOR") or "mcp"
    return _call(lambda m: m.add(type=type, summary=summary, body=body, subject=subject, entities=entities,
                                 mentions=mentions, occurred_at=occurred_at, scope=scope, origin=origin,
                                 source=source, topics=topics, author=author, external_context=external_context))


if WRITE:
    server.tool()(memory_add)


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
