#!/usr/bin/env python3
"""The release check: every condition a release pull request into `main` must
meet, evaluated on its head, which is the checked-out HEAD.

A release pull request comes from a staging branch `release/engrava-vX.Y.Z`,
whose commits are squash commits of finished work, with one last commit,
`chore(release): X.Y.Z`, that `release_prepare.py` wrote. The check reports
every finding, not the first, and exits non-zero on any:

 1. the head branch is `release/engrava-v<X.Y.Z>`;
 2. the head is up to date with main (main is an ancestor of it), so the tree
    the checks passed is the tree that lands;
 3. the branch holds no merge commit;
 4. the last commit is `chore(release): X.Y.Z`, and no commit before it is one;
 5. the version the manifest declares is the one the classifier computes over
    the branch's commits, and equals the last commit's X.Y.Z. Before any
    release tag exists it is the first-release form: the manifest declares
    0.1.0 and the CHANGELOG has exactly one version section, 0.1.0. When the
    classifier finds nothing to release, that is a finding;
 6. the manifest differs from main's only in its `version` member (not
    checkable for a first release, where main has no manifest), and its file
    mode is main's (a plain file's when main has none);
 7. the CHANGELOG's new section is the topmost, is the only new one, and every
    earlier section is unchanged;
 8. every `revert:` commit has the one revert form;
 9. the guards that read the tree and the history pass: repository hygiene,
    the README-range guard, the marketplace no-version check, the
    release-version guard, the bump-state guard and the host validator
    (`claude plugin validate --strict` on the marketplace root and the unit);
10. the branch's version suffix is the version the commits compute, and the
    manifest declares it exactly (no whitespace around it);
11. no commit message, and neither the title nor the body given with
    `--pr-title` and `--pr-body`, carries an instruction that makes GitHub skip
    workflows (`workflow_skip.py`).

Run locally (anywhere but CI, where PLUGIN_RELEASE_TAGS_COMPLETE=1 holds on a
GitHub Actions runner only), it first requires this clone's main and release
tags to be origin's, and refuses with "fetch first" when they are not.

Commit grammar, the branch-name shape and the private-name scan are separate
required checks (their own workflows), and `make check` runs all of them
locally before anything is pushed.

    python3 scripts/check_release_pull_request.py [--unit plugins/engrava]
        [--main-ref refs/remotes/origin/main] [--head-branch NAME]
        [--host-validator require|auto|skip]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from plugin_release_lib import (
    exit_on_git_error,
    one_line,
    FIRST_RELEASE_VERSION,
    PLUGIN_MANIFEST_REL,
    RELEASE_BRANCH_RE,
    GitError,
    RELEASE_COMMIT_RE,
    classify_release,
    file_mode_at,
    identity_findings,
    is_release_commit,
    prepare_commit_findings,
    read_bytes_at,
    read_json_at,
    refuse_unless_remote_state,
    repo_root_from,
    Semver,
    resolve_main_ref,
    revert_form_findings,
    changelog_findings,
    split_changelog,
    unit_relative_path,
)
from pr_check_common import (
    Findings,
    current_branch,
    is_up_to_date,
    merge_commits,
    range_commits,
    run_guard,
    tree_guards,
    workflow_skip_findings,
)

PREFIX = "release check"


def check(
    repo_root: Path,
    unit_dir: Path,
    main_ref: str,
    head_branch: str | None,
    host_mode: str,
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
            f"the head repository is {head_repo!r}, not the base repository {base_repo!r}: a release "
            "comes from a staging branch of this repository, never from a fork"
        )

    if not RELEASE_BRANCH_RE.match(branch):
        findings.add(f"the head branch '{branch}' is not release/engrava-vX.Y.Z")
    if not is_up_to_date(repo_root, main_ref):
        findings.add(f"the head is not up to date with {main_ref}: {main_ref} is not an ancestor of it. Move the branch with `git rebase --onto`, never by merging main into it")
    for commit in range_commits(repo_root, main_ref):
        if commit.header.lower().startswith("merge"):
            findings.add(f"'{commit.header}' is a merge subject; every commit is written as a Conventional Commit")
    for finding in identity_findings(repo_root, "HEAD", unit_rel):
        findings.add(f"identity: {finding}")
    merges = merge_commits(repo_root, main_ref)
    if merges:
        findings.add(f"the branch holds a merge commit ({merges[0][:12]}); it takes squash commits only")

    commits = range_commits(repo_root, main_ref)
    if not commits:
        findings.add(f"the branch has no commit that {main_ref} lacks")
        return findings.report("")

    last = commits[-1]
    release_match = RELEASE_COMMIT_RE.match(last.header)
    if release_match is None:
        findings.add(f"the last commit is '{last.header}', not chore(release): X.Y.Z. Run `make release-prepare`")
    else:
        # Saying chore(release) is not enough: the commit must change nothing but
        # the manifest's version and the CHANGELOG (or nothing at all).
        for finding in prepare_commit_findings(repo_root, last.sha, unit_rel):
            findings.add(f"the last commit is not the one release-prepare makes: {finding}")
    stray = [c for c in commits[:-1] if is_release_commit(c)]
    if stray:
        findings.add(f"{stray[0].sha[:12]} is a chore(release) commit that is not the last commit")

    manifest_rel = f"{unit_rel}/{PLUGIN_MANIFEST_REL}"
    changelog_rel = f"{unit_rel}/CHANGELOG.md"
    manifest = read_json_at(repo_root, "HEAD", manifest_rel)
    declared = manifest.get("version") if isinstance(manifest, dict) else None
    if not isinstance(declared, str):
        findings.add(f"{manifest_rel} declares no readable version")
        declared = None
    else:
        try:
            Semver.parse(declared)
        except ValueError:
            findings.add(f"{manifest_rel} declares the version {declared!r}, which is not exactly X.Y.Z")

    classification = classify_release(repo_root, unit_rel, "HEAD", main_ref)
    for problem in classification.problems:
        findings.add(f"the release cannot be classified: {problem}")
    if not classification.problems:
        if classification.outcome == "none":
            findings.add("there is nothing to release: the installed surface has no net change since the last release tag")
        elif declared is not None and str(classification.expected) != declared:
            findings.add(
                f"the manifest declares {declared}, but the commits of the branch compute "
                f"{classification.expected}"
            )
        if release_match is not None and declared is not None and release_match.group(1) != declared:
            findings.add(f"the last commit says {release_match.group(1)} but the manifest declares {declared}")
        branch_match = RELEASE_BRANCH_RE.match(branch)
        if branch_match is not None and classification.expected is not None and branch.rsplit("-v", 1)[1] != str(classification.expected):
            findings.add(
                f"the branch name says {branch.rsplit('-v', 1)[1]}, but the commits compute {classification.expected}; "
                f"the staging branch is named for the version it releases (release/engrava-v{classification.expected})"
            )

    # 6. the manifest differs from main's only in its version
    main_manifest = read_json_at(repo_root, main_ref, manifest_rel)
    if isinstance(main_manifest, dict) and isinstance(manifest, dict):
        changed = sorted(
            key for key in (set(main_manifest) | set(manifest)) - {"version"} if main_manifest.get(key) != manifest.get(key)
        )
        if changed:
            findings.add(f"the manifest differs from {main_ref}'s in more than its version: {', '.join(changed)}")
    # ... and in nothing outside its JSON either: its file mode is main's, or a
    # plain file's where main holds no manifest yet.
    head_mode = file_mode_at(repo_root, "HEAD", manifest_rel)
    main_mode = file_mode_at(repo_root, main_ref, manifest_rel) or "100644"
    if head_mode is not None and head_mode != main_mode:
        findings.add(f"the manifest's file mode is {head_mode}, not {main_mode} as on {main_ref}; a release changes only its version")

    # 7. the CHANGELOG
    try:
        head_bytes = read_bytes_at(repo_root, "HEAD", changelog_rel)
        main_bytes = read_bytes_at(repo_root, main_ref, changelog_rel)
    except GitError as exc:
        findings.add(f"{changelog_rel} cannot be read: {one_line(exc)}")
    else:
        if head_bytes is None:
            findings.add(f"{changelog_rel} does not exist")
        else:
            head_pre, head_sections = split_changelog(head_bytes.decode("utf-8", "surrogateescape"))
            if classification.outcome == "first-release":
                versions = [heading for heading, _ in head_sections]
                if versions != [str(FIRST_RELEASE_VERSION)]:
                    findings.add(
                        f"the first release's CHANGELOG must hold exactly one version section, "
                        f"{FIRST_RELEASE_VERSION}; it holds {versions or 'none'}"
                    )
                if declared is not None and declared != str(FIRST_RELEASE_VERSION):
                    findings.add(f"the first release must declare {FIRST_RELEASE_VERSION}, not {declared}")
            else:
                if main_bytes is None:
                    head_versions = [heading for heading, _ in head_sections]
                    if head_versions != [declared]:
                        findings.add(f"the CHANGELOG must hold exactly one version section, [{declared}]; it holds {head_versions or 'none'}")
                else:
                    for finding in changelog_findings(main_bytes.decode("utf-8", "surrogateescape"), head_bytes.decode("utf-8", "surrogateescape"), declared or ""):
                        findings.add(finding)

    # 8. the revert form
    for commit in commits:
        try:
            revert_findings = revert_form_findings(repo_root, commit)
        except GitError as exc:
            revert_findings = [f"{commit.sha[:12]} cannot be checked: {exc}"]
        for finding in revert_findings:
            findings.add(f"revert form: {finding}")

    # 9. the guards
    tree_guards(findings, repo_root, unit_rel, host_mode)
    run_guard(findings, "the release-version guard", repo_root, "check_release_version.py", "verify", unit_rel, "--main-ref", main_ref)
    run_guard(findings, "the bump-state guard", repo_root, "check_bump_state.py", "verify", unit_rel, "--main-ref", main_ref)

    version = declared or "?"
    return findings.report(f"{branch} is a valid release pull request for {version} into {main_ref} ({len(commits)} commit(s)).")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--unit", type=Path, default=Path("plugins/engrava"))
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--main-ref", default=None, help="Default: refs/remotes/origin/main, else refs/heads/main.")
    parser.add_argument("--head-branch", default=None, help="Default: the current branch. CI passes the pull request's head branch.")
    parser.add_argument("--host-validator", choices=("require", "auto", "skip"), default="auto")
    parser.add_argument("--head-repo", default=None, help="The pull request's head repository (owner/name). With --base-repo, they must be equal.")
    parser.add_argument("--base-repo", default=None, help="The pull request's base repository (owner/name).")
    parser.add_argument("--pr-title", default=None, help="The pull request's title, checked for workflow-skip instructions.")
    parser.add_argument("--pr-body", default=None, help="The pull request's body, checked for workflow-skip instructions.")
    args = parser.parse_args(argv[1:])
    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from(Path.cwd())
    stale = refuse_unless_remote_state(repo_root, PREFIX)
    if stale is not None:
        return stale
    return check(repo_root, args.unit, resolve_main_ref(repo_root, args.main_ref), args.head_branch, args.host_validator,
                 args.head_repo, args.base_repo, args.pr_title, args.pr_body)


if __name__ == "__main__":
    sys.exit(exit_on_git_error(main, sys.argv))
