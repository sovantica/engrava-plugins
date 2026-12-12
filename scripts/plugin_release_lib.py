"""Shared logic for the two release-time version guards.

Both guards read the same three things about a bundle ("unit"): its
`plugin.json`, the root marketplace manifest's entry for it, and its
`.mcp.json`. This module is the one place that knows how to read those
three things, how a Conventional Commit maps to a semver bump, how the two
release-tag shapes pair up, and how a unit's "surface" is filtered out of a
commit range. Neither guard script re-implements any of it -- this is the executable form
of the bundle version scheme this repository follows: each bundle carries
its own semver in its `plugin.json`, a release cuts two git tags at the same
commit (a path-shaped one this repository's guards read, and a name-shaped
one the host's own dependency resolver reads), and the size of a version
bump is governed by the portfolio's Conventional-Commit-to-semver map.

No third-party dependency, so it runs in CI unchanged.

## Scope decisions (narrowings)

Two domains this module used to try to handle in full generality are
deliberately narrowed instead. Both are architecture decisions, not
implementation shortcuts: each removes a whole class of defect by refusing
to support an operation this repository does not need, rather than trying
to make that operation's general case correct.

1. **A plugin is never renamed IN PLACE.** `resolve_baseline` used to
   discover the plugin's historical name at each candidate release's own
   commit, so a rename between releases would still resolve the
   release-tag pairing correctly. That discovery machinery is gone.
   Renaming a bundle changes its install coordinates and forces every user
   to reinstall -- treating it as a routine, guard-mediated release
   operation buys nothing and cost two defects in the discovery logic it
   required. `resolve_baseline` now requires the unit's plugin name to be
   IDENTICAL between the resolved baseline commit and `head_ref`, and
   refuses outright, naming the rename, if it differs. A rename is still
   possible -- it is just not something this guard, or the ordinary release
   procedure, carries out for you.

   **The limit of what this refuses:** the check compares the plugin name
   at one unit directory across two commits -- it refuses a name change
   *within a unit's own release line*, nothing more. Moving the unit to a
   new directory and resetting its version reads, to this guard, as one
   unit's history ending (no baseline found under the old path) and an
   unrelated unit's history beginning (a first release under the new
   path) -- indistinguishable from a genuine delete-plus-add. This is a
   narrower guarantee than "a plugin is never renamed" and the refusal
   message below says so.

2. **One canonical dependency-specifier form.** `VersionRange` used to parse
   an arbitrary comma-separated set of `(>=|<=|>|<|==) VERSION` clauses, in
   any order, with any subset of bounds present, and version numbers of any
   component count. General semver range-set comparison is exactly what
   produced defects around clause ordering, redundant bounds, absent
   bounds and unparseable grammars. This bundle's `.mcp.json` carries
   exactly one dependency specifier, and it has exactly one shape:
   `<package>>=<X.Y[.Z]>,<<Z.W[.V]>` -- one lower bound (inclusive), then
   one upper bound (exclusive), in that order, each a major.minor version
   with an OPTIONAL third (patch) component, nothing else. `VersionRange.parse`
   now requires exactly that shape and refuses (`RangeSyntaxError`) anything
   else, in either the baseline or head specifier, naming the required
   form. A bound with no patch component is treated as patch `0` --
   `>=0.6,<0.7.0` and `>=0.6.0,<0.7` are both canonical, so a release can
   express a patch-precise floor (`>=0.6.1,<0.7`) without losing the fixed
   clause order, bound count, or component-count ceiling this narrowing
   still enforces. Comparison reduces to two `(major, minor, patch)`
   triples, which is small enough to be obviously correct.

   **Validated as a precondition, not a diff.** Whether a specifier is in
   this canonical shape is a property of the specifier itself, checked
   against one ref -- never conditioned on whether it differs from some
   other ref's value, on whether the commit under test carries a breaking
   marker, or on whether a release is the unit's first. See
   `mcp_dependency_shape_findings` below, which every guard, hook and audit
   in this repository's release path calls unconditionally before any of
   those exemptions can apply.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path, PurePosixPath
from typing import Iterator, NoReturn

MARKETPLACE_REL = ".claude-plugin/marketplace.json"
PLUGIN_MANIFEST_REL = ".claude-plugin/plugin.json"
MCP_MANIFEST_REL = ".mcp.json"


class JsonReadError(ValueError):
    """Raised by `strict_json_decode` for anything that keeps a manifest
    from being read as one well-formed, unambiguous JSON document. One
    exception type covers every way this module's decoder is stricter than
    plain `json.loads`, so a caller catches ONE thing, not a different
    exception per failure mode:

    - invalid UTF-8 bytes (including, e.g., UTF-16-encoded input -- not
      valid UTF-8 once it carries the codepoints a BOM or embedded NUL byte
      produces);
    - a document nested deeper than `_MAX_JSON_NESTING_DEPTH`;
    - ordinary invalid JSON syntax;
    - a duplicate object-member name, at ANY nesting level;
    - one of the non-standard `NaN` / `Infinity` / `-Infinity` constants.

    Before this existed, the first two of these reached a caller as an
    uncaught `UnicodeDecodeError` or `RecursionError` -- a traceback, not a
    finding -- because nothing between `git show`'s raw bytes and
    `json.loads` ever decoded or bounded them. See `strict_json_decode`."""


# Generous relative to any real manifest this repository ships (mcpServers ->
# one server -> env -> one value is 3 levels of object nesting; args is a
# flat list of strings) and small enough to sit well under CPython's default
# recursion limit even accounting for the extra stack frames each level's
# `object_pairs_hook`/hook-driven parsing adds -- so an adversarial,
# 10,000-level-deep document is refused by the cheap linear pre-scan below,
# BEFORE `json.loads` ever runs, rather than by whatever `RecursionError` (or
# C-accelerated-scanner-specific ceiling) CPython's own json module happens
# to raise partway through -- an implementation detail this module does not
# want to depend on.
_MAX_JSON_NESTING_DEPTH = 100


def _exceeds_max_json_nesting_depth(text: str, max_depth: int) -> bool:
    """True if `text` ever nests `{`/`[` more than `max_depth` deep, counting
    only structural brackets -- ones OUTSIDE a JSON string. A simple
    character-by-character scan that tracks "am I inside a string" (toggled
    on an unescaped `"`) and "is the next character escaped" (toggled on an
    odd run of `\\`), so a bracket character that is merely part of a string
    VALUE (`"env": {"NOTE": "[bracketed]"}`) is not miscounted as nesting.
    This does not itself validate that `text` is well-formed JSON -- an
    unterminated string or a stray bracket is left for `json.loads` to
    reject on its own -- it only needs to bound depth cheaply enough to run
    before that call, so a 10,000-level-deep input never reaches it at all.
    """
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                return True
        elif ch in "}]":
            depth -= 1
    return False


def _reject_json_constant(constant: str) -> NoReturn:
    """`json.loads`'s `parse_constant` hook: called instead of a normal value
    whenever the input carries one of the non-standard tokens `NaN`,
    `Infinity` or `-Infinity`, which Python's decoder accepts by default even
    though none of them is valid JSON (RFC 8259 defines numbers as decimal
    digits only -- no such tokens). Raises `JsonReadError` directly (NOT
    `json.JSONDecodeError` -- see `strict_json_decode`, which lets this
    propagate rather than re-wrapping it) so a manifest carrying one is
    refused as invalid JSON, the same finding an unparseable manifest
    already produces, rather than silently decoding to a Python `float`
    that the rest of this module's shape checks were never written to
    expect (an unchecked field such as `command`'s or an `env` value's --
    nothing here validates those are strings -- would carry the resulting
    `nan`/`inf` straight through to a successful release)."""
    raise JsonReadError(f"not valid JSON ({constant!r} is a non-standard constant)")


def _reject_duplicate_object_names(pairs: list[tuple[str, object]]) -> dict:
    """`json.loads`'s `object_pairs_hook`: called once for every JSON object
    literal `json.loads` parses, ANYWHERE in the document -- the document
    root, a nested `mcpServers` entry, one server's own object, an object
    sitting inside a list element -- each call gets only the (name, value)
    pairs belonging to that ONE `{...}`, bottom-up (an inner object's hook
    call happens before its parent's).

    Plain `json.loads` builds a dict from `pairs` with LAST-NAME-WINS
    semantics: `json.loads('{"a": 1, "a": 2}')` silently returns `{'a': 2}`,
    with no error and no trace that `"a"` was ever declared twice. That is
    exactly what let an invalid value hide behind a syntactically later,
    valid-looking duplicate of the same key -- an invalid `mcpServers`
    shadowed by a second, valid-looking one; an invalid server entry
    shadowed the same way; an invalid `plugin.json` `version` shadowed by a
    second, valid-looking one -- and reach a disposable remote, because
    nothing downstream of `json.loads` ever sees the first (discarded)
    value at all, only the winner.

    Refusing here, rather than downstream, catches a duplicate at EVERY
    nesting level in one place: this hook fires for every object literal
    `json.loads` parses, so a duplicate `mcpServers` key at the document
    root, a duplicate server key inside `mcpServers`, and a duplicate `args`
    (or any other) key inside one server's own object are all the SAME
    finding here, not three separately-implemented checks.
    """
    seen: set[str] = set()
    for key, _ in pairs:
        if key in seen:
            raise JsonReadError(f"not valid JSON (duplicate object key {key!r})")
        seen.add(key)
    return dict(pairs)


def strict_json_decode(data: bytes) -> object:
    """The one strict JSON decoder every manifest read on this repository's
    release path goes through -- `read_json_at`, `parse_manifest_shape` (for
    `.mcp.json`), `.githooks/pre-push`'s own manifest resolution, and
    `check_marketplace_no_version.py`'s live marketplace read. A caller
    catches exactly one exception type, `JsonReadError`, for every one of:

    - invalid UTF-8 (`data.decode("utf-8")` is strict -- no `errors=`
      override, so UTF-16-encoded input, which carries byte sequences that
      are not valid UTF-8, is refused here rather than decoding to mojibake
      `json.loads` would then fail on for an unrelated, confusing reason);
    - nesting deeper than `_MAX_JSON_NESTING_DEPTH` (checked BEFORE
      `json.loads` ever runs -- see `_exceeds_max_json_nesting_depth`);
    - ordinary invalid JSON syntax (`json.JSONDecodeError`, re-raised as
      `JsonReadError` so this is the only exception type a caller needs to
      catch);
    - a duplicate object-member name at any nesting level
      (`_reject_duplicate_object_names`);
    - a non-standard `NaN`/`Infinity`/`-Infinity` constant
      (`_reject_json_constant`).

    Before this function existed, invalid UTF-8 and excess nesting reached
    a caller as an uncaught `UnicodeDecodeError` / `RecursionError` --
    tracebacks, not findings -- and `plugin.json` / the marketplace manifest
    were decoded with plain `json.loads` (no `object_pairs_hook`, no
    `parse_constant`), so a duplicate key or a NaN in either passed
    silently. This is the root-cause fix: ONE decoder, used everywhere a
    manifest is read on a release path, rather than strictness living only
    in `parse_manifest_shape` for `.mcp.json`.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise JsonReadError(f"not valid UTF-8 ({exc})") from None

    if _exceeds_max_json_nesting_depth(text, _MAX_JSON_NESTING_DEPTH):
        raise JsonReadError(
            "exceeds the maximum nesting depth this module accepts "
            f"({_MAX_JSON_NESTING_DEPTH} levels of array/object nesting)"
        )

    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_object_names,
            parse_constant=_reject_json_constant,
        )
    except json.JSONDecodeError as exc:
        raise JsonReadError(f"not valid JSON ({exc})") from None


# ---------------------------------------------------------------------------
# git plumbing
# ---------------------------------------------------------------------------


class GitError(RuntimeError):
    """A git invocation failed. The message is git's own stderr."""


def run_git(repo_root: Path, *args: str) -> str:
    """Run `git <args>` in repo_root and return stdout, stripped.

    Raises GitError with git's stderr on a non-zero exit -- callers that want
    to treat "not found" as a normal outcome (e.g. a path missing at a ref)
    must catch this and inspect the message themselves; git does not give a
    separate exit code for that case.
    """
    result = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise GitError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def repo_root_from(start: Path) -> Path:
    out = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=start,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        raise GitError(out.stderr.strip() or "not a git repository")
    return Path(out.stdout.strip())


def unit_relative_path(repo_root: Path, unit_dir: Path) -> str:
    """The unit directory's path relative to the repo root, POSIX separators.

    This is `<unit>` in the tag shape `<unit>/vX.Y.Z` -- the repository-root-
    relative directory path of the unit's own directory, `/` retained.
    """
    resolved = (repo_root / unit_dir).resolve() if not unit_dir.is_absolute() else unit_dir
    rel = resolved.relative_to(repo_root.resolve())
    return PurePosixPath(rel).as_posix()


def read_bytes_at(repo_root: Path, ref: str, rel_path: str) -> bytes | None:
    """Return the raw bytes of rel_path at ref, or None if it does not exist
    there. Deliberately `text=False` (raw bytes, not `subprocess`'s own
    text-mode decoding): `text=True` would decode `git show`'s stdout using
    the locale's encoding, INSIDE the subprocess call, with no way for a
    caller here to catch a resulting `UnicodeDecodeError` as anything but an
    uncaught exception -- exactly what invalid UTF-8 / UTF-16 input used to
    do. Decoding is `strict_json_decode`'s job now, on the raw bytes this
    returns, so a bad encoding is a `JsonReadError` a caller can turn into a
    finding."""
    result = subprocess.run(
        ["git", "show", f"{ref}:{rel_path}"],
        cwd=repo_root,
        capture_output=True,
        text=False,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout


@dataclass(frozen=True)
class ManifestRead:
    """The result of reading one manifest file, at one ref, through
    `strict_json_decode`. `value` is `None` in the same two cases
    `read_json_at` has always folded together -- the file does not exist at
    `ref`, or it exists and decodes to the JSON literal `null` -- neither is
    distinguished from the other here, matching this module's existing,
    unremarked-on behaviour (`json.loads("null") is None` already collided
    with "absent" once every caller narrows the result down to
    `isinstance(..., dict)` anyway, which every caller in this module does).
    `error` is `strict_json_decode`'s `JsonReadError` message -- set only
    when the file EXISTS but fails strict decoding, so a caller that needs
    to explain WHY nothing came back (see `marketplace_manifest_findings`)
    can, while a caller that only wants "do I have something usable" reads
    `value` alone, exactly like `read_json_at` always has.
    """

    value: object | None
    error: str | None


def read_manifest_at(repo_root: Path, ref: str, rel_path: str) -> ManifestRead:
    raw = read_bytes_at(repo_root, ref, rel_path)
    if raw is None:
        return ManifestRead(None, None)
    try:
        return ManifestRead(strict_json_decode(raw), None)
    except JsonReadError as exc:
        return ManifestRead(None, f"{rel_path} at {ref}: {exc}")


def read_json_at(repo_root: Path, ref: str, rel_path: str) -> object | None:
    """Read rel_path at ref and strictly decode it via `strict_json_decode`
    -- the one decoder every manifest read on this repository's release
    path uses. Returns None if the file does not exist at ref, OR if it
    exists but fails strict decoding for any reason (invalid UTF-8, excess
    nesting, invalid JSON syntax, a duplicate object-member name at any
    level, or a non-standard NaN/Infinity/-Infinity constant) -- folding a
    decode failure into the same None a missing file already produced is
    deliberate: every caller of this function already treats a non-dict/
    None result as "nothing usable to read" and produces its own clear
    refusal from there, so this keeps that contract UNCHANGED while making
    every one of those callers strict for free. A caller that needs the
    SPECIFIC decode failure as its own diagnostic (rather than folding it
    into "unreadable") wants `read_manifest_at` instead.
    """
    return read_manifest_at(repo_root, ref, rel_path).value


def path_exists_at(repo_root: Path, ref: str, rel_path: str) -> bool:
    """True if rel_path exists as a blob (a file, not a directory) at ref.

    A cheap existence check via `git cat-file -e`, used where a caller needs
    to know whether a SPECIFIC FILE is present -- as opposed to
    `list_tree_at`, which lists whatever is one level inside a directory
    regardless of what it is.
    """
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{ref}:{rel_path}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


def list_tree_at(repo_root: Path, ref: str, rel_dir: str) -> list[str]:
    """Names directly inside rel_dir at ref (one level, files and dirs alike).

    Empty list if the directory does not exist at ref -- `git ls-tree` exits 0
    with no output in that case, which is exactly the "not there" signal this
    needs (no separate not-found branch).
    """
    result = subprocess.run(
        ["git", "ls-tree", "--name-only", ref, f"{rel_dir}/"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []
    names = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        names.append(PurePosixPath(line).name)
    return names


_SYMLINK_MODE = "120000"


def list_tracked_entries_at(repo_root: Path, ref: str, rel_dir: str) -> list[tuple[str, str]]:
    """Every tracked `(path, kind)` pair anywhere under rel_dir at ref,
    recursively -- repo-root-relative, POSIX-separated paths, each paired
    with a KIND that is either the git object type `git ls-tree` itself
    reports (`"blob"` for an ordinary file, `"commit"` for a gitlink -- a
    submodule reference, tree mode `160000`), or `"symlink"` -- see below
    for why that one is not the raw git type. `-r` recurses into every
    tree, so a `"tree"` entry never appears here -- only its leaves do.
    Empty list if the directory does not exist at ref, same as
    `list_tree_at`.

    Unlike `list_tree_at` (one level, files and directories alike, names
    only), this is what a caller wants when the unit this checks against is
    "every path git ls-files reports under a directory" -- a subject
    defined by SCANNING the tree rather than by a filename list, so a new
    file added under rel_dir is picked up without this function's caller
    changing at all.

    **A symlink is reported as `"symlink"`, never as `"blob"`.** `git
    ls-tree` reports a symlink as git object type `blob` -- the blob's
    CONTENT is just the link target path as text, so nothing in the type
    field itself distinguishes it from an ordinary file. Only the MODE
    does: `120000` for a symlink, `100644`/`100755` for a real file. A
    caller that read only the type field (as an earlier version of this
    function did) would hand a symlinked path straight to a blob reader,
    which happily returns the TARGET PATH STRING as if it were the file's
    own content -- a `README.md` that is a symlink to `CHANGELOG.md` would
    then have `CHANGELOG.md` (the eight characters) scanned in place of the
    prose a user actually reads. This function reads the MODE, the
    authoritative field, rather than inferring anything from the type or
    from a later read outcome.

    **Read the type from here, not from a read failure.** A caller that
    needs to tell a gitlink apart from an ordinary file must not infer it
    from `read_bytes_at` (`git show <ref>:<path>`) failing: when a
    gitlink's target commit happens to be resolvable in the SUPERPROJECT's
    own object store (a submodule commit that was fetched, or history
    vendored some other way -- verified empirically, not assumed), `git
    show` SUCCEEDS and prints that commit's own log entry and diff as if it
    were the path's content, which decodes as perfectly valid UTF-8 text
    and would be scanned as prose. A read failure is evidence of a path
    that is unreadable or absent; it is not evidence of a gitlink. The type
    (and, for a symlink, the MODE) recorded in the tree entry itself is the
    only correct signal, which is why this exists as its own function
    rather than a flag on `list_tracked_files_at`.
    """
    result = subprocess.run(
        ["git", "ls-tree", "-r", ref, f"{rel_dir}/"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []
    entries: list[tuple[str, str]] = []
    for line in result.stdout.splitlines():
        line = line.strip("\n")
        if not line:
            continue
        meta, sep, path = line.partition("\t")
        if not sep or not path:
            continue
        fields = meta.split()
        if len(fields) >= 2:
            mode, git_type = fields[0], fields[1]
            kind = "symlink" if mode == _SYMLINK_MODE else git_type
            entries.append((path, kind))
    return entries


def list_tracked_files_at(repo_root: Path, ref: str, rel_dir: str) -> list[str]:
    """Every tracked PATH anywhere under rel_dir at ref, regardless of git
    object type -- the path half of `list_tracked_entries_at`'s pairs. A
    caller that needs to tell a gitlink apart from an ordinary file should
    call that function directly instead: see its own docstring for why
    inferring the type from a read failure here would be wrong.
    """
    return [path for path, _ in list_tracked_entries_at(repo_root, ref, rel_dir)]


# ---------------------------------------------------------------------------
# semver
# ---------------------------------------------------------------------------

_SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


@dataclass(frozen=True, order=True)
class Semver:
    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, text: str) -> "Semver":
        """Strict `X.Y.Z`, numeric components only, no leading zeros.

        No prerelease and no build-metadata suffix: this repository's
        version scheme declares only the first release (`0.1.0`) and plain
        `MAJOR.MINOR.PATCH` releases after it, with no prerelease channel, so
        a `-rc.1` or `+build` suffix is refused as malformed for release
        purposes here -- it may be a perfectly valid semver string, just not
        one this guard accepts as a release version.
        """
        match = _SEMVER_RE.match(text.strip())
        if not match:
            raise ValueError(f"{text!r} is not a strict MAJOR.MINOR.PATCH semver")
        return cls(int(match.group(1)), int(match.group(2)), int(match.group(3)))

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


class BumpShape(IntEnum):
    """The shape of the step from one Semver to another, ordered by size."""

    INVALID = -1  # head <= base, or a jump that is not a clean single bump
    PATCH = 0
    MINOR = 1
    MAJOR = 2


def bump_shape(base: Semver, head: Semver) -> BumpShape:
    """Classify head as a canonical single-step bump from base, or INVALID.

    "Canonical" means the usual semver reset rule: a MAJOR bump resets minor
    and patch to zero, a MINOR bump resets patch to zero. A version that is
    merely `> base` without matching one of these three shapes (e.g. jumping
    two minors, or bumping minor without resetting patch) is INVALID -- it is
    not double-counted as some other shape, because none of the map's rows
    describe it.
    """
    if head <= base:
        return BumpShape.INVALID
    if head.major == base.major + 1 and head.minor == 0 and head.patch == 0:
        return BumpShape.MAJOR
    if head.major == base.major and head.minor == base.minor + 1 and head.patch == 0:
        return BumpShape.MINOR
    if head.major == base.major and head.minor == base.minor and head.patch == base.patch + 1:
        return BumpShape.PATCH
    return BumpShape.INVALID


# ---------------------------------------------------------------------------
# Conventional Commit classification -- the portfolio's commit-type-to-semver
# map, as amended for a marked commit of any type and for `revert:`.
# ---------------------------------------------------------------------------

# Mirrors .commitlintrc.js's own patterns exactly, so the guard and the commit
# gate agree on what a marker looks like. Matches only the header's
# type/scope prefix (up to the first colon).
_BREAKING_MARKER_PATTERN = re.compile(r"^[^:]*!:")
_BREAKING_FOOTER_PATTERN = re.compile(r"(^|\n)BREAKING[- ]CHANGE:")
_HEADER_TYPE_PATTERN = re.compile(r"^([a-zA-Z]+)(\([^)]*\))?!?:")


class ReleaseLevel(IntEnum):
    """What a commit -- or a whole range -- demands of the next release."""

    NONE = 0
    PATCH = 1
    MINOR = 2
    MAJOR = 3


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    header: str
    body: str  # everything after the header, footers included

    @property
    def commit_type(self) -> str | None:
        match = _HEADER_TYPE_PATTERN.match(self.header)
        return match.group(1).lower() if match else None

    @property
    def is_marked_breaking(self) -> bool:
        """`!` in the header OR a `BREAKING CHANGE:` footer.

        This guard does not police the repository's `!`-and-footer
        conjunction -- that is `.commitlintrc.js`'s
        `breaking-change-marker-consistency` rule, already enforced and
        mutation-tested at commit time. By the time a commit reaches this
        guard it has already passed that gate, so treating either half as
        sufficient evidence of intent to mark a breaking change is correct
        here, not a laxer reading of the rule.
        """
        return bool(_BREAKING_MARKER_PATTERN.match(self.header)) or bool(
            _BREAKING_FOOTER_PATTERN.search(self.body)
        )


def commit_required_level(commit: CommitInfo) -> ReleaseLevel | None:
    """The release level ONE commit demands, epoch-independent.

    Returns None for a marked commit: whether that is MINOR or MAJOR depends
    on the base version's epoch (pre- or post-1.0.0), which this function
    does not know. Callers resolve None via `resolve_marked_level`.

    Precedence: **the marker outranks the type.** A marked `fix` is not
    lowered to a patch because it is a fix. Checked before the type switch
    below.

    `revert` gets no bump by itself -- a revert is a change to the
    repository, not an announcement to a user; what a user needs is the
    *next* release to describe the resulting state -- unless it itself
    carries a breaking marker, in which case the marker (checked first)
    already wins. Whether an *unreleased* commit's revert cancels out of a
    release calculation entirely is a release-manager judgement about which
    commits belong in the examined range at all, not something this
    per-commit classifier can decide from one commit in isolation; this
    function assumes the caller has already decided which commits are in
    range.
    """
    if commit.is_marked_breaking:
        return None
    ctype = commit.commit_type
    if ctype in ("fix", "perf"):
        return ReleaseLevel.PATCH
    if ctype == "feat":
        return ReleaseLevel.MINOR
    # revert, docs, style, refactor, test, build, ci, chore, and anything
    # else unrecognised: no release.
    return ReleaseLevel.NONE


def resolve_marked_level(base_major: int) -> ReleaseLevel:
    """A commit carrying a breaking marker takes MINOR pre-1.0, MAJOR at or
    above it, regardless of its type -- the marker outranks the type."""
    return ReleaseLevel.MAJOR if base_major >= 1 else ReleaseLevel.MINOR


def required_level_for_range(commits: list[CommitInfo], base_major: int) -> ReleaseLevel:
    """The bump the whole (already unit-filtered) commit range demands."""
    level = ReleaseLevel.NONE
    for commit in commits:
        if commit.is_marked_breaking:
            candidate = resolve_marked_level(base_major)
        else:
            candidate = commit_required_level(commit) or ReleaseLevel.NONE
        if candidate > level:
            level = candidate
    return level


def any_breaking_marker(commits: list[CommitInfo]) -> bool:
    return any(commit.is_marked_breaking for commit in commits)


# ---------------------------------------------------------------------------
# commit range enumeration + unit-surface filtering
# ---------------------------------------------------------------------------

_UNIT_SEP = "\x1e"  # record separator, will not appear in a commit message
_FIELD_SEP = "\x1f"  # unit separator, will not appear in a commit message


def commits_in_range(repo_root: Path, range_spec: str) -> list[CommitInfo]:
    """Every commit reachable in range_spec (e.g. 'TAG..HEAD'), oldest first."""
    out = subprocess.run(
        [
            "git",
            "log",
            "--reverse",
            f"--pretty=format:%H{_FIELD_SEP}%s{_FIELD_SEP}%b{_UNIT_SEP}",
            range_spec,
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        raise GitError(out.stderr.strip() or f"git log {range_spec} failed")
    commits = []
    for record in out.stdout.split(_UNIT_SEP):
        record = record.strip("\n")
        if not record:
            continue
        sha, header, body = record.split(_FIELD_SEP, 2)
        commits.append(CommitInfo(sha=sha, header=header, body=body))
    return commits


def changed_paths(repo_root: Path, sha: str) -> list[str]:
    """Paths this commit's diff touches, relative to repo root, POSIX form."""
    out = subprocess.run(
        ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", sha],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        raise GitError(out.stderr.strip() or f"git diff-tree {sha} failed")
    return [line for line in out.stdout.splitlines() if line.strip()]


def _marketplace_entry(manifest: object, unit_rel: str) -> dict | None:
    if not isinstance(manifest, dict):
        return None
    plugins = manifest.get("plugins", [])
    if not isinstance(plugins, list):
        return None
    wanted = unit_rel if unit_rel.startswith("./") else f"./{unit_rel}"
    for entry in plugins:
        if not isinstance(entry, dict):
            continue
        source = entry.get("source", "")
        normalised = source if source.startswith("./") else f"./{source}"
        if normalised.rstrip("/") == wanted.rstrip("/"):
            return entry
    return None


def _shared_marketplace_fields(manifest: object) -> dict:
    if not isinstance(manifest, dict):
        return {}
    return {key: value for key, value in manifest.items() if key != "plugins"}


def marketplace_manifest_findings(repo_root: Path, head_ref: str, unit_rel: str) -> list[str]:
    """Unconditional precondition: the root marketplace manifest must be
    readable, strictly decode via `strict_json_decode`, be a JSON object,
    and carry an entry that resolves for `unit_rel` -- checked as a
    property of `head_ref` ALONE, the same shape as
    `mcp_dependency_shape_findings` below and for the same reason.

    Before this existed, the marketplace manifest was never validated at
    the tagged release ref by EITHER release path: `.githooks/pre-push` and
    `scripts/audit_release_tag.py` both call only `check_release_version.
    verify`, which never read the marketplace manifest at all, and
    `check_bump_state.verify`'s own `--base-ref`/first-release branches let
    a malformed HEAD marketplace manifest through unexamined whenever they
    returned before `load_state` ever ran. A syntactically invalid
    marketplace manifest -- or one simply missing this unit's own entry --
    passed all three untouched. This is called, unconditionally, from
    `check_release_version.verify` (reaching the hook and the audit, since
    both call only that) AND from `check_bump_state.verify` directly (which
    neither the hook nor the audit ever call), so all four surfaces refuse
    it the same way.
    """
    result = read_manifest_at(repo_root, head_ref, MARKETPLACE_REL)
    if result.error is not None:
        return [result.error]
    if not isinstance(result.value, dict):
        kind = (
            "absent or unreadable"
            if result.value is None
            else f"a {type(result.value).__name__}, not an object"
        )
        return [f"{MARKETPLACE_REL} at {head_ref}: is {kind}."]
    if _marketplace_entry(result.value, unit_rel) is None:
        return [
            f"{MARKETPLACE_REL} at {head_ref}: no entry resolves for {unit_rel!r} in the "
            "`plugins` array."
        ]
    return []


def unit_surface_commits(
    repo_root: Path, commits: list[CommitInfo], unit_rel: str
) -> list[CommitInfo]:
    """Filter commits to this unit's surface.

    A unit's surface is its own directory PLUS its own entry in the root
    marketplace manifest, plus any field the marketplace manifest carries
    outside the `plugins` array (shared top-level state, which belongs to
    every unit it lists). A commit that only touches another unit's
    directory, or only renames another unit's OWN marketplace entry, is
    excluded.
    """
    included = []
    prefix = f"{unit_rel}/"
    for commit in commits:
        paths = changed_paths(repo_root, commit.sha)
        touches_unit_dir = any(path.startswith(prefix) for path in paths)
        touches_marketplace = MARKETPLACE_REL in paths

        include = touches_unit_dir
        if touches_marketplace and not include:
            old_manifest = read_json_at(repo_root, f"{commit.sha}^", MARKETPLACE_REL)
            new_manifest = read_json_at(repo_root, commit.sha, MARKETPLACE_REL)
            if _shared_marketplace_fields(old_manifest) != _shared_marketplace_fields(
                new_manifest
            ):
                include = True
            elif _marketplace_entry(old_manifest, unit_rel) != _marketplace_entry(
                new_manifest, unit_rel
            ):
                include = True

        if include:
            included.append(commit)
    return included


# ---------------------------------------------------------------------------
# release tag resolution + the pairing rule
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TagRef:
    name: str
    version: Semver


def _list_tags_matching(repo_root: Path, glob_pattern: str) -> list[str]:
    out = run_git(repo_root, "tag", "--list", glob_pattern)
    return [line for line in out.splitlines() if line.strip()]


def path_shaped_tags(repo_root: Path, unit_rel: str) -> list[TagRef]:
    """Every `<unit_rel>/vX.Y.Z` tag that parses, highest semver last."""
    refs = []
    for name in _list_tags_matching(repo_root, f"{unit_rel}/v*"):
        version_text = name[len(unit_rel) + 2 :]  # strip "<unit_rel>/v"
        try:
            refs.append(TagRef(name=name, version=Semver.parse(version_text)))
        except ValueError:
            continue
    return sorted(refs, key=lambda ref: ref.version)


def name_shaped_tags(repo_root: Path, plugin_name: str) -> list[TagRef]:
    """Every `<plugin_name>--vX.Y.Z` tag that parses, highest semver last."""
    refs = []
    for name in _list_tags_matching(repo_root, f"{plugin_name}--v*"):
        version_text = name[len(plugin_name) + 3 :]  # strip "<plugin_name>--v"
        try:
            refs.append(TagRef(name=name, version=Semver.parse(version_text)))
        except ValueError:
            continue
    return sorted(refs, key=lambda ref: ref.version)


def peeled_commit(repo_root: Path, tag_name: str) -> str:
    """The commit a tag names, whether the tag is annotated or lightweight.

    `<tag>^{commit}` peels an annotated tag object down to the commit it
    wraps, and is a no-op on a lightweight tag (which already names a
    commit). Comparing this, not the two refs directly, is what the pairing
    rule requires: the host's `claude plugin tag` writes an annotated tag and
    a plain `git tag` writes a lightweight one, so comparing the ref objects
    themselves would report a mismatch on a correctly paired release.
    """
    return run_git(repo_root, "rev-parse", f"{tag_name}^{{commit}}")


@dataclass(frozen=True)
class BaselineOk:
    version: Semver
    commit: str
    path_tag: str
    name_tag: str


@dataclass(frozen=True)
class BaselineNone:
    """No release has ever been tagged for this unit."""


@dataclass(frozen=True)
class BaselineError:
    message: str


BaselineResult = BaselineOk | BaselineNone | BaselineError


def read_plugin_name_at(repo_root: Path, ref: str, unit_rel: str) -> str | None:
    """The plugin's declared `name` at `ref`, or None if unreadable there.

    Returns None on any failure rather than raising: an unreadable manifest
    at some historical or head commit is a normal input to the baseline
    search below (a unit's manifest need not exist at every ref this
    function is asked about), not a fatal error in its own right. Callers
    that need to REQUIRE a name at head validate that separately with their
    own error message.
    """
    manifest = read_json_at(repo_root, ref, f"{unit_rel}/{PLUGIN_MANIFEST_REL}")
    if not isinstance(manifest, dict):
        return None
    name = manifest.get("name")
    return str(name) if name is not None else None


def resolve_baseline(repo_root: Path, unit_rel: str, head_ref: str) -> BaselineResult:
    """Resolve the unit's last release tag, enforcing the pairing rule.

    A release carries two tags at the same commit: the path-shaped
    `<unit>/vX.Y.Z` the guards read, and the name-shaped `<name>--vX.Y.Z` the
    host's dependency resolver reads. This is malformed if either is missing
    for the release the OTHER claims to be, or if the two disagree about
    which commit that release is.

    **Both namespaces are resolved as full version maps**, not "take the
    latest path tag and look for its one name-tag counterpart": the highest
    version across BOTH namespaces must be the fully-paired one, or this
    refuses outright. Falling back to an older, valid pair while a NEWER,
    unpaired tag sits in either namespace would silently treat that older
    pair as the baseline while an ambiguous, half-finished release goes
    unnoticed -- exactly the asymmetry that let an unpaired, newer
    name-shaped tag pass with a stale baseline.

    **The name-shaped namespace is searched under `head_ref`'s OWN name
    only** -- see the module docstring's narrowing 1 (a plugin is never
    renamed in place). This function does not go looking for a historical
    name a release might have been cut under; it requires the plugin's name
    to be the SAME at the resolved baseline commit as it is at `head_ref`,
    and refuses, naming the rename, if it is not. A rename is therefore
    refused here rather than silently resolved under whichever name a past
    release happened to use -- but only a rename WITHIN this unit's own
    directory: moving the unit to a new path and resetting its version is
    not something this function can distinguish from one unit's history
    ending and a different unit's beginning, and it does not try to.

    **A tag pointing at the exact commit `head_ref` names is excluded**
    entirely: a baseline is, by definition, a release PRIOR to the one
    under test. The documented release procedure runs `verify` before
    cutting either tag, so this exclusion is a no-op there -- but this same
    function backs a `pre-push` hook that gates the PUSH of tags already cut
    locally, at which point both of the release-under-test's own tags
    already exist and would otherwise be found as "the newest pair" and
    compared against itself.
    """
    head_commit = run_git(repo_root, "rev-parse", f"{head_ref}^{{commit}}")
    head_name = read_plugin_name_at(repo_root, head_ref, unit_rel)

    path_tags: dict[Semver, TagRef] = {}
    for tag in path_shaped_tags(repo_root, unit_rel):
        if peeled_commit(repo_root, tag.name) == head_commit:
            continue
        path_tags[tag.version] = tag

    name_tags: dict[Semver, TagRef] = {}
    if head_name:
        for tag in name_shaped_tags(repo_root, head_name):
            if peeled_commit(repo_root, tag.name) == head_commit:
                continue
            name_tags[tag.version] = tag

    if not path_tags and not name_tags:
        return BaselineNone()

    top = max(set(path_tags) | set(name_tags))
    path_tag = path_tags.get(top)
    name_tag = name_tags.get(top)

    if path_tag is None:
        assert name_tag is not None
        return BaselineError(
            f"{name_tag.name} exists with no matching {unit_rel}/v{top} tag. A release must cut "
            "both the path-shaped tag this repository's guards read and the name-shaped tag the "
            "host's dependency resolver reads."
        )

    baseline_commit = peeled_commit(repo_root, path_tag.name)
    baseline_name = read_plugin_name_at(repo_root, baseline_commit, unit_rel)
    if baseline_name != head_name:
        return BaselineError(
            f"{unit_rel}'s plugin name at its last release ({path_tag.name}) was "
            f"{baseline_name!r}; it is {head_name!r} at {head_ref}. Renaming a plugin bundle IN "
            "PLACE (same unit directory, new declared name) is not a supported release path -- "
            "it changes install coordinates and forces every user to reinstall. Handle a rename "
            "as a deliberate, separate operation; this guard does not resolve a release baseline "
            "across one. This refuses a rename within this unit's own release line only -- moving "
            "the unit to a new directory and resetting its version is not something this check "
            "can see; it reads as an unrelated unit's first release, not a rename."
        )

    if name_tag is None:
        return BaselineError(
            f"{path_tag.name} exists with no matching {head_name}--v{top} tag. This is "
            "the state reached by running `claude plugin tag` on its own -- it writes only the "
            "name-shaped tag. Cut the path-shaped tag at the same commit before this counts as "
            "a release."
        )

    name_commit = peeled_commit(repo_root, name_tag.name)
    if baseline_commit != name_commit:
        return BaselineError(
            f"{path_tag.name} and {name_tag.name} point at different commits "
            f"({baseline_commit} vs {name_commit}). The two tags a release cuts must name the "
            "same release; a divergent pair means the two namespaces disagree about what was "
            "released."
        )

    return BaselineOk(
        version=top,
        commit=baseline_commit,
        path_tag=path_tag.name,
        name_tag=name_tag.name,
    )


# ---------------------------------------------------------------------------
# dependency-specifier comparison (guard 2, arm 2) + the canonical-shape
# precondition every release path validates unconditionally (see below).
#
# SCOPE DECISION -- narrowing 2 (see the module docstring): this repository
# does not parse general semver range-set grammar. This bundle's
# `.mcp.json` carries exactly one dependency specifier, and it always has
# exactly one shape: `<package>>=<X.Y[.Z]>,<<Z.W[.V]>` -- one lower bound
# (inclusive), then one upper bound (exclusive), in that order, each a
# major.minor version with an OPTIONAL third (patch) component. Anything
# else -- reordered clauses, a redundant or missing bound, `<=`/`>`/`==`, a
# version with more than three components -- is refused rather than
# interpreted, in EITHER the baseline or head specifier. Comparison then
# reduces to two `(major, minor, patch)` triples (patch defaults to 0 where
# a bound omits it), which needs no open-ended-bound handling: both bounds
# are always present, so there is no "absent bound" case to reason about.
# ---------------------------------------------------------------------------


class RangeSyntaxError(ValueError):
    """A dependency specifier is not this bundle's one required shape.

    Raised rather than trying to interpret it some other way: a specifier
    that does not match `>=X.Y[.Z],<Z.W[.V]` exactly must not be treated as
    equivalent to some canonical form, or as if the unrecognised portion
    were absent -- either would silently change what the specifier is read
    to admit. A caller that reaches this must fail CLOSED -- treat the
    change as breaking -- rather than let an uninterpretable specifier
    through as compatible.
    """


# The one required shape, anchored at both ends: `>=X.Y,<Z.W`, with an
# OPTIONAL third (patch) component on either bound -- nothing more and
# nothing less. Reordering the two clauses, repeating one, or adding a
# third clause all fail this pattern outright: there is nowhere else for
# the extra text to go inside an anchored, fully-consumed match.
_CANONICAL_RANGE_RE = re.compile(
    r"^>=([0-9]+)\.([0-9]+)(?:\.([0-9]+))?,<([0-9]+)\.([0-9]+)(?:\.([0-9]+))?$"
)


@dataclass(frozen=True)
class VersionRange:
    """This bundle's one supported dependency-specifier shape.

    `lower` is the inclusive floor, `upper` is the exclusive ceiling, each a
    `(major, minor, patch)` triple. Both are always present -- see
    narrowing 2. `patch` is `0` where the specifier's bound omitted it, so
    `>=0.6,<0.7` and `>=0.6.0,<0.7.0` compare identically, while
    `>=0.6.1,<0.7` expresses a patch-precise floor the two-component-only
    form could not. `lower` is always STRICTLY below `upper` -- see `parse`.
    """

    lower: tuple[int, int, int]
    upper: tuple[int, int, int]

    @classmethod
    def parse(cls, text: str) -> "VersionRange":
        """Parse the required `>=X.Y[.Z],<Z.W[.V]` shape, or raise RangeSyntaxError.

        Anything not matching this exact shape -- clauses in the other
        order, a missing bound, an extra clause, a disallowed operator, a
        fourth version component, or incidental surrounding whitespace -- is
        refused outright. Matched against `text` AS GIVEN -- this does NOT
        `.strip()` first, because a check advertised as exact must not
        silently admit a value that differs from the canonical shape only
        by leading or trailing whitespace. See RangeSyntaxError and the
        module-level scope decision above for why.

        The interval must also be NON-EMPTY: `lower` strictly below `upper`.
        Nothing in the regex shape itself rules out `>=0.7.1,<0.7` (a lower
        bound at or above the upper one) -- that is two syntactically valid
        version numbers in the right positions, admitting zero versions
        between them. An interval that can never match a real version is
        not a usable range, so this is refused here, at the one place both
        bounds are already parsed as comparable triples, rather than left
        for a caller to notice (or not) later.
        """
        match = _CANONICAL_RANGE_RE.match(text)
        if not match:
            raise RangeSyntaxError(
                f"{text!r} is not this bundle's required dependency-specifier shape "
                "'>=X.Y[.Z],<Z.W[.V]' -- exactly one lower bound then one upper bound, in "
                "that order, major.minor version numbers with an optional patch component, "
                "no other clauses, no surrounding whitespace."
            )
        lower = (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))
        upper = (int(match.group(4)), int(match.group(5)), int(match.group(6) or 0))
        if lower >= upper:
            raise RangeSyntaxError(
                f"{text!r} has a lower bound ({'.'.join(map(str, lower))}) that is not "
                f"strictly below its upper bound ({'.'.join(map(str, upper))}) -- an empty or "
                "inverted interval admits no version at all, so it is refused rather than "
                "accepted as a canonical (if useless) range."
            )
        return cls(lower, upper)


def range_is_subset(inner: VersionRange, outer: VersionRange) -> bool:
    """True if every version `inner`'s `[lower, upper)` admits, `outer`'s does too.

    Used as `range_is_subset(old, new)`: the old range admits nothing the
    new one does not -- widened, unchanged, or a proper superset, all
    compatible; anything else (narrowed on either side, or shifted) is not.
    Since narrowing 2 fixes both bounds to always be present, this is a
    direct comparison of two `(major, minor, patch)` triples on each side --
    no "absent bound" case, and no version-tuple padding, to reason about.
    """
    return inner.lower >= outer.lower and inner.upper <= outer.upper


# Matches `<package><anything that could not itself continue a package
# name>`, splitting at the FIRST character outside a package name's
# character set -- not at one of a handful of recognised operators. A
# version-range attempt using an operator this module does not support
# (`~=`, `!=`, or anything else) must still be recognised as THE dependency
# specifier for `package`, so it reaches `VersionRange.parse` and fails as
# malformed; it must not be invisible to `find_dependency_arg` /
# `is_dependency_arg` / `dependency_arg_count` merely because its operator
# is not one of the few this module names -- that is exactly how an
# unrecognised leading operator used to be classified as "no specifier
# present" here instead of "a malformed one".
#
# `re.DOTALL` -- without it, `.` does not match `\n`, so an argument
# carrying an embedded newline anywhere after the package name (e.g.
# `"engrava-mcp>=0.6,\n<0.7"`) could not be matched to the end of the
# string at all: the regex would fail outright, `match` would be `None`,
# and every caller here (`find_dependency_arg`, `is_dependency_arg`,
# `dependency_arg_count`, and `mcp_dependency_shape_findings` below) would
# read that as "no specifier present" -- recognition failing OPEN on the
# one input a real JSON string value can carry that this character class
# cannot. `re.DOTALL` closes it: the tail after the package name is
# matched literally, embedded newlines included, so a newline can only ever
# appear INSIDE a recognised (and then malformed-or-not) specifier, never
# make the whole argument invisible to recognition.
_DEPENDENCY_ARG_PATTERN = re.compile(r"^([A-Za-z0-9_.-]+?)([^A-Za-z0-9_.-].*)$", re.DOTALL)


def find_dependency_arg(args: list[str], package: str) -> str | None:
    """The version-range PORTION of the one arg declaring package's range, if any.

    E.g. for `"engrava-mcp>=0.6,<0.7"` this returns `">=0.6,<0.7"`, not the
    whole argument string -- callers that need to exclude the whole argument
    from a general comparison want `is_dependency_arg`, not this.
    """
    for arg in args:
        match = _DEPENDENCY_ARG_PATTERN.match(arg)
        if match and match.group(1) == package:
            return match.group(2)
    return None


def is_dependency_arg(arg: str, package: str) -> bool:
    """True if arg is THE WHOLE argument declaring package's version range."""
    match = _DEPENDENCY_ARG_PATTERN.match(arg)
    return bool(match and match.group(1) == package)


def dependency_arg_count(args: list[str], package: str) -> int:
    """How many args in `args` declare package's dependency specifier at all.

    `find_dependency_arg` returns THE match, singular, which silently
    collapses "zero" and "more than one" into the same `None`/first-match
    outcome. A caller that needs to know whether the specifier's PRESENCE
    itself changed -- added, removed, or duplicated -- between two arg
    lists wants this count, not that lookup.
    """
    return sum(1 for arg in args if is_dependency_arg(arg, package))


# `[extras]` immediately after a package name, e.g. `engrava[embeddings-openai]`.
# `.mcp.json`'s own dependency specifier NEVER carries this (narrowing 2's
# canonical shape has no room for it), so `_DEPENDENCY_ARG_PATTERN` above has
# no reason to know about it. A README's runnable `uvx --from` example does
# carry it, though (`engrava[embeddings-ollama]>=0.6,<0.7`), and a check
# reading prose for a restatement of that same specifier needs to recognise
# the identical package name under an extras suffix -- see
# `find_dependency_arg_with_extras` below, which is what that check calls
# instead of matching the brackets itself: parsing "what comes after a
# package name" is this module's job in exactly one place, extras included,
# so a second, local regex for it never has the chance to disagree with this
# one.
_EXTRAS_SUFFIX_RE = re.compile(r"^\[[^\[\]]*\](.*)$", re.DOTALL)


def find_dependency_arg_with_extras(candidate: str, package: str) -> str | None:
    """Like `find_dependency_arg`, but for a SINGLE candidate string, and
    recognising an optional `[extras]` suffix immediately after the package
    name before the version-range portion begins.

    Returns the version-range portion following `package` (and its optional
    `[extras]` suffix), or `None` if `candidate` does not begin with
    `package` at all -- matched via the same `_DEPENDENCY_ARG_PATTERN` run
    `find_dependency_arg` uses, so the two never disagree about where a
    package name ends.

    `remainder` may be the empty string when `candidate` is `package[extras]`
    with nothing else following -- e.g. `"engrava[embeddings-openai]"`
    against `"engrava"` returns `""`. That is exactly what an unpinned
    install argument looks like once the extras suffix is accounted for;
    that judgement is the caller's, not this function's.

    **`candidate == package` with NO extras and nothing else at all returns
    `None`, not `""`.** `_DEPENDENCY_ARG_PATTERN` requires at least one
    character after the package-name run (it exists to read `.mcp.json`'s
    own argument, which always carries a specifier), so a bare `"engrava"`
    with nothing following it never matches the pattern at all and this
    function reports it the same as "does not begin with `package`". A
    caller that also needs to recognise a bare, un-extra'd, un-specified
    distribution name (e.g. an unpinned `uvx --from engrava` with no
    brackets and no range) has to check for that exact-equality case
    itself, in addition to calling this function -- see
    `check_readme_range_consistency.py`'s `_name_led_match`.
    """
    match = _DEPENDENCY_ARG_PATTERN.match(candidate)
    if match is None or match.group(1) != package:
        return None
    rest = match.group(2)
    extras_match = _EXTRAS_SUFFIX_RE.match(rest)
    return extras_match.group(1) if extras_match else rest


# ---------------------------------------------------------------------------
# the canonical-shape precondition -- the root-cause fix
#
# Canonical dependency-specifier shape used to be validated only as a BRANCH
# inside guard 2's arm 2, reached only when a value changed between two
# refs. That let a malformed specifier through whenever the branch never
# ran: on a marked-breaking commit and on a first release (guard 2 exempts
# both before it ever reaches arm 2), and when the SAME malformed value sat
# on both sides of a comparison unchanged (arm 2 only parses when the two
# strings differ). Both of this repository's actual release paths -- the
# pre-push hook and the post-push audit -- call guard 1
# (`check_release_version.verify`) only, which never read `.mcp.json` at
# all, so neither of them ran even the branch this used to be.
#
# `mcp_dependency_shape_findings` is the fix: a PRECONDITION, not a branch.
# It reads ONE ref's `.mcp.json` and reports every malformed specifier it
# finds there, with no comparison to any other ref and no dependence on
# whether a marker is present or a baseline exists. Both guard 1 and guard 2
# call this, unconditionally, before either guard's own marker/first-release/
# unchanged-value exemptions can apply -- which is what makes it reachable
# from the pre-push hook and the audit too, since both call guard 1.
#
# THE SHAPE FAILED OPEN. The first cut of this precondition still walked
# `.mcp.json` with `.get()`, `return []`, and `continue` at every nesting
# level -- a missing file, a non-object root, a missing/non-object
# `mcpServers`, a non-object server, a missing/non-list `args`, and a
# non-string `args` element all silently read as "nothing to check here"
# and returned zero findings; invalid JSON was not even caught, so it raised
# an uncaught traceback instead of a diagnostic. That is the same
# fails-open shape this precondition exists to remove from the *argument*
# classifier -- it had simply moved one level up, into the *structure*
# walk. `parse_manifest_shape` below is the fix: it parses `.mcp.json` into
# a validated model ONCE, and every one of those structural deviations is a
# FINDING there, not a skip. Only a server that fully validates (an object,
# with an `args` list, every element of which is a string) is admitted into
# the model `mcp_dependency_shape_findings` then operates on -- by that
# point the shape is fully known, so the multiplicity/canonical-shape
# checks below need no further `.get()` or `continue` of their own.
#
# CARDINALITY IS BUNDLE-WIDE, NOT PER-SERVER. Multiplicity used to be
# enforced per server: exactly one recognised specifier required in EACH
# server that had an `args` list, independent of every other server. That
# gets a multi-server bundle wrong in both directions -- two servers each
# declaring one recognised specifier both individually satisfy "exactly
# one" while the bundle as a whole carries two, and a legitimate, unrelated
# server whose `args` happen not to mention `package` at all is refused for
# "declaring it zero times" even though it was never meant to. The fix
# collects every recognised specifier across EVERY validated server's
# `args` into one bundle-wide list and requires that list to hold exactly
# one entry -- an unrelated server's `args`, and an unrelated argument
# inside a relevant server's own `args`, both simply contribute nothing to
# that list rather than being refused individually. A manifest where NO
# validated server carries an `args` list at all has nothing to require in
# the first place (same as the single-server case before it): this bundle
# is not declaring the dependency through any server, which is a state
# guard 2's own arm 2 (specifier presence/absence) already accounts for --
# not a shape violation this precondition should also raise.
#
# THE TRANSPORT CARVE-OUT WAS NOT A TAGGED UNION. The url-transport
# exclusion above was first implemented as `if "command" not in server and
# "args" not in server: skip` -- a single condition standing in for what is
# actually two independent transports. That let three shapes through as if
# each were a legitimate url-transport server: `{}` (neither `url` nor
# `command`), an `args`-only server with no `command` at all, and a server
# carrying BOTH `url` and `command` (or `url` and `args`). None of the four
# fixtures this predicate needed (`{}`, args-only, url-plus-command,
# url-plus-args) had ever been exercised, and weakening the condition to
# `if "command" not in server: skip` -- dropping the `args` half entirely --
# still passed every existing test. `_parse_server_shape` now validates the
# two transports (url; command+args) as an explicit tagged union: url
# present forces command/args both absent, command present forces args
# present as a string list, and anything else (neither tag, or both) is its
# own finding.
#
# `JSON.LOADS` ACCEPTS WHAT IS NOT JSON. Python's decoder accepts the
# non-standard tokens `NaN`, `Infinity` and `-Infinity` by default --
# `json.loads('{"a": NaN}')` returns `{'a': nan}` without error, even though
# RFC 8259 defines a JSON number as decimal digits only. None of this
# module's shape checks validate the TYPE of every field (`command`'s value,
# an `env` entry's value, and others are never checked beyond presence), so
# a manifest carrying one of these tokens in such a field parsed clean and
# reached a successful release. `parse_manifest_shape` now passes
# `parse_constant=_reject_json_constant` to `json.loads`, which raises
# `JSONDecodeError` for any of the three tokens -- turning it into the same
# "not valid JSON" finding an unparseable manifest already produces, rather
# than a silently-admitted `float`.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _ValidatedServer:
    """One `mcpServers` entry that fully validated: an object, carrying an
    `args` list every element of which is a string. Only servers reaching
    this shape are ever handed to the multiplicity/canonical-shape checks
    below -- a server that does not validate has already produced its own
    finding in `parse_manifest_shape` and contributes nothing further."""

    key: str
    args: list[str]


@dataclass(frozen=True)
class _ParsedMcpManifest:
    """The validated model of one ref's `.mcp.json`: every `mcpServers`
    entry that fully validated. Produced only once the root object and
    `mcpServers` object themselves validate -- see `parse_manifest_shape`."""

    servers: list[_ValidatedServer]


def _validate_env_shape(where: str, ref: str, key: str, server: dict) -> list[str]:
    """`mcpServers.<key>.env`, if present, must be an object mapping to
    STRING values only. `env` values are launched straight into a child
    process's environment -- an unchecked non-string value (a bare `NaN`
    used to reach exactly this field before `strict_json_decode` existed;
    an object, a list, a bool, a number) would reach the installed host
    unexamined. Applies to BOTH transports -- an env var is not specific to
    stdio, so this is called from both branches of `_parse_server_shape`.
    """
    if "env" not in server:
        return []
    env = server["env"]
    if not isinstance(env, dict):
        return [f"{where} at {ref}: mcpServers.{key}.env is a {type(env).__name__}, not an object."]
    return [
        f"{where} at {ref}: mcpServers.{key}.env.{var} is a {type(value).__name__}, not a string."
        for var, value in env.items()
        if not isinstance(value, str)
    ]


def _validate_transport_type_shape(where: str, ref: str, key: str, server: dict, expected: str) -> list[str]:
    """`mcpServers.<key>.type`, if present, must AGREE with the transport
    this server's own `url`/`command` shape already determined --
    `expected` is `"url"` or `"stdio"`, this module's own two-transport
    vocabulary (see `_parse_server_shape`'s docstring on why this repository
    does not model a finer-grained set of transport names). A `type` naming
    the OTHER transport, or any value outside that two-name vocabulary
    entirely, is refused as inconsistent rather than silently accepted or
    silently ignored -- an installed host that reads `type` as
    authoritative would resolve this server under a transport its own
    `url`/`command` fields do not support.
    """
    if "type" not in server:
        return []
    type_value = server["type"]
    if type_value != expected:
        return [
            f"{where} at {ref}: mcpServers.{key}.type is {type_value!r}, which disagrees with "
            f"the transport its url/command shape names ({expected!r})."
        ]
    return []


def _parse_server_shape(
    where: str, ref: str, key: str, server: object
) -> tuple[list[str], "_ValidatedServer | None"]:
    """Validate one `mcpServers.<key>` entry as a TAGGED UNION of exactly two
    transports, returning its own findings and -- only if it fully validates
    -- the model to add it to the bundle under.

    - **url transport**: `url` present, and `command`/`args` both ABSENT.
      `url` must be a non-empty string. A url-transport server never
      carries a package specifier, so once `url`, `env` (see
      `_validate_env_shape`) and `type` (see `_validate_transport_type_shape`)
      all validate, there is nothing further to check; it is excluded from
      the bundle with NO finding.
    - **stdio transport**: `command` present, and must be a non-empty
      string. `args` must ALSO be present, a list, and every element of it
      a string -- each deviation (`args` absent; not a list; an element not
      a string) is its own finding. `env` and `type` are validated the same
      way as for the url transport.
    - **Anything else is a finding, refused outright**: a server naming
      neither transport at all (including `{}`), `args` with no `command`
      (there is no transport for it to belong to), and `url` together with
      `command` and/or `args` (naming both transports at once) are each
      refused rather than silently admitted or silently skipped.

    A prior version of this check treated `command`/`args` as one optional
    pair on an implicit single shape (`if "command" not in server and "args"
    not in server: skip`) -- that let all three of the refused shapes above
    through as if they were the url transport. This is a tagged union of the
    two REAL transports an MCP server entry can name, not one shape with an
    optional field; `check_bump_state`'s own arm 12 already governs a
    server's transport CHANGING between two refs, and duplicating that here
    would just contradict it -- this validates one ref's shape alone.

    A LATER version of this check validated only the tag's PRESENCE, not
    its VALUE -- `"url": null` and an object-valued `"command"` both
    reached the installed host, which rejects both, because nothing here
    checked that `url`/`command` were actually strings (let alone non-empty
    ones), or that `env`'s values were strings, or that a `type` field
    agreed with the transport it sits on. Every one of those is now its own
    finding, checked below.
    """
    if not isinstance(server, dict):
        return [
            f"{where} at {ref}: mcpServers.{key} is a {type(server).__name__}, not an object."
        ], None

    has_url = "url" in server
    has_command = "command" in server
    has_args = "args" in server

    if has_url:
        if has_command or has_args:
            extra = " and ".join(
                name
                for present, name in ((has_command, "`command`"), (has_args, "`args`"))
                if present
            )
            return [
                f"{where} at {ref}: mcpServers.{key} carries `url` together with {extra} -- a "
                "server is exactly one transport (url, or command+args), not both."
            ], None

        url_value = server["url"]
        if not isinstance(url_value, str) or not url_value:
            return [
                f"{where} at {ref}: mcpServers.{key}.url is {url_value!r}, not a non-empty "
                "string."
            ], None

        findings = _validate_env_shape(where, ref, key, server)
        findings.extend(_validate_transport_type_shape(where, ref, key, server, expected="url"))
        return findings, None

    if not has_command:
        return [
            f"{where} at {ref}: mcpServers.{key} carries neither `url` nor `command` -- not a "
            "recognised transport."
        ], None

    command_value = server["command"]
    if not isinstance(command_value, str) or not command_value:
        return [
            f"{where} at {ref}: mcpServers.{key}.command is {command_value!r}, not a non-empty "
            "string."
        ], None

    if not has_args:
        return [f"{where} at {ref}: mcpServers.{key}.args is absent."], None

    args_raw = server["args"]
    if not isinstance(args_raw, list):
        return [
            f"{where} at {ref}: mcpServers.{key}.args is a {type(args_raw).__name__}, not a "
            "list."
        ], None

    non_string_elements = [
        (index, element) for index, element in enumerate(args_raw) if not isinstance(element, str)
    ]
    if non_string_elements:
        return [
            f"{where} at {ref}: mcpServers.{key}.args[{index}] is a "
            f"{type(element).__name__}, not a string."
            for index, element in non_string_elements
        ], None

    findings = _validate_env_shape(where, ref, key, server)
    findings.extend(_validate_transport_type_shape(where, ref, key, server, expected="stdio"))
    if findings:
        return findings, None

    return [], _ValidatedServer(key=key, args=list(args_raw))


def parse_manifest_shape(
    repo_root: Path, ref: str, unit_rel: str
) -> tuple["_ParsedMcpManifest | None", list[str]]:
    """Parse `ref`'s `.mcp.json` into a validated model, plus every
    structural finding along the way.

    Returns `(None, findings)` when the manifest cannot be parsed into a
    model at all -- the file is absent/unreadable, not valid JSON, the root
    is not an object, or `mcpServers` is absent or not an object -- `findings`
    then holds exactly the one finding describing which. Returns
    `(manifest, findings)` once `mcpServers` itself validates: `manifest`
    carries every server entry that ALSO fully validated, and `findings`
    carries one entry per server that did not (see `_parse_server_shape`).
    A caller that gets a non-None manifest back never needs to re-check any
    of this shape itself -- by then it is already known.
    """
    where = f"{unit_rel}/{MCP_MANIFEST_REL}"
    raw = read_bytes_at(repo_root, ref, f"{unit_rel}/{MCP_MANIFEST_REL}")
    if raw is None:
        return None, [f"{where} at {ref}: the file is absent or unreadable at this ref."]

    try:
        root = strict_json_decode(raw)
    except JsonReadError as exc:
        return None, [f"{where} at {ref}: {exc}."]

    if not isinstance(root, dict):
        return None, [f"{where} at {ref}: the root is a {type(root).__name__}, not an object."]

    if "mcpServers" not in root:
        return None, [f"{where} at {ref}: `mcpServers` is absent from the root object."]

    servers_raw = root["mcpServers"]
    if not isinstance(servers_raw, dict):
        return None, [
            f"{where} at {ref}: `mcpServers` is a {type(servers_raw).__name__}, not an object."
        ]

    findings: list[str] = []
    servers: list[_ValidatedServer] = []
    for key, server in servers_raw.items():
        server_findings, validated = _parse_server_shape(where, ref, key, server)
        findings.extend(server_findings)
        if validated is not None:
            servers.append(validated)

    return _ParsedMcpManifest(servers=servers), findings


def mcp_dependency_shape_findings(
    repo_root: Path, ref: str, unit_rel: str, package: str = "engrava-mcp"
) -> list[str]:
    """Every way this unit's `.mcp.json` fails to declare `package`'s
    dependency specifier in the required canonical shape at `ref`, checked
    as a property of `ref` alone -- the root-cause fix for "recognition
    fails open" AND for "the manifest's structure fails open".

    First, `parse_manifest_shape` turns `ref`'s `.mcp.json` into a validated
    model, reporting every structural deviation (missing/unreadable file,
    invalid JSON, a non-object root, a missing/non-object `mcpServers`, a
    non-object server, a missing/non-list `args`, a non-string `args`
    element) as its own finding. If the manifest cannot be parsed into a
    model at all, that finding is everything this function has to report.

    Once the model exists, every argument of every VALIDATED server's
    `args` is classified into exactly one of two outcomes -- there is no
    third, silent case:

      - THE SPECIFIER -- `_DEPENDENCY_ARG_PATTERN` matches (over an embedded
        newline too, whatever the operator after the package name) and the
        matched package-name prefix equals `package` exactly.
      - UNRELATED -- everything else. Says nothing about `package`, and is
        ignored rather than refused -- an unrelated server, or an unrelated
        argument beside a relevant one, does not cost the bundle anything.

    Two more things are each a finding, independently:

    1. **Multiplicity, bundle-wide.** Exactly one argument classified as
       THE SPECIFIER is required across EVERY validated server's `args`
       combined -- not per server (see the module comment above on why
       that got two failure modes wrong at once). Zero and two-or-more are
       both refused here, unconditionally -- not left to a guard's own diff
       logic, which only ever compared a count once other exemptions (a
       breaking marker, a first release, the two refs' values matching) had
       already let the commit through. A bundle where NO validated server
       carries an `args` list at all has nothing to require in the first
       place: this is not a shape violation, just a bundle that declares
       the dependency through no server -- guard 2's own arm 2 already
       accounts for that state on its own terms.
    2. **Shape.** Where exactly one such argument exists bundle-wide, its
       range text must parse as the canonical `>=X.Y[.Z],<Z.W[.V]` shape
       (see the module docstring's narrowing 2) with a non-empty interval --
       `VersionRange.parse` enforces both; a `RangeSyntaxError` here is a
       finding.

    None of this depends on whether some OTHER ref's value differs from it,
    whether the commit under test carries a breaking marker, or whether this
    is the unit's first release. Those are properties of a COMPARISON or a
    RELEASE; this is a property of `ref`'s own specifier.
    """
    where = f"{unit_rel}/{MCP_MANIFEST_REL}"
    manifest, findings = parse_manifest_shape(repo_root, ref, unit_rel)
    if manifest is None:
        return findings

    if not manifest.servers:
        # No validated server carries an `args` list at all -- nothing for
        # this precondition to require. See the module comment above.
        return findings

    candidates: list[tuple[str, str]] = []
    for server in manifest.servers:
        for arg in server.args:
            match = _DEPENDENCY_ARG_PATTERN.match(arg)
            if match is not None and match.group(1) == package:
                candidates.append((server.key, match.group(2)))

    if len(candidates) != 1:
        findings.append(
            f"{where} at {ref}: the bundle declares {package}'s dependency specifier "
            f"{len(candidates)} time(s) across mcpServers ({candidates!r}); exactly one is "
            "required bundle-wide."
        )
        return findings

    server_key, range_text = candidates[0]
    try:
        VersionRange.parse(range_text)
    except RangeSyntaxError as exc:
        findings.append(
            f"{where} at {ref}: mcpServers.{server_key}'s {package} dependency specifier "
            f"{range_text!r} is not the required '>=X.Y[.Z],<Z.W[.V]' shape ({exc})"
        )
    return findings


# ---------------------------------------------------------------------------
# release-tag classification -- the ONE classifier `.githooks/pre-push` and
# `scripts/audit_release_tag.py` both use, so a tag's shape can never mean
# something different on one surface than on the other.
#
# Before this was shared, the hook classified a candidate release tag with
# its OWN shell glob (`*--v[0-9]*.[0-9]*.[0-9]*` / `*/v[0-9]*.[0-9]*.[0-9]*`)
# while the audit used this module's anchored regex. A shell glob's
# `[0-9]*` only anchors the FIRST character as a digit -- the `*` after it
# matches any character at all, digits included -- so an entirely unrelated
# tag like `notes--v1x.2y.3z` matched the hook's glob (and was refused as an
# unresolvable release) even though this regex correctly treats it as not
# release-shaped at all, exactly as the audit already did. Both surfaces now
# call `classify_release_tag` -- the hook via a small Python helper (see
# `.githooks/pre-push`'s own `classify_tag_shape`), not a second shell
# pattern -- so they cannot independently drift about what counts as a
# release-shaped tag again.
# ---------------------------------------------------------------------------

_NAME_SHAPED_TAG_RE = re.compile(r"^(?P<name>.+)--v(?P<version>[0-9]+\.[0-9]+\.[0-9]+)$")
_PATH_SHAPED_TAG_RE = re.compile(r"^(?P<unit>.+)/v(?P<version>[0-9]+\.[0-9]+\.[0-9]+)$")


@dataclass(frozen=True)
class NameShapedTag:
    name: str
    version_text: str


@dataclass(frozen=True)
class PathShapedTag:
    unit_rel: str
    version_text: str


def classify_release_tag(tag_name: str) -> "NameShapedTag | PathShapedTag | None":
    """This repository's two release-tag shapes, matched strictly against a
    literal `X.Y.Z` version -- not merely a substring containing `--v` or
    `/v` somewhere, and not a shell glob's looser character class. `None`
    for anything else: an ordinary, non-release tag is not release-shaped at
    all, a genuine no-op for both callers, not a failure to resolve one.
    """
    match = _NAME_SHAPED_TAG_RE.match(tag_name)
    if match:
        return NameShapedTag(name=match.group("name"), version_text=match.group("version"))
    match = _PATH_SHAPED_TAG_RE.match(tag_name)
    if match:
        return PathShapedTag(unit_rel=match.group("unit"), version_text=match.group("version"))
    return None


# ---------------------------------------------------------------------------
# the host validator (`claude plugin validate --strict`) -- a shared step,
# not a reimplementation of the host's own manifest schema.
#
# Six ways a manifest can be VALID JSON but not the shape the host's own
# installer requires -- a non-string `plugin.json` `description`, a
# non-object `author`, a missing marketplace top-level `name`, a missing
# entry `name`, a scalar entry in `plugins`, and two entries resolving to
# the same unit -- all reach this repository's own guards untouched: none of
# `marketplace_manifest_findings`, `mcp_dependency_shape_findings`, or
# `check_release_version.verify`'s own name/version reads validate the
# SCHEMA of a manifest that is otherwise syntactically valid JSON and
# structurally resolvable for this unit. Re-implementing the host's own
# manifest schema here would repeat a mistake this repository's version-
# scheme decision already reversed once (see this module's own docstring on
# why a parallel classifier drifts): the host ships the authoritative schema
# and updates it as the runtime changes, so this module MATERIALIZES the
# exact commit a release tag names and asks the host's own `claude plugin
# validate --strict` to judge it, rather than asking a second, private
# opinion that can only ever be a stale copy of the real one.
#
# This complements -- and does not replace -- this repository's own guards.
# The host validator has no idea what this repository's version scheme is,
# whether two release tags are correctly paired, or what shape this
# repository's own `engrava-mcp` dependency specifier must take; those stay
# `check_release_version.py`'s and `check_bump_state.py`'s job entirely. All
# this adds is: whatever the host itself would refuse to load, this
# repository refuses to release -- checked against the SAME exact commit a
# release tag names, never against the live working tree, which may hold
# uncommitted or not-yet-pushed changes the tag itself does not carry.
# ---------------------------------------------------------------------------


def claude_cli_available() -> bool:
    """True if the `claude` CLI -- the host whose own `plugin validate
    --strict` this module defers to -- is on PATH.

    Callers decide what "not available" means for THEM, not this function:
    `.githooks/pre-push` refuses the push outright (a release cannot be cut
    without the host validator able to check what it publishes);
    `scripts/audit_release_tag.py` runs its detection-only pass without this
    step and says so loudly, because CI does not install the CLI today.
    Neither policy lives here -- this is only the availability check both
    share.
    """
    return shutil.which("claude") is not None


@contextlib.contextmanager
def materialized_ref(repo_root: Path, ref: str) -> Iterator[Path]:
    """Export `ref`'s full tree to a fresh temporary directory via `git
    archive`, yielding the directory. Cleaned up on exit.

    This is deliberately NOT the live working tree: `ref` is the exact
    commit a release tag names (or is about to name), and the working tree
    can hold uncommitted changes, staged-but-uncommitted manifest edits, or
    -- at `pre-push` time in particular -- other local commits that are not
    part of THIS push at all. Validating anything other than the
    materialized commit would validate a state nobody is actually about to
    release.
    """
    with tempfile.TemporaryDirectory(prefix="engrava-plugins-host-validate-") as tmp:
        tmp_path = Path(tmp)
        archive = subprocess.run(
            ["git", "archive", ref],
            cwd=repo_root,
            capture_output=True,
            check=False,
        )
        if archive.returncode != 0:
            raise GitError(
                archive.stderr.decode(errors="replace").strip() or f"git archive {ref} failed"
            )
        extract = subprocess.run(
            ["tar", "-x", "-C", str(tmp_path)],
            input=archive.stdout,
            capture_output=True,
            check=False,
        )
        if extract.returncode != 0:
            raise GitError(
                extract.stderr.decode(errors="replace").strip()
                or f"extracting the {ref} archive failed"
            )
        yield tmp_path


def host_validator_findings(repo_root: Path, ref: str, unit_rel: str) -> list[str]:
    """Run `claude plugin validate --strict` against the marketplace root
    AND the unit, on a materialized export of `ref` -- one finding per
    surface that fails, carrying the validator's own reported output.

    Caller must have already confirmed `claude_cli_available()` -- this
    function does not check availability itself, so a result from it can
    never be mistaken for "validated and passed" when the CLI is simply
    missing; that distinction matters differently to each caller (see
    `claude_cli_available`'s own docstring) and belongs at the call site,
    not folded into an empty findings list here.
    """
    findings: list[str] = []
    with materialized_ref(repo_root, ref) as export_dir:
        for label, target in (
            ("the marketplace root", export_dir),
            (f"the {unit_rel!r} unit", export_dir / unit_rel),
        ):
            result = subprocess.run(
                ["claude", "plugin", "validate", "--strict", str(target)],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                output = (result.stdout + result.stderr).strip()
                findings.append(
                    f"claude plugin validate --strict on {label} at {ref} "
                    f"(exit {result.returncode}):\n{output}"
                )
    return findings
