#!/usr/bin/env python3
"""Prove `scripts/open_pull_request.py` refuses a private name in a pull
request's title or body BEFORE `gh` is called, and otherwise passes the call to
`gh` unchanged. `gh` here is a fake on PATH that records its arguments; the
list is synthetic, one obviously made-up name.

Run via `make pr-text-test` or directly:
`python3 scripts/tests/test_open_pull_request.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "open_pull_request.py"
SENTINEL = "zzsentinel-person"
FAILURES = 0

FAKE_GH = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$FAKE_GH_LOG"
readlink /proc/self/fd/0 > "$FAKE_GH_FD0"
printf '%s' "$GH_PROMPT_DISABLED" > "$FAKE_GH_PROMPT"
cat > "$FAKE_GH_STDIN"
echo "https://example.invalid/pull/1"
"""


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        for line in detail.splitlines():
            print(f"    {line}")


def run(tmp: Path, args: list[str], list_text: str | None = f"{SENTINEL}\n", stdin: str = "") -> tuple[int, str, list[str] | None]:
    repo = tmp / "repo"
    if not repo.exists():
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    unset = subprocess.run(["git", "config", "--unset-all", "privatenames.file"], cwd=repo, capture_output=True, text=True)
    if unset.returncode not in (0, 5):  # 5: the setting was not there to unset
        raise RuntimeError(f"git config --unset-all failed:\n{unset.stderr}")
    if list_text is not None:
        (tmp / "names.txt").write_text(list_text)
        subprocess.run(["git", "config", "privatenames.file", str(tmp / "names.txt")], cwd=repo, check=True)
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    gh = bindir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    log = tmp / "gh.log"
    log.unlink(missing_ok=True)
    stdin_log = tmp / "gh.stdin"
    stdin_log.unlink(missing_ok=True)
    env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "FAKE_GH_LOG": str(log), "FAKE_GH_STDIN": str(stdin_log),
           "FAKE_GH_FD0": str(tmp / "gh.fd0"), "FAKE_GH_PROMPT": str(tmp / "gh.prompt")}
    result = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=repo, capture_output=True, text=True, env=env, input=stdin)
    recorded = log.read_text().splitlines() if log.exists() else None
    run.sent = stdin_log.read_bytes() if stdin_log.exists() else None  # type: ignore[attr-defined]
    return result.returncode, result.stdout + result.stderr, recorded


def main() -> int:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        code, out, rec = run(tmp, ["create", "--title", "docs(readme): clarify", "--body", "A clear body.", "--base", "main"])
        expect("V8 green: a clean pull request reaches gh with the body on stdin, from the scanned bytes",
               code == 0 and rec == ["pr", "create", "--title", "docs(readme): clarify", "--base", "main", "--body-file", "-"] and run.sent == b"A clear body.", f"{code} {out} {rec} {run.sent}")  # type: ignore[attr-defined]

        code, out, rec = run(tmp, ["create", "--title", f"docs(readme): thanks {SENTINEL}", "--body", "A clear body."])
        expect("V8 red: the sentinel in the title refuses, and gh is never called", code == 1 and rec is None and "title matches" in out and SENTINEL not in out, f"{code} {out} {rec}")

        code, out, rec = run(tmp, ["create", "--title", "docs(readme): clarify", "--body", f"written for {SENTINEL.upper()}"])
        expect("V8 red: the sentinel in the body refuses (any case), and gh is never called", code == 1 and rec is None and "body matches" in out and SENTINEL.upper() not in out, f"{code} {out} {rec}")

        (tmp / "body.md").write_text(f"first line\n{SENTINEL}\n")
        code, out, rec = run(tmp, ["create", "--title", "docs(readme): clarify", "--body-file", str(tmp / "body.md")])
        expect("V8 red: the sentinel in a body file refuses", code == 1 and rec is None, f"{code} {out} {rec}")

        (tmp / "clean.md").write_bytes(b"clean body\r\nwith two lines\n")
        code, out, rec = run(tmp, ["create", "--title", "docs(readme): clarify", "--body-file", str(tmp / "clean.md")])
        expect("V8 green: a body file is read once and its exact bytes are sent on stdin, never its path",
               code == 0 and run.sent == b"clean body\r\nwith two lines\n" and str(tmp / "clean.md") not in " ".join(rec or []) and rec[-2:] == ["--body-file", "-"], f"{code} {out} {rec} {run.sent}")  # type: ignore[attr-defined]

        code, out, rec = run(tmp, ["create", "--title=docs(readme): clarify", f"--body={SENTINEL}"])
        expect("V8 red: the --flag=value forms are scanned too", code == 1 and rec is None, f"{code} {out} {rec}")

        code, out, rec = run(tmp, ["create", "--title", "docs(readme): clarify", "--body-file", "-"], stdin=f"from stdin {SENTINEL}")
        expect("V8 red: a body read from standard input is scanned", code == 1 and rec is None, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["create", "--title", "docs(readme): clarify", "--body-file", "-"], stdin="clean from stdin")
        expect("V8 green: a clean body from standard input is what gh is sent", code == 0 and run.sent == b"clean from stdin", f"{code} {out} {rec}")  # type: ignore[attr-defined]

        for args, where in ((["create", "--title", "docs(readme): clarify [skip ci]", "--body", "A clear body."], "title"),
                            (["create", "--title", "docs(readme): clarify", "--body", "A body.\n\n[CI Skip]"], "body"),
                            (["create", "--title", "docs(readme): clarify", "--body", "A body.\n\nskip-checks: true"], "body"),
                            (["edit", "7", "--title", "docs(readme): retitle [No CI]"], "title"),
                            (["edit", "7", "--body", "now [actions skip]"], "body")):
            code, out, rec = run(tmp, args)
            expect(f"workflow skip red: an instruction that makes GitHub skip workflows in the {where} ({args[-1].splitlines()[-1]!r}) refuses, and gh is never called",
                   code == 1 and rec is None and "skip workflows" in out, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["create", "--title", "docs(readme): explain when ci runs", "--body", "Ci runs on every push."])
        expect("workflow skip green: text that mentions ci without an instruction is sent", code == 0 and rec is not None, f"{code} {out} {rec}")

        # A list entry that is not a plain literal, pasted into the body (a
        # diagnostic or a review note): the regular expression does not match
        # its own text, so it is looked for verbatim.
        bounded = f"\\b{SENTINEL}\\b"
        code, out, rec = run(tmp, ["create", "--title", "docs(readme): clarify", "--body", f"The entry {bounded} matched."], list_text=f"{bounded}\n")
        expect("V8 red: a word-boundary entry pasted verbatim into the body refuses, and gh is never called",
               code == 1 and rec is None and "body matches" in out and SENTINEL not in out, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["create", "--title", f"docs(readme): note {bounded.upper()}", "--body", "A clear body."], list_text=f"{bounded}\n")
        expect("V8 red: ... and so does it in the title, in any case", code == 1 and rec is None and "title matches" in out, f"{code} {out} {rec}")

        code, out, rec = run(tmp, ["edit", "7", "--body", f"edited {SENTINEL}"])
        expect("V8 red: an edit is scanned", code == 1 and rec is None, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["edit", "7", "--add-label", "docs"])
        expect("V8 red: an edit that names neither a title nor a body is refused, gh is never called (it could prompt and send unscanned text)", code == 2 and rec is None and "neither --title nor --body" in out, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["edit", "7"])
        expect("V8 red: a bare edit is refused too", code == 2 and rec is None, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["edit", "7", "--title", "docs(readme): retitle", "--add-label", "docs"])
        expect("V8 green: an edit that names a title passes", code == 0 and rec == ["pr", "edit", "7", "--title", "docs(readme): retitle", "--add-label", "docs"], f"{code} {out} {rec}")
        fd0 = (tmp / "gh.fd0").read_text().strip()
        expect("V8 red: gh's stdin is /dev/null when there is no body, never the terminal", fd0 == "/dev/null", fd0)
        expect("V8 red: gh prompts are switched off (GH_PROMPT_DISABLED=1)", (tmp / "gh.prompt").read_text() == "1", (tmp / "gh.prompt").read_text())
        code, out, rec = run(tmp, ["create", "--title", "docs(readme): clarify", "--body", "A clear body."])
        fd0 = (tmp / "gh.fd0").read_text().strip()
        expect("V8 green: with a body gh's stdin is a pipe carrying the scanned bytes", fd0.startswith("pipe:"), fd0)

        for option in ("--fill", "-f", "--editor", "--web", "--template=x"):
            code, out, rec = run(tmp, ["create", "--title", "t", "--body", "b", option])
            expect(f"an option that takes text from elsewhere is refused ({option})", code == 2 and rec is None, f"{code} {out} {rec}")
        for bundled in (["-dt", "docs(readme): clarify"], ["-tdocs(readme): clarify"], ["-db", "x"], ["--unknown-option"], ["--title-file=x"], ["-x"]):
            code, out, rec = run(tmp, ["create", "--title", "t", "--body", "b", *bundled])
            expect(f"V8 red: a bundled, attached or unknown option is refused before gh is called ({bundled[0]})", code == 2 and rec is None, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["create", "--body", "b", "-dt", "a hidden title"])
        expect("V8 red: bundled shorthand cannot carry a title past the scan", code == 2 and rec is None, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["create", "--title", "docs(readme): clarify", "--body", "b", "-d", "-B", "main", "--label", "docs"])
        expect("V8 green: whitelisted options, each on its own, pass to gh", code == 0 and rec is not None and "-d" in rec and "-B" in rec, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["create", "7", "--title", "t", "--body", "b"])
        expect("a positional argument to create is refused", code == 2 and rec is None, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["create", "--title", "docs(readme): clarify"])
        expect("create without a body is refused", code == 2 and rec is None, f"{code} {out} {rec}")

        code, out, rec = run(tmp, ["create", "--title", "docs(readme): clarify", "--body", "clean"], list_text=None)
        expect("V8 red: an unset list REFUSES, and gh is never called (unset-means-skip is the contributor's pre-push only)", code == 1 and rec is None and "cannot be scanned" in out, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["edit", "7", "--title", "docs(readme): retitle"], list_text=None)
        expect("V8 red: an unset list refuses an edit too", code == 1 and rec is None, f"{code} {out} {rec}")
        code, out, rec = run(tmp, ["create", "--title", "t", "--body", "b"], list_text="# nothing\n")
        expect("V8 red: an empty list refuses rather than passing", code == 1 and rec is None, f"{code} {out} {rec}")
    if FAILURES:
        print(f"✗ pull-request text scan: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ pull-request text scan: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
