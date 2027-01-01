"""Reading and writing the Markdown files, which are the source of truth."""

from __future__ import annotations

import fcntl
import io
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from ruamel.yaml import YAML

from .models import Entity, Record

_yaml = YAML()
_yaml.preserve_quotes = True
_yaml.width = 4096
_yaml.indent(mapping=2, sequence=4, offset=2)


class MemoryError_(Exception):
    """An error the caller can act on. ``hint`` says what to try instead."""

    def __init__(self, code: str, message: str, hint: str | None = None, data: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.hint, self.data = code, message, hint, data or {}

    def as_dict(self) -> dict:
        d = {"error": self.code, "message": self.message}
        if self.hint:
            d["try_instead"] = self.hint
        d.update(self.data)
        return d


def now_iso() -> str:
    tz = ZoneInfo(os.environ.get("AMEM_TZ", "Asia/Tokyo"))
    return datetime.now(tz).replace(microsecond=0).isoformat()


def split_front_matter(text: str) -> tuple[str, str]:
    if not text.startswith("---"):
        raise ValueError("no front matter (the file must start with '---')")
    lines = text.split("\n")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1 :]).lstrip("\n")
    raise ValueError("front matter is not closed with '---'")


def _plain(obj):
    """ruamel containers and scalars -> plain Python, dates -> ISO strings."""
    if isinstance(obj, dict):
        return {str(k): _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_plain(v) for v in obj]
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    return str(obj)


def parse(text: str) -> tuple[dict, str]:
    fm, body = split_front_matter(text)
    data = _yaml.load(fm) or {}
    if not isinstance(data, dict):
        raise ValueError("front matter is not a mapping")
    return _plain(data), body


def render(data: dict, body: str) -> str:
    buf = io.StringIO()
    _yaml.dump(data, buf)
    return f"---\n{buf.getvalue()}---\n\n{body.rstrip()}\n"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


class Store:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.records_dir = self.root / "records"
        self.entities_dir = self.root / "entities"
        self.journal_dir = self.root / "journal"
        self.index_dir = self.root / ".index"

    # -- layout -----------------------------------------------------------
    def init(self) -> None:
        for d in (self.records_dir, self.entities_dir, self.journal_dir, self.index_dir):
            d.mkdir(parents=True, exist_ok=True)
        gi = self.root / ".gitignore"
        if not gi.exists():
            gi.write_text(".index/\n", encoding="utf-8")

    def require(self) -> None:
        if not self.records_dir.is_dir() or not self.entities_dir.is_dir():
            raise MemoryError_(
                "not_initialized", f"{self.root} is not a memory directory", "run: amem --root <dir> init"
            )

    @contextmanager
    def lock(self):
        """One writer at a time across processes."""
        self.index_dir.mkdir(parents=True, exist_ok=True)
        with open(self.index_dir / "lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    # -- paths ------------------------------------------------------------
    def record_path(self, rid: str) -> Path:
        return self.records_dir / rid[:4] / rid[5:7] / f"{rid}.md"

    def entity_path(self, eid: str) -> Path:
        return self.entities_dir / f"{eid}.md"

    def record_files(self) -> list[Path]:
        return sorted(p for p in self.records_dir.rglob("*.md") if not p.name.startswith("."))

    def entity_files(self) -> list[Path]:
        return sorted(p for p in self.entities_dir.rglob("*.md") if not p.name.startswith("."))

    def rel(self, path: Path) -> str:
        return str(path.relative_to(self.root))

    # -- load -------------------------------------------------------------
    def load_record(self, path: Path) -> tuple[Record, str]:
        data, body = parse(path.read_text(encoding="utf-8"))
        return Record.model_validate(data), body

    def load_entity(self, path: Path) -> tuple[Entity, str]:
        data, body = parse(path.read_text(encoding="utf-8"))
        return Entity.model_validate(data), body

    def get_entity(self, eid: str) -> tuple[Entity, str]:
        path = self.entity_path(eid)
        if not path.exists():
            raise MemoryError_("unknown_entity", f"no entity with id '{eid}'", "run: amem resolve <name>")
        return self.load_entity(path)

    # -- save -------------------------------------------------------------
    def save_record(self, rec: Record, body: str) -> Path:
        path = self.record_path(rec.id)
        if path.exists():
            raise MemoryError_("record_exists", f"record '{rec.id}' already exists; records are never rewritten")
        data = rec.model_dump(exclude_none=True, exclude_defaults=False)
        data = {k: v for k, v in data.items() if v not in ([], None) or k in ("supersedes", "related")}
        for m in data.get("mentions", []):
            if not m.get("candidates"):
                m.pop("candidates", None)
            m.setdefault("id", None)
        _atomic_write(path, render(data, body))
        return path

    def save_entity(self, ent: Entity, body: str | None = None) -> Path:
        path = self.entity_path(ent.id)
        if body is None:
            body = parse(path.read_text(encoding="utf-8"))[1] if path.exists() else ""
        data = ent.model_dump(by_alias=True, exclude_none=True)
        keep_empty = ("aliases", "short_names")
        data = {k: v for k, v in data.items() if v not in ([], {}) or k in keep_empty}
        if data.get("sensitivity") == "none":
            del data["sensitivity"]
        _atomic_write(path, render(data, body))
        return path

    # -- journal ----------------------------------------------------------
    def journal(self, name: str, entry: dict) -> dict:
        return self.journal_all(name, [entry])[0]

    def journal_all(self, name: str, entries: list[dict]) -> list[dict]:
        """Entries that only make sense together: all of them are written, or none."""
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        entries = [{"at": now_iso(), **e} for e in entries]
        data = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries).encode()
        with open(self.journal_dir / f"{name}.jsonl", "ab", buffering=0) as f:
            size = f.seek(0, os.SEEK_END)
            try:
                if f.write(data) != len(data):
                    raise OSError(f"could not write all of {name}.jsonl")
            except BaseException:
                f.truncate(size)
                raise
        return entries

    def read_journal(self, name: str) -> list[dict]:
        path = self.journal_dir / f"{name}.jsonl"
        if not path.exists():
            return []
        return self.parse_journal(name, path.read_text(encoding="utf-8"))

    def parse_journal(self, name: str, text: str) -> list[dict]:
        out = []
        for n, line in enumerate(text.split("\n"), 1):
            if line.strip():
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    entry = None
                if not isinstance(entry, dict):
                    raise MemoryError_("bad_journal", f"{self.journal_dir / name}.jsonl, line {n} cannot be read",
                                       "after a git conflict, keep the lines of both sides and take out the marks (<<<<<<<, =======, "
                                       ">>>>>>>); a line that was cut off can be taken out")
                out.append(entry)
        return out


def describe_validation(err: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in err.errors())
