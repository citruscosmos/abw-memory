"""Pull requests, issues, their comments and reviews, and commit messages of GitHub repositories (through ``gh``).

The contents of the code are not brought in (only the names of the files a pull request changed), nor are
comments by bots.

- Namespace ``github.com``; keys such as ``<owner>/<repo>/pull/<n>``, ``.../issues/<n>#issuecomment-<id>`` and
  ``.../commit/<sha>``. The same item gives the same id whoever imports it. A changed text or state
  becomes a new record that supersedes the old one.
- ``[github.keys]`` in sources.toml gives a repository another name in keys and texts. Needed when it was
  renamed (keep the old name, so that its records stay the same) and when a new repository took the name of
  an old one (or its #1 would supersede the #1 of the old one). Such repositories are not used by ``link_prs``.
- The subject is the entity with the identifier ``github-repo:<owner>/<repo>``, the author the one with
  ``github:<login>`` (``amem entity identify``).
- A commit whose message is nearly the same as its pull request (similarity >= 0.8) is left out, so that
  one fact is not there twice.
- ``link_prs``: records from elsewhere that name "PR #n" are tied to the record of that pull request, if
  the repository is named next to it, or the record is about that repository and names no other.
- The sentence that introduces each record is written in Japanese.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo

from ..ops import Memory
from ..store import MemoryError_

AUTHOR = "amem import github"
NS = "github.com"
TZ = ZoneInfo(os.environ.get("AMEM_TZ", "Asia/Tokyo"))
# Lines that tools add to every message and that say nothing about the change
BOILER = re.compile(r"^(🤖 Generated with .*|https://claude\.ai/code/session_\S+|Claude-Session: .*|"
                    r"Co-[Aa]uthored-[Bb]y: .*|Signed-off-by: .*)$")
STATE = {"MERGED": "マージ済み", "CLOSED": "閉じた（マージなし）", "OPEN": "開いている"}


def gh(*args) -> list | dict:
    try:
        out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout
    except FileNotFoundError as e:
        raise MemoryError_("no_gh", "the GitHub CLI (gh) is not installed", "https://cli.github.com") from e
    except subprocess.CalledProcessError as e:
        raise MemoryError_("gh_failed", f"gh {args[0]}: {e.stderr.strip()[:300]}", "check: gh auth status") from e
    if "--paginate" in args:  # one array per page, one after another
        return json.loads("[" + out.replace("]\n[", ",").strip().strip("[]") + "]") if out.strip() else []
    return json.loads(out) if out.strip() else []


def local(ts: str | None) -> str | None:
    if not ts:
        return None
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(TZ).isoformat(timespec="seconds")


# A password handed to sshpass, which general secret rules miss. Masked even where it is only an example
SSHPASS = re.compile(r"""((?:SSHPASS[=]|sshpass\s+-p\s*)(?:\\?['"])?)[^\s'"\\}\])`…][^\s'"\\]{3,}""", re.I)


def clean(text: str | None) -> str:
    lines = [ln for ln in (text or "").replace("\r\n", "\n").split("\n") if not BOILER.match(ln.strip())]
    text = SSHPASS.sub(r"\1REDACTED:sshpass-password", "\n".join(lines))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def bot(user: dict | None) -> bool:
    return not user or user.get("type") == "Bot" or user.get("is_bot") or (user.get("login") or "").endswith("[bot]")


class People:
    """GitHub login or repository -> entity of the ledger, by its identifier."""

    def __init__(self, mem: Memory):
        self.mem, self.cache = mem, {}

    def __call__(self, kind: str, value: str | None) -> str | None:
        if not value:
            return None
        if (kind, value) not in self.cache:
            res = self.mem.resolve(value, identifier=f"{kind}:{value}")
            self.cache[(kind, value)] = res["resolved"] if res.get("tier") == "A" else None
        return self.cache[(kind, value)]


def repo_units(at: str, who: People, name: str | None = None) -> tuple[list[dict], dict]:
    """``at`` is where the repository is now; ``name`` is what its keys, scope and texts call it (see keys)."""
    repo = name or at
    subject = who("github-repo", at)
    scope = f"github/{repo}"
    stats = {"pulls": 0, "issues": 0, "comments": 0, "reviews": 0, "commits": 0, "commits_skipped_same_as_pr": 0,
             "bot_skipped": 0}
    out: list[dict] = []

    def unit(key, ref, summary, body, start, until=None, author=None, related=None, topic=None, url=None, type_="event"):
        u = {"key": key, "ref": ref, "type": type_, "summary": summary, "body": body, "occurred_at": start,
             "scope": scope, "source": url, "topics": [topic] if topic else [], "subject": subject}
        if until:
            u["occurred_until"] = until
        ent = who("github", author)
        if ent:
            u["entities"] = [ent]
        if related:
            u["related"] = related
        out.append(u)

    pulls = gh("pr", "list", "-R", at, "-s", "all", "-L", "100000", "--json",
               "number,title,body,state,author,createdAt,mergedAt,closedAt,url,files,mergeCommit,headRefName,baseRefName")
    issues = gh("issue", "list", "-R", at, "-s", "all", "-L", "100000", "--json",
                "number,title,body,state,author,createdAt,closedAt,url,labels")
    pr_text = {}
    merge_of = {}
    for p in sorted(pulls, key=lambda p: p["number"]):
        n = p["number"]
        files = [f["path"] for f in p.get("files") or []]
        when = [f"作成 {local(p['createdAt'])[:10]}"]
        if p.get("mergedAt"):
            when.append(f"マージ {local(p['mergedAt'])[:10]}")
        elif p.get("closedAt"):
            when.append(f"閉じた {local(p['closedAt'])[:10]}")
        mc = (p.get("mergeCommit") or {}).get("oid")
        head = (f"{repo} の PR #{n}「{p['title']}」（{STATE.get(p['state'], p['state'])}。{'、'.join(when)}、"
                f"作成者 {p['author']['login']}、{p['headRefName']} → {p['baseRefName']}"
                + (f"、マージのコミット {mc[:7]}" if mc else "") + "）")
        body = clean(p.get("body"))
        text = head + ("\n\n" + body if body else "")
        if files:
            text += f"\n\n変更したファイル（{len(files)}）: " + ", ".join(files[:40]) + (" ほか" if len(files) > 40 else "")
        pr_text[n] = p["title"] + "\n\n" + body
        if mc:
            merge_of[mc] = n
        unit(f"{repo}/pull/{n}", f"{repo}#{n}", f"{repo} PR #{n}: {p['title']}", text, local(p["createdAt"]),
             local(p.get("mergedAt") or p.get("closedAt")), p["author"]["login"], topic=f"PR #{n} {p['title']}",
             url=p["url"])
        stats["pulls"] += 1
    for i in sorted(issues, key=lambda i: i["number"]):
        n = i["number"]
        body = clean(i.get("body"))
        state = "閉じた" if i["state"] == "CLOSED" else "開いている"
        text = f"{repo} の Issue #{n}「{i['title']}」（{state}。作成 {local(i['createdAt'])[:10]}、作成者 {i['author']['login']}）"
        text += ("\n\n" + body) if body else ""
        unit(f"{repo}/issues/{n}", f"{repo}#{n}", f"{repo} Issue #{n}: {i['title']}", text, local(i["createdAt"]),
             local(i.get("closedAt")), i["author"]["login"], topic=f"Issue #{n} {i['title']}", url=i["url"])
        stats["issues"] += 1

    kinds = {**{p["number"]: "pull" for p in pulls}, **{i["number"]: "issues" for i in issues}}
    for c in gh("api", "--paginate", f"repos/{at}/issues/comments?per_page=100"):
        n = int(c["issue_url"].rsplit("/", 1)[1])
        if bot(c.get("user")):
            stats["bot_skipped"] += 1
            continue
        kind = kinds.get(n, "issues")
        unit(f"{repo}/{kind}/{n}#issuecomment-{c['id']}", None, f"{repo} #{n} へのコメント（{c['user']['login']}）",
             clean(c["body"]), local(c["created_at"]), author=c["user"]["login"], related=[f"{repo}#{n}"],
             url=c["html_url"])
        stats["comments"] += 1
    for c in gh("api", "--paginate", f"repos/{at}/pulls/comments?per_page=100"):
        n = int(c["pull_request_url"].rsplit("/", 1)[1])
        if bot(c.get("user")):
            stats["bot_skipped"] += 1
            continue
        unit(f"{repo}/pull/{n}#discussion_r{c['id']}", None, f"{repo} PR #{n} のレビューのコメント（{c['path']}）",
             f"{c['path']} について: " + clean(c["body"]), local(c["created_at"]), author=c["user"]["login"],
             related=[f"{repo}#{n}"], url=c["html_url"])
        stats["comments"] += 1
    with ThreadPoolExecutor(4) as pool:  # one request per pull request
        reviews = list(pool.map(lambda p: gh("api", "--paginate", f"repos/{at}/pulls/{p['number']}/reviews?per_page=100"), pulls))
    for p, found in zip(pulls, reviews):
        for r in found:
            if bot(r.get("user")) or not clean(r.get("body")):
                continue
            n = p["number"]
            unit(f"{repo}/pull/{n}#pullrequestreview-{r['id']}", None, f"{repo} PR #{n} のレビュー（{r['state']}）",
                 clean(r["body"]), local(r.get("submitted_at")), author=r["user"]["login"], related=[f"{repo}#{n}"],
                 url=r["html_url"])
            stats["reviews"] += 1

    for c in gh("api", "--paginate", f"repos/{at}/commits?per_page=100"):
        msg = clean(c["commit"]["message"])
        sha = c["sha"]
        m = re.search(r"\(#(\d+)\)\s*$", msg.split("\n", 1)[0])
        n = merge_of.get(sha) or (int(m.group(1)) if m and int(m.group(1)) in pr_text else None)
        if n is not None:
            bare = re.sub(r"\s*\(#\d+\)\s*$", "", msg.split("\n", 1)[0]) + ("\n" + msg.split("\n", 1)[1] if "\n" in msg else "")
            if SequenceMatcher(None, bare, pr_text[n]).ratio() >= 0.8:
                stats["commits_skipped_same_as_pr"] += 1
                continue
        login = (c.get("author") or {}).get("login")
        when = local(c["commit"]["author"]["date"])
        text = f"{repo} のコミット {sha[:7]}（{when[:10]}" + (f"、{login}" if login else "") + "）\n\n" + msg
        unit(f"{repo}/commit/{sha}", None, f"{repo} コミット {sha[:7]}: {msg.split(chr(10), 1)[0]}", text, when,
             author=login, related=[f"{repo}#{n}"] if n else None, url=c["html_url"])
        stats["commits"] += 1
    return out, stats


PR_REF = re.compile(r"PR\s*#?(\d+)((?:\s*[、,・と]\s*#?\d+)*)")


def link_prs(mem: Memory, repo: str, dry_run: bool) -> dict:
    """Tie records that name "PR #n" to the record of that pull request."""
    conn = mem.index.conn
    name = repo.split("/", 1)[1]
    subject = mem.resolve(repo, identifier=f"github-repo:{repo}")
    subject = subject["resolved"] if subject.get("tier") == "A" else None
    pr_id = {}
    for r in conn.execute("SELECT id, key FROM records WHERE key LIKE ? AND id NOT IN "
                          "(SELECT dst FROM links WHERE kind='supersedes')", (f"{NS}:{repo}/pull/%",)):
        m = re.fullmatch(rf"{re.escape(NS)}:{re.escape(repo)}/pull/(\d+)", r["key"])
        if m:
            pr_id[int(m.group(1))] = r["id"]
    have = {(r["src"], r["dst"]) for r in conn.execute("SELECT src, dst FROM links WHERE kind='related'")}
    # ties a person took back (annotate related --undo) are not made again
    have |= {(rid, d) for rid, ds in mem.index.annotations()["not_related"].items() for d in ds}
    # what looks like a repository name right before "PR" (past spaces and "の")
    named_before = re.compile(r"([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)\s*(?:の)?\s*$")
    found, added, samples = 0, 0, []
    rows = conn.execute("SELECT id, summary, body, subject, key FROM records WHERE key IS NULL OR key NOT LIKE ?", (f"{NS}:%",)).fetchall()
    for r in rows:
        text = (r["body"] or r["summary"] or "")
        nums = set()
        for m in PR_REF.finditer(text):
            tail = named_before.search(text[max(0, m.start() - 60):m.start()])
            named = tail.group(1) if tail else None
            if named and not re.search(r"[A-Za-z]", named):
                named = None  # a list mark or a number
            if named in (name, repo):
                ok = True
            elif named:
                ok = False  # another repository's
            else:
                ok = r["subject"] == subject
            if ok:
                nums.add(int(m.group(1)))
                nums.update(int(x) for x in re.findall(r"\d+", m.group(2)))
        for n in sorted(nums):
            if n not in pr_id:
                continue
            found += 1
            if (r["id"], pr_id[n]) in have:
                continue
            if len(samples) < 8:
                samples.append(f"{r['id']} → PR #{n}: {(r['summary'] or '')[:60]}")
            if not dry_run:
                mem.annotate_related(r["id"], pr_id[n], reason=f"本文に PR #{n} とある", by=AUTHOR)
            added += 1
    return {"refs": found, "added": added, "samples": samples}
