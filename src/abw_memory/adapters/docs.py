"""Document files of a repository on GitHub, read from a local clone.

Which files: ``[docs."owner/repo"] paths`` in sources.toml. Links and folders named refs/ are left out, and
so are sections that only list references. Pull requests, issues and commits come from the github adapter.

- Namespace ``github.com``; the group is ``<owner>/<repo>/blob/<path>#<headings>``.
- Date: file name (YYYYMMDD or YYYY-MM-DD) or front matter (date, created); a date at the head of the chunk
  or its heading comes first; else the last commit of the file, meaning "it said so on that day".
- Front matter such as id, status and dates is kept as one line at the head of the first chunk.
- canonical: for a repository that was copied into another, leave out files that are the same there (apart
  from ``moved_paths``) and chunks whose every line is found there.
"""

from __future__ import annotations

import re
import subprocess
from collections import Counter
from pathlib import Path

from ..store import MemoryError_
from .chunks import MIN_CHARS, Names, blocks, flat, pack, read_text, sections, title_of

NS = "github.com"
META = ("id", "status", "date", "created", "closed", "closed_by", "decided_by", "supersedes", "superseded_by", "source")
ISO = re.compile(r"(20\d{2}-\d{2}-\d{2})")
REFERENCE_LISTS = ("引用文献", "参考文献", "References", "Bibliography")


def git(repo: Path, *args) -> str:
    try:
        return subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=off", *args], capture_output=True,
                              text=True, check=True).stdout
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        raise MemoryError_("git_failed", f"git {args[0]} failed in {repo}", "give a local clone with at least one commit") from e


def files_of(repo: Path, paths: list[str]) -> list[str]:
    pats = [re.compile(p) for p in paths]
    out = []
    for f in git(repo, "ls-files", "-z").split("\0"):
        p = repo / f
        if f and any(r.fullmatch(f) for r in pats) and p.is_file() and not p.is_symlink() and "/refs/" not in f:
            out.append(f)
    return out


def front(raw: str) -> dict:
    m = re.match(r"\A---\n(.*?)\n---\n", raw, re.S)
    out = {}
    for ln in m.group(1).split("\n") if m else []:
        k, _, v = ln.partition(":")
        v = v.strip().strip('"')
        if v and v != "[]":
            out[k.strip()] = v
    return out


class Canonical:
    def __init__(self, repo: Path, moved_paths: str | None):
        self.moved = re.compile(moved_paths) if moved_paths else None
        self.by_name: dict[str, list[list[str]]] = {}
        self.lines: set[str] = set()
        for f in git(repo, "ls-files", "-z").split("\0"):
            p = repo / f
            if f and p.is_file() and not p.is_symlink() and p.suffix in (".md", ".yaml"):
                ls = self._norm(p.read_text(encoding="utf-8"))
                self.by_name.setdefault(p.name, []).append(ls)
                self.lines.update(ls)

    def _norm(self, text: str) -> list[str]:
        lines = (self.moved.sub("<path>", ln) if self.moved else ln for ln in text.split("\n"))
        return [s for s in (flat(ln) for ln in lines) if s]

    def same_file(self, name: str, text: str) -> bool:
        return self._norm(text) in self.by_name.get(name, [])

    def has(self, body: str) -> bool:
        return all(ln in self.lines for ln in self._norm(body))


def date_in_name(name: str) -> str | None:
    m = re.match(r"(20\d{2})-?(\d{2})-?(\d{2})[_-]", name)
    return "-".join(m.groups()) if m else None


def units(name: str, repo: Path, mem, *, paths: list[str], canonical: Canonical | None = None, limit: int = 600,
          stats: Counter | None = None):
    stats = stats if stats is not None else Counter()
    names = Names(mem)
    res = mem.resolve(name, identifier=f"github-repo:{name}")
    subject = res["resolved"] if res.get("tier") == "A" else None
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    for f in files_of(repo, paths):
        path = repo / f
        raw = path.read_text(encoding="utf-8")
        if canonical and canonical.same_file(path.name, raw):
            stats["files_same_as_canonical"] += 1
            continue
        stats["files"] += 1
        meta = front(raw)
        if path.suffix == ".md":
            text = read_text(path)
            secs = list(sections(text))
            title = title_of(path, text)
        else:
            secs, title = [([], raw.split("\n"))], path.name
        if title in ("README.md", "AGENTS.md", "decisions.md") or path.name in ("index.md", "README.md"):
            title = f"{f}（{title}）" if title != path.name else f
        elif title == path.name and meta.get("title"):
            title = f"{meta.get('id', path.stem)} {meta['title']}"
        changed = git(repo, "log", "-1", "--format=%cs", "--", f).strip()
        meta_date = next((ISO.search(meta[k]).group(1) for k in ("date", "created") if ISO.search(meta.get(k, ""))), None)
        file_date = date_in_name(path.name) or meta_date
        head_line = "、".join(f"{k}: {meta[k]}" for k in META if k in meta)
        line_no: dict[str, int] = {}
        for i, ln in enumerate(raw.split("\n"), 1):
            line_no.setdefault(ln.strip(), i)
        decision = path.name == "decisions.md" or "/decisions/" in f"/{f}" or "/adr/" in f"/{f}"
        kind = "decision" if decision else "event" if "/.ai/log/" in f"/{f}" else "reference"
        prev, n = None, 0
        for heads, lines in secs:
            if heads and heads[-1].strip("* ") in REFERENCE_LISTS:
                stats["reference_lists_skipped"] += 1
                continue
            bs = blocks(lines)
            for body in bs if path.name == "decisions.md" else pack(bs, limit):
                one = flat(body)
                if len(one) < MIN_CHARS or not re.search(r"\w", one):
                    continue
                if canonical and canonical.has(body):
                    stats["chunks_in_canonical"] += 1
                    continue
                ln = line_no.get(body.split("\n")[0].strip())
                if head_line and n == 0:
                    body = f"（{head_line}）\n{body}"
                topics = [title] + [h for h in heads if h != title]
                own = re.match(r"[-*\s]*" + ISO.pattern, one) or (ISO.match(heads[-1]) if heads else None)
                date = own.group(1) if own and own.group(1) <= changed else file_date or changed
                ref = f"{f}:{n}"
                n += 1
                yield {"group": f"{name}/blob/{f}#{' › '.join(heads)}", "ref": ref, "body": body,
                       "summary": f"{' › '.join(topics)}: {one}", "type": kind, "occurred_at": date,
                       "scope": f"github/{name}",
                       "source": f"https://github.com/{name}/blob/{branch}/{f}" + (f"#L{ln}" if ln else ""),
                       "topics": topics, "subject": subject, **names(one), "related": [prev] if prev else []}
                prev = ref
