import json
import re
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from abw_memory.adapters import career, config
from abw_memory.cli import app
from abw_memory.ingest import ingest
from abw_memory.ops import Memory, keyed_id
from abw_memory.store import MemoryError_, Store

EXAMPLES = Path(__file__).parent.parent / "examples" / "career"
SAMPLE = (EXAMPLES / "sample.toml").read_text(encoding="utf-8")
PAPER_JAM = "projects/label-printer/achievements/paper-jam"


@pytest.fixture
def cv(tmp_path):
    """A memory that takes this person's career, and a command that imports a text."""
    root = tmp_path / "m"
    Store(root).init()
    m = Memory(str(root)).open()
    m.entity_add("person", "佐藤 花子", id="person/sato-hanako")
    m.entity_add("system", "ROS 2", id="system/ros2")
    (root / "sources.toml").write_text('[career]\npeople = ["person/sato-hanako"]\n', encoding="utf-8")

    def run(text, *args, code=0):
        f = tmp_path / "career.toml"
        f.write_text(text, encoding="utf-8")
        res = CliRunner().invoke(app, ["--root", str(root), "--json", "import", "career", str(f), *args])
        assert res.exit_code == code, res.output
        out = json.loads(res.stdout)
        return out[0] if isinstance(out, list) else out

    run.root = root
    return run


def current(root):
    """key without person -> (record, body) of what is current, read from the files and the index as others do."""
    m = Memory(str(root)).open()
    m.index.sync()
    old = {r["dst"] for r in m.index.conn.execute("SELECT dst FROM links WHERE kind='supersedes'")}
    recs = [m.store.load_record(p) for p in m.store.record_files()]
    out = {}
    for r, b in recs:
        if r.id not in old:
            k = r.key.removeprefix("career:person/sato-hanako/")
            assert k not in out, f"two current records for {k}"
            out[k] = (r, b)
    assert not m.lint()["errors"]
    return out


def nonzero(res):
    return {k: v for k, v in res["counts"].items() if v and k != "units"}


def edit(text, old, new):
    assert text.count(old) == 1
    return text.replace(old, new)


def test_each_item_is_a_record_that_stands_alone(cv):
    res = cv(SAMPLE)
    assert nonzero(res) == {"added": 12} and res["gone"] == []
    got = current(cv.root)
    rec, body = got["projects/delivery-robot"]
    assert (rec.occurred_at, rec.occurred_until, rec.subject) == ("2023-04", None, "person/sato-hanako")
    assert rec.summary == "案件: 屋内の配送ロボット（2023-04〜現在）" and "- 道具: ROS 2、Docker" in body
    assert rec.entities == ["system/ros2"]
    rec, body = got["projects/greenhouse/achievements/battery"]
    assert "電池の交換" in rec.summary and "案件: 温室の環境を測るセンサー端末（2020-10〜2023-03）" in body
    assert (rec.occurred_at, rec.occurred_until) == ("2020-10", "2023-03")
    rec, body = got[PAPER_JAM]
    assert rec.occurred_at == "2019-11" and "実績の時期: 2019-11" in body and "公開可" in rec.topics
    assert "公開可" not in got["projects/label-printer"][0].topics  # a mark stays on its own item
    assert "自己評価: 3（物差し: 5 段階" in got["skills/ros2"][1]
    assert got["certifications/radio-operator"][0].summary.endswith("（2021-02 取得）")


def test_a_tool_is_found_with_its_project_and_period(cv):
    cv(SAMPLE)
    hits = Memory(str(cv.root)).open().search("KiCad")["results"]
    assert [h["summary"] for h in hits] == ["案件: 温室の環境を測るセンサー端末（2020-10〜2023-03）"]


@pytest.mark.parametrize("name", ["Hoshi Zora Inc.", "Hoshi Zora Co., Ltd.", "HoshiZora K.K.", "hoshi-zora LLC"])
@pytest.mark.parametrize("old,new", [("店舗で使う", "Hoshi Zora向けの"), ('"label-printer"', '"hoshi-zora-printer"')])
def test_a_latin_company_is_found_without_its_form(cv, name, old, new):
    text = edit(edit(SAMPLE, '"ほしぞら事務機株式会社"', f'"{name}"'), old, new)
    if name == "HoshiZora K.K.":
        text = text.replace("Hoshi Zora向け", "HOSHIZORA向け").replace("hoshi-zora-printer", "hoshizora-printer")
    assert cv(text, code=2)["error"] == "real_name"


def test_a_new_slug_with_the_old_one_withdrawn(cv):
    """The same text under another slug is a record of its own, not a copy of the one taken back."""
    cv(SAMPLE)
    old = re.search(r'(?ms)^\[\[projects.achievements\]\]\nslug = "paper-jam"\n.*?(?=^\[\[)', SAMPLE).group(0)
    text = edit(SAMPLE, old, old.replace("paper-jam", "paper-jam-fix") + old.replace('"paper-jam"', '"paper-jam"\nwithdrawn = true'))
    for args in (("--dry-run",), ()):
        assert nonzero(cv(text, *args)) == {"added": 2, "superseded": 1, "unchanged": 11}
    got = current(cv.root)
    assert "公開可" in got[PAPER_JAM + "-fix"][0].topics and got[PAPER_JAM][0].topics == ["実績", "取り下げ"]
    # every item of a project under a new slug
    assert nonzero(cv(SAMPLE.replace('"greenhouse"', '"greenhouse-sensor"')))["added"] == 2


def test_a_mark_on_a_project_is_not_on_its_achievements_and_is_told_when_left_behind(cv, tmp_path):
    marked = edit(SAMPLE, 'slug = "greenhouse"', 'slug = "greenhouse"\ntopics = ["公開可", "あ"]')
    cv(marked)
    got = current(cv.root)
    assert got["projects/greenhouse"][0].topics == ["案件", "公開可", "あ"]
    assert got["projects/greenhouse/achievements/battery"][0].topics == ["実績"]
    assert nonzero(cv(marked.replace('["公開可", "あ"]', '["あ", "公開可"]'))) == {"unchanged": 12}  # the order of marks says nothing
    f = tmp_path / "less.toml"
    f.write_text(SAMPLE[:SAMPLE.index('[[projects]]\nslug = "greenhouse"')] + SAMPLE[SAMPLE.index('[[projects]]\nslug = "delivery-robot"'):], encoding="utf-8")
    out = CliRunner().invoke(app, ["--root", str(cv.root), "import", "career", str(f)]).stdout
    assert "STILL MARKED 公開可、あ: projects/greenhouse " in out
    assert "kept in memory: projects/greenhouse/achievements/battery " in out
    assert "real name in the file, kept out of the records: projects/label-printer client_real" in out


def test_an_end_that_is_not_known_is_not_now(cv):
    cv(edit(SAMPLE, 'start = "2020-10"\nend = "2023-03"', 'start = "2020-10"'))
    assert current(cv.root)["projects/greenhouse"][0].summary.endswith("（2020-10〜（終わりは不明））")


def test_a_person_who_is_not_in_the_ledger(cv):
    (cv.root / "sources.toml").write_text('[career]\npeople = ["person/nobody"]\n', encoding="utf-8")
    assert cv(SAMPLE.replace("person/sato-hanako", "person/nobody"), code=2)["error"] == "unknown_entity"


def test_a_turn_back_is_written_whole_or_not_at_all(tmp_path, monkeypatch):
    Store(tmp_path / "m").init()
    m = Memory(str(tmp_path / "m")).open()
    now = lambda: [r["body"].strip() for r in m.index.conn.execute("SELECT body FROM records WHERE id NOT IN (SELECT dst FROM links WHERE kind='supersedes')")]  # noqa: E731
    go = lambda t: (ingest(m, [{"key": "k", "body": t}], source="t"), m.index.sync())  # noqa: E731
    go("A"), go("B")
    import io
    real = io.FileIO.write
    monkeypatch.setattr("abw_memory.store.open", lambda *a, **k: Short(*a[:2]) if str(a[0]).endswith("annotations.jsonl") else open(*a, **k), raising=False)

    class Short(io.FileIO):  # a full disk: half of the lines get written
        def write(self, data):
            return real(self, bytes(data)[:len(data) // 2])

    with pytest.raises(OSError):
        go("A")
    monkeypatch.undo()
    monkeypatch.setenv("AMEM_VECTOR", "off")
    m.index.sync()
    assert now() == ["B"]
    go("A")
    assert now() == ["A"]


def test_a_public_text_is_a_record_of_its_own(cv):
    cv(SAMPLE)
    got = current(cv.root)
    rec, body = got["projects/delivery-robot/public"]
    text = "病院の中で薬や検体を運ぶロボットを、要件定義から実地試験まで担当しています。"
    assert (rec.summary, body.strip()) == (text, text) and rec.topics == ["案件", "外向けの文", "公開可"]
    assert "公開可" not in got["projects/delivery-robot"][0].topics
    res = cv(edit(SAMPLE, 'team = "10 人"', 'team = "12 人"'))
    assert [c["ref"] for c in res["changes"]] == ["projects/delivery-robot"]
    cv(SAMPLE)
    without = re.sub(r"(?m)^public_.*\n", "", SAMPLE)
    for toml, n in ((without, {"added": 1, "superseded": 1, "unchanged": 11}), (without, {"unchanged": 12}),
                    (SAMPLE, {"restored": 1, "unchanged": 11})):
        assert nonzero(cv(toml)) == n
        rec, body = current(cv.root)["projects/delivery-robot/public"]
        assert ("公開可" in rec.topics) is ("病院" in rec.summary + body) is (toml is SAMPLE)
    cv(edit(SAMPLE, 'slug = "delivery-robot"', 'slug = "delivery-robot"\ntopics = ["内部"]'))  # topics of the item stay on the item
    assert current(cv.root)["projects/delivery-robot/public"][0].topics == ["案件", "外向けの文", "公開可"]
    cv(edit(SAMPLE, 'slug = "delivery-robot"', 'slug = "delivery-robot"\nwithdrawn = true'))
    assert not [k for k, (r, _) in current(cv.root).items() if "公開可" in r.topics and "delivery-robot" in k]


def test_again_or_in_another_order_changes_nothing(cv):
    cv(SAMPLE)
    assert nonzero(cv(SAMPLE)) == {"unchanged": 12}
    head, *items = re.split(r"(?m)^(?=\[\[(?!projects\.))", SAMPLE)
    assert nonzero(cv(head + "\n".join(reversed(items)))) == {"unchanged": 12}


def test_an_edited_achievement_replaces_only_itself(cv):
    cv(SAMPLE)
    text = edit(SAMPLE, "2 日から 3 時間", "2 日から 2 時間")
    dry = cv(text, "--dry-run")
    assert nonzero(dry) == {"added": 1, "superseded": 1, "unchanged": 11}
    assert [(c["ref"], bool(c["supersedes"])) for c in dry["changes"]] == [("projects/label-printer/achievements/test-bench", True)]
    assert nonzero(cv(text)) == {"added": 1, "superseded": 1, "unchanged": 11}
    assert "2 時間" in current(cv.root)["projects/label-printer/achievements/test-bench"][1]


def test_a_mark_goes_on_and_off_and_on(cv):
    plain = edit(SAMPLE, '\ntopics = ["公開可"]\n', "\n")
    marked = lambda: "公開可" in current(cv.root)[PAPER_JAM][0].topics  # noqa: E731
    cv(plain)
    assert not marked()
    assert nonzero(cv(SAMPLE)) == {"added": 1, "superseded": 1, "unchanged": 11} and marked()
    assert nonzero(cv(plain, "--dry-run"))["restored"] == 1 and marked()
    for text, on in ((plain, False), (SAMPLE, True), (plain, False)):
        assert nonzero(cv(text)) == {"restored": 1, "unchanged": 11}
        assert marked() is on
        assert nonzero(cv(text)) == {"unchanged": 12}


def test_going_back_over_several_versions(tmp_path):
    Store(tmp_path / "m").init()
    m = Memory(str(tmp_path / "m")).open()
    for text in "ABCABACB":
        ingest(m, [{"key": "k", "body": text}], source="t")
        m.index.sync()
        now = m.index.conn.execute("SELECT body FROM records WHERE id NOT IN (SELECT dst FROM links WHERE kind='supersedes')").fetchall()
        assert [r["body"].strip() for r in now] == [text]
    assert not m.lint()["errors"]


def test_a_key_given_twice_in_one_run_is_not_turned_back_each_time(tmp_path):
    Store(tmp_path / "m").init()
    m = Memory(str(tmp_path / "m")).open()
    us = [{"key": "k", "body": "A"}, {"key": "k", "body": "B"}]
    ingest(m, us, source="t")
    assert ingest(m, us, source="t")["counts"]["unchanged"] == 2


def test_topics_count_only_when_asked(tmp_path):
    Store(tmp_path / "m").init()
    m = Memory(str(tmp_path / "m")).open()
    ingest(m, [{"key": "k", "body": "A", "topics": ["x"]}], source="t")
    assert ingest(m, [{"key": "k", "body": "A", "topics": ["y"]}], source="t")["counts"]["unchanged"] == 1
    assert m.store.record_path(keyed_id("k", "A", None)).exists()  # the id of the other sources stays as it was


def test_an_item_left_out_stays_and_is_reported_and_can_be_withdrawn(cv):
    cv(SAMPLE)
    start = SAMPLE.index('[[projects]]\nslug = "greenhouse"')
    end = SAMPLE.index('[[projects]]\nslug = "delivery-robot"')
    res = cv(SAMPLE[:start] + SAMPLE[end:])
    both = ["projects/greenhouse", "projects/greenhouse/achievements/battery"]
    assert [g["ref"] for g in res["gone"]] == both and nonzero(res) == {"unchanged": 10}
    assert set(both) <= set(current(cv.root))
    withdrawn = edit(SAMPLE, 'slug = "greenhouse"', 'slug = "greenhouse"\nwithdrawn = true')
    assert nonzero(cv(withdrawn)) == {"added": 2, "superseded": 2, "unchanged": 10}
    for k in both:
        rec, body = current(cv.root)[k]
        assert rec.topics[1:] == ["取り下げ"] and not re.search("KiCad|温室|電池", rec.summary + body)
    assert nonzero(cv(withdrawn)) == {"unchanged": 12}
    assert cv(SAMPLE[:start] + SAMPLE[end:])["gone"] == []  # already taken back: nothing to report
    assert nonzero(cv(SAMPLE))["restored"] == 2


def test_withdrawing_what_was_never_brought_in_adds_nothing(cv):
    res = cv(edit(SAMPLE, 'slug = "radio-operator"', 'slug = "radio-operator"\nwithdrawn = true'))
    assert nonzero(res) == {"added": 11}


def test_real_names_stay_out(cv, tmp_path):
    res = cv(SAMPLE, "--dry-run")
    assert res["real_names"] == ["projects/label-printer company_real", "projects/label-printer client_real",
                                 "projects/greenhouse company_real"]
    cv(SAMPLE)
    cv(SAMPLE, "--emit", str(tmp_path / "units.jsonl"))
    written = [p for d in ("records", "journal") for p in (cv.root / d).rglob("*") if p.is_file()] + [tmp_path / "units.jsonl"]
    for p in written:
        assert not re.search("みかづき|ほしぞら|(?i:hoshizora)", p.read_text(encoding="utf-8"))
    assert "大手事務機メーカー" in current(cv.root)["projects/label-printer"][1]


@pytest.mark.parametrize("old,new", [
    ("店舗で使う", "ほしぞら事務機の店舗で使う"),                       # without the form of the company
    ("紙送りの加減速", "ほしぞら 事務機（株）の紙送りの加減速"),
    ('name = "植物の育成ライト"', 'name = "みかづき電子のライト"'),   # in another item
    ('\ntopics = ["公開可"]', '\ntopics = ["みかづき電子"]'),
    ("店舗で使う", "みかづきの店舗で使う"),                             # another way to write it
    ("病院の中で薬や検体を運ぶロボットを、", "Hoshizora のロボットを、"),  # in a public text
])
def test_a_real_name_in_a_text_stops_everything(cv, old, new):
    res = cv(edit(SAMPLE, old, new), code=2)
    assert res["error"] == "real_name" and not re.search("みかづき|ほしぞら|(?i:hoshizora)", json.dumps(res, ensure_ascii=False))
    assert current(cv.root) == {}


def test_a_latin_real_name_is_found_in_a_slug(cv):
    text = edit(SAMPLE, '"ほしぞら事務機株式会社"', '"Hoshi"')
    res = cv(text.replace('"label-printer"', '"hoshi-printer"'), code=2)
    assert res["error"] == "real_name" and "hoshi" not in json.dumps(res).lower()
    assert res["message"] == "projects[1] holds the name given as projects[1] client_real"
    res = cv(text.replace('"paper-jam"', '"hoshi-jam"'), code=2)
    assert res["message"] == "projects[1] (the slug of an achievement) holds the name given as projects/label-printer client_real"
    assert cv(text.replace('"label-printer"', '"hoshino-printer"'))["counts"]["added"] == 12


@pytest.mark.parametrize("old,new,say", [
    ('role = "担当者"', 'rolle = "担当者"', "rolle"),
    ('role = "担当者"', 'phone = "000"', "phone"),
    ('start = "2018-04"\nend = "2020-09"', 'start = "2018-04"\nend = "2017-09"', "before start"),
    ('start = "2018-04"\nend = "2020-09"', 'start = "2018-13"', "pattern"),
    ('start = "2018-04"\nend = "2020-09"', 'start = 2018-04', "quotes"),
    ('start = "2018-04"\nend = "2020-09"', 'end = "2020-09"\nongoing = true', "either end or ongoing"),
    ('slug = "greenhouse"', 'slug = "label-printer"', "used twice"),
    ('slug = "greenhouse"', 'slug = "Green House"', "pattern"),
    ('slug = "greenhouse"\n', "", "slug"),
    ('public_topics = ["公開可"]', 'public_topics = ["公開可"]\ntopics = ["公開可"]', "whole item"),
    ('public_text = "病院', '# "病院', "needs a public_text"),
    ('skill_scale = "5 段階。1: 学んだ、3: 一人でできる、5: 人に教えられる"', "", "scale"),
])
def test_mistakes_are_errors(cv, old, new, say):
    res = cv(edit(SAMPLE, old, new), code=2)
    assert res["error"] == "bad_career" and say in json.dumps(res, ensure_ascii=False)


def test_only_people_named_in_sources(cv):
    (cv.root / "sources.toml").write_text("", encoding="utf-8")
    assert cv(SAMPLE, code=2)["error"] == "not_named"
    (cv.root / "sources.toml").write_text('[career]\npeople = "person/sato-hanako"\n', encoding="utf-8")
    with pytest.raises(MemoryError_):
        config.load(cv.root)


def test_the_form_has_every_field_and_an_unfilled_field_counts_as_left_out(cv):
    text = (EXAMPLES / "template.toml").read_text(encoding="utf-8")
    t = tomllib.loads(text)
    for model, got in ((career.Career, t), (career.Project, t["projects"][0]), (career.Skill, t["skills"][0]),
                       (career.Achievement, t["projects"][0]["achievements"][0]),
                       (career.Certification, t["certifications"][0]), (career.Work, t["works"][0])):
        assert set(model.model_fields) == set(got)
    filled = re.sub(r'(?m)^slug = ""', 'slug = "x"', re.sub(r'(?m)^(name|text) = ""', r'\1 = "名前"', text))
    assert nonzero(cv(filled.replace('person = ""', 'person = "person/sato-hanako"'))) == {"added": 5}
    bodies = {k: b.strip() for k, (_, b) in current(cv.root).items()}
    assert bodies["projects/x"] == "案件: 名前"
