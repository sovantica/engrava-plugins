#!/usr/bin/env python3
"""Prove the no-release check (`scripts/check_no_release_pull_request.py`): a
pull request of `ci`, `docs` and `chore` commits outside the installed surface
passes, and the check refuses, each on its own, a `docs` commit inside the
bundle, a `fix` commit, a changed manifest or CHANGELOG, a merge commit, and
any such pull request before the lane is open. After such a merge, a staging
branch moved onto main with `git rebase --onto` passes the release check.

Run via `make no-release-check-test` or directly:
`python3 scripts/tests/test_no_release_pull_request_check.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import NAME, UNIT, commit, prepare_release, read_json, real_repo, run, sh, write, write_json  # noqa: E402

FAILURES = 0
MANIFEST = f"{UNIT}/.claude-plugin/plugin.json"
CHANGELOG = f"{UNIT}/CHANGELOG.md"


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        for line in detail.splitlines():
            print(f"    {line}")


def check(repo: Path, base: str, *args: str) -> tuple[int, str]:
    return run("check_no_release_pull_request.py", repo, "--main-ref", base, *args)


def lane_pr(root: Path) -> tuple[Path, str]:
    repo, base = real_repo(root)
    sh(repo, "git", "checkout", "-q", "-B", "docs/reword-the-notes")
    write(repo, ".github/note.txt", "a ci note\n")
    commit(repo, "ci(repo): add a note beside the workflows")
    write(repo, "NOTES.md", "a root note\n")
    commit(repo, "docs(repo): add a root note")
    write(repo, "scripts/helper.txt", "a helper note\n")
    commit(repo, "chore(scripts): add a helper note")
    return repo, base


def refused(label: str, repo: Path, base: str, needle: str, *args: str) -> None:
    code, out = check(repo, base, *args)
    expect(f"V12 red: {label}", code == 1 and needle in out, f"exit {code}\n{out}")


def case_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        code, out = check(repo, base, "--lane-state", "open")
        expect("V12 green: ci, docs and chore commits outside the installed surface pass", code == 0 and "OK" in out, f"exit {code}\n{out}")
        refused("any such pull request before the lane is open", repo, base, "lane is closed")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        readme = repo / UNIT / "README.md"
        readme.write_text(readme.read_text() + "\nA correction inside the bundle.\n")
        commit(repo, "docs(readme): correct the bundle readme")
        refused("a docs commit inside plugins/engrava", repo, base, "installed surface", "--lane-state", "open")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        write(repo, "scripts/helper.txt", "fixed\n")
        commit(repo, "fix(scripts): fix a helper")
        refused("a fix commit", repo, base, "not of a no-release type", "--lane-state", "open")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        data = read_json(repo, MANIFEST)
        data["version"] = "0.1.1"
        write_json(repo, MANIFEST, data)
        commit(repo, "chore(plugin): bump the version by hand")
        refused("a changed manifest", repo, base, f"{MANIFEST} differs", "--lane-state", "open")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        (repo / CHANGELOG).write_text((repo / CHANGELOG).read_text() + "\n- a line\n")
        commit(repo, "docs(changelog): add a line")
        refused("a changed CHANGELOG", repo, base, f"{CHANGELOG} differs", "--lane-state", "open")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        sh(repo, "git", "checkout", "-q", "-b", "side", base)
        write(repo, "SIDE.md", "side\n")
        commit(repo, "docs(repo): a side note")
        sh(repo, "git", "checkout", "-q", "docs/reword-the-notes")
        sh(repo, "git", "merge", "-q", "--no-ff", "side", "-m", "merge the side branch")
        refused("a merge commit", repo, base, "merge commit", "--lane-state", "open")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        refused("a head branch of the wrong shape", repo, base, "<type>/<kebab-description>", "--lane-state", "open", "--head-branch", "release/engrava-v0.2.0")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = real_repo(Path(tmp), released=False)
        sh(repo, "git", "checkout", "-q", "-B", "docs/early-note")
        write(repo, "NOTES.md", "x\n")
        commit(repo, "docs(repo): add a note")
        refused("before any release tag exists", repo, base, "no release tag exists", "--lane-state", "open")


def case_hidden_release_commit_and_marketplace() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        skill = repo / UNIT / "skills/memory/SKILL.md"
        skill.write_text(skill.read_text() + "\nAn installed feature hidden in a release-shaped commit.\n")
        commit(repo, "chore(release): 0.1.0")
        refused("a chore(release) commit that edits an installed skill, after clean commits", repo, base, "is a release commit", "--lane-state", "open")
        refused("... and the installed surface change is found as well", repo, base, "installed surface", "--lane-state", "open")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        data = read_json(repo, ".claude-plugin/marketplace.json")
        data["plugins"].append(dict(data["plugins"][0], description="a second entry"))
        write_json(repo, ".claude-plugin/marketplace.json", data)
        commit(repo, "docs(marketplace): add a second entry for the unit")
        refused("a second marketplace entry for the unit", repo, base, "2 entries resolve", "--lane-state", "open")


def case_round4() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        refused("a head repository other than the base", repo, base, "never merges", "--lane-state", "open", "--head-repo", "someone/engrava-plugins", "--base-repo", "sovantica/engrava-plugins")
        code, out = check(repo, base, "--lane-state", "open", "--head-repo", "sovantica/engrava-plugins", "--base-repo", "sovantica/engrava-plugins")
        expect("V12 green: the same repository passes", code == 0, out)
        code, out = check(repo, base, "--lane-state", "unknown")
        expect("there is no 'unknown' lane state that lets the check pass", code != 0, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        data = read_json(repo, ".claude-plugin/marketplace.json")
        data["description"] = "a harmless-looking change to the marketplace's own description"
        write_json(repo, ".claude-plugin/marketplace.json", data)
        commit(repo, "docs(marketplace): reword the marketplace description")
        refused("any change to the marketplace manifest, even to a shared field", repo, base, ".claude-plugin/marketplace.json differs", "--lane-state", "open")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        write(repo, "NOTES.md", "x\n")
        commit(repo, "Merge notes from the side branch")
        refused("a one-parent commit whose subject starts with Merge", repo, base, "merge subject", "--lane-state", "open")


def case_round5() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        sh(repo, "git", "update-index", "--chmod=+x", ".claude-plugin/marketplace.json")
        sh(repo, "git", "commit", "-q", "-m", "chore(marketplace): make the manifest executable")
        refused("an executable-bit change of the marketplace manifest (the blob is unchanged)", repo, base, "content or file mode", "--lane-state", "open")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        write(repo, ".gitattributes", "*.md text eol=crlf\n")
        commit(repo, "chore(repo): checkout line endings")
        refused("a root .gitattributes", repo, base, "the attributes git applies to", "--lane-state", "open")



def case_attribute_scope() -> None:
    """What counts is the attributes git applies to an installed file, as git
    reports them at each revision: a `.gitattributes` that reaches no installed
    file, or an edit that changes nothing git applies, is no release and passes
    the lane; one that changes an installed file's attributes is refused."""
    for path, text in (("docs/.gitattributes", "*.png binary\n"),
                       (".claude-plugin/.gitattributes", "*.md text eol=crlf\n"),
                       (".gitattributes", "# line endings are left to git\n*.unknown-kind binary\n")):
        with tempfile.TemporaryDirectory() as tmp:
            repo, base = lane_pr(Path(tmp))
            write(repo, path, text)
            commit(repo, "chore(repo): an attributes file")
            code, out = check(repo, base, "--lane-state", "open")
            expect(f"V12 green: {path} ({text.splitlines()[-1]}) changes no installed file's attributes, and the lane takes it",
                   code == 0 and "OK" in out, f"exit {code}\n{out}")

    for path, text in ((".gitattributes", "*.md text eol=crlf\n"), ("plugins/.gitattributes", "*.md text eol=crlf\n"),
                       (f"{UNIT}/.gitattributes", "*.md text eol=crlf\n"), (".claude-plugin/.gitattributes", "*.json text eol=crlf\n")):
        with tempfile.TemporaryDirectory() as tmp:
            repo, base = lane_pr(Path(tmp))
            write(repo, path, text)
            commit(repo, "chore(repo): checkout line endings")
            refused(f"{path} ({text.strip()}) changes an installed file's attributes, so it is a release", repo, base, "installed surface", "--lane-state", "open")


def case_rebase_after_lane_merge() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = real_repo(Path(tmp))
        sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.2.0")
        skill = repo / UNIT / "skills/memory/SKILL.md"
        skill.write_text(skill.read_text() + "\nA line from the staging branch.\n")
        commit(repo, "feat(skill): a feature from the staging branch")

        # a no-release pull request merged into main meanwhile (one squash commit, no tag)
        sh(repo, "git", "checkout", "-q", "main")
        write(repo, "NOTES.md", "merged through the no-release lane\n")
        new_main = commit(repo, "docs(repo): a note merged through the lane")
        sh(repo, "git", "checkout", "-q", "release/engrava-v0.2.0")

        sh(repo, "git", "rebase", "-q", "--onto", new_main, base)
        code, out = prepare_release(repo, new_main)
        expect("V12 green: the staging branch moved onto main after a lane merge is prepared", code == 0, out)
        code, out = run("check_release_pull_request.py", repo, "--main-ref", new_main, "--host-validator", "skip")
        expect("V12 green: it passes the release check", code == 0, out)


def case_lane_from_gh() -> None:
    """`--lane-state from-gh` (what `make no-release-check` runs) reads the
    variable through gh. Unset is closed, as on the server; a missing gh and any
    other failure refuse with a message; only `true` opens the lane. gh is a
    stub on PATH here, and nothing reaches GitHub."""
    def run_with(repo: Path, base: str, stub: str | None, extra_env: dict | None = None) -> tuple[int, str]:
        # PATH is one directory of links to just the tools the check needs, so
        # whether gh is installed on this machine does not matter.
        bin_dir = repo.parent / "bin"
        shutil.rmtree(bin_dir, ignore_errors=True)
        bin_dir.mkdir()
        for tool in ("git", "bash", "sh", "env"):
            found = shutil.which(tool)
            assert found is not None, tool
            (bin_dir / tool).symlink_to(found)
        if stub is not None:
            (bin_dir / "gh").write_text(f"#!{shutil.which('bash')}\n" + stub)
            (bin_dir / "gh").chmod(0o755)
        env = {**os.environ, "PATH": str(bin_dir), **(extra_env or {})}
        result = subprocess.run(
            [sys.executable, str(repo / "scripts" / "check_no_release_pull_request.py"), "--main-ref", base, "--lane-state", "from-gh"],
            cwd=repo, capture_output=True, text=True, env=env,
        )
        return result.returncode, result.stdout + result.stderr

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        code, out = run_with(repo, base, "echo true\n")
        expect("V12 red: a clone with no origin remote refuses: the repository whose variable decides is not known",
               code == 1 and "no origin remote" in out, f"exit {code}\n{out}")
        sh(repo, "git", "remote", "add", "origin", "https://github.com/example-owner/example-plugins.git")
        cases = (
            ("an unset variable is a closed lane, as on the server", "echo 'variable ENGRAVA_PLUGINS_NO_RELEASE_LANE_OPEN was not found' >&2\nexit 1\n", 1, "lane is closed"),
            ("a missing gh refuses and says so", None, 1, "gh is not on PATH"),
            ("any other gh failure refuses and says so", "echo 'HTTP 401: Bad credentials' >&2\nexit 1\n", 1, "could not read ENGRAVA_PLUGINS_NO_RELEASE_LANE_OPEN"),
            ("a gh that fails without a word refuses too", "exit 4\n", 1, "could not read ENGRAVA_PLUGINS_NO_RELEASE_LANE_OPEN"),
            ("a variable set to anything but true is a closed lane", "echo false\n", 1, "lane is closed"),
        )
        for label, stub, want, needle in cases:
            code, out = run_with(repo, base, stub)
            expect(f"V12 red: {label}", code == want and needle in out, f"exit {code}\n{out}")
        exact = "[ \"$*\" = 'variable get ENGRAVA_PLUGINS_NO_RELEASE_LANE_OPEN --repo example-owner/example-plugins' ] || { echo \"called with: $*\" >&2; exit 9; }\n"
        code, out = run_with(repo, base, exact + "echo true\n")
        expect("V12 green: the variable set to true opens the lane, read with --repo from the origin remote", code == 0 and "OK" in out, f"exit {code}\n{out}")
        for value in ("'true '", "' true'", "TRUE", "'true\\n'"):
            code, out = run_with(repo, base, exact + f"printf '%s\\n' {value}\n" if "\\n" not in value else exact + "printf 'true\\n\\n'\n")
            expect(f"V12 red: the value {value} is not exactly true, so the lane is closed, as in the workflow", code == 1 and "lane is closed" in out, f"exit {code}\n{out}")
        code, out = run_with(repo, base, exact + "printf 'true\\r\\n'\n")
        expect("V12 red: the value true with a carriage return (a CRLF import) is not exactly true, so the lane is closed, as in the workflow",
               code == 1 and "lane is closed" in out, f"exit {code}\n{out}")
        stub = ("[ \"${GH_REPO:-}\" = other-owner/sandbox ] && [ \"$*\" = 'variable get ENGRAVA_PLUGINS_NO_RELEASE_LANE_OPEN' ] && { echo true; exit 0; }\n"
                + exact + "echo false\n")
        code, out = run_with(repo, base, stub, {"GH_REPO": "other-owner/sandbox"})
        expect("V12 red: a GH_REPO naming another repository does not select it; the origin's closed lane is read", code == 1 and "lane is closed" in out, f"exit {code}\n{out}")
        code, out = run_with(repo, base, "[ -n \"${GH_REPO+set}\" ] && { echo 'GH_REPO reached gh' >&2; exit 3; }\n" + exact + "echo true\n",
                             {"GH_REPO": "other-owner/sandbox"})
        expect("V12 green: GH_REPO is not passed to gh at all, so no gh that prefers it can read another repository", code == 0 and "OK" in out, f"exit {code}\n{out}")
        sh(repo, "git", "remote", "set-url", "origin", "/srv/git/plugins.git")
        code, out = run_with(repo, base, exact + "echo true\n")
        expect("V12 red: an origin that is not a GitHub URL refuses", code == 1 and "not a GitHub repository URL" in out, f"exit {code}\n{out}")
        for url in ("git@github.com:example-owner/example-plugins.git", "ssh://git@github.com/example-owner/example-plugins.git", "https://github.com/example-owner/example-plugins"):
            sh(repo, "git", "remote", "set-url", "origin", url)
            code, out = run_with(repo, base, exact + "echo true\n")
            expect(f"V12 green: the origin {url} names example-owner/example-plugins", code == 0 and "OK" in out, f"exit {code}\n{out}")


def case_workflow_skip() -> None:
    """The title, the body and every commit message of a no-release pull request
    are refused when they carry an instruction that makes GitHub skip workflows."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = lane_pr(Path(tmp))
        code, out = check(repo, base, "--lane-state", "open", "--pr-title", "docs(repo): add notes", "--pr-body", "Plain notes.")
        expect("workflow skip green: a clean title and body pass", code == 0 and "OK" in out, f"exit {code}\n{out}")
        refused("a title carrying [skip ci]", repo, base, "the pull request's title carries an instruction", "--lane-state", "open", "--pr-title", "docs(repo): add notes [skip ci]")
        refused("a body carrying [CI SKIP]", repo, base, "the pull request's body carries an instruction", "--lane-state", "open", "--pr-body", "Notes [CI SKIP]")
        refused("a body carrying a skip-checks trailer", repo, base, "skip-checks", "--lane-state", "open", "--pr-body=Notes.\n\nskip-checks:true")
        sh(repo, "git", "commit", "-q", "--amend", "-m", "chore(scripts): add a helper note\n\n[skip actions]")
        refused("a commit message carrying [skip actions]", repo, base, "carries an instruction that makes GitHub skip workflows", "--lane-state", "open")


def case_pre_push_runs_the_check() -> None:
    """A push of any branch but a staging branch, from a maintainer's clone,
    runs the no-release check in the pre-push hook, with the lane read through
    gh: a closed lane refuses the push, an open one lets it through. A staging
    branch's push does not run it, and a contributor's clone skips it. `make
    check` runs it only when NO_RELEASE_LANE=1 asks, and otherwise says the
    push will."""
    url = "ssh://git@github.com/example-owner/example-plugins.git"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo, base = lane_pr(root)
        bare = root / "remote.git"
        sh(root, "git", "init", "-q", "--bare", "-b", "main", str(bare))
        sh(repo, "git", "-c", "core.hooksPath=/dev/null", "push", "-q", str(bare), f"{base}:refs/heads/main", f"refs/tags/{NAME}--v0.1.0")
        # origin names a GitHub repository, so the lane variable is asked for it,
        # and is reached through a stand-in for ssh that serves the local bare
        # repository: the URL the hook is given is the URL the checks read.
        ssh = root / "ssh-stand-in"
        ssh.write_text(f"#!{shutil.which('bash')}\ncase \"${{@: -1}}\" in\n"
                       f"  git-receive-pack*) exec git receive-pack '{bare}' ;;\n"
                       f"  git-upload-pack*) exec git upload-pack '{bare}' ;;\nesac\nexit 1\n")
        ssh.chmod(0o755)
        sh(repo, "git", "remote", "add", "origin", url)
        sh(repo, "git", "config", "core.sshCommand", str(ssh))
        sh(repo, "git", "config", "ssh.variant", "simple")
        sh(repo, "git", "update-ref", "refs/remotes/origin/main", base)
        sh(repo, "bash", "scripts/install_hooks.sh", "--no-commitlint")
        (root / "names.txt").write_text("zzsentinel-person\n")
        sh(repo, "git", "config", "privatenames.file", str(root / "names.txt"))
        sh(repo, "git", "config", "privatenames.maintainer", "true")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        exact = "[ \"$*\" = 'variable get ENGRAVA_PLUGINS_NO_RELEASE_LANE_OPEN --repo example-owner/example-plugins' ] || { echo \"called with: $*\" >&2; exit 9; }\n"

        def push(value: str, *refspec: str) -> tuple[int, str]:
            (bin_dir / "gh").write_text(f"#!{shutil.which('bash')}\n" + exact + f"printf '{value}'\n")
            (bin_dir / "gh").chmod(0o755)
            env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
            result = subprocess.run(["git", "push", "origin", *refspec], cwd=repo, capture_output=True, text=True, env=env)
            return result.returncode, result.stdout + result.stderr

        code, out = push("false\\n", "docs/reword-the-notes")
        expect("V12 red: pushing a docs branch while the lane is closed is refused by the pre-push hook, which ran the no-release check",
               code == 1 and "no-release lane" in out and "lane is closed" in out, f"exit {code}\n{out}")
        code, out = push("true\\r\\n", "docs/reword-the-notes")
        expect("V12 red: ... and so is the push when the variable reads true with a carriage return", code == 1 and "lane is closed" in out, f"exit {code}\n{out}")
        code, out = push("false\\n", "docs/reword-the-notes:refs/heads/release/engrava-v0.1.1")
        expect("V12 green: a staging branch's push does not run the no-release check (the release-version guard runs instead)",
               "no-release lane" not in out and "lane is closed" not in out and "staging branch" in out, f"exit {code}\n{out}")
        # The destination branch's version is the pushed head's: a head that
        # declares 0.1.0 (with nothing to release since engrava--v0.1.0) pushed
        # to a staging branch named for 0.2.0 is refused, and to its own passes.
        code, out = push("false\\n", "docs/reword-the-notes:refs/heads/release/engrava-v0.2.0")
        expect("V4 red: a head declaring 0.1.0 pushed to release/engrava-v0.2.0 is refused by the release-version guard, which names both",
               code == 1 and "destination branch names '0.2.0'" in out and "declares 0.1.0" in out, f"exit {code}\n{out}")
        code, out = push("false\\n", "docs/reword-the-notes:refs/heads/release/engrava-v0.1.0")
        expect("V4 green: the same head pushed to the staging branch named for its own version passes the guard",
               code == 0 and "release-version guard: OK" in out, f"exit {code}\n{out}")
        sh(repo, "git", "config", "privatenames.maintainer", "false")
        code, out = push("false\\n", "docs/reword-the-notes:refs/heads/docs/contributor-copy")
        expect("V12 green: a contributor's clone (privatenames.maintainer false) skips the no-release check, as it skips the content scan, and says so",
               code == 0 and "contributor's clone" in out and "no-release check is skipped" in out and "lane is closed" not in out, f"exit {code}\n{out}")
        sh(repo, "git", "config", "privatenames.maintainer", "true")
        code, out = push("false\\n", "docs/reword-the-notes:refs/heads/docs/maintainer-copy")
        expect("V12 red: ... while the same push from a maintainer's clone is refused", code == 1 and "lane is closed" in out, f"exit {code}\n{out}")
        code, out = push("true\\n", "docs/reword-the-notes")
        expect("V12 green: with the lane open the same push goes through", code == 0, f"exit {code}\n{out}")
        expect("V12 green: ... and the temporary worktree the check ran in is gone", len(sh(repo, "git", "worktree", "list").splitlines()) == 1,
               sh(repo, "git", "worktree", "list"))

        # Another branch, not the one checked out, whose tracked JSON is broken:
        # the check runs from the pushed tree's own scripts, so its hygiene check
        # reads the pushed tree, not this checkout's.
        sh(repo, "git", "branch", "docs/broken-json", "docs/reword-the-notes")
        sh(repo, "git", "checkout", "-q", "docs/broken-json")
        (repo / "commit-scopes.json").write_text("{ not json\n")
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "docs(repo): break a JSON file")
        sh(repo, "git", "checkout", "-q", "docs/reword-the-notes")
        code, out = push("true\\n", "docs/broken-json")
        expect("V12 red: pushing another branch whose tracked JSON is broken is refused: the check reads the pushed tree",
               code == 1 and "repo hygiene: FAILED" in out and "commit-scopes.json" in out, f"exit {code}\n{out}")

        # A worktree that cannot be removed fails the push and says so: the pushed
        # tree's stand-in check locks its own worktree, which `git worktree
        # remove --force` then refuses to remove.
        sh(repo, "git", "branch", "docs/locks-itself", "docs/reword-the-notes")
        sh(repo, "git", "checkout", "-q", "docs/locks-itself")
        (repo / "scripts" / "check_no_release_pull_request.py").write_text(
            "import subprocess, sys\n"
            "root = sys.argv[sys.argv.index('--repo-root') + 1]\n"
            "subprocess.run(['git', '-C', root, 'worktree', 'lock', root], check=True)\n"
        )
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "test(scripts): a check that locks its worktree")
        sh(repo, "git", "checkout", "-q", "docs/reword-the-notes")
        code, out = push("true\\n", "docs/locks-itself")
        for line in sh(repo, "git", "worktree", "list", "--porcelain").splitlines():
            if line.startswith("worktree ") and Path(line[len("worktree "):]) != repo:
                sh(repo, "git", "worktree", "unlock", line[len("worktree "):], check=False)
        sh(repo, "git", "worktree", "prune")
        expect("V12 red: a temporary worktree that cannot be removed fails the push, which says so",
               code == 1 and "could not be removed" in out, f"exit {code}\n{out}")

        # `make check` runs the same check on a branch that is not a staging branch
        # only with NO_RELEASE_LANE=1; its other checks are held back here (-o) so
        # only that step runs.
        makefile = (repo / "Makefile").read_text()
        prerequisites = re.search(r"^check:(.*)$", makefile, re.MULTILINE).group(1).split()
        hold = [flag for name in prerequisites for flag in ("-o", name)]

        def make_check(value: str, *extra: str) -> tuple[int, str]:
            (bin_dir / "gh").write_text(f"#!{shutil.which('bash')}\n" + exact + f"printf '{value}'\n")
            (bin_dir / "gh").chmod(0o755)
            env = {name: v for name, v in os.environ.items() if not name.startswith("MAKE")}
            env.update(PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
            env.pop("NO_RELEASE_LANE", None)
            result = subprocess.run(["make", "--no-print-directory", *hold, "check", "MAIN=refs/remotes/origin/main", *extra],
                                    cwd=repo, capture_output=True, text=True, env=env)
            return result.returncode, result.stdout + result.stderr

        sh(repo, "git", "checkout", "-q", "docs/reword-the-notes")
        expect("(setup: make check's other checks are held back)", "hooks-active" in prerequisites and "private-names" in prerequisites, str(prerequisites))
        code, out = make_check("false\\n")
        expect("V12 green: make check on a docs branch without NO_RELEASE_LANE=1 does not run the no-release check, and says a push will",
               code == 0 and "check PASSED" in out and "a push of this branch runs the no-release check" in out and "lane is closed" not in out, f"exit {code}\n{out}")
        code, out = make_check("false\\n", "NO_RELEASE_LANE=1")
        expect("V12 red: make check NO_RELEASE_LANE=1 on a docs branch runs the no-release check, and the closed lane fails it",
               code != 0 and "lane is closed" in out and "check PASSED" not in out, f"exit {code}\n{out}")
        code, out = make_check("true\\r\\n", "NO_RELEASE_LANE=1")
        expect("V12 red: ... and a lane that reads true with a carriage return is closed there too", code != 0 and "lane is closed" in out, f"exit {code}\n{out}")
        code, out = make_check("true\\n", "NO_RELEASE_LANE=1")
        expect("V12 green: ... with the lane open make check passes", code == 0 and "check PASSED" in out, f"exit {code}\n{out}")


def main() -> int:
    case_checks()
    case_hidden_release_commit_and_marketplace()
    case_round4()
    case_round5()
    case_attribute_scope()
    case_lane_from_gh()
    case_rebase_after_lane_merge()
    case_pre_push_runs_the_check()
    case_workflow_skip()
    if FAILURES:
        print(f"✗ no-release check: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ no-release check: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
