#!/usr/bin/env python3
"""The release-version guard -- the version a release declares must be the one
the commits behind it demand, computed by the one classifier in
`plugin_release_lib.classify_release`.

## The preconditions

Before anything else, `verify` checks `head_ref`'s root marketplace manifest
against `plugin_release_lib.marketplace_manifest_findings` (readable, strictly
valid JSON, an object, with an entry that resolves for this unit) and its
`.mcp.json` against `plugin_release_lib.mcp_dependency_shape_findings` (the
`engrava-mcp` dependency specifier is in the one canonical shape). Both run
unconditionally, whatever the commits say, because a release path that read
neither let a malformed manifest through untouched.

## What the declared version is checked against

The classifier looks at the commits of the release (`<main>..<head>`, or the
commits since the newest release tag when no main ref is given), against the
unit's newest release tag `<name>--vX.Y.Z`:

- **No release tag yet:** the only accepted version is the fixed first
  release, 0.1.0.
- **The installed surface has no net change since the newest tag:** nothing is
  due, and the declared version must still be that tag's own.
- **Otherwise:** the declared version must be exactly the newest tag's version
  bumped by the size the surviving commits demand (a breaking marker is minor
  below 1.0.0 and major from it, `feat` is minor, anything else on the
  installed surface is patch), as a canonical single step.

`<head>` may be the commit `chore(release): X.Y.Z` that records the release
itself: the commits the release is made of end before it.

## Where it runs

`release_prepare.py` and `check_release_pull_request.py` both call `verify`,
and the pull-request workflow runs the latter. This script is also runnable
on its own:

    python3 scripts/check_release_version.py verify plugins/engrava [--head-ref HEAD] [--main-ref refs/remotes/origin/main]
        [--branch-version X.Y.Z]

With `--branch-version` (the pre-push hook passes the version a staging
branch's destination ref names), the declared version must also be that one.

Exit 0 only if the declared version is the one due.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from plugin_release_lib import (
    FIRST_RELEASE_VERSION,
    PLUGIN_MANIFEST_REL,
    Semver,
    classify_release,
    exit_on_git_error,
    identity_findings,
    marketplace_manifest_findings,
    mcp_dependency_shape_findings,
    read_manifest_at,
    repo_root_from,
    refuse_unless_remote_state,
    resolve_main_ref,
    unit_relative_path,
)


def _read_plugin_manifest(repo_root: Path, ref: str, unit_rel: str) -> dict:
    """Read unit_rel's plugin.json at ref via `strict_json_decode` (see
    `plugin_release_lib.read_manifest_at`) and refuse with a clear reason --
    absent, not a JSON object, or any way `strict_json_decode` itself
    refuses it (invalid UTF-8, excess nesting, invalid JSON syntax, a
    duplicate object-member name at any level -- including a duplicate
    `version` or `name` where the invalid one comes first and plain
    `json.loads`'s last-name-wins semantics would have silently kept it
    hidden -- or a non-standard NaN/Infinity/-Infinity constant).
    """
    rel_path = f"{unit_rel}/{PLUGIN_MANIFEST_REL}"
    result = read_manifest_at(repo_root, ref, rel_path)
    if result.error is not None:
        raise SystemExit(f"release-version guard: REFUSED — {result.error}")
    if not isinstance(result.value, dict):
        kind = (
            "absent"
            if result.value is None
            else f"a {type(result.value).__name__}, not an object"
        )
        raise SystemExit(f"release-version guard: REFUSED — {rel_path} at {ref} is {kind}.")
    return result.value


def _read_plugin_version(repo_root: Path, ref: str, unit_rel: str) -> Semver:
    manifest = _read_plugin_manifest(repo_root, ref, unit_rel)
    if "version" not in manifest:
        raise SystemExit(
            f"release-version guard: {unit_rel}/{PLUGIN_MANIFEST_REL} at {ref} has no "
            "'version' field to check."
        )
    raw = manifest["version"]
    try:
        return Semver.parse(str(raw))
    except ValueError as exc:
        raise SystemExit(
            f"release-version guard: REFUSED — {unit_rel}'s declared version {raw!r} is not a "
            f"strictly greater semver than anything, because it is not a semver at all ({exc})."
        ) from None


def _read_plugin_name(repo_root: Path, ref: str, unit_rel: str) -> str:
    manifest = _read_plugin_manifest(repo_root, ref, unit_rel)
    if "name" not in manifest:
        raise SystemExit(
            f"release-version guard: {unit_rel}/{PLUGIN_MANIFEST_REL} at {ref} has no "
            "'name' field."
        )
    return str(manifest["name"])


def verify(
    repo_root: Path, unit_dir: Path, head_ref: str, main_ref: str | None = None, branch_version: str | None = None
) -> int:
    unit_rel = unit_relative_path(repo_root, unit_dir)

    marketplace_findings = marketplace_manifest_findings(repo_root, head_ref, unit_rel)
    if marketplace_findings:
        print(
            f"release-version guard: REFUSED — the marketplace manifest at {head_ref} is "
            f"invalid for {unit_rel}:",
            file=sys.stderr,
        )
        for finding in marketplace_findings:
            print(f"  - {finding}", file=sys.stderr)
        return 1

    shape_findings = mcp_dependency_shape_findings(repo_root, head_ref, unit_rel)
    if shape_findings:
        print(
            f"release-version guard: REFUSED — {unit_rel}'s .mcp.json at {head_ref} carries a "
            "malformed dependency specifier:",
            file=sys.stderr,
        )
        for finding in shape_findings:
            print(f"  - {finding}", file=sys.stderr)
        return 1

    # A clearer, earlier error than the baseline search would produce by
    # treating a missing name as just another unreadable historical name.
    _read_plugin_name(repo_root, head_ref, unit_rel)
    head_version = _read_plugin_version(repo_root, head_ref, unit_rel)

    # The staging branch the push goes to names a version; it must be the one
    # the pushed head declares (and so, below, the one the commits compute).
    if branch_version is not None and branch_version != str(head_version):
        print(
            f"release-version guard: REFUSED — the destination branch names {branch_version!r}, but {unit_rel}'s "
            f"plugin.json at {head_ref} declares {head_version}. Push to release/engrava-v{head_version}, or prepare "
            "the branch again.",
            file=sys.stderr,
        )
        return 1

    identity = identity_findings(repo_root, head_ref, unit_rel)
    if identity:
        print("release-version guard: REFUSED -- the release identity is not engrava:", file=sys.stderr)
        for finding in identity:
            print(f"  - {finding}", file=sys.stderr)
        return 1

    classification = classify_release(repo_root, unit_rel, head_ref, main_ref)
    if classification.problems:
        print("release-version guard: REFUSED — the release cannot be classified:", file=sys.stderr)
        for problem in classification.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    if classification.outcome == "first-release":
        if head_version == FIRST_RELEASE_VERSION:
            print(
                f"release-version guard: OK — {unit_rel} has no release tag yet; "
                f"{head_version} is the fixed first-release version."
            )
            return 0
        print(
            f"release-version guard: REFUSED — {unit_rel} has no release tag yet, so the only "
            f"accepted first release is {FIRST_RELEASE_VERSION}; plugin.json declares "
            f"{head_version}.",
            file=sys.stderr,
        )
        return 1

    baseline = classification.baseline
    assert baseline is not None

    if classification.outcome == "none":
        if head_version == baseline.version:
            print(
                f"release-version guard: OK — the installed surface of {unit_rel} has no net "
                f"change since {baseline.tag}; no release is due and {head_version} stands."
            )
            return 0
        print(
            f"release-version guard: REFUSED — the installed surface of {unit_rel} has no net "
            f"change since {baseline.tag}, so no release is due, yet plugin.json declares "
            f"{head_version} (the last release is {baseline.version}).",
            file=sys.stderr,
        )
        return 1

    expected = classification.expected
    assert expected is not None

    if head_version <= baseline.version:
        print(
            f"release-version guard: REFUSED — {unit_rel}'s declared version {head_version} is "
            f"not strictly greater than its last release, {baseline.version} ({baseline.tag}); "
            f"the commits in range require {classification.level.name}, {expected}.",
            file=sys.stderr,
        )
        return 1

    if head_version != expected:
        print(
            f"release-version guard: REFUSED — {baseline.version} -> {head_version}, but the "
            f"{len(classification.survivors)} commit(s) in {unit_rel}'s surface that survive "
            f"revert cancellation require a {classification.level.name} bump, which is "
            f"{expected}.",
            file=sys.stderr,
        )
        return 1

    print(
        f"release-version guard: OK — {baseline.version} -> {head_version} is the "
        f"{classification.level.name} bump the commits in range require."
    )
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    verify_parser = subparsers.add_parser("verify", help="Verify a release candidate for one unit.")
    verify_parser.add_argument("unit_dir", type=Path, help="Path to the unit's directory.")
    verify_parser.add_argument(
        "--repo-root", type=Path, default=None, help="Repository root (default: discovered from cwd)."
    )
    verify_parser.add_argument(
        "--head-ref", default="HEAD", help="The ref to check as the candidate release (default: HEAD)."
    )
    verify_parser.add_argument(
        "--main-ref",
        default=None,
        help="Examine the commits since this ref. Without it, the commits since the newest release tag.",
    )
    verify_parser.add_argument(
        "--branch-version",
        default=None,
        help="The version the destination staging branch names (release/engrava-vX.Y.Z); refused unless it is the declared one.",
    )
    verify_parser.add_argument(
        "--default-main-ref",
        action="store_true",
        help="Use refs/remotes/origin/main, or refs/heads/main when that does not exist, as --main-ref.",
    )

    args = parser.parse_args(argv[1:])

    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from(Path.cwd())

    if args.command == "verify":
        stale = refuse_unless_remote_state(repo_root, "release-version guard")
        if stale is not None:
            return stale
        main_ref = resolve_main_ref(repo_root, args.main_ref) if (args.main_ref or args.default_main_ref) else None
        return verify(repo_root, args.unit_dir, args.head_ref, main_ref, args.branch_version)

    parser.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":
    sys.exit(exit_on_git_error(main, sys.argv))
