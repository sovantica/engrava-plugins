#!/usr/bin/env python3
"""Check the bundle's SessionStart hook as shipped, and prove the check can fail.

`check_bundle(dir)` returns the failures found in a bundle directory, each as
(code, detail). It requires `hooks/hooks.json` to parse and to hold exactly one
event, SessionStart, with one group that holds only "hooks", with one hook that is
exactly {"type": "command", "command": "cat \\"${CLAUDE_PLUGIN_ROOT}/hooks/session-start.md\\""}
(no `async`, no `args`, no other key). The note, `hooks/session-start.md`, must be
non-empty, ASCII and under 10,000 bytes; its wording is not checked here, only that
what the command prints is the file. The command, run through `sh -c` from a
copy of the bundle in a directory whose name contains a space, must exit 0 and print
exactly the bytes of that note file, which are read from the file and never from the
command.

The test runs the check on the real bundle (it must find nothing), then on
temporary copies, each broken in one way, and asserts the failure it finds.

Run via `make session-start-hook-test` or directly:
`python3 scripts/tests/test_session_start_hook.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUNDLE = HERE.parent.parent / "plugins" / "engrava"
MAX_BYTES = 10_000
EXPECTED_HOOK = {"type": "command", "command": 'cat "${CLAUDE_PLUGIN_ROOT}/hooks/session-start.md"'}

Failure = tuple[str, str]


def check_bundle(bundle: Path, copy_name: str = "plugin copy with space", relative: bool = False) -> list[Failure]:
    found: list[Failure] = []
    note_path = bundle / "hooks" / "session-start.md"

    try:
        config = json.loads((bundle / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        config = None
        found.append(("hooks-json-unreadable", str(err)))

    if config is not None:
        events = config.get("hooks") if isinstance(config, dict) else None
        if not isinstance(events, dict) or list(events) != ["SessionStart"]:
            found.append(("event", f"events: {list(events) if isinstance(events, dict) else events!r}"))
        else:
            groups = events["SessionStart"]
            if not (isinstance(groups, list) and len(groups) == 1 and isinstance(groups[0], dict) and list(groups[0]) == ["hooks"]):
                found.append(("group", f"SessionStart groups: {groups!r}"))
            else:
                hooks = groups[0]["hooks"]
                if hooks != [EXPECTED_HOOK]:
                    found.append(("hook-entry", f"hooks: {hooks!r}"))
                if isinstance(hooks, list) and any(isinstance(h, dict) and h.get("async") is True for h in hooks):
                    found.append(("async", "a hook has async true"))
                if isinstance(hooks, list) and any(isinstance(h, dict) and "args" in h for h in hooks):
                    found.append(("args", "a hook has args"))

    note = None
    try:
        note = note_path.read_bytes()
    except OSError as err:
        found.append(("note-missing", str(err)))
    if note is not None:
        if not note.strip():
            found.append(("note-empty", "the note has no bytes or only whitespace"))
        if not note.isascii():
            found.append(("note-not-ascii", f"first non-ASCII byte at offset {next(i for i, b in enumerate(note) if b > 127)}"))
        if len(note) >= MAX_BYTES:
            found.append(("note-too-long", f"{len(note)} bytes"))

    # Run the command the file declares (the exact one when the entry is right), from a
    # copy of the bundle under a directory whose name has a space in it.
    command = EXPECTED_HOOK["command"]
    try:
        declared = config["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        if isinstance(declared, str):
            command = declared
    except (KeyError, IndexError, TypeError):
        pass
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / copy_name
        shutil.copytree(bundle, copy)
        # relative: only the copy's own name decides about a space, not where TMPDIR is
        env = dict(os.environ, CLAUDE_PLUGIN_ROOT=copy_name if relative else str(copy))
        run = subprocess.run(["sh", "-c", command], capture_output=True, env=env, cwd=tmp)
    if run.returncode != 0:
        found.append(("run-exit", f"exit {run.returncode}, stderr: {run.stderr[:120]!r}"))
    if note is not None and run.stdout != note:
        found.append(("run-output", f"stdout {run.stdout[:60]!r} is not the note"))
    return found


def edit_hook(path: Path, change) -> None:
    config = json.loads(path.read_text(encoding="utf-8"))
    change(config)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")


def first_hook(config: dict) -> dict:
    return config["hooks"]["SessionStart"][0]["hooks"][0]


def rename_event(config: dict) -> None:
    config["hooks"]["SessionBegin"] = config["hooks"].pop("SessionStart")


def add_async(config: dict) -> None:
    first_hook(config)["async"] = True


def add_args(config: dict) -> None:
    first_hook(config)["args"] = ["cat"]


def print_changelog(config: dict) -> None:
    first_hook(config)["command"] = 'cat "${CLAUDE_PLUGIN_ROOT}/CHANGELOG.md"'


def unquote_path(config: dict) -> None:
    first_hook(config)["command"] = "cat ${CLAUDE_PLUGIN_ROOT}/hooks/session-start.md"


def add_matcher(config: dict) -> None:
    config["hooks"]["SessionStart"][0]["matcher"] = "startup"


def run_in(note: Path, text: bytes):
    def go(copy: Path) -> None:
        (copy / "hooks" / "session-start.md").write_bytes(text)
    return go


def hooks_edit(change):
    return lambda copy: edit_hook(copy / "hooks" / "hooks.json", change)


# (label, how to break a copy, the failure codes that must all be reported)
CASES = [
    ("note file missing", lambda c: (c / "hooks" / "session-start.md").unlink(), {"note-missing", "run-exit"}),
    ("wrong event name", hooks_edit(rename_event), {"event"}),
    ("async true", hooks_edit(add_async), {"hook-entry", "async"}),
    ("args added", hooks_edit(add_args), {"hook-entry", "args"}),
    ("matcher added to the group", hooks_edit(add_matcher), {"group"}),
    ("command prints CHANGELOG.md", hooks_edit(print_changelog), {"hook-entry", "run-output"}),
    ("unquoted path", hooks_edit(unquote_path), {"hook-entry", "run-exit"}),
    ("non-ASCII note", run_in(BUNDLE, "caf\u00e9\n".encode("utf-8")), {"note-not-ascii"}),
    ("note over the limit", run_in(BUNDLE, b"a" * MAX_BYTES + b"\n"), {"note-too-long"}),
    ("empty note", run_in(BUNDLE, b""), {"note-empty"}),
    ("whitespace-only note", run_in(BUNDLE, b" \n\t\n"), {"note-empty"}),
]

FAILURES = 0


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("ok  " if ok else "FAIL ") + label)
    if not ok:
        FAILURES += 1
        if detail:
            print(f"    {detail}")


def main() -> int:
    real = check_bundle(BUNDLE)
    expect("the real bundle passes every check", real == [], "; ".join(f"{c}: {d}" for c, d in real))
    for label, damage, reasons in CASES:
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "bundle"
            shutil.copytree(BUNDLE, copy)
            damage(copy)
            codes = {code for code, _ in check_bundle(copy)}
        expect(f"red: {label} is caught as {sorted(reasons)}", reasons <= codes, f"reported: {sorted(codes)}")
    # The space is what the command must survive: the same unquoted command that fails
    # from a path with a space runs fine from a path without one.
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "bundle"
        shutil.copytree(BUNDLE, copy)
        hooks_edit(unquote_path)(copy)
        without = {code for code, _ in check_bundle(copy, "plugin-copy-no-space", relative=True)}
        with_space = {code for code, _ in check_bundle(copy, relative=True)}
    expect("the plugin path with a space is what breaks an unquoted command", "run-exit" not in without and "run-exit" in with_space, f"no space: {sorted(without)}; space: {sorted(with_space)}")
    if FAILURES:
        print(f"FAIL session-start hook: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("session-start hook: all cases behaved as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
