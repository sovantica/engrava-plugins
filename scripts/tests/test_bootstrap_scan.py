#!/usr/bin/env python3
"""A dry run of the content scan the private-name job makes on the FIRST release
pull request, whose base holds no scanner and no exemption file: the head's own
scanner runs with the list, and exemptions come from the head's committed file
(`--exemptions-rev <head>`), by the one exception the release process makes:
the first release pull request, whose base is the empty root, reads exemptions
from its own head, which the Owner reviews whole before the merge. The same head
with the entry removed is refused, and a later pull request, whose base holds a
file, takes exemptions from the base only. The list is a synthetic one-name
file.

Run via `make bootstrap-scan-test` or directly:
`python3 scripts/tests/test_bootstrap_scan.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REAL = Path(__file__).resolve().parent.parent.parent
SENTINEL = "zzsentinel-person"
LINE = f"shared-template-line {SENTINEL}"
FAILURES = 0


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr)
    return r.stdout.strip()


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        print(f"    {detail}")


def scan(repo: Path, list_file: Path, base: str, head: str, exemptions_rev: str, scanner_rev: str | None = None) -> tuple[int, str]:
    """Run the scanner of the HEAD working tree, or, with `scanner_rev`, the one the
    base revision holds, extracted from git objects: a later pull request runs the
    base's scanner, never the working tree's."""
    script = repo / "scripts" / "scan_private_names.py"
    if scanner_rev is not None:
        script = list_file.parent / "base-scanner.py"
        script.write_bytes(subprocess.run(["git", "show", f"{scanner_rev}:scripts/scan_private_names.py"], cwd=repo, capture_output=True, check=True).stdout)
    r = subprocess.run(
        [sys.executable, str(script), "commits", "--list", str(list_file), "--repo", str(repo),
         "--exemptions-rev", exemptions_rev, "--no-info-exemptions", "--", f"{base}..{head}"],
        capture_output=True, text=True,
    )
    return r.returncode, r.stdout + r.stderr


def bootstrap(root: Path, with_entry: bool) -> tuple[Path, Path, str, str]:
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "T"), ("commit.gpgsign", "false")):
        git(repo, "config", key, value)
    git(repo, "commit", "-q", "--allow-empty", "-m", "chore(repo): initialize repository")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "scripts").mkdir()
    shutil.copy(REAL / "scripts" / "scan_private_names.py", repo / "scripts" / "scan_private_names.py")
    (repo / ".gitignore").write_text(f"# header\n{LINE}\nnode_modules/\n")
    if with_entry:
        (repo / ".github").mkdir()
        digest = hashlib.sha256(LINE.encode()).hexdigest()
        (repo / ".github" / "private-name-exemptions.txt").write_text(f"# synthetic\n{digest}  .gitignore\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "feat(plugin): add the bundle and its tooling")
    head = git(repo, "rev-parse", "HEAD")
    names = root / "names.txt"
    names.write_text(f"{SENTINEL}\n")
    return repo, names, base, head


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        repo, names, base, head = bootstrap(Path(tmp), with_entry=True)
        code, out = scan(repo, names, base, head, exemptions_rev=head)
        expect("the first release pull request (empty base) reads exemptions from its own head, which the Owner reviews whole: the exempted line passes", code == 0, out)
        code, out = scan(repo, names, base, head, exemptions_rev=base)
        expect("the same head scanned with the empty base's exemptions (none) is refused", code == 1 and "added content" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo, names, base, head = bootstrap(Path(tmp), with_entry=False)
        code, out = scan(repo, names, base, head, exemptions_rev=head)
        expect("the same head with the entry removed is refused", code == 1 and "added content" in out and SENTINEL not in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo, names, base, head = bootstrap(Path(tmp), with_entry=True)
        # a LATER pull request: the base now holds a scanner and an (empty) exemption file; its head adds an entry for new content
        (repo / ".github" / "private-name-exemptions.txt").write_text("# no entries yet\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "chore(repo): an empty exemption file")
        later_base = git(repo, "rev-parse", "HEAD")
        (repo / "docs").mkdir()
        (repo / "docs" / "note.md").write_text(f"{LINE}\n")
        digest = hashlib.sha256(LINE.encode()).hexdigest()
        (repo / ".github" / "private-name-exemptions.txt").write_text(f"{digest}  docs/note.md\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "docs(repo): add a note and exempt it")
        later_head = git(repo, "rev-parse", "HEAD")
        (repo / "scripts" / "scan_private_names.py").write_text("raise SystemExit('a scanner edited by the pull request')\n")
        code, out = scan(repo, names, later_base, later_head, exemptions_rev=later_base, scanner_rev=later_base)
        expect("a later pull request runs the BASE revision's scanner (from git objects, not the working tree) and its own new entry is not honoured", code == 1 and "added content" in out and "edited by the pull request" not in out, out)

    # the GitHub scan shares the scanner: an added file it cannot read as text is refused there too
    for label, blob in (("an office document (a ZIP archive)", b"PK\x03\x04 stored clean text\n"), ("a file with a NUL byte", b"clean\x00text\n")):
        with tempfile.TemporaryDirectory() as tmp:
            repo, names, base, head = bootstrap(Path(tmp), with_entry=True)
            (repo / "docs").mkdir()
            (repo / "docs" / "attachment.docx").write_bytes(blob)
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "docs(repo): add an attachment")
            later_head = git(repo, "rev-parse", "HEAD")
            code, out = scan(repo, names, base, later_head, exemptions_rev=head, scanner_rev=head)
            expect(f"the pull request's content scan refuses {label}, holding no private name, as unreadable",
                   code == 1 and "cannot read it as text" in out and "takes no binary files" in out, out)
    if FAILURES:
        print(f"✗ bootstrap scan: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ bootstrap scan: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
