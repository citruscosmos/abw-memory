"""Where a text stands for good: the repository, a commit and the path of its file (``Record.pin``).

``source`` says where a file was when it was read, and stops being true when the file changes or the folder is
taken away. A pin is given only when it can be followed from another machine:

- the repository has an ``origin`` that is not a path on this machine (kept as host/owner/repo: no user, no token),
- the commit is an ancestor of HEAD that a branch of origin holds, as far as this clone knows (nothing is fetched),
- the file as it is now, changes not yet committed included, is the same as in that commit.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from ..models import PIN_REPO_RE


def _git(at: Path, *args: str) -> str | None:
    try:
        return subprocess.run(["git", "--no-optional-locks", "-C", str(at), *args], capture_output=True, text=True,
                              encoding="utf-8", errors="surrogateescape", check=True).stdout
    except (subprocess.CalledProcessError, OSError):
        return None


def repo_name(url: str) -> str | None:
    """host/owner/repo of a remote's URL; None for a path on this machine or anything not understood."""
    url = url.strip()
    m = re.match(r"(?:https?|ssh|git)://(?:[^/]*@)?([^/:@]+)(?::\d+)?/(.+)$", url)
    if not m and "://" not in url:
        m = re.match(r"(?:[^/@:]+@)?([^/:@]+):(.+)$", url)
    if not m:
        return None
    name = f"{m.group(1).lower()}/{m.group(2).strip('/').removesuffix('.git')}"
    return name if PIN_REPO_RE.match(name) else None


class Pins:
    """The pins of the files under a folder, which is a repository or a part of one."""

    def __init__(self, folder: Path):
        self.repo, self.prefix, self.commits = None, "", []
        # A submodule is a repository of its own. (One that is not checked out has no .git.)
        links = [e.split("\t", 1)[1] for e in (_git(folder, "ls-files", "-s", "-z") or "").split("\0") if e.startswith("160000 ")]
        self.submodules = {d: Pins(folder / d) for d in links if (folder / d / ".git").exists()}
        self.repo = repo_name(_git(folder, "ls-remote", "--get-url", "origin") or "")
        if not self.repo:
            return
        self.prefix = (_git(folder, "rev-parse", "--show-prefix") or "").rstrip("\n")
        refs = (_git(folder, "for-each-ref", "--format=%(refname)", "refs/remotes/origin") or "").split()
        # The default branch first: other branches may be deleted one day.
        for tips in (["refs/remotes/origin/HEAD"], refs):
            commit = (_git(folder, "merge-base", "HEAD", *tips) or "").strip() if tips else ""
            if not commit or commit in [c for c, _ in self.commits]:
                continue
            held = _git(folder, "ls-tree", "-r", "-z", "--name-only", "--full-tree", commit)
            changed = _git(folder, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", commit)
            if held is not None and changed is not None:
                self.commits.append((commit, set(held.split("\0")) - set(changed.split("\0"))))

    def of(self, file: str, line: int | None = None) -> dict | None:
        """The pin of a file, given by its path from the folder."""
        for d, pins in self.submodules.items():
            if file.startswith(d + "/"):
                return pins.of(file[len(d) + 1:], line)
        path = self.prefix + file
        for commit, same in self.commits:
            if path in same:
                return {"repo": self.repo, "commit": commit, "path": path, **({"line": line} if line else {})}
        return None
