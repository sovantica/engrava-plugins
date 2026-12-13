#!/usr/bin/env python3
"""The tag audit: for every release tag (or the ones named), four conditions
that must hold after the release workflow has run. DETECTION, not prevention:
the rulesets and the workflow are what stop a bad tag; this makes one visible.

For a release tag `<name>--vX.Y.Z`:

 1. **The manifest at the tag declares its version.** The unit whose
    `plugin.json` declares `<name>` at the tag's commit must declare version
    `X.Y.Z` there.
 2. **The tag's commit is on `main`'s first-parent line.** A release lands as
    one squash commit on `main`, so a release commit that is not on that line
    was never merged by a release pull request.
 3. **Versions rise along that line.** Walking `main`'s first-parent line from
    the oldest commit, the release tags found on it must carry strictly
    increasing versions.
 4. **The GitHub Release exists.** Asked of `gh release view <tag>`; a
    machine without `gh`, or a `gh` that cannot answer, is a refusal, not a
    pass.

Run with no tag to audit every release tag, which is what the daily run and
the run after each release do:

    python3 scripts/audit_release_tag.py [--main-ref refs/remotes/origin/main] [<tag> ...]

Exit 0 only if every audited tag meets all four.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from plugin_release_lib import (
    exit_on_git_error,
    one_line,
    GitError,
    Semver,
    classify_release_tag,
    peeled_commit,
    read_json_at,
    repo_root_from,
    resolve_main_ref,
    surface_differs,
    run_git,
)

PREFIX = "release-tag-audit"
UNIT = "plugins/engrava"
RELEASE_NAME = "engrava"


def engrava_tags(repo_root: Path) -> list[str]:
    """Every `engrava--vX.Y.Z` tag, and no other: another namespace is not a release."""
    return [
        t
        for t in run_git(repo_root, "tag", "--list").splitlines()
        if (shape := classify_release_tag(t)) is not None and shape.name == RELEASE_NAME
    ]


def github_release_exists(repo_root: Path, tag: str) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            ["gh", "release", "view", tag],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return False, "the 'gh' CLI is not available, so the GitHub Release could not be checked"
    if result.returncode == 0:
        return True, ""
    return False, (result.stderr.strip() or result.stdout.strip() or "gh release view failed")


def first_parent_positions(repo_root: Path, main_ref: str) -> dict[str, int]:
    out = run_git(repo_root, "rev-list", "--first-parent", "--reverse", main_ref)
    return {sha: index for index, sha in enumerate(out.split())}


def audit(repo_root: Path, tags: list[str], main_ref: str) -> list[str]:
    findings: list[str] = []
    positions = first_parent_positions(repo_root, main_ref)

    all_release_tags = engrava_tags(repo_root)
    on_line: dict[str, list[tuple[int, Semver, str]]] = {}
    for name in all_release_tags:
        shape = classify_release_tag(name)
        assert shape is not None
        try:
            position = positions.get(peeled_commit(repo_root, name))
        except GitError:
            continue
        if position is not None:
            on_line.setdefault(shape.name, []).append(
                (position, Semver.parse(shape.version_text), name)
            )

    for tag in tags:
        shape = classify_release_tag(tag)
        if shape is None:
            findings.append(f"'{tag}' is not a release-shaped tag (<name>--vX.Y.Z)")
            continue
        try:
            commit = peeled_commit(repo_root, tag)
        except GitError as exc:
            findings.append(f"'{tag}' could not be resolved: {exc}")
            continue

        # 1. the manifest at the tag, in plugins/engrava only, declares its version
        if shape.name != RELEASE_NAME:
            findings.append(f"'{tag}' is not an {RELEASE_NAME}--vX.Y.Z tag; only {RELEASE_NAME} is released")
            continue
        manifest = read_json_at(repo_root, commit, f"{UNIT}/.claude-plugin/plugin.json")
        declared = manifest.get("version") if isinstance(manifest, dict) else None
        if not isinstance(manifest, dict) or manifest.get("name") != RELEASE_NAME:
            findings.append(f"'{tag}': {UNIT}/.claude-plugin/plugin.json at {commit} does not declare the name {RELEASE_NAME!r}")
        elif declared != shape.version_text:
            findings.append(
                f"'{tag}' names version {shape.version_text}, but {UNIT}'s plugin.json at "
                f"{commit} declares {declared!r}"
            )

        # 2. the commit is on main's first-parent line
        if commit not in positions:
            findings.append(
                f"'{tag}': its commit {commit} is not on the first-parent line of {main_ref}, so "
                "no release pull request merged it"
            )
        else:
            # 3. versions rise along that line
            mine = positions[commit]
            version = Semver.parse(shape.version_text)
            for position, other_version, other in on_line.get(shape.name, []):
                if other == tag:
                    continue
                earlier_not_lower = position < mine and other_version >= version
                later_not_higher = position > mine and other_version <= version
                if earlier_not_lower or later_not_higher:
                    findings.append(
                        f"'{tag}' is out of order against '{other}': versions must rise along "
                        f"the first-parent line of {main_ref}"
                    )
                    break

        # 4. the GitHub Release exists
        exists, why = github_release_exists(repo_root, tag)
        if not exists:
            findings.append(f"'{tag}' has no GitHub Release ({why})")
    # An older tag named by main: when main declares the SAME version as an existing
    # release tag, the installed surface at that tag must be main's. A correction
    # merged before the tag was created, or a change that kept the version, makes
    # main's content differ from what the tag holds: the independent alarm.
    main_manifest = read_json_at(repo_root, main_ref, f"{UNIT}/.claude-plugin/plugin.json")
    declared_on_main = main_manifest.get("version") if isinstance(main_manifest, dict) else None
    if isinstance(declared_on_main, str):
        same = f"{RELEASE_NAME}--v{declared_on_main}"
        if same in all_release_tags:
            try:
                tag_commit = peeled_commit(repo_root, same)
                if surface_differs(repo_root, tag_commit, run_git(repo_root, "rev-parse", f"{main_ref}^{{commit}}"), UNIT):
                    findings.append(
                        f"{main_ref} declares {declared_on_main}, the version '{same}' names, but its installed surface "
                        f"differs from the one at the tag: the tag does not hold what main installs"
                    )
            except GitError as exc:
                findings.append(f"'{same}' could not be compared with {main_ref}: {exc}")
    return findings


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tags", nargs="*", help="Release tags to audit (default: all of them).")
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--main-ref", default=None, help="Default: refs/remotes/origin/main, else refs/heads/main.")
    args = parser.parse_args(argv[1:])

    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from(Path.cwd())
    tags = args.tags or engrava_tags(repo_root)
    if not tags:
        print(f"{PREFIX}: no release tag exists; nothing to audit.")
        return 0
    # Resolved only once there is something to audit: a base that cannot be
    # resolved then refuses, and is never replaced by an abbreviation.
    try:
        main_ref = resolve_main_ref(repo_root, args.main_ref)
    except GitError as exc:
        print(f"{PREFIX}: REFUSED -- {one_line(exc)}", file=sys.stderr)
        return 1

    findings = audit(repo_root, tags, main_ref)
    if findings:
        print(f"{PREFIX}: REFUSED -- {len(findings)} finding(s):", file=sys.stderr)
        for finding in findings:
            print(f"  - {finding}", file=sys.stderr)
        return 1
    print(f"{PREFIX}: OK -- {len(tags)} release tag(s) meet all four conditions against {main_ref}.")
    return 0


if __name__ == "__main__":
    sys.exit(exit_on_git_error(main, sys.argv))
