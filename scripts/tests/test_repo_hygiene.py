#!/usr/bin/env python3
"""Prove repository hygiene refuses a tracked `.gitattributes`, at any depth, that
sets `export-ignore` or `export-subst`: the host validator is handed a
`git archive` of a commit, and those attributes make an archive leave files out
or rewrite them, so what it validated would not be what a checkout installs.

Run via `make hygiene-test` or directly: `python3 scripts/tests/test_repo_hygiene.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from fixtures import UNIT, commit, real_repo, run, write  # noqa: E402

FAILURES = 0


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        print(f"    {detail}")


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = real_repo(Path(tmp))
        code, out = run("check_repo_hygiene.py", repo)
        expect("a tree without a .gitattributes passes", code == 0, out)

        write(repo, ".gitattributes", "* text=auto\n# plugins/engrava/README.md export-ignore\n*.md linguist-documentation\n-export-ignore\n")
        commit(repo, "chore(repo): harmless attributes")
        code, out = run("check_repo_hygiene.py", repo)
        expect("harmless attributes, a comment and an unset form pass", code == 0, out)

        write(repo, ".gitattributes", "plugins/engrava/skills export-ignore\n")
        commit(repo, "chore(repo): leave the skills out of the archive")
        code, out = run("check_repo_hygiene.py", repo)
        expect("V6 red: export-ignore at the root is refused", code == 1 and "export-ignore or export-subst" in out, out)

        write(repo, ".gitattributes", "* text=auto\n")
        write(repo, f"{UNIT}/.gitattributes", "README.md export-subst\n")
        commit(repo, "chore(repo): rewrite the readme in the archive")
        code, out = run("check_repo_hygiene.py", repo)
        expect("V6 red: export-subst in a nested .gitattributes is refused", code == 1 and f"{UNIT}/.gitattributes:1" in out, out)

        write(repo, f"{UNIT}/.gitattributes", "README.md export-ignore=true\n")
        commit(repo, "chore(repo): another spelling")
        code, out = run("check_repo_hygiene.py", repo)
        expect("V6 red: the attribute with a value is refused too", code == 1, out)
    if FAILURES:
        print(f"✗ repository hygiene: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ repository hygiene: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
