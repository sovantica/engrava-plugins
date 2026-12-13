#!/usr/bin/env python3
"""The private-name scan: refuse text, commits and pushed refs that carry a
name from a list held OUTSIDE this repository.

The list is a plain text file, one pattern per line. A pattern is a Python
regular expression matched case-insensitively anywhere in the text, so a
literal name is a pattern. Blank lines and lines starting with `#` are
ignored. The list is never part of this repository: a git setting,
`privatenames.file`, holds its path, and no tracked file sets it.

What a refusal prints is where the match was (which commit, which field, and
the pattern's LINE NUMBER in the list), never the matched text, the pattern, or
a path or ref name, so a log of a refusal reveals nothing the list holds.

    scan_private_names.py list-path
        print the path git holds for `privatenames.file` (empty when unset),
        counted only from this clone's own configuration (the local or worktree
        file) or one command's (`-c`, GIT_CONFIG_*). A path from the global or
        system file reads as unset.
    scan_private_names.py maintainer
        print `true`, `false` or `unset`: `privatenames.maintainer` read as git
        reads a boolean (true, yes, on or a non-zero number, in any case, is
        true). A contributor's clone (`false`) counts only from this clone's
        own configuration, the local or worktree file. A value given for one
        command (`-c`, GIT_CONFIG_*) can record a maintainer (`true`), never a
        contributor: `false` there reads as `unset`, so a setting left in a
        shell cannot switch the scan off. A value from the global or system
        file is not this clone's record and reads as `unset`. Unset means the
        clone has not recorded whether it is a maintainer's, and the callers
        refuse until it does.

A setting git cannot read (a broken configuration file, or for the boolean a
value git does not accept as one) is a refusal (2), never an unset setting.
    scan_private_names.py text --list FILE --label LABEL
        scan stdin
    scan_private_names.py commits --list FILE [--repo DIR] [--exemptions-rev REV]... -- <rev-list arguments>
        scan every commit the rev-list arguments select
    scan_private_names.py push-ref --list FILE --remote-ref REF --local-sha SHA --remote-sha SHA
        scan one record of a push: the destination ref name, every tag object on
        the way to the commit (message and tagger), and the commits. A ref that
        points at anything but a commit is refused. A NEW ref is scanned over
        every commit reachable from the pushed object, not only those that remote
        tracking refs do not already have.

A commit is scanned for: its whole raw object (every header, `mergetag` and
`gpgsig` included, and the message); its message; its author and committer, name and email;
every path it adds or changes, read from the NUL-separated name list; and the
FULL content of every file it adds or changes, empty files included. A removed
file is not scanned.

## Files the scan cannot read

The content scan reads a file as UTF-8 text, with or without a byte order mark.
An added or changed file it cannot read that way would hide its content from the
scan, so it is refused, and no exemption covers it. That is a file that holds a
NUL byte (UTF-16 and UTF-32 text always do); one that does not decode as UTF-8;
one that starts with the signature of a compressed stream, an archive or a PDF
(ZIP, which office documents are, gzip, bzip2, xz, zstd, 7z, PDF); and a gitlink
(a submodule entry), whose content is not in this repository at all. This
repository takes no binary files.

Text that carries an encoded payload counts as unreadable too, with no
exemption. After header continuation lines are unfolded, and in any case: a MIME
transfer-encoding header (its name anywhere in the file), any data URI whatever
its encoding (the scheme followed by a media type, a parameter or the comma that
starts its data), a data URI marked base64 whatever parameters come before it,
or a run of 120 or more base64 characters. The word itself followed by a space,
as in prose, is not a URI. The source below spells the patterns so that this
file does not refuse itself.

Text that holds an entry of the list verbatim (its source text, in any case)
is refused as well: an entry written as a regular expression need not match its
own text, so a copy of the list, or an entry pasted into a message, could
otherwise pass. Every entry that is not a plain literal (one that holds a
regular-expression metacharacter, `.^$*+?{}[]\\|()`) is looked for this way,
wherever the scan reads text: file content, with no exemption, and every
message, name, ref, tag and pull-request title and body. A plain literal matches
its own text, so the ordinary scan finds it wherever it appears, and a file line
exempted for it stays exempted.

## The list

The list is UTF-8 text. A UTF-8 byte order mark is dropped; a UTF-16 or UTF-32
byte order mark, a NUL byte (UTF-16 or UTF-32 saved without a mark) or bytes that
are not valid UTF-8 refuse, naming the problem: a list in another encoding would
compile to patterns that match nothing.

## Commit messages and workflow skips

The commit scan also refuses a commit message that would make GitHub skip
workflows: `[skip ci]`, `[ci skip]`, `[no ci]`, `[skip actions]` or `[actions
skip]` in any case, or a `skip-checks:` trailer. The rule lives here, so the
scanner stays one self-contained file (the workflows run a base revision's copy
on its own); `workflow_skip.py` gives it to the hooks and the pull-request
checks.

## Exemptions

The content scan, and only it, skips a line that an exemption lists by its path
and the SHA-256 of the exact line. There are two sources, and no other:

  * the tracked file `.github/private-name-exemptions.txt` AS THE REMOTE'S MAIN
    HOLDS IT: locally the remote-tracking ref `refs/remotes/<remote>/main`
    (`--remote`, `origin` by default), on GitHub the base revision
    (`--exemptions-rev BASE_SHA`, with `--no-info-exemptions`). It is read from
    that committed tree, never from the working tree, from HEAD, or from the
    commits being pushed or reviewed, so a branch cannot exempt its own content,
    and every ref of a multi-ref push is judged by the same sources;
  * locally, an UNTRACKED file `<git-common-dir>/info/private-name-exemptions`
    in the same format. No push carries it, and it is how the first push, whose
    remote main holds no exemption file yet, is covered.

Each entry is one line,

    <64 hex digits of SHA-256>  <path relative to the repository root>

where the digest is of the line's RAW BYTES: the line as it stands in the file,
carriage return included if the file has one, with only the final line feed
removed. `printf '%s' "$line" | sha256sum` makes it for a line without a
carriage return. The files name no term, and their `#` lines are comments. A
line is listed only when it is already public in the portfolio's public
repositories through a shared template, and each entry of the tracked file is
added in a reviewed change. An entry applies to its own path and to nothing
else; the same text on another path, the same line with one character changed (a
CRLF variant of an LF line included), and the same text in a commit message, a
name, a ref, a tag or a pull request's title and body are all scanned as usual.

Every git call here ignores replace refs (GIT_NO_REPLACE_OBJECTS).

Exit status: 0 clean, 1 a match, 2 the list or the usage is unusable. An
unreadable, empty or invalid list is a refusal (2): a scan that cannot run
must not read as a scan that passed.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"

SETTING = "privatenames.file"
MAINTAINER_SETTING = "privatenames.maintainer"
INFO_EXEMPTIONS = "info/private-name-exemptions"
EXEMPTIONS_PATH = ".github/private-name-exemptions.txt"
_ENTRY_RE = re.compile(rb"^([0-9a-f]{64})  (.+)$")
_ZERO = "0" * 40
_GITLINK_MODE = "160000"


class ListError(Exception):
    pass


# The scopes that are this clone's own record: its configuration file and its
# worktree's. One command's (`-c`, GIT_CONFIG_*) counts for the list's path and
# for recording a maintainer, never a contributor. Global and system never count.
_CLONE_SCOPES = {"local", "worktree"}
_COMMAND_SCOPE = "command"


def _scoped_values(repo: Path, key: str, *type_args: str) -> list[tuple[str, str]]:
    """`[(scope, value)]` for every value git holds for `key`, in the order git
    reads them (system, global, local, worktree, command). Unset is []. Any other
    failure, a value `type_args` refuses included, is a ListError: a setting that
    cannot be read must not read as unset."""
    result = subprocess.run(
        ["git", "config", "--show-scope", *type_args, "--get-all", key],
        cwd=repo, capture_output=True, text=True, check=False,
    )
    if result.returncode == 1 and not result.stderr.strip():
        return []
    if result.returncode != 0:
        raise ListError(f"the git setting {key} cannot be read: {result.stderr.strip() or f'git config exited {result.returncode}'}")
    values = []
    for line in result.stdout.splitlines():
        scope, _, value = line.partition("\t")
        values.append((scope, value.strip()))
    return values


def read_setting(repo: Path, key: str) -> str | None:
    """A git setting's value from this clone's own configuration or one
    command's, or None when it is unset there. A value from the global or
    system file counts as unset: a user-wide path must not stand in for a
    clone's own list. Any other failure is a ListError."""
    own = [value for scope, value in _scoped_values(repo, key) if scope in _CLONE_SCOPES | {_COMMAND_SCOPE}]
    return own[-1] if own else None


def read_role(repo: Path) -> str | None:
    """`true` or `false` as this clone has recorded `privatenames.maintainer`,
    or None when it has not. `true` given for one command (`-c`, GIT_CONFIG_*)
    records a maintainer; `false` there does not record a contributor, so a
    setting left in a shell cannot switch the scan off. Otherwise the value of
    the clone's own file (local or worktree) decides; a value only in the
    global or system file is not a record. A value git refuses as a boolean is
    a ListError."""
    try:
        values = _scoped_values(repo, MAINTAINER_SETTING, "--type=bool")
    except ListError as exc:
        raise ListError(
            f"the git setting {MAINTAINER_SETTING} is not a boolean git accepts (true/false, yes/no, on/off, 1/0): {str(exc).removeprefix(f'the git setting {MAINTAINER_SETTING} cannot be read: ')}"
        ) from None
    command = [value for scope, value in values if scope == _COMMAND_SCOPE]
    if command and command[-1] == "true":
        return "true"
    clone = [value for scope, value in values if scope in _CLONE_SCOPES]
    return clone[-1] if clone else None


_SKIP_BRACKETED = re.compile(r"\[\s*(skip\s+ci|ci\s+skip|no\s+ci|skip\s+actions|actions\s+skip)\s*\]", re.IGNORECASE)
_SKIP_TRAILER = re.compile(r"^[ \t]*skip-checks[ \t]*:", re.IGNORECASE | re.MULTILINE)


def skip_instructions(text: str) -> list[str]:
    """What in `text` would make GitHub skip workflows, each named once."""
    found = []
    for match in _SKIP_BRACKETED.finditer(text):
        name = "[" + " ".join(match.group(1).lower().split()) + "]"
        if name not in found:
            found.append(name)
    if _SKIP_TRAILER.search(text):
        found.append("a skip-checks: trailer")
    return found


def skip_finding(label: str, text: str) -> str | None:
    """One line naming the workflow-skip instructions `text` carries, or None."""
    found = skip_instructions(text)
    if not found:
        return None
    return (
        f"{label} carries an instruction that makes GitHub skip workflows ({', '.join(found)}); the squash "
        "commit on main must not silence the release workflow, so it is refused. Reword it"
    )


def line_digest(line: bytes) -> str:
    return hashlib.sha256(line).hexdigest()


def _git_bytes(repo: Path, *args: str) -> bytes:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, check=False)
    if result.returncode != 0:
        raise ListError(f"git {args[0]} failed: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout


def _git(repo: Path, *args: str) -> str:
    return _git_bytes(repo, *args).decode("utf-8", "replace")


def _parse_exemptions(raw: bytes, where: str) -> set[tuple[str, str]]:
    entries: set[tuple[str, str]] = set()
    for number, line in enumerate(raw.split(b"\n"), 1):
        line = line.rstrip(b"\r")
        if not line.strip() or line.startswith(b"#"):
            continue
        match = _ENTRY_RE.match(line)
        if match is None:
            raise ListError(f"the exemptions of {where} have a malformed entry on line {number}")
        entries.add((match.group(2).decode("utf-8", "replace"), match.group(1).decode()))
    return entries


def load_exemptions(repo: Path, revs: list[str], use_info_file: bool = True) -> set[tuple[str, str]]:
    """`{(path, digest)}` from the tracked exemption file as each revision in
    `revs` holds it (the remote's main, or the base revision), read as bytes from
    the committed tree, plus the untracked file in the git directory. A revision
    that does not exist or holds no file adds nothing; HEAD is never a source."""
    entries: set[tuple[str, str]] = set()
    for rev in revs:
        probe = subprocess.run(
            ["git", "show", f"{rev}:{EXEMPTIONS_PATH}"], cwd=repo, capture_output=True, check=False
        )
        if probe.returncode == 0:
            entries |= _parse_exemptions(probe.stdout, f"{rev}")
    if use_info_file:
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=repo, capture_output=True, text=True, check=False
        ).stdout.strip()
        info = Path(common) / INFO_EXEMPTIONS if common else None
        if info is not None and info.is_file():
            entries |= _parse_exemptions(info.read_bytes(), "the local info file")
    return entries


_WIDE_MARKS = (
    (b"\xff\xfe\x00\x00", "a UTF-32 (little-endian) byte order mark"),
    (b"\x00\x00\xfe\xff", "a UTF-32 (big-endian) byte order mark"),
    (b"\xff\xfe", "a UTF-16 (little-endian) byte order mark"),
    (b"\xfe\xff", "a UTF-16 (big-endian) byte order mark"),
)


def load_patterns(path: str | Path) -> list[tuple[int, re.Pattern[str]]]:
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise ListError(f"the private-name list could not be read ({type(exc).__name__})") from None
    # The list is UTF-8. A UTF-8 byte order mark is dropped, so the first
    # pattern is a pattern; any other encoding would compile to patterns that
    # match nothing, so it refuses and says which problem it has.
    for mark, what in _WIDE_MARKS:
        if data.startswith(mark):
            raise ListError(f"the private-name list starts with {what}; save it as UTF-8")
    data = data.removeprefix(b"\xef\xbb\xbf")
    if b"\0" in data:
        raise ListError("the private-name list holds a NUL byte (UTF-16 or UTF-32 text saved without a byte order mark?); save it as UTF-8")
    try:
        raw = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ListError(f"the private-name list is not valid UTF-8 (at byte {exc.start}); save it as UTF-8") from None
    patterns: list[tuple[int, re.Pattern[str]]] = []
    for number, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            patterns.append((number, re.compile(line, re.IGNORECASE)))
        except re.error:
            raise ListError(f"the private-name list has an invalid pattern on line {number}") from None
    if not patterns:
        raise ListError("the private-name list holds no patterns, so it protects nothing")
    return patterns


def _regex_lines(patterns: list[tuple[int, re.Pattern[str]]], text: str) -> list[int]:
    """The pattern lines whose expression matches `text`. A leading byte order
    mark is left out first, so a pattern anchored at the start still matches
    there."""
    text = text.removeprefix("\ufeff")
    return [number for number, pattern in patterns if pattern.search(text)]


# The characters that make an entry a regular expression rather than a plain
# literal. A plain literal matches its own text; any other entry need not.
_METACHARACTERS = frozenset(".^$*+?{}[]\\|()")


def is_plain_literal(source: str) -> bool:
    """Whether a list entry holds no regular-expression metacharacter."""
    return not any(char in _METACHARACTERS for char in source)


def verbatim_lines(patterns: list[tuple[int, re.Pattern[str]]], text: str) -> list[int]:
    """The pattern lines whose source text appears verbatim in `text`, case
    ignored, for every entry that is not a plain literal: a regular expression
    need not match its own text, so a copied or pasted entry is looked for as
    it is written. A plain literal is left to the ordinary scan, which finds it
    wherever it appears."""
    folded = text.casefold()
    return [
        number for number, pattern in patterns
        if not is_plain_literal(pattern.pattern) and pattern.pattern.casefold() in folded
    ]


def matching_lines(patterns: list[tuple[int, re.Pattern[str]]], text: str) -> list[int]:
    """The pattern lines that match `text`, or whose source text it holds
    verbatim (`verbatim_lines`). Every message, name, ref, tag and
    pull-request text is read through this."""
    hits = set(_regex_lines(patterns, text)) | set(verbatim_lines(patterns, text))
    return sorted(hits)


def changed_files(repo: Path, sha: str) -> list[tuple[str, str, str, str]]:
    """`(status, path, new mode, new object)` for every file the commit adds or
    changes or removes, read from the NUL-separated raw listing, merges
    included (each against every parent)."""
    raw = _git_bytes(
        repo, "diff-tree", "--root", "-r", "-z", "--raw", "--no-renames", "-m", "--no-commit-id", sha
    )
    tokens = raw.split(b"\0")
    files: list[tuple[str, str, str, str]] = []
    index = 0
    while index < len(tokens):
        meta = tokens[index]
        if not meta.startswith(b":"):
            index += 1
            continue
        fields = meta[1:].decode().split()
        path = tokens[index + 1].decode("utf-8", "replace") if index + 1 < len(tokens) else ""
        files.append((fields[4][:1], path, fields[1], fields[3]))
        index += 2
    return files


# Signatures of content the scan cannot read through: compressed streams,
# archives (an office document is a ZIP archive) and PDF documents.
_UNREADABLE_SIGNATURES: tuple[tuple[re.Pattern[bytes], str], ...] = tuple(
    (re.compile(pattern, re.DOTALL), what)
    for pattern, what in (
        (rb"\APK(\x03\x04|\x05\x06|\x07\x08)", "a ZIP archive"),
        (rb"\A\x1f\x8b", "a gzip stream"),
        (rb"\ABZh[1-9]", "a bzip2 stream"),
        (rb"\A\xfd7zXZ\x00", "an xz stream"),
        (rb"\A\x28\xb5\x2f\xfd", "a zstd stream"),
        (rb"\A7z\xbc\xaf\x27\x1c", "a 7z archive"),
        (rb"\A%PDF-", "a PDF document"),
    )
)


# Text that carries an encoded payload: what it holds is not in the text the
# scan reads, so it counts as unreadable too. No MIME is parsed: header
# continuation lines are unfolded, and then any of these, in any case, refuses.
# The first two are spelled in pieces so this file does not carry them.
_HEADER_FOLD = re.compile(r"\r?\n[ \t]+")
_ENCODED_PAYLOADS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(re.escape("content-" + "transfer-encoding"), re.IGNORECASE), "a MIME transfer-encoding header"),
    (re.compile(";[ \t]*" + "base" + "64[ \t]*,", re.IGNORECASE), "a base64 data URI"),
    (re.compile(r"\bdata" + r":(?:[,;]|[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9!#$&^_.+-]+)", re.IGNORECASE), "a data URI"),
    (re.compile(r"[A-Za-z0-9+/]{120,}"), "a run of 120 or more base64 characters"),
)


def unreadable_reason(blob: bytes) -> str | None:
    """Why the content scan cannot read `blob` as text, or None when it can.
    The scan reads UTF-8 only: a NUL byte, bytes that do not decode as UTF-8, or
    the signature of a compressed stream, an archive or a PDF make a blob one
    whose content the scan would not see. So does text that carries an encoded
    payload, once header continuation lines are unfolded: a MIME
    transfer-encoding header, a data URI of any encoding or a run of 120 or more
    base64 characters."""
    for pattern, what in _UNREADABLE_SIGNATURES:
        if pattern.match(blob):
            return f"it starts with the signature of {what}"
    if b"\0" in blob:
        return "it holds a NUL byte"
    try:
        text = blob.decode("utf-8")
    except UnicodeDecodeError:
        return "it does not decode as UTF-8"
    unfolded = _HEADER_FOLD.sub(" ", text)
    for pattern, what in _ENCODED_PAYLOADS:
        if pattern.search(unfolded):
            return f"it carries an encoded payload, {what}"
    return None


def scan_content(
    patterns: list[tuple[int, re.Pattern[str]]],
    path: str,
    blob: bytes,
    exemptions: set[tuple[str, str]],
) -> list[int]:
    """Pattern lines that match a TEXT blob (see `unreadable_reason`) once the
    exempted lines of `path` are left out. Lines are split at LF and hashed as
    raw bytes."""
    kept = [line for line in blob.split(b"\n") if (path, line_digest(line)) not in exemptions]
    return _regex_lines(patterns, b"\n".join(kept).decode("utf-8", "replace"))


def verbatim_entries(patterns: list[tuple[int, re.Pattern[str]]], blob: bytes) -> list[int]:
    """`verbatim_lines` over a whole file. Exemptions do not apply: a copy of
    a list entry is never a shared template."""
    return verbatim_lines(patterns, blob.decode("utf-8", "replace"))


def _unreadable_finding(sha: str, number: int, reason: str) -> str:
    return (
        f"commit {sha[:12]} added content (file {number}): the scan cannot read it as text ({reason}), so it is "
        "refused, and no exemption covers it. This repository takes no binary files, archives, documents, encoded "
        "payloads or submodules"
    )


def scan_commit(
    repo: Path,
    patterns: list[tuple[int, re.Pattern[str]]],
    sha: str,
    exemptions: set[tuple[str, str]] | None = None,
) -> list[str]:
    exempt = exemptions or set()
    findings: list[str] = []

    def note(field: str, hits: list[int]) -> None:
        if hits:
            findings.append(f"commit {sha[:12]} {field}: matches pattern line(s) {', '.join(map(str, hits))}")

    message = _git(repo, "log", "-1", "--format=%B", sha)
    note("message", matching_lines(patterns, message))
    skip = skip_finding(f"commit {sha[:12]} message", message)
    if skip:
        findings.append(skip)
    # The whole commit object: every header (`mergetag` and `gpgsig` carry an
    # annotated tag's tagger and text, and a signature), and the message.
    note("raw commit object", matching_lines(patterns, _git_bytes(repo, "cat-file", "commit", sha).decode("utf-8", "replace")))
    note("author", matching_lines(patterns, _git(repo, "log", "-1", "--format=%an%n%ae", sha)))
    note("committer", matching_lines(patterns, _git(repo, "log", "-1", "--format=%cn%n%ce", sha)))
    for number, (status, path, mode, obj) in enumerate(changed_files(repo, sha), 1):
        if status == "D":
            continue
        note(f"added path (file {number})", matching_lines(patterns, path))
        if mode == _GITLINK_MODE:
            findings.append(_unreadable_finding(sha, number, "it is a gitlink, a submodule entry whose content is not in this repository"))
            continue
        blob = _git_bytes(repo, "cat-file", "blob", obj)
        reason = unreadable_reason(blob)
        if reason is not None:
            findings.append(_unreadable_finding(sha, number, reason))
            continue
        note(f"added content (file {number})", scan_content(patterns, path, blob, exempt))
        verbatim = verbatim_entries(patterns, blob)
        if verbatim:
            findings.append(
                f"commit {sha[:12]} added content (file {number}): holds the text of list entry line(s) "
                f"{', '.join(map(str, verbatim))} verbatim, a copy of the private-name list; no exemption covers it"
            )
    return findings


def scan_ref_record(
    repo: Path,
    patterns: list[tuple[int, re.Pattern[str]]],
    remote_ref: str,
    local_sha: str,
    remote_sha: str,
    exemptions: set[tuple[str, str]],
) -> list[str]:
    """One record of a push: the destination ref name; every tag object between
    the ref and its commit; the commits. A ref that does not end at a commit is
    a finding of its own."""
    findings: list[str] = []
    hits = matching_lines(patterns, remote_ref)
    if hits:
        findings.append(f"the destination ref name: matches pattern line(s) {', '.join(map(str, hits))}")
    if local_sha == _ZERO:
        return findings

    obj, depth = local_sha, 0
    while True:
        kind = _git(repo, "cat-file", "-t", obj).strip()
        if kind != "tag":
            break
        depth += 1
        hits = matching_lines(patterns, _git(repo, "cat-file", "tag", obj))
        if hits:
            findings.append(f"tag object {depth}: matches pattern line(s) {', '.join(map(str, hits))}")
        target = re.search(r"^object ([0-9a-f]{40})$", _git(repo, "cat-file", "tag", obj), re.MULTILINE)
        if target is None:
            findings.append(f"tag object {depth}: has no readable target")
            return findings
        obj = target.group(1)
    if kind != "commit":
        findings.append(f"the pushed ref points at a {kind}, not a commit; nothing is scanned that a {kind} could carry, so it is refused")
        return findings

    known_remote = remote_sha != _ZERO and subprocess.run(
        ["git", "cat-file", "-e", f"{remote_sha}^{{commit}}"], cwd=repo, capture_output=True, check=False
    ).returncode == 0
    revs = [f"{remote_sha}..{obj}"] if known_remote else [obj]
    for sha in _git(repo, "rev-list", *revs).split():
        findings.extend(scan_commit(repo, patterns, sha, exemptions))
    return findings


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    list_path = sub.add_parser("list-path")
    list_path.add_argument("--repo", type=Path, default=Path.cwd())
    maintainer = sub.add_parser("maintainer")
    maintainer.add_argument("--repo", type=Path, default=Path.cwd())
    text = sub.add_parser("text")
    text.add_argument("--list", required=True)
    text.add_argument("--label", required=True)
    commits = sub.add_parser("commits")
    commits.add_argument("--list", required=True)
    commits.add_argument("--repo", type=Path, default=Path.cwd())
    commits.add_argument("--exemptions-rev", action="append", default=None, help="A revision whose committed exemption file counts. Default: the remote-tracking ref of main.")
    commits.add_argument("--remote", default="origin", help="The remote whose main is the default exemptions source.")
    commits.add_argument("--no-info-exemptions", action="store_true", help="Do not read the untracked info file (GitHub, where the base revision is the only source).")
    commits.add_argument("revs", nargs=argparse.REMAINDER)
    ref = sub.add_parser("push-ref")
    ref.add_argument("--list", required=True)
    ref.add_argument("--repo", type=Path, default=Path.cwd())
    ref.add_argument("--exemptions-rev", action="append", default=None)
    ref.add_argument("--remote", default="origin")
    ref.add_argument("--no-info-exemptions", action="store_true")
    ref.add_argument("--remote-ref", required=True)
    ref.add_argument("--local-sha", required=True)
    ref.add_argument("--remote-sha", required=True)
    args = parser.parse_args(argv[1:])

    if args.command in ("list-path", "maintainer"):
        try:
            if args.command == "list-path":
                print(read_setting(args.repo, SETTING) or "")
            else:
                print(read_role(args.repo) or "unset")
        except ListError as exc:
            print(f"private-name scan: REFUSED -- {exc}", file=sys.stderr)
            return 2
        return 0

    try:
        patterns = load_patterns(args.list)
        if args.command == "text":
            hits = matching_lines(patterns, sys.stdin.read())
            if hits:
                print(
                    f"private-name scan: REFUSED -- {args.label} matches pattern line(s) "
                    f"{', '.join(map(str, hits))} of the list",
                    file=sys.stderr,
                )
                return 1
            print(f"private-name scan: {args.label} is clean")
            return 0

        exemptions = load_exemptions(
            args.repo, args.exemptions_rev or [f"refs/remotes/{args.remote}/main"], not args.no_info_exemptions
        )
        if args.command == "push-ref":
            findings = scan_ref_record(args.repo, patterns, args.remote_ref, args.local_sha, args.remote_sha, exemptions)
            scanned = "ref"
        else:
            revs = [r for r in args.revs if r != "--"]
            if not revs:
                raise ListError("no revisions given")
            shas = _git(args.repo, "rev-list", *revs).split()
            findings = []
            for sha in shas:
                findings.extend(scan_commit(args.repo, patterns, sha, exemptions))
            scanned = f"{len(shas)} commit(s)"
    except ListError as exc:
        print(f"private-name scan: REFUSED -- {' '.join(str(exc).split())}", file=sys.stderr)
        return 2

    if findings:
        print(f"private-name scan: REFUSED -- {len(findings)} finding(s):", file=sys.stderr)
        for finding in findings:
            print(f"  - {finding}", file=sys.stderr)
        return 1
    print(f"private-name scan: {scanned} clean")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
