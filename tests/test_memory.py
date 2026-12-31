import json

import pytest

from abw_memory import normalize as nz
from abw_memory.ops import Memory
from abw_memory.store import MemoryError_, Store


@pytest.fixture
def mem(tmp_path):
    Store(tmp_path / "memory").init()
    m = Memory(str(tmp_path / "memory")).open()
    m.entity_add("system", "lab-devvm", aliases=["devvm"], short_names=["作業用 VM"],
                 description="作業用の VM", identifiers=["host:lab-devvm"])
    m.entity_add("person", "田中 太郎", id="person/tanaka-taro", aliases=["Tanaka Taro"],
                 short_names=["田中さん"], description="A 社の情報システム部長",
                 identifiers=["email:taro@example.com"])
    return m


def code(excinfo):
    return excinfo.value.code


# -- normalization and search text ---------------------------------------
def test_key_folds_width_case_and_spaces():
    assert nz.key("Ｔａｎａｋａ　Ｔａｒｏ") == nz.key("tanaka taro") == "tanakataro"
    assert nz.key("田中　太郎") == "田中太郎"


def test_bare_key_strips_honorifics_and_corporate_forms():
    assert nz.bare_key("田中さん") == "田中"
    assert nz.bare_key("田中部長") == "田中"
    assert nz.bare_key("株式会社ABC") == nz.bare_key("ABC株式会社") == "abc"


def test_two_character_japanese_word_is_found(mem):
    r = mem.add(type="fact", summary="埋め込みは手元のモデルで計算する", scope="abw")
    assert [x["id"] for x in mem.search("計算")["results"]] == [r["id"]]
    assert [x["id"] for x in mem.search("埋め込み モデル")["results"]] == [r["id"]]
    assert mem.search("検索")["results"] == []


def test_single_character_and_latin_words_are_found(mem):
    r = mem.add(type="fact", summary="Docker がないので podman も使えない", scope="abw")
    assert mem.search("docker")["results"][0]["id"] == r["id"]
    assert mem.search("も")["results"][0]["id"] == r["id"]


# -- resolve ---------------------------------------------------------------
def test_strong_alias_resolves(mem):
    res = mem.resolve("DEVVM")
    assert (res["tier"], res["resolved"]) == ("B", "system/lab-devvm")


def test_identifier_resolves(mem):
    res = mem.resolve("誰か", identifier="email:Taro@Example.com")
    assert (res["tier"], res["resolved"]) == ("A", "person/tanaka-taro")


def test_weak_name_never_resolves_even_when_only_one_entity_matches(mem):
    res = mem.resolve("田中さん")
    assert res["tier"] == "C" and res["resolved"] is None
    assert [c["id"] for c in res["candidates"]] == ["person/tanaka-taro"]


def test_unknown_name_gives_no_candidates(mem):
    assert mem.resolve("鈴木")["tier"] == "D"


def test_same_strong_name_on_two_entities_does_not_resolve(mem):
    mem.entity_add("org", "acme", description="会社")
    mem.entity_add("org", "acme", id="org/acme-github", description="GitHub の組織", force=True)
    res = mem.resolve("acme")
    assert res["tier"] == "C" and len(res["candidates"]) == 2


def test_entity_add_refuses_a_name_that_already_resolves(mem):
    with pytest.raises(MemoryError_) as e:
        mem.entity_add("system", "devvm")
    assert code(e) == "entity_name_taken"


# -- add ---------------------------------------------------------------------
def test_add_links_entities_and_keeps_unresolved_mentions(mem):
    r = mem.add(type="decision", summary="devvm で評価を回すと決めた", subject="devvm",
                mentions=["田中さん", "作業用 VM"], scope="abw", origin="user_stated", occurred_at="2026-12-06")
    assert r["subject"] == "system/lab-devvm"
    assert set(r["unresolved_mentions"]) == {"田中さん", "作業用 VM"}
    rec = mem.show(r["id"])["record"]
    m = {x["text"]: x for x in rec["mentions"]}
    assert m["田中さん"]["id"] is None and m["田中さん"]["candidates"] == ["person/tanaka-taro"]
    assert rec["trust"] == "unverified" and rec["recorded_at"]


def test_add_stops_on_a_subject_that_does_not_resolve(mem):
    with pytest.raises(MemoryError_) as e:
        mem.add(type="fact", summary="x", subject="田中さん", scope="abw")
    assert code(e) == "unresolved_entity" and e.value.data["candidates"]


def test_add_rejects_unknown_id_relative_date_secret_and_repeat(mem):
    with pytest.raises(MemoryError_) as e:
        mem.add(type="fact", summary="x", supersedes=["2026-01-01-ffff"], scope="abw")
    assert code(e) == "unknown_record"
    with pytest.raises(MemoryError_) as e:
        mem.add(type="fact", summary="x", occurred_at="yesterday", scope="abw")
    assert code(e) == "invalid_record"
    with pytest.raises(MemoryError_) as e:
        mem.add(type="fact", summary="key is sk-abcdefghijklmnopqrstuvwxyz012345", scope="abw")
    assert code(e) == "secret_detected"
    mem.add(type="fact", summary="同じ内容", scope="abw")
    with pytest.raises(MemoryError_) as e:
        mem.add(type="fact", summary="同じ内容", scope="abw")
    assert code(e) == "duplicate_record"


def test_external_context_marks_untrusted(mem):
    r = mem.add(type="source", summary="ウェブで読んだ内容", scope="abw", external_context=True)
    assert mem.show(r["id"])["record"]["trust"] == "untrusted"


def test_superseded_record_is_hidden_from_search_but_kept(mem):
    old = mem.add(type="decision", summary="ダイジェストは 50 件にする", scope="abw")
    new = mem.add(type="decision", summary="ダイジェストは 35 件にする", scope="abw", supersedes=[old["id"]])
    assert [x["id"] for x in mem.search("ダイジェスト")["results"]] == [new["id"]]
    both = mem.search("ダイジェスト", include_superseded=True)["results"]
    assert {x["id"] for x in both} == {old["id"], new["id"]}
    assert mem.show(old["id"])["record"]["superseded_by"] == [new["id"]]


def test_record_is_found_by_any_strong_name_of_its_entity(mem):
    r = mem.add(type="fact", summary="Docker がない", subject="lab-devvm", scope="abw")
    assert mem.search("devvm")["results"][0]["id"] == r["id"]
    mem.entity_alias("lab-devvm", ["labvm"])
    assert mem.search("labvm")["results"][0]["id"] == r["id"]


def test_scope_filter(mem):
    a = mem.add(type="fact", summary="仕事の事実", scope="abw/one")
    mem.add(type="fact", summary="個人の事実", scope="personal")
    assert [x["id"] for x in mem.search("事実", scope="abw")["results"]] == [a["id"]]


# -- identity decisions --------------------------------------------------------
def test_merge_then_unmerge_takes_back_only_what_was_added(mem):
    mem.entity_add("system", "作業 VM", id="system/sagyo-vm", aliases=["workvm"], identifiers=["host:lab-devvm"])
    r = mem.add(type="fact", summary="メモリは 10GB", subject="workvm", scope="abw")
    res = mem.entity_merge("system/sagyo-vm", "system/lab-devvm", reason="同じホスト")
    assert res["class"] == "I"
    assert mem.resolve("workvm")["resolved"] == "system/lab-devvm"
    assert mem.search(entity="devvm")["results"][0]["id"] == r["id"]
    mem.entity_unmerge("system/sagyo-vm", reason="別の VM だった")
    assert mem.resolve("workvm")["resolved"] == "system/sagyo-vm"
    ent = mem.show("system/lab-devvm")["entity"]
    assert "workvm" not in ent["aliases"] and "devvm" in ent["aliases"]
    ops = [j["op"] for j in mem.store.read_journal("identity")]
    assert ops[-2:] == ["merge", "unmerge"]


def test_reject_is_remembered_and_blocks_merge(mem):
    mem.entity_add("person", "田中 次郎", id="person/tanaka-jiro", short_names=["田中さん"])
    assert [(p["a"]["id"], p["b"]["id"], p["class"]) for p in mem.merge_candidates()] == [
        ("person/tanaka-jiro", "person/tanaka-taro", "W")]
    mem.entity_reject("person/tanaka-jiro", "person/tanaka-taro", reason="別人")
    assert mem.merge_candidates() == []
    with pytest.raises(MemoryError_) as e:
        mem.entity_merge("person/tanaka-jiro", "person/tanaka-taro", reason="x")
    assert code(e) == "marked_distinct"


def test_rule_stats_count_decisions_per_class(mem):
    mem.entity_add("system", "vm2", identifiers=["host:lab-devvm"])
    mem.entity_merge("system/vm2", "system/lab-devvm", reason="同じホスト")
    stats = {s["class"]: s for s in mem.rule_stats(min_decisions=1)}
    assert stats["I"]["same"] == 1 and stats["I"]["eligible_for_auto"]
    assert not {s["class"]: s for s in mem.rule_stats()}["I"]["eligible_for_auto"]


# -- granularity -----------------------------------------------------------------
def test_instance_and_class_are_linked_not_merged(mem):
    mem.entity_add("concept", "猫", id="concept/cat", kind="class")
    mem.entity_add("thing", "玉", id="thing/tama", instance_of=["concept/cat"])
    general = mem.add(type="fact", summary="猫は水を嫌う", subject="concept/cat", scope="home")
    tama = mem.add(type="event", summary="玉が吐いた", subject="thing/tama", scope="home")
    assert [x["id"] for x in mem.search(entity="concept/cat")["results"]] == [general["id"]]
    wide = mem.search(entity="concept/cat", with_narrower=True)["results"]
    assert {x["id"] for x in wide} == {general["id"], tama["id"]}
    assert [x.get("via") for x in wide if x["id"] == tama["id"]] == ["thing/tama (instance_of)"]
    with pytest.raises(MemoryError_) as e:
        mem.entity_merge("thing/tama", "concept/cat", reason="x")
    assert code(e) in ("type_differs", "kind_differs")


# -- files are the source of truth -------------------------------------------------
def test_manual_edit_and_rebuild(mem, tmp_path):
    r = mem.add(type="fact", summary="元の要約", subject="devvm", scope="abw")
    path = mem.store.root / r["path"]
    path.write_text(path.read_text(encoding="utf-8").replace("元の要約", "手で直した要約"), encoding="utf-8")
    m2 = Memory(str(mem.store.root)).open()
    assert m2.search("直した")["results"][0]["id"] == r["id"]
    assert m2.index.rebuild() == {"entities": 2, "records": 1, "errors": 0}
    assert Memory(str(mem.store.root)).open().search("直した")["results"][0]["id"] == r["id"]


def test_lint_reports_broken_files_and_unlinked_names(mem):
    mem.add(type="fact", summary="devvm には Docker がない", scope="abw")
    (mem.store.records_dir / "2026" / "12").mkdir(parents=True, exist_ok=True)
    (mem.store.records_dir / "2026" / "12" / "2026-12-01-dead.md").write_text("---\nid: nope\n---\n", encoding="utf-8")
    res = Memory(str(mem.store.root)).open().lint()
    assert [e["code"] for e in res["errors"]] == ["invalid_file"]
    assert "unlinked_mention" in {w["code"] for w in res["warnings"]}


def test_status_counts(mem):
    mem.add(type="fact", summary="x", mentions=["田中さん"], scope="abw")
    s = mem.status()
    assert s["records"] == 1 and s["entities"] == 2 and s["unresolved_mentions"] == 1
    json.dumps(s)


# -- decisions after writing, and names that hold inside a scope -----------------
def test_link_after_writing_goes_to_the_journal_not_the_file(mem):
    r = mem.add(type="fact", summary="田中さんに確認した", mentions=["田中さん"], scope="abw/x")
    before = (mem.store.root / r["path"]).read_text(encoding="utf-8")
    assert mem.mention_list()[0]["text"] == "田中さん"
    assert mem.mention_link("田中さん", "person/tanaka-taro", record=r["id"])["linked"] == 1
    assert (mem.store.root / r["path"]).read_text(encoding="utf-8") == before
    assert mem.search(entity="person/tanaka-taro")["results"][0]["id"] == r["id"]
    assert mem.index.rebuild()["errors"] == 0
    m2 = Memory(str(mem.store.root)).open()
    assert m2.search(entity="person/tanaka-taro")["results"][0]["id"] == r["id"]
    assert m2.mention_unlink("田中さん", record=r["id"])["unlinked"] == 1
    assert m2.search(entity="person/tanaka-taro")["results"] == []


def test_repeated_decisions_become_a_scoped_name_only_when_a_person_accepts(mem):
    ids = [mem.add(type="fact", summary=f"田中さんの件 {i}", mentions=["田中さん"], scope="abw/x")["id"] for i in range(4)]
    for rid in ids[:3]:
        mem.mention_link("田中さん", "person/tanaka-taro", record=rid)
    assert mem.mention_suggest(min_decisions=5) == []
    s = mem.mention_suggest(min_decisions=3)
    assert [(x["text"], x["scope"], x["id"], x["remaining"]) for x in s] == [("田中さん", "abw", "person/tanaka-taro", 1)]
    assert mem.mention_apply()["linked"] == 0  # nothing happens until the name is accepted
    mem.entity_alias("person/tanaka-taro", ["田中さん"], scope="abw")
    assert mem.mention_apply()["by_text"] == {"田中さん": 1}
    assert mem.resolve("田中さん", scope="abw/y")["tier"] == "S"
    assert mem.resolve("田中さん", scope="home")["tier"] == "C"
    assert mem.resolve("田中さん")["tier"] == "C"
    new = mem.add(type="fact", summary="田中さんから返事", subject="田中さん", scope="abw/z")
    assert new["subject"] == "person/tanaka-taro"
    assert mem.mention_unlink("田中さん", by_rule="rule:scoped-name", reason="別の田中さんだった")["unlinked"] == 1
    assert mem.mention_suggest(min_decisions=3) == []


# -- why a record is tied to an entity, and taking a tie back ---------------------
def test_explain_names_the_rule_and_detach_keeps_the_rule_from_redoing_it(mem):
    a = mem.add(type="fact", summary="田中さんに見積を送った", mentions=["田中さん"], scope="abw/x")["id"]
    b = mem.add(type="fact", summary="田中さんから請求書", mentions=["田中さん"], scope="abw/x")["id"]
    mem.entity_alias("person/tanaka-taro", ["田中さん"], scope="abw")
    assert mem.mention_apply()["linked"] == 2
    ex = mem.explain(b, "person/tanaka-taro")
    step = ex["links"][0]["how"][0]
    assert step["by"] == "rule:scoped-name" and step["rule"]["scope"] == "abw" and step["rule_still_present"]
    before = (mem.store.root / mem.show(b)["record"]["path"]).read_text(encoding="utf-8")
    other = mem.entity_add("person", "田中 次郎", id="person/tanaka-jiro", description="B 社の営業", force=True)["id"]
    res = mem.detach(b, "person/tanaka-taro", to=other, reason="B 社の田中さんだった")
    assert res["now_tied_to"] == other
    assert (mem.store.root / mem.show(b)["record"]["path"]).read_text(encoding="utf-8") == before
    assert [r["id"] for r in mem.search(entity="person/tanaka-taro")["results"]] == [a]
    assert [r["id"] for r in mem.search(entity=other)["results"]] == [b]
    # the rule does not tie it back, and the take-back is counted against the rule
    mem.detach(b, other, reason="どちらか分からない")
    assert mem.mention_apply()["skipped_as_taken_back"] == 1
    assert mem.search(entity="person/tanaka-taro")["results"][0]["id"] == a
    stats = mem.scoped_stats()
    assert [(s["text"], s["ties"], s["taken_back"]) for s in stats] == [("田中さん", 1, 1)]
    # survives a rebuild from the files and the journal
    mem.index.rebuild()
    m2 = Memory(str(mem.store.root)).open()
    assert [r["id"] for r in m2.search(entity="person/tanaka-taro")["results"]] == [a]


def test_detach_a_tie_written_in_the_file_and_explain_a_merge(mem):
    old = mem.entity_add("system", "旧サーバー", id="system/old-server", description="前の作業用 VM")["id"]
    r = mem.add(type="fact", summary="旧サーバーに Docker を入れた", entities=[old], scope="abw")["id"]
    mem.entity_merge(old, "system/lab-devvm", reason="同じ VM の旧名と思った")
    how = mem.explain(r, "system/lab-devvm")["links"][0]["how"]
    assert [s["step"] for s in how] == ["written in the record", "merged"]
    assert "unmerge system/old-server" in how[1]["fix"]
    mem.detach(r, "system/lab-devvm", reason="この記録は別の VM のこと")
    assert mem.search(entity="system/lab-devvm")["results"] == []
    assert mem.explain(r)["taken_back"][0]["entity"] == old
    with pytest.raises(MemoryError_) as e:
        mem.detach(r, "system/lab-devvm")
    assert code(e) == "not_linked"


def test_removing_a_scoped_name_takes_back_only_the_ties_it_made(mem):
    a = mem.add(type="fact", summary="田中さんに連絡", mentions=["田中さん"], scope="abw/x")["id"]
    b = mem.add(type="fact", summary="田中さんと打合せ", mentions=["田中さん"], scope="abw/x")["id"]
    mem.mention_link("田中さん", "person/tanaka-taro", record=a)  # a person's own decision
    mem.entity_alias("person/tanaka-taro", ["田中さん"], scope="abw")
    mem.mention_apply()
    res = mem.entity_unalias("person/tanaka-taro", ["田中さん"], scope="abw")
    assert res["unlinked"] == 1
    assert [r["id"] for r in mem.search(entity="person/tanaka-taro")["results"]] == [a]
    assert mem.resolve("田中さん", scope="abw/x")["tier"] == "C"
    assert b in {x["record_id"] for x in mem._unresolved("田中さん", None, None)}


def test_search_explain_says_where_the_words_matched(mem):
    r = mem.add(type="fact", summary="Docker が使えない", entities=["system/lab-devvm"], scope="abw")["id"]
    why = mem.search("devvm docker", explain=True)["results"][0]["why"]
    assert {w["word"]: w["matched_in"] for w in why["words"]} == {
        "devvm": "names of system/lab-devvm", "docker": "record text"}
    assert mem.search(entity="devvm", explain=True)["results"][0]["why"]["links"][0]["role"] == "entity"
    assert r


# -- personal tags: hidden by view, not by place ---------------------------------
def test_personal_records_and_entities_are_hidden_from_the_work_view(mem, tmp_path):
    root = str(mem.store.root)
    p = Memory(root, view="personal").open()
    p.entity_add("person", "山田 花子", id="person/yamada-hanako", short_names=["花子"],
                 description="家族", sensitivity="personal")
    personal = p.add(type="event", summary="花子と病院へ行った", subject="person/yamada-hanako", scope="home")
    plain = p.add(type="fact", summary="来週は山田 花子の用事で午後休む", scope="abw")
    work = Memory(root).open()  # the default view is "work"
    assert work.view == "work"
    with pytest.raises(MemoryError_) as e:
        work.show(personal["id"])
    assert code(e) == "outside_view"
    assert [r["id"] for r in work.search("病院")["results"]] == []
    shown = work.mask(work.search("午後")["results"])
    assert shown[0]["id"] == plain["id"] and "山田" not in json.dumps(shown, ensure_ascii=False)
    assert work.resolve("山田 花子")["tier"] == "D"
    with pytest.raises(MemoryError_) as e:  # no duplicate of a hidden entity
        work.entity_add("person", "山田 花子", id="person/yamada-hanako2")
    assert code(e) == "entity_name_taken" and "yamada" not in e.value.message and not e.value.data
    # a record whose subject is a personal entity is personal even when the writer forgot the tag;
    # a work record that only mentions that entity keeps its tag and has the name masked
    assert p.show(personal["id"])["record"]["sensitivity"] == "personal"
    w = p.add(type="event", summary="花子の用事で午後休むと共有した", entities=["person/yamada-hanako"], scope="abw")
    assert p.show(w["id"])["record"]["sensitivity"] == "none"
    shown = json.dumps(work.mask(work.search("共有")["results"]), ensure_ascii=False)
    assert "花子" not in shown and "［非表示］" in shown
    assert [r["id"] for r in Memory(root, view="all").open().search("病院")["results"]] == [personal["id"]]


def test_ties_lists_what_a_rule_made_for_review(mem):
    a = mem.add(type="fact", summary="田中さんに連絡", mentions=["田中さん"], scope="abw/x")["id"]
    b = mem.add(type="fact", summary="田中 太郎と打合せ", entities=["person/tanaka-taro"], scope="abw/x")["id"]
    mem.entity_alias("person/tanaka-taro", ["田中さん"], scope="abw")
    mem.mention_apply()
    all_ = mem.ties("person/tanaka-taro")["ties"]
    assert {(t["record"], tuple(t["made_by"])) for t in all_} == {(a, ("rule:scoped-name",)), (b, ("written",))}
    assert [t["record"] for t in mem.ties("person/tanaka-taro", by="rule:scoped-name")["ties"]] == [a]
    assert [t["record"] for t in mem.ties(text="田中さん")["ties"]] == [a]


# -- subjects and replacements added after writing --------------------------------
def test_annotations_set_subject_and_supersedes_without_touching_files(mem):
    old = mem.add(type="fact", summary="画像は Unsplash と Pexels から取る", scope="abw/t")
    new = mem.add(type="fact", summary="画像は Unsplash だけで始める。Pexels は鍵の発行が止まっている", scope="abw/t")
    before = (mem.store.root / old["path"]).read_text(encoding="utf-8")
    mem.annotate_subject(new["id"], "system/lab-devvm", reason="試し")
    assert mem.show(new["id"])["record"]["path"]
    assert mem.search(entity="system/lab-devvm")["results"][0]["id"] == new["id"]
    assert mem.explain(new["id"])["links"][0]["how"][0]["step"] == "subject set later"
    mem.annotate_subject(new["id"], None, undo=True)
    assert mem.search(entity="system/lab-devvm")["results"] == []
    mem.annotate_supersedes(new["id"], old["id"], reason="Pexels をやめた")
    assert [r["id"] for r in mem.search("Unsplash")["results"]] == [new["id"]]
    assert {r["id"] for r in mem.search("Unsplash", include_superseded=True)["results"]} == {new["id"], old["id"]}
    with pytest.raises(MemoryError_) as e:
        mem.annotate_supersedes(old["id"], new["id"])
    assert code(e) == "supersedes_loop"
    mem.index.rebuild()
    m2 = Memory(str(mem.store.root)).open()
    assert [r["id"] for r in m2.search("Unsplash")["results"]] == [new["id"]]
    m2.annotate_supersedes(new["id"], old["id"], undo=True)
    assert len(m2.search("Unsplash")["results"]) == 2
    assert (mem.store.root / old["path"]).read_text(encoding="utf-8") == before
    assert m2.lint()["errors"] == []


def test_a_sentence_query_falls_back_to_pieces(mem):
    r = mem.add(type="fact", summary="lab-devvm には Docker がない", scope="abw")
    res = mem.search("作業用の機械にDockerは入っているか")
    assert res["results"][0]["id"] == r["id"] and res["note"]


def test_same_fact_records_show_once(mem):
    a = mem.add(type="fact", summary="外からの見張りは /healthz を使う", scope="abw/a")["id"]
    b = mem.add(type="fact", summary="外からの見張りは /healthz を使う。429 になるため", scope="abw/b")["id"]
    c = mem.add(type="fact", summary="見張りの間隔は 1 秒", scope="abw/c")["id"]
    assert len(mem.search("見張り")["results"]) == 3
    mem.annotate_same(a, b, reason="同じ事実の写し")
    res = mem.search("見張り")["results"]
    assert len(res) == 2 and {r["id"] for r in res} >= {c}
    shown = [r for r in res if r["id"] in (a, b)][0]
    assert shown["same_as"] == [b if shown["id"] == a else a]
    mem.index.rebuild()
    assert len(Memory(str(mem.store.root)).open().search("見張り")["results"]) == 2
    mem.annotate_same(a, b, undo=True)
    assert len(mem.search("見張り")["results"]) == 3


# -- vector search (with a stand-in embedder, so the tests need no model) ----------
class _BagEmbedder:
    """Vectors from character bigrams: enough to tell texts apart in tests."""
    name = "test-bag"

    def embed(self, texts):
        import numpy as np
        out = []
        for t in texts:
            v = np.zeros(512, dtype="float32")
            t = t.split(": ", 1)[-1]
            for i in range(len(t) - 1):
                v[hash(t[i:i + 2]) % 512] += 1
            out.append(v / (np.linalg.norm(v) or 1))
        return np.vstack(out)


class _ReverseReranker:
    def scores(self, query, docs):
        return [float(i) for i in range(len(docs))]  # puts the last candidate first


def test_hybrid_search_uses_vectors_filters_and_reranker(tmp_path):
    pytest.importorskip("numpy")
    Store(tmp_path / "m").init()
    m = Memory(str(tmp_path / "m"), embedder=_BagEmbedder(), reranker=None).open()
    a = m.add(type="fact", summary="外出先からは別の VM で中継してつなぐ", scope="abw/a")["id"]
    b = m.add(type="fact", summary="請求書の PDF は IPAex ゴシックで作る", scope="abw/b")["id"]
    res = m.search("外出先からつなぐ方法")
    assert res["results"][0]["id"] == a and res["method"] == "full text + vectors"
    assert m.search("外出先からつなぐ方法", method="vector")["method"] == "vectors"
    assert [r["id"] for r in m.search("外出先からつなぐ方法", scope="abw/b")["results"]] == [b]  # filters still hold
    assert m.search("外出先", method="fts")["results"][0]["id"] == a
    m2 = Memory(str(tmp_path / "m"), embedder=_BagEmbedder(), reranker=_ReverseReranker()).open()
    assert m2.search("外出先からつなぐ方法")["method"].endswith("reranked")
    assert (tmp_path / "m" / ".index" / "vectors.db").exists()


def test_without_vector_packages_search_falls_back_to_full_text(mem, monkeypatch):
    monkeypatch.setenv("AMEM_VECTOR", "off")
    r = mem.add(type="fact", summary="lab-devvm には Docker がない", scope="abw")
    assert mem.search("Docker")["results"][0]["id"] == r["id"]
    with pytest.raises(MemoryError_) as e:
        mem.search("Docker", method="vector")
    assert code(e) == "vectors_unavailable"


def test_scan_ties_records_written_before_an_entity_was_added(mem):
    r1 = mem.add(type="fact", summary="ひだまり の画面を佐藤さんに見せた", scope="abw")["id"]
    r2 = mem.add(type="fact", summary="note-tool-system の作業を始めた", scope="abw")["id"]
    r3 = mem.add(type="fact", summary="acme/note-tool に PR を出した", scope="abw")["id"]
    app = mem.entity_add("project", "ひだまり", id="project/hidamari", description="アプリ")["id"]
    am = mem.entity_add("project", "note-tool", description="メモリの道具")["id"]
    dry = mem.entity_scan()
    assert not dry["applied"] and {(t["record"], t["entity"]) for t in dry["ties"]} == {(r1, app), (r3, am)}
    assert mem.search(entity=app)["results"] == []  # listing does not tie
    mem.entity_scan(apply=True)
    assert [x["id"] for x in mem.search(entity=app)["results"]] == [r1]
    assert r2 not in [x["id"] for x in mem.search(entity=am)["results"]]  # whole word only
    how = mem.explain(r1, app)["links"][0]["how"][0]
    assert how["by"] == "rule:name" and how["rule"]["text"] == "ひだまり"
    assert "fix_name" not in how  # the main name cannot be unaliased; detach is the fix
    assert mem.ties(app, by="rule:name")["ties"][0]["record"] == r1
    mem.detach(r1, app, reason="違う")
    again = mem.entity_scan(app, apply=True)
    assert again["ties"] == [] and again["skipped_as_taken_back"] == 1
    assert mem.search(entity=app)["results"] == []


def test_recent_and_dates_given_later(mem):
    a = mem.add(type="fact", summary="devvm に uv を入れた", entities=["system/lab-devvm"], occurred_at="2026-11-01", scope="abw")["id"]
    b = mem.add(type="fact", summary="devvm のディスクを広げた", entities=["system/lab-devvm"], scope="abw")["id"]  # no date
    c = mem.add(type="fact", summary="devvm に bun を入れた", entities=["system/lab-devvm"], occurred_at="2026-11-20", scope="abw/x")["id"]
    res = mem.recent("system/lab-devvm")
    assert [r["id"] for r in res["results"]][0] == b and res["undated"] == 1  # undated sorts by when stored
    mem.annotate_date(b, "2026-11-10", reason="log file name")
    assert [r["id"] for r in mem.recent("system/lab-devvm")["results"]] == [c, b, a]
    assert [r["id"] for r in mem.timeline("system/lab-devvm")["results"]] == [a, b, c]
    assert [r["id"] for r in mem.recent(scope="abw/x")["results"]] == [c]
    assert mem.annotate_date(a, "2020-01-01")["occurred_at"] == "2026-11-01"  # a written date wins
    with pytest.raises(MemoryError_) as e:
        mem.annotate_date(b, "11/10")
    assert code(e) == "bad_date"
    assert mem.annotate_date(b, None, undo=True)["occurred_at"] is None


def test_same_day_records_are_ordered_by_when_written_then_line(mem):
    a = mem.add(type="fact", summary="作業 A の 1 行目", entities=["system/lab-devvm"], occurred_at="2026-12-05", scope="abw", source="a.md#L10")["id"]
    b = mem.add(type="fact", summary="作業 A の 2 行目", entities=["system/lab-devvm"], occurred_at="2026-12-05", scope="abw", source="a.md#L11")["id"]
    c = mem.add(type="fact", summary="作業 B の行", entities=["system/lab-devvm"], occurred_at="2026-12-05", scope="abw", source="b.md#L3")["id"]
    d = mem.add(type="fact", summary="前の日の行", entities=["system/lab-devvm"], occurred_at="2026-12-04", scope="abw", source="b.md#L1")["id"]
    for rid in (a, b):
        mem.annotate_written(rid, "2026-12-05T15:00:00+09:00", reason="commit x")
    mem.annotate_written(c, "2026-12-05T09:00:00+09:00", reason="commit y")
    assert [r["id"] for r in mem.recent(limit=10)["results"]] == [b, a, c, d]
    assert [r["id"] for r in mem.timeline("system/lab-devvm")["results"]] == [d, c, a, b]
    with pytest.raises(MemoryError_) as e:
        mem.annotate_written(a, "2026-12-05")
    assert code(e) == "bad_time"


def test_correct_a_wrong_written_date(mem):
    r = mem.add(type="fact", summary="規約（2026-11-12 発効）を確かめた", occurred_at="2026-11-12", scope="abw")["id"]
    mem.annotate_written(r, "2026-11-09T01:00:00+09:00", reason="commit")
    assert any(w["code"] == "date_after_written" for w in mem.lint()["warnings"])
    assert mem.annotate_date(r, "2026-11-08")["occurred_at"] == "2026-11-12"  # filling a gap does not replace
    with pytest.raises(MemoryError_) as e:
        mem.annotate_date(r, "2026-11-08", correct=True)
    assert code(e) == "reason_required"
    assert mem.annotate_date(r, "2026-11-08", correct=True, reason="発効日を拾っていた")["occurred_at"] == "2026-11-08"
    assert not any(w["code"] == "date_after_written" for w in mem.lint()["warnings"])
    assert mem.annotate_date(r, None, undo=True)["occurred_at"] == "2026-11-12"


def test_scope_subject_rule(mem):
    p = mem.entity_add("project", "shop-system", description="業務システム")["id"]
    a = mem.add(type="fact", summary="請求書の PDF を作った", scope="abw/shop-system-p1-invoicing")["id"]
    b = mem.add(type="fact", summary="devvm に uv を入れた", subject="system/lab-devvm", scope="abw/shop-system-p1-core")["id"]
    c = mem.add(type="fact", summary="別の作業の記録", scope="abw/my-data-search")["id"]
    d = mem.add(type="fact", summary="受信箱の画面を直した", scope="abw/shop-system-p1-inbox")["id"]
    res = mem.scope_subject("abw/shop-system-*", p, reason="shop-system の作業")
    assert res["records_with_this_subject"] == 2
    got = {r["id"] for r in mem.search(entity=p)["results"]}
    assert got == {a, d}  # b keeps its written subject; c is outside the pattern
    st = mem.explain(a, p)["links"][0]["how"][0]
    assert st["step"] == "subject from the scope" and st["rule"]["scope"] == "abw/shop-system-*"
    assert mem.ties(p, by="rule:scope-subject")["ties"][0]["record"] in {a, d}
    mem.annotate_subject(d, None, reason="主体を決めない記録")  # one record opts out
    mem.detach(a, p, reason="違う")  # or takes the tie back
    assert mem.search(entity=p)["results"] == []
    new = mem.add(type="fact", summary="会計の連携を足した", scope="abw/shop-system-p1-ledger")["id"]
    assert [r["id"] for r in mem.search(entity=p)["results"]] == [new]  # later records follow the rule
    assert mem.scope_subject()["rules"][0]["entity"] == p
    mem.scope_subject("abw/shop-system-*", undo=True)
    assert mem.search(entity=p)["results"] == []


def test_source_subject_rule(mem):
    f = mem.entity_add("thing", "acmebooks", description="会計")["id"]
    o = mem.entity_add("project", "shop-system", description="業務システム")["id"]
    a = mem.add(type="fact", summary="管理番号は 20 文字まで", scope="abw/env", source="knowledge/acmebooks.md#L21")["id"]
    b = mem.add(type="fact", summary="VM は 3 台", scope="abw/env", source="knowledge/lab-environment.md#L3")["id"]
    mem.scope_subject("abw/env", o)
    mem.scope_subject("source:*knowledge/acmebooks.md", f, reason="acmebooks の知識")
    assert [r["id"] for r in mem.search(entity=f)["results"]] == [a]  # the source rule wins over the scope rule
    assert [r["id"] for r in mem.search(entity=o)["results"]] == [b]
    st = mem.explain(a, f)["links"][0]["how"][0]
    assert st["step"] == "subject from the source file" and st["rule"]["scope"] == "source:*knowledge/acmebooks.md"
    mem.scope_subject("source:*knowledge/acmebooks.md", undo=True)
    assert {r["id"] for r in mem.search(entity=o)["results"]} == {a, b}


class _FixedReranker:
    def __init__(self, value):
        self.value = value

    def scores(self, query, docs):
        return [self.value] * len(docs)


def test_scores_full_text_and_no_close_match(tmp_path):
    pytest.importorskip("numpy")
    Store(tmp_path / "m").init()
    m = Memory(str(tmp_path / "m"), embedder=_BagEmbedder(), reranker=_FixedReranker(2.0)).open()
    a = m.add(type="fact", summary="外出先からは別の VM で中継してつなぐ", body="理由: 直接はつながらない",
              scope="abw/a", source="x.md#L3")["id"]
    res = m.search("外出先からつなぐ方法", full=True)
    top = res["results"][0]
    assert top["id"] == a and top["score"] == 2.0 and res["close_match"] is True
    assert top["body"].startswith("理由") and top["source"] == "x.md#L3"
    assert "body" not in m.search("外出先からつなぐ方法")["results"][0]
    weak = Memory(str(tmp_path / "m"), embedder=_BagEmbedder(), reranker=_FixedReranker(-9.0)).open()
    res = weak.search("Stripe の決済")
    assert res["close_match"] is False and res["note"].startswith("no close match")
    assert m.show_many([a, "nosuch"])["results"][1]["id"] == "nosuch"
