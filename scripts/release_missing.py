#!/usr/bin/env python3
"""List the release tags on `main` that have no GitHub Release.

    python3 scripts/release_missing.py [--main-ref refs/remotes/origin/main]

A release tag counts when its commit is on the first-parent line of `main`.
For each, `gh release view <tag>` is asked; the tags it cannot find a Release
for are printed, one per line. The release workflow runs this on EVERY run,
including a run that creates nothing and a run for a commit of the no-release
lane, and creates each missing Release from the CHANGELOG section of that
tag's own commit (`release_tag.py notes --head <tag>^{commit} --version X.Y.Z`).
That finishes a run that stopped after the tag, whatever has landed since.

Only `engrava--vX.Y.Z` tags are considered. `gh` saying the release is not found
makes a tag missing; any other failure (authentication, a service error, a missing
`gh`) stops with an error instead, so recovery never publishes on a guess.

Exit 0 with the (possibly empty) list; 1 when `gh` cannot answer.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from plugin_release_lib import RELEASE_NAME, classify_release_tag, exit_on_git_error, peeled_commit, repo_root_from, resolve_main_ref, run_git


def missing_releases(repo_root: Path, main_ref: str) -> list[str]:
    on_line = set(run_git(repo_root, "rev-list", "--first-parent", main_ref).split())
    missing = []
    engrava = [
        t for t in run_git(repo_root, "tag", "--list").splitlines()
        if (shape := classify_release_tag(t)) is not None and shape.name == RELEASE_NAME
    ]
    for tag in sorted(engrava):
        if peeled_commit(repo_root, tag) not in on_line:
            continue
        try:
            result = subprocess.run(["gh", "release", "view", tag], cwd=repo_root, capture_output=True, text=True, check=False)
        except FileNotFoundError:
            raise SystemExit("release-missing: the 'gh' CLI is not available") from None
        if result.returncode == 0:
            continue
        # Only "the Release does not exist" is a missing Release. An authentication
        # or service failure never established that, and must not read as it.
        if "release not found" in (result.stderr + result.stdout).lower():
            missing.append(tag)
        else:
            raise SystemExit(f"release-missing: gh could not say whether {tag} has a Release: {(result.stderr or result.stdout).strip()}")
    return missing


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--main-ref", default=None)
    args = parser.parse_args(argv[1:])
    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from(Path.cwd())
    for tag in missing_releases(repo_root, resolve_main_ref(repo_root, args.main_ref)):
        print(tag)
    return 0


if __name__ == "__main__":
    sys.exit(exit_on_git_error(main, sys.argv))
