"""Command line entry point: ``amem``."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated, Optional
from urllib.parse import quote

import typer

from .ops import Memory
from .store import MemoryError_, Store

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Markdown-based memory for AI agents.")
entity_app = typer.Typer(no_args_is_help=True, help="Ledger of entities (people, organizations, systems, concepts).")
app.add_typer(entity_app, name="entity")
import_app = typer.Typer(no_args_is_help=True, help="Bring in what is new from the sources named in sources.toml.")
app.add_typer(import_app, name="import")

_state = {"root": "memory", "json": False, "view": None}
_open: list[Memory] = []


@app.callback()
def main(
    root: Annotated[str, typer.Option(envvar="AMEM_ROOT", help="Memory directory.")] = "memory",
    json_: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
    view: Annotated[Optional[str], typer.Option(envvar="AMEM_VIEW", help="work (default) | personal | all: which sensitivity tags are shown.")] = None,
):
    _state["root"], _state["json"], _state["view"] = root, json_, view


def _mem() -> Memory:
    m = Memory(_state["root"], _state["view"]).open()
    _open.append(m)
    return m


def _out(data, text: str | None = None) -> None:
    if _open:  # mask names of entities this view hides, in whatever is printed
        m = _open[-1]
        data = m.mask(data)
        text = m.mask(text) if text is not None else None
    if _state["json"] or text is None:
        typer.echo(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        typer.echo(text)


def _run(fn):
    try:
        return fn()
    except MemoryError_ as e:
        if _open:
            e.message, e.hint, e.data = _open[-1].mask(e.message), _open[-1].mask(e.hint), _open[-1].mask(e.data)
        if _state["json"]:
            typer.echo(json.dumps(e.as_dict(), ensure_ascii=False, indent=2))
        else:
            typer.echo(f"error [{e.code}]: {e.message}", err=True)
            if e.hint:
                typer.echo(f"  try instead: {e.hint}", err=True)
            for c in e.data.get("candidates", []):
                typer.echo(f"  candidate: {_cand(c)}", err=True)
        raise typer.Exit(2)


def _cand(c: dict) -> str:
    desc = f" — {c['description']}" if c.get("description") else ""
    return f"{c['id']}  {c['name']}{desc}  [{', '.join(c.get('matched_on', []))}]"


FULL_HELP = "Print each record's whole text and source (no need to show them one by one)."


def _pin(p: dict) -> str:
    """A link for GitHub; else repository@commit:path."""
    line = f"#L{p['line']}" if p.get("line") else ""
    if p["repo"].startswith("github.com/"):
        return f"https://{p['repo']}/blob/{p['commit']}/{quote(p['path'])}{line}"
    return f"{p['repo']}@{p['commit']}:{p['path']}{line}"


def _rows(results: list[dict]) -> str:
    lines = []
    for r in results:
        when = r["occurred_at"] or r["recorded_at"][:10]
        flags = "".join([" (superseded)" if r.get("superseded_by") else "",
                         " (untrusted)" if r.get("trust") == "untrusted" else "",
                         f" (via {r['via']})" if r.get("via") else "",
                         f" (+{len(r['same_as'])} same)" if r.get("same_as") else "",
                         f"  [score {r['score']:.2f}]" if r.get("score") is not None else ""])
        lines.append(f"{r['id']}  {when}  {r['type']:<10} {r['summary']}{flags}")
        if "body" in r:  # --full
            lines += ["    " + ln for ln in (r["body"] or "").rstrip().split("\n")]
            pin = f"; pin: {_pin(r['pin'])}" if r.get("pin") else ""
            lines.append(f"    (source: {r.get('source') or '-'}{pin}; scope: {r.get('scope')})")
    return "\n".join(lines) or "(no records)"


@app.command()
def init():
    """Make a new memory: its folders, a README and a sources.toml to fill in. Files that are there stay."""
    from .scaffold import write
    Store(_state["root"]).init()
    made = write(Path(_state["root"]))
    _out({"root": _state["root"], "created": made}, f"initialized {_state['root']}" + (f" ({', '.join(made)})" if made else ""))


@app.command()
def resolve(
    name: str,
    type_: Annotated[Optional[str], typer.Option("--type")] = None,
    identifier: Annotated[Optional[str], typer.Option(help="kind:value, e.g. email:a@example.com")] = None,
    scope: Optional[str] = None,
):
    """Find the entity a name stands for. Never guesses: returns candidates when unsure."""
    res = _run(lambda: _mem().resolve(name, type_, identifier, scope))
    lines = [f"tier {res['tier']}: " + (f"resolved to {res['resolved']}" if res["resolved"] else "not resolved")]
    if res.get("note"):
        lines.append(res["note"])
    lines += ["  " + _cand(c) for c in res["candidates"]]
    _out(res, "\n".join(lines))


@app.command()
def add(
    type_: Annotated[str, typer.Option("--type", help="event | decision | preference | fact | lesson | reference | source")],
    summary: Annotated[str, typer.Option(help="One or two sentences that say what this record holds.")],
    body: Annotated[str, typer.Option(help="Free Markdown: background, reasons, conditions.")] = "",
    body_file: Annotated[Optional[Path], typer.Option(help="Read the body from a file ('-' for stdin).")] = None,
    subject: Annotated[Optional[str], typer.Option(help="Entity id or name this record is about.")] = None,
    entity: Annotated[Optional[list[str]], typer.Option(help="Related entity id or name. Repeatable.")] = None,
    mention: Annotated[Optional[list[str]], typer.Option(help="Wording in the text: 'text' or 'text=entity-id'. Repeatable.")] = None,
    occurred_at: Annotated[Optional[str], typer.Option(help="When it happened (absolute date).")] = None,
    occurred_until: Optional[str] = None,
    supersedes: Annotated[Optional[list[str]], typer.Option(help="Id of a record this one replaces. Repeatable.")] = None,
    related: Annotated[Optional[list[str]], typer.Option()] = None,
    scope: Annotated[str, typer.Option(help="Where this may be used, e.g. abw/my-project.")] = "global",
    origin: Annotated[str, typer.Option(help="user_stated | agent_observed | agent_inferred | external | imported | derived")] = "agent_observed",
    trust: Optional[str] = None,
    source: Optional[str] = None,
    author: Annotated[Optional[str], typer.Option(envvar="AMEM_AUTHOR")] = None,
    applies_to: Annotated[Optional[str], typer.Option(help="The condition under which a preference or decision holds.")] = None,
    standing: Annotated[Optional[str], typer.Option(help="once | standing")] = None,
    valid_until: Optional[str] = None,
    topic: Annotated[Optional[list[str]], typer.Option()] = None,
    sensitivity: str = "none",
    external_context: Annotated[bool, typer.Option(help="Set when writing while handling outside content; marks the record untrusted.")] = False,
    key: Annotated[Optional[str], typer.Option(help="Where it came from inside its source (stable across imports). The id is then computed from the key and the text, and a newer text under the same key supersedes the older.")] = None,
):
    """Write one record. Checks it, links entities, stamps the time, updates the index."""
    if body_file is not None:
        body = sys.stdin.read() if str(body_file) == "-" else body_file.read_text(encoding="utf-8")
    res = _run(lambda: _mem().add(
        type=type_, summary=summary, body=body, subject=subject, entities=entity, mentions=mention,
        occurred_at=occurred_at, occurred_until=occurred_until, supersedes=supersedes, related=related,
        scope=scope, origin=origin, trust=trust, source=source, author=author, applies_to=applies_to,
        standing=standing, valid_until=valid_until, topics=topic, sensitivity=sensitivity,
        external_context=external_context, key=key))
    lines = [f"added {res['id']} ({res['path']})"]
    if res["unresolved_mentions"]:
        lines.append("unresolved mentions: " + ", ".join(res["unresolved_mentions"]))
    if res["similar"]:
        lines.append("similar records (check that this is not a repeat):")
        lines += [f"  {s['id']}  {s['summary']}" for s in res["similar"]]
    _out(res, "\n".join(lines))


@app.command()
def ingest(
    file: Annotated[str, typer.Argument(help="Units, one JSON object per line ('-' for stdin). See abw_memory.ingest.")],
    source: Annotated[str, typer.Option(help="Name of the adapter run, kept in journal/imports.jsonl.")],
    cursor: Annotated[Optional[str], typer.Option(help="Where the adapter got to (for its next run).")] = None,
    author: Annotated[Optional[str], typer.Option(envvar="AMEM_AUTHOR")] = None,
    dry_run: Annotated[bool, typer.Option(help="Only say what would be added.")] = False,
    namespace: Annotated[Optional[str], typer.Option(envvar="AMEM_NAMESPACE", help="Whose originals these are (e.g. acme/abw-main); goes in front of every key.")] = None,
):
    """Bring in records from a source adapter. Units already in memory are left as they are."""
    from .ingest import ingest as run_ingest, read_units

    def go():
        if file != "-" and not Path(file).is_file():
            raise MemoryError_("no_file", f"no file '{file}'")
        lines = sys.stdin if file == "-" else open(file, encoding="utf-8")
        return run_ingest(_mem(), read_units(lines), source=source, author=author, cursor=cursor, dry_run=dry_run,
                          namespace=namespace)
    res = _run(go)
    c = res["counts"]
    text = (f"{source}: {c['units']} units, added {c['added']} (superseding {c['superseded']}), "
            f"unchanged {c['unchanged']}, duplicate {c['duplicate']}, error {c['error']}")
    errs = [r for r in res["results"] if r["status"] == "error"][:10]
    text += "".join(f"\n  error {r['ref']}: [{r['code']}] {r['message']}" for r in errs)
    _out(res, text)


def _import(units, *, source: str, author: str, namespace: str, cursor: str | None, dry_run: bool, emit: Path | None,
            detail: bool = False, pin_existing: bool = False) -> dict:
    """Units to records (or, with --emit, to a file)."""
    from .ingest import ingest as run_ingest
    units = list(units)
    if emit:
        with emit.open("a", encoding="utf-8") as f:
            f.writelines(json.dumps(u, ensure_ascii=False) + "\n" for u in units)
        return {"source": source, "units": len(units), "written_to": str(emit)}
    res = run_ingest(_open[-1], units, source=source, author=author, cursor=cursor, dry_run=dry_run, namespace=namespace,
                     pin_existing=pin_existing)
    out = {"source": source, "counts": res["counts"], "errors": [r for r in res["results"] if r["status"] == "error"]}
    if detail:
        out["changes"] = [{k: r.get(k) for k in ("ref", "id", "status", "supersedes")} for r in res["results"]
                          if r["status"] not in ("unchanged", "error")]
    return out


def _import_text(res: dict) -> str:
    if "not_named" in res:
        return f"{res['source']}: {res['not_named']} is not among the works in sources.toml, so nothing was brought in"
    if "counts" not in res:
        return f"{res['source']}: {res['units']} units written to {res['written_to']}" + _career_text(res)
    c = res["counts"]
    return (f"{res['source']}: {c['units']} units, added {c['added']} (superseding {c['superseded']}), "
            f"unchanged {c['unchanged']}, duplicate {c['duplicate']}, error {c['error']}"
            + (f", restored {c['restored']}" if c.get("restored") else "")
            + (f", pinned {c['pinned']} that were in memory" if c.get("pinned") else "") + _career_text(res)
            + "".join(f"\n  error {r['ref']}: [{r['code']}] {r['message']}" for r in res["errors"][:10])
            + ("".join(f"\n  {label}: {res[k]}" for k, label in (("linked", "tied to entities by name"), ("prs", "tied to pull requests")) if res.get(k))))


def _career_text(res: dict) -> str:
    lines = [f"{'restore' if 'restore' in r['status'] else 'replace' if r['supersedes'] else 'add'} {r['ref']}" for r in res.get("changes", [])]
    for g in res.get("gone", []):
        mark = f", STILL MARKED {'、'.join(g['topics'])}" if g["topics"] else ""
        lines.append(f"not in the file any more, kept in memory{mark}: {g['ref']}   (to take it back: withdrawn = true)")
    lines += [f"real name in the file, kept out of the records: {where}" for where in res.get("real_names", [])]
    return "".join(f"\n  {ln}" for ln in lines)


def _link_names(m: Memory) -> int:
    return m.mention_apply()["linked"] + len(m.entity_scan(apply=True)["ties"])


def _done(results: list[dict]) -> None:
    _out(results, "\n".join(_import_text(r) for r in results))
    if any(r.get("errors") for r in results):
        raise typer.Exit(1)


DRY = typer.Option(help="Only say what would be added.")
PIN = typer.Option(help="Also tell records that are in memory without one where their text stands in a pushed commit (goes to journal/annotations.jsonl).")
EMIT = typer.Option(help="Append the units to this file instead of adding them.")


@import_app.command("abw")
def import_abw(
    root: Annotated[Path, typer.Argument(help="Root of the abw environment.")],
    work: Annotated[Optional[list[str]], typer.Option(help="Work folder name without the date; '*' matches anything. Default: works in sources.toml. Repeatable.")] = None,
    namespace: Annotated[Optional[str], typer.Option(envvar="AMEM_NAMESPACE", help="Whose works these are. Default: sources.toml, then the git origin of the root.")] = None,
    folder: Annotated[Optional[str], typer.Option(help="Only this work folder (its whole name), and only if works names it: else nothing is brought in. Without the knowledge pages.")] = None,
    status: Annotated[bool, typer.Option(help="Also .ai/status.md, for works about to be taken off this machine.")] = False,
    only_status: Annotated[bool, typer.Option(help="Only .ai/status.md.")] = False,
    limit: Annotated[int, typer.Option(help="Longest record, in characters.")] = 600,
    pin_existing: Annotated[bool, PIN] = False,
    dry_run: Annotated[bool, DRY] = False,
    emit: Annotated[Optional[Path], EMIT] = None,
):
    """The work folders of an abw environment: decisions, logs, documents, knowledge."""
    from .adapters import abw, config

    def go():
        m = _mem()
        conf = config.load(_state["root"]).get("abw", {})
        works = work or conf.get("works")
        if not works:
            raise MemoryError_("no_works", "no works are named", "set works under [abw] in sources.toml, or give --work '*' for all")
        if folder and not (root / "workspaces" / folder).is_dir():
            raise MemoryError_("no_folder", f"there is no work folder {folder} in {root}", "give the name of a folder in workspaces/")
        if folder and not abw.is_named(folder, works):
            return [{"source": "abw", "not_named": folder}]
        ns = namespace or conf.get("namespace") or abw.namespace_of(root)
        if not ns:
            raise MemoryError_("no_namespace", f"{root} has no git origin to tell whose works these are", "give --namespace owner/repository")
        units = abw.units(root, m, works=works, skip=conf.get("skip", []), limit=limit, status=status, only_status=only_status, folder=folder)
        res = _import(units, source="abw-status" if only_status else "abw", author="amem import abw", namespace=ns,
                      cursor=None, dry_run=dry_run, emit=emit, pin_existing=pin_existing)
        if not dry_run and not emit and res["counts"]["added"]:
            res["linked"] = _link_names(m)
        return [res]
    _done(_run(go))


@import_app.command("github")
def import_github(
    repos: Annotated[Optional[list[str]], typer.Argument(help="owner/repo. Default: repos in sources.toml.")] = None,
    dry_run: Annotated[bool, DRY] = False,
    emit: Annotated[Optional[Path], EMIT] = None,
):
    """Pull requests, issues, comments and commit messages, through the GitHub CLI (gh)."""
    from .adapters import config, github
    from .store import now_iso

    def go():
        m = _mem()
        conf = config.load(_state["root"]).get("github", {})
        names, keys = repos or conf.get("repos"), conf.get("keys", {})
        if not names:
            raise MemoryError_("no_repos", "no repositories are named", "set repos under [github] in sources.toml, or name them")
        who, out = github.People(m), []
        for repo in names:
            at = now_iso()  # before reading, so that nothing written meanwhile is taken as seen
            units, _ = github.repo_units(repo, who, keys.get(repo))
            res = _import(units, source=f"github:{repo}", author=github.AUTHOR, namespace=github.NS, cursor=at,
                          dry_run=dry_run, emit=emit)
            if not dry_run and not emit and repo not in keys:
                m.index.sync()
                res["prs"] = github.link_prs(m, repo, False)["added"]
            out.append(res)
        return out
    _done(_run(go))


@import_app.command("docs")
def import_docs(
    repo: Annotated[str, typer.Argument(help="owner/repo, with its paths under [docs] in sources.toml.")],
    clone: Annotated[Path, typer.Argument(help="Local clone of it.")],
    canonical: Annotated[Optional[Path], typer.Option(help="Local clone of the canonical repository named in sources.toml.")] = None,
    limit: Annotated[int, typer.Option(help="Longest record, in characters.")] = 600,
    pin_existing: Annotated[bool, PIN] = False,
    dry_run: Annotated[bool, DRY] = False,
    emit: Annotated[Optional[Path], EMIT] = None,
):
    """Document files of a repository, from a local clone."""
    from .adapters import config, docs

    def go():
        m = _mem()
        conf = config.load(_state["root"]).get("docs", {}).get(repo, {})
        if not conf.get("paths"):
            raise MemoryError_("no_paths", f"sources.toml names no document paths for {repo}", f'add [docs."{repo}"] with paths')
        if conf.get("canonical") and not canonical:
            raise MemoryError_("no_canonical", f"{repo} is a copy; what {conf['canonical']} holds is left out",
                               f"give --canonical <local clone of {conf['canonical']}>")
        canon = docs.Canonical(canonical, conf.get("moved_paths")) if canonical else None
        units = docs.units(repo, clone, m, paths=conf["paths"], canonical=canon, limit=limit)
        return [_import(units, source=f"docs:{repo}", author="amem import docs", namespace=docs.NS,
                        cursor=docs.git(clone, "rev-parse", "HEAD").strip(), dry_run=dry_run, emit=emit, pin_existing=pin_existing)]
    _done(_run(go))


@import_app.command("career")
def import_career(
    file: Annotated[Path, typer.Argument(help="The career in the form of examples/career/ (TOML).")],
    dry_run: Annotated[bool, typer.Option(help="Only say what would be added or replaced.")] = False,
    emit: Annotated[Optional[Path], EMIT] = None,
):
    """A person's projects, achievements, skills, certifications and own works, from one TOML file."""
    from .adapters import career, config

    def go():
        m = _mem()
        m.index.sync()
        c = career.load(file)
        if c.person not in config.load(_state["root"]).get("career", {}).get("people", []):
            raise MemoryError_("not_named", f"sources.toml does not name {c.person}", f'add "{c.person}" to people under [career]')
        m.store.get_entity(c.person)
        units = career.units(c, m, source=file.name)
        career.check_real_names(c, units)
        lost = career.gone(c, units, m)
        res = _import(units, source=f"career:{c.person}", author="amem import career", namespace=career.NS, cursor=None,
                      dry_run=dry_run, emit=emit, detail=True)
        return [{**res, "gone": lost, "real_names": list(career.real_names(c))}]
    _done(_run(go))


@app.command()
def imports(source: Annotated[Optional[str], typer.Option(help="Only this adapter.")] = None, limit: int = 20):
    """Runs of source adapters, newest first (journal/imports.jsonl)."""
    def go():
        runs = [j for j in _mem().store.read_journal("imports") if source is None or j.get("source") == source]
        return list(reversed(runs))[:limit]
    runs = _run(go)
    _out(runs, "\n".join(f"{j['at']}  {j['source']}  cursor={j.get('cursor')}  {j['counts']}" for j in runs) or "no imports")


@app.command()
def search(
    query: Annotated[Optional[str], typer.Argument()] = None,
    entity: Optional[str] = None,
    with_narrower: Annotated[bool, typer.Option(help="Also records about instances, narrower concepts and parts of the entity.")] = False,
    type_: Annotated[Optional[str], typer.Option("--type")] = None,
    scope: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    include_superseded: bool = False,
    limit: int = 10,
    explain: Annotated[bool, typer.Option(help="Say why each record was returned (JSON).")] = False,
    method: Annotated[Optional[str], typer.Option(help="hybrid (default when vectors are installed) | vector | fts")] = None,
    full: Annotated[bool, typer.Option(help=FULL_HELP)] = False,
):
    """Search records by words and by exact conditions."""
    res = _run(lambda: _mem().search(query, method=method, entity=entity, with_narrower=with_narrower, type=type_, scope=scope,
                                     since=since, until=until, include_superseded=include_superseded, limit=limit,
                                     explain=explain, full=full))
    _out(res, None if explain else (res["note"] + "\n" if res.get("note") else "") + _rows(res["results"]))


def _how(st: dict) -> str:
    if st["step"] == "written in the record":
        s = f"written in the record ({st['field']}) by {st['by']} at {st['at'][:16]}, origin {st['origin']}"
        if st.get("names_in_text"):
            s += f"; the text holds {', '.join(st['names_in_text'])}"
        return s
    if st["step"] == "linked later":
        s = f"linked later by {st['by']} at {(st.get('at') or '')[:16]}"
        if st.get("rule"):
            r = st["rule"]
            s += f" through the scoped name '{r['text']}' in {r['scope']} on {r['entity']}"
            s += "" if st["rule_still_present"] else " (that scoped name has since been removed)"
        return s
    if st["step"] == "merged":
        return f"{st['from']} was merged into {st['into']} by {st['by']} at {(st.get('at') or '')[:16]} (class {st['class']}): {st.get('reason') or ''}"
    if st["step"] == "narrower":
        return f"reached from {st['to']} through {st['path']}"
    return f"{st['step']} by {st.get('by')}: {st.get('reason') or ''}"


@app.command()
def explain(record: str, entity: Annotated[Optional[str], typer.Option(help="Only the ties to this entity.")] = None):
    """Why a record is tied to each entity, and how to take a tie back."""
    res = _run(lambda: _mem().explain(record, entity))
    lines = [f"{res['record']}  {res['summary']}"]
    for x in res["links"]:
        lines.append(f"- {x['entity']} ({x['name']}) as {x['role']}" + (f" '{x['text']}'" if x.get("text") else ""))
        for st in x["how"]:
            lines.append(f"    because: {_how(st)}")
            for f in [st.get("fix_rule"), st.get("fix"), *st.get("fix_name", [])]:
                if f:
                    lines.append(f"    to fix:  {f}")
        lines.append(f"    to fix:  {x['fix']}")
    for t in res.get("taken_back", []):
        lines.append(f"- (taken back) {t['entity']} as {t['role']}" + (f" '{t['text']}'" if t.get("text") else ""))
    if not res["links"]:
        lines.append("(no ties" + (f" to {entity})" if entity else ")"))
    _out(res, "\n".join(lines))


@app.command()
def ties(entity: Annotated[Optional[str], typer.Option(help="Only ties to this entity.")] = None,
         text: Annotated[Optional[str], typer.Option(help="Only ties made from this wording.")] = None,
         by: Annotated[Optional[str], typer.Option(help="written | user | rule:scoped-name | merged | attached")] = None,
         scope: Optional[str] = None, limit: int = 200):
    """List ties with how they were made, for reviewing many at once."""
    res = _run(lambda: _mem().ties(entity, text=text, by=by, scope=scope, limit=limit))
    lines = [f"{t['record']}  {t['entity']}  {t['role']}" + (f" '{t['text']}'" if t.get("text") else "")
             + f"  [{', '.join(t['made_by'])}]  {t['summary']}" for t in res["ties"]]
    if res["truncated"]:
        lines.append(f"(first {limit} only)")
    _out(res, "\n".join(lines) or "(no ties)")


@app.command()
def detach(record: str, entity: str,
           to: Annotated[Optional[str], typer.Option(help="Tie the record to this entity instead.")] = None,
           reason: Annotated[str, typer.Option(help="Why the tie was wrong.")] = "", by: str = "user"):
    """Take back the ties between RECORD and ENTITY. The record file is not changed; rules will not redo it."""
    res = _run(lambda: _mem().detach(record, entity, to=to, reason=reason, by=by))
    lines = [f"took back {len(res['ties'])} tie(s) between {res['record']} and {res['detached_from']}"
             + (f"; now tied to {res['now_tied_to']}" if res["now_tied_to"] else "")]
    lines.append("ties now: " + (", ".join(f"{x['entity']} ({x['role']})" for x in res["links_now"]) or "none"))
    _out(res, "\n".join(lines))


@app.command()
def show(ident: Annotated[list[str], typer.Argument(help="One or more record ids or entities.")]):
    """Show records or entities (several ids at once)."""
    if len(ident) == 1:
        _out(_run(lambda: _mem().show(ident[0])))
    else:
        _out(_run(lambda: _mem().show_many(ident)))


@app.command()
def timeline(entity: str, with_narrower: bool = False,
             newest: Annotated[bool, typer.Option(help="Latest first (with --limit, the latest N).")] = False,
             scope: Optional[str] = None, limit: int = 200,
             full: Annotated[bool, typer.Option(help=FULL_HELP)] = False,
             type_: Annotated[Optional[str], typer.Option("--type")] = None,
             since: Optional[str] = None, until: Optional[str] = None,
             offset: Annotated[int, typer.Option(help="Skip this many records (for the next page).")] = 0):
    """Records about an entity, oldest first (or newest first)."""
    res = _run(lambda: _mem().timeline(entity, with_narrower, limit=limit, newest=newest, scope=scope, full=full,
                                       type=type_, since=since, until=until, offset=offset))
    _out(res, _rows(res["results"]) + (f"\n({res['note']})" if res.get("note") else ""))


@app.command()
def recent(entity: Optional[str] = None, scope: Optional[str] = None,
           with_narrower: Annotated[bool, typer.Option(help="Also records about instances, narrower concepts and parts.")] = False,
           since: Optional[str] = None, limit: int = 20,
           full: Annotated[bool, typer.Option(help=FULL_HELP)] = False):
    """The latest records, newest first: about an entity, inside a scope, or all."""
    res = _run(lambda: _mem().recent(entity, scope=scope, with_narrower=with_narrower, since=since, limit=limit,
                                     full=full))
    note = f"\n({res['undated']} without a date, placed by when they were stored)" if res["undated"] else ""
    _out(res, _rows(res["results"]) + note)


@app.command()
def lint():
    """Deterministic checks. Exit code 1 when there are errors."""
    res = _run(lambda: _mem().lint())
    lines = [f"ERROR {e['code']}  {e['where']}: {e['message']}" for e in res["errors"]]
    lines += [f"warn  {w['code']}  {w['where']}: {w['message']}" for w in res["warnings"]]
    lines.append(f"{len(res['errors'])} errors, {len(res['warnings'])} warnings")
    _out(res, "\n".join(lines))
    if res["errors"]:
        raise typer.Exit(1)


@app.command()
def reindex():
    """Rebuild the index from the files."""
    def go():
        m = Memory(_state["root"])
        m.store.require()
        with m.store.lock():
            return m.index.rebuild()
    res = _run(go)
    _out(res, f"indexed {res['records']} records, {res['entities']} entities, {res['errors']} invalid files")


@app.command()
def status():
    """Counts and things that need attention."""
    res = _run(lambda: _mem().status())
    _out(res, "\n".join(f"{k}: {v}" for k, v in res.items()))


# -- entity ---------------------------------------------------------------
@entity_app.command("add")
def entity_add(
    type_: Annotated[str, typer.Argument(metavar="TYPE", help="person | org | project | system | concept | place | thing")],
    name: str,
    id_: Annotated[Optional[str], typer.Option("--id", help="<type>/<slug>. Needed when the name has no ASCII letters.")] = None,
    kind: Annotated[str, typer.Option(help="instance (one particular thing) | class (a concept or a kind of thing)")] = "instance",
    description: Annotated[Optional[str], typer.Option(help="One line that tells this entity apart from similar ones.")] = None,
    alias: Annotated[Optional[list[str]], typer.Option(help="Strong name: decides this entity on its own. Repeatable.")] = None,
    short: Annotated[Optional[list[str]], typer.Option(help="Weak name (family name only, a title...). Repeatable.")] = None,
    kana: Optional[str] = None,
    identifier: Annotated[Optional[list[str]], typer.Option(help="kind:value, e.g. email:a@example.com, host:lab-devvm")] = None,
    instance_of: Annotated[Optional[list[str]], typer.Option()] = None,
    broader: Annotated[Optional[list[str]], typer.Option()] = None,
    part_of: Annotated[Optional[list[str]], typer.Option()] = None,
    scope: Annotated[Optional[str], typer.Option(help="For a concept defined inside a domain: where that definition holds.")] = None,
    created_from: Optional[str] = None,
    sensitivity: Annotated[str, typer.Option(help="none | personal | restricted. Records about a personal entity become personal.")] = "none",
    confirmed: bool = False,
    force: Annotated[bool, typer.Option(help="Create even though the name already resolves to another entity.")] = False,
):
    """Add an entity to the ledger."""
    res = _run(lambda: _mem().entity_add(
        type_, name, id=id_, kind=kind, description=description, aliases=alias, short_names=short, kana=kana,
        identifiers=identifier, instance_of=instance_of, broader=broader, part_of=part_of, scope=scope,
        created_from=created_from, status="confirmed" if confirmed else "provisional", force=force,
        sensitivity=sensitivity))
    lines = [f"added {res['id']}"]
    if res["possibly_related"]:
        lines.append("similar entities already in the ledger:")
        lines += ["  " + _cand(c) for c in res["possibly_related"]]
    _out(res, "\n".join(lines))


@entity_app.command("alias")
def entity_alias(entity: str, names: list[str], weak: Annotated[bool, typer.Option(help="Add as weak names.")] = False,
                 scope: Annotated[Optional[str], typer.Option(help="Tie a weak name to this entity inside this scope only.")] = None):
    """Add names to an entity."""
    res = _run(lambda: _mem().entity_alias(entity, names, weak, scope))
    _out(res, f"{res['id']}: added {', '.join(res['added']) or 'nothing'}")


@entity_app.command("identify")
def entity_identify(entity: str, identifiers: Annotated[list[str], typer.Argument(help="kind:value, e.g. github:octocat, github-repo:owner/repo")],
                    by: str = "user"):
    """Add identifiers to an entity. Sources that carry them (GitHub logins, mail addresses) then tie to it."""
    res = _run(lambda: _mem().entity_identify(entity, identifiers, by=by))
    _out(res, f"{res['id']}: added {', '.join(res['added']) or 'nothing'}")


@entity_app.command("unalias")
def entity_unalias(entity: str, names: list[str],
                   scope: Annotated[Optional[str], typer.Option(help="Remove a scoped name; the ties it made are taken back.")] = None,
                   reason: str = "", by: str = "user"):
    """Remove names from an entity (strong, weak, or scoped)."""
    res = _run(lambda: _mem().entity_unalias(entity, names, scope, reason, by))
    lines = [f"{res['id']}: removed {', '.join(res['removed'])}" + (f" in {res['scope']}" if res["scope"] else "")]
    if res["unlinked"]:
        lines.append(f"took back {res['unlinked']} ties the scoped name had made")
    if res["records_to_recheck"]:
        lines.append(f"records to recheck ({res['note']}): " + ", ".join(res["records_to_recheck"]))
    _out(res, "\n".join(lines))


@entity_app.command("merge")
def entity_merge(src: str, into: str, reason: Annotated[str, typer.Option(help="Why they are the same.")],
                 by: str = "user"):
    """Record that SRC is the same thing as INTO. Nothing is deleted; can be undone."""
    res = _run(lambda: _mem().entity_merge(src, into, reason, by))
    _out(res, f"merged {res['merged']} into {res['into']} (evidence class {res['class']})")


@entity_app.command("unmerge")
def entity_unmerge(src: str, reason: Annotated[str, typer.Option()], by: str = "user"):
    """Undo a merge."""
    res = _run(lambda: _mem().entity_unmerge(src, reason, by))
    _out(res, f"unmerged {res['unmerged']} from {res['from']}; records to recheck: {', '.join(res['records_to_recheck']) or 'none'}")


@entity_app.command("reject")
def entity_reject(a: str, b: str, reason: Annotated[str, typer.Option(help="Why they are different.")], by: str = "user"):
    """Record that A and B are different things, so the pair is not proposed again."""
    res = _run(lambda: _mem().entity_reject(a, b, reason, by))
    _out(res, f"recorded as different: {res['distinct'][0]} / {res['distinct'][1]} (evidence class {res['class']})")


@entity_app.command("candidates")
def entity_candidates():
    """Pairs that may be the same thing, for a person to decide."""
    res = _run(lambda: _mem().merge_candidates())
    lines = []
    for p in res:
        lines.append(f"[{p['class']}]")
        lines += ["  " + _cand(p["a"]), "  " + _cand(p["b"])]
    _out(res, "\n".join(lines) or "(no candidates)")


@entity_app.command("scan")
def entity_scan(entity: Annotated[Optional[str], typer.Argument(help="One entity; all when left out.")] = None,
                apply: Annotated[bool, typer.Option(help="Tie them (journaled as made by a rule). Without it, only list.")] = False,
                by: str = "rule:name"):
    """Records whose text holds an entity's name or strong alias but are not tied to it (e.g. written before
    the entity was added). Ties a person took back are not redone."""
    res = _run(lambda: _mem().entity_scan(entity, apply=apply, by=by))
    lines = [f"{t['record']}  -> {t['entity']}  ('{t['name']}')  {t['summary'][:60]}" for t in res["ties"]]
    head = f"{'tied' if apply else 'would tie'} {len(res['ties'])}: {res['by_entity']}"
    if res["skipped_as_taken_back"]:
        head += f" (skipped {res['skipped_as_taken_back']} a person had taken back)"
    _out(res, "\n".join([head, *lines]))


@entity_app.command("rules")
def entity_rules(min_decisions: int = 20):
    """How past decisions went, per evidence class."""
    res = _run(lambda: _mem().rule_stats(min_decisions))
    lines = [f"{s['class']:<10} same {s['same']:>3}  different {s['different']:>3}  undone {s['undone']:>3}"
             + ("  -> eligible for automatic merging (a person decides)" if s["eligible_for_auto"] else "") for s in res]
    _out(res, "\n".join(lines) or "(no decisions yet)")


# -- annotations -----------------------------------------------------------
annotate_app = typer.Typer(no_args_is_help=True, help="Add what a record is about, or what it replaces, after it was written.")
app.add_typer(annotate_app, name="annotate")


@annotate_app.command("subject")
def annotate_subject(record: str, entity: Annotated[Optional[str], typer.Argument()] = None,
                     undo: Annotated[bool, typer.Option(help="Go back to the subject written in the record.")] = False,
                     reason: str = "", by: str = "user"):
    """Set the subject of RECORD to ENTITY (no ENTITY: the record has no subject)."""
    res = _run(lambda: _mem().annotate_subject(record, entity, undo=undo, reason=reason, by=by))
    _out(res, f"{res['record']}: subject {res['subject'] or 'none'}")


@annotate_app.command("scope-subject")
def annotate_scope_subject(scope: Annotated[Optional[str], typer.Argument(help="A scope or a pattern, e.g. 'abw/shop-system-*'; or 'source:<file pattern>' to match the source file.")] = None,
                           entity: Annotated[Optional[str], typer.Argument()] = None,
                           undo: Annotated[bool, typer.Option(help="Remove the rule for SCOPE.")] = False,
                           reason: str = "", by: str = "user"):
    """Records in SCOPE are about ENTITY, unless a subject is written in or set for the record.
    With no arguments, list the rules."""
    res = _run(lambda: _mem().scope_subject(scope, entity, undo=undo, reason=reason, by=by))
    if "rules" in res:
        _out(res, "\n".join(f"{r['scope']} -> {r['entity']}" for r in res["rules"]) or "(no rules)")
    else:
        _out(res, f"{res['scope']} -> {res['entity'] or 'removed'}"
             + (f" ({res['records_with_this_subject']} records now have this subject)" if res["entity"] else ""))


@annotate_app.command("supersedes")
def annotate_supersedes(new: str, old: str,
                        undo: Annotated[bool, typer.Option(help="Record that NEW does not replace OLD.")] = False,
                        reason: str = "", by: str = "user"):
    """Record that NEW replaces OLD. OLD is kept and is hidden from search unless asked for."""
    res = _run(lambda: _mem().annotate_supersedes(new, old, undo=undo, reason=reason, by=by))
    _out(res, f"{res['record']} replaces: {', '.join(res['supersedes']) or 'nothing'}")


@annotate_app.command("same")
def annotate_same(a: str, b: str, undo: Annotated[bool, typer.Option(help="Record that they are not the same.")] = False,
                  reason: str = "", by: str = "user"):
    """Record that records A and B hold the same fact. Search shows only one of them."""
    res = _run(lambda: _mem().annotate_same(a, b, undo=undo, reason=reason, by=by))
    _out(res, f"{res['record']} same as: {', '.join(res['same_as']) or 'nothing'}")


@annotate_app.command("related")
def annotate_related(src: str, dst: str,
                     undo: Annotated[bool, typer.Option(help="Record that SRC does not refer to DST.")] = False,
                     reason: str = "", by: str = "user"):
    """Record that record SRC refers to record DST (e.g. a log line that names a pull request)."""
    res = _run(lambda: _mem().annotate_related(src, dst, undo=undo, reason=reason, by=by))
    _out(res, f"{res['record']} related: {', '.join(res['related']) or 'nothing'}")


@annotate_app.command("written")
def annotate_written(record: str, at: Annotated[str, typer.Argument(help="e.g. 2026-12-05T14:03:00+09:00")],
                     reason: str = "", by: str = "user"):
    """When the record's text was first written. Orders records that share a date."""
    res = _run(lambda: _mem().annotate_written(record, at, reason=reason, by=by))
    _out(res, f"{res['record']} written at {res['written_at']}")


@annotate_app.command("date")
def annotate_date(record: str, date: Annotated[Optional[str], typer.Argument(help="YYYY-MM-DD")] = None,
                  undo: Annotated[bool, typer.Option(help="Take back a date given later.")] = False,
                  correct: Annotated[bool, typer.Option(help="Replace a wrong date written in the record (needs --reason).")] = False,
                  reason: str = "", by: str = "user"):
    """Give a record written without a date its date, or (--correct) fix a wrong written date."""
    res = _run(lambda: _mem().annotate_date(record, date, undo=undo, correct=correct, reason=reason, by=by))
    _out(res, f"{res['record']} date: {res['occurred_at'] or 'none'}")


# -- mentions --------------------------------------------------------------
mention_app = typer.Typer(no_args_is_help=True, help="Wordings that were left unresolved when a record was written.")
app.add_typer(mention_app, name="mention")


@mention_app.command("list")
def mention_list():
    """Unresolved wordings, most frequent first."""
    res = _run(lambda: _mem().mention_list())
    lines = [f"{g['count']:>4}  {g['text']}  candidates: {', '.join(g['candidates']) or '-'}  "
             f"scopes: {', '.join(f'{k} {v}' for k, v in sorted(g['scopes'].items(), key=lambda x: -x[1])[:4])}" for g in res]
    _out(res, "\n".join(lines) or "(none)")


@mention_app.command("link")
def mention_link(text: str, entity: str, scope: Optional[str] = None, record: Optional[str] = None, by: str = "user"):
    """Tie unresolved mentions of TEXT to ENTITY (all of them, or within --scope, or in one --record)."""
    res = _run(lambda: _mem().mention_link(text, entity, scope=scope, record=record, by=by))
    _out(res, f"linked {res['linked']} mentions of '{res['text']}' to {res['id']}")


@mention_app.command("unlink")
def mention_unlink(text: str, record: Optional[str] = None,
                   by_rule: Annotated[Optional[str], typer.Option(help="Only links made by this rule, e.g. rule:scoped-name")] = None,
                   reason: str = ""):
    """Take back links made after writing."""
    res = _run(lambda: _mem().mention_unlink(text, record=record, by_rule=by_rule, reason=reason))
    _out(res, f"unlinked {res['unlinked']} mentions of '{res['text']}'")


@mention_app.command("suggest")
def mention_suggest(min_decisions: int = 5):
    """Weak names that were tied to the same entity every time: candidates for a scoped name."""
    res = _run(lambda: _mem().mention_suggest(min_decisions))
    lines = [f"'{s['text']}' in {s['scope']} -> {s['id']}  ({s['decisions']} decisions, {s['remaining']} still unresolved)\n"
             f"  to accept: amem entity alias {s['id']} '{s['text']}' --scope {s['scope']} && amem mention apply" for s in res]
    _out(res, "\n".join(lines) or "(no suggestions)")


@mention_app.command("apply")
def mention_apply():
    """Resolve unresolved mentions that a scoped name now decides."""
    res = _run(lambda: _mem().mention_apply())
    _out(res, f"linked {res['linked']} mentions by rule: {res['by_text']}"
         + (f" (skipped {res['skipped_as_taken_back']} a person had taken back)" if res["skipped_as_taken_back"] else ""))


@mention_app.command("rules")
def mention_rules():
    """Each scoped name: how many ties it made and how many a person took back."""
    res = _run(lambda: _mem().scoped_stats())
    lines = [f"'{s['text']}' in {s['scope']} -> {s['entity']}: ties {s['ties']}, taken back {s['taken_back']}" for s in res]
    _out(res, "\n".join(lines) or "(no scoped names)")


if __name__ == "__main__":
    app()
