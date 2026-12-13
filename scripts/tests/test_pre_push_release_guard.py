#!/usr/bin/env python3
"""Prove `.githooks/pre-push` against a real disposable working repository, a
real bare remote and real `git push` attempts: it refuses every push of a
release tag, and refuses a push whose commits carry a private name, in the
message, the author, the committer or the added content, each on its own.

The list the scan reads is synthetic: a file in a temporary directory holding
one obviously made-up name. No real private name appears here.

Run via `make pre-push-hook` or directly:
`python3 scripts/tests/test_pre_push_release_guard.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SENTINEL = "zzsentinel-person"
FAILURES = 0


def git(cwd: Path, *args: str, env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, env={**os.environ, **(env or {})}
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed:\n{result.stderr}")
    return result


def make_clone(root: Path, list_text: str | None = f"{SENTINEL}\n", maintainer: str | None = "") -> tuple[Path, Path, Path | None]:
    """A clone with the real hook and scanner and a bare remote. It records
    itself as a maintainer's when it has a list and as a contributor's when it
    has none, unless `maintainer` says otherwise; None leaves it unrecorded."""
    remote = root / "remote.git"
    work = root / "work"
    git(root, "init", "-q", "--bare", "-b", "main", str(remote))
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    for key, value in (("user.email", "dev@example.invalid"), ("user.name", "Dev"), ("commit.gpgsign", "false"), ("tag.gpgsign", "false")):
        git(work, "config", key, value)
    for rel in (".githooks/pre-push",):
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / rel, work / rel)
    shutil.copytree(REPO_ROOT / "scripts", work / "scripts", ignore=shutil.ignore_patterns("tests", "__pycache__"))
    # The branch checks a push runs (the no-release check, the release-version
    # guard) have suites of their own and need a whole plugin repository; here
    # stand-ins pass and say they ran, so this suite tests the scan.
    for script in ("check_no_release_pull_request.py", "check_release_version.py"):
        (work / "scripts" / script).write_text(
            "#!/usr/bin/env python3\nimport sys\nprint('stand-in " + script + " ran: ' + ' '.join(sys.argv[1:]), file=sys.stderr)\n"
        )
    (work / ".claude-plugin").mkdir()
    (work / "README.md").write_text("a readme\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "chore(repo): start")
    git(work, "remote", "add", "origin", str(remote))
    # seed the remote with the hook switched off: this is a disposable repository
    git(work, "-c", "core.hooksPath=/dev/null", "push", "-q", "origin", "main")
    install = subprocess.run(["bash", "scripts/install_hooks.sh", "--no-commitlint"], cwd=work, capture_output=True, text=True)
    if install.returncode != 0:
        raise RuntimeError(f"install_hooks.sh failed:\n{install.stdout}{install.stderr}")
    list_file = None
    if list_text is not None:
        list_file = root / "names.txt"
        list_file.write_text(list_text, encoding="utf-8")
        git(work, "config", "privatenames.file", str(list_file))
    if maintainer == "":
        maintainer = "true" if list_text is not None else "false"
    if maintainer is not None:
        git(work, "config", "privatenames.maintainer", maintainer)
    return work, remote, list_file


def installed(work: Path) -> Path:
    """The installed copy of the hooks `make install` makes, which
    core.hooksPath names: a versioned directory in the git directory, never the
    working tree."""
    return Path(git(work, "config", "--get", "core.hooksPath").stdout.strip())


def push(work: Path, *refspecs: str) -> tuple[int, str]:
    result = git(work, "push", "origin", *refspecs, check=False)
    return result.returncode, result.stdout + result.stderr


def expect(label: str, code: int, out: str, want_code: int, want: str | None = None, absent: str | None = None) -> None:
    global FAILURES
    ok = code == want_code and (want is None or want in out) and (absent is None or absent not in out)
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        print(f"    expected exit {want_code}" + (f" and {want!r}" if want else "") + f"; got {code}:")
        for line in out.splitlines():
            print(f"      {line}")


def new_commit(work: Path, message: str = "docs(readme): edit", content: str = "x\n", name: str | None = None,
               author: str | None = None, committer: str | None = None, path: str = "notes.txt") -> None:
    (work / path).parent.mkdir(parents=True, exist_ok=True)
    (work / path).write_text(content)
    git(work, "add", "-A")
    env = {}
    if author:
        env.update(GIT_AUTHOR_NAME=author)
    if committer:
        env.update(GIT_COMMITTER_NAME=committer)
    git(work, "commit", "-q", "-m", message, env=env)


def case_release_tags() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        git(work, "tag", "-a", "engrava--v0.1.0", "-m", "x")
        code, out = push(work, "engrava--v0.1.0")
        expect("V8 red: creating a release tag by push is refused", code, out, 1, "is a release tag")
        git(work, "tag", "engrava--v9.9.9")
        code, out = push(work, "--tags")
        expect("V8 red: --tags carrying a release tag is refused", code, out, 1, "is a release tag")
        git(work, "-c", "core.hooksPath=/dev/null", "push", "-q", "origin", "engrava--v0.1.0")
        code, out = push(work, ":refs/tags/engrava--v0.1.0")
        expect("V8 red: deleting a release tag by push is refused", code, out, 1, "is a release tag")
        git(work, "tag", "-d", "engrava--v0.1.0", "engrava--v9.9.9")
        git(work, "tag", "notes-2026")
        code, out = push(work, "notes-2026")
        expect("V8 green: an ordinary tag is pushed", code, out, 0)
        git(work, "tag", "notes--v1x.2y.3z")
        code, out = push(work, "notes--v1x.2y.3z")
        expect("V8 green: a tag that only looks like a release tag is pushed", code, out, 0)


def case_scan() -> None:
    cases = [
        ("message", dict(message=f"docs(readme): thanks to {SENTINEL}")),
        ("author name", dict(author=f"{SENTINEL} Smith")),
        ("committer name", dict(committer=f"{SENTINEL} Jones")),
        ("added content", dict(content=f"line one\nwritten for {SENTINEL}\n")),
        ("added path", dict(path=f"{SENTINEL}/notes.txt")),
    ]
    for label, kwargs in cases:
        with tempfile.TemporaryDirectory() as tmp:
            work, remote, _ = make_clone(Path(tmp))
            new_commit(work, **kwargs)
            code, out = push(work, "main")
            expect(f"V8 red: the sentinel in a commit's {label} refuses the push", code, out, 1, "REFUSED", absent=SENTINEL)
            remote_head = git(remote, "rev-parse", "main").stdout.strip()
            local_base = git(work, "rev-parse", "HEAD~1").stdout.strip()
            expect(f"V8 red: nothing reached the remote ({label})", int(remote_head != local_base), "", 0)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        new_commit(work)
        code, out = push(work, "main")
        expect("V8 green: a clean push passes", code, out, 0)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        new_commit(work, message=f"docs(readme): {SENTINEL}")
        git(work, "-c", "core.hooksPath=/dev/null", "push", "-q", "origin", "main")
        new_commit(work, content="clean\n", path="more.txt")
        code, out = push(work, "main")
        expect("V8 green: only the commits being pushed are scanned, not history already on the remote", code, out, 0)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        new_commit(work, message=f"docs(readme): {SENTINEL}")
        code, out = push(work, "main:refs/heads/docs/new-branch")
        expect("V8 red: a new branch is scanned against what the remote already has", code, out, 1, "REFUSED")

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp), list_text=None)
        new_commit(work, message=f"docs(readme): {SENTINEL}")
        code, out = push(work, "main")
        expect("an unset list skips the scan and says so (a contributor's clone)", code, out, 0, "privatenames.file is not set")

    for label, text in (("an empty list", "# nothing\n"), ("an invalid pattern", "ok\n(unclosed\n")):
        with tempfile.TemporaryDirectory() as tmp:
            work, remote, _ = make_clone(Path(tmp), list_text=text)
            new_commit(work)
            code, out = push(work, "main")
            expect(f"V8 red: {label} refuses the push rather than passing it", code, out, 1, "REFUSED")

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, list_file = make_clone(Path(tmp))
        assert list_file is not None
        list_file.unlink()
        new_commit(work)
        code, out = push(work, "main")
        expect("V8 red: a list that cannot be read refuses the push", code, out, 1, "could not be read")


def verdict(label: str, ok: bool, out: str) -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        for line in out.splitlines():
            print(f"      {line}")


def digest(line: bytes | str) -> str:
    return hashlib.sha256(line if isinstance(line, bytes) else line.encode("utf-8")).hexdigest()


def exempt(work: Path, *entries: tuple[str, str | bytes], where: str) -> None:
    """Make `entries` exempt, in one of the places an exemption can live.

    `remote`: the tracked file, committed and pushed (hooks off: this is a
    disposable repository) so the remote-tracking ref of main holds it.
    `info`: the untracked file in the git directory, which no push carries.
    `branch`: the tracked file, committed on the branch only, never pushed.
    `worktree`: the tracked file edited in the working tree, not committed."""
    text = "# synthetic\n" + "".join(f"{digest(line)}  {path}\n" for path, line in entries)
    if where == "info":
        info = work / ".git" / "info"
        info.mkdir(exist_ok=True)
        (info / "private-name-exemptions").write_text(text)
        return
    target = work / ".github" / "private-name-exemptions.txt"
    target.parent.mkdir(exist_ok=True)
    target.write_text(text)
    if where == "worktree":
        return
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "chore(repo): list an exempted line")
    if where == "remote":
        git(work, "-c", "core.hooksPath=/dev/null", "push", "-q", "origin", "main")
        git(work, "fetch", "-q", "origin")


def case_exemptions() -> None:
    shared = f"shared-template-line {SENTINEL}"
    body = f"# header\n{shared}\nnode_modules/\n"

    def attempt(label: str, where: str, entry: tuple[str, str | bytes], want_pass: bool, *, content: str | bytes = body,
                path: str = ".gitignore", message: str = "docs(repo): a shared template file", author: str | None = None,
                needle: str = "added content", refspecs: tuple[str, ...] = ("main",)) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work, remote, _ = make_clone(Path(tmp))
            exempt(work, entry, where=where)
            target = work / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content if isinstance(content, bytes) else content.encode())
            git(work, "add", "-A")
            git(work, "commit", "-q", "-m", message, env={"GIT_AUTHOR_NAME": author} if author else None)
            code, out = push(work, *refspecs)
            if want_pass:
                verdict(label, code == 0, out)
            else:
                verdict(label, code == 1 and needle in out and SENTINEL not in out, out)

    gi = (".gitignore", shared)
    attempt("V8 green: a line exempted in the remote main's tracked file passes the content scan", "remote", gi, True)
    attempt("V8 green: the same line exempted in the untracked info file passes", "info", gi, True)
    attempt("V8 red: a branch that adds its own exemption and the matching content is refused on push", "branch", gi, False)
    attempt("V8 red: a tracked exemption edited in the working tree only exempts nothing", "worktree", gi, False)
    attempt("V8 red: the same line with one character changed is refused", "info", gi, False,
            content=body.replace("template", "templates"))
    attempt("V8 red: the same text in a commit message is refused, exemption or not", "info", gi, False,
            message=f"chore(repo): add {shared}", needle="message")
    attempt("V8 red: an entry naming another path does not exempt the line", "info", ("other.txt", shared), False)
    attempt("V8 red: the same line in a different path than the entry's is refused", "info", gi, False, path="docs/.gitignore")
    attempt("V8 red: an exemption never covers an author name", "info", gi, False, author=f"{SENTINEL} Smith", needle="author")
    attempt("V8 red: a second, unlisted line in the same file is refused", "info", gi, False, content=body + f"another line {SENTINEL}\n")
    attempt("V8 red: a CRLF variant of an exempted LF line is refused", "info", gi, False,
            content=f"# header\r\n{shared}\r\nnode_modules/\r\n".encode())
    attempt("V8 green: an entry made from the raw bytes, carriage return included, exempts its CRLF line", "info",
            (".gitignore", shared.encode() + b"\r"), True, content=f"# header\r\n{shared}\r\nnode_modules/\r\n".encode())
    attempt("V8 red: a branch's own exemption is refused for EVERY ref of a multi-ref push", "branch", gi, False,
            refspecs=("main", "main:refs/heads/docs/second"))
    attempt("V8 green: an exemption in the info file covers every ref of a multi-ref push", "info", gi, True,
            refspecs=("main", "main:refs/heads/docs/second"))

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        info = work / ".git" / "info"
        info.mkdir(exist_ok=True)
        (info / "private-name-exemptions").write_text("not a digest  .gitignore\n")
        new_commit(work)
        code, out = push(work, "main")
        verdict("V8 red: a malformed exemption file refuses the push rather than exempting nothing silently", code == 1 and "malformed entry" in out, out)

    verdict("the digest of a line is SHA-256 of its text without the trailing newline", digest("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", "")


def case_coverage() -> None:
    def pushed(work: Path, *refspecs: str) -> tuple[int, str]:
        return push(work, *refspecs)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        (work / "blob.bin").write_bytes(b"\x00\x01\x02" + SENTINEL.encode() + b"\xff\xfe")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add a data file")
        code, out = pushed(work, "main")
        verdict("V8 red: the sentinel inside a binary file refuses the push", code == 1 and "added content" in out and SENTINEL not in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        (work / f"{SENTINEL}.txt").write_bytes(b"")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add an empty file")
        code, out = pushed(work, "main")
        verdict("V8 red: the sentinel in the name of an EMPTY new file refuses the push", code == 1 and "added path" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        (work / f"caf\u00e9-{SENTINEL}.txt").write_bytes(b"")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add an empty file with a non-ASCII name")
        code, out = pushed(work, "main")
        verdict("V8 red: a non-ASCII path (listed NUL-separated, not quoted) is scanned", code == 1 and "added path" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        (work / "notes.txt").write_text(f"old line {SENTINEL}\n")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add notes")
        git(work, "-c", "core.hooksPath=/dev/null", "push", "-q", "origin", "main")
        (work / "notes.txt").write_text(f"old line {SENTINEL}\nanother line\n")
        git(work, "commit", "-q", "-a", "-m", "docs(repo): add a line")
        code, out = pushed(work, "main")
        verdict("V8 red: a changed file is scanned in full, not only its added lines", code == 1 and "added content" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        code, out = pushed(work, f"main:refs/heads/docs/{SENTINEL}")
        verdict("V8 red: the destination ref name is scanned", code == 1 and "destination ref name" in out and SENTINEL not in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        git(work, "tag", "-a", "notes-2026", "-m", f"a note for {SENTINEL}")
        code, out = pushed(work, "notes-2026")
        verdict("V8 red: an annotated tag's message is scanned", code == 1 and "tag object" in out, out)
        git(work, "tag", "-d", "notes-2026")
        git(work, "tag", "-a", "notes-2027", "-m", "a clean note", env={"GIT_COMMITTER_NAME": f"{SENTINEL} Jones"})
        code, out = pushed(work, "notes-2027")
        verdict("V8 red: an annotated tag's tagger is scanned", code == 1 and "tag object" in out, out)
        git(work, "tag", "-d", "notes-2027")
        git(work, "tag", "-a", "notes-2028", "-m", "a clean note")
        code, out = pushed(work, "notes-2028")
        verdict("V8 green: a clean annotated tag is pushed", code == 0, out)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=work, input=f"x {SENTINEL}", capture_output=True, text=True, check=True).stdout.strip()
        git(work, "tag", "blob-tag", blob)
        code, out = pushed(work, "blob-tag")
        verdict("V8 red: a ref that points at a blob is refused", code == 1 and "points at a blob" in out, out)
        tree = git(work, "rev-parse", "HEAD^{tree}").stdout.strip()
        git(work, "tag", "tree-tag", tree)
        code, out = pushed(work, "tree-tag")
        verdict("V8 red: a ref that points at a tree is refused", code == 1 and "points at a tree" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        new_commit(work, message=f"docs(repo): {SENTINEL}")
        git(work, "-c", "core.hooksPath=/dev/null", "push", "-q", "origin", "main")
        git(work, "fetch", "-q", "origin")
        code, out = pushed(work, "main:refs/heads/docs/another-branch")
        verdict("V8 red: a NEW ref is scanned over every commit reachable from it, even those a remote-tracking ref already has", code == 1 and "message" in out, out)


def case_round4() -> None:
    text = f"written for {SENTINEL} yesterday\n"
    encodings = {
        "UTF-16 LE with a byte order mark": ("\ufeff" + text).encode("utf-16-le"),
        "UTF-16 BE with a byte order mark": b"\xfe\xff" + text.encode("utf-16-be"),
        "UTF-16 LE without a mark": text.encode("utf-16-le"),
        "UTF-16 BE without a mark": text.encode("utf-16-be"),
        "UTF-32 LE with a byte order mark": b"\xff\xfe\x00\x00" + text.encode("utf-32-le"),
        "UTF-32 BE without a mark": text.encode("utf-32-be"),
    }
    for label, blob in encodings.items():
        with tempfile.TemporaryDirectory() as tmp:
            work, remote, _ = make_clone(Path(tmp))
            (work / "notes.txt").write_bytes(blob)
            git(work, "add", "-A")
            git(work, "commit", "-q", "-m", "docs(repo): add a notes file")
            code, out = push(work, "main")
            verdict(f"V8 red: the sentinel in a file encoded as {label} is refused", code == 1 and "added content" in out and SENTINEL not in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        (work / "notes.txt").write_bytes("a clean line\n".encode("utf-16-le"))
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add a clean UTF-16 file")
        code, out = push(work, "main")
        verdict("V8 red: a clean UTF-16 file is refused too: the scan reads UTF-8 only, and a NUL byte hides content", code == 1 and "cannot read it as text" in out, out)

    # a replace ref must not hide a commit from the scan
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        new_commit(work, message=f"docs(repo): {SENTINEL}")
        bad = git(work, "rev-parse", "HEAD").stdout.strip()
        git(work, "checkout", "-q", "-b", "clean", "HEAD~1")
        new_commit(work, message="docs(repo): a clean commit", content="clean\n", path="clean.txt")
        good = git(work, "rev-parse", "HEAD").stdout.strip()
        git(work, "checkout", "-q", "main")
        git(work, "replace", bad, good)
        code, out = push(work, "main")
        verdict("V8 red: a replace ref that shows a clean commit in place of a bad one does not hide it", code == 1 and "message" in out, out)

    # a maintainer's clone has no skip
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp), list_text=None)
        git(work, "config", "privatenames.maintainer", "true")
        new_commit(work)
        code, out = push(work, "main")
        verdict("V8 red: a clone marked privatenames.maintainer with no list refuses the push", code == 1 and "maintainer" in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp), list_text=None, maintainer="false")
        new_commit(work)
        code, out = push(work, "main")
        verdict("V8 green: a contributor's clone (no list, recorded false) is not refused, and says the scan was skipped", code == 0 and "skipped" in out, out)
    # a clone that has not recorded whether it is a maintainer's refuses every push
    for list_text in (None, f"{SENTINEL}\n"):
        with tempfile.TemporaryDirectory() as tmp:
            work, remote, _ = make_clone(Path(tmp), list_text=list_text, maintainer=None)
            new_commit(work)
            code, out = push(work, "main")
            verdict(f"V8 red: privatenames.maintainer unset ({'with' if list_text else 'without'} a list) refuses the push and says how to record it",
                    code == 1 and "has not recorded" in out and "privatenames.maintainer true" in out and "privatenames.maintainer false" in out, out)
            verdict("V8 red: ... and nothing reached the remote", git(remote, "rev-parse", "main").stdout.strip() != git(work, "rev-parse", "HEAD").stdout.strip(), "")

    # the marker is a git boolean: every spelling git reads as true marks a maintainer
    for spelling in ("TRUE", "yes", "On", "1"):
        with tempfile.TemporaryDirectory() as tmp:
            work, remote, _ = make_clone(Path(tmp), list_text=None)
            git(work, "config", "privatenames.maintainer", spelling)
            new_commit(work)
            code, out = push(work, "main")
            verdict(f"V8 red: privatenames.maintainer = {spelling!r} with no list refuses the push", code == 1 and "maintainer" in out and "skipped" not in out, out)
    for spelling in ("false", "no", "off", "0"):
        with tempfile.TemporaryDirectory() as tmp:
            work, remote, _ = make_clone(Path(tmp), list_text=None)
            git(work, "config", "privatenames.maintainer", spelling)
            new_commit(work)
            code, out = push(work, "main")
            verdict(f"V8 green: privatenames.maintainer = {spelling!r} is a contributor's clone; the scan is skipped and says so", code == 0 and "skipped" in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        git(work, "config", "privatenames.maintainer", "maybe")
        new_commit(work)
        code, out = push(work, "main")
        verdict("V8 red: privatenames.maintainer set to a value git refuses as a boolean refuses the push and says so", code == 1 and "does not accept as a boolean" in out, out)

    # nothing fails open: a helper that cannot run refuses the push
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        (installed(work) / "scripts" / "plugin_release_lib.py").write_text("raise SystemExit('broken helper')\n")
        git(work, "tag", "notes-2030")
        code, out = push(work, "notes-2030")
        verdict("V8 red: a tag classifier that cannot run refuses an ordinary tag rather than letting it through", code == 1 and "cannot be judged" in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        (installed(work) / "scripts" / "scan_private_names.py").write_text("raise SystemExit('broken scanner')\n")
        new_commit(work)
        code, out = push(work, "main")
        verdict("V8 red: a scanner that cannot run refuses the push", code != 0, out)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        (installed(work) / "scripts" / "check_release_version.py").unlink()
        new_commit(work)
        code, out = push(work, "main")
        verdict("V8 red: an installed copy that lacks a script the hook runs refuses the push and says to run make install",
                code == 1 and "make install" in out and "check_release_version.py is missing" in out, out)


def case_raw_object() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        git(work, "checkout", "-q", "-b", "side")
        new_commit(work, content="side\n", path="side.txt", message="docs(repo): a side file")
        git(work, "checkout", "-q", "main")
        side = git(work, "rev-parse", "side").stdout.strip()
        head = git(work, "rev-parse", "HEAD").stdout.strip()
        tree = git(work, "rev-parse", "HEAD^{tree}").stdout.strip()
        stamp = "1796995583 +0100"
        raw_commit = (
            f"tree {tree}\nparent {head}\nparent {side}\nauthor Dev <dev@example.invalid> {stamp}\n"
            f"committer Dev <dev@example.invalid> {stamp}\n"
            f"mergetag object {side}\n type commit\n tag pre-merge\n tagger Dev <dev@example.invalid> {stamp}\n \n"
            f" a note for {SENTINEL}\n\nMerge tag pre-merge\n"
        )
        merge = subprocess.run(["git", "hash-object", "-t", "commit", "-w", "--stdin"], cwd=work, input=raw_commit, capture_output=True, text=True, check=True).stdout.strip()
        git(work, "update-ref", "refs/heads/main", merge)
        raw = git(work, "cat-file", "commit", "HEAD").stdout
        verdict("setup: the merge commit carries a mergetag header with the annotation", "mergetag" in raw and SENTINEL in raw, raw)
        verdict("setup: the commit message itself is clean", SENTINEL not in git(work, "log", "-1", "--format=%B").stdout, "")
        code, out = push(work, "main")
        verdict("V8 red: a mergetag header carrying the sentinel is refused (the whole raw commit object is scanned)", code == 1 and "raw commit object" in out and SENTINEL not in out, out)


def case_unreadable_files() -> None:
    """An added file the content scan cannot read as text is refused, whatever it
    holds, and no exemption covers it. Each kind holds NO private name, so the
    refusal is the file's kind alone."""
    kinds = {
        "a file with a NUL byte": b"a clean line\x00another clean line\n",
        "a file that does not decode as UTF-8": "caf\u00e9 au lait\n".encode("latin-1"),
        "a ZIP archive (an office document is one)": b"PK\x03\x04" + b"stored clean text, uncompressed\n",
        "an empty ZIP archive": b"PK\x05\x06" + b"clean",
        "a gzip stream": b"\x1f\x8b" + b"clean",
        "a bzip2 stream": b"BZh9" + b"clean",
        "an xz stream": b"\xfd7zXZ\x00" + b"clean",
        "a zstd stream": b"\x28\xb5\x2f\xfd" + b"clean",
        "a 7z archive": b"7z\xbc\xaf\x27\x1c" + b"clean",
        "a PDF document": b"%PDF-1.7\nclean text\n",
    }
    for label, blob in kinds.items():
        with tempfile.TemporaryDirectory() as tmp:
            work, remote, _ = make_clone(Path(tmp))
            (work / "docs").mkdir()
            (work / "docs" / "attachment.dat").write_bytes(blob)
            git(work, "add", "-A")
            git(work, "commit", "-q", "-m", "docs(repo): add an attachment")
            code, out = push(work, "main")
            verdict(f"V8 red: {label}, holding no private name, is refused as unreadable and the message says no binary files are taken",
                    code == 1 and "cannot read it as text" in out and "takes no binary files" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        head = git(work, "rev-parse", "HEAD").stdout.strip()
        git(work, "update-index", "--add", "--cacheinfo", f"160000,{head},vendor/module")
        git(work, "commit", "-q", "-m", "chore(repo): add a submodule entry")
        code, out = push(work, "main")
        verdict("V8 red: a gitlink (a submodule entry) is refused as unreadable", code == 1 and "gitlink" in out and "takes no binary files" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        blob = b"PK\x03\x04 one line\n"
        exempt(work, ("docs/attachment.dat", blob.rstrip(b"\n")), where="info")
        (work / "docs").mkdir()
        (work / "docs" / "attachment.dat").write_bytes(blob)
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add an attachment")
        code, out = push(work, "main")
        verdict("V8 red: an exemption of every line of an unreadable file does not cover it", code == 1 and "cannot read it as text" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        (work / "docs").mkdir()
        (work / "docs" / "notes.md").write_bytes("\ufeffPlain UTF-8 text, with a byte order mark and an \u00e9.\n".encode("utf-8"))
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add notes")
        code, out = push(work, "main")
        verdict("V8 green: a plain UTF-8 text file is pushed", code == 0, out)


def case_byte_order_mark() -> None:
    """A byte order mark changes nothing: a list saved with one reads its first
    pattern, a list that holds only one and comments holds no pattern and
    refuses, and a file that starts with one is matched from its first
    character, so a pattern anchored at the start still matches there."""
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp), list_text=f"\ufeff{SENTINEL}\n")
        new_commit(work, content=f"a line with {SENTINEL} in it\n")
        code, out = push(work, "main")
        verdict("V8 red: a list saved with a byte order mark still matches with its first pattern", code == 1 and "added content" in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp), list_text="\ufeff# only a comment\n# and another\n")
        new_commit(work)
        code, out = push(work, "main")
        verdict("V8 red: a list that is a byte order mark and comments holds no pattern, and the push is refused",
                code == 1 and "holds no patterns" in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp), list_text=f"^{SENTINEL}\n")
        (work / "notes.txt").write_bytes(f"\ufeff{SENTINEL} opens this file\n".encode("utf-8"))
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add notes")
        code, out = push(work, "main")
        verdict("V8 red: a file that starts with a byte order mark and the sentinel is refused by a pattern anchored at the start",
                code == 1 and "added content" in out, out)


def case_encoded_payloads() -> None:
    """Text that carries an encoded payload counts as unreadable and is refused,
    whatever it decodes to, and no exemption covers it: a saved email with an
    attachment, a data URI, a long base64 run. Ordinary text passes."""
    import base64
    from email.message import EmailMessage

    mail = EmailMessage()
    mail["Subject"] = "a question about the plugin"
    mail["From"] = "someone@example.invalid"
    mail["To"] = "support@example.invalid"
    mail.set_content("Hello, the attached notes describe the problem.\n")
    mail.add_attachment(f"notes from {SENTINEL}\n".encode(), maintype="text", subtype="plain", filename="notes.txt", cte="base64")
    printable = EmailMessage()
    printable["Subject"] = "a second question"
    printable.set_content(f"caf\u00e9 {SENTINEL} \u00e9t\u00e9\n", cte="quoted-printable")
    from email import policy
    folded = mail.as_bytes(policy=policy.default.clone(max_line_length=20))
    # the header's name and its value on separate lines, as Python's serializer
    # writes it when lines are short
    header = ("Content-" + "Transfer-Encoding").encode()
    verdict("(setup: the folded email carries the header's name with its value on a continuation line)",
            header + b":\n " in folded and header + b": " not in folded, folded.decode()[:400])
    scheme = "da" + "ta"
    marker = ";" + "base64,"
    encoded = base64.b64encode(SENTINEL.encode()).decode()
    payloads = {
        "a saved email with a base64 attachment carrying the sentinel": (mail.as_bytes(), "docs/support.eml"),
        "the same email serialised by Python's email package with every header folded": (folded, "docs/support-folded.eml"),
        "a saved email with a quoted-printable part": (printable.as_bytes(), "docs/support2.eml"),
        "a data URI": (f"![logo]({scheme}:text/plain{marker}{encoded})\n".encode(), "docs/page.md"),
        "a data URI with a percent-escaped filename parameter": (f"![notes]({scheme}:text/plain;name=my%20notes.txt{marker}{encoded})\n".encode(), "docs/page2.md"),
        "a run of 120 or more base64 characters": (b"key = " + base64.b64encode(b"clean bytes " * 10) + b"\n", "docs/key.txt"),
        "a data URI folded after its scheme and before its base64 mark": (f"X-Logo: {scheme}:\n\timage/png;\n\tbase64,{encoded}\n".encode(), "docs/header.txt"),
        "a percent-encoded data URI of a name with a space and a slash": (
            f"<a href=\"{scheme}:text/plain,{urllib.parse.quote(SENTINEL.replace('-', ' ') + '/x', safe='')}\">notes</a>\n".encode(), "docs/link.html"),
        "a data URI with no media type, only the comma": (f"[a]({scheme}:,{urllib.parse.quote(SENTINEL)})\n".encode(), "docs/plain.md"),
        "a data URI in upper case with parameters and no media type": (f"{scheme.upper()}:;charset=utf-8,text\n".encode(), "docs/upper.md"),
    }
    for label, (blob, path) in payloads.items():
        with tempfile.TemporaryDirectory() as tmp:
            work, remote, _ = make_clone(Path(tmp))
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            (work / path).write_bytes(blob)
            git(work, "add", "-A")
            git(work, "commit", "-q", "-m", "docs(repo): add a file")
            code, out = push(work, "main")
            verdict(f"V8 red: {label} is refused as an encoded payload", code == 1 and "encoded payload" in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        blob = b"key = " + base64.b64encode(b"clean bytes " * 10) + b"\n"
        exempt(work, ("docs/key.txt", blob.rstrip(b"\n")), where="info")
        (work / "docs").mkdir()
        (work / "docs" / "key.txt").write_bytes(blob)
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add a key")
        code, out = push(work, "main")
        verdict("V8 red: an exemption of the line does not cover an encoded payload", code == 1 and "encoded payload" in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        text = ("Ordinary text: a digest " + "0123456789abcdef" * 4 + ", a path plugins/engrava/skills/memory/SKILL.md,\n"
                "a link https://example.invalid/a/b/c, the word metadata: and a YAML key data: value.\n"
                "Prose that names the scheme, data: followed by a space, is not a URI.\n")
        (work / "docs").mkdir()
        (work / "docs" / "ordinary.md").write_text(text)
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add ordinary text")
        code, out = push(work, "main")
        verdict("V8 green: ordinary text, a hex digest, a path, a link and a key named data pass", code == 0, out)


def case_list_encoding() -> None:
    """The list is UTF-8: after a UTF-8 byte order mark is dropped it must
    decode strictly and hold no NUL byte. A list in UTF-16 or UTF-32, with or
    without a byte order mark, would compile to patterns that match nothing, so
    it refuses and names the problem; a UTF-8 list matches."""
    line = f"{SENTINEL}\n"
    lists = {
        "UTF-16LE without a byte order mark": (line.encode("utf-16-le"), "NUL byte"),
        "UTF-16BE without a byte order mark": (line.encode("utf-16-be"), "NUL byte"),
        "UTF-16 with a byte order mark": (line.encode("utf-16"), "starts with a UTF-16"),
        "UTF-32 with a byte order mark": (line.encode("utf-32"), "starts with a UTF-32"),
        "a NUL byte inside an otherwise UTF-8 list": (f"# names\n{SENTINEL}\0\n".encode(), "NUL byte"),
        "bytes that are not valid UTF-8": (b"caf\xe9\n" + line.encode(), "not valid UTF-8"),
    }
    for label, (data, needle) in lists.items():
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "names.txt"
            path.write_bytes(data)
            result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "scan_private_names.py"), "text", "--list", str(path), "--label", "a line"],
                                    input=f"a line naming {SENTINEL}\n", capture_output=True, text=True)
            verdict(f"V8 red: a list saved as {label} refuses and names the problem", result.returncode == 2 and needle in result.stderr, result.stdout + result.stderr)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp), list_text=None, maintainer="true")
        listed = Path(tmp) / "names16.txt"
        listed.write_bytes(line.encode("utf-16-le"))
        git(work, "config", "privatenames.file", str(listed))
        new_commit(work, content=f"written for {SENTINEL}\n")
        code, out = push(work, "main")
        verdict("V8 red: a push with a UTF-16 list refuses instead of scanning with patterns that match nothing", code == 1 and "NUL byte" in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "names.txt"
        path.write_bytes(b"\xef\xbb\xbf" + line.encode())
        result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "scan_private_names.py"), "text", "--list", str(path), "--label", "a line"],
                                input=f"a line naming {SENTINEL}\n", capture_output=True, text=True)
        verdict("V8 green: a UTF-8 list with a byte order mark is read and matches", result.returncode == 1 and "matches pattern line(s) 1" in result.stderr, result.stderr)


def case_role_scope() -> None:
    """The role counts only when this clone records it: its own configuration
    file, or `-c`/GIT_CONFIG_* for one command. A value from the global file is
    not this clone's record, so the push is refused and the message says to
    record it in this clone."""
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp), list_text=None, maintainer=None)
        global_file = Path(tmp) / "global-gitconfig"
        global_file.write_text("[privatenames]\n\tmaintainer = false\n")
        new_commit(work)
        result = git(work, "push", "origin", "main", env={"GIT_CONFIG_GLOBAL": str(global_file)}, check=False)
        verdict("V8 red: a global privatenames.maintainer=false with no value in the clone refuses the push and says to record it in this clone",
                result.returncode == 1 and "has not recorded" in result.stderr and "in this clone" in result.stderr, result.stdout + result.stderr)
        result = git(work, "push", "origin", "main", env={"GIT_CONFIG_GLOBAL": str(global_file), "GIT_CONFIG_COUNT": "1",
                                                          "GIT_CONFIG_KEY_0": "privatenames.maintainer", "GIT_CONFIG_VALUE_0": "false"}, check=False)
        verdict("V8 red: false given for the command through GIT_CONFIG_*, with nothing in the clone, does not record a contributor: the push is refused as unrecorded",
                result.returncode == 1 and "has not recorded" in result.stderr, result.stdout + result.stderr)
        result = git(work, "push", "origin", "main", env={"GIT_CONFIG_GLOBAL": str(global_file), "GIT_CONFIG_COUNT": "1",
                                                          "GIT_CONFIG_KEY_0": "privatenames.maintainer", "GIT_CONFIG_VALUE_0": "true"}, check=False)
        verdict("V8 red: true given for the command records a maintainer, whose push without a list is refused",
                result.returncode == 1 and "is marked a maintainer clone" in result.stderr, result.stdout + result.stderr)
        git(work, "config", "privatenames.maintainer", "false")
        new_commit(work, content="y\n")
        result = git(work, "push", "origin", "main", env={"GIT_CONFIG_GLOBAL": str(global_file)}, check=False)
        verdict("V8 green: a value in the clone's own configuration counts", result.returncode == 0 and "contributor" in result.stderr, result.stdout + result.stderr)
        global_file.write_text("[privatenames]\n\tmaintainer = true\n")
        git(work, "config", "--unset", "privatenames.maintainer")
        out = subprocess.run([sys.executable, str(work / "scripts" / "scan_private_names.py"), "maintainer"], cwd=work, capture_output=True, text=True,
                             env={**os.environ, "GIT_CONFIG_GLOBAL": str(global_file)})
        verdict("V8 red: the scanner reads a global true as unset", out.stdout.strip() == "unset", out.stdout + out.stderr)

    # The list's path counts only from the clone's own configuration or one
    # command's: a global path with no local one is unset, so a maintainer's
    # clone refuses the push rather than scanning against a user-wide list.
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp), list_text=None, maintainer="true")
        global_list = Path(tmp) / "global-names.txt"
        global_list.write_text(f"{SENTINEL}\n")
        global_file = Path(tmp) / "global-gitconfig"
        global_file.write_text(f"[privatenames]\n\tfile = {global_list}\n")
        new_commit(work)
        result = git(work, "push", "origin", "main", env={"GIT_CONFIG_GLOBAL": str(global_file)}, check=False)
        verdict("V8 red: a global privatenames.file with no local one counts as unset, and a maintainer's clone refuses the push",
                result.returncode == 1 and "privatenames.file is not set" in result.stderr, result.stdout + result.stderr)
        result = git(work, "push", "origin", "main", env={"GIT_CONFIG_GLOBAL": str(global_file), "GIT_CONFIG_COUNT": "1",
                                                          "GIT_CONFIG_KEY_0": "privatenames.file", "GIT_CONFIG_VALUE_0": str(global_list)}, check=False)
        verdict("V8 green: the same path given for the command counts", result.returncode == 0, result.stdout + result.stderr)


def case_skip_instructions() -> None:
    """A commit message that would make GitHub skip workflows is refused by the
    pre-push scan, in any case and in each spelling, and so is a skip-checks
    trailer; an ordinary message mentioning CI passes."""
    spellings = ["[skip ci]", "[CI Skip]", "[no ci]", "[Skip Actions]", "[actions skip]"]
    for spelling in spellings + ["skip-checks trailer"]:
        with tempfile.TemporaryDirectory() as tmp:
            work, remote, _ = make_clone(Path(tmp))
            message = "docs(readme): edit\n\nskip-checks: true" if spelling == "skip-checks trailer" else f"docs(readme): edit {spelling}"
            new_commit(work, message=message)
            code, out = push(work, "main")
            verdict(f"V8 red: a commit message carrying {spelling} is refused by the push scan", code == 1 and "skip workflows" in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        new_commit(work, message="docs(readme): explain the skip rules of ci")
        code, out = push(work, "main")
        verdict("V8 green: a message that mentions CI without a skip instruction passes", code == 0, out)


def case_verbatim_list() -> None:
    """Text that holds an entry of the list verbatim is refused, whatever the
    entry matches: an entry written as a regular expression need not match its
    own text, so a copy of the list, or an entry pasted into a message, would
    otherwise pass. Every entry that is not a plain literal is looked for so, in
    a file with no exemption and in a commit message; a plain literal is left to
    the ordinary scan, so a file line exempted for it stays exempted."""
    listed = f"# synthetic names\n\\b{SENTINEL}\\b\n"
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, list_file = make_clone(Path(tmp), list_text=listed)
        entry = listed.splitlines()[1]
        verdict("(setup: the entry with word boundaries does not match the list's own text)",
                re.search(entry, listed, re.IGNORECASE) is None, listed)
        (work / "docs").mkdir()
        (work / "docs" / "copied-list.txt").write_bytes(list_file.read_bytes())
        exempt(work, ("docs/copied-list.txt", f"\\b{SENTINEL}\\b"), where="info")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add a file")
        code, out = push(work, "main")
        verdict("V8 red: a file holding the list's bytes verbatim is refused, even with its line exempted", code == 1 and "verbatim" in out, out)
        verdict("V8 red: ... and the finding does not print the entry", SENTINEL not in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, list_file = make_clone(Path(tmp), list_text=listed)
        (work / "docs").mkdir()
        (work / "docs" / "UPPER.txt").write_text(f"see \\B{SENTINEL.upper()}\\B here\n")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add a file")
        code, out = push(work, "main")
        verdict("V8 red: ... in any case", code == 1 and "verbatim" in out, out)

    # An anchored entry that matches its own source in isolation, but not the
    # whole list file, where the anchors fall elsewhere: a copy of that list,
    # staged byte for byte, is refused.
    anchored = f"# a synthetic comment\n\\A.{{0,20}}{SENTINEL}.{{0,9}}\\Z\n"
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, list_file = make_clone(Path(tmp), list_text=anchored)
        entry = anchored.splitlines()[1]
        verdict("(setup: the anchored entry matches its own source, and not the whole list file)",
                re.search(entry, entry, re.IGNORECASE) is not None and re.search(entry, anchored, re.IGNORECASE) is None, anchored)
        (work / "names-copy.txt").write_bytes(list_file.read_bytes())
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add a file")
        code, out = push(work, "main")
        verdict("V8 red: a byte-for-byte copy of a list whose anchored entry matches its own source is refused as verbatim",
                code == 1 and "verbatim" in out, out)

    # A plain literal stays with the ordinary scan: an exempted line holding it
    # stays exempted.
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, list_file = make_clone(Path(tmp))
        line = f"shared template line naming {SENTINEL}"
        (work / "docs").mkdir()
        (work / "docs" / "template.txt").write_text(line + "\n")
        exempt(work, ("docs/template.txt", line), where="info")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "docs(repo): add a shared template line")
        code, out = push(work, "main")
        verdict("V8 green: a file line exempted for a plain-literal entry stays exempted", code == 0, out)

    # The same check on text: the scanner's text command, which the pull-request
    # workflow runs on the title and the body, ...
    with tempfile.TemporaryDirectory() as tmp:
        list_file = Path(tmp) / "names.txt"
        list_file.write_text(listed)
        result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "scan_private_names.py"), "text", "--list", str(list_file),
                                 "--label", "the pull request body"], input=f"Review note: the entry \\b{SENTINEL}\\b matched.", capture_output=True, text=True)
        verdict("V8 red: the text scan (the workflow's title and body check) refuses a list entry pasted verbatim",
                result.returncode == 1 and "the pull request body matches" in result.stderr and SENTINEL not in result.stderr, result.stdout + result.stderr)
    # ... and a word-boundary entry pasted into a commit message.
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, list_file = make_clone(Path(tmp), list_text=listed)
        new_commit(work, message=f"docs(readme): edit\n\nThe list entry was \\b{SENTINEL}\\b here.")
        code, out = push(work, "main")
        verdict("V8 red: a list entry pasted verbatim into a commit message is refused at pre-push", code == 1 and "message" in out, out)
        verdict("V8 red: ... and the finding does not print the entry", SENTINEL not in out, out)


def case_origin_only() -> None:
    """Every local check reads origin through its fetch URL, so the hook takes a
    push to origin only, to exactly that URL: a push to a second remote, to an
    explicit URL, or through a pushurl that names another URL is refused."""
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        new_commit(work)
        git(work, "remote", "add", "mirror", str(remote))
        result = git(work, "push", "mirror", "main", check=False)
        verdict("V8 red: a push to a second remote is refused", result.returncode == 1 and "other than origin" in result.stderr, result.stderr)
        result = git(work, "push", str(remote), "main", check=False)
        verdict("V8 red: a push to an explicit URL is refused", result.returncode == 1 and "other than origin" in result.stderr, result.stderr)
        hook = installed(work) / "pre-push"
        other = subprocess.run(["bash", str(hook), "origin", str(Path(tmp) / "elsewhere.git")], cwd=work, input="", capture_output=True, text=True)
        verdict("V8 red: a push named origin whose URL is not origin's fetch URL is refused",
                other.returncode == 1 and "other than the one every local check reads" in other.stderr, other.stderr)
        # The reviewer's case: fetch URL A, push URL B. The checks would read A
        # while the push lands on B.
        other_remote = Path(tmp) / "push-here.git"
        git(Path(tmp), "init", "-q", "--bare", "-b", "main", str(other_remote))
        git(work, "config", "remote.origin.pushurl", str(other_remote))
        code, out = push(work, "main")
        verdict("V8 red: with a pushurl that differs from the fetch URL, the push is refused and says to remove the pushurl",
                code == 1 and "remote.origin.pushurl" in out, out)
        verdict("V8 red: ... and nothing reached the push URL", git(other_remote, "rev-parse", "--verify", "--quiet", "refs/heads/main", check=False).returncode != 0, "")
        git(work, "config", "remote.origin.pushurl", str(remote))
        code, out = push(work, "main")
        verdict("V8 green: a pushurl equal to the fetch URL is the same URL, and the push goes through", code == 0, out)
        git(work, "config", "--unset", "remote.origin.pushurl")
        new_commit(work, content="y\n")
        code, out = push(work, "main")
        verdict("V8 green: a push to origin with no pushurl goes through", code == 0, out)


def case_clone_path_with_pattern_characters() -> None:
    """A clone at a path holding '[1]' keeps the copy make install named, so the
    push is still scanned."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "clone[1]"
        root.mkdir()
        work, remote, _ = make_clone(root)
        verdict("(setup: core.hooksPath names a copy that exists, under a path holding '[1]')",
                "[1]" in str(installed(work)) and (installed(work) / "pre-push").is_file(), str(installed(work)))
        git(work, "checkout", "-q", "-b", "docs/leak")
        new_commit(work, content=f"names {SENTINEL}\n")
        code, out = push(work, "docs/leak")
        verdict("V8 red: in a clone at a path holding '[1]', the pre-push scan runs and refuses a private name",
                code == 1 and "private name" in out, out)


def case_installed_hooks() -> None:
    """`make install` puts the hooks, with the scripts they run, in the git
    directory. Checking out an older commit whose tracked hook only refuses
    release tags, or the empty root, which has no hook at all, changes nothing:
    the push is still scanned."""
    with tempfile.TemporaryDirectory() as tmp:
        work, remote, _ = make_clone(Path(tmp))
        verdict("(setup: core.hooksPath is the installed copy in the git directory)",
                installed(work).parent == (work / ".git" / "engrava-hooks.d").resolve() and installed(work).is_dir(), str(installed(work)))
        # An older commit whose tracked pre-push refuses release tags and nothing else.
        (work / ".githooks" / "pre-push").write_text(
            "#!/usr/bin/env bash\nwhile read -r l s r o; do case \"$r\" in refs/tags/*--v*) exit 1 ;; esac; done\nexit 0\n")
        for extra in (work / "scripts").iterdir():
            extra.unlink()
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "chore(repo): an older layout with a tag-only hook")
        git(work, "branch", "older")
        git(work, "reset", "-q", "--hard", "HEAD~1")
        git(work, "checkout", "-q", "-b", "docs/leak")
        new_commit(work, content=f"names {SENTINEL}\n")
        git(work, "checkout", "-q", "older")
        verdict("(setup: the primary working tree now holds the older tag-only hook and no scripts)",
                "refs/tags" in (work / ".githooks" / "pre-push").read_text() and not (work / "scripts").exists(), "")
        code, out = push(work, "docs/leak")
        verdict("V8 red: after checking out an older commit in the primary working tree, a branch push is still fully scanned",
                code == 1 and "private name" in out, out)
        empty_tree = subprocess.run(["git", "mktree"], cwd=work, input="", capture_output=True, text=True, check=True).stdout.strip()
        root = git(work, "commit-tree", empty_tree, "-m", "chore(repo): the empty root").stdout.strip()
        git(work, "checkout", "-q", "--detach", root)
        verdict("(setup: the primary working tree is the empty root, with no hook file)", not (work / ".githooks").exists(), "")
        code, out = push(work, "docs/leak")
        verdict("V8 red: after checking out the empty root, the hook is still there and the push is still scanned",
                code == 1 and "private name" in out, out)
        git(work, "checkout", "-q", "main")
        code, out = push(work, "main")
        verdict("V8 green: a clean push goes through", code == 0, out)


def main() -> int:
    case_release_tags()
    case_scan()
    case_exemptions()
    case_coverage()
    case_round4()
    case_raw_object()
    case_unreadable_files()
    case_byte_order_mark()
    case_encoded_payloads()
    case_list_encoding()
    case_role_scope()
    case_skip_instructions()
    case_verbatim_list()
    case_origin_only()
    case_installed_hooks()
    case_clone_path_with_pattern_characters()
    if FAILURES:
        print(f"✗ pre-push hook: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ pre-push hook: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
