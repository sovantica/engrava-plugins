#!/usr/bin/env python3
"""Guard 1 — a release's version must be strictly greater than the last one,
by exactly the amount the commits in range demand.

## The marketplace-manifest precondition

Before anything else, `verify` checks `head_ref`'s root marketplace manifest
against `plugin_release_lib.marketplace_manifest_findings` and refuses
outright if it is not readable, not strictly valid JSON, not an object, or
carries no entry resolving for this unit. This runs first, unconditionally —
because this is the guard `.githooks/pre-push` and `scripts/audit_release_tag.py`
both call, and until this check existed neither of them (nor this script
itself) ever validated the marketplace manifest at the release ref at all. A
syntactically invalid marketplace manifest — or a NaN/duplicate-key-shadowed
one — passed every release path untouched.

## The canonical-shape precondition

Before any of the above, `verify` checks `head_ref`'s `.mcp.json` against
`plugin_release_lib.mcp_dependency_shape_findings` and refuses outright if
the `engrava-mcp` dependency specifier there is not in the required
canonical shape (see that module's docstring, narrowing 2). This runs
first, unconditionally — not only when a value changed, not skipped for a
marked-breaking commit or a first release — because this is the guard
`.githooks/pre-push` and `scripts/audit_release_tag.py` both call, and
until this check existed here neither of them ever read `.mcp.json` at
all.

## What invocation constitutes a release attempt

This script is the release entry point. Running it — as the first of the
two-command release procedure below — IS the release attempt; there is no
state in the checkout it reads to decide whether one is under way, because
none exists ("on a release" is not inferable from a checkout alone). The
routine local and CI gates (`make gate`, the ordinary pull-request checks)
never call `verify` against the live repository; they only run this guard's
own test suite (`scripts/tests/test_release_version_guard.sh`), which is
what proves the checker's *logic* refuses what it must without making every
ordinary commit pass through a live release assertion.

## The two-command release procedure this guard is step one of

    python3 scripts/check_release_version.py verify <unit-dir>
    # exits 0 only if <unit-dir>/plugin.json's version is a valid next
    # release for what changed since the unit's last release tag.

    claude plugin tag <unit-dir>            # writes the name-shaped tag
    git tag <unit-dir>/vX.Y.Z <that commit>  # writes the path-shaped tag
    git push origin <name>--vX.Y.Z <unit-dir>/vX.Y.Z

Neither tag is cut by this script, and cutting one is out of this
workstream's scope entirely — this only documents the procedure the guard
gates.

## The unit and its surface

The unit is the directory passed as `<unit-dir>` (e.g. `plugins/engrava`),
named relative to the repository root. Its surface — the commits attributed
to it for both ordering and magnitude — is that directory plus its own entry
in the root marketplace manifest, plus any marketplace field outside the
`plugins` array (shared state belongs to every unit). See
`plugin_release_lib.unit_surface_commits` for the exact rule and why a
directory-only filter has a hole.

## The examined range

`<unit>'s last release tag>..HEAD` by default (`--head-ref` overrides HEAD,
for testing). The tag is resolved via `plugin_release_lib.resolve_baseline`,
which enforces the pairing rule this repository's version scheme requires: a
release cuts two tags at the same commit -- a path-shaped one this
repository's guards read, and a name-shaped one the host's own dependency
resolver reads -- and this guard refuses to treat an unpaired or divergent
pair as a valid baseline at all, rather than silently picking one.

## CI wiring, and what actually enforces this guard

`.github/workflows/release-version-guard.yml` runs this guard's *test suite*
on every pull request (proving the logic), and offers its *live* check via
`workflow_dispatch` with a `unit` input — an explicit, external signal that
a release is being attempted, runnable by whoever is about to cut one. See
that workflow file for why a `pull_request`-triggered live check cannot
distinguish "this PR is cutting a release" from "this PR happens to touch
the version field" without the same external signal, and why forcing that
distinction into the script itself is what makes case 10's "must not fire on
an ordinary development checkout" and case 2's "explicitly attempting a
same-version release is refused" both true without contradiction.

That `workflow_dispatch` job is a courtesy, not the enforcement point: this
repository does not perform releases from CI (see its own header comment),
so nothing requires anyone to run it before pushing a release tag. The
actual enforcement is `.githooks/pre-push` — wired by `make install`,
verified live by `scripts/check_hooks_active.sh` — which re-runs `verify`
against the exact commit a release tag names at the moment `git push` would
publish it, the point a skipped step here stops being private and starts
being shipped. `resolve_baseline` (in `plugin_release_lib.py`) excludes any
tag pointing at the commit under test from baseline resolution specifically
so this same script can be invoked AFTER both of a release's own tags
already exist locally — the state pre-push runs in — without comparing the
release against itself.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from plugin_release_lib import (
    PLUGIN_MANIFEST_REL,
    BaselineError,
    BaselineNone,
    BaselineOk,
    GitError,
    ReleaseLevel,
    Semver,
    BumpShape,
    bump_shape,
    commits_in_range,
    marketplace_manifest_findings,
    mcp_dependency_shape_findings,
    read_manifest_at,
    repo_root_from,
    required_level_for_range,
    resolve_baseline,
    unit_relative_path,
    unit_surface_commits,
)

FIRST_RELEASE_VERSION = Semver(0, 1, 0)

_SHAPE_TO_LEVEL = {
    BumpShape.PATCH: ReleaseLevel.PATCH,
    BumpShape.MINOR: ReleaseLevel.MINOR,
    BumpShape.MAJOR: ReleaseLevel.MAJOR,
}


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
            "absent or unreadable"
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


def verify(repo_root: Path, unit_dir: Path, head_ref: str) -> int:
    unit_rel = unit_relative_path(repo_root, unit_dir)

    # Precondition, checked before anything else, including the .mcp.json
    # shape check below: the root marketplace manifest must be readable,
    # strictly valid JSON, an object, and carry an entry that resolves for
    # this unit -- AT head_ref. Neither release path ever checked this
    # before: the pre-push hook and the post-push audit both call only this
    # function, and this function never read the marketplace manifest at
    # all until now. A syntactically invalid marketplace manifest -- or one
    # simply missing this unit's own entry -- passed both untouched. See
    # plugin_release_lib.marketplace_manifest_findings.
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

    # Precondition, checked before anything else: `.mcp.json`'s dependency
    # specifier must be in the required canonical shape at head_ref, full
    # stop -- not conditioned on a marker, a first release, or a baseline
    # resolving at all. This is what makes the pre-push hook and the
    # post-push audit (both of which call only THIS guard) refuse a
    # malformed specifier too, since neither previously read `.mcp.json` in
    # any form. See plugin_release_lib.mcp_dependency_shape_findings.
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

    # Validates the manifest at head declares a name at all -- a clearer,
    # earlier error than the one `resolve_baseline` would eventually produce
    # by treating a missing name as just another unreadable historical name.
    _read_plugin_name(repo_root, head_ref, unit_rel)
    head_version = _read_plugin_version(repo_root, head_ref, unit_rel)

    # `resolve_baseline` requires the plugin's name at the resolved baseline
    # commit to match its name at head_ref exactly, and refuses (naming the
    # rename) if it does not -- a plugin is never renamed under this guard.
    # See plugin_release_lib's module docstring, narrowing 1.
    baseline = resolve_baseline(repo_root, unit_rel, head_ref)

    if isinstance(baseline, BaselineError):
        print(f"release-version guard: REFUSED — malformed release tag pairing.\n  {baseline.message}", file=sys.stderr)
        return 1

    if isinstance(baseline, BaselineNone):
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

    assert isinstance(baseline, BaselineOk)

    if head_version <= baseline.version:
        print(
            f"release-version guard: REFUSED — {unit_rel}'s declared version {head_version} is "
            f"not strictly greater than its last release, {baseline.version} "
            f"({baseline.path_tag}).",
            file=sys.stderr,
        )
        return 1

    try:
        commits = commits_in_range(repo_root, f"{baseline.commit}..{head_ref}")
    except GitError as exc:
        print(f"release-version guard: could not read the commit range: {exc}", file=sys.stderr)
        return 1

    surface = unit_surface_commits(repo_root, commits, unit_rel)
    required = required_level_for_range(surface, baseline.version.major)

    shape = bump_shape(baseline.version, head_version)
    actual = _SHAPE_TO_LEVEL.get(shape)

    if actual is None:
        print(
            f"release-version guard: REFUSED — {baseline.version} -> {head_version} is not a "
            "canonical single-step bump (a MAJOR bump resets minor and patch to zero, a MINOR "
            f"bump resets patch to zero). The commits in range require {required.name}.",
            file=sys.stderr,
        )
        return 1

    if actual != required:
        print(
            f"release-version guard: REFUSED — {baseline.version} -> {head_version} is a "
            f"{actual.name} bump, but the commits in range ({len(surface)} in {unit_rel}'s "
            f"surface) require {required.name}.",
            file=sys.stderr,
        )
        return 1

    print(
        f"release-version guard: OK — {baseline.version} -> {head_version} is the "
        f"{actual.name} bump the commits in range require."
    )
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    verify_parser = subparsers.add_parser("verify", help="Verify a release attempt for one unit.")
    verify_parser.add_argument("unit_dir", type=Path, help="Path to the unit's directory.")
    verify_parser.add_argument(
        "--repo-root", type=Path, default=None, help="Repository root (default: discovered from cwd)."
    )
    verify_parser.add_argument(
        "--head-ref", default="HEAD", help="The ref to check as the candidate release (default: HEAD)."
    )

    args = parser.parse_args(argv[1:])

    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from(Path.cwd())

    if args.command == "verify":
        return verify(repo_root, args.unit_dir, args.head_ref)

    parser.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
