"""What the two pull-request checks share: reading the branch under test,
running the repository's own guards as separate processes, and reporting every
finding rather than the first.

`check_release_pull_request.py` and `check_no_release_pull_request.py` import
this. It is not a command.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from plugin_release_lib import (
    CommitInfo,
    claude_cli_available,
    commits_in_range,
    host_validator_findings,
    marketplace_manifest_findings,
    mcp_dependency_shape_findings,
    run_git,
)

SCRIPTS = Path(__file__).resolve().parent

import workflow_skip  # noqa: E402  (beside this file)

WORK_BRANCH_RE_TEXT = r"^(feature|fix|chore|docs|style|refactor|perf|test|build|ci|revert|content)/[a-z0-9-]+$"


class Findings:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        self.items: list[str] = []
        self.notes: list[str] = []

    def add(self, message: str) -> None:
        self.items.append(message)

    def note(self, message: str) -> None:
        self.notes.append(message)

    def report(self, ok_message: str) -> int:
        for note in self.notes:
            print(f"{self.prefix}: note -- {note}")
        if self.items:
            print(f"{self.prefix}: REFUSED -- {len(self.items)} finding(s):", file=sys.stderr)
            for item in self.items:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print(f"{self.prefix}: OK -- {ok_message}")
        return 0


def current_branch(repo_root: Path) -> str:
    return run_git(repo_root, "rev-parse", "--abbrev-ref", "HEAD")


def is_up_to_date(repo_root: Path, main_ref: str) -> bool:
    """`main_ref` is an ancestor of HEAD: the head sits on top of main, so the
    tree the checks passed is the tree that lands."""
    return (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", main_ref, "HEAD"],
            cwd=repo_root,
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def merge_commits(repo_root: Path, main_ref: str) -> list[str]:
    return run_git(repo_root, "rev-list", "--merges", f"{main_ref}..HEAD").split()


def range_commits(repo_root: Path, main_ref: str) -> list[CommitInfo]:
    """The commits on HEAD that main_ref lacks. A range git cannot read raises
    `GitError`; it is never an empty range."""
    return commits_in_range(repo_root, f"{main_ref}..HEAD")


def run_script(repo_root: Path, script: str, *args: str) -> tuple[int, str]:
    """One of this repository's own scripts, as its own process, from the
    repository under test."""
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, (result.stdout + result.stderr).strip()


def run_guard(findings: Findings, label: str, repo_root: Path, script: str, *args: str) -> None:
    code, output = run_script(repo_root, script, *args)
    if code != 0:
        indented = "\n".join(f"      {line}" for line in output.splitlines())
        findings.add(f"{label} refused:\n{indented}")


def host_validator(findings: Findings, repo_root: Path, unit_rel: str, mode: str) -> None:
    """`claude plugin validate --strict` on the marketplace root and the unit,
    at HEAD. `mode` is `require` (a missing CLI is a finding), `auto` (a
    missing CLI is noted) or `skip`."""
    if mode == "skip":
        findings.note("the host validator was skipped by request")
        return
    if not claude_cli_available():
        if mode == "require":
            findings.add("the 'claude' CLI is not on PATH, so `claude plugin validate --strict` could not run")
        else:
            findings.note("the 'claude' CLI is not on PATH; `claude plugin validate --strict` was not run")
        return
    for finding in host_validator_findings(repo_root, "HEAD", unit_rel):
        findings.add(finding)


def tree_guards(findings: Findings, repo_root: Path, unit_rel: str, host_mode: str = "skip") -> None:
    """The ONE list of guards that read the tree at HEAD and need no commit
    history. The release check, the no-release check and the release workflow's
    pre-tag step (`check_release_tree.py`) all run it, so none can run fewer
    than another: repository hygiene, the marketplace no-version check, the
    README-range guard, the marketplace manifest's own findings (readable,
    one entry for the unit), the `.mcp.json` dependency-shape check, and the
    host validator."""
    run_guard(findings, "repository hygiene", repo_root, "check_repo_hygiene.py")
    run_guard(findings, "the marketplace no-version check", repo_root, "check_marketplace_no_version.py")
    run_guard(findings, "the README-range guard", repo_root, "check_readme_range_consistency.py", "verify", unit_rel, "--ref", "HEAD")
    for finding in marketplace_manifest_findings(repo_root, "HEAD", unit_rel):
        findings.add(f"the marketplace manifest: {finding}")
    for finding in mcp_dependency_shape_findings(repo_root, "HEAD", unit_rel):
        findings.add(f"the MCP dependency shape: {finding}")
    host_validator(findings, repo_root, unit_rel, host_mode)


def workflow_skip_findings(findings: Findings, repo_root: Path, main_ref: str, title: str | None, body: str | None) -> None:
    """A finding for the title, the body and each commit message of the branch
    that would make GitHub skip workflows: the squash commit on main is
    composed from them, and must not silence the release workflow."""
    for label, text in (("the pull request's title", title), ("the pull request's body", body)):
        if text is not None:
            problem = workflow_skip.finding(label, text)
            if problem:
                findings.add(problem)
    for sha in run_git(repo_root, "rev-list", "--reverse", f"{main_ref}..HEAD").split():
        message = run_git(repo_root, "log", "-1", "--format=%B", sha)
        problem = workflow_skip.finding(f"the message of {sha[:12]}", message)
        if problem:
            findings.add(problem)
