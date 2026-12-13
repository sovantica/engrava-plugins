#!/usr/bin/env python3
"""`make release-prepare`: compute a release's version, write it, write its
notes, and commit both as the staging branch's last commit.

Run on the staging branch `release/engrava-vX.Y.Z`, with a clean working tree,
once the work for the release has been squash-merged into it:

    python3 scripts/release_prepare.py [--unit plugins/engrava] [--main-ref refs/remotes/origin/main]

In order, it:

 0. requires this clone's main and release tags to be origin's (unless
    PLUGIN_RELEASE_TAGS_COMPLETE=1 on a GitHub Actions runner): a stale main or
    a missing tag refuses with "fetch first", and an origin that cannot be
    reached refuses;
 1. asks the classifier (`plugin_release_lib.classify_release`) for the
    version the branch's commits since `main` demand, against the unit's newest
    release tag. With no release tag yet the version is 0.1.0. When the
    installed surface has no net change there is nothing to release, and it
    stops without touching anything. A branch whose name gives another version
    than the computed one is refused before anything is written;
 2. writes that version into the unit's `plugin.json`, changing nothing else
    in the file;
 3. makes the section for it topmost in the unit's `CHANGELOG.md`. When the
    CHANGELOG has none, it is written from the commits that survive revert
    cancellation and touch the installed surface.
    A section that already carries that version, written by hand, is kept word
    for word (and moved to the top if it is not there), so the bundle's own
    0.1.0 notes survive and so does a second preparation before the first tag.
    To regenerate the notes, delete that section first;
 4. commits exactly those two files as `chore(release): X.Y.Z`. When the
    branch's last commit already is that commit, it is amended instead, so the
    branch never holds two of them. The version and the notes are then read in
    the release pull request like any other change.

It never pushes, tags or changes any branch but the one it is run on. The
commit goes through the repository's commit hooks like any other.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

from plugin_release_lib import (
    exit_on_git_error,
    one_line,
    PLUGIN_MANIFEST_REL,
    RELEASE_BRANCH_RE,
    GitError,
    _CHANGELOG_SECTION_RE,
    changelog_structure_findings,
    classify_release,
    is_release_commit,
    read_bytes_at,
    refuse_unless_remote_state,
    release_notes_section,
    repo_root_from,
    resolve_main_ref,
    run_git,
    strict_json_decode,
    unit_relative_path,
    with_release_section,
)

PREFIX = "release-prepare"
_VERSION_FIELD_RE = re.compile(r'("version"\s*:\s*)"[^"]*"')


def refuse(message: str) -> int:
    print(f"{PREFIX}: REFUSED -- {message}", file=sys.stderr)
    return 1


def write_version(manifest_text: str, version: str) -> str:
    """`manifest_text` with only its `version` value replaced. The file is
    decoded before and after, and only that one member may differ."""
    before = strict_json_decode(manifest_text.encode())
    if not isinstance(before, dict) or "version" not in before:
        raise ValueError("plugin.json has no 'version' member to write")
    after_text, count = _VERSION_FIELD_RE.subn(lambda m: f'{m.group(1)}"{version}"', manifest_text)
    if count != 1:
        raise ValueError("plugin.json does not carry exactly one textual 'version' member")
    after = strict_json_decode(after_text.encode())
    expected = dict(before, version=version)
    if after != expected:
        raise ValueError("writing the version changed more than the version")
    return after_text


def prepare(repo_root: Path, unit_dir: Path, main_ref: str | None) -> int:
    unit_rel = unit_relative_path(repo_root, unit_dir)
    branch = run_git(repo_root, "rev-parse", "--abbrev-ref", "HEAD")
    if not RELEASE_BRANCH_RE.match(branch):
        return refuse(
            f"the current branch is '{branch}'. Run this on the staging branch, release/engrava-vX.Y.Z."
        )
    if run_git(repo_root, "status", "--porcelain", "--untracked-files=all"):
        return refuse("the working tree is not clean. Commit or stash first; the release commit holds only the version and the notes.")

    main = resolve_main_ref(repo_root, main_ref)
    classification = classify_release(repo_root, unit_rel, "HEAD", main)
    if classification.problems:
        print(f"{PREFIX}: REFUSED -- the release cannot be classified:", file=sys.stderr)
        for problem in classification.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    stray = [c for c in classification.commits if is_release_commit(c)]
    if stray:
        return refuse(
            f"the release commit {stray[0].sha[:12]} is not the last commit of the branch. Drop it "
            "(git reset --hard HEAD~N to just before it) and add the new work first; the branch holds one."
        )
    if classification.outcome == "none":
        assert classification.baseline is not None
        print(
            f"{PREFIX}: nothing to release -- the installed surface of {unit_rel} has no net "
            f"change since {classification.baseline.tag}."
        )
        return 1

    version = str(classification.expected)
    planned = branch.rsplit("-v", 1)[1]
    if planned != version:
        return refuse(
            f"the branch name says {planned}, but the commits compute {version}. Name the staging branch for the "
            f"version it releases (git branch -m release/engrava-v{version}) and run this again."
        )
    content_head = classification.content_head
    head = run_git(repo_root, "rev-parse", "HEAD")
    amending = head != content_head

    manifest_rel = f"{unit_rel}/{PLUGIN_MANIFEST_REL}"
    changelog_rel = f"{unit_rel}/CHANGELOG.md"
    manifest_bytes = read_bytes_at(repo_root, content_head, manifest_rel)
    if manifest_bytes is None:
        return refuse(f"{manifest_rel} does not exist at {content_head}.")
    # The notes start from the CHANGELOG as the work left it. When the last
    # commit is already this release's own, its CHANGELOG is the start, so a
    # section edited by hand in it is kept; a release commit for another
    # version is dropped, and its section with it.
    notes_base = head if amending and f"chore(release): {version}" == run_git(repo_root, "log", "-1", "--format=%s", head) else content_head
    changelog_bytes = read_bytes_at(repo_root, notes_base, changelog_rel)

    try:
        new_manifest = write_version(manifest_bytes.decode("utf-8"), version)
    except (ValueError, UnicodeDecodeError) as exc:
        return refuse(str(exc))
    section = release_notes_section(version, list(classification.survivors))
    base_text = changelog_bytes.decode("utf-8", "surrogateescape") if changelog_bytes is not None else None
    if base_text is not None and [m.group(1) for m in _CHANGELOG_SECTION_RE.finditer(base_text)].count(version) > 1:
        return refuse(f"the CHANGELOG has more than one section for {version}; keep one (delete the others).")
    new_changelog = with_release_section(base_text, version, section)
    structure = changelog_structure_findings(base_text, new_changelog, version, strict_junctions=new_changelog != base_text)
    if structure:
        return refuse("the CHANGELOG would not keep its structure:\n  - " + "\n  - ".join(structure))

    def undo() -> list[str]:
        """Leave the tree as it was found, so the retry's clean-tree prerequisite
        holds: unstage both paths, restore the ones HEAD has, and remove one this
        run created (a CHANGELOG the unit did not have). A restore that fails is
        never ignored: each one is returned."""
        trouble = []
        reset = subprocess.run(["git", "reset", "-q", "HEAD", "--", manifest_rel, changelog_rel], cwd=repo_root, capture_output=True, text=True, check=False)
        if reset.returncode != 0:
            trouble.append(f"unstaging {manifest_rel} and {changelog_rel}: {reset.stderr.strip() or f'git reset exited {reset.returncode}'}")
        for rel in (manifest_rel, changelog_rel):
            # `ls-tree` tells a path HEAD lacks (no output) from a read that failed
            # (an error): only the first may be removed, never a file git could not read.
            listed = subprocess.run(["git", "ls-tree", "-z", "HEAD", "--", rel], cwd=repo_root, capture_output=True, text=True, check=False)
            if listed.returncode != 0:
                trouble.append(f"{rel}: whether HEAD holds it could not be read, so it was left as it is: {listed.stderr.strip() or f'git ls-tree exited {listed.returncode}'}")
            elif listed.stdout:
                restored = subprocess.run(["git", "checkout", "-q", "HEAD", "--", rel], cwd=repo_root, capture_output=True, text=True, check=False)
                if restored.returncode != 0:
                    trouble.append(f"{rel}: {restored.stderr.strip() or f'git checkout exited {restored.returncode}'}")
            else:
                try:
                    (repo_root / rel).unlink(missing_ok=True)
                except OSError as exc:
                    trouble.append(f"{rel}: {exc}")
        return trouble

    def refuse_and_undo(what: str) -> int:
        trouble = undo()
        if trouble:
            return refuse(f"{what}\nAND the edits could not all be undone:\n  " + "\n  ".join(trouble))
        return refuse(what)

    # The recovery covers every step from the first write on: a write or a
    # `git add` that fails is undone as a refused commit is.
    try:
        (repo_root / manifest_rel).write_bytes(new_manifest.encode("utf-8", "surrogateescape"))
        (repo_root / changelog_rel).write_bytes(new_changelog.encode("utf-8", "surrogateescape"))
        run_git(repo_root, "add", "--", manifest_rel, changelog_rel)
        nothing_staged = not run_git(repo_root, "diff", "--cached", "--name-only")
    except (OSError, GitError) as exc:
        return refuse_and_undo(f"writing and staging the release edits failed: {one_line(exc)}")

    if nothing_staged and amending:
        print(f"{PREFIX}: {version} is already prepared; the last commit is unchanged.")
        return 0

    message = f"chore(release): {version}"
    # A tree that already holds the version and a hand-written section still
    # gets its release commit: the branch's last commit is what the check reads.
    commit = ["git", "commit", "-q", "-m", message] + (["--amend"] if amending else []) + (["--allow-empty"] if nothing_staged else [])
    try:
        result = subprocess.run(commit, cwd=repo_root, capture_output=True, text=True, check=False)
    except OSError as exc:
        return refuse_and_undo(f"git commit could not be started: {one_line(exc)}")
    if result.returncode != 0:
        return refuse_and_undo(f"git commit failed (a commit hook refused it?):\n{result.stdout}{result.stderr}")

    print(
        f"{PREFIX}: {'amended' if amending else 'committed'} '{message}' "
        f"({classification.outcome}, {classification.level.name if classification.baseline else 'first release'}); "
        f"{len(classification.survivors)} commit(s) in the notes, {len(classification.pairs)} cancelled pair(s) left out."
    )
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--unit", type=Path, default=Path("plugins/engrava"))
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--main-ref", default=None, help="Default: refs/remotes/origin/main, else refs/heads/main.")
    args = parser.parse_args(argv[1:])
    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from(Path.cwd())
    stale = refuse_unless_remote_state(repo_root, PREFIX)
    if stale is not None:
        return stale
    try:
        return prepare(repo_root, args.unit, args.main_ref)
    except GitError as exc:
        return refuse(one_line(exc))


if __name__ == "__main__":
    sys.exit(exit_on_git_error(main, sys.argv))
