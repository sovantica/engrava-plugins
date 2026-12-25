#!/usr/bin/env python3
"""What the release workflow does with the head of `main`, decided here so it
can be tested without GitHub.

    release_tag.py plan [--head REF] [--unit plugins/engrava]
        [--rehearsal-commit SHA --rehearsal-result pass]
    release_tag.py notes --version X.Y.Z [--head REF] [--unit plugins/engrava]

`plan` reads the version from the manifest at the head and prints
`key=value` lines (action, tag, version, reason), one per line, for the
workflow to read. The action is:

- `create`: the tag does not exist. The workflow runs the tree gates on the
  commit and only then creates the tag, as an annotated tag on that commit;
- `exists`: the tag exists on this very commit, so nothing is created, and the
  workflow only finishes what a stopped run left (the GitHub Release);
- `no-release`: the tag exists on another commit, and the installed surface
  has not changed since it, which is a commit of the no-release lane. Nothing
  is created, and the run passes;
- `fail` (exit 1): the tag exists on another commit and the installed surface
  has changed since, or the head declares a version that is not higher than
  the newest release tag, or, before any release tag exists, the head is not
  the 0.1.0 of a first release whose install rehearsal passed, or a release
  tag it reads is on a commit whose manifest declares another version.

Before the first release tag exists, `--rehearsal-commit` and
`--rehearsal-result` carry the record of the install rehearsal made on the
head of `main`: the commit it was made on, and its result. It must name this
head with `pass`. A missing, failing or other-commit record is a fail.

`notes` prints the CHANGELOG section for a version, which is what the GitHub
Release is made from, and fails if the head has no such section.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

RELEASE_NAME = "engrava"

from plugin_release_lib import (
    exit_on_git_error,
    one_line,
    FIRST_RELEASE_VERSION,
    PLUGIN_MANIFEST_REL,
    GitError,
    Semver,
    mistagged,
    peeled_commit,
    read_bytes_at,
    read_manifest_at,
    release_tag_name,
    release_tags,
    repo_root_from,
    run_git,
    split_changelog,
    surface_differs,
    unit_relative_path,
)


def _emit(action: str, tag: str, version: str, reason: str) -> None:
    for key, value in (("action", action), ("tag", tag), ("version", version), ("reason", reason)):
        print(f"{key}={value}")


def plan(repo_root: Path, unit_dir: Path, head_ref: str, rehearsal_commit: str | None, rehearsal_result: str | None) -> int:
    unit_rel = unit_relative_path(repo_root, unit_dir)
    head = run_git(repo_root, "rev-parse", f"{head_ref}^{{commit}}")
    result = read_manifest_at(repo_root, head, f"{unit_rel}/{PLUGIN_MANIFEST_REL}")
    manifest = result.value
    if not isinstance(manifest, dict) or not isinstance(manifest.get("name"), str) or not isinstance(manifest.get("version"), str):
        _emit("fail", "", "", f"{unit_rel}/{PLUGIN_MANIFEST_REL} at {head} has no readable name and version ({result.error or 'absent'})")
        return 1
    name, text = manifest["name"], manifest["version"]
    if name != RELEASE_NAME:
        _emit("fail", "", text, f"the manifest names the plugin {name!r}; the only release tag line is {RELEASE_NAME}--vX.Y.Z, so only {RELEASE_NAME!r} is released")
        return 1
    try:
        version = Semver.parse(text)
    except ValueError as exc:
        _emit("fail", "", text, f"the declared version is not a plain X.Y.Z ({exc})")
        return 1
    tag = release_tag_name(name, str(version))

    existing = [t for t in release_tags(repo_root, name)]
    # Every release tag read here must name the version its commit declares:
    # one that does not would size the plan from a version that was never
    # released there.
    for existing_tag in existing:
        problem = mistagged(repo_root, unit_rel, existing_tag)
        if problem is not None:
            _emit("fail", tag, str(version), problem)
            return 1
    newest = existing[-1] if existing else None
    # Order first: a head whose declared version is below the newest release is a
    # rollback, whether or not a tag for the older version exists.
    if newest is not None and version < newest.version:
        _emit("fail", tag, str(version), f"the head declares {version}, which is below the newest release tag {newest.name}: restoring an older release after a newer one is refused")
        return 1
    on_head = next((t for t in existing if t.name == tag), None)
    if on_head is not None:
        where = peeled_commit(repo_root, tag)
        if where == head:
            _emit("exists", tag, str(version), f"{tag} already names this commit")
            return 0
        if surface_differs(repo_root, where, head, unit_rel):
            _emit("fail", tag, str(version), f"{tag} names {where}, another commit, and the installed surface has changed since it. A release tag never moves; the next release needs a higher version")
            return 1
        _emit("no-release", tag, str(version), f"{tag} names {where}, and the installed surface has not changed since: a commit of the no-release lane")
        return 0

    if newest is not None and version <= newest.version:
        _emit("fail", tag, str(version), f"the head declares {version}, which is not higher than the newest release tag {newest.name}")
        return 1
    if newest is None:
        if version != FIRST_RELEASE_VERSION:
            _emit("fail", tag, str(version), f"no release tag exists, so the only accepted first release is {FIRST_RELEASE_VERSION}")
            return 1
        if not rehearsal_commit or not rehearsal_result:
            _emit("fail", tag, str(version), "before the first release tag exists the run needs the record of the install rehearsal on this commit, and none was given")
            return 1
        if rehearsal_result != "pass":
            _emit("fail", tag, str(version), f"the install rehearsal record says '{rehearsal_result}', not 'pass'")
            return 1
        if rehearsal_commit != head:
            _emit("fail", tag, str(version), f"the install rehearsal record names {rehearsal_commit}, not this commit {head}")
            return 1
    _emit("create", tag, str(version), f"{tag} does not exist; it will be created on {head}")
    return 0


def notes(repo_root: Path, unit_dir: Path, head_ref: str, version: str) -> int:
    unit_rel = unit_relative_path(repo_root, unit_dir)
    raw = read_bytes_at(repo_root, head_ref, f"{unit_rel}/CHANGELOG.md")
    if raw is None:
        print(f"release-tag: {unit_rel}/CHANGELOG.md does not exist at {head_ref}", file=sys.stderr)
        return 1
    _, sections = split_changelog(raw.decode("utf-8", "replace"))
    for heading, text in sections:
        if heading == version:
            body = text.split("\n", 1)[1] if "\n" in text else ""
            print(body.strip("\n"))
            return 0
    print(f"release-tag: the CHANGELOG at {head_ref} has no section for {version}", file=sys.stderr)
    return 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "notes"):
        p = sub.add_parser(name)
        p.add_argument("--unit", type=Path, default=Path("plugins/engrava"))
        p.add_argument("--head", default="HEAD")
        p.add_argument("--repo-root", type=Path, default=None)
        if name == "plan":
            p.add_argument("--rehearsal-commit", default=None)
            p.add_argument("--rehearsal-result", default=None)
        else:
            p.add_argument("--version", required=True)
    args = parser.parse_args(argv[1:])
    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from(Path.cwd())
    try:
        if args.command == "plan":
            return plan(repo_root, args.unit, args.head, args.rehearsal_commit, args.rehearsal_result)
        return notes(repo_root, args.unit, args.head, args.version)
    except GitError as exc:
        print(f"release-tag: {one_line(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(exit_on_git_error(main, sys.argv))
