"""The operations behind the command line (and, later, the MCP server)."""

from __future__ import annotations

import json
import os
import hashlib
import re
import secrets
import socket
from typing import Iterable

from pydantic import ValidationError

from . import normalize as nz
from .index import Index, content_hash
# Below this best reranker score, a search reports that nothing close was found (see README; set from
# the 40 evaluation questions against questions on topics the memory does not hold).
WEAK_SCORE = float(os.environ.get("AMEM_WEAK_SCORE", "-4.0"))
RERANK_TOP = int(os.environ.get("AMEM_RERANK_TOP", "20"))  # how many of the fused results the reranker reorders

from .models import ENTITY_ID_RE, ENTITY_TYPES, SENSITIVITY_ORDER, Distinct, Entity, Mention, Pin, Record, ScopedName
from .store import MemoryError_, Store, describe_validation, now_iso

STRONG = ("id", "name", "alias", "former")
WEAK = ("short", "kana", "bare")
MAX_CANDIDATES = 5
# What each view lets through. Records and entities above the view are left out
# of results, and the names of hidden entities are masked in everything shown.
VIEWS = {"work": ("none",), "personal": ("none", "personal"), "all": SENSITIVITY_ORDER}
MASK = "［非表示］"

# Shapes of secrets that must never be stored.
_SECRET_RES = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
]



def keyed_id(key: str, text: str, occurred_at: str | None, topics: Iterable[str] = ()) -> str:
    """Id of a record that has a key: the date it happened (0000-00-00 when unknown) and 12 hex digits
    of a hash of the key and the text (whitespace folded). The same key and text always give the same id.
    ``topics``, when given, count as part of the text (in any order)."""
    date = occurred_at[:10] if occurred_at and re.match(r"^\d{4}-\d{2}-\d{2}", occurred_at) else "0000-00-00"
    flat = re.sub(r"\s+", " ", text).strip() + "".join(f"\x1f{t}" for t in sorted(topics))
    h = hashlib.sha256(f"{key}\x1f{flat}".encode()).hexdigest()[:12]
    return f"{date}-{h}"


class Memory:
    def __init__(self, root: str, view: str | None = None, *, embedder=None, reranker=None):
        self.store = Store(root)
        self.index = Index(self.store)
        self.view = view or os.environ.get("AMEM_VIEW") or "work"
        if self.view not in VIEWS:
            raise MemoryError_("invalid_view", f"view must be one of {', '.join(VIEWS)}")
        self.allowed = VIEWS[self.view]
        self._embedder, self._reranker, self._vec = embedder, reranker, None

    # ------------------------------------------------------------------
    # views: what may be shown
    # ------------------------------------------------------------------
    def hidden_entities(self) -> set[str]:
        q = f"SELECT id FROM entities WHERE sensitivity NOT IN ({','.join('?' * len(self.allowed))})"
        return {r["id"] for r in self.index.conn.execute(q, self.allowed)}

    def _visible_sql(self, alias: str = "r") -> tuple[str, list]:
        """SQL condition for records this view may show: their own tag, and their subject."""
        marks = ",".join("?" * len(self.allowed))
        cond = (f"{alias}.sensitivity IN ({marks}) AND ({alias}.subject IS NULL OR {alias}.subject NOT IN "
                f"(SELECT id FROM entities WHERE sensitivity NOT IN ({marks})))")
        return cond, [*self.allowed, *self.allowed]

    def record_visible(self, rid: str) -> bool:
        cond, args = self._visible_sql()
        return bool(self.index.conn.execute(f"SELECT 1 FROM records r WHERE r.id=? AND {cond}", (rid, *args)).fetchone())

    def mask(self, data):
        """Replace the names and ids of entities this view hides, anywhere in ``data``."""
        hidden = self.hidden_entities()
        if not hidden:
            return data
        words: set[str] = set()
        for eid in hidden:
            e = self.index.entity(eid) or {}
            words.add(eid)
            for n in [e.get("name"), *e.get("aliases", []), *e.get("short_names", []), e.get("kana"),
                      *(f["name"] for f in e.get("former_names", []))]:
                if n and len(nz.key(n)) >= 2:
                    words.update({n, nz.fold(n)})
        ordered = sorted(words, key=len, reverse=True)

        def walk(x):
            if isinstance(x, str):
                for w in ordered:
                    if w in x:
                        x = x.replace(w, MASK)
                return x
            if isinstance(x, dict):
                return {walk(k) if isinstance(k, str) else k: walk(v) for k, v in x.items()}
            if isinstance(x, list):
                return [walk(v) for v in x]
            return x
        return walk(data)

    def open(self) -> "Memory":
        self.store.require()
        self.index.sync()
        return self

    # ------------------------------------------------------------------
    # resolve
    # ------------------------------------------------------------------
    def _candidate(self, eid: str, matched_on: list[str]) -> dict:
        e = self.index.entity(eid) or {}
        recent = self.index.conn.execute(
            "SELECT r.summary FROM records r JOIN record_entities re ON re.record_id=r.id "
            "WHERE re.entity_id=? GROUP BY r.id ORDER BY r.sort_at DESC, r.seq DESC LIMIT 3",
            (eid,),
        ).fetchall()
        # A small, fixed amount of information per candidate: the more a judge is
        # shown about an entity, the more readily it says "same".
        return {
            "id": eid, "type": e.get("type"), "kind": e.get("kind"), "name": e.get("name"),
            "description": e.get("description"), "scope": e.get("scope"),
            "identifiers": e.get("identifiers") or {}, "affiliations": e.get("affiliations") or [],
            "matched_on": matched_on, "recent": [r["summary"] for r in recent],
        }

    def resolve(self, name: str, type_: str | None = None, identifier: str | None = None,
                scope: str | None = None, *, everything: bool = False) -> dict:
        """See ``_resolve``. Entities hidden from this view are left out unless ``everything``."""
        res = self._resolve(name, type_, identifier, scope, None if everything else self.hidden_entities())
        return res

    def _resolve(self, name: str, type_: str | None, identifier: str | None, scope: str | None,
                 hidden: set[str] | None) -> dict:
        """Find the ledger entity a name stands for.

        Tiers: A = an identifier matched one entity; B = a strong name matched
        exactly one entity; C = only weak clues matched (candidates returned,
        nothing decided); D = nothing matched.
        """
        conn = self.index.conn
        hidden = hidden or set()
        if ENTITY_ID_RE.match(name) and self.index.entity(name) and self.index.follow_merge(name) not in hidden:
            live = self.index.follow_merge(name)
            note = f"'{name}' was merged into '{live}'" if live != name else None
            return {"query": name, "tier": "ID", "resolved": live, "candidates": [self._candidate(live, ["id"])], "note": note}

        def live(eid: str) -> str | None:
            try:
                return self.index.follow_merge(eid)
            except LookupError:
                return None

        def type_ok(eid: str) -> bool:
            if eid in hidden:
                return False
            return type_ is None or (self.index.entity(eid) or {}).get("type") == type_

        if identifier:
            value = nz.key(identifier.split(":", 1)[-1])
            hits = {live(r["entity_id"]) for r in conn.execute(
                "SELECT entity_id FROM entity_identifiers WHERE value=?", (value,))}
            hits = {h for h in hits if h and type_ok(h)}
            if len(hits) == 1:
                eid = hits.pop()
                return {"query": name, "tier": "A", "resolved": eid, "candidates": [self._candidate(eid, ["identifier"])], "note": None}

        k, bare = nz.key(name), nz.bare_key(name)
        found: dict[str, list[str]] = {}
        strong: set[str] = set()
        for r in conn.execute("SELECT entity_id, strength, raw FROM entity_keys WHERE key IN (?,?)", (k, bare)):
            eid = live(r["entity_id"])
            if not eid or not type_ok(eid):
                continue
            exact = nz.key(r["raw"]) == k or r["strength"] == "id"
            found.setdefault(eid, []).append(f"{r['strength']}:{r['raw']}")
            if r["strength"] in STRONG and exact:
                strong.add(eid)
        weak_elsewhere = {eid for eid in found if eid not in strong}

        if len(strong) == 1 and not weak_elsewhere:
            eid = next(iter(strong))
            return {"query": name, "tier": "B", "resolved": eid, "candidates": [self._candidate(eid, found[eid])], "note": None}

        # A weak name that a person has tied to one entity inside this scope.
        if scope and not strong:
            hits: dict[str, dict] = {}
            for r in conn.execute("SELECT entity_id, scope, raw FROM entity_scoped WHERE key IN (?,?)", (k, bare)):
                if scope == r["scope"] or scope.startswith(r["scope"] + "/"):
                    eid = live(r["entity_id"])
                    if eid and type_ok(eid):
                        hits[eid] = {"entity": r["entity_id"], "text": r["raw"], "scope": r["scope"]}
            if len(hits) == 1:
                eid, rule = next(iter(hits.items()))
                return {"query": name, "tier": "S", "resolved": eid, "rule": rule,
                        "candidates": [self._candidate(eid, [f"scoped:{rule['text']}@{rule['scope']}"])],
                        "note": "resolved by a name that is tied to this entity inside this scope"}

        # Looser clues, only to collect candidates: one name containing the other.
        if len(bare) >= 2:
            for r in conn.execute(
                "SELECT entity_id, strength, raw, key FROM entity_keys WHERE length(key)>=2 AND "
                "(instr(key, ?)>0 OR instr(?, key)>0)", (bare, bare)):
                eid = live(r["entity_id"])
                if eid and type_ok(eid) and eid not in found:
                    found[eid] = [f"contains:{r['raw']}"]

        def rank(eid: str) -> tuple:
            e = self.index.entity(eid) or {}
            same_scope = bool(scope and e.get("scope") and (scope == e["scope"] or scope.startswith(e["scope"] + "/")))
            return (eid not in strong, found[eid][0].startswith("contains:"), not same_scope, eid)

        ordered = sorted(found, key=rank)[:MAX_CANDIDATES]
        cands = [self._candidate(eid, found[eid]) for eid in ordered]
        if not cands:
            return {"query": name, "tier": "D", "resolved": None, "candidates": [],
                    "note": "no entity matches; create one with 'amem entity add' or leave the mention unresolved"}
        if len(strong) > 1:
            note = "more than one entity has this exact name; choose by id"
        elif strong:
            note = "this exact name belongs to one entity, but the same wording is a weak name of another; choose by id"
        elif len(cands) == 1:
            note = "only weak clues match, and only this one entity so far; confirm it from context and pass its id"
        else:
            note = "only weak clues match; choose by id from context, create a new entity, or leave it unresolved"
        return {"query": name, "tier": "C", "resolved": None, "candidates": cands, "note": note}

    def _need(self, ref: str, what: str, scope: str | None) -> str:
        res = self.resolve(ref, scope=scope)
        if res["resolved"]:
            return res["resolved"]
        raise MemoryError_(
            "unresolved_entity",
            f"{what} '{ref}' does not resolve to exactly one entity (tier {res['tier']}): {res['note']}",
            "pass an entity id from 'candidates', create one with 'amem entity add', "
            "or record the wording with --mention and leave it unresolved",
            {"candidates": res["candidates"]},
        )

    # ------------------------------------------------------------------
    # add
    # ------------------------------------------------------------------
    def add(self, *, type: str, summary: str, body: str = "", subject: str | None = None,
            entities: list[str] | None = None, mentions: list[str] | None = None,
            occurred_at: str | None = None, occurred_until: str | None = None,
            supersedes: list[str] | None = None, related: list[str] | None = None,
            scope: str = "global", origin: str = "agent_observed", trust: str | None = None,
            source: str | None = None, author: str | None = None, applies_to: str | None = None,
            standing: str | None = None, valid_until: str | None = None, topics: list[str] | None = None,
            sensitivity: str = "none", external_context: bool = False, key: str | None = None,
            pin: dict | None = None, by_topics: bool = False, check_similar: bool = True, sync: bool = True) -> dict:
        """Write one record. With ``key`` (where the record came from inside its source), the id is
        computed from the key and the text, so importing the same thing again gives the same id; a
        newer text under the same key supersedes the older record. With ``by_topics``, so does the same text
        with other topics."""
        if sensitivity not in SENSITIVITY_ORDER:
            raise MemoryError_("invalid_record", f"sensitivity must be one of {', '.join(SENSITIVITY_ORDER)}")
        for label, text in (("summary", summary), ("body", body)):
            for rx in _SECRET_RES:
                if rx.search(text or ""):
                    raise MemoryError_("secret_detected", f"the {label} looks like it contains a secret",
                                       "remove the secret; store only where it is kept, not its value")
        with self.store.lock():
            if sync:  # a bulk import syncs once before its first record (sync scans every file)
                self.index.sync()
            conn = self.index.conn
            subject_id = self._need(subject, "subject", scope) if subject else None
            entity_ids = [self._need(e, "entity", scope) for e in (entities or [])]
            ms: list[Mention] = []
            for raw in mentions or []:
                text, _, ref = raw.partition("=")
                if ref:
                    ms.append(Mention(text=text, id=self._need(ref, "mention target", scope)))
                else:
                    res = self.resolve(text, scope=scope)
                    ms.append(Mention(text=text, id=res["resolved"],
                                      candidates=[] if res["resolved"] else [c["id"] for c in res["candidates"]]))
            for label, ids in (("supersedes", supersedes or []), ("related", related or [])):
                for rid in ids:
                    if not conn.execute("SELECT 1 FROM records WHERE id=?", (rid,)).fetchone():
                        raise MemoryError_("unknown_record", f"{label}: no record with id '{rid}'",
                                           "find the id with 'amem search' or 'amem timeline'")
            # A record whose subject (what it is about) is a personal entity is personal.
            # Entities that only appear in it do not change its tag: their names are masked instead.
            if subject_id:
                subj = (self.index.entity(subject_id) or {}).get("sensitivity") or "none"
                sensitivity = max([sensitivity, subj], key=SENSITIVITY_ORDER.index)
            if external_context or origin == "external":
                trust = "untrusted"  # written while handling outside content: never promoted or injected
            recorded = now_iso()
            try:
                rec = Record(
                    id="0000-00-00-0000", type=type, summary=summary.strip(), occurred_at=occurred_at,
                    occurred_until=occurred_until, recorded_at=recorded, subject=subject_id, entities=entity_ids,
                    mentions=ms, supersedes=supersedes or [], related=related or [], scope=scope, origin=origin,
                    trust=trust or "unverified", source=source, pin=pin,
                    author=author or os.environ.get("AMEM_AUTHOR") or f"unknown@{socket.gethostname()}",
                    applies_to=applies_to, standing=standing, valid_until=valid_until, topics=topics or [],
                    sensitivity=sensitivity)
            except ValidationError as e:
                raise MemoryError_("invalid_record", describe_validation(e)) from e
            if key is not None:
                rid = keyed_id(key, body or summary, occurred_at, (topics or []) if by_topics else ())
                if self.store.record_path(rid).exists():
                    row = conn.execute("SELECT key FROM records WHERE id=?", (rid,)).fetchone()
                    if not row or row["key"] != key:
                        raise MemoryError_("id_collision", f"'{rid}' is already used by a record with another key",
                                           "a hash collision: report it; nothing was written",
                                           {"existing": rid, "key": key, "existing_key": row["key"] if row else None})
                    raise MemoryError_("duplicate_record", f"this key and text are already recorded as '{rid}'",
                                       "nothing to do", {"existing": rid, "key": key})
            # With by_topics the key tells records apart (checked above): the same text under another key, or with
            # other topics, is not a copy.
            dup = None if by_topics else conn.execute(
                "SELECT id FROM records WHERE content_hash=?", (content_hash(rec, body),)).fetchone()
            if dup:
                raise MemoryError_("duplicate_record", f"the same content is already recorded as '{dup['id']}'",
                                   "nothing to do; if the fact changed, write the new fact with --supersedes",
                                   {"existing": dup["id"]})
            if key is None:
                while True:  # 16^12 ids a day: memories written apart can be merged without clashes
                    rid = f"{recorded[:10]}-{secrets.token_hex(6)}"
                    if not self.store.record_path(rid).exists():
                        break
            else:  # an older text under the same key is replaced by this one
                older = [r["id"] for r in conn.execute(
                    "SELECT id FROM records WHERE key=? AND id NOT IN (SELECT dst FROM links WHERE kind='supersedes')",
                    (key,))]
                sup = list(dict.fromkeys(list(rec.supersedes) + older))
                rec = rec.model_copy(update={"key": key, "supersedes": sup})
            rec = rec.model_copy(update={"id": rid})
            path = self.store.save_record(rec, body)  # the file first; the index only if that worked
            self.index.add_file(path, "record")
            similar = ([r for r in self.search(summary, any_term=True, limit=4)["results"] if r["id"] != rid][:3]
                       if check_similar else [])
            unresolved = [m.text for m in ms if not m.id]
            return {"id": rid, "path": self.store.rel(path), "subject": subject_id, "entities": entity_ids,
                    "unresolved_mentions": unresolved,
                    "similar": [{"id": r["id"], "summary": r["summary"]} for r in similar]}

    # ------------------------------------------------------------------
    # entities
    # ------------------------------------------------------------------
    def _slug(self, name: str) -> str:
        s = re.sub(r"[^a-z0-9]+", "-", nz.fold(name)).strip("-")
        return s

    def entity_add(self, type: str, name: str, *, id: str | None = None, kind: str = "instance",
                   description: str | None = None, aliases: list[str] | None = None,
                   short_names: list[str] | None = None, kana: str | None = None,
                   identifiers: list[str] | None = None, instance_of: list[str] | None = None,
                   broader: list[str] | None = None, part_of: list[str] | None = None,
                   scope: str | None = None, created_from: str | None = None,
                   status: str = "provisional", force: bool = False, sensitivity: str = "none") -> dict:
        if type not in ENTITY_TYPES:
            raise MemoryError_("invalid_entity", f"type must be one of {', '.join(ENTITY_TYPES)}")
        with self.store.lock():
            self.index.sync()
            if not id:
                slug = self._slug(name)
                if not slug:
                    raise MemoryError_("id_required", f"cannot make an id from '{name}'",
                                       "pass --id <type>/<slug> with lower-case letters, digits and hyphens")
                id = f"{type}/{slug}"
            if self.store.entity_path(id).exists():
                raise MemoryError_("entity_exists", f"entity '{id}' already exists",
                                   "use 'amem entity alias' to add a name, or pass a different --id")
            if not force:
                clash = self.resolve(name, type_=type, everything=True)
                if clash["tier"] in ("A", "B", "ID") and clash["resolved"] in self.hidden_entities():
                    raise MemoryError_("entity_name_taken", f"'{name}' belongs to an entity outside the '{self.view}' view",
                                       "write this from a view that allows it, or pass --force with a --description")
                if clash["tier"] in ("A", "B", "ID"):
                    raise MemoryError_("entity_name_taken", f"'{name}' already resolves to '{clash['resolved']}'",
                                       "use the existing entity; if this is a different thing with the same name, "
                                       "pass --force together with a --description that tells them apart",
                                       {"candidates": clash["candidates"]})
            idents: dict[str, list[str]] = {}
            for raw in identifiers or []:
                kind_, _, value = raw.partition(":")
                if not value:
                    raise MemoryError_("invalid_entity", f"identifier '{raw}' must be <kind>:<value>, e.g. email:a@example.com")
                idents.setdefault(kind_, []).append(value)
            rel = {"instance_of": instance_of or [], "broader": broader or [], "part_of": part_of or []}
            for label, targets in rel.items():
                rel[label] = [self._need(t, label, scope) for t in targets]
            try:
                ent = Entity(id=id, type=type, kind=kind, name=name, kana=kana, description=description,
                             aliases=aliases or [], short_names=short_names or [], identifiers=idents,
                             status=status, created_from=created_from, scope=scope, sensitivity=sensitivity, **rel)
            except ValidationError as e:
                raise MemoryError_("invalid_entity", describe_validation(e)) from e
            path = self.store.save_entity(ent, "")
            self.index.add_file(path, "entity")
            self.store.journal("identity", {"op": "create", "id": id, "name": name})
            near = [c for c in self.resolve(name, type_=type)["candidates"] if c["id"] != id]
            return {"id": id, "path": self.store.rel(path), "possibly_related": near}

    def _update_entity(self, ent: Entity) -> None:
        path = self.store.save_entity(ent)
        self.index.add_file(path, "entity")
        self.index.refresh_records_of(ent.id)

    def entity_alias(self, ref: str, names: list[str], weak: bool = False, scope: str | None = None) -> dict:
        with self.store.lock():
            self.index.sync()
            eid = self._need(ref, "entity", None)
            ent, _ = self.store.get_entity(eid)
            if scope:
                added = []
                for n in names:
                    other = self.resolve(n, scope=scope)
                    if other["tier"] == "S" and other["resolved"] != eid:
                        raise MemoryError_("alias_taken", f"inside '{scope}', '{n}' already stands for '{other['resolved']}'")
                    if not any(nz.key(x.text) == nz.key(n) and x.scope == scope for x in ent.scoped_names):
                        ent.scoped_names.append(ScopedName(text=n, scope=scope))
                        added.append(n)
                self._update_entity(ent)
                self.store.journal("identity", {"op": "scoped_name", "id": eid, "added": added, "scope": scope})
                return {"id": eid, "added": added, "scope": scope}
            target = ent.short_names if weak else ent.aliases
            added = []
            for n in names:
                if not weak:
                    res = self.resolve(n, type_=ent.type)
                    if res["resolved"] and res["resolved"] != eid:
                        raise MemoryError_("alias_taken", f"'{n}' already resolves to '{res['resolved']}'",
                                           "add it as a weak name with --weak, or merge the two entities")
                if nz.key(n) not in {nz.key(x) for x in target}:
                    target.append(n)
                    added.append(n)
            self._update_entity(ent)
            self.store.journal("identity", {"op": "alias", "id": eid, "added": added, "weak": weak})
            return {"id": eid, "added": added, "weak": weak}

    def evidence_class(self, a: str, b: str) -> str:
        """What two entities share, as a label. Decided by rules only.

        I = an identifier, N = a strong name, W = only weak names. '!' marks a
        conflict: both hold the same kind of identifier with different values.
        """
        conn = self.index.conn
        ea, eb = self.index.entity(a) or {}, self.index.entity(b) or {}
        if ea.get("type") != eb.get("type"):
            return "type-differs"

        def keys(eid: str, strengths: tuple) -> set[str]:
            q = f"SELECT key FROM entity_keys WHERE entity_id=? AND strength IN ({','.join('?' * len(strengths))})"
            return {r["key"] for r in conn.execute(q, (eid, *strengths))}

        def idents(eid: str) -> dict[str, set[str]]:
            out: dict[str, set[str]] = {}
            for r in conn.execute("SELECT kind, value FROM entity_identifiers WHERE entity_id=?", (eid,)):
                out.setdefault(r["kind"], set()).add(r["value"])
            return out

        ia, ib = idents(a), idents(b)
        shared_id = any(ia[k] & ib[k] for k in ia.keys() & ib.keys())
        conflict = any(not (ia[k] & ib[k]) for k in ia.keys() & ib.keys())
        strong_names = ("name", "alias", "former")
        parts = []
        if shared_id:
            parts.append("I")
        if keys(a, strong_names) & keys(b, strong_names):
            parts.append("N")
        elif (keys(a, strong_names + WEAK)) & (keys(b, strong_names + WEAK)):
            parts.append("W")
        label = "+".join(parts) or "none"
        if ea.get("kind") != eb.get("kind"):
            label += "~kind"
        return label + ("!" if conflict else "")

    def entity_merge(self, src_ref: str, into_ref: str, reason: str, by: str = "user") -> dict:
        """Mark ``src`` as the same thing as ``into``. Nothing is deleted."""
        with self.store.lock():
            self.index.sync()
            src, into = self._need(src_ref, "entity", None), self._need(into_ref, "entity", None)
            if src == into:
                raise MemoryError_("same_entity", f"both names resolve to '{src}'")
            s, _ = self.store.get_entity(src)
            t, _ = self.store.get_entity(into)
            if s.type != t.type:
                raise MemoryError_("type_differs", f"'{src}' is a {s.type} and '{into}' is a {t.type}")
            if s.kind != t.kind:
                raise MemoryError_(
                    "kind_differs", f"'{src}' is {s.kind} and '{into}' is {t.kind}: an individual and a concept are not the same thing",
                    "link them instead with instance_of / broader / part_of")
            if any(d.id == into for d in s.distinct_from) or any(d.id == src for d in t.distinct_from):
                raise MemoryError_("marked_distinct", f"'{src}' and '{into}' were recorded as different things",
                                   "see 'amem show' for the reason; undo that decision first if it was wrong")
            klass = self.evidence_class(src, into)
            have_a, have_s = {nz.key(x) for x in [t.name, *t.aliases]}, {nz.key(x) for x in t.short_names}
            add_a = [n for n in [s.name, *s.aliases] if nz.key(n) not in have_a]
            add_s = [n for n in s.short_names if nz.key(n) not in have_s]
            add_i: dict[str, list[str]] = {}
            for k, vals in s.identifiers.items():
                new = [v for v in vals if nz.key(v) not in {nz.key(x) for x in t.identifiers.get(k, [])}]
                if new:
                    add_i[k] = new
                    t.identifiers.setdefault(k, []).extend(new)
            t.aliases += add_a
            t.short_names += add_s
            s.merged_into = into
            self._update_entity(t)
            self._update_entity(s)
            entry = self.store.journal("identity", {
                "op": "merge", "src": src, "into": into, "class": klass, "by": by, "reason": reason,
                "added_aliases": add_a, "added_short_names": add_s, "added_identifiers": add_i})
            self.index.refresh_records_of(src)
            return {"merged": src, "into": into, "class": klass, "at": entry["at"]}

    def entity_unmerge(self, src_ref: str, reason: str, by: str = "user") -> dict:
        """Undo a merge: take back exactly what the merge added."""
        with self.store.lock():
            self.index.sync()
            if not self.store.entity_path(src_ref).exists():
                raise MemoryError_("unknown_entity", f"no entity with id '{src_ref}'", "pass the id of the merged entity")
            s, _ = self.store.get_entity(src_ref)
            if not s.merged_into:
                raise MemoryError_("not_merged", f"'{src_ref}' is not merged into anything")
            merges = [j for j in self.store.read_journal("identity")
                      if j.get("op") == "merge" and j.get("src") == src_ref and j.get("into") == s.merged_into]
            last = merges[-1] if merges else {}
            t, _ = self.store.get_entity(s.merged_into)
            drop_a = {nz.key(x) for x in last.get("added_aliases", [])}
            drop_s = {nz.key(x) for x in last.get("added_short_names", [])}
            t.aliases = [x for x in t.aliases if nz.key(x) not in drop_a]
            t.short_names = [x for x in t.short_names if nz.key(x) not in drop_s]
            for k, vals in last.get("added_identifiers", {}).items():
                gone = {nz.key(v) for v in vals}
                t.identifiers[k] = [v for v in t.identifiers.get(k, []) if nz.key(v) not in gone]
                if not t.identifiers[k]:
                    del t.identifiers[k]
            into = s.merged_into
            s.merged_into = None
            self._update_entity(t)
            self._update_entity(s)
            self.store.journal("identity", {"op": "unmerge", "src": src_ref, "into": into,
                                            "class": last.get("class"), "by": by, "reason": reason})
            after = self.index.conn.execute(
                "SELECT r.id FROM records r JOIN record_entities re ON re.record_id=r.id "
                "WHERE re.entity_id=? AND r.recorded_at>=? GROUP BY r.id", (into, last.get("at", ""))).fetchall()
            return {"unmerged": src_ref, "from": into,
                    "records_to_recheck": [r["id"] for r in after],
                    "note": "records written to the merged entity after the merge may belong to either one"}

    def entity_reject(self, a_ref: str, b_ref: str, reason: str, by: str = "user") -> dict:
        """Record that two entities are different things, so the pair is not proposed again."""
        with self.store.lock():
            self.index.sync()
            a, b = self._need(a_ref, "entity", None), self._need(b_ref, "entity", None)
            if a == b:
                raise MemoryError_("same_entity", f"both names resolve to '{a}'")
            klass = self.evidence_class(a, b)
            date = now_iso()[:10]
            for x, y in ((a, b), (b, a)):
                ent, _ = self.store.get_entity(x)
                if not any(d.id == y for d in ent.distinct_from):
                    ent.distinct_from.append(Distinct(id=y, reason=reason, date=date))
                    ent.possibly_same = [p for p in ent.possibly_same if p != y]
                    self._update_entity(ent)
            self.store.journal("identity", {"op": "reject", "a": a, "b": b, "class": klass, "by": by, "reason": reason})
            return {"distinct": [a, b], "class": klass}

    def merge_candidates(self) -> list[dict]:
        """Pairs of live entities that share a name or an identifier, with their evidence class."""
        conn = self.index.conn
        pairs: set[tuple[str, str]] = set()
        for table, col in (("entity_keys", "key"), ("entity_identifiers", "value")):
            for r in conn.execute(
                f"SELECT a.entity_id x, b.entity_id y FROM {table} a JOIN {table} b "
                f"ON a.{col}=b.{col} AND a.entity_id<b.entity_id"):
                pairs.add((r["x"], r["y"]))
        out = []
        for a, b in sorted(pairs):
            ea, eb = self.index.entity(a), self.index.entity(b)
            if not ea or not eb or ea.get("merged_into") or eb.get("merged_into"):
                continue
            if any(d["id"] == b for d in ea.get("distinct_from", [])):
                continue
            klass = self.evidence_class(a, b)
            if klass in ("type-differs", "none") or "~kind" in klass:
                continue
            out.append({"a": self._candidate(a, []), "b": self._candidate(b, []), "class": klass})
        return out

    def rule_stats(self, min_decisions: int = 20) -> list[dict]:
        """How the user has decided so far, per evidence class.

        A class becomes a candidate for automatic merging only after enough
        decisions with no 'different' among them. Turning it on stays a human decision.
        """
        stats: dict[str, dict] = {}
        for j in self.store.read_journal("identity"):
            if j.get("op") in ("merge", "reject", "unmerge") and j.get("class"):
                s = stats.setdefault(j["class"], {"class": j["class"], "same": 0, "different": 0, "undone": 0})
                s[{"merge": "same", "reject": "different", "unmerge": "undone"}[j["op"]]] += 1
        for s in stats.values():
            total = s["same"] + s["different"]
            clean = s["different"] == 0 and s["undone"] == 0 and "!" not in s["class"] and s["class"].startswith("I")
            s["eligible_for_auto"] = bool(clean and total >= min_decisions)
            s["decisions"] = total
        return sorted(stats.values(), key=lambda s: s["class"])

    # ------------------------------------------------------------------
    # mentions that were left unresolved
    # ------------------------------------------------------------------
    def mention_list(self) -> list[dict]:
        """Unresolved wordings, grouped, most frequent first."""
        groups: dict[str, dict] = {}
        cond, args = self._visible_sql()
        for r in self.index.conn.execute(
            "SELECT m.text, m.candidates, r.scope FROM mentions m JOIN records r ON r.id=m.record_id "
            f"WHERE m.entity_id IS NULL AND {cond}", args):
            g = groups.setdefault(nz.key(r["text"]), {"text": r["text"], "count": 0, "scopes": {}, "candidates": set()})
            g["count"] += 1
            g["scopes"][r["scope"]] = g["scopes"].get(r["scope"], 0) + 1
            g["candidates"].update(json.loads(r["candidates"] or "[]"))
        out = sorted(groups.values(), key=lambda g: -g["count"])
        for g in out:
            g["candidates"] = sorted(g["candidates"])
        return out

    def _unresolved(self, text: str, scope: str | None, record: str | None) -> list:
        cond, args = self._visible_sql()
        rows = self.index.conn.execute(
            "SELECT m.record_id, m.text, r.scope FROM mentions m JOIN records r ON r.id=m.record_id "
            f"WHERE m.entity_id IS NULL AND {cond}", args).fetchall()
        k = nz.key(text)
        return [r for r in rows if nz.key(r["text"]) == k and (record is None or r["record_id"] == record)
                and (scope is None or r["scope"] == scope or r["scope"].startswith(scope + "/"))]

    def mention_link(self, text: str, entity: str, *, scope: str | None = None, record: str | None = None,
                     by: str = "user") -> dict:
        """Tie unresolved mentions of ``text`` to an entity. The decision goes to the journal; record files stay as written."""
        with self.store.lock():
            self.index.sync()
            eid = self._need(entity, "entity", scope)
            rows = self._unresolved(text, scope, record)
            for r in rows:
                self.store.journal("links", {"op": "link", "record": r["record_id"], "text": r["text"], "id": eid,
                                             "scope": r["scope"], "by": by})
            for rid in {r["record_id"] for r in rows}:
                self.index.reindex_record(rid)
            return {"linked": len(rows), "text": text, "id": eid, "by": by}

    def mention_unlink(self, text: str, *, record: str | None = None, by_rule: str | None = None,
                       reason: str = "") -> dict:
        """Take back links made after writing: one record's, or all those a rule made."""
        with self.store.lock():
            self.index.sync()
            k, undone = nz.key(text), []
            for (rid, key), _ in list(self.index.link_overlay().items()):
                if key != k or (record and rid != record):
                    continue
                last = [j for j in self.store.read_journal("links")
                        if j["record"] == rid and j.get("text") is not None and nz.key(j["text"]) == k][-1]
                if by_rule and last.get("by") != by_rule:
                    continue
                self.store.journal("links", {"op": "unlink", "record": rid, "text": last["text"], "was": last["id"],
                                             "was_by": last.get("by"), "reason": reason})
                undone.append(rid)
            for rid in undone:
                self.index.reindex_record(rid)
            return {"unlinked": len(undone), "text": text}

    def mention_suggest(self, min_decisions: int = 5) -> list[dict]:
        """Weak names a person has tied to the same entity every time, per top-level scope.

        These are candidates for a scoped name. Adding one stays a human decision.
        """
        stats: dict[tuple[str, str], dict] = {}
        state: dict[tuple[str, str], dict] = {}
        for j in self.store.read_journal("links"):
            if j.get("text") is None:
                continue
            key = (j["record"], nz.key(j["text"]))
            if j["op"] == "link" and j.get("id") and not str(j.get("by", "")).startswith("rule:"):
                state[key] = j
            elif j["op"] == "unlink":
                state.pop(key, None)
                if str(j.get("was_by", "")).startswith("rule:"):  # a person corrected a rule
                    top = (j.get("scope") or "").split("/")[0]
                    stats.setdefault((nz.key(j["text"]), top), {"ids": {}, "text": j["text"], "corrected": 0})
        for (rid, k), j in state.items():
            top = (j.get("scope") or "").split("/")[0]
            s = stats.setdefault((k, top), {"ids": {}, "text": j["text"], "corrected": 0})
            s["ids"][j["id"]] = s["ids"].get(j["id"], 0) + 1
        out = []
        for (k, top), s in stats.items():
            total = sum(s["ids"].values())
            if len(s["ids"]) == 1 and total >= min_decisions:
                eid = next(iter(s["ids"]))
                ent = self.index.entity(eid) or {}
                if any(nz.key(x["text"]) == k and x["scope"] == top for x in ent.get("scoped_names", [])):
                    continue
                out.append({"text": s["text"], "scope": top, "id": eid, "decisions": total,
                            "remaining": len(self._unresolved(s["text"], top, None))})
        return sorted(out, key=lambda x: -x["decisions"])

    def mention_apply(self) -> dict:
        """Resolve unresolved mentions that a scoped name now decides. Each link is journaled as made by a rule."""
        with self.store.lock():
            self.index.sync()
            rows = self.index.conn.execute(
                "SELECT m.record_id, m.text, r.scope FROM mentions m JOIN records r ON r.id=m.record_id "
                "WHERE m.entity_id IS NULL").fetchall()
            blocked = self._blocked()
            done: dict[str, int] = {}
            touched = set()
            skipped = 0
            for r in rows:
                res = self.resolve(r["text"], scope=r["scope"], everything=True)
                if res["tier"] == "S":
                    if res["resolved"] in blocked.get((r["record_id"], nz.key(r["text"])), ()):
                        skipped += 1  # a person took this link back once; the rule does not redo it
                        continue
                    self.store.journal("links", {"op": "link", "record": r["record_id"], "text": r["text"],
                                                 "id": res["resolved"], "scope": r["scope"], "by": "rule:scoped-name",
                                                 "rule": res["rule"]})
                    done[r["text"]] = done.get(r["text"], 0) + 1
                    touched.add(r["record_id"])
            self.index.reindex_records(touched)
            return {"linked": sum(done.values()), "by_text": done, "skipped_as_taken_back": skipped}

    def _blocked(self) -> dict[tuple[str, str], set[str]]:
        """(record, mention key) -> entities a person took back for that mention."""
        out: dict[tuple[str, str], set[str]] = {}
        for j in self.store.read_journal("links"):
            if j.get("op") == "link" and j.get("detached"):
                out.setdefault((j["record"], nz.key(j["text"])), set()).add(j["detached"])
        return out

    @staticmethod
    def name_in_text(name: str, text: str) -> bool:
        """Whether a strong name appears in a text. Names with Japanese letters match as a substring (spaces
        ignored); Latin names match as a whole word, so 'note-tool' is not found in 'note-tool-system'."""
        return Memory._name_test(name)(nz.fold(text), nz.key(text))

    @staticmethod
    def _name_test(name: str):
        """The test above for one name, taking a text already folded and keyed (for many texts)."""
        k = nz.fold(name)
        if any(nz.is_cjk(ch) for ch in k):
            key = nz.key(k)
            return lambda fold, keyed: len(key) >= 2 and key in keyed
        pat = re.compile(rf"(?<![a-z0-9_-]){re.escape(k)}(?![a-z0-9_-])")
        return lambda fold, keyed: len(k) >= 3 and k in fold and pat.search(fold) is not None

    def entity_scan(self, entity: str | None = None, *, apply: bool = False, by: str = "rule:name") -> dict:
        """Find records whose text holds an entity's name or strong alias but that are not tied to it.

        Used after adding an entity to the ledger: records written before it existed could not name it.
        With ``apply`` each tie is journaled as an 'attach' made by a rule, so 'amem explain' shows the
        name that made it and 'amem detach' takes it back. A tie a person took back is not redone.
        Weak names are never used here (they do not decide an entity on their own).
        """
        with self.store.lock():
            self.index.sync()
            conn = self.index.conn
            if entity:
                eids = [self._need(entity, "entity", None)]
            else:
                eids = [r["id"] for r in conn.execute("SELECT id FROM entities WHERE merged_into IS NULL ORDER BY id")]
            state: dict[tuple[str, str], str] = {}
            for j in self.store.read_journal("links"):
                if j.get("op") in ("detach", "attach"):
                    state[(j["record"], j["id"])] = j["op"]
            records = []
            for r in conn.execute("SELECT id, summary, body FROM records ORDER BY id"):
                text = f"{r['summary']}\n{r['body'] or ''}"
                records.append((r["id"], r["summary"], nz.fold(text), nz.key(text)))
            found: list[dict] = []
            skipped = 0
            for eid in eids:
                ent = self.index.entity(eid) or {}
                names = [(n, self._name_test(n)) for n in [ent.get("name"), *ent.get("aliases", [])] if n]
                ids = set(self.index.merged_ids(eid))
                tied = {r["record_id"] for r in conn.execute(
                    f"SELECT record_id FROM record_entities WHERE entity_id IN ({','.join('?' * len(ids))})", list(ids))}
                for rid, summary, fold, keyed in records:
                    if rid in tied:
                        continue
                    hit = next((n for n, test in names if test(fold, keyed)), None)
                    if not hit:
                        continue
                    if any(state.get((rid, i)) == "detach" for i in ids):
                        skipped += 1  # someone took this tie back; the rule does not redo it
                        continue
                    found.append({"record": rid, "summary": summary, "entity": eid, "name": hit})
            if apply:
                for f in found:
                    self.store.journal("links", {"op": "attach", "record": f["record"], "id": f["entity"], "by": by,
                                                 "rule": {"entity": f["entity"], "text": f["name"]},
                                                 "reason": f"name '{f['name']}' in the text"})
                self.index.reindex_records({f["record"] for f in found})
            by_entity: dict[str, int] = {}
            for f in found:
                by_entity[f["entity"]] = by_entity.get(f["entity"], 0) + 1
            return {"applied": apply, "ties": found, "by_entity": by_entity, "skipped_as_taken_back": skipped}

    # ------------------------------------------------------------------
    # why a record is tied to an entity, and taking a tie back
    # ------------------------------------------------------------------
    def _merge_steps(self, stored: str) -> list[dict]:
        steps, cur, seen = [], stored, {stored}
        merges = [j for j in self.store.read_journal("identity") if j.get("op") == "merge"]
        while True:
            ent = self.index.entity(cur) or {}
            nxt = ent.get("merged_into")
            if not nxt or nxt in seen:
                return steps
            last = [j for j in merges if j["src"] == cur and j["into"] == nxt]
            j = last[-1] if last else {}
            steps.append({"step": "merged", "from": cur, "into": nxt, "by": j.get("by"), "at": j.get("at"),
                          "class": j.get("class"), "reason": j.get("reason"),
                          "fix": f"amem entity unmerge {cur} --reason '...'   (if {cur} is not the same thing as {nxt})"})
            seen.add(nxt)
            cur = nxt

    def _names(self, eid: str) -> list[str]:
        e = self.index.entity(eid) or {}
        return [n for n in [e.get("name"), *e.get("aliases", []), *e.get("short_names", []),
                            *(f["name"] for f in e.get("former_names", []))] if n]

    def explain(self, rid: str, entity: str | None = None) -> dict:
        """Every tie between a record and an entity, with the decision or rule that made it and how to undo it."""
        row = self.index.conn.execute("SELECT path FROM records WHERE id=?", (rid,)).fetchone()
        if not row:
            raise MemoryError_("unknown_record", f"no record with id '{rid}'", "find the id with 'amem search'")
        if not self.record_visible(rid):
            raise MemoryError_("outside_view", f"record '{rid}' is not shown in the '{self.view}' view")
        rec, body = self.store.load_record(self.store.root / row["path"])
        text = nz.key(" ".join([rec.summary, body]))
        jr = [j for j in self.store.read_journal("links") if j.get("record") == rid]
        detached, attached = self.index.entity_overlay()
        overlay = self.index.link_overlay()
        scoped = {(r["entity_id"], nz.key(r["raw"]), r["scope"]) for r in
                  self.index.conn.execute("SELECT entity_id, raw, scope FROM entity_scoped")}

        def written(field: str, eid: str, mtext: str | None = None) -> dict:
            st = {"step": "written in the record", "field": field, "by": rec.author, "at": rec.recorded_at,
                  "origin": rec.origin}
            if mtext:
                st["text"] = mtext
            found = [n for n in self._names(eid) if len(nz.key(n)) >= 2 and nz.key(n) in text]
            if found:
                st["names_in_text"] = found
                st["fix_name"] = [f"amem entity unalias {eid} '{n}'   (if '{n}' does not stand for {eid})"
                                  for n in found if nz.key(n) != nz.key((self.index.entity(eid) or {}).get("name", ""))]
            return st

        items: list[tuple[str, str, list[dict], str | None]] = []
        taken_back: list[dict] = []
        ann = self.index.annotations()
        if rid in ann["subject"]:
            last = [j for j in self.store.read_journal("annotations")
                    if j.get("record") == rid and j.get("op") == "subject"][-1]
            if ann["subject"][rid]:
                items.append(("subject", ann["subject"][rid], [{"step": "subject set later", "by": last.get("by"),
                              "at": last.get("at"), "reason": last.get("reason"),
                              "fix": f"amem annotate subject {rid} --undo   (back to what the record says)"}], None))
        elif rec.subject:
            (taken_back if (rid, rec.subject) in detached else items).append(
                ("subject", rec.subject, [written("subject", rec.subject)], None))
        elif self.index.scope_rule(rec.scope, rec.source):
            ru = self.index.scope_rule(rec.scope, rec.source)
            st = {"step": "subject from the source file" if ru["scope"].startswith("source:") else "subject from the scope", "by": f"rule:scope-subject", "at": ru.get("at"),
                  "reason": ru.get("reason"), "rule": {"scope": ru["scope"], "entity": ru["id"]},
                  "fix": f"amem annotate subject {rid} <entity>   (another subject; no entity: none)",
                  "fix_rule": f"amem annotate scope-subject '{ru['scope']}' --undo   (if the rule itself is wrong)"}
            (taken_back if (rid, ru["id"]) in detached else items).append(("subject", ru["id"], [st], None))
        for e in rec.entities:
            (taken_back if (rid, e) in detached else items).append(("entity", e, [written("entities", e)], None))
        for m in rec.mentions:
            key = (rid, nz.key(m.text))
            if key in overlay:
                last = [j for j in jr if j.get("op") == "link" and j.get("text") is not None
                        and nz.key(j["text"]) == key[1]][-1]
                st = {"step": "linked later", "by": last.get("by"), "at": last.get("at"), "text": m.text}
                if last.get("rule"):
                    ru = last["rule"]
                    st["rule"] = ru
                    st["rule_still_present"] = (ru["entity"], nz.key(ru["text"]), ru["scope"]) in scoped
                    st["fix_rule"] = (f"amem entity unalias {ru['entity']} '{ru['text']}' --scope {ru['scope']}"
                                      f"   (if '{ru['text']}' does not always mean {ru['entity']} in {ru['scope']})")
                if last.get("detached"):
                    taken_back.append(("mention", last["detached"], [st], m.text))
                if overlay[key]:
                    items.append(("mention", overlay[key], [st], m.text))
            elif m.id:
                items.append(("mention", m.id, [written("mentions", m.id, m.text)], m.text))
        for e in sorted(attached.get(rid, ())):
            last = [j for j in jr if j.get("op") == "attach" and j["id"] == e][-1]
            st = {"step": "attached later", "by": last.get("by"), "at": last.get("at"), "reason": last.get("reason")}
            if last.get("rule"):
                st["rule"] = last["rule"]
            if last.get("rule") and nz.key(last["rule"]["text"]) != nz.key((self.index.entity(e) or {}).get("name", "")):
                st["fix_name"] = [f"amem entity unalias {e} '{last['rule']['text']}'   "
                                  f"(if '{last['rule']['text']}' does not stand for {e}; ties already made stay until detached)"]
            items.append(("attached", e, [st], None))

        target = self._need(entity, "entity", None) if entity else None
        narrower = dict(self.index.narrower(target)) if target else {}
        links = []
        for role, stored, steps, mtext in items:
            try:
                live = self.index.follow_merge(stored)
            except LookupError:
                live = stored
            steps = steps + self._merge_steps(stored)
            if target and live != target:
                if live not in narrower:
                    continue
                steps.append({"step": "narrower", "path": narrower[live], "to": target,
                              "fix": f"edit instance_of / broader / part_of of {live} if it does not belong under {target}"})
            link = {"entity": live, "name": (self.index.entity(live) or {}).get("name"), "role": role,
                    "stored_as": stored, "names": self._names(live), "how": steps,
                    "fix": f"amem detach {rid} {live} --reason '...'   (this record only)"}
            if mtext:
                link["text"] = mtext
            links.append(link)
        out = {"record": rid, "summary": rec.summary, "links": links}
        if taken_back:
            out["taken_back"] = [{"entity": e, "role": role, "text": t} for role, e, _, t in taken_back]
        return out

    def ties(self, entity: str | None = None, *, text: str | None = None, by: str | None = None,
             scope: str | None = None, limit: int = 200) -> dict:
        """List ties with their reasons, filtered, so that a person or an agent can review them in bulk.

        ``by`` matches how a tie was made: 'written', 'user', 'rule:scoped-name', 'merged', 'attached'.
        """
        conn = self.index.conn
        eid = self._need(entity, "entity", None) if entity else None
        cond, args = self._visible_sql()
        q = f"SELECT DISTINCT r.id, r.summary, r.sort_at FROM records r JOIN record_entities re ON re.record_id=r.id WHERE {cond}"
        if eid:
            ids = self.index.merged_ids(eid)
            q += f" AND re.entity_id IN ({','.join('?' * len(ids))})"
            args += ids
        if scope:
            q += " AND (r.scope=? OR r.scope LIKE ?)"
            args += [scope, scope + "/%"]
        out = []
        for row in conn.execute(q + " ORDER BY r.sort_at, r.seq", args).fetchall():
            for x in self.explain(row["id"], eid)["links"]:
                if eid and x["entity"] != eid:
                    continue
                if text and nz.key(text) != nz.key(x.get("text") or ""):
                    continue
                kinds = set()
                for st in x["how"]:
                    kinds.add({"written in the record": "written", "linked later": st.get("by"),
                               "merged": "merged", "attached later": "attached"}.get(st["step"], st["step"]))
                    if st["step"] in ("attached later", "subject from the scope") and str(st.get("by", "")).startswith("rule:"):
                        kinds.add(st["by"])
                if by and by not in kinds:
                    continue
                out.append({"record": row["id"], "summary": row["summary"],
                    "entity": x["entity"], "role": x["role"], "text": x.get("text"), "made_by": sorted(k for k in kinds if k),
                    "fix": x["fix"]})
                if len(out) >= limit:
                    return {"ties": out, "truncated": True}
        return {"ties": out, "truncated": False}

    def _record_exists(self, rid: str) -> None:
        if not self.index.conn.execute("SELECT 1 FROM records WHERE id=?", (rid,)).fetchone():
            raise MemoryError_("unknown_record", f"no record with id '{rid}'", "find the id with 'amem search'")

    def annotate_subject(self, rid: str, entity: str | None, *, undo: bool = False, reason: str = "",
                         by: str = "user") -> dict:
        """Set what a record is about after it was written. The file stays as written."""
        with self.store.lock():
            self.index.sync()
            self._record_exists(rid)
            if undo:
                self.store.journal("annotations", {"op": "subject_undo", "record": rid, "by": by, "reason": reason})
                eid = None
            else:
                eid = self._need(entity, "subject", None) if entity else None
                self.store.journal("annotations", {"op": "subject", "record": rid, "id": eid, "by": by, "reason": reason})
            self.index.reindex_record(rid)
            row = self.index.conn.execute("SELECT subject FROM records WHERE id=?", (rid,)).fetchone()
            return {"record": rid, "subject": row["subject"]}

    def annotate_supersedes(self, new: str, old: str, *, undo: bool = False, reason: str = "",
                            by: str = "user") -> dict:
        """Record after writing that ``new`` replaces ``old`` (or, with ``undo``, that it does not)."""
        with self.store.lock():
            self.index.sync()
            self._record_exists(new)
            self._record_exists(old)
            if new == old:
                raise MemoryError_("same_record", "a record cannot replace itself")
            if not undo:
                chain, stack = set(), [old]
                while stack:
                    cur = stack.pop()
                    if cur == new:
                        raise MemoryError_("supersedes_loop", f"'{old}' already (indirectly) replaces '{new}'")
                    if cur not in chain:
                        chain.add(cur)
                        stack += [r["dst"] for r in self.index.conn.execute(
                            "SELECT dst FROM links WHERE src=? AND kind='supersedes'", (cur,))]
            self.store.journal("annotations", {"op": "not_supersedes" if undo else "supersedes", "record": new,
                                               "old": old, "by": by, "reason": reason})
            self.index.reindex_record(new)
            return {"record": new, "supersedes": [r["dst"] for r in self.index.conn.execute(
                "SELECT dst FROM links WHERE src=? AND kind='supersedes'", (new,))]}

    def annotate_date(self, rid: str, date: str | None, *, undo: bool = False, correct: bool = False,
                      reason: str = "", by: str = "user") -> dict:
        """Give a record written without a date the date it belongs to (e.g. from the log file's name).

        The file stays as written. A date written in the record wins over this one, unless ``correct``
        is given (the written date is wrong, e.g. a deadline taken for the day it happened); then a
        reason is required, and ``undo`` brings the written date back.
        """
        with self.store.lock():
            self.index.sync()
            self._record_exists(rid)
            if undo:
                self.store.journal("annotations", {"op": "date_undo", "record": rid, "by": by, "reason": reason})
            else:
                if not date or not re.fullmatch(r"\d{4}-\d{2}-\d{2}(T[\d:]+([+-]\d{2}:\d{2}|Z)?)?", date):
                    raise MemoryError_("bad_date", f"'{date}' is not a date", "use YYYY-MM-DD")
                if correct and not reason:
                    raise MemoryError_("reason_required", "say why the written date is wrong", "--reason '...'")
                entry = {"op": "date", "record": rid, "date": date, "by": by, "reason": reason}
                if correct:
                    entry["correct"] = True
                self.store.journal("annotations", entry)
            self.index.reindex_record(rid)
            row = self.index.conn.execute("SELECT occurred_at FROM records WHERE id=?", (rid,)).fetchone()
            return {"record": rid, "occurred_at": row["occurred_at"]}

    def scope_subject(self, scope: str | None = None, entity: str | None = None, *, undo: bool = False,
                      reason: str = "", by: str = "user") -> dict:
        """Records in SCOPE (a pattern such as 'abw/shop-system-*') are about ENTITY unless a subject is
        written in the record or set for it. With no arguments, list the rules."""
        if scope is None:
            return {"rules": [{"scope": j["scope"], "entity": j["id"], "by": j.get("by"), "reason": j.get("reason")}
                              for j in self.index.annotations()["scope_subject"].values()]}
        with self.store.lock():
            self.index.sync()
            if undo:
                if scope not in self.index.annotations()["scope_subject"]:
                    raise MemoryError_("no_such_rule", f"no scope-subject rule for '{scope}'")
                self.store.journal("annotations", {"op": "scope_subject_undo", "scope": scope, "by": by, "reason": reason})
                eid = None
            else:
                eid = self._need(entity, "subject", None)
                self.store.journal("annotations", {"op": "scope_subject", "scope": scope, "id": eid, "by": by,
                                                   "reason": reason})
            self.index.reindex_all_records()
            n = self.index.conn.execute("SELECT count(*) FROM records WHERE subject=?", (eid,)).fetchone()[0] if eid else 0
            return {"scope": scope, "entity": eid, "records_with_this_subject": n}

    def annotate_written(self, rid: str, at: str, *, reason: str = "", by: str = "user") -> dict:
        """When the text of a record was first written (e.g. the commit that added the line it was imported from).
        Used only to order records that share a date; the date itself does not change."""
        with self.store.lock():
            self.index.sync()
            self._record_exists(rid)
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?([+-]\d{2}:\d{2}|Z)", at or ""):
                raise MemoryError_("bad_time", f"'{at}' is not a time with a zone", "use e.g. 2026-12-05T14:03:00+09:00")
            self.store.journal("annotations", {"op": "written", "record": rid, "at": at, "by": by, "reason": reason})
            self.index.reindex_record(rid)
            return {"record": rid, "written_at": at}

    def pin_records(self, pins: dict[str, dict], *, by: str = "amem import") -> None:
        """Tell after writing where the texts of records stand in a repository (record id -> models.Pin)."""
        pins = {rid: Pin.model_validate(p).model_dump(exclude_none=True) for rid, p in pins.items()}
        with self.store.lock():
            self.store.journal_all("annotations", [{"op": "pin", "record": rid, "pin": p, "by": by} for rid, p in pins.items()])
            self.index.sync()

    def annotate_related(self, src: str, dst: str, *, undo: bool = False, reason: str = "",
                         by: str = "user") -> dict:
        """Record after writing that ``src`` refers to ``dst`` (a log line naming a pull request, for
        example), or with ``undo`` that it does not. Links written in a record can be taken back too."""
        with self.store.lock():
            self.index.sync()
            self._record_exists(src)
            self._record_exists(dst)
            if src == dst:
                raise MemoryError_("same_record", "give two different records")
            self.store.journal("annotations", {"op": "not_related" if undo else "related", "record": src,
                                               "other": dst, "by": by, "reason": reason})
            self.index.reindex_record(src)
            return {"record": src, "related": self.index.linked(src, "related")}

    def entity_identify(self, ref: str, identifiers: list[str], *, by: str = "user") -> dict:
        """Add identifiers (kind:value, such as github:octocat or email:a@example.com) to an entity.
        An identifier another entity already holds is refused: it would decide two entities at once."""
        with self.store.lock():
            self.index.sync()
            eid = self._need(ref, "entity", None)
            ent, _ = self.store.get_entity(eid)
            added = []
            for raw in identifiers:
                kind, sep, value = raw.partition(":")
                if not sep or not kind or not value:
                    raise MemoryError_("invalid_entity", f"identifier '{raw}' must be <kind>:<value>, e.g. github:octocat")
                held = {r["entity_id"] for r in self.index.conn.execute(
                    "SELECT entity_id FROM entity_identifiers WHERE kind=? AND value=?", (kind, nz.key(value)))}
                if held - {eid}:
                    raise MemoryError_("identifier_taken", f"'{raw}' already belongs to '{sorted(held - {eid})[0]}'")
                if nz.key(value) not in {nz.key(v) for v in ent.identifiers.get(kind, [])}:
                    ent.identifiers.setdefault(kind, []).append(value)
                    added.append(raw)
            self._update_entity(ent)
            self.store.journal("identity", {"op": "identify", "id": eid, "added": added, "by": by})
            return {"id": eid, "added": added}

    def annotate_same(self, a: str, b: str, *, undo: bool = False, reason: str = "", by: str = "user") -> dict:
        """Record that two records hold the same fact (copied, or written twice). Search shows one of them."""
        with self.store.lock():
            self.index.sync()
            self._record_exists(a)
            self._record_exists(b)
            if a == b:
                raise MemoryError_("same_record", "give two different records")
            self.store.journal("annotations", {"op": "not_same_as" if undo else "same_as", "record": a, "other": b,
                                               "by": by, "reason": reason})
            self.index.reindex_record(a)
            self.index.reindex_record(b)
            return {"record": a, "same_as": self.index.same_group(a)[1:]}

    def detach(self, rid: str, entity: str, *, to: str | None = None, reason: str = "", by: str = "user") -> dict:
        """Take back the ties between one record and one entity (optionally re-tie them to another).

        The record file stays as written; the decision goes to journal/links.jsonl,
        and rules do not redo a tie a person took back.
        """
        with self.store.lock():
            self.index.sync()
            target = self._need(entity, "entity", None)
            to_id = self._need(to, "entity", None) if to else None
            links = [x for x in self.explain(rid, target)["links"] if x["entity"] == target]
            if not links:
                via = self.explain(rid, target)["links"]
                raise MemoryError_("not_linked", f"record '{rid}' is not tied to '{target}' directly",
                                   "it is reached through instance_of / broader / part_of; fix that relation instead"
                                   if via else "see 'amem explain " + rid + "'")
            done = []
            for x in links:
                if x["role"] == "mention":
                    self.store.journal("links", {"op": "link", "record": rid, "text": x["text"], "id": to_id,
                                                 "detached": target, "by": by, "reason": reason})
                else:
                    self.store.journal("links", {"op": "detach", "record": rid, "id": x["stored_as"],
                                                 "role": x["role"], "by": by, "reason": reason})
                done.append({"role": x["role"], "text": x.get("text"), "stored_as": x["stored_as"]})
            if to_id and any(x["role"] != "mention" for x in links):
                self.store.journal("links", {"op": "attach", "record": rid, "id": to_id, "by": by, "reason": reason})
            self.index.reindex_record(rid)
            return {"record": rid, "detached_from": target, "ties": done, "now_tied_to": to_id,
                    "links_now": [{"entity": x["entity"], "role": x["role"]} for x in self.explain(rid)["links"]]}

    def entity_unalias(self, ref: str, names: list[str], scope: str | None = None, reason: str = "",
                       by: str = "user") -> dict:
        """Remove names from an entity. Removing a scoped name also takes back the ties that name made."""
        with self.store.lock():
            self.index.sync()
            eid = self._need(ref, "entity", None)
            ent, _ = self.store.get_entity(eid)
            keys = {nz.key(n) for n in names}
            removed: list[str] = []
            undone: list[str] = []
            if scope:
                keep = [x for x in ent.scoped_names if not (nz.key(x.text) in keys and x.scope == scope)]
                removed = [x.text for x in ent.scoped_names if x not in keep]
                ent.scoped_names = keep
                for (rid, k), _ in list(self.index.link_overlay().items()):
                    if k not in keys:
                        continue
                    last = [j for j in self.store.read_journal("links") if j.get("record") == rid
                            and j.get("op") == "link" and j.get("text") is not None and nz.key(j["text"]) == k][-1]
                    ru = last.get("rule") or {}
                    if ru.get("entity") == eid and ru.get("scope") == scope and nz.key(ru.get("text", "")) == k:
                        self.store.journal("links", {"op": "unlink", "record": rid, "text": last["text"],
                                                     "was": last["id"], "was_by": last.get("by"),
                                                     "reason": reason or "scoped name removed"})
                        undone.append(rid)
            else:
                if nz.key(ent.name) in keys:
                    raise MemoryError_("cannot_remove_name", f"'{ent.name}' is the name of '{eid}'",
                                       "if the entity is really two things, add the other one and use 'amem detach --to'")
                removed = [n for n in [*ent.aliases, *ent.short_names] if nz.key(n) in keys]
                ent.aliases = [n for n in ent.aliases if nz.key(n) not in keys]
                ent.short_names = [n for n in ent.short_names if nz.key(n) not in keys]
            if not removed:
                raise MemoryError_("no_such_name", f"'{eid}' has none of {names}" + (f" in scope '{scope}'" if scope else ""))
            self._update_entity(ent)
            self.store.journal("identity", {"op": "unalias", "id": eid, "removed": removed, "scope": scope,
                                            "by": by, "reason": reason, "unlinked": undone})
            for rid in undone:
                self.index.reindex_record(rid)
            recheck = [r["id"] for r in self.index.conn.execute(
                "SELECT DISTINCT r.id, r.summary, r.body FROM records r JOIN record_entities re ON re.record_id=r.id "
                "WHERE re.entity_id=? AND re.role IN ('subject','entity')", (eid,))
                if any(k in nz.key(r["summary"] + " " + (r["body"] or "")) for k in keys)] if not scope else []
            return {"id": eid, "removed": removed, "scope": scope, "unlinked": len(undone),
                    "records_to_recheck": recheck,
                    "note": None if scope else "records written with this entity stay tied; check them with 'amem explain' and take back with 'amem detach'"}

    def scoped_stats(self) -> list[dict]:
        """For each scoped name: how many ties it made, and how many a person took back."""
        made: dict[tuple, int] = {}
        back: dict[tuple, int] = {}
        current: dict[tuple[str, str], dict] = {}
        for j in self.store.read_journal("links"):
            if j.get("text") is None:
                continue
            key = (j["record"], nz.key(j["text"]))
            prev = current.get(key)
            prule = prev.get("rule") if prev else None
            if prule and (j.get("op") == "unlink" and j.get("reason") != "scoped name removed" or j.get("detached")):
                rk = (prule["entity"], nz.key(prule["text"]), prule["scope"])
                back[rk] = back.get(rk, 0) + 1
            if j.get("op") == "link":
                current[key] = j
            elif j.get("op") == "unlink":
                current.pop(key, None)
        for j in current.values():
            if j.get("rule"):
                rk = (j["rule"]["entity"], nz.key(j["rule"]["text"]), j["rule"]["scope"])
                made[rk] = made.get(rk, 0) + 1
        out = []
        for r in self.index.conn.execute("SELECT entity_id, raw, scope FROM entity_scoped ORDER BY entity_id"):
            rk = (r["entity_id"], nz.key(r["raw"]), r["scope"])
            out.append({"entity": r["entity_id"], "text": r["raw"], "scope": r["scope"],
                        "ties": made.get(rk, 0), "taken_back": back.get(rk, 0)})
        return out

    # ------------------------------------------------------------------
    # read
    # ------------------------------------------------------------------
    @staticmethod
    def context(r) -> str:
        """Where a record was written: the last part of its scope and its headings ('shop-system-p1-x › 決定')."""
        parts = [(r["scope"] or "").rsplit("/", 1)[-1]] + ([r["topics"]] if r["topics"] else [])
        return " › ".join(p for p in parts if p)

    def _row(self, r, full: bool = False) -> dict:
        d = {k: r[k] for k in ("id", "type", "summary", "occurred_at", "recorded_at", "subject", "scope", "origin", "trust")}
        d["context"] = self.context(r)
        if full:  # the whole text and where it came from, so a reader needs no second call per record
            d["body"] = r["body"]
            d["source"] = r["source"]
            if r["pin"]:
                d["pin"] = json.loads(r["pin"])
        by = self.index.superseded_by(r["id"])
        if by:
            d["superseded_by"] = by
        same = self.index.same_group(r["id"])[1:]
        if same:
            d["same_as"] = same
        return d

    def _vectors(self):
        """(VectorStore, Reranker or None), or None when vector search is not available."""
        if self._vec is None:
            from . import vectors
            if self._embedder is None and not vectors.available():
                self._vec = False
            else:
                emb = self._embedder or vectors.Embedder()
                rr = self._reranker if (self._reranker is not None or self._embedder is not None) else (
                    vectors.Reranker() if os.environ.get("AMEM_RERANK", "on").lower() not in ("off", "0", "no") else None)
                self.store.index_dir.mkdir(parents=True, exist_ok=True)
                self._vec = (vectors.VectorStore(self.store.index_dir, emb), rr)
        return self._vec or None

    def search(self, query: str | None = None, *, method: str | None = None, **kw) -> dict:
        """Search records. ``method``: 'hybrid' (full text + vectors, then reranked; the default when
        the vector packages are installed), 'vector', or 'fts' (full text only)."""
        if method not in (None, "fts", "vector", "hybrid"):
            raise MemoryError_("invalid_method", "method must be fts, vector or hybrid")
        if not query or method == "fts":
            return self._search_fts(query, **kw)
        vec = self._vectors()
        if vec is None:
            if method:
                raise MemoryError_("vectors_unavailable", "vector search needs the optional packages",
                                   "uv sync --extra vector, or use --method fts")
            return self._search_fts(query, **kw)
        return self._search_vec(query, vec, hybrid=method != "vector", **kw)

    def _search_vec(self, query: str, vec, *, hybrid: bool, entity: str | None = None, with_narrower: bool = False,
                    type: str | None = None, scope: str | None = None, since: str | None = None,
                    until: str | None = None, include_superseded: bool = False, any_term: bool = False,
                    limit: int = 10, explain: bool = False, full: bool = False) -> dict:
        from .vectors import rrf
        store, reranker = vec
        filt = dict(entity=entity, with_narrower=with_narrower, type=type, scope=scope, since=since, until=until,
                    include_superseded=include_superseded)
        allowed = set(self._search_fts(None, **filt, limit=1_000_000, ids_only=True)["results"])  # pass the filters
        if not allowed:
            return {"results": [], "note": None}
        texts = {}
        for r in self.index.conn.execute("SELECT id, summary, body, scope, topics FROM records"):
            if r["id"] in allowed:
                texts[r["id"]] = (self.context(r) + "\n" + (r["body"] or r["summary"]))[:2000]
        ids, M = store.matrix(texts)
        sims = M @ store.query(query)
        by_vec = [ids[i] for i in sims.argsort()[::-1][:50]]
        ranked = by_vec
        if hybrid:
            by_fts = [x["id"] for x in self._search_fts(query, **filt, any_term=any_term, limit=50)["results"]]
            ranked = rrf(by_fts, by_vec)
        out, seen = [], set()
        for rid in ranked:  # one record per same-fact group
            if rid not in seen:
                seen.update(self.index.same_group(rid))
                out.append(rid)
        missing = [r for r in out if r not in texts]  # another copy of a same-fact group, found by full text
        if missing:
            for r in self.index.conn.execute(
                    f"SELECT id, summary, body, scope, topics FROM records WHERE id IN ({','.join('?' * len(missing))})", missing):
                texts[r["id"]] = (self.context(r) + "\n" + (r["body"] or r["summary"]))[:2000]
        how = "full text + vectors" if hybrid else "vectors"
        score: dict[str, float] = {}
        if reranker is not None:
            head = out[:RERANK_TOP]
            sc = reranker.scores(query, [texts[r] for r in head])
            score = {r: round(float(x), 3) for x, r in zip(sc, head)}
            out = [r for _, r in sorted(zip(sc, head), key=lambda x: -x[0])] + out[RERANK_TOP:]
            how += ", reranked"
        rows = {r["id"]: r for r in self.index.conn.execute(
            f"SELECT * FROM records WHERE id IN ({','.join('?' * len(out[:limit]))})", out[:limit])} if out else {}
        results = []
        for rid in out[:limit]:
            d = self._row(rows[rid], full)
            if rid in score:
                d["score"] = score[rid]
            if explain:
                d["why"] = self._why(rows[rid], query, self._need(entity, "entity", scope) if entity else None)
            results.append(d)
        note, match = None, None
        match_q = nz.fts_query(query, False)
        fts_hits = (self.index.conn.execute("SELECT count(*) FROM (SELECT 1 FROM rec_fts WHERE rec_fts MATCH ? LIMIT 1000)",
                                            (match_q,)).fetchone()[0] if match_q else 0)
        if score:
            best = max(score.values())
            match = "none" if best < WEAK_SCORE else "weak" if best < WEAK_SCORE + 2 else "close"
            if match == "none":
                note = (f"no close match: the best reranker score is {best:.2f} (below {WEAK_SCORE}); "
                        "the memory may hold nothing on this")
            elif match == "weak":
                note = (f"weak match: the best reranker score is {best:.2f}; {fts_hits} record(s) hold every word "
                        "of the query" + ("; the memory may hold nothing on this" if not fts_hits else ""))
        return {"results": results, "note": note, "method": how, "match": match,
                "close_match": match != "none" if match else None, "fts_hits": fts_hits}

    def _search_fts(self, query: str | None = None, *, entity: str | None = None, with_narrower: bool = False,
                    type: str | None = None, scope: str | None = None, since: str | None = None,
                    until: str | None = None, include_superseded: bool = False, any_term: bool = False,
                    limit: int = 10, explain: bool = False, full: bool = False, ids_only: bool = False) -> dict:
        """``ids_only``: only the ids (one per same-fact group), for the vector search to filter by."""
        conn = self.index.conn
        cond, cargs = self._visible_sql()
        where, args, via = [cond], list(cargs), {}
        if entity:
            eid = self._need(entity, "entity", scope)
            ids = {x: "" for x in self.index.merged_ids(eid)}
            if with_narrower:
                for nid, path in self.index.narrower(eid):
                    for x in self.index.merged_ids(nid):
                        ids.setdefault(x, f"{nid} ({path})")
            via = ids
            where.append(f"r.id IN (SELECT record_id FROM record_entities WHERE entity_id IN ({','.join('?' * len(ids))}))")
            args += list(ids)
        if type:
            where.append("r.type=?"); args.append(type)
        if scope:
            where.append("(r.scope=? OR r.scope LIKE ? OR r.scope='global')"); args += [scope, scope + "/%"]
        if since:
            where.append("r.sort_at>=?"); args.append(since)
        if until:
            where.append("r.sort_at<=?"); args.append(until + "￿")
        if not include_superseded:
            where.append("r.id NOT IN (SELECT dst FROM links WHERE kind='supersedes')")
        match = nz.fts_query(query, any_term) if query else None
        if query and not match:
            return {"results": [], "note": "the query holds nothing searchable"}
        if match:
            sql = (f"SELECT r.*, bm25(rec_fts) score FROM rec_fts JOIN records r ON r.id=rec_fts.id "
                   f"WHERE rec_fts MATCH ? AND {' AND '.join(where)} ORDER BY score LIMIT ?")
            rows = conn.execute(sql, (match, *args, limit * 3)).fetchall()
            note = None
            if not rows and not any_term:
                # A question written as a sentence rarely has every piece in one record:
                # cut it into two-character pieces and rank records that hold any of them.
                loose = nz.index_terms(query)[0]
                res = self._search_fts(loose, entity=entity, with_narrower=with_narrower, type=type, scope=scope,
                                  since=since, until=until, include_superseded=include_superseded,
                                  any_term=True, limit=limit, explain=explain, full=full)
                res["note"] = "no record holds every word; showing records that hold any part of them"
                return res
        else:
            rows = conn.execute(
                f"SELECT r.* FROM records r WHERE {' AND '.join(where)} ORDER BY r.sort_at DESC, r.seq DESC LIMIT ?",
                (*args, limit * 3)).fetchall()
            note = None
        results = []
        shown: set[str] = set()
        # same-fact links, read once: asking per row cost a query for each of thousands of rows (ids_only)
        same: dict[str, list[str]] = {}
        for x in conn.execute("SELECT src, dst FROM links WHERE kind='same_as'"):
            same.setdefault(x["src"], []).append(x["dst"])
        for r in rows:
            if r["id"] in shown:  # the same fact was already shown through another record
                continue
            shown.update(self.index.same_group(r["id"]) if r["id"] in same else [r["id"]])
            if len(results) >= limit:
                break
            if ids_only:
                results.append(r["id"])
                continue
            d = self._row(r, full)
            if with_narrower and entity:
                hit = [via[x["entity_id"]] for x in conn.execute(
                    "SELECT entity_id FROM record_entities WHERE record_id=?", (r["id"],)) if via.get(x["entity_id"])]
                if hit and not conn.execute(
                    f"SELECT 1 FROM record_entities WHERE record_id=? AND entity_id IN "
                    f"({','.join('?' * len(self.index.merged_ids(eid)))})", (r["id"], *self.index.merged_ids(eid))).fetchone():
                    d["via"] = hit[0]
            if explain:
                d["why"] = self._why(r, query, eid if entity else None)
            results.append(d)
        return {"results": results, "note": note}

    def _why(self, r, query: str | None, entity: str | None) -> dict:
        """Why a search returned this record: where the words matched, and how it is tied to the entity."""
        why: dict = {}
        if query:
            own = nz.key(" ".join([r["summary"], r["body"] or ""]))
            words = []
            for w in nz.fold(query).split(" "):
                if not w:
                    continue
                if nz.key(w) in own:
                    words.append({"word": w, "matched_in": "record text"})
                    continue
                by = [x["entity"] for x in self.explain(r["id"])["links"]
                      if any(nz.key(w) in nz.key(n) for n in x["names"])]
                words.append({"word": w, "matched_in": f"names of {', '.join(by)}" if by else "record text (in part)"})
            why["words"] = words
        if entity:
            why["links"] = self.explain(r["id"], entity)["links"]
        return why

    def show(self, ident: str) -> dict:
        conn = self.index.conn
        r = conn.execute("SELECT * FROM records WHERE id=?", (ident,)).fetchone()
        if r and not self.record_visible(ident):
            raise MemoryError_("outside_view", f"record '{ident}' is not shown in the '{self.view}' view",
                               "use a view that allows it (AMEM_VIEW=personal or all) if you are allowed to see it")
        if r:
            rec, body = self.store.load_record(self.store.root / r["path"])
            d = {k: v for k, v in rec.model_dump().items() if v is not None}
            d["body"] = body
            if r["pin"]:  # written in the record, or found later
                d["pin"] = json.loads(r["pin"])
            d["superseded_by"] = self.index.superseded_by(ident)
            d["related"] = self.index.linked(ident, "related")
            d["referred_by"] = self.index.linked(ident, "related", incoming=True)
            d["path"] = r["path"]
            return {"record": d}
        eid = self._need(ident, "entity", None)
        ent = self.index.entity(eid)
        ent = {k: v for k, v in ent.items() if v not in (None, [], {})}
        recent = self.search(entity=eid, limit=5)["results"]
        return {"entity": ent, "merged_from": [x for x in self.index.merged_ids(eid) if x != eid],
                "narrower": [{"id": i, "via": p} for i, p in self.index.narrower(eid)], "recent_records": recent}

    def show_many(self, ids: list[str]) -> dict:
        """Several records (or entities) at once; one that cannot be shown carries an error instead."""
        out = []
        for i in ids:
            try:
                out.append(self.show(i))
            except MemoryError_ as e:
                out.append({"id": i, "error": e.code, "message": str(e)})
        return {"results": out}

    def timeline(self, entity: str, with_narrower: bool = False, include_superseded: bool = True,
                 limit: int = 200, newest: bool = False, scope: str | None = None, full: bool = False,
                 type: str | None = None, since: str | None = None, until: str | None = None, offset: int = 0) -> dict:
        """Records about an entity by date: oldest first, or with ``newest`` latest first; ``limit`` records from
        ``offset`` on. ``total`` counts every record that matches, so a reader knows when it has seen only a part."""
        res = self.search(entity=entity, with_narrower=with_narrower, include_superseded=include_superseded,
                          scope=scope, type=type, since=since, until=until, limit=1_000_000,
                          full=full)  # newest first (date, then when written, then line)
        rows = res["results"] if newest else res["results"][::-1]
        page = rows[offset:offset + limit]
        res["results"] = page
        res["total"], res["offset"] = len(rows), offset
        res["truncated"] = offset + len(page) < len(rows)
        if res["truncated"]:
            res["next_offset"] = offset + len(page)
            res["note"] = (f"showing {len(page)} of {len(rows)} records ({'newest' if newest else 'oldest'} first); "
                           f"ask again with offset={offset + len(page)} for more, or narrow by type/since/until")
        return res

    def recent(self, entity: str | None = None, *, scope: str | None = None, with_narrower: bool = False,
               since: str | None = None, limit: int = 20, full: bool = False) -> dict:
        """The latest records, newest first: about an entity, inside a scope, or all.
        Records with no date sort by when they were stored; such records are counted in ``undated``."""
        res = self.search(None, entity=entity, scope=scope, with_narrower=with_narrower, since=since, limit=limit,
                          full=full)
        res["undated"] = sum(1 for d in res["results"] if not d["occurred_at"])
        return res

    # ------------------------------------------------------------------
    # checks
    # ------------------------------------------------------------------
    def lint(self) -> dict:
        conn = self.index.conn
        errors: list[dict] = []
        warnings: list[dict] = []

        def err(code, where, msg):
            errors.append({"code": code, "where": where, "message": msg})

        def warn(code, where, msg):
            warnings.append({"code": code, "where": where, "message": msg})

        for r in conn.execute("SELECT path, error FROM files WHERE error IS NOT NULL"):
            err("invalid_file", r["path"], r["error"])
        ents = {r["id"]: json.loads(r["data"]) for r in conn.execute("SELECT id, data FROM entities")}
        recs = {r["id"] for r in conn.execute("SELECT id FROM records")}
        for r in conn.execute("SELECT record_id, entity_id, role FROM record_entities"):
            if r["entity_id"] not in ents:
                err("unknown_entity", r["record_id"], f"{r['role']} points at '{r['entity_id']}', which is not in the ledger")
        for r in conn.execute("SELECT src, dst, kind FROM links"):
            if r["dst"] not in recs:
                err("unknown_record", r["src"], f"{r['kind']} points at '{r['dst']}', which does not exist")
        for eid, e in ents.items():
            if e.get("merged_into"):
                try:
                    self.index.follow_merge(eid)
                except LookupError as ex:
                    err("merge_chain", eid, str(ex))
            for kind in ("instance_of", "broader", "part_of"):
                for dst in e.get(kind, []):
                    if dst not in ents:
                        err("unknown_entity", eid, f"{kind} points at '{dst}', which is not in the ledger")
                    elif kind in ("instance_of", "broader") and ents[dst].get("kind") != "class":
                        warn("relation_kind", eid, f"{kind} points at '{dst}', which is not marked kind: class")
            if e.get("instance_of") and e.get("kind") == "class":
                warn("relation_kind", eid, "a class has instance_of; use broader for a wider concept")
            for d in e.get("distinct_from", []):
                if d["id"] not in ents:
                    err("unknown_entity", eid, f"distinct_from points at '{d['id']}', which is not in the ledger")
        # supersedes loops
        sup: dict[str, list[str]] = {}
        for r in conn.execute("SELECT src, dst FROM links WHERE kind='supersedes'"):
            sup.setdefault(r["src"], []).append(r["dst"])
        for start in sup:
            stack, seen = list(sup[start]), set()
            while stack:
                cur = stack.pop()
                if cur == start:
                    err("supersedes_loop", start, "the supersedes chain leads back to this record")
                    break
                if cur not in seen:
                    seen.add(cur)
                    stack += sup.get(cur, [])
        # one strong name on two live entities
        by_key: dict[str, set[str]] = {}
        for r in conn.execute("SELECT key, entity_id FROM entity_keys WHERE strength IN ('name','alias','former')"):
            if not ents.get(r["entity_id"], {}).get("merged_into"):
                by_key.setdefault(r["key"], set()).add(r["entity_id"])
        for k, ids in by_key.items():
            if len(ids) > 1:
                ids_ = sorted(ids)
                distinct = all(any(d["id"] == b for d in ents[a].get("distinct_from", [])) for a in ids_ for b in ids_ if a != b)
                missing = [i for i in ids_ if not ents[i].get("description")]
                if missing:
                    warn("needs_description", ", ".join(missing), f"shares the name '{k}' with another entity; add a description that tells them apart")
                if not distinct:
                    warn("shared_name", ", ".join(ids_), f"the strong name '{k}' is on more than one entity; merge them or record them as different")
        for r in conn.execute("SELECT record_id, text FROM mentions WHERE entity_id IS NULL"):
            warn("unresolved_mention", r["record_id"], f"'{r['text']}' is not linked to an entity")
        # names that appear in the text of a record but are not linked
        strong = [(self._name_test(r["raw"]), r["entity_id"], r["raw"]) for r in conn.execute(
            "SELECT key, entity_id, raw FROM entity_keys WHERE strength IN ('name','alias')")
            if len(r["key"]) >= (2 if nz.is_cjk(r["key"]) else 4) and not ents.get(r["entity_id"], {}).get("merged_into")]
        detached, _ = self.index.entity_overlay()
        for r in conn.execute("SELECT id, summary, body FROM records"):
            text = r["summary"] + " " + r["body"]
            fold, keyed = nz.fold(text), nz.key(text)
            linked = set()
            for x in conn.execute("SELECT entity_id FROM record_entities WHERE record_id=?", (r["id"],)):
                try:
                    linked.add(self.index.follow_merge(x["entity_id"]))
                except LookupError:
                    pass
            for test, eid, raw in strong:
                # same matching as 'entity scan' (whole words for Latin names); ties a person took back are fine
                if eid not in linked and (r["id"], eid) not in detached and test(fold, keyed):
                    warn("unlinked_mention", r["id"], f"the text holds '{raw}' ({eid}) but the record does not link it")
                    linked.add(eid)
        # a date later than when the text was written is usually a deadline or an effective date, not the day
        for r in conn.execute("SELECT id, occurred_at, seq FROM records WHERE occurred_at IS NOT NULL"):
            if r["occurred_at"][:10] > (r["seq"] or "")[:10]:
                warn("date_after_written", r["id"], f"dated {r['occurred_at'][:10]} but written {r['seq'][:10]}; "
                     f"if the date is wrong: amem annotate date {r['id']} <date> --correct --reason '...'")
        return {"errors": errors, "warnings": warnings}

    def status(self) -> dict:
        conn = self.index.conn
        one = lambda q: conn.execute(q).fetchone()[0]  # noqa: E731
        return {
            "root": str(self.store.root),
            "records": one("SELECT count(*) FROM records"),
            "superseded_records": one("SELECT count(DISTINCT dst) FROM links WHERE kind='supersedes'"),
            "entities": one("SELECT count(*) FROM entities WHERE merged_into IS NULL"),
            "merged_entities": one("SELECT count(*) FROM entities WHERE merged_into IS NOT NULL"),
            "provisional_entities": one("SELECT count(*) FROM entities WHERE status='provisional' AND merged_into IS NULL"),
            "unresolved_mentions": one("SELECT count(*) FROM mentions WHERE entity_id IS NULL"),
            "untrusted_records": one("SELECT count(*) FROM records WHERE trust='untrusted'"),
            "invalid_files": one("SELECT count(*) FROM files WHERE error IS NOT NULL"),
            "merge_candidates": len(self.merge_candidates()),
            "identity_decisions": len([j for j in self.store.read_journal("identity") if j.get("op") in ("merge", "reject", "unmerge")]),
        }
