#!/usr/bin/env python3
"""Prove `scripts/release_missing.py`: it lists the release tags on main's
first-parent line that have no GitHub Release, so the release workflow can
create each from its tag's own CHANGELOG section on EVERY run, a run that
creates nothing and a no-release run included. `gh` is a fake on PATH that
answers `gh release view <tag>` from a file.

Run via `make release-missing-test` or directly:
`python3 scripts/tests/test_release_missing.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from fixtures import UNIT, commit, make_repo, sh, write  # noqa: E402

TOOL = HERE.parent / "release_missing.py"
NOTES = HERE.parent / "release_tag.py"
FAILURES = 0
FAKE_GH = """#!/usr/bin/env bash
if [ "$1" = release ] && [ "$2" = view ] && grep -qx -- "$3" "$FAKE_GH_RELEASES"; then exit 0; fi
if [ -n "$FAKE_GH_ERROR" ]; then echo "HTTP 502: bad gateway" >&2; exit 1; fi
echo "release not found" >&2
exit 1
"""


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        print(f"    {detail}")


def run_tool(repo: Path, releases: list[str], error: bool = False) -> subprocess.CompletedProcess:
    bindir = repo.parent / "bin"
    bindir.mkdir(exist_ok=True)
    gh = bindir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    listing = repo.parent / "releases.txt"
    listing.write_text("\n".join(releases) + "\n")
    env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "FAKE_GH_RELEASES": str(listing), "FAKE_GH_ERROR": "1" if error else ""}
    return subprocess.run([sys.executable, str(TOOL), "--repo-root", str(repo), "--main-ref", "main"], capture_output=True, text=True, env=env)


def missing(repo: Path, releases: list[str]) -> list[str]:
    bindir = repo.parent / "bin"
    bindir.mkdir(exist_ok=True)
    gh = bindir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    listing = repo.parent / "releases.txt"
    listing.write_text("\n".join(releases) + "\n")
    env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "FAKE_GH_RELEASES": str(listing)}
    r = subprocess.run([sys.executable, str(TOOL), "--repo-root", str(repo), "--main-ref", "main"], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    return r.stdout.split()


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        sh(repo, "git", "checkout", "-q", "main")
        expect("V6 red: a release tag on main with no GitHub Release is listed", missing(repo, []) == ["engrava--v0.1.0"], str(missing(repo, [])))
        expect("V6 green: once the Release exists nothing is listed", missing(repo, ["engrava--v0.1.0"]) == [], "")

        # a later no-release commit lands; a run for it must still find the missing Release
        write(repo, "NOTES.md", "a no-release lane commit\n")
        commit(repo, "docs(repo): a note")
        expect("V12 the missing Release of an older tag is still listed after a no-release commit landed", missing(repo, []) == ["engrava--v0.1.0"], "")
        r = subprocess.run([sys.executable, str(NOTES), "notes", "--repo-root", str(repo), "--head", "engrava--v0.1.0^{commit}", "--version", "0.1.0"], capture_output=True, text=True)
        expect("the Release body comes from the tag's own CHANGELOG section", r.returncode == 0 and "A hand-written note for 0.1.0." in r.stdout, r.stdout + r.stderr)

        # a tag that is not on main's first-parent line is not listed
        sh(repo, "git", "checkout", "-q", "-b", "side", base)
        write(repo, f"{UNIT}/side.md", "x\n")
        side = commit(repo, "fix(plugin): a side change")
        sh(repo, "git", "tag", "-a", "engrava--v0.9.0", "-m", "side", side)
        sh(repo, "git", "checkout", "-q", "main")
        expect("a release tag whose commit is not on main's first-parent line is not listed", missing(repo, []) == ["engrava--v0.1.0"], str(missing(repo, [])))
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        sh(repo, "git", "checkout", "-q", "main")
        sh(repo, "git", "tag", "-a", "other--v1.0.0", "-m", "another namespace", base)
        expect("V6 recovery considers only engrava--v* tags: another namespace's tag is never listed", missing(repo, []) == ["engrava--v0.1.0"], str(missing(repo, [])))
        r = run_tool(repo, [], error=True)
        expect("V6 red: a gh failure that is not 'release not found' stops the step with an error, and lists nothing",
               r.returncode != 0 and r.stdout.strip() == "" and "could not say" in (r.stderr + r.stdout), r.stdout + r.stderr)
    if FAILURES:
        print(f"✗ missing releases: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ missing releases: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
