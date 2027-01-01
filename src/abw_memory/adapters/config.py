"""``sources.toml`` at the top of a memory: which originals are brought in.

  [abw]
  namespace = "me/abw-main"            # whose works these are (default: the git origin of the abw root)
  works = ["shop-*", "home-network"]   # names of work folders without the date; ["*"] for all of them
  skip = ["home-network/work"]         # folders of a work to leave out

  [github]
  repos = ["me/shop"]                  # pull requests, issues, comments, commit messages
  [github.keys]                        # a repository that was renamed, or took the name of an older one
  "me/shop-old" = "me/shop"            # renamed: keep the name its records have
  "me/shop" = "me/shop@2026-05"        # new under the same name: keep it apart from the old one

  [docs."me/shop"]                     # document files of a repository
  paths = ['README\\.md', 'docs/.*\\.md']   # regular expressions for the whole path
  canonical = "me/shop-new"            # leave out what this repository already holds (for a copied repository)
  moved_paths = 'docs/[\\w./-]*'        # paths written in the text that may differ between the two copies

  [career]
  people = ["person/hanako"]           # whose career files may be brought in (ids of the ledger)

Nothing is brought in unless it is named here (or on the command line).
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from ..store import MemoryError_

KNOWN = {"abw": {"namespace", "works", "skip"}, "github": {"repos", "keys"}, "docs": None,
         "career": {"people"}}
KNOWN_DOCS = {"paths", "canonical", "moved_paths"}


def _strings(where: str, value) -> None:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise MemoryError_("bad_sources", f"sources.toml: {where} is not a list of strings")


def load(root: str | Path) -> dict:
    path = Path(root) / "sources.toml"
    if not path.exists():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise MemoryError_("bad_sources", f"{path}: {e}") from e
    # A misspelt key must not quietly widen or narrow what is brought in.
    for section, body in data.items():
        if section not in KNOWN or not isinstance(body, dict):
            raise MemoryError_("bad_sources", f"sources.toml: unknown section '{section}'", "sections: abw, github, docs, career")
        for name, value in (body.items() if section == "docs" else [(section, body)]):
            known = KNOWN_DOCS if section == "docs" else KNOWN[section]
            if not isinstance(value, dict) or set(value) - known:
                raise MemoryError_("bad_sources", f"sources.toml: unknown setting in '{name}'", f"settings: {', '.join(sorted(known))}")
            if "keys" in value and not (isinstance(value["keys"], dict) and all(isinstance(v, str) for v in value["keys"].values())):
                raise MemoryError_("bad_sources", "sources.toml: github.keys is not a table of names")
            for key in ("works", "skip", "repos", "paths", "people"):
                if key in value:
                    _strings(f"{name}.{key}", value[key])
    return data
