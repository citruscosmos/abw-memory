"""The SQLite index. Everything here can be rebuilt from the Markdown files."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import os
import sqlite3
import sys
from pathlib import Path

from pydantic import ValidationError

from . import normalize as nz
from .models import Entity, Record
from .store import Store, describe_validation

SCHEMA_VERSION = "7"

_SCHEMA = """
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE files(path TEXT PRIMARY KEY, kind TEXT, id TEXT, mtime_ns INTEGER, size INTEGER, error TEXT);
CREATE TABLE records(
  id TEXT PRIMARY KEY, path TEXT, type TEXT, summary TEXT, occurred_at TEXT, recorded_at TEXT,
  sort_at TEXT, subject TEXT, scope TEXT, origin TEXT, trust TEXT, standing TEXT, valid_until TEXT,
  sensitivity TEXT, source TEXT, author TEXT, content_hash TEXT, body TEXT, seq TEXT, topics TEXT, key TEXT, pin TEXT);
CREATE INDEX records_hash ON records(content_hash);
CREATE INDEX records_key ON records(key);
CREATE TABLE record_entities(record_id TEXT, entity_id TEXT, role TEXT);
CREATE INDEX re_entity ON record_entities(entity_id);
CREATE INDEX re_record ON record_entities(record_id);
CREATE TABLE mentions(record_id TEXT, text TEXT, entity_id TEXT, candidates TEXT);
CREATE TABLE links(src TEXT, dst TEXT, kind TEXT);
CREATE INDEX links_dst ON links(dst, kind);
CREATE INDEX links_src ON links(src, kind);
CREATE TABLE entities(
  id TEXT PRIMARY KEY, path TEXT, type TEXT, kind TEXT, name TEXT, description TEXT, status TEXT,
  merged_into TEXT, scope TEXT, sensitivity TEXT, data TEXT);
CREATE TABLE entity_keys(entity_id TEXT, key TEXT, strength TEXT, raw TEXT);
CREATE INDEX ek_key ON entity_keys(key);
CREATE INDEX ek_entity ON entity_keys(entity_id);
CREATE TABLE entity_scoped(entity_id TEXT, key TEXT, scope TEXT, raw TEXT);
CREATE INDEX es_key ON entity_scoped(key);
CREATE TABLE entity_identifiers(entity_id TEXT, kind TEXT, value TEXT);
CREATE INDEX ei_value ON entity_identifiers(value);
CREATE TABLE entity_rel(src TEXT, dst TEXT, kind TEXT);
CREATE INDEX er_dst ON entity_rel(dst);
CREATE VIRTUAL TABLE rec_fts USING fts5(id UNINDEXED, bi, uni, tokenize='unicode61');
"""

MAX_MERGE_HOPS = 5


def content_hash(rec: Record, body: str) -> str:
    """Same content written twice (for example by a retried call) gets the same hash."""
    parts = [rec.type, nz.fold(rec.summary), rec.subject or "", rec.occurred_at or "", rec.scope, nz.fold(body)]
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


class Index:
    def __init__(self, store: Store):
        self.store = store
        self.path = store.index_dir / "memory.db"
        self._conn: sqlite3.Connection | None = None
        self._overlay: dict | None = None
        self._ann: dict | None = None

    # -- connection -------------------------------------------------------
    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            if not self.path.exists() or not self._schema_ok(self.path):
                self.rebuild()
            self._conn = self._open(self.path)
        return self._conn

    @staticmethod
    def _open(path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    def _schema_ok(self, path: Path) -> bool:
        try:
            conn = self._open(path)
            row = conn.execute("SELECT v FROM meta WHERE k='schema'").fetchone()
            conn.close()
            return bool(row) and row["v"] == SCHEMA_VERSION
        except sqlite3.Error:
            return False

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # -- build ------------------------------------------------------------
    def rebuild(self) -> dict:
        """Build a fresh index in a side file, then swap it in."""
        self.close()
        self._overlay = None
        self._ann = None
        self.store.index_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".db.new-{os.getpid()}")  # two commands may find out at once that it is needed
        tmp.unlink(missing_ok=True)
        try:
            return self._build(tmp)
        finally:
            tmp.unlink(missing_ok=True)

    def _build(self, tmp: Path) -> dict:
        conn = self._open(tmp)
        conn.executescript(_SCHEMA)
        conn.execute("INSERT INTO meta VALUES('schema', ?)", (SCHEMA_VERSION,))
        journals = self._read_journals()
        n_ent = n_rec = n_err = 0
        for p in self.store.entity_files():
            ok = self._index_file(conn, p, "entity")
            n_ent += ok
            n_err += not ok
        for p in self.store.record_files():
            ok = self._index_file(conn, p, "record")
            n_rec += ok
            n_err += not ok
        self._keep_journals(conn, journals)
        conn.commit()
        conn.close()
        os.replace(tmp, self.path)
        return {"entities": n_ent, "records": n_rec, "errors": n_err}

    def sync(self) -> dict:
        """Pick up files that were added, edited or removed outside the tool, and journal lines that came in
        some other way than through this index (a git pull, a run that stopped half way)."""
        conn = self.conn
        decided = self._journal_changes(conn)  # before the files: what is read below uses the new lines
        known = {r["path"]: r for r in conn.execute("SELECT * FROM files")}
        # Reading a record again in place takes about 7 times as long as in a fresh index.
        if decided is not None and (decided[0] is None or len(decided[0]) * 7 > max(len(known), 1000)):
            if len(known) > 1000:
                print("amem: many records changed in the journals; making the index again", file=sys.stderr)
            self.rebuild()
            return {"changed": len(known), "removed": 0}
        seen: set[str] = set()
        touched: set[str] = set()
        changed = 0
        for kind, base in (("entity", self.store.entities_dir), ("record", self.store.records_dir)):
            for rel, st in self._scan(base):
                seen.add(rel)
                row = known.get(rel)
                if row and row["mtime_ns"] == st.st_mtime_ns and row["size"] == st.st_size:
                    continue
                self._drop_file(conn, rel)
                self._index_file(conn, self.store.root / rel, kind)
                changed += 1
                if kind == "entity" and row and row["id"]:
                    touched.add(row["id"])
        removed = [rel for rel in known if rel not in seen]
        for rel in removed:
            self._drop_file(conn, rel)
        for eid in touched:
            self.refresh_records_of(eid, commit=False)
        if decided is not None:
            self._reread(conn, decided[0])
            self._keep_journals(conn, decided[1])
        conn.commit()
        return {"changed": changed, "removed": len(removed)}

    # Journals whose lines change what the index says of a record. The index keeps the text it was made from.
    _JOURNALS = ("annotations", "links")

    def _read_journals(self) -> dict[str, tuple[str, str]]:
        """name -> (size and time of the file, its text). Read before the records: a line written meanwhile
        then counts as not seen yet."""
        out = {}
        for name in self._JOURNALS:
            path = self.store.journal_dir / f"{name}.jsonl"
            out[name] = (self._stamp(path), path.read_text(encoding="utf-8")) if path.exists() else ("", "")
        return out

    @staticmethod
    def _stamp(path: Path) -> str:
        if not path.exists():
            return ""
        st = path.stat()
        return f"{st.st_size}:{st.st_mtime_ns}"

    @staticmethod
    def _keep_journals(conn: sqlite3.Connection, journals: dict[str, tuple[str, str]]) -> None:
        for name, (stamp, text) in journals.items():
            conn.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (f"journal:{name}", text))
            conn.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (f"journal-stamp:{name}", stamp))

    def _journal_changes(self, conn: sqlite3.Connection) -> tuple[set[str] | None, dict] | None:
        """(records whose journal lines changed since the index was made; None: any of them, the journals as
        read). None alone: nothing changed."""
        kept = {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM meta WHERE k LIKE 'journal-stamp:%'")}
        if all(kept.get(f"journal-stamp:{n}") == self._stamp(self.store.journal_dir / f"{n}.jsonl") for n in self._JOURNALS):
            return None
        self._overlay = None
        self._ann = None
        journals = self._read_journals()
        out: set[str] = set()
        for name, (_, text) in journals.items():
            row = conn.execute("SELECT v FROM meta WHERE k=?", (f"journal:{name}",)).fetchone()
            if row is None:  # an index made before the journals were kept
                return None, journals
            # The last line on a record decides, so everything after the first difference counts, on both sides.
            new, old = self.store.parse_journal(name, text), self.store.parse_journal(name, row["v"])
            n = next((i for i, (a, b) in enumerate(zip(new, old)) if a != b), min(len(new), len(old)))
            for e in new[n:] + old[n:]:
                if "record" not in e:  # a rule for a scope
                    return None, journals
                out |= {e[k] for k in ("record", "other") if e.get(k)}
        return out, journals

    def _reread(self, conn: sqlite3.Connection, rids) -> None:
        for rid in rids:
            row = conn.execute("SELECT path FROM records WHERE id=?", (rid,)).fetchone()
            if row:
                self._drop_file(conn, row["path"])
                self._index_file(conn, self.store.root / row["path"], "record")

    def _scan(self, base: Path) -> list[tuple[str, os.stat_result]]:
        """(path relative to the memory root, stat) of every .md file under ``base``. Plain strings and scandir:
        with thousands of records, building Path objects took most of the time of opening the memory."""
        root = str(self.store.root)
        out, stack = [], [str(base)]
        while stack:
            d = stack.pop()
            try:
                it = os.scandir(d)
            except FileNotFoundError:
                continue
            with it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif e.name.endswith(".md") and not e.name.startswith("."):
                        out.append((os.path.relpath(e.path, root) if not e.path.startswith(root + os.sep)
                                    else e.path[len(root) + 1:], e.stat()))
        return sorted(out)

    def _drop_file(self, conn: sqlite3.Connection, rel: str) -> None:
        row = conn.execute("SELECT kind, id FROM files WHERE path=?", (rel,)).fetchone()
        if row and row["id"]:
            if row["kind"] == "record":
                for t, c in (("records", "id"), ("record_entities", "record_id"), ("mentions", "record_id"),
                             ("links", "src"), ("rec_fts", "id")):
                    conn.execute(f"DELETE FROM {t} WHERE {c}=?", (row["id"],))
            else:
                for t, c in (("entities", "id"), ("entity_keys", "entity_id"),
                             ("entity_identifiers", "entity_id"), ("entity_rel", "src"),
                             ("entity_scoped", "entity_id")):
                    conn.execute(f"DELETE FROM {t} WHERE {c}=?", (row["id"],))
        conn.execute("DELETE FROM files WHERE path=?", (rel,))

    def _index_file(self, conn: sqlite3.Connection, path: Path, kind: str) -> bool:
        rel = self.store.rel(path)
        st = path.stat()
        try:
            if kind == "entity":
                ent, _ = self.store.load_entity(path)
                expected = self.store.entity_path(ent.id)
                if expected != path:
                    raise ValueError(f"id '{ent.id}' does not match the file path")
                self._insert_entity(conn, ent, rel)
                ident = ent.id
            else:
                rec, body = self.store.load_record(path)
                if path.stem != rec.id:
                    raise ValueError(f"id '{rec.id}' does not match the file name")
                self._insert_record(conn, rec, body, rel)
                ident = rec.id
            err = None
        except ValidationError as e:
            ident, err = None, describe_validation(e)
        except Exception as e:  # malformed YAML and the like: keep going, report in lint
            ident, err = None, f"{type(e).__name__}: {e}"
        conn.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?)",
                     (rel, kind, ident, st.st_mtime_ns, st.st_size, err))
        return err is None

    def _insert_entity(self, conn: sqlite3.Connection, e: Entity, rel: str) -> None:
        conn.execute("INSERT INTO entities VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (e.id, rel, e.type, e.kind, e.name, e.description, e.status, e.merged_into, e.scope,
                      e.sensitivity, json.dumps(e.model_dump(by_alias=True), ensure_ascii=False)))
        keys: list[tuple[str, str, str]] = [(nz.key(e.id.split("/", 1)[1]), "id", e.id), (nz.key(e.name), "name", e.name)]
        keys += [(nz.key(a), "alias", a) for a in e.aliases]
        keys += [(nz.key(f.name), "former", f.name) for f in e.former_names]
        keys += [(nz.key(s), "short", s) for s in e.short_names]
        if e.kana:
            keys.append((nz.key(e.kana), "kana", e.kana))
        for raw in [e.name, *e.aliases, *e.short_names, *(f.name for f in e.former_names)]:
            b = nz.bare_key(raw)
            if b and b != nz.key(raw):
                keys.append((b, "bare", raw))
        seen = set()
        for k, strength, raw in keys:
            if k and (k, strength) not in seen:
                seen.add((k, strength))
                conn.execute("INSERT INTO entity_keys VALUES(?,?,?,?)", (e.id, k, strength, raw))
        for sn in e.scoped_names:
            conn.execute("INSERT INTO entity_scoped VALUES(?,?,?,?)", (e.id, nz.key(sn.text), sn.scope, sn.text))
        for kind, values in e.identifiers.items():
            for v in values:
                conn.execute("INSERT INTO entity_identifiers VALUES(?,?,?)", (e.id, kind, nz.key(v)))
        for kind in ("instance_of", "broader", "part_of"):
            for dst in getattr(e, kind):
                conn.execute("INSERT INTO entity_rel VALUES(?,?,?)", (e.id, dst, kind))

    def _insert_record(self, conn: sqlite3.Connection, r: Record, body: str, rel: str) -> None:
        written_hash = content_hash(r, body)
        ann = self.annotations()
        if r.id in ann["subject"]:  # a subject set after writing (None: the written one was taken back)
            r = r.model_copy(update={"subject": ann["subject"][r.id]})
        if not r.subject and r.id not in ann["subject"]:  # nothing written or decided: the scope's rule, if any
            rule = self.scope_rule(r.scope, r.source)
            if rule:
                r = r.model_copy(update={"subject": rule["id"]})
        if r.id in ann["date"]:
            d, correct = ann["date"][r.id]
            if correct or not r.occurred_at:  # a date found later fills a gap; replacing a written one must say so
                r = r.model_copy(update={"occurred_at": d})
        pin = r.pin.model_dump(exclude_none=True) if r.pin else ann["pin"].get(r.id)
        # Order inside one date: when the text was written (for imported records, the commit that added the
        # line), then the line number in the source file.
        m = re.search(r"#L(\d+)$", r.source or "")
        seq = f"{ann['written'].get(r.id) or r.recorded_at}#{int(m.group(1)) if m else 0:07d}"
        conn.execute(
            "INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (r.id, rel, r.type, r.summary, r.occurred_at, r.recorded_at, r.occurred_at or r.recorded_at,
             r.subject, r.scope, r.origin, r.trust, r.standing, r.valid_until, r.sensitivity, r.source,
             r.author, written_hash, body, seq, " › ".join(r.topics), r.key,
             json.dumps(pin, ensure_ascii=False) if pin else None))
        # Later decisions live in journal/links.jsonl, so the record file itself
        # is never rewritten and every decision can be traced and undone.
        detached, attached = self.entity_overlay()
        if r.subject and (r.id, r.subject) not in detached:
            conn.execute("INSERT INTO record_entities VALUES(?,?,'subject')", (r.id, r.subject))
        for eid in r.entities:
            if (r.id, eid) not in detached:
                conn.execute("INSERT INTO record_entities VALUES(?,?,'entity')", (r.id, eid))
        for eid in sorted(attached.get(r.id, ())):
            conn.execute("INSERT INTO record_entities VALUES(?,?,'attached')", (r.id, eid))
        names: list[str] = []
        overlay = self.link_overlay()
        for m in r.mentions:
            key = (r.id, nz.key(m.text))
            mid = overlay[key] if key in overlay else m.id
            conn.execute("INSERT INTO mentions VALUES(?,?,?,?)",
                         (r.id, m.text, mid, json.dumps(m.candidates, ensure_ascii=False)))
            names.append(m.text)
            if mid:
                conn.execute("INSERT INTO record_entities VALUES(?,?,'mention')", (r.id, mid))
        for dst in sorted((set(r.supersedes) | ann["supersedes"].get(r.id, set())) - ann["not_supersedes"].get(r.id, set())):
            conn.execute("INSERT INTO links VALUES(?,?,'supersedes')", (r.id, dst))
        for dst in sorted((set(r.related) | ann["related"].get(r.id, set())) - ann["not_related"].get(r.id, set())):
            conn.execute("INSERT INTO links VALUES(?,?,'related')", (r.id, dst))
        for dst in sorted(ann["same_as"].get(r.id, ())):
            conn.execute("INSERT INTO links VALUES(?,?,'same_as')", (r.id, dst))
        # Entity names are added to the searchable text so that a record can be
        # found by any strong name of what it is about.
        linked = [x["entity_id"] for x in conn.execute("SELECT entity_id FROM record_entities WHERE record_id=?", (r.id,))]
        for eid in set(linked):
            row = conn.execute("SELECT data FROM entities WHERE id=?", (eid,)).fetchone()
            if row:
                d = json.loads(row["data"])
                names += [d["name"], *d.get("aliases", []), *d.get("short_names", [])]
        text = "\n".join([r.summary, body, " ".join(r.topics), " ".join(names)])
        bi, uni = nz.index_terms(text)
        conn.execute("INSERT INTO rec_fts(id, bi, uni) VALUES(?,?,?)", (r.id, bi, uni))

    def _read_overlay(self) -> None:
        mentions: dict[tuple[str, str], str | None] = {}
        state: dict[tuple[str, str], str] = {}
        for j in self.store.read_journal("links"):
            op = j.get("op")
            if op == "link":
                mentions[(j["record"], nz.key(j["text"]))] = j["id"]  # id may be None: held unresolved
            elif op == "unlink":
                mentions.pop((j["record"], nz.key(j["text"])), None)
            elif op in ("detach", "attach"):
                state[(j["record"], j["id"])] = op
        attached: dict[str, set[str]] = {}
        for (rid, eid), op in state.items():
            if op == "attach":
                attached.setdefault(rid, set()).add(eid)
        self._overlay = {"mentions": mentions,
                         "detached": {k for k, op in state.items() if op == "detach"},
                         "attached": attached}

    def annotations(self) -> dict:
        """Subjects, supersedes and related links added after writing (journal/annotations.jsonl). The last entry wins."""
        if self._ann is None:
            subject: dict[str, str | None] = {}
            sup: dict[tuple[str, str], bool] = {}
            same: dict[frozenset, bool] = {}
            rel: dict[tuple[str, str], bool] = {}
            date: dict[str, str] = {}
            written: dict[str, str] = {}
            pin: dict[str, dict] = {}
            scope_subject: dict[str, dict] = {}
            for j in self.store.read_journal("annotations"):
                if j.get("op") == "scope_subject":
                    scope_subject[j["scope"]] = j
                elif j.get("op") == "scope_subject_undo":
                    scope_subject.pop(j["scope"], None)
                elif j.get("op") == "written":
                    written[j["record"]] = j["at"]
                elif j.get("op") == "pin":
                    pin[j["record"]] = j["pin"]
                elif j.get("op") == "date":
                    date[j["record"]] = (j["date"], bool(j.get("correct")))
                elif j.get("op") == "date_undo":
                    date.pop(j["record"], None)
                elif j.get("op") == "subject":
                    subject[j["record"]] = j.get("id")
                elif j.get("op") == "subject_undo":
                    subject.pop(j["record"], None)
                elif j.get("op") in ("supersedes", "not_supersedes"):
                    sup[(j["record"], j["old"])] = j["op"] == "supersedes"
                elif j.get("op") in ("same_as", "not_same_as"):
                    same[frozenset((j["record"], j["other"]))] = j["op"] == "same_as"
                elif j.get("op") in ("related", "not_related"):
                    rel[(j["record"], j["other"])] = j["op"] == "related"
            add: dict[str, set[str]] = {}
            drop: dict[str, set[str]] = {}
            for (new, old), on in sup.items():
                (add if on else drop).setdefault(new, set()).add(old)
            pairs: dict[str, set[str]] = {}
            for pair, on in same.items():
                if on and len(pair) == 2:
                    a, b = sorted(pair)
                    pairs.setdefault(a, set()).add(b)
                    pairs.setdefault(b, set()).add(a)
            related: dict[str, set[str]] = {}
            unrelated: dict[str, set[str]] = {}
            for (src, dst), on in rel.items():
                (related if on else unrelated).setdefault(src, set()).add(dst)
            self._ann = {"related": related, "not_related": unrelated, "subject": subject, "supersedes": add, "not_supersedes": drop, "same_as": pairs, "date": date, "written": written, "pin": pin,
                         "scope_subject": scope_subject}
        return self._ann

    def scope_rule(self, scope: str | None, source: str | None = None) -> dict | None:
        """The scope-subject rule that applies to a record: the most specific matching pattern
        ('abw/shop-system-*' matches 'abw/shop-system-p1-core-platform'; 'abw/x' also matches 'abw/x/y').
        A pattern that starts with 'source:' matches the record's source file instead (without '#L…'),
        e.g. 'source:*/knowledge/acmebooks.md'; a source rule wins over a scope rule."""
        src = (source or "").split("#")[0]
        best, best_src = None, None
        for pat, j in self.annotations()["scope_subject"].items():
            if pat.startswith("source:"):
                sp = pat[len("source:"):]
                if src and fnmatch.fnmatchcase(src, sp) and (best_src is None or len(sp) > len(best_src[0])):
                    best_src = (sp, j)
            elif scope and (fnmatch.fnmatchcase(scope, pat)
                            or scope.startswith(pat.rstrip("*") + "/") and not pat.endswith("*")):
                if best is None or len(pat) > len(best[0]):
                    best = (pat, j)
        if best_src:
            return best_src[1]
        return best[1] if best else None

    def link_overlay(self) -> dict[tuple[str, str], str | None]:
        """(record id, mention key) -> entity id (or None), from the journal. The last entry wins."""
        if self._overlay is None:
            self._read_overlay()
        return self._overlay["mentions"]

    def entity_overlay(self) -> tuple[set[tuple[str, str]], dict[str, set[str]]]:
        """Links written in record files that a person took back, and links added later."""
        if self._overlay is None:
            self._read_overlay()
        return self._overlay["detached"], self._overlay["attached"]

    def reindex_record(self, rid: str) -> None:
        self._overlay = None
        self._ann = None
        row = self.conn.execute("SELECT path FROM records WHERE id=?", (rid,)).fetchone()
        if row:
            self.add_file(self.store.root / row["path"], "record")

    def reindex_records(self, rids) -> None:
        """Re-read several records, reading the journals once (once per record is slow for many)."""
        self._overlay = None
        self._ann = None
        self._reread(self.conn, rids)
        self.conn.commit()

    def reindex_all_records(self) -> None:
        """Re-read every record (after a rule that may touch many of them changed)."""
        self.rebuild()

    # -- incremental writes used by the tool ------------------------------
    def add_file(self, path: Path, kind: str) -> None:
        conn = self.conn
        self._drop_file(conn, self.store.rel(path))
        self._index_file(conn, path, kind)
        conn.commit()

    def refresh_records_of(self, eid: str, commit: bool = True) -> None:
        """Re-index the records that point at an entity (their searchable text holds its names)."""
        conn = self.conn
        rows = conn.execute(
            "SELECT DISTINCT r.path FROM records r JOIN record_entities re ON re.record_id=r.id WHERE re.entity_id=?",
            (eid,),
        ).fetchall()
        for row in rows:
            path = self.store.root / row["path"]
            self._drop_file(conn, row["path"])
            if path.exists():
                self._index_file(conn, path, "record")
        if commit:
            conn.commit()

    # -- lookups ----------------------------------------------------------
    def entity(self, eid: str) -> dict | None:
        row = self.conn.execute("SELECT data FROM entities WHERE id=?", (eid,)).fetchone()
        return json.loads(row["data"]) if row else None

    def follow_merge(self, eid: str) -> str:
        """The live entity an id stands for. Raises on a loop or a dead end."""
        seen = [eid]
        cur = eid
        for _ in range(MAX_MERGE_HOPS + 1):
            ent = self.entity(cur)
            if ent is None:
                raise LookupError(f"merge chain {' -> '.join(seen)} ends at a missing entity")
            if not ent.get("merged_into"):
                return cur
            cur = ent["merged_into"]
            if cur in seen:
                raise LookupError(f"merge chain loops: {' -> '.join(seen + [cur])}")
            seen.append(cur)
        raise LookupError(f"merge chain longer than {MAX_MERGE_HOPS}: {' -> '.join(seen)}")

    def merged_ids(self, eid: str) -> list[str]:
        """``eid`` plus every entity that was merged into it (directly or not)."""
        out, frontier = [eid], [eid]
        while frontier:
            rows = self.conn.execute(
                f"SELECT id FROM entities WHERE merged_into IN ({','.join('?' * len(frontier))})", frontier
            ).fetchall()
            frontier = [r["id"] for r in rows if r["id"] not in out]
            out += frontier
        return out

    def narrower(self, eid: str) -> list[tuple[str, str]]:
        """Entities below ``eid`` through instance_of / broader / part_of: (id, relation path)."""
        out: list[tuple[str, str]] = []
        seen = {eid}
        frontier = [(eid, "")]
        while frontier:
            nxt = []
            for cur, via in frontier:
                for r in self.conn.execute("SELECT src, kind FROM entity_rel WHERE dst=?", (cur,)):
                    if r["src"] not in seen:
                        seen.add(r["src"])
                        path = f"{via}>{r['kind']}" if via else r["kind"]
                        out.append((r["src"], path))
                        nxt.append((r["src"], path))
            frontier = nxt
        return out

    def same_group(self, rid: str) -> list[str]:
        """Records marked as holding the same fact as ``rid`` (directly or through others), ``rid`` first."""
        out, frontier = [rid], [rid]
        while frontier:
            nxt = []
            for cur in frontier:
                for r in self.conn.execute("SELECT dst FROM links WHERE src=? AND kind='same_as'", (cur,)):
                    if r["dst"] not in out:
                        out.append(r["dst"])
                        nxt.append(r["dst"])
            frontier = nxt
        return out

    def linked(self, rid: str, kind: str, incoming: bool = False) -> list[str]:
        a, b = ("dst", "src") if incoming else ("src", "dst")
        return sorted(r[0] for r in self.conn.execute(f"SELECT {b} FROM links WHERE {a}=? AND kind=?", (rid, kind)))

    def superseded_by(self, rid: str) -> list[str]:
        return [r["src"] for r in self.conn.execute("SELECT src FROM links WHERE dst=? AND kind='supersedes'", (rid,))]
