import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from abw_memory.adapters import abw, config, docs, github
from abw_memory.cli import app
from abw_memory.ingest import ingest
from abw_memory.ops import Memory
from abw_memory.store import MemoryError_, Store


@pytest.fixture
def mem(tmp_path):
    Store(tmp_path / "memory").init()
    m = Memory(str(tmp_path / "memory")).open()
    m.entity_add("system", "devvm", description="VM for work")
    m.entity_add("project", "shop", description="A shop", identifiers=["github-repo:acme/shop"])
    return m


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "env"
    w = root / "workspaces" / "2026-01-10_shop-site"
    put(w / "AGENTS.md", "# この作業について\n\n## 目的\n\n- 目的: 店のサイトを作る\n")
    put(w / ".ai/decisions.md", "# 決定\n\n## 未整理\n\n<!-- メモ -->\n- 2026-01-12 ユーザーの決定: devvm で動かす\n  - 理由: 手元で試せる\n- 気づき: 画像は小さくすると速い\n")
    put(w / ".ai/status.md", "# 状態\n\n- 今は公開の準備中です\n")
    put(w / ".ai/log/2026-01-13_build.md", "# ログ\n\n- 01-14 画面を作り直した\n- 参照は 2025-12-01 の資料\n")
    put(w / ".ai/sessions/2026-01-13.md", "会話の記録は入れない\n")
    put(w / "work/tmp/scratch.md", "一時ファイルは入れない\n")
    put(w / "work/private/plan.md", "# 計画\n\n外す指定のあるフォルダ\n")
    put(w / "output/2026-01-20_report_v1.html", "<h1>報告</h1><script>x()</script><ul><li>公開した</li><li>速くなった</li></ul>")
    put(root / "workspaces/2026-02-01_family-trip/AGENTS.md", "# 個人の旅行の計画\n\n家族で出かける\n")
    put(root / "knowledge/README.md", "知識の置き場の説明\n")
    put(root / "knowledge/hosting.md", "---\ndescription: x\n---\n# ホスティング\n\n- 転送量に上限がある\n")
    return root


# -- abw ---------------------------------------------------------------------
def test_abw_takes_only_named_works_and_leaves_out_what_it_should(env, mem):
    us = list(abw.units(env, mem, works=["shop-*"], skip=["shop-site/work/private"]))
    text = "\n".join(u["body"] for u in us)
    for absent in ("家族", "会話の記録", "一時ファイル", "外す指定", "公開の準備中", "x()", "置き場の説明", "メモ -->"):
        assert absent not in text
    by = {u["body"].split("\n")[0]: u for u in us}
    d = by["- 2026-01-12 ユーザーの決定: devvm で動かす"]
    assert (d["type"], d["occurred_at"], d["entities"]) == ("decision", "2026-01-12", ["system/devvm"])
    assert "理由: 手元で試せる" in d["body"]
    assert d["source"] == "workspaces/2026-01-10_shop-site/.ai/decisions.md#L6"
    assert by["- 気づき: 画像は小さくすると速い"]["type"] == "fact"
    log = next(u for u in us if u["type"] == "event")
    assert log["occurred_at"] == "2026-01-14"
    page = next(u for u in us if u["source"].endswith(".html"))
    assert page["occurred_at"] == "2026-01-20" and "- 公開した" in page["body"]
    assert next(u for u in us if u["scope"] == "abw/env")["topics"] == ["ホスティング"]


def test_abw_does_not_follow_links_out_of_a_work(env, mem, tmp_path):
    put(tmp_path / "outside/secret.md", "作業の外にある文書\n")
    (env / "workspaces/2026-01-10_shop-site/input").mkdir()
    (env / "workspaces/2026-01-10_shop-site/input/a.md").symlink_to(tmp_path / "outside/secret.md")
    (env / "workspaces/2026-01-10_shop-site/input/dir").symlink_to(tmp_path / "outside")
    assert not [u for u in abw.units(env, mem, works=["*"]) if "作業の外" in u["body"]]


def test_abw_status_only_when_asked(env, mem):
    us = list(abw.units(env, mem, works=["*"], only_status=True))
    assert ["公開の準備中" in u["body"] for u in us] == [True] and us[0]["type"] == "fact"


def test_abw_again_adds_nothing_and_a_change_supersedes(env, mem):
    run = lambda: ingest(mem, list(abw.units(env, mem, works=["shop-*"])), source="abw", namespace="acme/env")["counts"]  # noqa: E731
    first = run()
    assert first["added"] == first["units"] and run()["added"] == 0
    p = env / "workspaces/2026-01-10_shop-site/.ai/decisions.md"
    p.write_text(p.read_text(encoding="utf-8").replace("手元で試せる", "手元ですぐ試せる"), encoding="utf-8")
    again = run()
    assert (again["added"], again["superseded"]) == (1, 1)


# -- docs --------------------------------------------------------------------
def repo_at(path, files):
    for name, text in files.items():
        put(path / name, text)
    env = {**os.environ, "GIT_AUTHOR_DATE": "2026-03-05T10:00:00+0900", "GIT_COMMITTER_DATE": "2026-03-05T10:00:00+0900"}
    for a in (["init", "-q", "-b", "main"], ["add", "-A"],
              ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(path), *a], check=True, env=env)
    return path


def test_docs_dates_and_what_the_canonical_holds(tmp_path, mem):
    new = repo_at(tmp_path / "new", {"rules/a.md": "# 規程\n\nこの規程は rules/a.md に置く\n\n共通の一文がここにある\n"})
    old = repo_at(tmp_path / "old", {
        "docs/a.md": "# 規程\n\nこの規程は docs/a.md に置く\n\n共通の一文がここにある\n",
        "docs/b.md": "# 別の文書\n\n## 1 章\n\n共通の一文がここにある\n\n## 2 章\n\nここにしかない内容\n\n## 参考文献\n\n- 本の一覧\n",
        "docs/2026-02-03_note.md": "# メモ\n\n日付はファイル名から決まる\n",
        "src/code.md": "# 対象でない場所\n\n入れない文書\n"})
    us = list(docs.units("acme/shop", old, mem, paths=[r"docs/.*\.md"],
                         canonical=docs.Canonical(new, r"(?:docs|rules)/[\w.-]*")))
    got = {u["body"]: u for u in us}
    assert set(got) == {"ここにしかない内容", "日付はファイル名から決まる"}
    assert got["ここにしかない内容"]["occurred_at"] == "2026-03-05"
    assert got["日付はファイル名から決まる"]["occurred_at"] == "2026-02-03"
    assert got["ここにしかない内容"]["subject"] == "project/shop"
    assert got["ここにしかない内容"]["source"] == "https://github.com/acme/shop/blob/main/docs/b.md#L9"


# -- github ------------------------------------------------------------------
def fake_gh(*args):
    user = {"login": "taro", "type": "User"}
    if args[:2] == ("pr", "list"):
        return [{"number": 1, "title": "Add the cart", "body": "Buy things.\n\n🤖 Generated with X", "state": "MERGED",
                 "author": {"login": "taro"}, "createdAt": "2026-01-01T20:00:00Z", "mergedAt": "2026-01-02T00:00:00Z",
                 "closedAt": "2026-01-02T00:00:00Z", "url": "https://github.com/acme/shop/pull/1",
                 "files": [{"path": "cart.py"}], "mergeCommit": {"oid": "a" * 40}, "headRefName": "cart", "baseRefName": "main"}]
    if args[:2] == ("issue", "list"):
        return []
    url = args[-1]
    if "issues/comments" in url:
        c = {"issue_url": "https://api.github.com/repos/acme/shop/issues/1", "created_at": "2026-01-02T00:00:00Z", "html_url": "https://e.com"}
        return [{**c, "id": 5, "user": user, "body": "sshpass -p " + "hunter22 works"},
                {**c, "id": 6, "user": {"login": "ci[bot]", "type": "Bot"}, "body": "coverage"}]
    if "/commits?" in url:
        c = {"author": user, "html_url": "https://e.com"}
        return [{**c, "sha": "a" * 40, "commit": {"message": "Add the cart (#1)\n\nBuy things.", "author": {"date": "2026-01-02T00:00:00Z"}}},
                {**c, "sha": "b" * 40, "commit": {"message": "Start", "author": {"date": "2026-01-01T00:00:00Z"}}}]
    return []


def test_github_units(mem, monkeypatch):
    monkeypatch.setattr(github, "gh", fake_gh)
    us, stats = github.repo_units("acme/shop", github.People(mem))
    assert [u["key"] for u in us] == ["acme/shop/pull/1", "acme/shop/pull/1#issuecomment-5", "acme/shop/commit/" + "b" * 40]
    assert us[0]["subject"] == "project/shop" and us[0]["occurred_at"].startswith("2026-01-02")  # the day in AMEM_TZ
    assert "Generated with" not in us[0]["body"] and "cart.py" in us[0]["body"]
    assert "hunter22" not in us[1]["body"] and us[1]["related"] == ["acme/shop#1"]
    assert (stats["bot_skipped"], stats["commits_skipped_same_as_pr"]) == (1, 1)


def test_a_new_repository_under_an_old_name_does_not_supersede_the_old_one(mem, monkeypatch):
    monkeypatch.setattr(github, "gh", fake_gh)
    who = github.People(mem)
    run = lambda at, name=None: ingest(mem, github.repo_units(at, who, name)[0], source="g", namespace="github.com")["counts"]  # noqa: E731
    run("acme/shop")
    assert run("acme/shop-old", "acme/shop")["added"] == 0  # renamed: the same records
    res = run("acme/shop", "acme/shop@2026-05")
    assert res["added"] == res["units"] and res["superseded"] == 0


def test_link_prs_ties_only_records_about_that_repository(mem, monkeypatch):
    monkeypatch.setattr(github, "gh", fake_gh)
    ingest(mem, github.repo_units("acme/shop", github.People(mem))[0], source="g", namespace="github.com")
    yes = mem.add(type="event", summary="shop の PR #1 をマージした", scope="abw/x", check_similar=False)["id"]
    mem.add(type="event", summary="other-tool の PR #1 をマージした", scope="abw/x", check_similar=False)
    mem.index.sync()
    assert github.link_prs(mem, "acme/shop", False)["added"] == 1
    assert len(mem.show(yes)["record"]["related"]) == 1


# -- sources.toml and the commands -------------------------------------------
@pytest.mark.parametrize("text", ["[abv]\nworks=[]", "[abw]\nwork=['x']", "[abw]\nworks='x'", "[docs.'a/b']\npath=['x']", "[github]\nkeys=['x']", "x ="])
def test_mistakes_in_sources_are_errors(tmp_path, text):
    put(tmp_path / "sources.toml", text)
    with pytest.raises(MemoryError_) as e:
        config.load(tmp_path)
    assert e.value.code == "bad_sources"


def test_import_command(env, mem):
    root = str(mem.store.root)
    run = lambda *a: CliRunner().invoke(app, ["--root", root, "--json", "import", *a])  # noqa: E731
    res = run("abw", str(env))
    assert res.exit_code == 2 and json.loads(res.stdout)["error"] == "no_works"  # nothing is brought in unless named
    put(mem.store.root / "sources.toml", "[abw]\nworks = ['shop-*']\n")
    res = run("abw", str(env))
    assert json.loads(res.stdout)["error"] == "no_namespace"
    res = run("abw", str(env), "--namespace", "acme/env")
    assert res.exit_code == 0 and json.loads(res.stdout)[0]["counts"]["added"] > 3
    assert json.loads(run("abw", str(env), "--namespace", "acme/env").stdout)[0]["counts"]["added"] == 0


def test_import_of_one_folder_stays_within_the_named_works(env, mem):
    put(mem.store.root / "sources.toml", "[abw]\nnamespace = 'acme/env'\nworks = ['shop-*']\nskip = ['shop-site/work/private']\n")
    put(env / "workspaces/2026-03-01_shop-app/AGENTS.md", "# 店のアプリ\n\n- 目的: 予約を受ける\n")
    run = lambda *a: CliRunner().invoke(app, ["--root", str(mem.store.root), "--json", "import", "abw", str(env), *a])  # noqa: E731
    texts = lambda: "\n".join(p.read_text(encoding="utf-8") for p in (mem.store.root / "records").rglob("*.md"))  # noqa: E731
    res = run("--folder", "2026-02-01_family-trip", "--status")
    assert res.exit_code == 0 and json.loads(res.stdout) == [{"source": "abw", "not_named": "2026-02-01_family-trip"}]
    assert texts() == ""
    assert json.loads(run("--folder", "2026-01-10_shop-site", "--status").stdout)[0]["counts"]["added"] > 3
    got = texts()
    assert "公開の準備中" in got  # status.md
    for absent in ("外す指定", "予約を受ける", "転送量"):  # skip, another work, the knowledge pages
        assert absent not in got
    assert json.loads(run("--folder", "shop-site").stdout)["error"] == "no_folder"


def test_the_example_is_what_its_units_give(tmp_path):
    here = Path(__file__).parent.parent / "examples"
    shutil.copytree(here / "coffee-shop", tmp_path / "m", ignore=shutil.ignore_patterns(".index"))
    res = CliRunner().invoke(app, ["--root", str(tmp_path / "m"), "--json", "ingest", str(here / "units.jsonl"),
                                   "--source", "example", "--namespace", "example"])
    counts = json.loads(res.stdout)["counts"]
    assert counts["units"] == counts["unchanged"] == 7


def test_init_makes_a_memory_ready_to_fill_in_and_keeps_what_is_there(tmp_path):
    root = tmp_path / "m"
    run = lambda *a: CliRunner().invoke(app, ["--root", str(root), "--json", *a])  # noqa: E731
    assert json.loads(run("init").stdout)["created"] == ["README.md", "sources.toml"]
    assert config.load(root) == {}
    text = (root / "sources.toml").read_text(encoding="utf-8")
    put(root / "sources.toml", "\n".join(ln[2:] if ln.startswith("# ") and ("=" in ln or ln.startswith("# [")) else ln for ln in text.split("\n")))
    conf = config.load(root)  # the commented lines are valid as they are
    assert conf["abw"]["works"] == ["shop-*"] and conf["docs"]["me/shop"]["paths"][0] == r"README\.md"
    assert json.loads(run("init").stdout)["created"] == []
