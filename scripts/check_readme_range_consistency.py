#!/usr/bin/env python3
"""A restatement of the Engrava version line that contradicts `.mcp.json`'s
own dependency specifier turns this check red.

`.mcp.json` is the one authoritative statement of which Engrava line a bundle
runs. A bundle's README documents a migration and has to show runnable
commands, so it restates that range in prose -- more than once. Nothing used
to check those copies, so the moment the pin moved they could go stale
silently while `make gate` stayed green.

## What "a restatement" is -- mechanical, not a matter of judgement

Every path `list_tracked_entries_at` reports under the unit's own directory is
read as UTF-8, **except** two: `.mcp.json` itself (the authority being
compared against) and `CHANGELOG.md` (whose job is to record superseded
ranges -- refusing a changelog entry naming an old pin would be refusing the
truth). **A tracked file that is not valid UTF-8 is a finding**, not a
warning: it is a surface this check could not read, and a check that reports
an unscanned surface and still exits zero has blessed what it did not
examine.

A **candidate** is a maximal run of non-whitespace characters -- a whitespace
token, never a span of prose -- stripped at each end by two different sets:

- leading:  ``( [ { ` ' "``
- trailing: `` ` ' " , ; : . ``

The sets are asymmetric on purpose: a closing `]` or `)` is never stripped, or
an unpinned extras argument (`"engrava[embeddings-openai]"`) loses the shape
that makes it recognisable.

Every candidate is tried against **Class B** first (a bare version-line label,
`^\\d+\\.\\d+\\.x$`, anchored): a version-line label has no comparator in it,
so testing it after the comparator gate would make Class B unreachable.

Every other candidate must pass **both** of the following gates or it is never
examined again:

1. It begins with an Engrava distribution name (`engrava` or `engrava-mcp`,
   optionally followed by `[extras]`), **or** it begins with one of
   `< > = ! ~` and contains a digit.
2. It contains one of `< > = ! ~`.

A candidate passing both gates and beginning with a distribution name is
**Class A** (a package specifier) -- its dependency argument, once the name
(and any extras) is stripped, must be accepted by `VersionRange.parse` and
admit **exactly the set** `.mcp.json`'s specifier admits; a candidate whose
Engrava dependency argument the shared parser refuses is malformed and a
finding, never a skip. A candidate passing both gates, carrying no Engrava
dependency argument, and **in full** accepted by `VersionRange.parse` is
**Class C** (a standalone specifier), compared the same way. Because the
classes are tried in order and Class C requires the whole candidate to be a
range, it cannot shadow Class A.

A candidate beginning with a bare comparator that then fails to parse is
**dropped, not accused** -- that is the deliberate cost of the digit-only
gate that keeps Markdown blockquote markers (a bare `>`) out of Class A/C
entirely.

## Two rules that are ours, not the shared module's

**An unpinned install command is a finding, scoped to a `uvx --from`
argument specifically** -- not any `--from` token wherever it appears, since
`uvx --from` is the one form that reaches the CLI/server this bundle
actually launches. The token immediately following it -- skipping a bare
`\\` line continuation, whose argument is then the next line's first token --
that names an Engrava distribution with no specifier at all is an install
with no pin, worse than a stale one.

**The rejoin.** When a candidate consisting only of `< > = ! ~` is the last
token on its line, and the immediately following line is not blank, it is
joined to that next line's first token and the joined text is run through the
same class gates. If the current line itself begins with a Markdown
blockquote prefix (a run of `>` and spaces), a blockquote-shaped prefix is
stripped from the following line first, so a wrap inside a blockquote is not
lost -- independent of how deeply nested the CURRENT line's own prefix is;
this does not require the two lines' nesting depth to match. If the joined
text does not reach a class, it is discarded silently. **This removes the
common false refusal, not every conceivable one**: two adjacent lines where
the first genuinely ends in a bare comparator run (or becomes one after edge
stripping, e.g. `` The operator is `>=`. ``) and the second genuinely opens
with a parseable range would still be joined and compared, and reported as a
divergence neither line states on its own. That construction is not one this
kind of documentation produces, and the remedy if it ever appears is to
rewrite the line -- the bound is stated here rather than denied. The
successor token is **also** examined on its own, exactly as if the rejoin
had not happened.

## Non-vacuity

A unit with no Class A, B or C occurrence at all -- and no unpinned `uvx
--from` finding -- is refused on its own, independent of whatever else was
found in the same run: a check that passes vacuously when its subject
disappears is not a check.

See `plugin_release_lib` for the shared version-parsing this module reuses
in full: `VersionRange.parse`, `range_is_subset`, `find_dependency_arg`,
`find_dependency_arg_with_extras`, and `mcp_dependency_shape_findings` (the
.mcp.json precondition this check defers to entirely rather than
re-validating the manifest's own shape).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from plugin_release_lib import (
    RangeSyntaxError,
    VersionRange,
    find_dependency_arg,
    find_dependency_arg_with_extras,
    list_tracked_entries_at,
    mcp_dependency_shape_findings,
    range_is_subset,
    read_bytes_at,
    repo_root_from,
    unit_relative_path,
)

MCP_MANIFEST_REL = ".mcp.json"
CHANGELOG_REL = "CHANGELOG.md"
DEPENDENCY_PACKAGE = "engrava-mcp"
DISTRIBUTION_NAMES = ("engrava-mcp", "engrava")

_COMPARATOR_CHARS = "<>=!~"
_LEADING_STRIP_CHARS = "(" + "[" + "{" + "`" + "'" + '"'
_TRAILING_STRIP_CHARS = "`" + "'" + '"' + "," + ";" + ":" + "."

_VERSION_LINE_LABEL_RE = re.compile(r"^(\d+)\.(\d+)\.x$")
# The specification's own words: "any run of `>` characters and spaces" --
# no tabs, at any nesting depth (one or more repetitions of a `>` followed
# by zero or more spaces).
_BLOCKQUOTE_PREFIX_RE = re.compile(r"^(?:>[ ]*)+")


def _edge_strip(token: str) -> str:
    return token.lstrip(_LEADING_STRIP_CHARS).rstrip(_TRAILING_STRIP_CHARS)


def _strip_blockquote_marker(token: str) -> str:
    """Strip a LEADING run of blockquote-marker characters from `token`,
    using `_BLOCKQUOTE_PREFIX_RE.match` (a prefix match, not `.fullmatch`)
    so content stuck directly to the marker survives -- CommonMark accepts
    `>uvx` and `>--from` with no space at all, and a whitespace token never
    contains an actual space for the pattern's "and spaces" half to match
    against, so this reduces to "drop a leading run of `>` characters."

    This is the SAME pattern the line-level lookups
    (`_next_line_first_token`) already strip; used here, at the TOKEN
    level, so the `uvx --from` scoping recognises an unspaced marker the
    same way those already do, rather than inventing a second notion of
    what a marker looks like.

    Deliberately NOT folded into `_edge_strip`: `_edge_strip`'s leading set
    must never treat `>` as noise, or a bare Class C candidate like
    `>=0.6,<0.7` would lose its comparator and stop parsing. This helper is
    used only by the `uvx --from` scoping logic below, which has its own,
    narrower reason to look past a leading `>`."""
    match = _BLOCKQUOTE_PREFIX_RE.match(token)
    return token[match.end():] if match else token


def _name_led_match(token: str) -> tuple[str, str] | None:
    """If `token` begins with an Engrava distribution name (optionally
    followed by `[extras]`), return (package, remainder-after-name). None
    otherwise. Tries both distribution names -- exactly one can ever match,
    since `find_dependency_arg_with_extras` computes the package-name run
    once and only then compares it, so "engrava-mcp..." is never also read
    as a match for "engrava".

    `find_dependency_arg_with_extras`'s own pattern requires at least one
    character AFTER the package name (it is built for `.mcp.json`'s
    argument, which always carries a specifier) -- so a token that is
    EXACTLY a bare distribution name, with no extras and no specifier at
    all, never matches it and would otherwise read as "not name-led" here.
    That is precisely the shape the unpinned-install rule needs to
    recognise, so it is handled here as its own exact-equality case rather
    than by loosening the shared pattern (a token with more after the name
    is unaffected either way)."""
    for package in DISTRIBUTION_NAMES:
        remainder = find_dependency_arg_with_extras(token, package)
        if remainder is not None:
            return package, remainder
    if token in DISTRIBUTION_NAMES:
        return token, ""
    return None


def _ranges_equal(a: VersionRange, b: VersionRange) -> bool:
    return range_is_subset(a, b) and range_is_subset(b, a)


def _admits_single_minor_line(rng: VersionRange) -> bool:
    """True iff every version `rng`'s `[lower, upper)` admits shares one
    `(major, minor)` pair with `lower` -- the semantic test the
    specification requires. This is deliberately NOT "is `upper` a
    canonical release bump away from `lower`" (`bump_shape`): that shape
    says yes for ANY major rollover with a round upper bound, so it would
    accept `>=1.2,<2.0` as a single line when it actually spans eight
    (`1.2` through `1.9`) -- release-bump SHAPE and MEMBERSHIP are different
    questions, and only the second is what this predicate needs. It is also
    deliberately not `upper.minor - lower.minor == 1`: that formula rejects
    `>=0.9,<1.0` (one minor line, across the major rollover) and wrongly
    accepts `>=0.6,<0.7.1` (which admits 0.7.0, a second minor line).

    Same major: single-line iff `upper` reaches no further than the very
    next minor's own start, `(major, lower.minor + 1, 0)` -- the smallest
    version with a DIFFERENT minor than `lower`'s.

    A DIFFERENT major is single-line in exactly one shape: `lower.major ==
    0` and `upper == (1, 0, 0)` exactly. **This is OUR OWN policy, not a
    claim about what SemVer requires** -- SemVer section 4 says `0.y.z` is
    for initial development; it does not say a `0.9 -> 1.0` span is one
    minor line, and it does not rule out `0.10` existing between them. What
    IS true is narrower and mundane: this project's own convention treats
    the move from whichever `0.y.z` it is on straight to `1.0.0` as a
    single deliberate release, and this predicate exists to let a README
    say "the `0.9.x` line" against a manifest pinned at `>=0.9,<1.0` without
    that being flagged multi-minor -- nothing more general than that one
    named boundary. No OTHER major-to-major span is single-line: `>=1.0,<2.0`
    and `>=1.2,<2.0` both admit more than one post-1.0 minor and are
    refused, and `>=0.9,<1.0.1` / `>=0.9,<1.1` are refused too -- the
    carve-out is the EXACT triple `(1, 0, 0)`, not "upper_major == 1".
    """
    lower_major, lower_minor, _ = rng.lower
    upper_major, upper_minor, upper_patch = rng.upper
    if lower_major == upper_major:
        return (upper_minor, upper_patch) <= (lower_minor + 1, 0)
    return lower_major == 0 and (upper_major, upper_minor, upper_patch) == (1, 0, 0)


@dataclass(frozen=True)
class _Verdict:
    cls: str  # "A", "B", or "C"
    ok: bool
    detail: str


def _classify(token: str, authority: VersionRange) -> _Verdict | None:
    """Classify one already edge-stripped candidate against `authority`.
    Returns None if the candidate is not examined at all (dropped silently,
    never reaching a class) -- see the module docstring's two gates and the
    Class B special-case ordering."""
    label_match = _VERSION_LINE_LABEL_RE.match(token)
    if label_match:
        return _classify_class_b(token, int(label_match.group(1)), int(label_match.group(2)), authority)

    name_match = _name_led_match(token)
    is_comparator_led = bool(token) and token[0] in _COMPARATOR_CHARS
    gate1 = name_match is not None or (is_comparator_led and any(ch.isdigit() for ch in token))
    gate2 = any(ch in _COMPARATOR_CHARS for ch in token)
    if not (gate1 and gate2):
        return None

    if name_match is not None:
        package, remainder = name_match
        try:
            candidate_range = VersionRange.parse(remainder)
        except RangeSyntaxError as exc:
            return _Verdict(
                "A", False, f"malformed {package} dependency specifier in {token!r} ({exc})"
            )
        if _ranges_equal(candidate_range, authority):
            return _Verdict("A", True, f"{package} specifier {token!r} matches .mcp.json")
        return _Verdict(
            "A", False,
            f"{package} specifier {token!r} does not admit the same set as .mcp.json's range",
        )

    # Comparator-led, no distribution name: a Class C candidate, or dropped.
    try:
        candidate_range = VersionRange.parse(token)
    except RangeSyntaxError:
        return None  # comparator-led + fails to parse: dropped, not accused.
    if _ranges_equal(candidate_range, authority):
        return _Verdict("C", True, f"standalone range {token!r} matches .mcp.json")
    return _Verdict("C", False, f"standalone range {token!r} does not match .mcp.json's range")


def _classify_class_b(
    token: str, label_major: int, label_minor: int, authority: VersionRange
) -> _Verdict:
    if not _admits_single_minor_line(authority):
        return _Verdict(
            "B", False,
            f"version-line label {token!r} -- .mcp.json's range admits more than one minor "
            "line, so no X.Y.x label can be accurate",
        )
    lower_major, lower_minor, _ = authority.lower
    if (label_major, label_minor) == (lower_major, lower_minor):
        return _Verdict("B", True, f"version-line label {token!r} matches .mcp.json's line")
    return _Verdict(
        "B", False,
        f"version-line label {token!r} does not name .mcp.json's line "
        f"({lower_major}.{lower_minor}.x)",
    )


@dataclass
class _ScanResult:
    findings: list[str]
    examined: bool


def _next_line_first_token(lines: list[str], idx: int) -> str | None:
    """The next line's first whitespace token, per the shared definition used
    by both the rejoin and the `uvx --from` rule: if the CURRENT line
    (lines[idx]) carries a Markdown blockquote prefix (a run of `>` and
    spaces), a blockquote-shaped prefix is stripped from the following line
    first -- whatever nesting depth is actually present there, independent
    of how deeply nested `lines[idx]`'s own prefix is; the two are not
    required to match. `None` if there is no following line, or the
    following line is blank -- a blank line is never a wrap."""
    if idx + 1 >= len(lines):
        return None
    following = lines[idx + 1]
    if not following.strip():
        return None
    if _BLOCKQUOTE_PREFIX_RE.match(lines[idx]):
        following = _BLOCKQUOTE_PREFIX_RE.sub("", following, count=1)
    tokens = following.split()
    return tokens[0] if tokens else None


def _preceding_token(lines: list[str], line_idx: int, tok_idx: int, tokens: list[str]) -> str | None:
    """The token immediately before `tokens[tok_idx]`, skipping past any
    RUN OF BARE BLOCKQUOTE MARKERS that sits directly in front of it on the
    same line -- reusing `_BLOCKQUOTE_PREFIX_RE`, the same pattern the
    forward lookup (`_next_line_first_token`) strips, so the two never
    disagree about what counts as a marker. Without this, `> uvx` on one
    line and `> --from engrava` on the next would see `--from`'s
    "preceding token" as the bare `>` sitting right before it on ITS OWN
    line -- never reaching back far enough to find `uvx` at all, which is
    exactly the shape that defeated the `uvx --from` scoping for a
    blockquoted wrap.

    Concretely: walks backward from `tok_idx - 1` while each token, once
    edge-stripped, fully matches `_BLOCKQUOTE_PREFIX_RE` (i.e. consists
    only of `>` and spaces). If a non-marker token is found, THAT is the
    preceding token. If the walk empties out the whole line before
    `tok_idx` (every token before it was a bare marker, including the
    tok_idx == 0 case, where there is nothing to walk at all), the
    preceding token is the IMMEDIATELY preceding line's own last token --
    `None` if there is no such line, or it is blank, the same rule
    `_next_line_first_token`'s forward lookup uses, so a wrap is only
    followed when the two lines are genuinely adjacent prose."""
    idx = tok_idx - 1
    while idx >= 0 and _BLOCKQUOTE_PREFIX_RE.fullmatch(_edge_strip(tokens[idx])):
        idx -= 1
    if idx >= 0:
        return tokens[idx]
    if line_idx == 0:
        return None
    previous = lines[line_idx - 1]
    if not previous.strip():
        return None
    previous_tokens = previous.split()
    return previous_tokens[-1] if previous_tokens else None


def _scan_lines(path_label: str, lines: list[str], authority: VersionRange) -> _ScanResult:
    findings: list[str] = []
    examined = False
    token_lines = [line.split() for line in lines]

    for line_idx, tokens in enumerate(token_lines):
        line_no = line_idx + 1

        for tok_idx, raw_token in enumerate(tokens):
            # The unpinned-install rule -- independent of the class gates
            # below, and scoped to a `uvx --from` argument specifically (the
            # specification's own words), not any `--from` token wherever it
            # appears. Checked on the RAW next token (not yet edge-stripped)
            # so its own stripping happens once, uniformly. Both sides are
            # run through `_strip_blockquote_marker` first: CommonMark's
            # unspaced marker (`>--from`, `>uvx`) is legal, and this is the
            # one place that recognition has to survive being glued onto
            # the token it sits in front of.
            if _strip_blockquote_marker(raw_token) == "--from":
                preceding = _preceding_token(lines, line_idx, tok_idx, tokens)
                is_uvx_from = (
                    preceding is not None
                    and _edge_strip(_strip_blockquote_marker(preceding)) == "uvx"
                )
                if is_uvx_from:
                    if tok_idx + 1 < len(tokens):
                        arg_raw: str | None = tokens[tok_idx + 1]
                    else:
                        arg_raw = _next_line_first_token(lines, line_idx)
                    if arg_raw == "\\":
                        arg_raw = _next_line_first_token(lines, line_idx)
                    if arg_raw is not None:
                        arg_stripped = _edge_strip(arg_raw)
                        name_match = _name_led_match(arg_stripped)
                        if name_match is not None and name_match[1] == "":
                            package = name_match[0]
                            findings.append(
                                f"{path_label}:{line_no}: unpinned install -- `uvx --from "
                                f"{arg_raw}` names {package} with no version specifier"
                            )
                            examined = True

            stripped = _edge_strip(raw_token)
            if not stripped:
                continue
            verdict = _classify(stripped, authority)
            if verdict is None:
                continue
            examined = True
            if not verdict.ok:
                findings.append(f"{path_label}:{line_no}: Class {verdict.cls} -- {verdict.detail}")

        # The rejoin: only when this line's last token, edge-stripped, is a
        # non-empty run of comparator characters only.
        if tokens:
            last_stripped = _edge_strip(tokens[-1])
            if last_stripped and all(ch in _COMPARATOR_CHARS for ch in last_stripped):
                successor = _next_line_first_token(lines, line_idx)
                if successor is not None:
                    joined = last_stripped + _edge_strip(successor)
                    verdict = _classify(joined, authority)
                    if verdict is not None:
                        examined = True
                        if not verdict.ok:
                            findings.append(
                                f"{path_label}:{line_no}: Class {verdict.cls} "
                                f"(wrapped across a line break) -- {verdict.detail}"
                            )
                        # Discard-on-failure: verdict is None -> silently
                        # dropped, never reported.

    return _ScanResult(findings=findings, examined=examined)


def _resolve_authority(
    repo_root: Path, ref: str, unit_rel: str, ref_label: str
) -> tuple[VersionRange | None, list[str]]:
    """The one range `.mcp.json` authoritatively pins for `DEPENDENCY_PACKAGE`
    at `ref`, or a list of findings explaining why none could be resolved.
    Delegates entirely to `plugin_release_lib.mcp_dependency_shape_findings`
    (the same precondition the two release-time guards already use) rather
    than re-validating the manifest's shape here -- a second reading of
    `.mcp.json`'s structure is exactly the second grammar this check exists
    to avoid.
    """
    shape_findings = mcp_dependency_shape_findings(repo_root, ref, unit_rel, package=DEPENDENCY_PACKAGE)
    if shape_findings:
        return None, [
            f"{unit_rel}/{MCP_MANIFEST_REL} at {ref_label} does not carry one canonical "
            f"{DEPENDENCY_PACKAGE} specifier for this check to compare prose against: {finding}"
            for finding in shape_findings
        ]

    from plugin_release_lib import parse_manifest_shape

    manifest, _ = parse_manifest_shape(repo_root, ref, unit_rel)
    assert manifest is not None
    for server in manifest.servers:
        range_text = find_dependency_arg(server.args, DEPENDENCY_PACKAGE)
        if range_text is not None:
            return VersionRange.parse(range_text), []
    # Unreachable if mcp_dependency_shape_findings above returned clean --
    # that precondition already requires exactly one such argument to exist.
    return None, [f"{unit_rel}/{MCP_MANIFEST_REL} at {ref_label}: no {DEPENDENCY_PACKAGE} specifier found."]


def _resolve_working_tree_ref(repo_root: Path) -> tuple[str | None, str | None]:
    """A commit-ish naming a tree that is exactly the working tree's
    current tracked, git-indexable content -- the index plus any unstaged
    edits, layered on `HEAD` -- so `--working-tree` mode can reuse every
    git-ref-based reader in this module and in `plugin_release_lib`
    UNCHANGED, rather than needing a second, filesystem-reading code path
    that could drift from the ref-based one.

    **This is the tracked, git-indexable snapshot, not "the bytes on disk"
    in general.** `git stash create` builds it from the index and git's own
    diffing machinery, which is not the same thing as the filesystem in
    several ordinary states: a genuinely untracked file is omitted (see
    below); a staged deletion whose path has since been recreated
    untracked is omitted; clean/smudge filters and CRLF conversion mean the
    blob is the CLEANED form a `.gitattributes` rule produces, not the raw
    bytes on disk; `skip-worktree` and sparse-checkout paths may not
    reflect disk at all; and a dirty submodule's own uncommitted state is
    never captured, only whatever commit the gitlink already names. None of
    that is a defect here -- this check's subject is tracked, git-indexable
    content to begin with -- but the docstring and every help string that
    describes this mode say exactly that, not "on disk", which overclaims.

    Built via `git stash create`, a plumbing command that WRITES the
    (blob/tree/commit) objects for the commit it returns -- it is not a
    read-only operation on the object store -- but does not touch the
    working tree or the index, and does not record the commit anywhere
    reachable: no stash-list entry, no ref update. The objects it writes
    are dangling and unreferenced from the moment the command returns,
    exactly like any other object git writes and then leaves for its own
    garbage collector; nothing here or later reads them back except via
    the SHA this function returns.

    Returns `(ref, None)` on success -- `ref` is the stash-create commit, or
    `"HEAD"` when `git stash create` succeeds with NO output at all (the
    working tree carries no uncommitted change to a tracked file), which is
    a legitimate clean-tree result, not a failure. Returns `(None, error)`
    when `git stash create` itself EXITS NON-ZERO -- an unresolved merge
    (unmerged paths make `git stash create` refuse outright, verified
    empirically), an index/filter error, or anything else stash create
    itself refuses on. Folding a non-zero exit into the same "fall back to
    HEAD" branch a clean tree takes would be exactly the failure this whole
    check exists against: reporting on a commit other than the one it
    claims to be checking, in green. The caller must refuse outright on the
    `(None, error)` case rather than silently trying `HEAD` itself.

    This does not see a genuinely UNTRACKED file (`git stash create` has no
    `--include-untracked` option the way `git stash push` does) -- but this
    check's subject is `git ls-files`-derived to begin with, so a file that
    has not even been staged was never in scope in committed-ref mode
    either; the working tree at least sees it once `git add`ed.
    """
    result = subprocess.run(
        ["git", "stash", "create"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip() or "no error output"
        return None, f"`git stash create` exited {result.returncode}: {stderr}"
    sha = result.stdout.strip()
    return (sha if sha else "HEAD"), None


def verify(repo_root: Path, unit_dir: Path, ref: str, ref_label: str | None = None) -> int:
    unit_rel = unit_relative_path(repo_root, unit_dir)
    ref_label = ref_label if ref_label is not None else ref

    authority, authority_findings = _resolve_authority(repo_root, ref, unit_rel, ref_label)
    if authority is None:
        print(
            f"readme-range guard: REFUSED -- {unit_rel}'s authoritative range could not be "
            f"established at {ref_label}:",
            file=sys.stderr,
        )
        for finding in authority_findings:
            print(f"  - {finding}", file=sys.stderr)
        return 1

    entries = list_tracked_entries_at(repo_root, ref, unit_rel)
    excluded = {f"{unit_rel}/{MCP_MANIFEST_REL}", f"{unit_rel}/{CHANGELOG_REL}"}

    findings: list[str] = []
    any_examined = False

    for path, git_type in sorted(entries):
        if path in excluded:
            continue
        if git_type != "blob":
            # The type is read from the TREE ENTRY itself, not inferred
            # from a read failure -- a gitlink whose target commit happens
            # to be resolvable in this repository's own object store would
            # otherwise have `git show` SUCCEED and print that commit's log
            # entry and diff as if it were the path's own content, which
            # decodes as valid UTF-8 and would be scanned as prose. This is
            # a surface the check cannot examine as text at all, reported
            # as such rather than silently skipped or wrongly scanned.
            findings.append(f"{path}: a tracked {git_type!r} entry, not a regular file; this check could not examine it.")
            continue
        raw = read_bytes_at(repo_root, ref, path)
        if raw is None:
            # A tracked blob `list_tracked_entries_at` just reported that
            # cannot actually be read (an ordinary git read failure, not a
            # type mismatch -- that case is handled above). This is a
            # surface the check could not examine, not a path to skip in
            # silence: reporting an unscanned surface and still exiting
            # zero has blessed what it did not examine, exactly the failure
            # the invalid-UTF-8 case below exists to avoid.
            findings.append(f"{path}: could not be read at {ref_label} as a blob; this check could not examine it.")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            findings.append(f"{path}: not valid UTF-8 ({exc}); this check could not read it.")
            continue
        lines = text.split("\n")
        result = _scan_lines(path, lines, authority)
        findings.extend(result.findings)
        any_examined = any_examined or result.examined

    # The non-vacuity rule is independent of whatever else was found -- a
    # check whose subject disappeared is not a check REGARDLESS of whether
    # some other, unrelated finding (an unreadable path, say) also fired in
    # the same run. Checked unconditionally, not only when `findings` is
    # otherwise empty.
    if not any_examined:
        findings.append(
            f"{unit_rel}: no restatement of the Engrava version line was found at all (no Class "
            "A, B or C occurrence, and no unpinned `uvx --from` argument) -- a check whose "
            "subject disappears is not a check."
        )

    if findings:
        print(
            f"readme-range guard: REFUSED -- {len(findings)} finding(s) in {unit_rel} at {ref_label} "
            f"(authoritative range: {authority.lower} to {authority.upper}, exclusive):",
            file=sys.stderr,
        )
        for finding in findings:
            print(f"  - {finding}", file=sys.stderr)
        return 1

    print(
        f"readme-range guard: OK -- every restatement of the Engrava version line in {unit_rel} "
        f"at {ref_label} matches .mcp.json's range."
    )
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    verify_parser = subparsers.add_parser(
        "verify", help="Check one unit's tracked prose for a restatement that contradicts .mcp.json."
    )
    verify_parser.add_argument("unit_dir", type=Path)
    verify_parser.add_argument("--repo-root", type=Path, default=None)
    verify_parser.add_argument("--ref", default=None)
    verify_parser.add_argument(
        "--working-tree",
        action="store_true",
        help=(
            "Check the unit's current tracked, git-indexable snapshot (the index plus any "
            "unstaged edits, layered on HEAD) rather than a committed ref. This is what `make "
            "gate` runs, since a gate a contributor runs BEFORE committing must see what is "
            "actually staged or edited, not just the last commit. Mutually exclusive with --ref "
            "(including an explicit --ref HEAD); CI and any audit of a specific commit want "
            "--ref instead."
        ),
    )

    args = parser.parse_args(argv[1:])
    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from(Path.cwd())

    if args.command == "verify":
        if args.working_tree:
            # args.ref defaults to None (not "HEAD") specifically so this
            # can tell "the user did not pass --ref at all" apart from "the
            # user passed --ref HEAD explicitly" -- the two used to be
            # indistinguishable, which meant --working-tree and --ref were
            # advertised as mutually exclusive without the parser ever
            # actually enforcing the "an explicit --ref HEAD" half of that.
            if args.ref is not None:
                parser.error("--working-tree and --ref are mutually exclusive")
            resolved_ref, ref_error = _resolve_working_tree_ref(repo_root)
            if resolved_ref is None:
                print(
                    f"readme-range guard: REFUSED -- could not resolve the working tree's "
                    f"current state: {ref_error}",
                    file=sys.stderr,
                )
                return 1
            return verify(repo_root, args.unit_dir, resolved_ref, ref_label="the working tree")
        return verify(repo_root, args.unit_dir, args.ref if args.ref is not None else "HEAD")

    parser.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
