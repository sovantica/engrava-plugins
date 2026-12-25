#!/usr/bin/env python3
"""Open or edit a pull request through `gh`, after scanning its title and
body for private names.

The squash merge composes the commit that lands on `main` from the pull
request's title and body, and GitHub keeps every revision of both, so a name
that reaches GitHub in either stays readable there. This scans the text on
this machine, against the list `privatenames.file` names (see
`scan_private_names.py`), and refuses before `gh` is called when a name is in
it:

    python3 scripts/open_pull_request.py create --title T --body B [other gh pr create options]
    python3 scripts/open_pull_request.py edit [PR] [--title T] [--body B] [other gh pr edit options]

The text must be given in full on the command line, as `--title`, `--body` or
`--body-file` (`-` reads standard input). Only an explicit list of options is
accepted (see VALUE_OPTIONS and FLAG_OPTIONS in this file); any other option, and
any bundled or attached short option such as `-dt` or `-tTITLE`, is refused
before `gh` is called, as are the ones that take the text from elsewhere
(`--fill*`, `--editor`, `--template`, `--web`, `--recover`). The accepted options
are passed to `gh` except that the body is sent on standard input (`--body-file -`) from
the very bytes that were scanned, never by the name of a file that could change
in between. With no list configured the wrapper REFUSES: the unset-means-skip
rule belongs to a contributor's pre-push hook only. A list that is set but
unusable refuses too. A title or body that carries an instruction that makes
GitHub skip workflows (`[skip ci]` and its variants, a `skip-checks:` trailer) is
refused too, before `gh` is called: the squash commit on `main` is composed from
them and must not silence the release workflow.

Exit status is `gh`'s own when it ran, 1 when the scan refused, 2 on a usage
error.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from scan_private_names import ListError, SETTING, load_patterns, matching_lines, read_setting, skip_finding

# The options this wrapper lets through, and whether each takes a value. Anything
# else is refused before gh is called: gh has more options than a parser here can
# keep up with (bundled short options among them), and a title or body reaching gh
# in a form this script did not read is text that was never scanned.
VALUE_OPTIONS = {
    "--title": "title", "-t": "title",
    "--body": "body", "-b": "body",
    "--body-file": "body-file", "-F": "body-file",
    "--base": None, "-B": None,
    "--head": None, "-H": None,
    "--label": None, "-l": None,
    "--assignee": None, "-a": None,
    "--reviewer": None, "-r": None,
    "--milestone": None, "-m": None,
    "--project": None, "-p": None,
    "--repo": None, "-R": None,
    "--add-label": None, "--remove-label": None,
    "--add-assignee": None, "--remove-assignee": None,
    "--add-reviewer": None, "--remove-reviewer": None,
    "--add-project": None, "--remove-project": None,
}
FLAG_OPTIONS = {"--draft", "-d", "--no-maintainer-edit", "--dry-run"}


def parse(args: list[str], sub: str) -> tuple[list[str], str | None, bytes | None]:
    """`(arguments for gh without the body options, the title, the body bytes)`.

    Only the options in `VALUE_OPTIONS` and `FLAG_OPTIONS` pass, each spelled
    alone: `--name value`, `--name=value` or `-x value`. A bundled or attached
    short option (`-dt`, `-tTITLE`), an option this wrapper does not know, and
    one that takes the text from elsewhere (`--fill`, `--editor`, `--web`,
    `--template`, `--recover`) are refused. `edit` also takes one positional
    argument, the pull request.

    The body is read ONCE, here: from `--body`, or from the file `--body-file`
    names, or from standard input for `--body-file -`. Those bytes are what is
    scanned and what is sent, so a file that changes afterwards cannot publish
    anything that was not scanned."""
    rest: list[str] = []
    title: str | None = None
    body: bytes | None = None
    positional = 0
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("--"):
            name, eq, inline = arg.partition("=")
            if name in FLAG_OPTIONS and not eq:
                rest.append(arg)
                i += 1
                continue
            if name not in VALUE_OPTIONS:
                raise ValueError(f"{name} is not an option this wrapper passes to gh; it cannot be sure the text is scanned")
            value = inline if eq else None
        elif arg.startswith("-") and arg != "-":
            if arg in FLAG_OPTIONS:
                rest.append(arg)
                i += 1
                continue
            if arg not in VALUE_OPTIONS:
                raise ValueError(f"{arg} is a bundled, attached or unknown short option; give each option on its own, as `-t value`")
            name, value = arg, None
        else:
            if sub != "edit" or positional:
                raise ValueError(f"unexpected argument {arg!r}")
            positional += 1
            rest.append(arg)
            i += 1
            continue
        if value is None:
            if i + 1 >= len(args):
                raise ValueError(f"{name} needs a value")
            value = args[i + 1]
            i += 1
        kind = VALUE_OPTIONS[name]
        if kind is None:
            rest.extend([name, value])
        elif kind == "title":
            if title is not None:
                raise ValueError("--title is given twice")
            title = value
            rest.extend([name, value])
        else:
            if body is not None:
                raise ValueError("the body is given twice")
            if kind == "body":
                body = value.encode("utf-8")
            elif value == "-":
                body = sys.stdin.buffer.read()
            else:
                try:
                    body = Path(value).read_bytes()
                except OSError:
                    raise ValueError("the body file could not be read") from None
        i += 1
    return rest, title, body


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("create", "edit"):
        print(__doc__, file=sys.stderr)
        return 2
    sub, args = argv[1], argv[2:]
    try:
        gh_args, title, body = parse(args, sub)
    except ValueError as exc:
        print(f"open-pull-request: REFUSED -- {exc}", file=sys.stderr)
        return 2
    if sub == "create" and title is None:
        print("open-pull-request: REFUSED -- create needs --title", file=sys.stderr)
        return 2
    if sub == "create" and body is None:
        print("open-pull-request: REFUSED -- create needs --body or --body-file", file=sys.stderr)
        return 2
    if sub == "edit" and title is None and body is None:
        print(
            "open-pull-request: REFUSED -- edit names neither --title nor --body, so gh could ask for them "
            "interactively and send what is typed unscanned; give the text to change",
            file=sys.stderr,
        )
        return 2

    for label, text in (("title", title), ("body", body.decode("utf-8", "replace") if body is not None else None)):
        problem = skip_finding(f"the {label}", text) if text is not None else None
        if problem:
            print(f"open-pull-request: REFUSED -- {problem}; nothing was sent", file=sys.stderr)
            return 1

    try:
        list_path = read_setting(Path.cwd(), SETTING) or ""
    except ListError as exc:
        print(f"open-pull-request: REFUSED -- {exc}", file=sys.stderr)
        return 1
    if not list_path:
        print(
            f"open-pull-request: REFUSED -- {SETTING} is not set, so the title and body cannot be scanned. "
            "This wrapper never sends text it has not scanned; set the list (git config "
            f"{SETTING} <path>).",
            file=sys.stderr,
        )
        return 1
    try:
        patterns = load_patterns(list_path)
    except ListError as exc:
        print(f"open-pull-request: REFUSED -- {exc}", file=sys.stderr)
        return 1
    for label, text in (("title", title), ("body", body.decode("utf-8", "replace") if body is not None else None)):
        if text is None:
            continue
        hits = matching_lines(patterns, text)
        if hits:
            print(
                f"open-pull-request: REFUSED -- the {label} matches pattern line(s) "
                f"{', '.join(map(str, hits))} of the private-name list; nothing was sent",
                file=sys.stderr,
            )
            return 1

    command = ["gh", "pr", sub, *gh_args]
    if body is not None:
        command += ["--body-file", "-"]
    # gh never reads the terminal: its stdin is the scanned bytes, or /dev/null, and its
    # prompts are switched off, so nothing it could ask for can reach GitHub unscanned.
    env = {**os.environ, "GH_PROMPT_DISABLED": "1"}
    if body is not None:
        return subprocess.run(command, input=body, env=env, check=False).returncode
    return subprocess.run(command, stdin=subprocess.DEVNULL, env=env, check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv))
