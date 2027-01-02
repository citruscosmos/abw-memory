"""The work folders of an abw environment (https://github.com/citruscosmos/abw).

Brought in: AGENTS.md, .ai/decisions.md, .ai/log/, documents (.md, .html, .txt) under input/, work/ and
output/, and the knowledge pages of the environment. Left out: conversation records (.ai/sessions/),
repos/, work/tmp/, links, and .ai/status.md, which says how things stand now and is read in the work itself;
``status=True`` adds it, for a work that is about to be taken off the machine.

The group of a chunk is ``abw:<file>#<headings>``, with the owner of the environment (its git origin) as
the namespace. A changed chunk becomes a new record that supersedes the most similar old one of the same
section; what is deleted at the source stays in the memory.
"""

from __future__ import annotations

import datetime
import re
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

from ..store import MemoryError_
from .chunks import MIN_CHARS, Lines, Names, blocks, flat, pack, read_text, sections, title_of
from .dates import DATE, choose
from .pin import Pins

SKIP_DIRS = {"tmp", "repos", "sessions", "node_modules", ".git", "ui-snapshots", "__pycache__"}
TEXT_EXT = {".md", ".html", ".htm", ".txt"}
_DATE = re.compile(DATE)


def namespace_of(abw: Path) -> str | None:
    """owner/repository from the git origin of the abw root; None for a copy without git."""
    try:
        top = subprocess.run(["git", "-C", str(abw), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                             check=True).stdout.strip()
        if Path(top).resolve() != abw.resolve():
            return None  # the root lies inside another repository
        url = subprocess.run(["git", "-C", str(abw), "remote", "get-url", "origin"], capture_output=True, text=True,
                             check=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    m = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?$", url)
    return m.group(1) if m else None


def work_name(folder: str) -> str:
    return re.sub(r"^\d{4}-\d{2}-\d{2}_", "", folder)


def is_named(folder: str, works: list[str]) -> bool:
    return any(fnmatchcase(work_name(folder), w) for w in works)


def files_of(abw: Path, works: list[str], skip: list[str], status: bool, only_status: bool, folder: str | None = None):
    """(file, scope, kind); kind is decision | event | fact | reference | status. ``folder``: that work alone,
    without the knowledge pages."""
    if not (abw / "workspaces").is_dir():
        raise MemoryError_("not_abw", f"{abw} has no workspaces/ folder", "give the root of an abw environment")
    skip = [s.strip("/") for s in skip]
    for ws in sorted((abw / "workspaces").iterdir()):
        name = work_name(ws.name)
        if not ws.is_dir() or not is_named(ws.name, works) or folder not in (None, ws.name):
            continue
        scope = f"abw/{name}"
        if status or only_status:
            yield ws / ".ai" / "status.md", scope, "status"
        if only_status:
            continue
        yield ws / "AGENTS.md", scope, "reference"
        yield ws / ".ai" / "decisions.md", scope, "decision"
        for p in sorted((ws / ".ai" / "log").glob("*.md")):
            yield p, scope, "event"
        for top in ("input", "work", "output"):
            for p in sorted((ws / top).rglob("*")):
                rel = p.relative_to(ws).as_posix()
                if not p.is_file() or p.suffix.lower() not in TEXT_EXT or SKIP_DIRS & set(rel.split("/")[1:-1]):
                    continue
                if any(f"{name}/{rel}".startswith(s + "/") for s in skip):
                    continue
                yield p, scope, "reference"
    if not only_status and not folder:
        for p in sorted((abw / "knowledge").glob("*.md")):
            if p.name != "README.md":
                yield p, "abw/env", "fact"


def status_date(path: Path, text: str) -> str | None:
    """The day status.md was last changed: its last commit, else its own "日時:" line, else the newest date
    in it that is not in the future (the last resort, as it may be some other date)."""
    try:
        out = subprocess.run(["git", "-C", str(path.parent), "log", "-1", "--format=%cs", "--", path.name],
                             capture_output=True, text=True, check=True).stdout.strip()
        if out:
            return out
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    m = re.search(r"日時:\s*" + DATE, text)
    if m:
        return m.group(1)
    today = datetime.date.today().isoformat()
    return max((d for d in _DATE.findall(text) if d <= today), default=None)


def units(abw: Path, mem, *, works: list[str], skip: list[str] = (), limit: int = 600, status: bool = False,
          only_status: bool = False, folder: str | None = None):
    names = Names(mem)
    pins: dict[Path, Pins] = {}
    for path, scope, kind in files_of(abw, works, list(skip), status, only_status, folder):
        if not path.is_file() or path.is_symlink():  # a link may lead outside the work
            continue
        src = path.relative_to(abw).as_posix()
        text = read_text(path)
        title = title_of(path, text)
        named = _DATE.search(path.name)
        file_date = status_date(path, text) if kind == "status" else named.group(1) if named else None
        # the lines of HTML do not match the text made from it
        lines_of = Lines(path.read_text(encoding="utf-8", errors="replace")) if path.suffix == ".md" else None
        parts = path.relative_to(abw).parts
        top = abw.joinpath(*parts[:2]) if parts[0] == "workspaces" else abw  # a work is a repository of its own
        if top not in pins:
            pins[top] = Pins(top)
        prev, n = None, 0
        for heads, lines in sections(text):
            bs = blocks(lines)
            for body in bs if kind == "decision" else pack(bs, limit):  # one item is one decision
                one = flat(body)
                if len(one) < MIN_CHARS:
                    continue
                topics = [title] + [h for h in heads if h != title]
                ln = lines_of.of(body) if lines_of else None
                source = f"{src}#L{ln}" if ln else src
                if kind in ("decision", "event"):
                    date = choose(body, source)
                elif kind == "status":
                    date = file_date
                else:
                    m = _DATE.match(one.lstrip("*"))
                    date = m.group(1) if m else file_date
                head = f"{' › '.join(topics)}: " if kind in ("reference", "status") else ""
                # abw keeps things learned ("気づき") in the same list as decisions
                type_ = "fact" if kind == "status" or (kind == "decision" and "気づき" in one[:30]) else kind
                ref = f"{src}:{n}"
                n += 1
                yield {"group": f"abw:{src}#{' › '.join(heads)}", "ref": ref, "body": body, "summary": head + one,
                       "type": type_, "occurred_at": date, "scope": scope, "source": source,
                       "pin": pins[top].of(path.relative_to(top).as_posix(), ln), "topics": topics,
                       **names(one), "related": [prev] if prev else []}
                prev = ref
