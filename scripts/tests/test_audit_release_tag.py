#!/usr/bin/env python3
"""Prove the tag audit (`scripts/audit_release_tag.py`) accepts a release that
meets its four conditions and refuses, each on its own, a tag whose manifest
declares another version, a tag whose commit is not on the first-parent line
of main, a tag out of order, and a tag with no GitHub Release.

Every case builds a disposable repository and puts a fake `gh` on PATH that
answers `gh release view <tag>` from a file of existing releases. Run via
`make audit-test` or directly: `python3 scripts/tests/test_audit_release_tag.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
AUDIT = REPO_ROOT / "scripts" / "audit_release_tag.py"
UNIT = "plugins/engrava"
FAILURES = 0

FAKE_GH = """#!/usr/bin/env bash
# answers `gh release view <tag>` from the file named by FAKE_GH_RELEASES
if [ "$1" = release ] && [ "$2" = view ] && grep -qx -- "$3" "$FAKE_GH_RELEASES"; then exit 0; fi
echo "release not found" >&2
exit 1
"""


def sh(cwd: Path, *args: str) -> str:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"`{' '.join(args)}` failed:\n{result.stderr}")
    return result.stdout.strip()


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def init_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    sh(repo, "git", "init", "-q", "-b", "main")
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "T"), ("commit.gpgsign", "false"), ("tag.gpgsign", "false")):
        sh(repo, "git", "config", key, value)
    return repo


def release_commit(repo: Path, version: str, declared: str | None = None) -> str:
    write_json(repo / UNIT / ".claude-plugin" / "plugin.json", {"name": "engrava", "version": declared or version})
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-q", "-m", f"chore(release): {version}")
    return sh(repo, "git", "rev-parse", "HEAD")


def tag(repo: Path, version: str, at: str) -> str:
    name = f"engrava--v{version}"
    sh(repo, "git", "tag", "-a", name, "-m", name, at)
    return name


def run_audit(repo: Path, releases: list[str], *args: str) -> tuple[int, str]:
    bindir = repo.parent / "bin"
    bindir.mkdir(exist_ok=True)
    gh = bindir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    listing = repo.parent / "releases.txt"
    listing.write_text("\n".join(releases) + "\n")
    env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "FAKE_GH_RELEASES": str(listing)}
    result = subprocess.run(
        [sys.executable, str(AUDIT), "--repo-root", str(repo), "--main-ref", "main", *args],
        capture_output=True, text=True, env=env,
    )
    return result.returncode, result.stdout + result.stderr


def expect(label: str, code: int, out: str, want_code: int, want: str | None = None) -> None:
    global FAILURES
    ok = code == want_code and (want is None or want in out)
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        print(f"    expected exit {want_code}" + (f" and {want!r}" if want else "") + f"; got {code}:")
        for line in out.splitlines():
            print(f"      {line}")


def case_green_and_each_refusal() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        first = release_commit(repo, "0.1.0")
        t1 = tag(repo, "0.1.0", first)
        second = release_commit(repo, "0.2.0")
        t2 = tag(repo, "0.2.0", second)
        code, out = run_audit(repo, [t1, t2])
        expect("V9 green: two tags in order, on main's line, manifests agree, releases exist", code, out, 0, "OK")

        code, out = run_audit(repo, [t1])
        expect("V9 red: a tag with no GitHub Release is refused", code, out, 1, "no GitHub Release")
        code, out = run_audit(repo, [t1, t2], t2)
        expect("V9 green: a single named tag is audited alone", code, out, 0, "1 release tag")

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        commit = release_commit(repo, "0.1.0", declared="0.1.1")
        t1 = tag(repo, "0.1.0", commit)
        code, out = run_audit(repo, [t1])
        expect("V9 red: a manifest that declares another version than the tag is refused", code, out, 1, "declares '0.1.1'")

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        base = release_commit(repo, "0.1.0")
        sh(repo, "git", "checkout", "-q", "-b", "side")
        side = release_commit(repo, "0.2.0")
        sh(repo, "git", "checkout", "-q", "main")
        t_main = tag(repo, "0.1.0", base)
        t_side = tag(repo, "0.2.0", side)
        code, out = run_audit(repo, [t_main, t_side])
        expect("V9 red: a tag whose commit is not on main's first-parent line is refused", code, out, 1, "first-parent line")
        # the same commit reached only through a merge's second parent is also off the line
        sh(repo, "git", "merge", "-q", "--no-ff", "side", "-m", "merge side")
        code, out = run_audit(repo, [t_main, t_side])
        expect("V9 red: a commit reachable only as a merge's second parent is still off the line", code, out, 1, "first-parent line")

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        first = release_commit(repo, "0.2.0")
        t_high = tag(repo, "0.2.0", first)
        second = release_commit(repo, "0.1.0")
        t_low = tag(repo, "0.1.0", second)
        code, out = run_audit(repo, [t_high, t_low])
        expect("V9 red: a lower version later on the line is refused as out of order", code, out, 1, "out of order")

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        code, out = run_audit(repo, [])
        expect("with no release tag at all there is nothing to audit", code, out, 0, "nothing to audit")

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        first = release_commit(repo, "0.1.0")
        t1 = tag(repo, "0.1.0", first)
        sh(repo, "git", "branch", "-m", "main", "trunk")
        code, out = run_audit(repo, [t1])
        expect("V9 red: with release tags and a base that does not resolve, the audit refuses", code, out, 1, "refs/heads/main does not exist")


def case_namespace_and_unit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        first = release_commit(repo, "0.1.0")
        t1 = tag(repo, "0.1.0", first)
        sh(repo, "git", "tag", "-a", "other--v9.9.9", "-m", "another namespace", first)
        code, out = run_audit(repo, [t1])
        expect("V9 the audit of every tag considers only engrava--v* (the other namespace is not listed)", code, out, 0, "1 release tag")
        code, out = run_audit(repo, [t1, "other--v9.9.9"], "other--v9.9.9")
        expect("V9 red: a tag in another namespace named explicitly is refused", code, out, 1, "only engrava is released")

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        write_json(repo / "plugins" / "elsewhere" / ".claude-plugin" / "plugin.json", {"name": "engrava", "version": "0.1.0"})
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "chore(release): 0.1.0")
        t = tag(repo, "0.1.0", sh(repo, "git", "rev-parse", "HEAD"))
        code, out = run_audit(repo, [t])
        expect("V9 red: a manifest named engrava anywhere but plugins/engrava is not read", code, out, 1, "plugins/engrava")


def case_same_version_surface() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        first = release_commit(repo, "0.1.0")
        t1 = tag(repo, "0.1.0", first)
        (repo / "plugins" / "engrava" / "NOTES.md").write_text("a correction merged after the tag, at the same version\n")
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "fix(plugin): a correction at the same version")
        code, out = run_audit(repo, [t1])
        expect("V9 red: main declares the tagged version but its installed surface differs from the tag's", code, out, 1, "does not hold what main installs")
        sh(repo, "git", "reset", "-q", "--hard", first)
        (repo / "NOTES.md").write_text("outside the bundle\n")
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "docs(repo): a note outside the bundle")
        code, out = run_audit(repo, [t1])
        expect("V9 green: a later commit that leaves the installed surface alone keeps the audit green", code, out, 0, "OK")


def main() -> int:
    case_green_and_each_refusal()
    case_namespace_and_unit()
    case_same_version_surface()
    if FAILURES:
        print(f"✗ release-tag audit: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ release-tag audit: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
