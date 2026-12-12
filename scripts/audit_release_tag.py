#!/usr/bin/env python3
"""CI-only: resolve a pushed tag's unit and run the release-version guard
against it. DETECTION, not PREVENTION.

This is invoked only from `.github/workflows/release-tag-audit.yml`'s
`push: tags` trigger -- i.e. it never runs until AFTER the tag it inspects
has already reached the remote. It cannot stop a bad release tag from
existing; nothing in CI can, because `.githooks/pre-push` is the actual
prevention point and it is optional client-side code: `--no-verify` bypasses
it, an uninstalled hook bypasses it entirely (nothing forces `make install`
to have been run), and GitHub's branch protection does not govern tags at
all. What this script buys is a visible, failing CI run on THIS
repository's own history when a release tag reaches the remote that
`pre-push` should have refused -- useful precisely because that hook cannot
be relied on to have run for every push.

This intentionally reuses `check_release_version.verify` -- "the same
guard" the hook itself calls, not a reimplementation of its logic -- so this
job and the hook can never quietly drift apart about what a valid release
is.

## What this audits beyond `verify` itself, and the one thing it cannot

Both of `.githooks/pre-push`'s own checks that are about the TAG rather than
about the guard's ordering/magnitude logic are checked here too, because
both remain answerable after the fact from the tag's own history:

  - **The tag's own encoded version must equal the unit's plugin.json
    version at the exact commit the tag names.** `verify` only ever reads
    plugin.json; a `v9.9.9` tag over a commit whose manifest declares
    `0.1.0` passed `verify`'s own first-release check on its own, and this
    audit used to never notice, because it asked `verify` and nothing else.
    A `ghost--v0.1.0` tag whose declared name resolves to no unit's
    plugin.json anywhere in the tree used to be silently treated as "not a
    release-shaped tag" instead of an unresolvable one, for the same
    reason.
  - **Any counterpart tag that exists must point at the same commit.** If
    a path-shaped tag's name-shaped counterpart (or vice versa) is present
    ANYWHERE in this repository's tag history, the two must agree on which
    commit was released.

**What genuinely is NOT available here, and the one thing this audit
cannot check:** whether the counterpart was part of the SAME PUSH as the
tag under audit. `.githooks/pre-push` reads that from the set of refs one
`git push` invocation is about to publish, at the moment of the push; by
the time this workflow runs, that event is over and nothing recreates it --
a counterpart pushed separately, at a different time, looks identical here
to one that was never pushed at all. Absence of a counterpart is therefore
not itself a finding; a PRESENT counterpart naming a DIFFERENT commit is.

## The host validator (`claude plugin validate --strict`), if the CLI is here

Once `verify` accepts the release, this also runs
`plugin_release_lib.host_validator_findings` against the marketplace root
and the audited unit, materialized at the tag's own commit -- the SAME step
`.githooks/pre-push` runs, and REQUIRED there (see that hook's own header):
a manifest can be syntactically valid JSON, resolve for this unit, and still
be a shape the host itself refuses to load (a non-string `description`, a
non-object `author`, a missing marketplace `name`, a scalar or duplicate
`plugins` entry, and more) -- none of which any guard in this repository's
own scheme checks, because none of them is this repository's scheme to
check; the host owns that schema.

**Here, unlike in the hook, this step is OPTIONAL, not mandatory** -- run
only `if claude_cli_available()`. This workflow does not install the Claude
Code CLI (see `.github/workflows/release-tag-audit.yml`'s own comment), so
demanding it here would fail every audit run unconditionally, on an
environment nobody controls per-push. When the CLI is absent, this SAYS SO
LOUDLY rather than silently skipping: this is a disclosed gap in this
detection-only, after-the-fact job, not a silent one -- the actual
enforcement point remains `.githooks/pre-push`, where running the host
validator is mandatory before a release tag is ever pushed at all.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from check_release_version import verify
from plugin_release_lib import (
    GitError,
    NameShapedTag as NameShaped,
    PathShapedTag as PathShaped,
    claude_cli_available,
    classify_release_tag as classify_tag,
    host_validator_findings,
    peeled_commit,
    read_json_at,
    repo_root_from,
    run_git,
)

# `classify_tag` is `plugin_release_lib.classify_release_tag` -- the ONE
# release-tag classifier this repository uses, shared with
# `.githooks/pre-push` (see that module's own docstring on why: a shell
# glob and this regex used to disagree about which tags were release-shaped
# at all). Imported under this script's own long-standing name so the rest
# of this file, and its test suite, need no further changes.


def resolve_unit_for_name(repo_root: Path, commit: str, name: str) -> str | None:
    """`<name>--vX.Y.Z` is resolved by walking the whole tree for a
    `plugin.json` declaring `name` -- `git ls-tree` has no wildcard
    pathspec matching to filter this with directly (see
    `.githooks/pre-push`'s own comment on the same point). None if no
    unit's plugin.json declares this name at this commit -- the tag is
    release-SHAPED but UNRESOLVABLE, which the caller must refuse rather
    than treat as nothing to audit.
    """
    listing = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", commit],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    suffix = "/.claude-plugin/plugin.json"
    for rel in listing.stdout.splitlines():
        rel = rel.strip()
        if not rel.endswith(suffix):
            continue
        unit_rel = rel[: -len(suffix)]
        manifest = read_json_at(repo_root, commit, f"{unit_rel}/.claude-plugin/plugin.json")
        if isinstance(manifest, dict) and manifest.get("name") == name:
            return unit_rel
    return None


def _counterpart_commit(repo_root: Path, counterpart_tag: str) -> str | None:
    """The commit `counterpart_tag` names, or None if it does not exist at
    all. Absence is not a finding here -- see the module docstring on why
    "was it part of the same push" is unavailable after the fact."""
    try:
        return peeled_commit(repo_root, counterpart_tag)
    except GitError:
        return None


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: audit_release_tag.py <tag-name>", file=sys.stderr)
        return 2
    tag_name = argv[1]
    repo_root = repo_root_from(Path.cwd())

    shape = classify_tag(tag_name)
    if shape is None:
        print(
            f"release-tag-audit: '{tag_name}' is not a release-shaped tag this repository "
            "recognises -- nothing to audit."
        )
        return 0

    try:
        commit = run_git(repo_root, "rev-parse", f"{tag_name}^{{commit}}")
    except GitError as exc:
        print(f"release-tag-audit: REFUSED -- could not resolve '{tag_name}': {exc}", file=sys.stderr)
        return 1

    if isinstance(shape, NameShaped):
        unit_rel = resolve_unit_for_name(repo_root, commit, shape.name)
        if unit_rel is None:
            print(
                f"release-tag-audit: REFUSED -- '{tag_name}' is release-shaped, but no unit's "
                f"plugin.json declares the name {shape.name!r} at {commit}. An unresolvable "
                "release-shaped tag is refused, not treated as nothing to audit.",
                file=sys.stderr,
            )
            return 1
    else:
        unit_rel = shape.unit_rel

    manifest = read_json_at(repo_root, commit, f"{unit_rel}/.claude-plugin/plugin.json")
    if not isinstance(manifest, dict) or "name" not in manifest or "version" not in manifest:
        print(
            f"release-tag-audit: REFUSED -- '{tag_name}' names '{unit_rel}', whose "
            f".claude-plugin/plugin.json at {commit} has no readable name/version to audit "
            "the tag against.",
            file=sys.stderr,
        )
        return 1
    declared_name = str(manifest["name"])
    declared_version = str(manifest["version"])

    # The tag's OWN encoded version must equal the manifest's, at the exact
    # commit the tag names -- `verify` never reads the tag name, so this is
    # the one place a mismatch (e.g. a `v9.9.9` tag over a `0.1.0` manifest)
    # gets caught at all.
    if declared_version != shape.version_text:
        print(
            f"release-tag-audit: REFUSED -- '{tag_name}' declares version {shape.version_text}, "
            f"but {unit_rel}/.claude-plugin/plugin.json at {commit} declares {declared_version}.",
            file=sys.stderr,
        )
        return 1

    counterpart_tag = (
        f"{unit_rel}/v{shape.version_text}"
        if isinstance(shape, NameShaped)
        else f"{declared_name}--v{shape.version_text}"
    )
    counterpart_commit = _counterpart_commit(repo_root, counterpart_tag)
    if counterpart_commit is not None and counterpart_commit != commit:
        print(
            f"release-tag-audit: REFUSED -- '{tag_name}' and its counterpart '{counterpart_tag}' "
            f"point at different commits ({commit} vs {counterpart_commit}). Whether they were "
            "pushed together is no longer knowable after the fact, but a counterpart that exists "
            "must at least name the same commit.",
            file=sys.stderr,
        )
        return 1

    print(
        f"release-tag-audit: DETECTION ONLY -- '{tag_name}' already reached the remote before "
        f"this ran. Verifying '{unit_rel}' at {commit} with the same guard `pre-push` uses."
    )
    guard_result = verify(repo_root, Path(unit_rel), commit)
    if guard_result != 0:
        return guard_result

    # The host validator, if the CLI happens to be here -- see the module
    # docstring's own section on this. Nested behind `verify` passing: if
    # this repository's own guard already refuses the release, there is
    # nothing further the host validator's verdict changes, and there is no
    # reason to hand it a manifest this repository's own checks already
    # rejected (a duplicate JSON key, an unsupported constant, and similar
    # cases this module refuses before the host would ever see them).
    if not claude_cli_available():
        print(
            "release-tag-audit: the 'claude' CLI is not installed in this CI environment, so "
            "`claude plugin validate --strict` could not run here for this tag -- a DISCLOSED "
            "gap in this detection-only job, not a silent one. This repository's own guard "
            "(version ordering, tag pairing, dependency-range shape) already ran and passed "
            "above; the host's own manifest SCHEMA (field types, required fields, duplicate "
            "marketplace entries, and similar) was NOT checked by this run. See "
            "'.githooks/pre-push', where running the host validator is mandatory before a "
            "release tag is ever pushed at all."
        )
        return 0

    host_findings = host_validator_findings(repo_root, commit, unit_rel)
    if host_findings:
        print(
            "release-tag-audit: REFUSED -- claude plugin validate --strict rejected this "
            "release (this complements this repository's own version/tag-pairing/dependency-"
            "range checks above; it does not replace them):",
            file=sys.stderr,
        )
        for finding in host_findings:
            print(f"  - {finding}", file=sys.stderr)
        return 1

    print(
        f"release-tag-audit: claude plugin validate --strict passed for the marketplace root "
        f"and '{unit_rel}' at {commit}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
