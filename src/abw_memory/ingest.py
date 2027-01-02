"""Bring in records from any source: one unit (a JSON object) per line.

A source adapter (a mail export, GitHub, a notes folder, abw work folders) turns its originals into
units; this module turns units into records. Running it again with the same units adds nothing, so an
adapter may hand over everything each time or only what is new.

Unit fields:
  key      Identity of the unit inside its source, if the source has one ("owner/repo/pull/12",
           a Message-ID). A newer text under the same key supersedes the older record.
  group    Instead of key, for parts of a document that have no identity of their own (a section of a
           file). The record's key becomes "<group>#~<hash of the text>". When a group comes in with
           changed texts, each old text that is gone is superseded by the most similar new text of the
           same group (similarity >= 0.6); old texts with no such partner stay as they are (deleted at
           the source is not deleted from memory). Hand over every unit of a group in the same run.
  by_topics  With key: true when a change of the topics alone counts as a change (marks that decide how a
           record is used). The topics then are part of the id.
  ref      Name other units use in "related" (defaults to the key; for groups "<group>#<n>").
  related  refs of units this one follows or belongs to.
When a unit with a key goes back to a text it had before, the record of that text becomes the current one
again (``restored``; the turn is kept in journal/annotations.jsonl).
Keys and groups get the namespace in front (see ``ingest``).
A unit whose key and text are already in memory is left as it is even if its date differs (the date is
part of the id); ``date_differs`` counts them (correct a date with ``amem annotate date --correct``).
  pin      {repo, commit, path, line}: where the text stands in a repository for good (see ``models.Pin``).
           Like source it is no part of the identity: a unit that is in memory already stays as it is.
  type, summary, body, occurred_at, occurred_until, scope, source, topics, entities, mentions,
  subject, sensitivity, origin (default "imported"), trust, author: as for ``Memory.add``.
  summary defaults to the start of the body.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from difflib import SequenceMatcher
from typing import Iterable

from .ops import Memory, keyed_id
from .store import MemoryError_

FIELDS = ("type", "summary", "body", "occurred_at", "occurred_until", "scope", "source", "pin", "topics", "entities",
          "mentions", "subject", "sensitivity", "origin", "trust", "author", "applies_to", "standing", "valid_until")
PAIR_MIN = 0.6


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _summary(u: dict) -> str:
    s = _flat(u.get("summary") or u.get("body") or "")
    return s[:200] + ("…" if len(s) > 200 else "")


def _topics(u: dict) -> list[str]:
    return list(u.get("topics") or []) if u.get("key") and u.get("by_topics") else []


def _current(mem: Memory, key: str) -> list[str]:
    return [r["id"] for r in mem.index.conn.execute(
        "SELECT id FROM records WHERE key=? AND id NOT IN (SELECT dst FROM links WHERE kind='supersedes')", (key,))]


def _restore(mem: Memory, rid: str, key: str, newer: list[str]) -> None:
    """Make an older record of a key the current one again: the source went back to its text. Written in one go:
    half of it would leave two current records, or none."""
    with mem.store.lock():
        over = [r["src"] for r in mem.index.conn.execute(
            "SELECT l.src FROM links l JOIN records r ON r.id = l.src WHERE l.kind='supersedes' AND l.dst=? AND r.key=?", (rid, key))]
        why = {"by": "amem ingest", "reason": "the source went back to this text"}
        mem.store.journal_all("annotations", [{"op": "not_supersedes", "record": n, "old": rid, **why} for n in over]
                              + [{"op": "supersedes", "record": rid, "old": n, **why} for n in newer])
        mem.index.reindex_records([*over, rid])


def ingest(mem: Memory, units: Iterable[dict], *, source: str, author: str | None = None,
           cursor: str | None = None, dry_run: bool = False, namespace: str | None = None,
           pin_existing: bool = False) -> dict:
    """Add the units that are not in memory yet. Returns counts and, per unit, what happened.

    ``namespace`` (default: the AMEM_NAMESPACE environment variable) names whose originals these are,
    such as the repository the source lives in ("acme/abw-main"). It goes in front of every key and
    group, so the same file name and text from another owner's source is a different record, while the
    same source imported on another machine gives the same ids.

    ``source`` names the adapter run in journal/imports.jsonl (with ``cursor``, where it got to, so the
    adapter can continue from there next time: ``last_import``).

    ``pin_existing`` gives the pin of a unit to its record when that is in memory without one. The record file
    stays as it is: the pin goes to journal/annotations.jsonl."""
    units = list(units)
    namespace = namespace if namespace is not None else os.environ.get("AMEM_NAMESPACE") or None
    ns = f"{namespace}:" if namespace else ""
    seen_group: dict[str, int] = {}
    plan = []
    for i, u in enumerate(units):
        if not (u.get("key") or u.get("group")):
            raise MemoryError_("invalid_unit", f"unit {i + 1} has neither key nor group")
        text = u.get("body") or u.get("summary") or ""
        if not _flat(text):
            raise MemoryError_("invalid_unit", f"unit {i + 1} has no text")
        if u.get("key"):
            key, ref = ns + u["key"], u.get("ref") or u["key"]
        else:
            n = seen_group.get(u["group"], 0)
            seen_group[u["group"]] = n + 1
            h = hashlib.sha256(_flat(text).encode()).hexdigest()[:12]
            key, ref = f"{ns}{u['group']}#~{h}", u.get("ref") or f"{u['group']}#{n}"
        plan.append({"unit": u, "key": key, "ref": ref, "id": keyed_id(key, text, u.get("occurred_at"), _topics(u)),
                     "text": text})

    mem.index.sync()
    conn = mem.index.conn
    # A record with the same key and text is the same unit even if its date (part of the id) was
    # worked out differently this time: keep the record that is there.
    for p in plan:
        if mem.store.record_path(p["id"]).exists():
            continue
        for r in conn.execute("SELECT id, body, summary, topics FROM records WHERE key=?", (p["key"],)):
            if _flat(r["body"] or r["summary"]) == _flat(p["text"]) and (
                    not p["unit"].get("by_topics") or sorted(filter(None, r["topics"].split(" › "))) == sorted(_topics(p["unit"]))):
                p["id"], p["date_differs"] = r["id"], True
                break
    exists = lambda rid: mem.store.record_path(rid).exists()  # noqa: E731
    superseded = {r["dst"] for r in conn.execute("SELECT dst FROM links WHERE kind='supersedes'")}

    # Pair the vanished texts of each group with new texts of the same group.
    pairs: dict[str, list[str]] = {}
    by_group: dict[str, list[dict]] = {}
    for p in plan:
        if p["unit"].get("group") and not p["unit"].get("key"):
            by_group.setdefault(ns + p["unit"]["group"], []).append(p)
    for group, ps in by_group.items():
        new = [p for p in ps if not exists(p["id"])]
        if not new:
            continue
        prefix = f"{group}#~"
        current = {p["key"] for p in ps}
        old = [r for r in conn.execute("SELECT id, key, body, summary FROM records WHERE substr(key, 1, ?) = ?",
                                       (len(prefix), prefix))
               if r["key"] not in current and r["id"] not in superseded]
        cands = sorted(((SequenceMatcher(None, _flat(o["body"] or o["summary"]), _flat(p["text"])).ratio(), o["id"],
                         p["id"]) for o in old for p in new), reverse=True)
        used_old: set[str] = set()
        for ratio, oid, nid in cands:
            if ratio < PAIR_MIN:
                break
            if oid in used_old:
                continue
            used_old.add(oid)
            pairs.setdefault(nid, []).append(oid)

    ref_id = {p["ref"]: p["id"] for p in plan}
    counts = {"units": len(plan), "added": 0, "unchanged": 0, "duplicate": 0, "superseded": 0, "error": 0,
              "date_differs": 0, "restored": 0, "pinned": 0}
    pins: dict[str, dict] = {}
    times = Counter(p["key"] for p in plan)
    results = []
    for p in plan:
        u = p["unit"]
        if exists(p["id"]):
            row = conn.execute("SELECT key, pin FROM records WHERE id=?", (p["id"],)).fetchone()
            if not row or row["key"] != p["key"]:  # a hash collision: never drop the unit silently
                counts["error"] += 1
                results.append({"ref": p["ref"], "id": p["id"], "status": "error", "code": "id_collision",
                                "message": f"'{p['id']}' is already used by a record with another key",
                                "existing": p["id"]})
                continue
            if pin_existing and u.get("pin") and not row["pin"]:
                pins.setdefault(p["id"], u["pin"])
            newer = _current(mem, p["key"]) if u.get("key") and times[p["key"]] == 1 else []
            if newer and p["id"] not in newer:
                counts["restored"] += 1
                if not dry_run:
                    _restore(mem, p["id"], p["key"], newer)
                results.append({"ref": p["ref"], "id": p["id"], "status": "would_restore" if dry_run else "restored",
                                "supersedes": newer})
                continue
            counts["unchanged"] += 1
            counts["date_differs"] += bool(p.get("date_differs"))
            results.append({"ref": p["ref"], "id": p["id"], "status": "unchanged"})
            continue
        kw = {f: u[f] for f in FIELDS if u.get(f) not in (None, "", [])}
        kw["summary"] = _summary(u)
        kw.setdefault("type", "reference")
        kw.setdefault("origin", "imported")
        kw.setdefault("scope", "global")
        kw["author"] = u.get("author") or author or source
        kw["related"] = [ref_id[r] for r in u.get("related") or [] if r in ref_id and exists(ref_id[r])] or None
        kw["supersedes"] = pairs.get(p["id"]) or None
        if dry_run:
            sup = kw["supersedes"] or (_current(mem, p["key"]) if u.get("key") else None) or None
            counts["added"] += 1
            counts["superseded"] += len(sup or [])
            results.append({"ref": p["ref"], "id": p["id"], "status": "would_add", "supersedes": sup})
            continue
        try:
            res = mem.add(key=p["key"], by_topics=bool(u.get("key") and u.get("by_topics")), check_similar=False, sync=False, **kw)
        except MemoryError_ as e:
            k = "duplicate" if e.code == "duplicate_record" else "error"
            counts[k] += 1
            results.append({"ref": p["ref"], "id": p["id"], "status": k, "code": e.code, "message": e.message,
                            "existing": e.data.get("existing")})
            continue
        counts["added"] += 1
        rec = mem.store.load_record(mem.store.record_path(res["id"]))[0]
        counts["superseded"] += len(rec.supersedes)
        results.append({"ref": p["ref"], "id": res["id"], "status": "added", "supersedes": rec.supersedes})
    counts["pinned"] = len(pins)
    if pins and not dry_run:
        mem.pin_records(pins)
    if not dry_run:
        mem.store.journal("imports", {"source": source, "cursor": cursor, "counts": counts})
    return {"source": source, "counts": counts, "results": results}


def last_import(mem: Memory, source: str) -> dict | None:
    """The newest run of an adapter (its cursor tells where it got to)."""
    runs = [j for j in mem.store.read_journal("imports") if j.get("source") == source]
    return runs[-1] if runs else None


def read_units(lines: Iterable[str]) -> Iterable[dict]:
    for n, line in enumerate(lines, 1):
        if line.strip():
            try:
                yield json.loads(line)
            except json.JSONDecodeError as e:
                raise MemoryError_("invalid_unit", f"line {n} is not JSON: {e}") from e

