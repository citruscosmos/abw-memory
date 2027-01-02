"""Cutting documents into chunks that keep their headings (shared by the abw and docs adapters)."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

MIN_CHARS = 8
ITEM = re.compile(r"^(?:[-*+]|\d+[.)])\s+")


class _Html(HTMLParser):
    """HTML as rough Markdown: headings become #, li becomes -, a block ends a line."""

    BLOCK = {"p", "div", "tr", "section", "article", "table", "ul", "ol", "br", "dd", "dt", "pre", "blockquote"}

    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "svg"):
            self.skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in ("td", "th"):
            self.out.append(" | ")
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "svg"):
            self.skip = max(0, self.skip - 1)
        elif re.fullmatch(r"h[1-6]", tag) or tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(re.sub(r"\s+", " ", data))


def read_text(path: Path) -> str:
    """The text of a document: HTML as rough Markdown, front matter and HTML comments left out."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix in (".html", ".htm"):
        p = _Html()
        p.feed(raw)
        lines = [ln.strip() for ln in "".join(p.out).split("\n")]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    raw = re.sub(r"\A---\n.*?\n---\n", "", raw, flags=re.S)
    return re.sub(r"<!--.*?-->", "", raw, flags=re.S)


class Lines:
    """Line numbers of the chunks of a Markdown file. Ask in the order of the file: a text that stands in it
    more than once is looked for after the chunk before."""

    def __init__(self, raw: str):
        blank = lambda m: "\n" * m.group().count("\n")  # noqa: E731  (what read_text leaves out, lines kept)
        raw = re.sub(r"<!--.*?-->", blank, re.sub(r"\A---\n.*?\n---\n", blank, raw, flags=re.S), flags=re.S)
        self.lines = [(n, ln.strip()) for n, ln in enumerate(raw.split("\n"), 1) if ln.strip()]
        self.at = 0

    def of(self, body: str) -> int | None:
        want = [ln.strip() for ln in body.split("\n") if ln.strip()]
        for k in (len(want), 1):  # the whole chunk; else its first line
            for i in (*range(self.at, len(self.lines)), *range(self.at)):
                if self.lines[i][1] == want[0] and [s for _, s in self.lines[i:i + k]] == want[:k]:
                    self.at = i + k
                    return self.lines[i][0]
        return None


def title_of(path: Path, text: str) -> str:
    m = re.search(r"^#\s+(.+)$", text, re.M)
    if m and path.name not in ("decisions.md", "AGENTS.md"):
        return m.group(1).strip()
    return path.name


def sections(text: str):
    """(headings from the top, lines) in order. Before the first heading the headings are empty."""
    path: list[tuple[int, str]] = []
    lines: list[str] = []
    fence = False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fence = not fence
        m = None if fence else re.match(r"^(#{1,6})\s+(.*)", line)
        if m:
            if lines:
                yield [h for _, h in path], lines
            lines = []
            level = len(m.group(1))
            path = [p for p in path if p[0] < level] + [(level, m.group(2).strip())]
        else:
            lines.append(line)
    if lines:
        yield [h for _, h in path], lines


def blocks(lines: list[str]) -> list[str]:
    """A section as blocks: list items (with what is indented under them), paragraphs, tables, code fences."""
    out: list[str] = []
    cur: list[str] = []
    kind = None
    fence = False

    def flush():
        nonlocal cur, kind
        if cur and "".join(cur).strip():
            out.append("\n".join(cur).strip("\n"))
        cur, kind = [], None

    for line in lines:
        if fence:
            cur.append(line)
            if line.lstrip().startswith("```"):
                fence = False
                flush()
            continue
        if line.lstrip().startswith("```"):
            flush()
            cur, kind, fence = [line], "code", True
            continue
        if not line.strip():
            if kind in ("para", "table"):
                flush()
            elif kind == "item":
                cur.append(line)  # an empty line inside an item: indented text after it still belongs
            continue
        indented = line[:1] in (" ", "\t")
        if ITEM.match(line):
            flush()
            cur, kind = [line], "item"
        elif kind == "item" and (indented or (cur and cur[-1].strip())):
            cur.append(line)
        elif line.lstrip().startswith("|"):
            if kind != "table":
                flush()
                kind = "table"
            cur.append(line)
        else:
            if kind != "para":
                flush()
                kind = "para"
            cur.append(line)
    flush()
    return [re.sub(r"\n\s*\n", "\n", b).rstrip() for b in out]


def pack(bs: list[str], limit: int) -> list[str]:
    """Join following blocks up to ``limit`` characters; a longer block is cut at line ends."""
    out: list[str] = []
    cur = ""
    for b in bs:
        parts = [b]
        if len(b) > limit:
            parts, buf = [], ""
            for ln in b.split("\n"):
                if buf and len(buf) + len(ln) + 1 > limit:
                    parts.append(buf)
                    buf = ""
                buf = (buf + "\n" + ln) if buf else ln
            if buf:
                parts.append(buf)
        for p in parts:
            if cur and len(cur) + len(p) + 1 > limit:
                out.append(cur)
                cur = ""
            cur = (cur + "\n" + p) if cur else p
    if cur:
        out.append(cur)
    return out


def flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class Names:
    """Ledger names found in a text: strong names decide the entity, weak ones stay open mentions."""

    def __init__(self, mem):
        rows = mem.index.conn.execute("SELECT entity_id, key, strength, raw FROM entity_keys").fetchall()
        self.strong = [(r["raw"], r["entity_id"]) for r in rows if r["strength"] in ("name", "alias")]
        self.weak = sorted({r["raw"] for r in rows if r["strength"] == "short"})
        self.found = mem.name_in_text

    def __call__(self, text: str) -> dict:
        return {"entities": sorted({eid for name, eid in self.strong if self.found(name, text)}),
                "mentions": [w for w in self.weak if self.found(w, text)]}
