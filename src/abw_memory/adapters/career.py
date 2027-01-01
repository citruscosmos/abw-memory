"""A person's career (projects, achievements, skills, certifications, own works) from one TOML file.

Whose career may come in: ``[career] people`` in sources.toml. A sample and an empty form are in
examples/career/. Word or PDF files are not read: write them over into this form first.

- Every item has a ``slug`` that stays the same: the key is ``<person>/<kind>/<slug>`` (namespace ``career``),
  so an edited text replaces the record of that item and the order in the file does not matter.
- A record tells its period in the text, and is dated by its beginning (an achievement: its own date, if any).
- ``topics`` are taken as written; changing only them also makes a new record (``by_topics``).
- ``public_text`` makes a second record (``<key>/public``) that holds this text and nothing else of the item,
  with ``public_topics``: so the whole of the item need not go out when only a part may.
- ``company_real`` and ``client_real`` never get into a record. A text that holds one of them is an error.
- An item that is no longer in the file stays in memory and is reported; ``withdrawn = true`` takes it back.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

from .. import normalize as nz
from ..store import MemoryError_, describe_validation
from .chunks import Names

NS = "career"
WITHDRAWN = "取り下げ"
PUBLIC = "外向けの文"
MONTH = r"^\d{4}(-(0[1-9]|1[0-2])(-(0[1-9]|[12]\d|3[01]))?)?$"
COMPANY_FORMS = re.compile(r"(株式|有限|合同|合資|合名)会社|[(（][株有同][)）]|[㈱㈲]|"
                           r"([\s,]+(inc|incorporated|co|corp|corporation|company|ltd|limited|llc|k\.?k|gmbh)\b\.?)+$", re.I)


def _text(v):
    """An empty field of the form counts as left out; a TOML date is taken as its text."""
    if hasattr(v, "isoformat"):
        v = v.isoformat()
    return (v.strip() or None) if isinstance(v, str) else v


Text = Annotated[str | None, BeforeValidator(_text)]
Month = Annotated[str | None, Field(pattern=MONTH), BeforeValidator(_text)]
Slug = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]*$")]


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    slug: Slug
    topics: list[str] = []
    public_text: Text = None
    public_topics: list[str] = []
    withdrawn: bool = False

    @model_validator(mode="after")
    def _public(self):
        if self.public_topics and not self.public_text:
            raise ValueError(f"{self.slug}: public_topics needs a public_text")
        if self.public_text and (both := sorted(set(self.topics) & set(self.public_topics))):
            raise ValueError(f"{self.slug}: '{both[0]}' is in topics and in public_topics; in topics it would mark the whole item")
        return self


class Named(Item):
    name: str = Field(min_length=1)


class Period(Named):
    start: Month = None
    end: Month = None
    ongoing: bool = False

    @model_validator(mode="after")
    def _period(self):
        if self.ongoing and self.end:
            raise ValueError("give either end or ongoing = true")
        if self.start and self.end and self.end[:len(self.start)] < self.start[:len(self.end)]:
            raise ValueError(f"end ({self.end}) is before start ({self.start})")
        return self

    def period(self) -> str:
        if not (self.start or self.end or self.ongoing):
            return ""
        last = "現在" if self.ongoing else self.end or "（終わりは不明）"
        return f"{self.start or '（始まりは不明）'}〜{last}"

    def title(self) -> str:
        return self.name + (f"（{self.period()}）" if self.period() else "")


class Achievement(Item):
    text: str = Field(min_length=1)
    date: Month = None


class Project(Period):
    company: Text = None
    company_real: Text = None
    client: Text = None
    client_real: Text = None
    field: Text = None
    overview: Text = None
    phases: list[str] = []
    duties: Text = None
    role: Text = None
    team: Text = None
    languages: list[str] = []
    os: list[str] = []
    devices: list[str] = []
    tools: list[str] = []
    achievements: list[Achievement] = []


class Skill(Period):
    experience: Text = None
    level: Text = None
    scale: Text = None


class Certification(Named):
    acquired: Month = None


class Work(Period):
    overview: Text = None
    url: Text = None
    languages: list[str] = []
    os: list[str] = []
    devices: list[str] = []
    tools: list[str] = []


class Career(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    person: str = Field(min_length=1)
    skill_scale: Text = None
    real_aliases: list[str] = []
    projects: list[Project] = []
    skills: list[Skill] = []
    certifications: list[Certification] = []
    works: list[Work] = []

    @model_validator(mode="after")
    def _slugs(self):
        groups = [(k, getattr(self, k)) for k in ("projects", "skills", "certifications", "works")]
        groups += [(f"projects/{p.slug}/achievements", p.achievements) for p in self.projects]
        for where, items in groups:
            slugs = [i.slug for i in items]
            if twice := sorted({s for s in slugs if slugs.count(s) > 1}):
                raise ValueError(f"{where}: the slug '{twice[0]}' is used twice")
        for s in self.skills:
            if s.level and not (s.scale or self.skill_scale):
                raise ValueError(f"skills/{s.slug}: level needs a scale (scale here, or skill_scale for all)")
        return self


def load(path: Path) -> Career:
    try:
        return Career.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError) as e:
        raise MemoryError_("no_file", f"cannot read {path}: {e}") from e
    except tomllib.TOMLDecodeError as e:
        raise MemoryError_("bad_career", f"{path}: {e}", 'write texts, numbers and months in quotes, e.g. start = "2024-04"') from e
    except ValidationError as e:
        raise MemoryError_("bad_career", f"{path}: {describe_validation(e)}",
                           "write texts, numbers and months in quotes; take out the [[…]] blocks you do not use; see examples/career/") from e


LABELS = (("company", "所属"), ("client", "顧客"), ("field", "分野"), ("phases", "工程"), ("duties", "担当"), ("role", "立場"),
          ("team", "規模"), ("languages", "言語"), ("os", "OS"), ("devices", "機器"), ("tools", "道具"), ("url", "公開先"))


def _details(item) -> str:
    """The fields of an item that are filled in, one a line."""
    lines = []
    for name, label in LABELS:
        if v := getattr(item, name, None):
            lines.append(f"- {label}: {'、'.join(v) if isinstance(v, list) else v}")
    return "\n".join(lines)


def units(career: Career, mem, *, source: str) -> list[dict]:
    """One unit for each item. Withdrawn items come out only if memory holds them."""
    names = Names(mem)
    out: list[dict] = []

    def put(ref: str, kind: str, item, head: str, *parts, type_: str, at=None, until=None, related=()):
        whole = "\n\n".join(p for p in (head, *parts) if p)
        one(ref, item.withdrawn, whole, [kind, *item.topics], type_, at, until, related)
        # Without a public text any more, the one in memory is taken back: it must not stay out there unseen.
        text = item.public_text or ""
        one(f"{ref}/public", item.withdrawn or not text, text, [kind, PUBLIC, *item.public_topics], type_, at, until, [ref])

    def one(ref, withdrawn, body, topics, type_, at, until, related):
        u = {"key": f"{career.person}/{ref}", "ref": ref, "scope": career.person.replace("person/", "career/", 1),
             "source": f"{source}#{ref}", "subject": career.person, "by_topics": True}
        if withdrawn:
            if mem.index.conn.execute("SELECT 1 FROM records WHERE key=?", (f"{NS}:{u['key']}",)).fetchone():
                # Only the slug: a text taken back because it was wrong must not be found again.
                text = f"{WITHDRAWN}: {topics[0]} {ref}"
                out.append({**u, "type": "event", "summary": text, "body": text, "topics": [topics[0], WITHDRAWN]})
            return
        out.append({**u, "type": type_, "summary": body.split("\n\n")[0], "body": body, "occurred_at": at, "occurred_until": until,
                    "topics": topics, "related": list(related), **names(body)})

    for p in career.projects:
        ref = f"projects/{p.slug}"
        put(ref, "案件", p, f"案件: {p.title()}", p.overview, _details(p), type_="event", at=p.start, until=p.end)
        for a in p.achievements:
            a = a.model_copy(update={"withdrawn": a.withdrawn or p.withdrawn})
            put(f"{ref}/achievements/{a.slug}", "実績", a, f"実績: {a.text}", f"案件: {p.title()}", f"実績の時期: {a.date}" if a.date else "",
                type_="event", at=a.date or p.start, until=None if a.date else p.end, related=[ref])
    for s in career.skills:
        level = f"- 自己評価: {s.level}（物差し: {s.scale or career.skill_scale}）" if s.level else ""
        put(f"skills/{s.slug}", "スキル", s, f"スキル: {s.title()}",
            "\n".join(x for x in (f"- 経験: {s.experience}" if s.experience else "", level) if x),
            type_="fact", at=s.start, until=s.end)
    for c in career.certifications:
        put(f"certifications/{c.slug}", "資格", c, f"資格: {c.name}" + (f"（{c.acquired} 取得）" if c.acquired else ""),
            type_="event", at=c.acquired)
    for w in career.works:
        put(f"works/{w.slug}", "開発物", w, f"個人の開発物: {w.title()}", w.overview, _details(w), type_="event", at=w.start, until=w.end)
    return out


def real_names(career: Career) -> dict[str, str]:
    """Where the file gives a real name -> that name."""
    return {f"projects/{p.slug} {f}": getattr(p, f) for p in career.projects
            for f in ("company_real", "client_real") if getattr(p, f)}


def _holds(text: str, name: str) -> bool:
    """Stricter than ledger names: 'Foo Bar' is also found in 'foo-bar-printer' (a slug) and 'FooBar'."""
    if any(nz.is_cjk(ch) for ch in name):
        return nz.key(name) in nz.key(text)
    words = r"[\W_]*".join(re.escape(w) for w in re.findall(r"[a-z0-9]+", nz.fold(name)))
    return bool(words and re.search(rf"(?<![a-z0-9]){words}(?![a-z0-9])", nz.fold(text)))


def _place(career: Career, ref: str, names: set[str]) -> str:
    """Where in the file, by number when the slug itself holds the name."""
    if not any(_holds(ref, n) for n in names):
        return ref
    kind, slug = re.match(r"(\w+)/([a-z0-9-]+)", ref).groups()
    n = [i.slug for i in getattr(career, kind)].index(slug) + 1
    rest = ref[len(kind) + 1 + len(slug):]
    return f"{kind}[{n}]" + (rest if not any(_holds(rest, x) for x in names) else " (the slug of an achievement)")


def check_real_names(career: Career, us: list[dict]) -> None:
    """No real name in anything that is written. The message says where, not the name."""
    aliases = {f"real_aliases[{i}]": n.strip() for i, n in enumerate(career.real_aliases, 1) if n.strip()}
    for where, name in {**real_names(career), **aliases}.items():
        forms = {name} | {n for n in [COMPANY_FORMS.sub("", name).strip()] if len(n) > 1}
        for u in us:
            text = "\n".join([u["key"], u["source"], u["summary"], u["body"], *u["topics"]])
            if any(_holds(text, n) for n in forms):
                raise MemoryError_("real_name", f"{_place(career, u['ref'], forms)} holds the name given as {_place(career, where, forms)}",
                                   "use the name meant for others in every text, slug and topic")


def gone(career: Career, us: list[dict], mem) -> list[dict]:
    """Items of this person that memory holds as current but the file no longer has, with the topics given to them."""
    prefix = f"{NS}:{career.person}/"
    here = {f"{NS}:{u['key']}" for u in us}
    rows = mem.index.conn.execute(
        "SELECT key, topics FROM records WHERE substr(key, 1, ?) = ? AND id NOT IN (SELECT dst FROM links WHERE kind='supersedes') "
        "ORDER BY key", (len(prefix), prefix))
    return [{"ref": r["key"][len(prefix):], "topics": [t for t in r["topics"].split(" › ")[1:] if t != PUBLIC]}
            for r in rows if r["key"] not in here and WITHDRAWN not in r["topics"].split(" › ")]
