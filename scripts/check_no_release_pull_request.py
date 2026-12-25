#!/usr/bin/env python3
"""The no-release check: every condition a pull request into `main` that is
not a release pull request must meet, evaluated on its head, the checked-out
HEAD.

Some changes touch nothing users install, a CI change or a documentation
change at the repository root for example, and need no release. They skip the
staging branch and reach `main` through their own pull request. Each finding is
reported, and any one fails the check:

 1. the head branch is `<type>/<kebab-description>`;
 2. the head is up to date with main;
 3. the branch holds no merge commit;
 4. every commit is of a no-release type: ci, docs, chore, test, build,
    refactor or style;
 5. the classifier finds no net change on the installed surface since the
    newest release tag, and a release tag exists at all;
 6. neither the manifest nor the CHANGELOG of the unit differs from main's;
 7. the lane is open. It opens by the repository variable
    ENGRAVA_PLUGINS_NO_RELEASE_LANE_OPEN being `true`, passed as
    `--lane-state open`; unset means closed (the default), and every no-release
    pull request is refused.
    A local run passes `--lane-state from-gh`, which reads the variable through
    `gh`: unset is closed, as on the server, and a missing `gh` or any other
    failure to read it refuses the pull request with a message. Nothing lets
    this condition pass without the variable reading `true`;
 7b. the head repository is the base repository: a pull request from a fork
    never merges, whatever it changes;
 7c. no commit subject starts with `Merge`, and the marketplace manifest is
    unchanged (any change to it is a change to what users install);
 8. repository hygiene, the README-range guard and the marketplace no-version
    check pass;
 9. no commit message, and neither the title nor the body given with
    `--pr-title` and `--pr-body`, carries an instruction that makes GitHub skip
    workflows (`workflow_skip.py`).

Run locally (anywhere but CI, where PLUGIN_RELEASE_TAGS_COMPLETE=1 holds on a
GitHub Actions runner only), it first requires this clone's main and release
tags to be origin's, and refuses with "fetch first" when they are not.

Commit grammar and the private-name scan are separate required checks.

    python3 scripts/check_no_release_pull_request.py [--unit plugins/engrava]
        [--main-ref refs/remotes/origin/main] [--head-branch NAME] [--lane-state open|closed|from-gh]
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from plugin_release_lib import (
    exit_on_git_error,
    MARKETPLACE_REL,
    NO_RELEASE_TYPES,
    _entry_of,
    attribute_differences,
    is_release_commit,
    PLUGIN_MANIFEST_REL,
    classify_release,
    refuse_unless_remote_state,
    repo_root_from,
    resolve_main_ref,
    unit_relative_path,
)
from pr_check_common import (
    WORK_BRANCH_RE_TEXT,
    Findings,
    current_branch,
    is_up_to_date,
    merge_commits,
    range_commits,
    tree_guards,
    workflow_skip_findings,
)

PREFIX = "no-release check"
LANE_VARIABLE = "ENGRAVA_PLUGINS_NO_RELEASE_LANE_OPEN"
_NOT_FOUND_RE = re.compile(rf"\bvariable {LANE_VARIABLE} was not found\b")


_GITHUB_REMOTE_RE = re.compile(
    r"^(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)


def origin_repository(repo_root: Path) -> tuple[str | None, str | None]:
    """`(owner/name, None)` from the `origin` remote's URL, or `(None, why)`."""
    result = subprocess.run(
        ["git", "remote", "get-url", "origin"], cwd=repo_root, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        return None, "this clone has no origin remote, so the repository whose variable decides the lane is not known"
    match = _GITHUB_REMOTE_RE.match(result.stdout.strip())
    if match is None:
        return None, "the origin remote is not a GitHub repository URL, so the repository whose variable decides the lane is not known"
    return f"{match.group(1)}/{match.group(2)}", None


def lane_state_from_gh(repo_root: Path) -> tuple[str | None, str | None]:
    """`("open" | "closed", None)` read through `gh`, or `(None, why)`.

    Decided exactly as the workflow decides it: the value, with only the one
    trailing newline the CLI adds taken off, must be the string `true`; any
    other value is closed (`true ` with a space, and `true` with a carriage
    return, included: the output is read as bytes, so no line ending is
    translated), and so is an unset
    variable, as on the server (`gh` says the variable was not found). The
    repository is named with `--repo`, from the `origin` remote, so a `GH_REPO`
    in the environment cannot select another one. A missing `gh`, an origin that
    names no GitHub repository, or any other failure is no answer: the caller
    refuses."""
    repository, problem = origin_repository(repo_root)
    if repository is None:
        return None, problem
    gh = shutil.which("gh")
    if gh is None:
        return None, f"gh is not on PATH, so {LANE_VARIABLE} cannot be read; install and log in to gh, or ask a maintainer"
    env = {name: value for name, value in os.environ.items() if name != "GH_REPO"}
    result = subprocess.run(
        [gh, "variable", "get", LANE_VARIABLE, "--repo", repository],
        cwd=repo_root, capture_output=True, stdin=subprocess.DEVNULL,
        env={**env, "GH_PROMPT_DISABLED": "1"}, check=False,
    )
    stderr = result.stderr.decode("utf-8", "replace")
    if result.returncode == 0:
        value = result.stdout.removesuffix(b"\n")
        return ("open" if value == b"true" else "closed"), None
    if _NOT_FOUND_RE.search(stderr):
        return "closed", None
    detail = stderr.strip() or f"gh exited {result.returncode}"
    return None, f"gh could not read {LANE_VARIABLE}, so the lane state is not known: {detail}"


def check(
    repo_root: Path,
    unit_dir: Path,
    main_ref: str,
    head_branch: str | None,
    lane_state: str | None,
    head_repo: str | None = None,
    base_repo: str | None = None,
    pr_title: str | None = None,
    pr_body: str | None = None,
) -> int:
    unit_rel = unit_relative_path(repo_root, unit_dir)
    findings = Findings(PREFIX)
    workflow_skip_findings(findings, repo_root, main_ref, pr_title, pr_body)
    branch = head_branch or current_branch(repo_root)
    if head_repo is not None and head_repo != base_repo:
        findings.add(
            f"the head repository is {head_repo!r}, not the base repository {base_repo!r}: a pull request "
            "from a fork never merges, whatever it changes"
        )

    if not re.match(WORK_BRANCH_RE_TEXT, branch):
        findings.add(f"the head branch '{branch}' is not <type>/<kebab-description>")
    if not is_up_to_date(repo_root, main_ref):
        findings.add(f"the head is not up to date with {main_ref}: {main_ref} is not an ancestor of it")
    merges = merge_commits(repo_root, main_ref)
    if merges:
        findings.add(f"the branch holds a merge commit ({merges[0][:12]})")

    commits = range_commits(repo_root, main_ref)
    if not commits:
        findings.add(f"the branch has no commit that {main_ref} lacks")
    for commit in commits:
        if commit.header.lower().startswith("merge"):
            findings.add(f"'{commit.header}' is a merge subject; every commit is written as a Conventional Commit")
            continue
        if is_release_commit(commit):
            findings.add(f"'{commit.header}' is a release commit; a no-release change carries none")
            continue
        if commit.commit_type not in NO_RELEASE_TYPES:
            findings.add(
                f"'{commit.header}' is not of a no-release type ({', '.join(NO_RELEASE_TYPES)}); "
                "a change like that goes through a staging branch"
            )

    classification = classify_release(repo_root, unit_rel, "HEAD", main_ref)
    for problem in classification.problems:
        findings.add(f"the classifier could not run: {problem}")
    if not classification.problems:
        if classification.outcome == "first-release":
            findings.add("no release tag exists yet, so the no-release lane has nothing to stand on")
        elif classification.outcome != "none":
            findings.add("the change touches the installed surface since the last release tag, so it is a release")

    for rel in (f"{unit_rel}/{PLUGIN_MANIFEST_REL}", f"{unit_rel}/CHANGELOG.md", MARKETPLACE_REL):
        if _entry_of(repo_root, "HEAD", rel) != _entry_of(repo_root, main_ref, rel):
            findings.add(f"{rel} differs from {main_ref}'s (content or file mode); a no-release change leaves it alone")
    changed = attribute_differences(repo_root, main_ref, "HEAD", unit_rel)
    if changed:
        findings.add(
            f"the attributes git applies to {', '.join(changed)} differ from {main_ref}'s, which changes how "
            "installed files are checked out (line endings, encoding, archive content), so it changes what users "
            "install; a no-release change leaves them alone"
        )

    lane_problem = None
    if lane_state == "from-gh":
        lane_state, lane_problem = lane_state_from_gh(repo_root)
    if lane_problem is not None:
        findings.add(lane_problem)
    elif lane_state != "open":
        findings.add(f"the no-release lane is closed ({LANE_VARIABLE} is not 'true'); {main_ref} takes release pull requests only")

    tree_guards(findings, repo_root, unit_rel)
    return findings.report(f"{branch} is a valid no-release pull request into {main_ref} ({len(commits)} commit(s)).")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--unit", type=Path, default=Path("plugins/engrava"))
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--main-ref", default=None, help="Default: refs/remotes/origin/main, else refs/heads/main.")
    parser.add_argument("--head-branch", default=None)
    parser.add_argument(
        "--lane-state",
        choices=("open", "closed", "from-gh"),
        default="closed",
        help=f"The repository variable {LANE_VARIABLE}: 'true' is open, anything else or unset is closed (the default); "
        "from-gh reads it through gh, and a gh that cannot answer refuses.",
    )
    parser.add_argument("--head-repo", default=None, help="The pull request's head repository (owner/name).")
    parser.add_argument("--base-repo", default=None, help="The pull request's base repository (owner/name).")
    parser.add_argument("--pr-title", default=None, help="The pull request's title, checked for workflow-skip instructions.")
    parser.add_argument("--pr-body", default=None, help="The pull request's body, checked for workflow-skip instructions.")
    args = parser.parse_args(argv[1:])
    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from(Path.cwd())
    stale = refuse_unless_remote_state(repo_root, PREFIX)
    if stale is not None:
        return stale
    return check(repo_root, args.unit, resolve_main_ref(repo_root, args.main_ref), args.head_branch, args.lane_state,
                 args.head_repo, args.base_repo, args.pr_title, args.pr_body)


if __name__ == "__main__":
    sys.exit(exit_on_git_error(main, sys.argv))
