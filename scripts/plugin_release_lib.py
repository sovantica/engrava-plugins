"""Shared logic for the release-time guards and the release pull-request checks.

The guards read the same three things about a bundle ("unit"): its
`plugin.json`, the root marketplace manifest's entry for it, and its
`.mcp.json`. This module is the one place that knows how to read those
three things, how a release's size is computed from the commits behind it
(the classifier: net-zero first, then pairwise revert cancellation, then the
size map), how the one release tag of a unit is resolved, and how a unit's
"surface" is filtered out of a commit range. No script re-implements any of
it. It is the executable form of the bundle version scheme this repository
follows: each bundle carries its own semver in its `plugin.json`, a release
is one tag, `<name>--vX.Y.Z`, created by a workflow on the commit of a
release pull request, and the size of a version bump is governed by the
Conventional-Commit-to-semver map below.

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
   release tag correctly. That discovery machinery is gone.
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
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path, PurePosixPath
from typing import Iterator, NoReturn

# A replace ref (`git replace`) would show these checks objects other than the ones
# a push or a merge carries. Every git call of this module, and of every script that
# imports it, reads the real objects.
os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"

RELEASE_NAME = "engrava"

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


def one_line(exc: BaseException) -> str:
    """An error's message on one line: git's stderr can run to several."""
    return " ".join(str(exc).split()) or type(exc).__name__


def exit_on_git_error(main, argv: list[str]) -> int:
    """Run a script's `main(argv)`; a `GitError` that reaches it (a base that
    does not resolve, a file that cannot be read) ends the script with exit 1
    and one line naming the script and git's reason, never a traceback and
    never a pass."""
    try:
        return main(argv)
    except GitError as exc:
        print(f"{Path(argv[0]).name}: refused: {one_line(exc)}", file=sys.stderr)
        return 1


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


def _tree_entry(repo_root: Path, ref: str, rel_path: str) -> list[str] | None:
    """The `[mode, type, oid]` of rel_path's own entry in ref's tree, or None
    when the tree has no entry at that exact path. A ref that does not resolve
    or a tree that cannot be read raises `GitError`."""
    listing = subprocess.run(
        ["git", "ls-tree", "-z", f"{ref}^{{tree}}", "--", rel_path],
        cwd=repo_root,
        capture_output=True,
        text=False,
        check=False,
        env={**os.environ, "GIT_LITERAL_PATHSPECS": "1"},
    )
    if listing.returncode != 0:
        raise GitError(
            f"could not list {rel_path} at {ref}: "
            + (listing.stderr.decode("utf-8", "replace").strip() or f"git ls-tree exited {listing.returncode}")
        )
    for raw in listing.stdout.split(b"\0"):
        meta, sep, path = raw.partition(b"\t")
        if sep and path.decode("utf-8", "surrogateescape") == rel_path:
            return meta.decode("ascii", "replace").split()
    return None


def file_mode_at(repo_root: Path, ref: str, rel_path: str) -> str | None:
    """The mode of rel_path's own entry at ref (`100644`, `100755`, ...), or None
    when ref's tree has no entry there."""
    entry = _tree_entry(repo_root, ref, rel_path)
    return entry[0] if entry else None


def read_bytes_at(repo_root: Path, ref: str, rel_path: str) -> bytes | None:
    """Return the raw bytes of rel_path at ref, or None if it does not exist
    there. Deliberately `text=False` (raw bytes, not `subprocess`'s own
    text-mode decoding): `text=True` would decode the blob using the locale's
    encoding, INSIDE the subprocess call, with no way for a caller here to
    catch a resulting `UnicodeDecodeError` as anything but an uncaught
    exception -- exactly what invalid UTF-8 / UTF-16 input used to do.
    Decoding is `strict_json_decode`'s job now, on the raw bytes this
    returns, so a bad encoding is a `JsonReadError` a caller can turn into a
    finding.

    Absence is decided by the tree, never by a failed read: `git ls-tree`
    with no entry for the path means absent, and None is returned. A ref that
    does not resolve, a tree or blob that cannot be read, or an entry that is
    not a file (a directory or a gitlink) raises `GitError`, so no caller can
    mistake an unreadable file for one that is not there."""
    entry = _tree_entry(repo_root, ref, rel_path)
    if entry is None:
        return None
    if len(entry) != 3 or entry[1] != "blob":
        raise GitError(f"{rel_path} at {ref} is a {entry[1] if len(entry) > 1 else 'malformed'} entry, not a file")
    blob = subprocess.run(
        ["git", "cat-file", "blob", entry[2]],
        cwd=repo_root,
        capture_output=True,
        text=False,
        check=False,
    )
    if blob.returncode != 0:
        raise GitError(
            f"could not read {rel_path} at {ref}: "
            + (blob.stderr.decode("utf-8", "replace").strip() or f"git cat-file exited {blob.returncode}")
        )
    return blob.stdout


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

    Read from the tree entry, used where a caller needs to know whether a
    SPECIFIC FILE is present -- as opposed to `list_tree_at`, which lists
    whatever is one level inside a directory regardless of what it is. A ref or
    tree that cannot be read raises `GitError`; it is never an absent file.
    """
    entry = _tree_entry(repo_root, ref, rel_path)
    return entry is not None and len(entry) == 3 and entry[1] == "blob"


def list_tree_at(repo_root: Path, ref: str, rel_dir: str) -> list[str]:
    """Names directly inside rel_dir at ref (one level, files and dirs alike).

    Empty list if the directory does not exist at ref -- `git ls-tree` exits 0
    with no output in that case, which is exactly the "not there" signal this
    needs (no separate not-found branch). A failed listing raises `GitError`.
    """
    result = subprocess.run(
        ["git", "ls-tree", "-z", "--name-only", ref, f"{rel_dir}/"],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise GitError(f"could not list {rel_dir}/ at {ref}: " + result.stderr.decode("utf-8", "replace").strip())
    names = []
    for entry in result.stdout.split(b"\0"):
        if entry:
            names.append(PurePosixPath(entry.decode("utf-8", "replace")).name)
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
    from a read failure: when a gitlink's target commit happens to be
    resolvable in the SUPERPROJECT's own object store (a submodule commit
    that was fetched, or history vendored some other way -- verified
    empirically, not assumed), `git show <ref>:<path>` SUCCEEDS and prints
    that commit's own log entry and diff as if it were the path's content,
    which decodes as perfectly valid UTF-8 text and would be scanned as
    prose. (`read_bytes_at` refuses any entry that is not a file, so it
    never does this.) A read failure is not evidence of a gitlink. The type
    (and, for a symlink, the MODE) recorded in the tree entry itself is the
    only correct signal, which is why this exists as its own function
    rather than a flag on `list_tracked_files_at`.
    """
    result = subprocess.run(
        ["git", "ls-tree", "-r", "-z", ref, f"{rel_dir}/"],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise GitError(f"could not list {rel_dir}/ at {ref}: " + result.stderr.decode("utf-8", "replace").strip())
    entries: list[tuple[str, str]] = []
    for raw in result.stdout.split(b"\0"):
        line = raw.decode("utf-8", "replace")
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

_SEMVER_RE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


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
        # No whitespace is stripped: a manifest declaring "0.1.0 " declares no
        # version this repository releases.
        match = _SEMVER_RE.fullmatch(text)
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
    """The release level ONE commit that touches the installed surface
    demands, epoch-independent.

    Returns None for a marked commit: whether that is MINOR or MAJOR depends
    on the base version's epoch (pre- or post-1.0.0), which this function
    does not know. Callers resolve None via `resolve_marked_level`.

    Precedence: **the marker outranks the type.** A marked `fix` is not
    lowered to a patch because it is a fix. Checked before the type switch
    below.

    `feat` is minor. Every other type is patch, `docs`, `refactor` and a
    surviving `revert` included: this function is only asked about commits
    that change the installed tree, and a change to the installed tree is a
    change users receive. That narrows the portfolio's own map, which
    releases nothing for those types, for this repository. A commit outside
    the installed surface releases nothing whatever its type, which is
    decided before a commit reaches this function (`unit_surface_commits`).
    Whether a revert cancels the commit it names is decided by
    `cancellation_pairs`, again before this function is asked.
    """
    if commit.is_marked_breaking:
        return None
    if commit.commit_type == "feat":
        return ReleaseLevel.MINOR
    return ReleaseLevel.PATCH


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
        ["git", "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "-z", sha],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if out.returncode != 0:
        raise GitError(out.stderr.decode("utf-8", "replace").strip() or f"git diff-tree {sha} failed")
    return [entry.decode("utf-8", "replace") for entry in out.stdout.split(b"\0") if entry]


def _marketplace_entries(manifest: object, unit_rel: str) -> list[dict]:
    """EVERY entry of the manifest's `plugins` array that resolves to the unit."""
    if not isinstance(manifest, dict):
        return []
    plugins = manifest.get("plugins", [])
    if not isinstance(plugins, list):
        return []
    wanted = unit_rel if unit_rel.startswith("./") else f"./{unit_rel}"
    found = []
    for entry in plugins:
        if not isinstance(entry, dict):
            continue
        source = entry.get("source", "")
        if not isinstance(source, str):
            continue
        normalised = source if source.startswith("./") else f"./{source}"
        if normalised.rstrip("/") == wanted.rstrip("/"):
            found.append(entry)
    return found


def _marketplace_entry(manifest: object, unit_rel: str) -> dict | None:
    """The unit's entry, or None. A manifest with more than one is refused by
    `marketplace_manifest_findings`; here the first stands in, and every
    comparison of the surface uses `_marketplace_entries`, so a second entry
    changes the surface."""
    entries = _marketplace_entries(manifest, unit_rel)
    return entries[0] if entries else None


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
            "absent"
            if result.value is None
            else f"a {type(result.value).__name__}, not an object"
        )
        return [f"{MARKETPLACE_REL} at {head_ref}: is {kind}."]
    entries = _marketplace_entries(result.value, unit_rel)
    if not entries:
        return [
            f"{MARKETPLACE_REL} at {head_ref}: no entry resolves for {unit_rel!r} in the "
            "`plugins` array."
        ]
    if len(entries) > 1:
        return [
            f"{MARKETPLACE_REL} at {head_ref}: {len(entries)} entries resolve for {unit_rel!r} in "
            "the `plugins` array; exactly one is required."
        ]
    findings: list[str] = []
    plugins = result.value.get("plugins")
    names: dict[str, int] = {}
    sources: dict[str, int] = {}
    for entry in plugins if isinstance(plugins, list) else []:
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get("name"), str):
            names[entry["name"]] = names.get(entry["name"], 0) + 1
        source = entry.get("source")
        if isinstance(source, str):
            key = (source if source.startswith("./") else f"./{source}").rstrip("/")
            sources[key] = sources.get(key, 0) + 1
    findings += [
        f"{MARKETPLACE_REL} at {head_ref}: {count} entries are named {name!r}, whatever their source; "
        "a plugin name resolves to one entry"
        for name, count in names.items()
        if count > 1
    ]
    findings += [
        f"{MARKETPLACE_REL} at {head_ref}: {count} entries share the source {source!r}"
        for source, count in sources.items()
        if count > 1
    ]
    return findings


def identity_findings(repo_root: Path, ref: str, unit_rel: str) -> list[str]:
    """The only release is `engrava`: the unit's plugin manifest and its
    marketplace entry must both be named exactly that. Checked at the release
    check and in the version guard, so a consistently renamed first bundle is
    refused before it reaches `main`, not by the tag step after."""
    findings: list[str] = []
    name = read_plugin_name_at(repo_root, ref, unit_rel)
    if name != RELEASE_NAME:
        findings.append(f"{unit_rel}'s plugin manifest is named {name!r} at {ref}; the only release is {RELEASE_NAME!r}")
    entry = _marketplace_entry(read_json_at(repo_root, ref, MARKETPLACE_REL), unit_rel)
    if entry is None or entry.get("name") != RELEASE_NAME:
        findings.append(
            f"{unit_rel}'s marketplace entry is named {entry.get('name') if entry else None!r} at {ref}; the only release is {RELEASE_NAME!r}"
        )
    return findings


def _parent_or_empty_tree(repo_root: Path, sha: str) -> str:
    """The commit's first parent, or the empty tree for a root commit, so the
    state before a root commit reads as "nothing there", not as an error."""
    parents = run_git(repo_root, "rev-list", "--parents", "-n", "1", sha).split()[1:]
    return parents[0] if parents else run_git(repo_root, "hash-object", "-t", "tree", "/dev/null")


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
        touches_attributes = any(_is_attributes_file(path) for path in paths)

        include = touches_unit_dir
        parent = _parent_or_empty_tree(repo_root, commit.sha) if (touches_marketplace or touches_attributes) else ""
        if touches_attributes and not include:
            # A `.gitattributes` anywhere counts only for what git then applies
            # to an installed file.
            include = bool(attribute_differences(repo_root, parent, commit.sha, unit_rel))
        if touches_marketplace and not include:
            before = _entry_of(repo_root, parent, MARKETPLACE_REL)
            after = _entry_of(repo_root, commit.sha, MARKETPLACE_REL)
            # An absent manifest, before or after, is a change of the surface.
            if _entry_mode(before) != _entry_mode(after):
                include = True
        if touches_marketplace and not include:
            old_manifest = read_json_at(repo_root, parent, MARKETPLACE_REL)
            new_manifest = read_json_at(repo_root, commit.sha, MARKETPLACE_REL)
            if _shared_marketplace_fields(old_manifest) != _shared_marketplace_fields(
                new_manifest
            ):
                include = True
            elif _marketplace_entries(old_manifest, unit_rel) != _marketplace_entries(
                new_manifest, unit_rel
            ):
                include = True

        if include:
            included.append(commit)
    return included


# ---------------------------------------------------------------------------
# release tag resolution: one tag per release, `<name>--vX.Y.Z`
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TagRef:
    name: str
    version: Semver


def release_tag_name(plugin_name: str, version: str) -> str:
    """The one tag a release carries. The only place that spells it."""
    return f"{plugin_name}--v{version}"


def _list_tags_matching(repo_root: Path, glob_pattern: str) -> list[str]:
    out = run_git(repo_root, "tag", "--list", glob_pattern)
    return [line for line in out.splitlines() if line.strip()]


def release_tags(repo_root: Path, plugin_name: str) -> list[TagRef]:
    """Every `<plugin_name>--vX.Y.Z` tag that parses, highest semver last."""
    refs = []
    for name in _list_tags_matching(repo_root, f"{plugin_name}--v*"):
        version_text = name[len(plugin_name) + 3 :]  # strip "<plugin_name>--v"
        try:
            refs.append(TagRef(name=name, version=Semver.parse(version_text)))
        except ValueError:
            continue
    return sorted(refs, key=lambda ref: ref.version)


def mistagged(repo_root: Path, unit_rel: str, tag: "TagRef") -> str | None:
    """Why the release tag `tag` does not name the version its commit's manifest
    declares, or None when it does."""
    tag_commit = peeled_commit(repo_root, tag.name)
    tag_manifest = read_json_at(repo_root, tag_commit, f"{unit_rel}/{PLUGIN_MANIFEST_REL}")
    declared = tag_manifest.get("version") if isinstance(tag_manifest, dict) else None
    if declared == str(tag.version):
        return None
    return (
        f"the release tag {tag.name} is on {tag_commit[:12]}, whose manifest declares {declared!r}, not "
        f"{tag.version}: a release tag names the version its commit declares. A tag made by hand in this "
        f"clone is removed with `git tag -d {tag.name}`; then fetch the tags again (git fetch --tags)."
    )


def peeled_commit(repo_root: Path, tag_name: str) -> str:
    """The commit a tag names, whether the tag is annotated or lightweight.

    `<tag>^{commit}` peels an annotated tag object down to the commit it
    wraps, and is a no-op on a lightweight tag (which already names a
    commit).
    """
    return run_git(repo_root, "rev-parse", f"{tag_name}^{{commit}}")


@dataclass(frozen=True)
class BaselineOk:
    version: Semver
    commit: str
    tag: str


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


def resolve_baseline(
    repo_root: Path,
    unit_rel: str,
    head_ref: str,
    exclude_head: bool = False,
    allow_rename: bool = False,
    main_ref: str | None = None,
) -> BaselineResult:
    """The unit's newest release tag: the highest `<name>--vX.Y.Z` there is.

    **The tag namespace is searched under `head_ref`'s OWN plugin name
    first** -- see the module docstring's narrowing 1 (a plugin is never
    renamed in place). A release of this unit under ANOTHER name, or a head
    whose name cannot be read, is a rename: refused with a message naming it,
    unless `allow_rename` is set, which the bump-state guard uses so that it
    can report the rename as the finding it is.

    **With `main_ref`, the baseline comes from the base side only:** a tag
    counts when its commit is on the first-parent line of `main_ref`, whatever
    `head_ref` points at. A tag on the commit the head points at therefore
    still is the baseline: a branch cut from a tagged commit is judged against
    that release. (`exclude_head` is for a caller that audits a tagged commit
    itself.)
    """
    head_commit = run_git(repo_root, "rev-parse", f"{head_ref}^{{commit}}")
    head_name = read_plugin_name_at(repo_root, head_ref, unit_rel)

    on_main_line: set[str] | None = None
    if main_ref is not None:
        on_main_line = set(run_git(repo_root, "rev-list", "--first-parent", main_ref).split())

    def usable(tag_name: str) -> bool:
        commit = peeled_commit(repo_root, tag_name)
        if exclude_head and commit == head_commit:
            return False
        return on_main_line is None or commit in on_main_line

    tags = [t for t in release_tags(repo_root, head_name) if usable(t.name)] if head_name else []
    # A release tag names the version its commit declares. One that does not (a
    # mistaken local tag) is refused wherever it is found, never used to size.
    for tag in tags:
        problem = mistagged(repo_root, unit_rel, tag)
        if problem is not None:
            return BaselineError(problem)
    if tags:
        newest = tags[-1]
        baseline_commit = peeled_commit(repo_root, newest.name)
        baseline_name = read_plugin_name_at(repo_root, baseline_commit, unit_rel)
        if baseline_name == head_name:
            return BaselineOk(version=newest.version, commit=baseline_commit, tag=newest.name)
        renamed_from = newest
    else:
        # No release under this name. A release of the same unit under
        # ANOTHER name is a rename; it must not read as "no release yet".
        others: list[TagRef] = []
        for other in _list_tags_matching(repo_root, "*--v*"):
            shape = classify_release_tag(other)
            if shape is None or shape.name == head_name or not usable(other):
                continue
            other_commit = peeled_commit(repo_root, other)
            if read_plugin_name_at(repo_root, other_commit, unit_rel) == shape.name:
                others.append(TagRef(name=other, version=Semver.parse(shape.version_text)))
        if not others:
            return BaselineNone()
        renamed_from = max(others, key=lambda ref: ref.version)
        baseline_commit = peeled_commit(repo_root, renamed_from.name)
        baseline_name = read_plugin_name_at(repo_root, baseline_commit, unit_rel)

    if allow_rename:
        return BaselineOk(version=renamed_from.version, commit=baseline_commit, tag=renamed_from.name)
    return BaselineError(
        f"{unit_rel}'s plugin name at its last release ({renamed_from.name}) was "
        f"{baseline_name!r}; it is {head_name!r} at {head_ref}. Renaming a plugin bundle IN "
        "PLACE (same unit directory, new declared name) is not a supported release path -- "
        "it changes install coordinates and forces every user to reinstall. Handle a rename "
        "as a deliberate, separate operation; this guard does not resolve a release baseline "
        "across one. This refuses a rename within this unit's own release line only -- moving "
        "the unit to a new directory and resetting its version is not something this check "
        "can see; it reads as an unrelated unit's first release, not a rename."
    )


# ---------------------------------------------------------------------------
# the classifier -- the ONE place a release's size is computed.
#
# The release-version guard, the bump-state guard, `release_prepare.py` and
# the release pull-request check all call `classify_release`, so they cannot
# disagree about a size. It works over the staging branch's own commits since
# `main`, against the unit's newest release tag, in this order:
#
#   1. NET-ZERO FIRST. If the installed surface (the unit's directory, and in
#      the marketplace manifest its shared fields and this unit's entry, as
#      decoded JSON) has no net change since that tag, there is no release,
#      whatever the commits say.
#   2. REVERTS CANCEL PAIRWISE. A `revert:` commit cancels the commit whose
#      full hash its body names, if that commit is in the range and has not
#      itself been cancelled. Reverts are taken NEWEST FIRST, so a revert that
#      is later reverted forms its own pair and the original commit stands.
#      A revert whose body does not name a commit in the one form, or whose
#      named hash is not an ancestor of it (a rebase rewrote the reverted
#      commit), is refused (`stale_revert_problems`): it must be made again. A pair cancels only once git's own revert merge proves the revert the
#      exact inverse of its commit (`unproven_revert_problems`); a revert that
#      fails the proof refuses the classification, so preparation, the
#      bump-state and release-version guards, the pre-push hook and the release
#      check all refuse it alike.
#   3. SIZE. Of the commits that remain and touch the installed surface, a
#      breaking marker is minor below 1.0.0 and major from it, `feat` is
#      minor, and every other type, `docs` and a surviving `revert` included,
#      is patch: a change to the installed tree is a change users receive.
#
# `chore(release)` commits and commits outside the installed surface count
# for nothing. The staging branch is linear and holds squash commits only, so
# every commit read here is final.
# ---------------------------------------------------------------------------

NO_RELEASE_TYPES = ("ci", "docs", "chore", "test", "build", "refactor", "style")

RELEASE_BRANCH_RE = re.compile(r"^release/engrava-v[0-9]+\.[0-9]+\.[0-9]+$")
RELEASE_COMMIT_RE = re.compile(r"^chore\(release\): ([0-9]+\.[0-9]+\.[0-9]+)$")
_REVERT_BODY_RE = re.compile(r"(?m)^This reverts commit ([0-9a-f]{40})\.$")
_ZERO_OBJECT = "0" * 40


def is_release_commit(commit: CommitInfo) -> bool:
    """Whether the HEADER says `chore(release): X.Y.Z`. That says nothing about
    what the commit changes: see `prepare_commit_findings`."""
    return RELEASE_COMMIT_RE.match(commit.header) is not None


def prepare_commit_findings(repo_root: Path, sha: str, unit_rel: str) -> list[str]:
    """Every way a commit that says `chore(release): X.Y.Z` is NOT the commit
    `release_prepare.py` makes. That commit has one parent and changes nothing
    but the `version` member of the unit's `plugin.json` (to X.Y.Z) and the
    unit's CHANGELOG; it may change neither of them (an empty commit). Empty
    for a commit of exactly that shape. A commit that is release-shaped in its
    header only is classified like any other commit: it counts, and it never
    stands in for the release."""
    subject = run_git(repo_root, "log", "-1", "--format=%s", sha)
    match = RELEASE_COMMIT_RE.match(subject)
    if match is None:
        return [f"{sha[:12]} does not say chore(release): X.Y.Z"]
    findings: list[str] = []
    parents = run_git(repo_root, "rev-list", "--parents", "-n", "1", sha).split()[1:]
    if len(parents) != 1:
        return [f"{sha[:12]} has {len(parents)} parents; a release commit has exactly one"]
    manifest_rel = f"{unit_rel}/{PLUGIN_MANIFEST_REL}"
    changelog_rel = f"{unit_rel}/CHANGELOG.md"
    paths = changed_paths(repo_root, sha)
    other = sorted(set(paths) - {manifest_rel, changelog_rel})
    if other:
        findings.append(
            f"{sha[:12]} says chore(release) but changes more than the version and the CHANGELOG: "
            f"{', '.join(other[:5])}"
        )
    if manifest_rel in paths:
        old = read_json_at(repo_root, parents[0], manifest_rel)
        new = read_json_at(repo_root, sha, manifest_rel)
        if not isinstance(old, dict) or not isinstance(new, dict):
            findings.append(f"{sha[:12]} changes {manifest_rel} to or from something that is not a JSON object")
        else:
            if new.get("version") != match.group(1):
                findings.append(f"{sha[:12]} says {match.group(1)} but the manifest declares {new.get('version')!r}")
            if {k: v for k, v in old.items() if k != "version"} != {k: v for k, v in new.items() if k != "version"}:
                findings.append(f"{sha[:12]} changes {manifest_rel} beyond its version member")
        old_mode, new_mode = file_mode_at(repo_root, parents[0], manifest_rel), file_mode_at(repo_root, sha, manifest_rel)
        if old_mode != new_mode:
            findings.append(f"{sha[:12]} changes the file mode of {manifest_rel} ({old_mode} to {new_mode}), not only its version")
    return findings


def reverted_hash(commit: CommitInfo) -> str | None:
    """The full hash a `revert:` commit's body names, or None."""
    match = _REVERT_BODY_RE.search(commit.body)
    return match.group(1) if match else None


_FULL_MAIN_REFS = {"origin/main": "refs/remotes/origin/main", "main": "refs/heads/main"}


def resolve_main_ref(repo_root: Path, explicit: str | None = None) -> str:
    """The full ref of the base: `explicit` if given, else
    `refs/remotes/origin/main` if it exists, else `refs/heads/main`.

    The abbreviations `origin/main` and `main` are never passed on: git resolves
    an abbreviation by trying `refs/tags/` before `refs/remotes/` and
    `refs/heads/`, so an ordinary tag named `origin/main` would stand in for the
    base, and every check built on it (ancestry, the baseline tag search, the
    manifest comparison, the version floor) would agree with each other about
    the wrong commit. An explicit `origin/main` or `main` whose full ref does not
    exist is refused, never passed on as the abbreviation. An explicit full ref
    or a SHA is used as given once it resolves to a commit; one that does not
    is refused."""
    def exists(ref: str) -> bool:
        return subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            cwd=repo_root, capture_output=True, check=False,
        ).returncode == 0

    if explicit:
        full = _FULL_MAIN_REFS.get(explicit)
        if full is None:
            if not exists(explicit):
                raise GitError(f"the base '{explicit}' does not resolve to a commit")
            return explicit
        if not exists(full):
            raise GitError(
                f"{full} does not exist, so the base '{explicit}' cannot be resolved; the abbreviation is never "
                "used in its place (a tag of that name would stand in for it). Fetch it, or pass a full ref or a SHA."
            )
        return full
    for candidate in ("refs/remotes/origin/main", "refs/heads/main"):
        if exists(candidate):
            return candidate
    raise GitError("neither refs/remotes/origin/main nor refs/heads/main exists; pass --main-ref")


def _tree_id(repo_root: Path, ref: str, rel_path: str) -> str | None:
    """The object id of `rel_path` at `ref`, or None when the path is absent. A
    ref that does not resolve is an error, never an absent path."""
    run_git(repo_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{tree}}")
    probe = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{ref}:{rel_path}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    return probe.stdout.strip() if probe.returncode == 0 else None


def _entry_of(repo_root: Path, ref: str, rel_path: str) -> str | None:
    """`<mode> <object>` of one path at a ref, or None: a changed mode with an
    unchanged blob is a change. A ref git cannot read is an error, never an
    absent path."""
    probe = subprocess.run(
        ["git", "ls-tree", ref, "--", rel_path], cwd=repo_root, capture_output=True, text=True, check=False
    )
    if probe.returncode != 0:
        raise GitError(probe.stderr.strip() or f"git ls-tree {ref} -- {rel_path} failed")
    out = probe.stdout.strip()
    if not out:
        return None
    meta, _, _ = out.partition("\t")
    mode, _, rest = meta.partition(" ")
    return f"{mode} {rest.split()[-1]}"


def _entry_mode(entry: str | None) -> str | None:
    """The mode of an `_entry_of` result, or None for an absent path."""
    return entry.split()[0] if entry else None


def _is_attributes_file(path: str) -> bool:
    return path.rpartition("/")[2] == ".gitattributes"


def surface_files(repo_root: Path, ref: str, unit_rel: str) -> list[str]:
    """Every file of the installed surface at ref: each tracked path inside the
    unit, and the marketplace manifest when it is there. A tree that cannot be
    listed is an error, never an empty surface."""
    listing = subprocess.run(
        ["git", "ls-tree", "-r", "-z", "--name-only", f"{ref}^{{tree}}", "--", f"{unit_rel}/", MARKETPLACE_REL],
        cwd=repo_root, capture_output=True, check=False, env={**os.environ, "GIT_LITERAL_PATHSPECS": "1"},
    )
    if listing.returncode != 0:
        raise GitError(f"could not list the installed surface at {ref}: " + listing.stderr.decode("utf-8", "replace").strip())
    return [raw.decode("utf-8", "surrogateescape") for raw in listing.stdout.split(b"\0") if raw]


@contextlib.contextmanager
def _tracked_attributes_only(repo_root: Path) -> Iterator[tuple[str, dict[str, str]]]:
    """A throwaway bare repository that borrows this one's objects (through
    `objects/info/alternates`) and reads no configuration but its own: HOME and
    XDG_CONFIG_HOME point at empty directories, the global and system files are
    off, every GIT_* variable of the caller is dropped, `core.attributesFile`
    names an empty file and its `info/attributes` does not exist. `git
    check-attr --source` run there sees the attributes the tracked
    `.gitattributes` files set and nothing else: no personal attributes file
    (`core.attributesFile`, `$XDG_CONFIG_HOME/git/attributes`,
    `~/.config/git/attributes`), no system one (GIT_ATTR_NOSYSTEM) and no
    clone-local `$GIT_DIR/info/attributes`."""
    objects = Path(run_git(repo_root, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "objects"
    with tempfile.TemporaryDirectory(prefix="attributes-") as tmp:
        home, xdg, git_dir = Path(tmp) / "home", Path(tmp) / "xdg", Path(tmp) / "repo.git"
        home.mkdir()
        xdg.mkdir()
        env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        env.update(HOME=str(home), XDG_CONFIG_HOME=str(xdg), GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_SYSTEM=os.devnull, GIT_ATTR_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1")
        made = subprocess.run(["git", "init", "-q", "--bare", str(git_dir)], capture_output=True, text=True, check=False, env=env)
        if made.returncode != 0:
            raise GitError("a scratch repository for reading the tracked attributes could not be made: " + made.stderr.strip())
        (git_dir / "objects" / "info").mkdir(parents=True, exist_ok=True)
        (git_dir / "objects" / "info" / "alternates").write_text(f"{objects}\n")
        (git_dir / "empty-attributes").write_text("")
        (git_dir / "info" / "attributes").unlink(missing_ok=True)
        yield str(git_dir), env


def surface_attributes(repo_root: Path, ref: str, unit_rel: str) -> dict[str, tuple[tuple[str, str], ...]]:
    """The attributes git applies, at ref, to each file of the installed surface
    (`surface_files`), as git itself reports them: `git check-attr -a
    --source=<ref>`, which reads every `.gitattributes` of that revision and
    none of the working tree, run where no personal or clone-local attributes
    file can add to it (`_tracked_attributes_only`). A `.gitattributes` that reaches no installed file,
    or an edit that changes nothing git applies (a comment), leaves this the
    same. A git that cannot report them (one older than 2.40 has no
    `--source`) is an error, never an empty answer."""
    paths = surface_files(repo_root, ref, unit_rel)
    if not paths:
        return {}
    commit = run_git(repo_root, "rev-parse", "--verify", f"{ref}^{{commit}}")
    with _tracked_attributes_only(repo_root) as (git_dir, env):
        report = subprocess.run(
            ["git", f"--git-dir={git_dir}", "-c", f"core.attributesFile={git_dir}/empty-attributes",
             "check-attr", "-a", "-z", "--stdin", f"--source={commit}"],
            cwd=git_dir, input=b"".join(path.encode("utf-8", "surrogateescape") + b"\0" for path in paths),
            capture_output=True, check=False, env=env,
        )
    if report.returncode != 0:
        raise GitError(
            f"git cannot report the attributes of the installed surface at {ref}: "
            + (report.stderr.decode("utf-8", "replace").strip() or f"git check-attr exited {report.returncode}")
        )
    fields = report.stdout.split(b"\0")
    if fields and fields[-1] == b"":
        fields.pop()
    if len(fields) % 3:
        raise GitError(f"git check-attr gave an output this cannot read at {ref}")
    found: dict[str, list[tuple[str, str]]] = {path: [] for path in paths}
    for i in range(0, len(fields), 3):
        path, attribute, value = (field.decode("utf-8", "surrogateescape") for field in fields[i : i + 3])
        found.setdefault(path, []).append((attribute, value))
    return {path: tuple(sorted(pairs)) for path, pairs in found.items()}


def attribute_differences(repo_root: Path, ref_a: str, ref_b: str, unit_rel: str) -> list[str]:
    """The installed files whose attributes differ between the two refs."""
    before, after = surface_attributes(repo_root, ref_a, unit_rel), surface_attributes(repo_root, ref_b, unit_rel)
    return sorted(path for path in set(before) & set(after) if before[path] != after[path])


def surface_differs(repo_root: Path, ref_a: str, ref_b: str, unit_rel: str) -> bool:
    """True if the installed surface differs between two refs: the unit's own
    directory byte for byte, modes included (compared as git tree ids); in the
    marketplace manifest its presence, its file mode, the decoded shared fields
    or the decoded entries of this unit; or the attributes git applies to any of
    those files (`surface_attributes`)."""
    if _tree_id(repo_root, ref_a, unit_rel) != _tree_id(repo_root, ref_b, unit_rel):
        return True
    if attribute_differences(repo_root, ref_a, ref_b, unit_rel):
        return True
    if _entry_mode(_entry_of(repo_root, ref_a, MARKETPLACE_REL)) != _entry_mode(_entry_of(repo_root, ref_b, MARKETPLACE_REL)):
        return True
    old = read_json_at(repo_root, ref_a, MARKETPLACE_REL)
    new = read_json_at(repo_root, ref_b, MARKETPLACE_REL)
    if _shared_marketplace_fields(old) != _shared_marketplace_fields(new):
        return True
    return _marketplace_entries(old, unit_rel) != _marketplace_entries(new, unit_rel)


def cancellation_pairs(commits: list[CommitInfo]) -> list[tuple[CommitInfo, CommitInfo]]:
    """`(revert, reverted)` pairs, over `commits` given oldest first.

    A `revert:` commit cancels the commit its body names if that commit is in
    `commits` and has not itself been cancelled. Taken newest first, so that
    in `F, revert F, revert (revert F)` the second revert pairs with the first
    and `F` stands.
    """
    by_sha = {commit.sha: commit for commit in commits}
    cancelled: set[str] = set()
    pairs: list[tuple[CommitInfo, CommitInfo]] = []
    for commit in reversed(commits):
        if commit.commit_type != "revert" or commit.sha in cancelled:
            continue
        target = reverted_hash(commit)
        if target is None or target == commit.sha:
            continue
        original = by_sha.get(target)
        if original is None or original.sha in cancelled:
            continue
        cancelled.update((commit.sha, original.sha))
        pairs.append((commit, original))
    return pairs[::-1]


def surviving_surface_commits(
    repo_root: Path, commits: list[CommitInfo], unit_rel: str
) -> tuple[list[CommitInfo], list[tuple[CommitInfo, CommitInfo]]]:
    """The commits that survive revert cancellation and touch the unit's
    surface, and the cancelled pairs. `chore(release)` commits are dropped
    first: they count for nothing."""
    counted = [
        commit
        for commit in commits
        if not (is_release_commit(commit) and not prepare_commit_findings(repo_root, commit.sha, unit_rel))
    ]
    pairs = cancellation_pairs(counted)
    cancelled = {commit.sha for pair in pairs for commit in pair}
    remaining = [commit for commit in counted if commit.sha not in cancelled]
    return unit_surface_commits(repo_root, remaining, unit_rel), pairs


def stale_revert_problems(repo_root: Path, commits: list[CommitInfo] | tuple) -> list[str]:
    """A problem for each `revert:` commit that does not name, in the one form,
    a commit that is its ancestor. A body without a line exactly `This reverts
    commit <full hash>.` (a stray or missing period, a short hash, extra text)
    names nothing the classifier can pair, and the revert would be counted as
    an ordinary change. A rebase that rewrote the reverted commit leaves the
    revert naming a commit the branch no longer holds; left standing, both would
    count and size the release wrongly. Either is refused, and the revert is
    made again."""
    problems = []
    for commit in commits:
        if commit.commit_type != "revert":
            continue
        target = reverted_hash(commit)
        if target is None:
            problems.append(
                f"{commit.sha[:12]} ({commit.header!r}) is a revert whose body has no line exactly 'This reverts "
                "commit <full 40-character hash>.', so what it reverts cannot be read and the release cannot be "
                "sized. Make the revert again (git revert) and keep that line as git writes it"
            )
            continue
        if target == commit.sha or _is_ancestor(repo_root, target, commit.sha):
            continue
        problems.append(
            f"{commit.sha[:12]} ({commit.header!r}) says it reverts {target[:12]}, which is not an ancestor of it "
            "(a rebase rewrote the reverted commit?), so it cancels nothing and the release cannot be sized. Make "
            "the revert again (git revert) on the commit as it now stands"
        )
    return problems


def unproven_revert_problems(repo_root: Path, pairs: list[tuple[CommitInfo, CommitInfo]] | tuple) -> list[str]:
    """A problem for each cancelled pair whose revert is not proven to be the
    exact inverse of the commit it names (`_revert_merge_differs`, git's own
    revert merge). A revert cancels its commit only once that proof passes; a
    revert that fails it is refused, never counted as an ordinary change."""
    problems = []
    for revert, original in pairs:
        why = _revert_merge_differs(repo_root, original.sha, revert.sha)
        if why is not None:
            problems.append(
                f"{revert.sha[:12]} ({revert.header!r}) says it reverts {original.sha[:12]}, but it is not exactly "
                f"its inverse ({why}), so it cancels nothing and the release cannot be sized. Write a partial "
                "revert as an ordinary commit with its own type"
            )
    return problems


def bumped(base: Semver, level: ReleaseLevel) -> Semver:
    if level == ReleaseLevel.MAJOR:
        return Semver(base.major + 1, 0, 0)
    if level == ReleaseLevel.MINOR:
        return Semver(base.major, base.minor + 1, 0)
    if level == ReleaseLevel.PATCH:
        return Semver(base.major, base.minor, base.patch + 1)
    return base


FIRST_RELEASE_VERSION = Semver(0, 1, 0)


@dataclass(frozen=True)
class Classification:
    """What `classify_release` found.

    `outcome` is `"first-release"` (no release tag yet; the version is the
    fixed first one), `"none"` (net-zero: nothing to release) or `"release"`.
    `expected` is the version a release made now must declare, None for
    `"none"`. `problems` is non-empty when the state cannot be classified at
    all (an unreadable baseline, or a net change no commit explains).
    """

    outcome: str
    level: ReleaseLevel
    baseline: BaselineOk | None
    expected: Semver | None
    content_head: str
    commits: tuple[CommitInfo, ...]
    survivors: tuple[CommitInfo, ...]
    pairs: tuple[tuple[CommitInfo, CommitInfo], ...]
    problems: tuple[str, ...]


def content_head_of(repo_root: Path, head_ref: str, unit_rel: str) -> str:
    """`head_ref`'s commit, or its parent when it is exactly the commit that
    records the release itself (`prepare_commit_findings` is empty): the
    commits the release is made of end before that commit. A commit that only
    says `chore(release)` is not stripped."""
    head = run_git(repo_root, "rev-parse", f"{head_ref}^{{commit}}")
    subject = run_git(repo_root, "log", "-1", "--format=%s", head)
    if RELEASE_COMMIT_RE.match(subject) and not prepare_commit_findings(repo_root, head, unit_rel):
        parent = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{head}^"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if parent.returncode == 0:
            return parent.stdout.strip()
    return head


# A checkout that holds main and every tag as the remote does (CI: a fresh
# checkout with fetch-depth 0 and the tags fetched) sets this to 1, so its local
# refs decide and origin is not asked. It holds only on GitHub's runners
# (GITHUB_ACTIONS exactly `true`): anywhere else it is ignored, so a value left
# in a shell cannot switch the remote comparison off.
TAGS_COMPLETE_ENV = "PLUGIN_RELEASE_TAGS_COMPLETE"


def tags_complete_shortcut() -> bool:
    """Whether CI's shortcut applies: PLUGIN_RELEASE_TAGS_COMPLETE=1 on a GitHub
    Actions runner, and nowhere else. The only place either variable is read:
    every check that would trust the checkout's own tags asks this."""
    return os.environ.get(TAGS_COMPLETE_ENV) == "1" and os.environ.get("GITHUB_ACTIONS") == "true"
# The one version main may declare before any release tag exists: the first
# release, merged and not yet tagged.
FIRST_RELEASE_VERSION = Semver(0, 1, 0)
_REMOTE_TIMEOUT_SECONDS = 60


def remote_release_tags(repo_root: Path, plugin_name: str) -> tuple[list[str] | None, str | None]:
    """`(names, None)`: the `<plugin_name>--vX.Y.Z` tags the `origin` remote
    holds, by `git ls-remote --tags origin`; or `(None, why)` when there is no
    origin or it cannot be asked. Never an empty list for a failure."""
    url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=repo_root, capture_output=True, text=True, check=False)
    if url.returncode != 0:
        return None, "this clone has no origin remote"
    try:
        listed = subprocess.run(
            ["git", "ls-remote", "--tags", "origin", f"refs/tags/{plugin_name}--v*"],
            cwd=repo_root, capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, timeout=_REMOTE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return None, f"origin did not answer within {_REMOTE_TIMEOUT_SECONDS} seconds"
    if listed.returncode != 0:
        return None, "origin could not be reached: " + (" ".join(listed.stderr.split()) or f"git ls-remote exited {listed.returncode}")
    names = set()
    for line in listed.stdout.splitlines():
        ref = line.partition("\t")[2].removesuffix("^{}")
        name = ref.removeprefix("refs/tags/")
        if ref.startswith("refs/tags/") and name.startswith(f"{plugin_name}--v"):
            try:
                Semver.parse(name[len(plugin_name) + 3 :])
            except ValueError:
                continue
            names.add(name)
    return sorted(names), None


def remote_state_problems(repo_root: Path) -> list[str]:
    """Why this clone's `main` and release tags are not the remote's, or [].

    Locally the classifier reads `main` and the tags as the remote holds them:
    `refs/remotes/origin/main` must be the commit `git ls-remote origin
    refs/heads/main` names, and the clone's release tags must be origin's, both
    ways: every one origin holds, naming the same object, and none it lacks. A difference refuses with "fetch first"; an
    origin that is missing or cannot be reached refuses too. CI's fresh checkout
    (PLUGIN_RELEASE_TAGS_COMPLETE=1 on a GitHub Actions runner) is not asked."""
    if tags_complete_shortcut():
        return []
    url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=repo_root, capture_output=True, text=True, check=False)
    if url.returncode != 0:
        return ["this clone has no origin remote, so whether its main and release tags are the remote's cannot be known"]
    try:
        listed = subprocess.run(
            ["git", "ls-remote", "origin", "refs/heads/main", "refs/tags/*--v*"],
            cwd=repo_root, capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, timeout=_REMOTE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return [f"origin did not answer within {_REMOTE_TIMEOUT_SECONDS} seconds, so whether this clone's main and release tags are the remote's cannot be known"]
    if listed.returncode != 0:
        why = " ".join(listed.stderr.split()) or f"git ls-remote exited {listed.returncode}"
        return [f"origin could not be reached ({why}), so whether this clone's main and release tags are the remote's cannot be known"]
    remote_main: str | None = None
    remote_tags: dict[str, str] = {}
    for line in listed.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if ref == "refs/heads/main":
            remote_main = sha
        elif ref.startswith("refs/tags/") and not ref.endswith("^{}") and classify_release_tag(ref[len("refs/tags/"):]):
            remote_tags[ref[len("refs/tags/"):]] = sha
    problems = []
    local_main = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"], cwd=repo_root, capture_output=True, text=True, check=False
    ).stdout.strip() or None
    if remote_main != local_main:
        problems.append(
            f"this clone's origin/main is {local_main[:12] if local_main else 'absent'}, while origin's main is "
            f"{remote_main[:12] if remote_main else 'absent'}: fetch first (git fetch --tags origin)"
        )
    listed_local = subprocess.run(
        ["git", "for-each-ref", "--format=%(objectname) %(refname:strip=2)", "refs/tags/"],
        cwd=repo_root, capture_output=True, text=True, check=False,
    )
    if listed_local.returncode != 0:
        raise GitError("the clone's tags cannot be listed: " + listed_local.stderr.strip())
    local_tags = {
        name: sha for sha, _, name in (line.partition(" ") for line in listed_local.stdout.splitlines())
        if classify_release_tag(name)
    }
    for tag, sha in sorted(remote_tags.items()):
        local = local_tags.get(tag)
        if local != sha:
            problems.append(
                f"origin holds the release tag {tag}, which this clone "
                + ("lacks" if not local else "holds on another object")
                + ": fetch first (git fetch --tags origin)"
            )
    for tag in sorted(set(local_tags) - set(remote_tags)):
        problems.append(
            f"this clone holds the release tag {tag}, which origin does not: only the release workflow makes one, "
            f"so delete the local tag (git tag -d {tag}) and fetch first (git fetch --tags origin)"
        )
    return problems


def refuse_unless_remote_state(repo_root: Path, prefix: str) -> int | None:
    """For a script's entry point: 1 after printing why, when the clone's main
    and release tags are not the remote's (`remote_state_problems`); else None."""
    problems = remote_state_problems(repo_root)
    if not problems:
        return None
    print(f"{prefix}: REFUSED -- this clone does not hold main and the release tags as origin does:", file=sys.stderr)
    for problem in problems:
        print(f"  - {problem}", file=sys.stderr)
    return 1


def _untagged_main_problem(repo_root: Path, main_ref: str, main_version: Semver, plugin_name: object) -> str | None:
    """Why no release may be sized when no release tag is found here while
    main declares a version, or None in the one case that may: no release tag
    exists on origin either and main declares 0.1.0, the first release merged
    and not yet tagged (its correction pull request is sized as the first
    release). A remote that cannot be asked is a refusal, never that case."""
    if tags_complete_shortcut():
        remote: list[str] = []
    else:
        if not isinstance(plugin_name, str) or not plugin_name:
            return f"no release tag was found, while {main_ref} declares {main_version} but no plugin name, so origin cannot be asked for its tags"
        remote, why = remote_release_tags(repo_root, plugin_name)
        if remote is None:
            return (
                f"no release tag was found, while {main_ref} declares {main_version}, and origin cannot be asked "
                f"which release tags it holds: {why}. A release cannot be sized without knowing; fix the remote "
                "and run again."
            )
    if remote:
        return (
            f"no release tag was found, while {main_ref} declares {main_version} and origin holds {remote[-1]}: a "
            "release made now would be sized as the first one, below or equal to what main already declares. "
            "Fetch the tags (git fetch --tags) and run again."
        )
    if main_version == FIRST_RELEASE_VERSION:
        return None
    return (
        f"no release tag exists, here or on origin, while {main_ref} declares {main_version}: only "
        f"{FIRST_RELEASE_VERSION}, the first release before its tag is made, may stand without a tag. Tag the "
        "release main declares first."
    )


def classify_release(
    repo_root: Path,
    unit_rel: str,
    head_ref: str,
    main_ref: str | None = None,
    allow_rename: bool = False,
) -> Classification:
    """Classify the release `head_ref` would be. See the section comment
    above for the three steps. With `main_ref` the examined commits are
    `main_ref..<content head>`; without it, the commits since the newest
    release tag (the whole history before the first one)."""
    content_head = content_head_of(repo_root, head_ref, unit_rel)
    baseline = resolve_baseline(repo_root, unit_rel, content_head, allow_rename=allow_rename, main_ref=main_ref)

    def outcome(kind: str, **kwargs: object) -> Classification:
        fields: dict = dict(
            outcome=kind,
            level=ReleaseLevel.NONE,
            baseline=None,
            expected=None,
            content_head=content_head,
            commits=(),
            survivors=(),
            pairs=(),
            problems=(),
        )
        fields.update(kwargs)
        return Classification(**fields)

    if isinstance(baseline, BaselineError):
        return outcome("release", problems=(baseline.message,))

    # The version main declares is a floor whether or not a release tag is
    # found: a clone without the tags (`git clone --no-tags`, a tag never
    # fetched) must not size a release as the first one under a main that
    # already declares a version.
    if main_ref is not None:
        main_manifest = read_json_at(repo_root, main_ref, f"{unit_rel}/{PLUGIN_MANIFEST_REL}")
        declared = main_manifest.get("version") if isinstance(main_manifest, dict) else None
        try:
            main_version = Semver.parse(str(declared)) if declared is not None else None
        except ValueError:
            return outcome(
                "release",
                baseline=baseline if isinstance(baseline, BaselineOk) else None,
                problems=(
                    f"{main_ref} declares the version {declared!r}, which is not X.Y.Z, so it cannot serve as the "
                    "floor a release must stay above; correct it first.",
                ),
            )
        if main_version is not None and isinstance(baseline, BaselineNone):
            plugin_name = main_manifest.get("name") if isinstance(main_manifest, dict) else None
            problem = _untagged_main_problem(repo_root, main_ref, main_version, plugin_name)
            if problem is not None:
                return outcome("release", problems=(problem,))
    if main_ref is not None and isinstance(baseline, BaselineOk):
        if main_version is not None and main_version > baseline.version:
            return outcome(
                "release",
                baseline=baseline,
                problems=(
                    f"{main_ref} declares {main_version}, which has no release tag (the newest is "
                    f"{baseline.tag}); finish that release first. A release made now would be sized "
                    "from the older tag and could declare a version below the one users install from main.",
                ),
            )

    if main_ref is not None:
        range_spec = f"{main_ref}..{content_head}"
    elif isinstance(baseline, BaselineOk):
        range_spec = f"{baseline.commit}..{content_head}"
    else:
        range_spec = content_head
    commits = commits_in_range(repo_root, range_spec)
    stale = stale_revert_problems(repo_root, commits)
    if stale:
        return outcome(
            "first-release" if isinstance(baseline, BaselineNone) else "release",
            baseline=baseline if isinstance(baseline, BaselineOk) else None,
            commits=tuple(commits),
            problems=tuple(stale),
        )

    if isinstance(baseline, BaselineNone):
        survivors, pairs = surviving_surface_commits(repo_root, commits, unit_rel)
        unproven = unproven_revert_problems(repo_root, pairs)
        if unproven:
            return outcome("first-release", commits=tuple(commits), pairs=tuple(pairs), problems=tuple(unproven))
        return outcome(
            "first-release",
            expected=FIRST_RELEASE_VERSION,
            commits=tuple(commits),
            survivors=tuple(survivors),
            pairs=tuple(pairs),
        )

    assert isinstance(baseline, BaselineOk)
    if not surface_differs(repo_root, baseline.commit, content_head, unit_rel):
        return outcome("none", baseline=baseline, commits=tuple(commits))

    survivors, pairs = surviving_surface_commits(repo_root, commits, unit_rel)
    unproven = unproven_revert_problems(repo_root, pairs)
    if unproven:
        return outcome("release", baseline=baseline, commits=tuple(commits), pairs=tuple(pairs), problems=tuple(unproven))
    if not survivors:
        return outcome(
            "release",
            baseline=baseline,
            commits=tuple(commits),
            pairs=tuple(pairs),
            problems=(
                f"the installed surface changed since {baseline.tag}, but no commit of "
                f"{range_spec} that survives revert cancellation touches it. The change came "
                "from outside the examined commits; finish whatever left it behind first.",
            ),
        )
    level = required_level_for_range(survivors, baseline.version.major)
    return outcome(
        "release",
        level=level,
        baseline=baseline,
        expected=bumped(baseline.version, level),
        commits=tuple(commits),
        survivors=tuple(survivors),
        pairs=tuple(pairs),
    )


# ---------------------------------------------------------------------------
# the form of a `revert:` commit
# ---------------------------------------------------------------------------


def _is_ancestor(repo_root: Path, ancestor: str, descendant: str) -> bool:
    return (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor, descendant],
            cwd=repo_root,
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def revert_form_findings(repo_root: Path, commit: CommitInfo) -> list[str]:
    """Every way a `revert:` commit departs from the one revert form:

    - its header is `revert: ` and the reverted commit's header exactly;
    - its body says `This reverts commit <full hash>.`;
    - that hash resolves to an ancestor whose header matches;
    - no earlier revert of the same hash still stands;
    - the revert is exactly the inverse of that commit's whole change;
    - it carries no breaking marker.

    Empty for a commit that is not a revert at all.
    """
    if commit.commit_type != "revert":
        return []
    label = f"{commit.sha[:12]} ({commit.header!r})"
    if commit.is_marked_breaking:
        return [f"{label}: a revert carries no breaking marker; removing released, supported "
                "behaviour is an ordinary commit with the marker"]
    target = reverted_hash(commit)
    if target is None:
        return [f"{label}: the body does not say 'This reverts commit <full hash>.' with the "
                "full 40-character hash on a line of its own"]
    probe = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{target}^{{commit}}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0 or probe.stdout.strip() != target:
        return [f"{label}: {target} does not name a commit in this repository"]
    if target == commit.sha or not _is_ancestor(repo_root, target, commit.sha):
        return [f"{label}: {target} is not an ancestor of the revert"]

    findings: list[str] = []
    original_header = run_git(repo_root, "log", "-1", "--format=%s", target)
    if commit.header != f"revert: {original_header}":
        findings.append(
            f"{label}: the header must be 'revert: ' followed by the reverted commit's header "
            f"exactly ('revert: {original_header}')"
        )

    # Which earlier reverts of the same commit still stand: those that were not
    # themselves cancelled, by the same pairing the classifier uses. A revert
    # that was reverted, whose own revert was reverted again, stands once more.
    between = commits_in_range(repo_root, f"{target}..{commit.sha}^")
    cancelled = {c.sha for pair in cancellation_pairs(between) for c in pair}
    standing = [
        c for c in between if c.commit_type == "revert" and reverted_hash(c) == target and c.sha not in cancelled
    ]
    if standing:
        findings.append(
            f"{label}: {standing[0].sha[:12]} already reverts {target[:12]} and still stands; "
            "revert that revert instead of repeating it"
        )

    # Exactness is decided by git's own revert merge alone: its tree, modes
    # included, is compared with the revert's. A path the reverted commit
    # changed that was renamed since is reverted at its new path, as `git
    # revert` does it.
    why = _revert_merge_differs(repo_root, target, commit.sha)
    if why is not None:
        findings.append(f"{label}: it is not exactly the inverse of {target[:12]}: {why}")
    return findings


# `git merge-tree --merge-base` exists from git 2.40.
_MERGE_TREE_MIN_GIT = (2, 40)


def _git_version(repo_root: Path) -> tuple[int, ...]:
    match = re.match(r"git version (\d+)\.(\d+)", run_git(repo_root, "version"))
    if match is None:
        raise GitError("the git version cannot be read, so a revert cannot be proven exact")
    return tuple(int(part) for part in match.groups())


def _revert_merge_differs(repo_root: Path, target: str, revert_sha: str) -> str | None:
    """None when the revert is exactly what `git revert` computes, else why not.

    `git revert` is a three-way merge: the reverted commit is the base, the
    revert's parent one side and the reverted commit's parent the other. That
    merge, made by `git merge-tree --write-tree --merge-base=<target>
    <revert^> <target^>`, must complete without a conflict and yield exactly the
    revert's tree. The merge aligns lines by their position in the file, not by
    nearby text, so a "revert" that undoes an identical block elsewhere gives a
    different tree. A revert that needed a hand-resolved conflict cannot be
    proven exact and is refused. A git too old for `--merge-base` is an error,
    never a pass."""
    version = _git_version(repo_root)
    if version < _MERGE_TREE_MIN_GIT:
        raise GitError(
            f"git {'.'.join(map(str, version))} has no `merge-tree --merge-base`; git "
            f"{'.'.join(map(str, _MERGE_TREE_MIN_GIT))} or later is needed to prove a revert exact"
        )
    parents = run_git(repo_root, "rev-list", "--parents", "-n", "1", target).split()[1:]
    if len(parents) > 1:
        return "it reverts a merge commit, whose inverse depends on the parent chosen"
    # The reverted commit's parent, or the empty tree for a root commit.
    other_side = parents[0] if parents else run_git(repo_root, "hash-object", "-t", "tree", "/dev/null")
    merged = subprocess.run(
        ["git", "merge-tree", "--write-tree", "--no-messages", f"--merge-base={target}", f"{revert_sha}^", other_side],
        cwd=repo_root, capture_output=True, text=True, check=False,
    )
    if merged.returncode == 1:
        return "git's revert merge stops on a conflict, so a hand-resolved revert cannot be proven exact; write it as an ordinary commit"
    if merged.returncode != 0:
        raise GitError(merged.stderr.strip() or f"git merge-tree exited {merged.returncode}")
    tree = merged.stdout.split("\n", 1)[0].strip()
    expected = run_git(repo_root, "rev-parse", f"{revert_sha}^{{tree}}")
    if tree != expected:
        return "git's revert merge, with the reverted commit as its base, does not give the revert's tree"
    return None


# ---------------------------------------------------------------------------
# the unit's CHANGELOG: its sections, and the notes a release writes
# ---------------------------------------------------------------------------

_CHANGELOG_SECTION_RE = re.compile(r"^## \[([^\]]+)\]", re.MULTILINE)
CHANGELOG_PREAMBLE = (
    "# Changelog\n\n"
    "All notable changes to this bundle are documented here.\n"
    "Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).\n\n"
)


def split_changelog(text: str) -> tuple[str, list[tuple[str, str]]]:
    """`(preamble, [(version heading, section text), ...])`, topmost first.
    A section runs from its `## [version]` line up to the next one, and the
    sections joined after the preamble give the text back exactly."""
    matches = list(_CHANGELOG_SECTION_RE.finditer(text))
    if not matches:
        return text, []
    sections = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections.append((match.group(1), text[match.start() : end]))
    return text[: matches[0].start()], sections


def _description(header: str) -> str:
    _, _, rest = header.partition(": ")
    rest = rest.strip() or header
    return rest[0].upper() + rest[1:]


def release_notes_section(version: str, survivors: list[CommitInfo]) -> str:
    """The CHANGELOG section for `version`, written from the commits that
    survive revert cancellation and touch the installed surface: one line per
    commit, grouped Breaking changes, Added (`feat`), Fixed (`fix`) and
    Changed (everything else). A cancelled pair is not in `survivors`, so it
    is not in the notes."""
    groups: dict[str, list[str]] = {"Breaking changes": [], "Added": [], "Fixed": [], "Changed": []}
    for commit in survivors:
        if commit.is_marked_breaking:
            group = "Breaking changes"
        elif commit.commit_type == "feat":
            group = "Added"
        elif commit.commit_type == "fix":
            group = "Fixed"
        else:
            group = "Changed"
        groups[group].append(f"- {_description(commit.header)}")
    out = [f"## [{version}]\n"]
    for group, lines in groups.items():
        if lines:
            out.append(f"\n### {group}\n\n" + "\n".join(lines) + "\n")
    return "".join(out) + "\n"


def with_release_section(changelog: str | None, version: str, section: str) -> str:
    """`changelog` with the section for `version` topmost, and every byte
    outside that section as it was.

    A section is its heading line through the blank line that separates it
    from the next heading (the last one in a file ends wherever the file
    does). A section that already carries `version`, written by hand on the
    staging branch, is kept word for word and moved to the top if it is not
    there; `section` (the generated notes) is used only when there is none. To
    regenerate the notes, the section is deleted first. A changelog whose
    topmost section already is the one for `version` comes back unchanged.

    The one separator this adds is a single `\n` when the section to place
    does not already end in a blank line and something follows it, so the
    next heading starts after one blank line. Nothing else is stripped,
    trimmed or normalised: not the preamble, not any earlier section.
    """
    if changelog is None:
        return CHANGELOG_PREAMBLE + section
    matches = list(_CHANGELOG_SECTION_RE.finditer(changelog))
    if not matches:
        gap = "" if changelog.endswith("\n\n") else ("\n" if changelog.endswith("\n") else "\n\n")
        return changelog + gap + section
    spans = [
        (m.group(1), m.start(), matches[i + 1].start() if i + 1 < len(matches) else len(changelog))
        for i, m in enumerate(matches)
    ]
    if spans[0][0] == version:
        return changelog
    existing = next((span for span in spans if span[0] == version), None)
    if existing is not None:
        chosen = changelog[existing[1] : existing[2]]
        rest = changelog[: existing[1]] + changelog[existing[2] :]
    else:
        chosen, rest = section, changelog
    if not chosen.endswith("\n\n"):
        chosen += "\n" if chosen.endswith("\n") else "\n\n"
    first = matches[0].start()
    return rest[:first] + chosen + rest[first:]


_ONE_BLANK_BEFORE_RE = re.compile(r"[^\r\n](\r?\n)\r?\n\Z")


def _one_blank_line_before(text_before: str) -> bool:
    """The text before a heading ends with a non-empty line and then exactly one
    blank line (either line ending); a heading at the very start of a file is
    fine."""
    return text_before == "" or _ONE_BLANK_BEFORE_RE.search(text_before) is not None


def changelog_structure_findings(before: str | None, after: str, version: str, strict_junctions: bool = True) -> list[str]:
    """Re-parse `after` and require its sections to be `version` and then every
    section `before` had, in order, each heading found at the start of a line.
    A heading that was run on to the line above (no newline, no blank line) is
    not found, so the section it names has disappeared, and that is a finding.
    The two headings next to the one section this adds are each preceded by
    exactly one blank line."""
    found = [(m.group(1), m.start()) for m in _CHANGELOG_SECTION_RE.finditer(after)]
    old = [m.group(1) for m in _CHANGELOG_SECTION_RE.finditer(before)] if before else []
    want = [version] + [heading for heading in old if heading != version]
    findings: list[str] = []
    if [heading for heading, _ in found] != want:
        findings.append(
            f"the CHANGELOG's sections are {[h for h, _ in found]} where {want} are required: every earlier "
            "section must still be found, in order, with its heading at the start of a line, and the release's once"
        )
        return findings
    if strict_junctions:
        for index in (0, 1):
            if index < len(found) and not _one_blank_line_before(after[: found[index][1]]):
                findings.append(
                    f"the heading [{found[index][0]}] is not preceded by exactly one blank line"
                )
    return findings


def changelog_findings(main_text: str, head_text: str, declared: str) -> list[str]:
    """What the release check holds a CHANGELOG to once `main` has one: the
    text above its sections is main's, byte for byte; the sections below the
    new one are main's, byte for byte; and what stands between is exactly one
    section, the topmost, for `declared`. Nothing is stripped or normalised
    before the comparison."""
    first = _CHANGELOG_SECTION_RE.search(main_text)
    split = first.start() if first else len(main_text)
    above, below = main_text[:split], main_text[split:]
    if not head_text.startswith(above):
        return ["the CHANGELOG's text above its sections changed"]
    if len(head_text) < len(above) + len(below) or not head_text.endswith(below):
        return ["the CHANGELOG's earlier sections are not unchanged, byte for byte"]
    top = head_text[len(above) : len(head_text) - len(below)]
    headings = [m.group(1) for m in _CHANGELOG_SECTION_RE.finditer(top)]
    if headings != [declared] or not top.startswith(f"## [{declared}]"):
        return [
            f"the new topmost CHANGELOG section must be the single section [{declared}]; "
            f"what was added is {headings or 'no section'}"
        ]
    return changelog_structure_findings(main_text, head_text, declared)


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
    try:
        raw = read_bytes_at(repo_root, ref, f"{unit_rel}/{MCP_MANIFEST_REL}")
    except GitError as exc:
        return None, [f"{where} at {ref}: the file cannot be read ({one_line(exc)})."]
    if raw is None:
        return None, [f"{where} at {ref}: the file is absent at this ref."]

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
    misplaced: list[str] = []
    for server in manifest.servers:
        for position, arg in enumerate(server.args):
            match = _DEPENDENCY_ARG_PATTERN.match(arg)
            if match is not None and match.group(1) == package:
                candidates.append((server.key, match.group(2)))
                # The specifier is the value of `--from`, at its fixed position. Read
                # anywhere in the array, a swap of the specifier and the executable
                # would leave every range check green over a different command.
                if position == 0 or server.args[position - 1] != "--from":
                    misplaced.append(f"mcpServers.{server.key}.args[{position}]")
    if len(candidates) != 1:
        findings.append(
            f"{where} at {ref}: the bundle declares {package}'s dependency specifier "
            f"{len(candidates)} time(s) across mcpServers ({candidates!r}); exactly one is "
            "required bundle-wide."
        )
        return findings

    if misplaced:
        findings.append(
            f"{where} at {ref}: the {package} dependency specifier must be the value that follows "
            f"`--from`; it sits elsewhere at {', '.join(misplaced)}."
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
# release-tag classification -- the ONE definition of what a release tag looks
# like, used by `.githooks/pre-push` and `scripts/audit_release_tag.py`, so a
# tag's shape can never mean something different on one surface than on the
# other. A shell glob's `[0-9]*` only anchors the FIRST character as a digit,
# so the hook asks this anchored regex through a small Python helper instead
# of carrying a second, looser pattern of its own.
# ---------------------------------------------------------------------------

_RELEASE_TAG_RE = re.compile(r"^(?P<name>.+)--v(?P<version>[0-9]+\.[0-9]+\.[0-9]+)$")


@dataclass(frozen=True)
class ReleaseTag:
    name: str
    version_text: str


def classify_release_tag(tag_name: str) -> ReleaseTag | None:
    """The one release-tag shape, `<name>--vX.Y.Z`, matched strictly against
    a literal `X.Y.Z` version. `None` for anything else: an ordinary tag is
    not release-shaped at all."""
    match = _RELEASE_TAG_RE.match(tag_name)
    if match:
        return ReleaseTag(name=match.group("name"), version_text=match.group("version"))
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
