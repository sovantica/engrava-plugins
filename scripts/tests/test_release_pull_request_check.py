#!/usr/bin/env python3
"""Prove the release check (`scripts/check_release_pull_request.py`): it
passes a release pull request, and refuses, each on its own, a head branch
that is not `release/engrava-v*`, a merge commit on it, a last commit that is
not `chore(release)`, a declared version other than the computed one, a
manifest changed beyond its version, a second or non-topmost CHANGELOG
section, a failing guard, and a head not up to date with main. It also proves
that a staging branch moved onto a new main with `git rebase --onto` passes,
and the same branch with main merged into it is refused.

Every fixture is the real tree of this repository in a disposable git
repository, running its own copy of every guard. The host validator is skipped
here (CI installs a pinned one); one case proves a missing validator is a
finding when it is required.

Run via `make release-check-test` or directly:
`python3 scripts/tests/test_release_pull_request_check.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import SYNTHETIC_CHANGELOG, UNIT, commit, prepare_release, read_json, real_repo, run, sh, write, write_json  # noqa: E402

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
    return run("check_release_pull_request.py", repo, "--main-ref", base, "--host-validator", "skip", *args)


def green(root: Path) -> tuple[Path, str]:
    """A release pull request: one feat in the bundle, prepared as 0.2.0."""
    repo, base = real_repo(root)
    sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.2.0")
    skill = repo / UNIT / "skills/memory/SKILL.md"
    skill.write_text(skill.read_text() + "\nRemember to check what is stored before storing it again.\n")
    commit(repo, "feat(skill): tell the agent to check before storing again")
    code, out = prepare_release(repo, base)
    assert code == 0, out
    return repo, base


def refused(label: str, repo: Path, base: str, needle: str, *args: str) -> None:
    code, out = check(repo, base, *args)
    expect(f"V5 red: {label}", code == 1 and needle in out, f"exit {code}\n{out}")


def amend(repo: Path) -> None:
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-q", "--amend", "--no-edit")


def case_green_and_each_refusal() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        code, out = check(repo, base)
        expect("V5 green: a release pull request passes", code == 0 and "OK" in out, f"exit {code}\n{out}")
        code, out = check(repo, base, "--head-branch", "release/engrava-v0.2.0")
        expect("V5 green: the head branch can be passed in, as CI does", code == 0, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        refused("a head branch that is not release/engrava-v*", repo, base, "is not release/engrava-vX.Y.Z", "--head-branch", "feature/anything")
        refused("a head branch of another unit", repo, base, "is not release/engrava-vX.Y.Z", "--head-branch", "release/other-v0.2.0")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        sh(repo, "git", "checkout", "-q", "-b", "side", base)
        write(repo, "NOTES.md", "a side note\n")
        commit(repo, "docs(repo): a side note")
        sh(repo, "git", "checkout", "-q", "release/engrava-v0.2.0")
        sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
        sh(repo, "git", "merge", "-q", "--no-ff", "side", "-m", "merge the side branch")
        prepare_release(repo, base)
        refused("a merge commit on the branch", repo, base, "merge commit")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        write(repo, "NOTES.md", "a later note\n")
        commit(repo, "docs(repo): a note after the release commit")
        refused("a last commit that is not chore(release)", repo, base, "not chore(release): X.Y.Z")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        data = read_json(repo, MANIFEST)
        data["version"] = "0.3.0"
        write_json(repo, MANIFEST, data)
        amend(repo)
        refused("a declared version other than the computed one", repo, base, "compute 0.2.0")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        data = read_json(repo, MANIFEST)
        data["description"] = "something else"
        write_json(repo, MANIFEST, data)
        amend(repo)
        refused("a manifest changed beyond its version", repo, base, "more than its version: description")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        text = (repo / CHANGELOG).read_text()
        (repo / CHANGELOG).write_text(text.replace("## [0.2.0]", "## [0.1.5]\n\n- an extra\n\n## [0.2.0]"))
        amend(repo)
        refused("a second CHANGELOG section above the release's", repo, base, "must be the single section [0.2.0]")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        text = (repo / CHANGELOG).read_text()
        head, _, rest = text.partition("## [0.2.0]")
        new_section, _, old = rest.partition("## [0.1.0]")
        (repo / CHANGELOG).write_text(head + "## [0.1.0]" + old + "## [0.2.0]" + new_section)
        amend(repo)
        refused("a new CHANGELOG section that is not topmost", repo, base, "earlier sections are not unchanged")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        text = (repo / CHANGELOG).read_text()
        (repo / CHANGELOG).write_text(text.replace("Persistent", "Rewritten", 1) if "Persistent" in text else text + "\nedited\n")
        amend(repo)
        refused("a change to an earlier CHANGELOG section", repo, base, "earlier sections")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        data = read_json(repo, ".claude-plugin/marketplace.json")
        data["plugins"][0]["version"] = "0.2.0"
        write_json(repo, ".claude-plugin/marketplace.json", data)
        amend(repo)
        refused("a failing guard (the marketplace no-version check)", repo, base, "marketplace no-version check refused")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        readme = repo / UNIT / "README.md"
        readme.write_text(readme.read_text().replace(">=0.8,<0.9", ">=0.5,<0.6", 1))
        amend(repo)
        refused("a failing guard (the README-range guard)", repo, base, "README-range guard refused")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        sh(repo, "git", "checkout", "-q", "main")
        write(repo, "NOTES.md", "main moved on\n")
        new_main = commit(repo, "docs(repo): main moved on")
        sh(repo, "git", "checkout", "-q", "release/engrava-v0.2.0")
        refused("a head not up to date with main", repo, new_main, "not up to date")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
        refused("a branch that computes no release at all is not a release", repo, base, "last commit is")
        sh(repo, "git", "reset", "-q", "--hard", base)
        write(repo, "NOTES.md", "outside the bundle\n")
        commit(repo, "docs(repo): a note outside the bundle")
        refused("a net-zero change has nothing to release", repo, base, "nothing to release", "--head-branch", "release/engrava-v0.2.0")

    # the host validator: required, and missing
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        bindir = Path(tmp) / "emptybin"
        bindir.mkdir()
        env_path = os.environ["PATH"]
        sh_path = Path("/usr/bin")
        # a PATH that has python and git but no `claude`
        for tool in ("python3", "git", "tar"):
            (bindir / tool).symlink_to(sh_path / tool if (sh_path / tool).exists() else Path(sh(repo, "which", tool)))
        os.environ["PATH"] = str(bindir)
        try:
            code, out = run("check_release_pull_request.py", repo, "--main-ref", base, "--host-validator", "require")
        finally:
            os.environ["PATH"] = env_path
        expect("V5 red: a required host validator that is absent is a finding", code == 1 and "`claude plugin validate --strict` could not run" in out, f"exit {code}\n{out}")


def case_first_release() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = real_repo(Path(tmp), released=False)
        sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.1.0")
        commit(repo, "feat(plugin): add the memory bundle")
        code, out = prepare_release(repo, base)
        expect("V5 green: the first release is prepared", code == 0, out)
        code, out = check(repo, base)
        expect("V5 green: the first release passes in its first-release form", code == 0, out)
        data = read_json(repo, MANIFEST)
        data["version"] = "0.2.0"
        write_json(repo, MANIFEST, data)
        amend(repo)
        code, out = check(repo, base)
        expect("V5 red: a first release that declares anything but 0.1.0 is refused", code == 1 and "compute 0.1.0" in out, out)
        data["version"] = "0.1.0"
        write_json(repo, MANIFEST, data)
        text = (repo / CHANGELOG).read_text()
        (repo / CHANGELOG).write_text(text + "\n## [0.0.9]\n\n- an older section\n")
        amend(repo)
        code, out = check(repo, base)
        expect("V5 red: a first release whose CHANGELOG has a second section is refused", code == 1 and "exactly one version section" in out, out)


def case_move_onto_new_main() -> None:
    """A staging branch opened before another release reached main."""
    for variant in ("rebase", "merge"):
        with tempfile.TemporaryDirectory() as tmp:
            repo, base = real_repo(Path(tmp))
            sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.3.0")
            skill = repo / UNIT / "skills/memory/SKILL.md"
            skill.write_text(skill.read_text() + "\nA line from the later branch.\n")
            commit(repo, "feat(skill): a feature from the branch opened early")

            # meanwhile another release reached main: one squash commit, tagged
            sh(repo, "git", "checkout", "-q", "main")
            (repo / UNIT / "extra.md").write_text("the other release's change\n")
            data = read_json(repo, MANIFEST)
            data["version"] = "0.2.0"
            write_json(repo, MANIFEST, data)
            text = (repo / CHANGELOG).read_text()
            (repo / CHANGELOG).write_text(text.replace("## [0.1.0]", "## [0.2.0]\n\n### Added\n\n- The other release's change\n\n## [0.1.0]", 1))
            new_main = commit(repo, "feat(skill): the other release's change")
            sh(repo, "git", "tag", "-a", "engrava--v0.2.0", "-m", "release", new_main)
            sh(repo, "git", "checkout", "-q", "release/engrava-v0.3.0")

            if variant == "rebase":
                sh(repo, "git", "rebase", "-q", "--onto", new_main, base)
            else:
                sh(repo, "git", "merge", "-q", "--no-ff", "main", "-m", "merge main into the branch")
            code, out = prepare_release(repo, new_main)
            code, out = check(repo, new_main)
            if variant == "rebase":
                expect("V10 green: a branch moved onto the new main with git rebase --onto passes", code == 0, out)
            else:
                expect("V10 red: the same branch with main merged into it is refused", code == 1 and "merge commit" in out, out)


def case_release_commit_must_be_the_one_prepare_makes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        skill = repo / UNIT / "skills/memory/SKILL.md"
        skill.write_text(skill.read_text() + "\nA second installed feature, hidden in the release commit.\n")
        amend(repo)
        refused("a release commit that also edits an installed skill", repo, base, "changes more than the version and the CHANGELOG")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        write(repo, "NOTES.md", "outside the bundle\n")
        amend(repo)
        refused("a release commit that also edits a file outside the bundle", repo, base, "changes more than the version and the CHANGELOG")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        data = read_json(repo, MANIFEST)
        data["description"] = "changed inside the release commit"
        write_json(repo, MANIFEST, data)
        amend(repo)
        refused("a release commit that changes the manifest beyond its version", repo, base, "beyond its version member")


def case_baseline_comes_from_main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = real_repo(Path(tmp))
        sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.1.0")
        sh(repo, "git", "commit", "-q", "--allow-empty", "-m", "chore(release): 0.1.0")
        code, out = prepare_release(repo, base)
        expect("a staging branch that is only a release commit on the tagged commit cannot be prepared", code == 1 and "nothing to release" in out, out)
        code, out = check(repo, base)
        expect("V5 red: ... and its release commit is refused as nothing to release, not read as a first release", code == 1 and "nothing to release" in out and "first release" not in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = real_repo(Path(tmp))
        sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.1.0")
        skill = repo / UNIT / "skills/memory/SKILL.md"
        skill.write_text(skill.read_text() + "\nOne installed change on the tagged commit.\n")
        commit(repo, "fix(skill): one change on top of the tagged commit")
        before = sh(repo, "git", "rev-parse", "HEAD")
        code, out = prepare_release(repo, base)
        expect("V4 red: a staging branch named for 0.1.0 whose commits compute 0.1.1 is refused before anything is written",
               code == 1 and "the branch name says 0.1.0, but the commits compute 0.1.1" in out and sh(repo, "git", "rev-parse", "HEAD") == before
               and read_json(repo, MANIFEST)["version"] == "0.1.0" and not sh(repo, "git", "status", "--porcelain"), out)
        sh(repo, "git", "branch", "-m", "release/engrava-v0.1.1")
        code, out = prepare_release(repo, base)
        expect("a one-commit staging branch on the tagged 0.1.0 commit is a patch, never 0.1.0 again", code == 0 and read_json(repo, MANIFEST)["version"] == "0.1.1", out)
        code, out = check(repo, base)
        expect("V5 green: ... and passes as 0.1.1", code == 0, out)
        sh(repo, "git", "branch", "-m", "release/engrava-v0.2.0")
        code, out = check(repo, base)
        expect("V5 red: the same prepared branch named for 0.2.0 is refused: the name gives another version than the computed one",
               code == 1 and "the branch name says 0.2.0, but the commits compute 0.1.1" in out, out)
        sh(repo, "git", "branch", "-m", "release/engrava-v0.1.1")
        data = read_json(repo, MANIFEST)
        data["version"] = "0.1.0"
        write_json(repo, MANIFEST, data)
        sh(repo, "git", "commit", "-q", "-a", "--amend", "--no-edit", "-m", "chore(release): 0.1.0")
        code, out = check(repo, base)
        expect("V5 red: the same changed content declared as 0.1.0 is refused", code == 1 and "compute 0.1.1" in out, out)


def case_fixture_changelog_is_synthetic() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = real_repo(Path(tmp))
        expect("fixtures use a synthetic CHANGELOG, never the repository's own file",
               (repo / CHANGELOG).read_text() == SYNTHETIC_CHANGELOG.format(version="0.1.0"), (repo / CHANGELOG).read_text())


def case_fork_and_marketplace() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        code, out = check(repo, base, "--head-repo", "someone/engrava-plugins", "--base-repo", "sovantica/engrava-plugins")
        expect("V5 red: a head repository that is not the base repository is refused", code == 1 and "never from a fork" in out, out)
        code, out = check(repo, base, "--head-repo", "sovantica/engrava-plugins", "--base-repo", "sovantica/engrava-plugins")
        expect("V5 green: the same repository passes", code == 0, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        data = read_json(repo, ".claude-plugin/marketplace.json")
        data["plugins"].append(dict(data["plugins"][0], description="a second entry for the same unit"))
        write_json(repo, ".claude-plugin/marketplace.json", data)
        amend(repo)
        refused("a second marketplace entry for the unit", repo, base, "2 entries resolve")


def case_shared_tree_guards() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        code, out = run("check_release_tree.py", repo, "--host-validator", "skip")
        expect("V6 green: the pre-tag tree step passes on the release candidate", code == 0, out)
        mcp = read_json(repo, f"{UNIT}/.mcp.json")
        mcp["mcpServers"]["engrava"]["args"].append("engrava-mcp>=0.8,<0.9")
        write_json(repo, f"{UNIT}/.mcp.json", mcp)
        amend(repo)
        code, out = run("check_release_tree.py", repo, "--host-validator", "skip")
        expect("V6 red: the pre-tag tree step runs the MCP dependency-shape check too (a second specifier is refused)", code == 1 and "MCP dependency shape" in out, out)
        refused("the release check runs the same list: the same second specifier is refused", repo, base, "MCP dependency shape")


def case_round4() -> None:
    # the version floor
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = real_repo(Path(tmp))
        data = read_json(repo, MANIFEST)
        data["version"] = "0.2.0"
        write_json(repo, MANIFEST, data)
        skill = repo / UNIT / "skills/memory/SKILL.md"
        skill.write_text(skill.read_text() + "\nThe second release, merged, its tag run interrupted.\n")
        sh(repo, "git", "checkout", "-q", "main")
        write_json(repo, MANIFEST, data)
        skill.write_text(skill.read_text() + "\nThe second release, merged, its tag run interrupted.\n")
        newmain = commit(repo, "feat(skill): the second release")
        sh(repo, "git", "checkout", "-q", "-b", "release/engrava-v0.2.1")
        write(repo, f"{UNIT}/fix.md", "a fix on top of that main\n")
        commit(repo, "fix(plugin): an ordinary fix")
        code, out = prepare_release(repo, newmain)
        expect("V6 red: preparing a fix on a main that declares an untagged 0.2.0 is refused", code == 1 and "finish that release first" in out, out)
        code, out = check(repo, newmain)
        expect("V6 red: the release check refuses it with the same message, not as a pass at 0.1.1", code == 1 and "finish that release first" in out and "compute 0.1.1" not in out, out)
        sh(repo, "git", "tag", "-a", "engrava--v0.2.0", "-m", "r", newmain)
        code, out = prepare_release(repo, newmain)
        expect("V6 green: once 0.2.0 is tagged the same branch prepares 0.2.1", code == 0 and read_json(repo, MANIFEST)["version"] == "0.2.1", out)
        code, out = check(repo, newmain)
        expect("V6 green: ... and passes", code == 0, out)

    # a merge subject, and the run-on heading
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = real_repo(Path(tmp))
        sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.2.0")
        skill = repo / UNIT / "skills/memory/SKILL.md"
        skill.write_text(skill.read_text() + "\nAn installed change.\n")
        commit(repo, "feat(skill): an installed change")
        write(repo, "NOTES.md", "x\n")
        commit(repo, "Merge notes from the side branch")
        code, out = prepare_release(repo, base)
        code, out = check(repo, base)
        expect("a one-parent commit whose subject starts with Merge is refused", code == 1 and "merge subject" in out, out)
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        text = (repo / CHANGELOG).read_text()
        (repo / CHANGELOG).write_text(text.replace("\n\n## [0.1.0]", "## [0.1.0]", 1))
        amend(repo)
        refused("a new section whose last line runs into the old heading (the old section is no longer found)", repo, base, "sections are")
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        text = (repo / CHANGELOG).read_text()
        (repo / CHANGELOG).write_text(text.replace("\n\n## [0.1.0]", "\n\n\n## [0.1.0]", 1))
        amend(repo)
        refused("two blank lines before the old heading", repo, base, "exactly one blank line")

    # the identity of the first release
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = real_repo(Path(tmp), released=False)
        sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.1.0")
        data = read_json(repo, MANIFEST)
        data["name"] = "other"
        write_json(repo, MANIFEST, data)
        market = read_json(repo, ".claude-plugin/marketplace.json")
        market["plugins"][0]["name"] = "other"
        write_json(repo, ".claude-plugin/marketplace.json", market)
        commit(repo, "feat(plugin): add the bundle under another name")
        prepare_release(repo, base)
        refused("a consistently renamed first bundle is refused at the release check", repo, base, "the only release is 'engrava'")
        r = subprocess.run([sys.executable, str(repo / "scripts" / "check_release_version.py"), "verify", UNIT, "--repo-root", str(repo), "--head-ref", "HEAD"], capture_output=True, text=True)
        expect("V6 red: ... and by the version guard", r.returncode == 1 and "the only release is 'engrava'" in r.stderr, r.stdout + r.stderr)


def case_changelog_bytes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        text = (repo / CHANGELOG).read_bytes()
        (repo / CHANGELOG).write_bytes(text + b"\n")
        amend(repo)
        refused("an extra trailing newline after the earlier sections", repo, base, "earlier sections are not unchanged")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        text = (repo / CHANGELOG).read_bytes()
        (repo / CHANGELOG).write_bytes(text.replace(b"## [0.1.0]\n", b"## [0.1.0] \n", 1))
        amend(repo)
        refused("trailing whitespace added to an earlier heading", repo, base, "earlier sections are not unchanged")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        text = (repo / CHANGELOG).read_bytes()
        (repo / CHANGELOG).write_bytes(text.replace(b"# Changelog\n", b"# Changelog \n", 1))
        amend(repo)
        refused("trailing whitespace added above the sections", repo, base, "text above its sections changed")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        text = (repo / CHANGELOG).read_bytes().replace(b"\n", b"\r\n")
        (repo / CHANGELOG).write_bytes(text)
        amend(repo)
        refused("every line ending changed to CRLF", repo, base, "CHANGELOG")


def case_workflow_skip_and_strict_version() -> None:
    """The release pull request's title, body and every commit message are
    refused when they carry an instruction that makes GitHub skip workflows;
    a manifest version with whitespace around it is refused."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        code, out = check(repo, base, "--pr-title", "chore(release): 0.2.0", "--pr-body", "The notes are in the CHANGELOG.")
        expect("workflow skip green: a clean title and body pass", code == 0, f"exit {code}\n{out}")
        refused("a title carrying [skip ci]", repo, base, "the pull request's title carries an instruction", "--pr-title", "chore(release): 0.2.0 [skip ci]")
        refused("a body carrying [Actions Skip]", repo, base, "the pull request's body carries an instruction", "--pr-body", "Notes.\n\n[Actions Skip]")
        refused("a body carrying a skip-checks trailer", repo, base, "skip-checks", "--pr-body=Notes.\n\nskip-checks: true")
        # reword the first commit of the branch to carry [no ci]
        first = sh(repo, "git", "rev-list", "--reverse", f"{base}..HEAD").split()[0]
        message = sh(repo, "git", "log", "-1", "--format=%B", first)
        sh(repo, "git", "checkout", "-q", "-B", "rewritten", base)
        for sha in sh(repo, "git", "rev-list", "--reverse", f"{base}..release/engrava-v0.2.0").split():
            sh(repo, "git", "cherry-pick", sha)
            if sha == first:
                sh(repo, "git", "commit", "-q", "--amend", "-m", message.rstrip("\n") + "\n\n[No CI]")
        sh(repo, "git", "branch", "-f", "release/engrava-v0.2.0", "rewritten")
        sh(repo, "git", "checkout", "-q", "release/engrava-v0.2.0")
        refused("a commit message of the branch carrying [no ci]", repo, base, "carries an instruction that makes GitHub skip workflows")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        data = (repo / MANIFEST).read_text().replace('"version": "0.2.0"', '"version": "0.2.0 "')
        (repo / MANIFEST).write_text(data)
        amend(repo)
        refused("a manifest declaring '0.2.0 ' (a trailing space)", repo, base, "which is not exactly X.Y.Z")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        data = (repo / MANIFEST).read_text().replace('"version": "0.2.0"', '"version": "0.2\u0660.0"')
        (repo / MANIFEST).write_text(data, encoding="utf-8")
        amend(repo)
        refused("a manifest declaring a version with a non-ASCII digit after an ASCII one", repo, base, "which is not exactly X.Y.Z")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = green(Path(tmp))
        sh(repo, "git", "update-index", "--chmod=+x", MANIFEST)
        sh(repo, "git", "commit", "-q", "--amend", "--no-edit")
        expect("(setup: the manifest's JSON is unchanged, only its mode)", sh(repo, "git", "diff", "--name-only", "HEAD~1", "HEAD", "--", MANIFEST) != ""
               and json.loads(sh(repo, "git", "show", f"HEAD:{MANIFEST}"))["version"] == "0.2.0", "")
        refused("an executable bit on plugin.json in an otherwise valid release (set in the release commit)", repo, base, "changes the file mode of")
        refused("... which also leaves the manifest's mode other than main's", repo, base, "the manifest's file mode is 100755")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = real_repo(Path(tmp))
        sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.1.1")
        (repo / MANIFEST).chmod(0o755)
        commit(repo, "fix(plugin): mark the manifest executable")
        code, out = prepare_release(repo, base)
        expect("(setup: the branch is prepared)", code == 0, out)
        refused("an executable bit on plugin.json set by an earlier commit of the branch", repo, base, "the manifest's file mode is 100755")


def main() -> int:
    case_workflow_skip_and_strict_version()
    case_green_and_each_refusal()
    case_release_commit_must_be_the_one_prepare_makes()
    case_baseline_comes_from_main()
    case_fixture_changelog_is_synthetic()
    case_fork_and_marketplace()
    case_shared_tree_guards()
    case_changelog_bytes()
    case_round4()
    case_first_release()
    case_move_onto_new_main()
    if FAILURES:
        print(f"✗ release check: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ release check: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
