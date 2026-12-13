#!/usr/bin/env python3
"""Prove `.githooks/commit-msg` hands every message to the commit-msg leak
guard installed in the shared git hooks directory, and refuses the commit when
that guard refuses it. The workspace's real guard reads a private list this
repository must not hold, so the guard here is a stub that refuses one
obviously made-up name; what is proven is the chain, not the real list.
commitlint is stubbed the same way, because the grammar check has its own
suite (`make breaking-change-marker`).

Run via `make commit-msg-chain` or directly:
`python3 scripts/tests/test_commit_msg_guard_chain.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent.parent / ".githooks" / "commit-msg"
SKIP_CHECK = Path(__file__).resolve().parent.parent / "workflow_skip.py"
SENTINEL = "zzsentinel-person"
FAILURES = 0

STUB_GUARD = f"""#!/usr/bin/env bash
if grep -qi -- '{SENTINEL}' "$1"; then echo "stub guard: a private name is in the message" >&2; exit 1; fi
exit 0
"""
STUB_COMMITLINT = "#!/usr/bin/env bash\nexit 0\n"


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise RuntimeError(result.stderr)
    return result


def executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        print(f"    {detail}")


def attempt(repo: Path, message: str) -> subprocess.CompletedProcess:
    (repo / "f.txt").write_text(message)
    git(repo, "add", "-A")
    return git(repo, "commit", "-q", "-m", message, check=False)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "T"), ("commit.gpgsign", "false")):
            git(repo, "config", key, value)
        # The layout `make install` makes: the hook and the scripts it runs in
        # the git directory, which core.hooksPath names.
        installed = repo / ".git" / "engrava-hooks"
        (installed / "scripts").mkdir(parents=True)
        shutil.copy(HOOK, installed / "commit-msg")
        executable(repo / "node_modules" / ".bin" / "commitlint", STUB_COMMITLINT)
        shutil.copy(SKIP_CHECK, installed / "scripts" / "workflow_skip.py")
        shutil.copy(SKIP_CHECK.parent / "scan_private_names.py", installed / "scripts" / "scan_private_names.py")
        git(repo, "config", "core.hooksPath", str(installed))

        result = attempt(repo, "docs(repo): a clean message")
        expect("with no leak guard installed, a clean message commits (the grammar check is stubbed)", result.returncode == 0, result.stderr)

        executable(repo / ".git" / "hooks" / "commit-msg", STUB_GUARD)
        result = attempt(repo, "docs(repo): another clean message")
        expect("V8 green: with the leak guard installed, a clean message commits", result.returncode == 0, result.stderr)
        result = attempt(repo, f"docs(repo): thanks to {SENTINEL}")
        expect("V8 red: the leak guard refusing a message refuses the commit", result.returncode != 0 and "private name" in result.stderr, result.stderr)
        before = git(repo, "rev-list", "--count", "HEAD").stdout.strip()
        expect("V8 red: no commit was made", before == "2", before)

        # an instruction that would make GitHub skip workflows, in each spelling
        # and in any case, and a skip-checks trailer, is refused by the hook
        for message in ("docs(repo): tidy [skip ci]", "docs(repo): tidy [CI SKIP]", "docs(repo): tidy [No Ci]",
                        "docs(repo): tidy [skip actions]", "docs(repo): tidy [Actions Skip]",
                        "docs(repo): tidy\n\nskip-checks: true", "docs(repo): tidy\n\nSkip-Checks:true"):
            result = attempt(repo, message)
            expect(f"workflow skip red: the commit-msg hook refuses {message.splitlines()[-1]!r}", result.returncode != 0 and "skip workflows" in result.stderr, result.stderr)
        after = git(repo, "rev-list", "--count", "HEAD").stdout.strip()
        expect("workflow skip red: none of them made a commit", after == before, after)
        (repo / "f.txt").write_text("a comment line\n")
        git(repo, "add", "-A")
        (repo / "msg.txt").write_text("docs(repo): a message with a comment\n\n# [skip ci] on a comment line\n")
        result = git(repo, "commit", "-q", "--cleanup=whitespace", "-F", str(repo / "msg.txt"), check=False)
        expect("workflow skip red: a skip instruction on a # line, which --cleanup=whitespace keeps in the commit, is refused",
               result.returncode != 0 and "skip workflows" in result.stderr
               and git(repo, "rev-list", "--count", "HEAD").stdout.strip() == after, result.stderr)
        (repo / "msg.txt").write_text("docs(repo): a message with a diff below\n\n# ------------------------ >8 ------------------------\n+ [skip ci]\n")
        result = git(repo, "commit", "-q", "--cleanup=whitespace", "-F", str(repo / "msg.txt"), check=False)
        expect("workflow skip red: ... and so is one below a scissors line, which the hook does not set aside either",
               result.returncode != 0 and "skip workflows" in result.stderr, result.stderr)
        result = attempt(repo, "docs(repo): explain how ci runs")
        expect("workflow skip green: a message that mentions ci without an instruction commits", result.returncode == 0, result.stderr)
        (installed / "scripts" / "workflow_skip.py").unlink()
        result = attempt(repo, "docs(repo): one more clean message")
        expect("red: an installed copy without the skip check refuses the commit and says to run make install",
               result.returncode != 0 and "make install" in result.stderr, result.stderr)
    if FAILURES:
        print(f"✗ commit-msg guard chain: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ commit-msg guard chain: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
