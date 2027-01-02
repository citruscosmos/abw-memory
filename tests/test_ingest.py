import shutil
import json

import pytest
from typer.testing import CliRunner

from abw_memory.cli import app
from abw_memory.ingest import ingest, last_import
from abw_memory.ops import Memory, keyed_id
from abw_memory.store import MemoryError_, Store


@pytest.fixture
def mem(tmp_path):
    Store(tmp_path / "memory").init()
    return Memory(str(tmp_path / "memory")).open()


def test_keyed_id_is_stable_and_folds_whitespace():
    a = keyed_id("github:o/r#1", "PR を出した\n本文", "2026-12-17T10:00:00+09:00")
    assert a == keyed_id("github:o/r#1", "PR を出した  本文 ", "2026-12-17")
    assert a.startswith("2026-12-17-") and len(a) == len("2026-12-17-") + 12
    assert keyed_id("k", "t", None).startswith("0000-00-00-")
    assert keyed_id("k", "t", None) != keyed_id("k2", "t", None)


def test_keyed_ids_never_change():
    """Ids of records that exist already. If this fails, every import adds everything again."""
    assert keyed_id("me/shop/pull/12", "一つ目の  本文\n二行目", "2026-01-02") == "2026-01-02-6b418cf5983f"


def test_random_ids_are_longer(mem):
    rid = mem.add(type="fact", summary="ランダムな ID", scope="t")["id"]
    assert len(rid.split("-")[-1]) == 12


def test_add_with_key_supersedes_older_text_of_same_key(mem):
    a = mem.add(type="event", summary="PR #1 を出した", key="github:o/r#1", occurred_at="2026-12-01", scope="t")
    with pytest.raises(MemoryError_) as e:
        mem.add(type="event", summary="PR #1 を出した", key="github:o/r#1", occurred_at="2026-12-01", scope="t")
    assert e.value.code == "duplicate_record"
    b = mem.add(type="event", summary="PR #1 をマージした", key="github:o/r#1", occurred_at="2026-12-01", scope="t")
    assert mem.index.superseded_by(a["id"]) == [b["id"]]
    c = mem.add(type="event", summary="PR #1 を閉じた", key="github:o/r#1", occurred_at="2026-12-02", scope="t")
    assert mem.index.superseded_by(b["id"]) == [c["id"]]
    assert mem.index.superseded_by(a["id"]) == [b["id"]]  # only the newest unsuperseded one is replaced


def _units(texts, group="notes/a.md#見出し", **kw):
    return [{"group": group, "body": t, "scope": "t", "source": f"file:notes/a.md#L{i}", **kw}
            for i, t in enumerate(texts)]


def test_ingest_twice_adds_nothing_and_keeps_ids(mem):
    r1 = ingest(mem, _units(["一つ目の段落です。", "二つ目の段落です。"]), source="notes")
    assert r1["counts"]["added"] == 2
    r2 = ingest(mem, _units(["一つ目の段落です。", "二つ目の段落です。"]), source="notes")
    assert r2["counts"] == {"units": 2, "added": 0, "unchanged": 2, "duplicate": 0, "superseded": 0, "error": 0,
                            "date_differs": 0, "restored": 0, "pinned": 0}
    assert [r["id"] for r in r1["results"]] == [r["id"] for r in r2["results"]]
    assert last_import(mem, "notes")["counts"]["unchanged"] == 2


def test_ingest_edit_in_group_supersedes_most_similar_and_keeps_deleted(mem):
    r1 = ingest(mem, _units(["会議は毎週月曜の 10 時に開く。", "資料は共有フォルダに置く。", "古い決まり。"]), source="n")
    old = {r["ref"]: r["id"] for r in r1["results"]}
    # edit the first, insert one, drop the third
    r2 = ingest(mem, _units(["新しい話題の段落。", "会議は毎週火曜の 10 時に開く。", "資料は共有フォルダに置く。"]), source="n")
    st = {r["status"] for r in r2["results"]}
    assert st == {"added", "unchanged"}
    edited = next(r for r in r2["results"] if r["status"] == "added" and r["supersedes"])
    assert edited["supersedes"] == [old["notes/a.md#見出し#0"]]
    assert mem.index.superseded_by(old["notes/a.md#見出し#2"]) == []  # deleted at the source: kept, not replaced
    assert r2["counts"]["superseded"] == 1


def test_ingest_related_refs_and_errors(mem):
    units = [{"key": "mail:<a@x>", "body": "最初のメール", "scope": "t"},
             {"key": "mail:<b@x>", "body": "返信", "related": ["mail:<a@x>"], "scope": "t"}]
    res = ingest(mem, units, source="mail", cursor="2026-12-17")
    ids = [r["id"] for r in res["results"]]
    rec, _ = mem.store.load_record(mem.store.record_path(ids[1]))
    assert rec.related == [ids[0]] and rec.key == "mail:<b@x>" and rec.origin == "imported"
    assert last_import(mem, "mail")["cursor"] == "2026-12-17"
    with pytest.raises(MemoryError_):
        ingest(mem, [{"body": "鍵がない"}], source="mail")


def test_dry_run_writes_nothing(mem):
    res = ingest(mem, _units(["段落"]), source="n", dry_run=True)
    assert res["counts"]["added"] == 1 and not mem.store.record_files() and last_import(mem, "n") is None


def test_cli_ingest_and_imports(tmp_path):
    root = tmp_path / "m"
    Store(root).init()
    f = tmp_path / "u.jsonl"
    f.write_text("\n".join(json.dumps(u, ensure_ascii=False) for u in _units(["段落 A", "段落 B"])), encoding="utf-8")
    run = CliRunner().invoke
    out = run(app, ["--root", str(root), "ingest", str(f), "--source", "notes"])
    assert out.exit_code == 0 and "added 2" in out.output
    out = run(app, ["--root", str(root), "ingest", str(f), "--source", "notes"])
    assert "unchanged 2" in out.output
    out = run(app, ["--root", str(root), "--json", "imports"])
    assert len(json.loads(out.output)) == 2


def test_same_key_and_text_with_another_date_is_unchanged(mem):
    u = {"group": "g", "body": "状態の段落", "scope": "t", "occurred_at": "2026-12-10"}
    a = ingest(mem, [u], source="s")["results"][0]["id"]
    r = ingest(mem, [{**u, "occurred_at": "2026-12-08"}], source="s")
    assert r["results"][0] == {"ref": "g#0", "id": a, "status": "unchanged"} and r["counts"]["date_differs"] == 1


def test_namespace_separates_owners_and_keeps_ids_across_machines(tmp_path, monkeypatch):
    def build(name, ns):
        Store(tmp_path / name).init()
        m = Memory(str(tmp_path / name)).open()
        return [r["id"] for r in ingest(m, _units(["同じ段落"]), source="abw", namespace=ns)["results"]], m
    a, ma = build("a", "acme/abw-main")
    b, _ = build("b", "acme/abw-main")  # the same source on another machine
    c, _ = build("c", "someone/abw-main")  # another owner, same file name and text
    assert a == b and a != c
    rec, _ = ma.store.load_record(ma.store.record_path(a[0]))
    assert rec.key.startswith("acme/abw-main:notes/a.md#")
    monkeypatch.setenv("AMEM_NAMESPACE", "acme/abw-main")
    d, _ = build("d", None)
    assert d == a


def test_id_collision_is_reported_not_dropped(mem, monkeypatch):
    import abw_memory.ingest as ing
    import abw_memory.ops as ops
    first = ingest(mem, [{"key": "k1", "body": "一つ目", "scope": "t"}], source="s")["results"][0]["id"]
    monkeypatch.setattr(ing, "keyed_id", lambda *a: first)  # force a clash
    r = ingest(mem, [{"key": "k2", "body": "二つ目", "scope": "t"}], source="s")
    assert r["results"][0]["code"] == "id_collision" and r["counts"]["error"] == 1
    monkeypatch.setattr(ops, "keyed_id", lambda *a: first)
    with pytest.raises(MemoryError_) as e:
        mem.add(type="fact", summary="三つ目", key="k3", scope="t")
    assert e.value.code == "id_collision"


def test_decisions_that_come_in_as_files_are_picked_up(tmp_path):
    """Two clones of one memory: what is decided in one shows in the other after its journals are copied over."""
    here, there = tmp_path / "here", tmp_path / "there"
    Store(here).init()
    a = Memory(str(here)).open()
    a.entity_add("system", "devvm")
    ids = [a.add(type="fact", summary=s, author="t")["id"] for s in ("一つ目の事実", "二つ目の事実", "三つ目の事実")]
    shutil.copytree(here, there)
    b = Memory(str(there)).open()
    links = lambda m, kind: [tuple(r) for r in m.index.conn.execute("SELECT src, dst FROM links WHERE kind=? ORDER BY 1, 2", (kind,))]  # noqa: E731
    carry = lambda: [shutil.copy(p, there / "journal") for p in (here / "journal").glob("*.jsonl")]  # noqa: E731
    same = lambda: {k: links(b, k) == links(a, k) for k in ("supersedes", "same_as")}  # noqa: E731

    a.annotate_supersedes(ids[1], ids[0])
    a.annotate_same(ids[1], ids[2])
    carry()
    b.index.sync()
    assert links(b, "supersedes") == [(ids[1], ids[0])] and all(same().values())
    a.annotate_supersedes(ids[1], ids[0], undo=True)
    carry()
    b.index.sync()
    assert links(b, "supersedes") == []
    a.scope_subject("global", "system/devvm")  # a rule names no record
    carry()
    b.index.sync()
    assert {r["subject"] for r in b.index.conn.execute("SELECT subject FROM records")} == {"system/devvm"}
    (there / "journal" / "annotations.jsonl").unlink()  # taken back with git
    b.index.sync()
    assert links(b, "same_as") == [] and not any(r["subject"] for r in b.index.conn.execute("SELECT subject FROM records"))


def test_an_unchanged_memory_rereads_no_record(mem, monkeypatch):
    ids = [mem.add(type="fact", summary=s, author="t")["id"] for s in ("一つ目の事実", "二つ目の事実")]
    mem.annotate_supersedes(ids[1], ids[0])
    mem.index.sync()
    monkeypatch.setattr(mem.index, "_index_file", lambda *a: pytest.fail("read a record again"))
    mem.index.sync()


@pytest.mark.parametrize("bad", ['{"op": "supersedes", "rec', "<<<<<<< HEAD", "12"])
def test_a_journal_line_that_cannot_be_read_is_named(mem, bad):
    ids = [mem.add(type="fact", summary=s, author="t")["id"] for s in ("一つ目の事実", "二つ目の事実")]
    mem.annotate_supersedes(ids[1], ids[0])
    path = mem.store.journal_dir / "annotations.jsonl"
    path.write_text(path.read_text(encoding="utf-8") + bad + "\n", encoding="utf-8")
    res = CliRunner().invoke(app, ["--root", str(mem.store.root), "--json", "search", "事実"])
    err = json.loads(res.stdout)
    assert err["error"] == "bad_journal" and "annotations.jsonl, line 2" in err["message"]


def test_the_same_line_again_from_elsewhere_still_decides(mem):
    a, b, c = (mem.add(type="fact", summary=s, author="t")["id"] for s in ("一つ目の事実", "二つ目の事実", "三つ目の事実"))
    on, off = ({"at": "2026-01-01T00:00:00+09:00", "op": op, "record": b, "old": a} for op in ("supersedes", "not_supersedes"))
    path = mem.store.journal_dir / "annotations.jsonl"
    put = lambda es: path.write_text("".join(json.dumps(e) + "\n" for e in es), encoding="utf-8")  # noqa: E731
    put([on, off])
    mem.index.sync()
    assert mem.index.superseded_by(a) == []
    put([on, off, on, {**on, "record": c, "old": b}])
    mem.index.sync()
    assert mem.index.superseded_by(a) == [b] and mem.index.superseded_by(b) == [c]


def test_an_index_from_before_the_journals_were_kept_is_made_again(mem):
    a, b = (mem.add(type="fact", summary=s, author="t")["id"] for s in ("一つ目の事実", "二つ目の事実"))
    mem.store.journal("annotations", {"op": "supersedes", "record": b, "old": a})
    mem.index.conn.execute("DELETE FROM meta WHERE k LIKE 'journal%'")
    mem.index.conn.commit()
    mem.index.sync()
    assert mem.index.superseded_by(a) == [b]
    assert [p.name for p in mem.store.index_dir.glob("*.new*")] == []
