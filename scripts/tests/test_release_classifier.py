#!/usr/bin/env python3
"""Prove the release classifier (`plugin_release_lib.classify_release`) and the
revert-form check (`plugin_release_lib.revert_form_findings`) on fixture
repositories, and that the release-version guard and the bump-state guard,
which call the classifier, agree with it on every fixture.

Every fixture is a disposable git repository: a unit with a `plugin.json`, a
marketplace entry and an `.mcp.json`, released at 0.1.0 (or 1.0.0) by a tag on
`main`, with the commits under test on a branch cut from there.

Run via `make classifier` or directly:
`python3 scripts/tests/test_release_classifier.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import plugin_release_lib as lib  # noqa: E402
import contextlib  # noqa: E402
import io  # noqa: E402
from fixtures import NAME, UNIT, commit, init_repo, make_repo, prepare_release, read_json, real_repo, revert_of, run, scaffold, sh, write, write_json  # noqa: E402
FAILURES = 0


def level(repo: Path, base: str) -> tuple[str, str | None, str]:
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    assert not cls.problems, cls.problems
    return cls.outcome, str(cls.expected) if cls.expected else None, cls.level.name


def guard(repo: Path, base: str, declared: str) -> tuple[int, str]:
    """The release-version guard at a head that declares `declared`."""
    manifest = repo / UNIT / ".claude-plugin" / "plugin.json"
    data = json.loads(manifest.read_text())
    data["version"] = declared
    write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data)
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-q", "--allow-empty", "-m", f"chore(release): {declared}")
    head = sh(repo, "git", "rev-parse", "HEAD")
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "check_release_version.py"), "verify", UNIT, "--repo-root", str(repo), "--head-ref", head, "--main-ref", base],
        capture_output=True, text=True,
    )
    sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
    return result.returncode, result.stdout + result.stderr


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        for line in detail.splitlines():
            print(f"    {line}")


def consumers(label: str, repo: Path, base: str, want_version: str | None) -> None:
    """The other two consumers of the classifier on the same fixture: the
    bump-state guard, and the release check on a constructed release
    candidate. They must agree with the classifier: the same size, or the same
    no-release result."""
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "check_bump_state.py"), "verify", UNIT, "--repo-root", str(repo), "--main-ref", base],
        capture_output=True, text=True,
    )
    expect(f"V2 {label}: the bump-state guard passes", result.returncode == 0, result.stdout + result.stderr)
    used = re.search(r"classification (\S+) (\S+) (\S+) ", result.stdout)
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base, allow_rename=True)
    expect(f"V2 {label}: the size the bump-state guard used is the classifier's ({cls.outcome} {cls.level.name} {cls.expected})",
           used is not None and used.groups() == (cls.outcome, cls.level.name, str(cls.expected) if cls.expected else "-"), result.stdout)
    sh(repo, "git", "checkout", "-q", "-B", f"release/engrava-v{want_version or '0.1.1'}")
    if want_version is not None:
        code, out = prepare_release(repo, base)
        manifest_version = read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")["version"]
        expect(f"V2 {label}: release-prepare writes {want_version}", code == 0 and manifest_version == want_version, out)
        code, out = run("check_release_pull_request.py", repo, "--main-ref", base, "--host-validator", "skip")
        expect(f"V2 {label}: the release check passes the candidate at {want_version}", code == 0, out)
        sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
    else:
        code, out = prepare_release(repo, base)
        expect(f"V2 {label}: release-prepare finds nothing to release", code == 1 and "nothing to release" in out, out)
        manifest = read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")
        manifest["version"] = "0.1.1"
        write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", manifest)
        commit(repo, "chore(release): 0.1.1")
        code, out = run("check_release_pull_request.py", repo, "--main-ref", base, "--host-validator", "skip")
        expect(f"V2 {label}: the release check refuses a constructed candidate: nothing to release", code == 1 and "nothing to release" in out, out)
        sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")


def check_size(label: str, repo: Path, base: str, want_outcome: str, want_version: str | None, want_level: str) -> None:
    got = level(repo, base)
    expect(f"V2 {label}: classifier says {want_level}" + (f" -> {want_version}" if want_version else ""),
           got == (want_outcome, want_version, want_level), f"got {got}")
    if want_version is None:
        code, out = guard(repo, base, "0.1.0")
        expect(f"V2 {label}: the release-version guard accepts the unchanged version (no release is due)", code == 0 and "no release is due" in out, out)
        code, out = guard(repo, base, "0.1.1")
        expect(f"V2 {label}: the release-version guard refuses a bump", code == 1, out)
    else:
        code, out = guard(repo, base, want_version)
        expect(f"V2 {label}: the release-version guard accepts {want_version}", code == 0, out)
        for wrong in sorted({"0.1.1", "0.2.0", "1.0.0", "0.9.0", "1.1.0", "2.0.0", "1.0.1"} - {want_version}):
            code, out = guard(repo, base, wrong)
            if code == 0:
                expect(f"V2 {label}: the release-version guard refuses {wrong}", False, out)
                break
        else:
            expect(f"V2 {label}: the release-version guard refuses every other version tried", True)
    consumers(label, repo, base, want_version)


def case_sizes() -> None:
    def fresh(version: str = "0.1.0"):
        tmp = tempfile.TemporaryDirectory()
        repo, base = real_repo(Path(tmp.name), version=version)
        return tmp, repo, base

    tmp, repo, base = fresh()
    write(repo, f"{UNIT}/feature.md", "a\n"); commit(repo, "feat(skill): add a thing in the bundle")
    check_size("feat in the bundle", repo, base, "release", "0.2.0", "MINOR"); tmp.cleanup()

    tmp, repo, base = fresh()
    write(repo, f"{UNIT}/fix.md", "a\n"); commit(repo, "fix(plugin): correct a detail in the bundle")
    (repo / UNIT / "README.md").write_text((repo / UNIT / "README.md").read_text() + "\nA clarification.\n"); commit(repo, "docs(readme): clarify the bundle readme")
    check_size("fix and docs in the bundle", repo, base, "release", "0.1.1", "PATCH")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V2 fix and docs in the bundle: the docs commit contributes on its own (two surviving commits, one of them docs)",
           len(cls.survivors) == 2 and any(c.commit_type == "docs" for c in cls.survivors), str([c.header for c in cls.survivors]))
    sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V2 docs inside the bundle alone is a patch", len(cls.survivors) == 1 and cls.survivors[0].commit_type == "fix", "")
    sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
    write(repo, f"{UNIT}/README.md", (repo / UNIT / "README.md").read_text() + "\nOnly a clarification.\n"); commit(repo, "docs(readme): clarify the bundle readme")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V2 a docs commit inside the bundle and nothing else is a patch release by itself", str(cls.expected) == "0.1.1" and cls.level.name == "PATCH", str(cls.expected))
    tmp.cleanup()

    tmp, repo, base = fresh()
    write(repo, "NOTES.md", "changed\n"); commit(repo, "docs(repo): reword the notes")
    write(repo, "scripts/tool.py", "print(2)\n"); commit(repo, "fix(scripts): correct a script")
    check_size("docs at the root and fix in scripts only", repo, base, "none", None, "NONE"); tmp.cleanup()

    tmp, repo, base = fresh()
    f = (write(repo, f"{UNIT}/feature.md", "a\n"), commit(repo, "feat(skill): add a thing in the bundle"))[1]
    revert_of(repo, f)
    check_size("a bundle feat and its revert", repo, base, "none", None, "NONE"); tmp.cleanup()

    tmp, repo, base = fresh()
    f = (write(repo, f"{UNIT}/feature.md", "a\n"), commit(repo, "feat(skill): add a thing in the bundle"))[1]
    revert_of(repo, f)
    write(repo, f"{UNIT}/fix.md", "a\n"); commit(repo, "fix(plugin): correct a detail in the bundle")
    check_size("the same pair plus a bundle fix", repo, base, "release", "0.1.1", "PATCH"); tmp.cleanup()

    tmp, repo, base = fresh()
    f = (write(repo, f"{UNIT}/feature.md", "a\n"), commit(repo, "feat(skill): add a thing in the bundle"))[1]
    r = revert_of(repo, f)
    revert_of(repo, r)
    check_size("a feat, its revert and a revert of that revert", repo, base, "release", "0.2.0", "MINOR"); tmp.cleanup()

    # a revert of a bundle commit released earlier: through the whole matrix
    tmp = tempfile.TemporaryDirectory()
    repo, base = real_repo(Path(tmp.name))
    sh(repo, "git", "checkout", "-q", "main")
    write(repo, f"{UNIT}/feature.md", "released\n")
    earlier = commit(repo, "feat(skill): a feature that was released")
    data = json.loads((repo / UNIT / ".claude-plugin/plugin.json").read_text()); data["version"] = "0.2.0"
    write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data)
    newbase = commit(repo, "chore(release): 0.2.0")
    sh(repo, "git", "tag", "-a", f"{NAME}--v0.2.0", "-m", "r", newbase)
    sh(repo, "git", "checkout", "-q", "-B", "work")
    revert_of(repo, earlier)
    check_size("a revert of a bundle commit released earlier", repo, newbase, "release", "0.2.1", "PATCH")
    tmp.cleanup()

    tmp, repo, base = fresh()
    write(repo, f"{UNIT}/a.md", "a\n"); commit(repo, "fix!: change what users rely on\n\nBREAKING CHANGE: a user-visible change.")
    check_size("a breaking marker below 1.0.0", repo, base, "release", "0.2.0", "MINOR"); tmp.cleanup()

    tmp, repo, base = fresh("1.0.0")
    write(repo, f"{UNIT}/a.md", "a\n"); commit(repo, "fix!: change what users rely on\n\nBREAKING CHANGE: a user-visible change.")
    check_size("a breaking marker from 1.0.0", repo, base, "release", "2.0.0", "MAJOR")
    tmp.cleanup()

    tmp, repo, base = fresh()
    b = (write(repo, f"{UNIT}/a.md", "a\n"), commit(repo, "fix!: change what users rely on\n\nBREAKING CHANGE: a user-visible change."))[1]
    revert_of(repo, b)
    write(repo, f"{UNIT}/fix.md", "a\n"); commit(repo, "fix(plugin): correct a detail in the bundle")
    check_size("a cancelled breaking commit no longer counts as breaking", repo, base, "release", "0.1.1", "PATCH"); tmp.cleanup()

    tmp, repo, base = fresh()
    write(repo, f"{UNIT}/a.md", "a\n"); commit(repo, "feat(skill): add a thing")
    (repo / f"{UNIT}/a.md").unlink(); commit(repo, "fix(skill): take the thing out again")
    check_size("a net-zero change made by an ordinary commit", repo, base, "none", None, "NONE"); tmp.cleanup()

    tmp, repo, base = fresh()
    data = json.loads((repo / ".claude-plugin/marketplace.json").read_text()); data["plugins"][0]["description"] = "changed"
    write_json(repo, ".claude-plugin/marketplace.json", data); commit(repo, "docs(marketplace): reword the entry")
    check_size("a change to this unit's marketplace entry", repo, base, "release", "0.1.1", "PATCH"); tmp.cleanup()

    tmp = tempfile.TemporaryDirectory()
    repo = init_repo(Path(tmp.name))
    from fixtures import empty_root  # noqa: E402
    base = empty_root(repo)
    scaffold(repo, "0.1.0"); commit(repo, "feat(plugin): add the bundle")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V2 with no release tag and a main that declares no version the outcome is the first release, 0.1.0", (cls.outcome, str(cls.expected)) == ("first-release", "0.1.0"), str(cls))
    tmp.cleanup()


def case_bump_state_agrees() -> None:
    """The bump-state guard counts only commits that survive cancellation: a
    breaking marker on a commit a revert cancelled exempts nothing."""
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))

    def bump(*args: str) -> tuple[int, str]:
        r = subprocess.run([sys.executable, str(SCRIPTS / "check_bump_state.py"), "verify", UNIT, "--repo-root", str(repo), "--main-ref", base, *args], capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    write_json(repo, f"{UNIT}/.mcp.json", {"mcpServers": {"engrava": {"command": "uvx", "args": ["--from", "engrava-mcp>=0.8,<0.9", "engrava-mcp", "--changed"]}}})
    commit(repo, "fix!: change the server arguments\n\nBREAKING CHANGE: the server is started differently.")
    code, out = bump()
    expect("V2 bump-state: a surviving breaking marker exempts the unmarked-change arms", code == 0 and "breaking marker is present" in out, out)
    tmp.cleanup()

    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    write_json(repo, f"{UNIT}/.mcp.json", {"mcpServers": {"engrava": {"command": "uvx", "args": ["--from", "engrava-mcp>=0.8,<0.9", "engrava-mcp", "--changed"]}}})
    marked = commit(repo, "fix!: change the server arguments\n\nBREAKING CHANGE: the server is started differently.")
    revert_of(repo, marked)
    write_json(repo, f"{UNIT}/.mcp.json", {"mcpServers": {"engrava": {"command": "uvx", "args": ["--from", "engrava-mcp>=0.8,<0.9", "engrava-mcp", "--changed"]}}})
    commit(repo, "fix(mcp): change the server arguments after all")
    r = subprocess.run([sys.executable, str(SCRIPTS / "check_bump_state.py"), "verify", UNIT, "--repo-root", str(repo), "--main-ref", base], capture_output=True, text=True)
    expect("V2 bump-state: a breaking marker that a revert cancelled exempts nothing, so the unmarked change is refused",
           r.returncode == 1 and "arm 11" in r.stderr, r.stdout + r.stderr)
    tmp.cleanup()


def case_revert_form() -> None:
    def fresh():
        tmp = tempfile.TemporaryDirectory()
        repo, base = make_repo(Path(tmp.name))
        write(repo, f"{UNIT}/feature.md", "a\n")
        f = commit(repo, "feat(skill): add a thing in the bundle")
        return tmp, repo, f

    def findings(repo: Path) -> list[str]:
        head = lib.commits_in_range(repo, "HEAD~1..HEAD")[0]
        return lib.revert_form_findings(repo, head)

    tmp, repo, f = fresh()
    revert_of(repo, f)
    expect("V3 green: an exact revert passes", findings(repo) == [], str(findings(repo)))
    tmp.cleanup()

    tmp, repo, f = fresh()
    sh(repo, "git", "revert", "--no-commit", f)
    commit(repo, f"revert: add a thing in the bundle\n\nThis reverts commit {f}.")
    got = findings(repo)
    expect("V3 red: a wrong header is refused", any("header must be" in x for x in got), str(got)); tmp.cleanup()

    tmp, repo, f = fresh()
    sh(repo, "git", "revert", "--no-commit", f)
    commit(repo, f"revert: feat(skill): add a thing in the bundle\n\nThis reverts commit {f[:10]}.")
    got = findings(repo)
    expect("V3 red: a short hash instead of the full one is refused", any("full 40-character hash" in x for x in got), str(got)); tmp.cleanup()

    tmp, repo, f = fresh()
    other = sh(repo, "git", "commit-tree", "-m", "feat(skill): somewhere else", "HEAD^{tree}")
    sh(repo, "git", "revert", "--no-commit", f)
    commit(repo, f"revert: feat(skill): somewhere else\n\nThis reverts commit {other}.")
    got = findings(repo)
    expect("V3 red: a hash that is not an ancestor is refused", any("not an ancestor" in x for x in got), str(got)); tmp.cleanup()

    tmp, repo, f = fresh()
    revert_of(repo, f)
    write(repo, f"{UNIT}/feature.md", "a\n"); commit(repo, "feat(skill): add a thing in the bundle again")
    # a second revert of the same commit, while the first still stands
    (repo / f"{UNIT}/feature.md").unlink()
    commit(repo, f"revert: feat(skill): add a thing in the bundle\n\nThis reverts commit {f}.")
    got = findings(repo)
    expect("V3 red: repeating a revert that still stands is refused", any("still stands" in x for x in got), str(got)); tmp.cleanup()

    tmp, repo, f = fresh()
    sh(repo, "git", "revert", "--no-commit", f)
    write(repo, f"{UNIT}/extra.md", "an extra edit\n")
    commit(repo, f"revert: feat(skill): add a thing in the bundle\n\nThis reverts commit {f}.")
    got = findings(repo)
    expect("V3 red: a revert that carries any other edit is refused", any("does not give the revert's tree" in x for x in got), str(got)); tmp.cleanup()

    tmp, repo, f = fresh()
    write(repo, f"{UNIT}/feature.md", "changed since\n"); commit(repo, "fix(skill): change the thing")
    sh(repo, "git", "rm", "-q", f"{UNIT}/feature.md")
    commit(repo, f"revert: feat(skill): add a thing in the bundle\n\nThis reverts commit {f}.")
    got = findings(repo)
    expect("V3 red: a revert that is not the exact inverse of the whole change is refused", any("not exactly the inverse" in x for x in got), str(got)); tmp.cleanup()

    tmp, repo, f = fresh()
    sh(repo, "git", "revert", "--no-commit", f)
    commit(repo, f"revert!: feat(skill): add a thing in the bundle\n\nThis reverts commit {f}.\n\nBREAKING CHANGE: this removes released behaviour.")
    got = findings(repo)
    expect("V3 red: a revert that carries a breaking marker is refused", any("no breaking marker" in x for x in got), str(got)); tmp.cleanup()

    tmp, repo, f = fresh()
    r = revert_of(repo, f)
    revert_of(repo, r)
    expect("V3 green: a revert of a revert passes (the first no longer stands)", findings(repo) == [], str(findings(repo)))
    tmp.cleanup()


def case_round3_classifier_properties() -> None:
    # a non-ASCII file name inside the bundle is read through NUL-separated lists
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    write(repo, f"{UNIT}/fix.md", "a\n"); commit(repo, "fix(plugin): correct a detail")
    write(repo, f"{UNIT}/skills/m\u00e9moire/SKILL.md", "---\nname: memoire\n---\n"); commit(repo, "feat(skill): add a skill with an accented name")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("a feature confined to a non-ASCII path inside the bundle is minor, not patch", str(cls.expected) == "0.2.0" and cls.level.name == "MINOR", str(cls.expected))
    expect("the listing of the bundle's tree names the non-ASCII entry", "m\u00e9moire" in lib.list_tree_at(repo, "HEAD", f"{UNIT}/skills"), str(lib.list_tree_at(repo, "HEAD", f"{UNIT}/skills")))
    tmp.cleanup()

    # a second marketplace entry for the unit changes the surface and is refused
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    data = json.loads((repo / ".claude-plugin/marketplace.json").read_text())
    data["plugins"].append(dict(data["plugins"][0], description="a second entry"))
    write_json(repo, ".claude-plugin/marketplace.json", data); commit(repo, "docs(marketplace): add a second entry")
    expect("a second marketplace entry for the unit changes the installed surface", lib.surface_differs(repo, base, "HEAD", UNIT))
    findings = lib.marketplace_manifest_findings(repo, "HEAD", UNIT)
    expect("the marketplace reader refuses more than one entry for the unit", len(findings) == 1 and "2 entries resolve" in findings[0], str(findings))
    for script, args in (("check_release_version.py", ["verify", UNIT, "--head-ref", "HEAD"]), ("check_bump_state.py", ["verify", UNIT])):
        r = subprocess.run([sys.executable, str(SCRIPTS / script), *args, "--repo-root", str(repo)], capture_output=True, text=True)
        expect(f"{script} refuses a second marketplace entry", r.returncode == 1 and "2 entries resolve" in r.stderr, r.stdout + r.stderr)
    tmp.cleanup()

    # a commit that says chore(release) but changes more is an ordinary commit
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    write(repo, f"{UNIT}/fix.md", "a\n"); commit(repo, "fix(plugin): correct a detail")
    write(repo, f"{UNIT}/feature.md", "a\n"); sneaky = commit(repo, "chore(release): 0.1.1")
    expect("a release-shaped commit that also adds a bundle file is not recognised as the release commit", bool(lib.prepare_commit_findings(repo, sneaky, UNIT)))
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("... and it is classified like any other commit, with its content", cls.content_head == sneaky and len(cls.survivors) == 2, f"{cls.content_head} {len(cls.survivors)}")
    tmp.cleanup()

    # a tag on the content head is still the baseline
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    sh(repo, "git", "commit", "-q", "--allow-empty", "-m", "chore(release): 0.1.0")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("a staging branch that is only a release commit on the tagged commit is judged against that tag, not as a first release",
           cls.outcome == "none" and cls.baseline is not None and cls.baseline.tag == f"{NAME}--v0.1.0", str(cls.outcome))
    # a tag that is not on main's first-parent line is not the baseline
    sh(repo, "git", "checkout", "-q", "-b", "side", base)
    write(repo, f"{UNIT}/side.md", "a\n"); side = commit(repo, "fix(plugin): a side change")
    sh(repo, "git", "tag", "-a", f"{NAME}--v0.5.0", "-m", "side", side)
    sh(repo, "git", "checkout", "-q", "staging")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("a release tag that is not on main's first-parent line does not become the baseline", cls.baseline is not None and cls.baseline.tag == f"{NAME}--v0.1.0", str(cls.baseline))
    tmp.cleanup()

    # the standing-revert check: a revert that was cancelled by a later revert stands again
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    write(repo, f"{UNIT}/feature.md", "a\n"); f = commit(repo, "feat(skill): add a thing")
    r1 = revert_of(repo, f)
    r2 = revert_of(repo, r1)
    r3 = revert_of(repo, r2)
    # now r1 stands again (r3 cancels r2, which cancelled r1): reverting f once more repeats a standing revert
    sh(repo, "git", "commit", "-q", "--allow-empty", "-m", f"revert: feat(skill): add a thing\n\nThis reverts commit {f}.")
    head = lib.commits_in_range(repo, "HEAD~1..HEAD")[0]
    got = lib.revert_form_findings(repo, head)
    expect("V3 red: a repeated revert is refused when the earlier revert stands again after its own cancellation was reverted",
           any("still stands" in x for x in got), str(got))
    tmp.cleanup()

    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    write(repo, f"{UNIT}/feature.md", "a\n"); f = commit(repo, "feat(skill): add a thing")
    r1 = revert_of(repo, f)
    r2 = revert_of(repo, r1)
    sh(repo, "git", "rm", "-q", f"{UNIT}/feature.md")
    commit(repo, f"revert: feat(skill): add a thing\n\nThis reverts commit {f}.")
    head = lib.commits_in_range(repo, "HEAD~1..HEAD")[0]
    got = lib.revert_form_findings(repo, head)
    expect("V3 green: a revert after the earlier one was reverted (and not re-reverted) does not repeat a standing one", got == [], str(got))
    tmp.cleanup()


def case_round4() -> None:
    # the version floor: main declares a version that has no tag
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    sh(repo, "git", "checkout", "-q", "main")
    write(repo, f"{UNIT}/feature.md", "x\n")
    data = json.loads((repo / UNIT / ".claude-plugin/plugin.json").read_text()); data["version"] = "0.2.0"
    write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data)
    newmain = commit(repo, "feat(skill): the second release, merged, its tag run interrupted")
    sh(repo, "git", "checkout", "-q", "-b", "staging2")
    write(repo, f"{UNIT}/fix.md", "x\n"); commit(repo, "fix(plugin): an ordinary fix on top of that main")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=newmain)
    expect("V6 red: main declaring 0.2.0 with no tag while 0.1.0 is tagged refuses to classify a fix as 0.1.1",
           any("declares 0.2.0, which has no release tag" in p and "finish that release first" in p for p in cls.problems), str(cls.problems))
    sh(repo, "git", "reset", "-q", "--hard", "HEAD")
    r = subprocess.run([sys.executable, str(SCRIPTS / "check_release_version.py"), "verify", UNIT, "--repo-root", str(repo), "--head-ref", "HEAD", "--main-ref", newmain], capture_output=True, text=True)
    expect("V6 red: the version guard refuses it too, whatever the head declares", r.returncode == 1 and "finish that release first" in r.stderr, r.stdout + r.stderr)
    sh(repo, "git", "tag", "-a", f"{NAME}--v0.2.0", "-m", "r", newmain)
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=newmain)
    expect("V6 green: once 0.2.0 is tagged, the same fix computes 0.2.1", not cls.problems and str(cls.expected) == "0.2.1", str(cls.problems))
    tmp.cleanup()

    # marketplace: one entry per name and per source, whatever the other says
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    data = json.loads((repo / ".claude-plugin/marketplace.json").read_text())
    data["plugins"].append({"name": NAME, "source": "./plugins/another", "description": "same name, other source"})
    write_json(repo, ".claude-plugin/marketplace.json", data); commit(repo, "docs(marketplace): same name, other source")
    got = lib.marketplace_manifest_findings(repo, "HEAD", UNIT)
    expect("a second entry with the same NAME is refused, whatever its source", any("are named" in f for f in got), str(got))
    sh(repo, "git", "reset", "-q", "--hard", base)
    data["plugins"][1] = {"name": "another", "source": f"./{UNIT}/", "description": "same source, other name"}
    write_json(repo, ".claude-plugin/marketplace.json", data); commit(repo, "docs(marketplace): same source, other name")
    got = lib.marketplace_manifest_findings(repo, "HEAD", UNIT)
    expect("a second entry with the same SOURCE is refused, whatever its name", len(got) == 1 and "entries resolve" in got[0], str(got))
    tmp.cleanup()

    # identity
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    expect("identity: engrava in the manifest and the marketplace entry passes", lib.identity_findings(repo, "HEAD", UNIT) == [])
    data = json.loads((repo / ".claude-plugin/marketplace.json").read_text()); data["plugins"][0]["name"] = "other"
    write_json(repo, ".claude-plugin/marketplace.json", data); commit(repo, "docs(marketplace): rename the entry")
    got = lib.identity_findings(repo, "HEAD", UNIT)
    expect("identity red: a marketplace entry that is not named engrava is refused", len(got) == 1 and "marketplace entry" in got[0], str(got))
    tmp.cleanup()

    # revert form compares patches, not blob ids
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    write(repo, f"{UNIT}/notes.md", "".join(f"line {i}\n" for i in range(1, 11))); commit(repo, "docs(plugin): add notes")
    write(repo, f"{UNIT}/notes.md", "".join(f"line {i}\n" if i != 2 else "line two, changed\n" for i in range(1, 11)))
    f = commit(repo, "fix(plugin): change line two")
    write(repo, f"{UNIT}/notes.md", "".join(f"line {i}\n" if i not in (2, 9) else ("line two, changed\n" if i == 2 else "line nine, changed\n") for i in range(1, 11)))
    commit(repo, "fix(plugin): change line nine, unrelated")
    sh(repo, "git", "revert", "--no-commit", f)
    commit(repo, f"revert: fix(plugin): change line two\n\nThis reverts commit {f}.")
    head = lib.commits_in_range(repo, "HEAD~1..HEAD")[0]
    got = lib.revert_form_findings(repo, head)
    expect("V3 green: an exact revert of a change is valid although another line of the same file changed since", got == [], str(got))
    sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
    sh(repo, "git", "revert", "--no-commit", f)
    text = (repo / f"{UNIT}/notes.md").read_text().replace("line 5\n", "line five, also changed\n")
    (repo / f"{UNIT}/notes.md").write_text(text)
    commit(repo, f"revert: fix(plugin): change line two\n\nThis reverts commit {f}.")
    head = lib.commits_in_range(repo, "HEAD~1..HEAD")[0]
    got = lib.revert_form_findings(repo, head)
    expect("V3 red: a revert that also changes another line of the file is refused", any("not exactly the inverse" in x for x in got), str(got))
    tmp.cleanup()


def case_round5() -> None:
    # git's revert merge decides where the inverse goes: a "revert" of another occurrence is refused
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    write(repo, f"{UNIT}/settings.md", "[first]\nmode = old\nkeep = 1\n\n[second]\nmode = new\nkeep = 2\n")
    commit(repo, "docs(plugin): add the settings")
    write(repo, f"{UNIT}/settings.md", "[first]\nmode = new\nkeep = 1\n\n[second]\nmode = new\nkeep = 2\n")
    feature = commit(repo, "feat(plugin): switch the first section to the new mode")
    write(repo, f"{UNIT}/settings.md", "[first]\nmode = new\nkeep = 1\n\n[second]\nmode = old\nkeep = 2\n")
    commit(repo, f"revert: feat(plugin): switch the first section to the new mode\n\nThis reverts commit {feature}.")
    head = lib.commits_in_range(repo, "HEAD~1..HEAD")[0]
    got = lib.revert_form_findings(repo, head)
    expect("V3 red: a revert that changes the second occurrence of the value, leaving the feature in the first, is refused",
           any("does not give the revert's tree" in x for x in got), str(got))
    sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
    write(repo, f"{UNIT}/settings.md", "[first]\nmode = old\nkeep = 1\n\n[second]\nmode = new\nkeep = 2\n")
    commit(repo, f"revert: feat(plugin): switch the first section to the new mode\n\nThis reverts commit {feature}.")
    head = lib.commits_in_range(repo, "HEAD~1..HEAD")[0]
    got = lib.revert_form_findings(repo, head)
    expect("V3 green: the revert of the first occurrence, where the change was made, is valid", got == [], str(got))
    tmp.cleanup()

    # the bundle's launcher: the specifier is the value of --from, and a swap is a change
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    mcp = json.loads((repo / UNIT / ".mcp.json").read_text())
    mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp", "engrava-mcp>=0.8,<0.9"]
    write_json(repo, f"{UNIT}/.mcp.json", mcp)
    commit(repo, "fix(mcp): reorder the launcher's arguments")
    findings = lib.mcp_dependency_shape_findings(repo, "HEAD", UNIT)
    expect("a swap of the specifier and the executable is refused by the shape check (the specifier must follow --from)",
           any("must be the value that follows" in f for f in findings), str(findings))
    r = subprocess.run([sys.executable, str(SCRIPTS / "check_bump_state.py"), "verify", UNIT, "--repo-root", str(repo), "--main-ref", base], capture_output=True, text=True)
    expect("... and by the bump-state guard", r.returncode == 1, r.stdout + r.stderr)
    # arm 11 itself, past the shape precondition: compare two argument lists directly
    import check_bump_state as cbs
    old = {"engrava": {"command": "uvx", "args": ["--from", "engrava-mcp>=0.8,<0.9", "engrava-mcp"]}}
    new = {"engrava": {"command": "uvx", "args": ["--from", "engrava-mcp", "engrava-mcp>=0.8,<0.9"]}}
    expect("arm 11 compares the argument array in order: the swap is a changed server argument list",
           any("arm 11" in f for f in cbs._diff_servers(old, new, set())), str(cbs._diff_servers(old, new, set())))
    expect("arm 11 still lets the specifier's own value change be arm 2's alone", not any("arm 11" in f for f in cbs._diff_servers(old, {"engrava": {"command": "uvx", "args": ["--from", "engrava-mcp>=0.8,<0.10", "engrava-mcp"]}}, set())))
    tmp.cleanup()

    # an ordinary tag named origin/main never stands in for the base
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    write(repo, f"{UNIT}/fix.md", "x\n"); fixc = commit(repo, "fix(plugin): a fix")
    sh(repo, "git", "update-ref", "refs/remotes/origin/main", base)
    sh(repo, "git", "tag", "origin/main", fixc)
    resolved = lib.resolve_main_ref(repo)
    expect("resolve_main_ref returns the full remote-tracking ref, not the abbreviation a tag can shadow", resolved == "refs/remotes/origin/main", resolved)
    expect("the abbreviation itself is ambiguous here (it resolves to the tag), which is why it is never passed on",
           sh(repo, "git", "rev-parse", "origin/main") == fixc and sh(repo, "git", "rev-parse", resolved) == base, "")
    expect("an explicit origin/main is turned into the full ref too", lib.resolve_main_ref(repo, "origin/main") == "refs/remotes/origin/main")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=resolved)
    expect("the classification measures against the real base: the fix is a patch release", str(cls.expected) == "0.1.1" and len(cls.survivors) == 1, str(cls.expected))
    # without the full ref, an explicit abbreviation is refused, never passed on
    sh(repo, "git", "update-ref", "-d", "refs/remotes/origin/main")
    try:
        got, raised = lib.resolve_main_ref(repo, "origin/main"), ""
    except lib.GitError as exc:
        got, raised = "", str(exc)
    expect("an explicit origin/main with no refs/remotes/origin/main is refused, not resolved through the tag of that name",
           "refs/remotes/origin/main does not exist" in raised, f"returned {got!r}")
    sh(repo, "git", "tag", "main", fixc)
    sh(repo, "git", "checkout", "-q", "--detach")
    sh(repo, "git", "branch", "-D", "main")
    try:
        got, raised = lib.resolve_main_ref(repo, "main"), ""
    except lib.GitError as exc:
        got, raised = "", str(exc)
    expect("an explicit main with no refs/heads/main is refused too", "refs/heads/main does not exist" in raised, f"returned {got!r}")
    tmp.cleanup()

    # a mode change of the marketplace manifest or a .gitattributes is a surface change
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    sh(repo, "git", "update-index", "--chmod=+x", ".claude-plugin/marketplace.json")
    sh(repo, "git", "commit", "-q", "-m", "chore(marketplace): make the manifest executable")
    expect("a file-mode change of the marketplace manifest, blob unchanged, differs", lib.surface_differs(repo, base, "HEAD", UNIT))
    sh(repo, "git", "checkout", "-q", base, "--", ".")
    sh(repo, "git", "reset", "-q", "--hard", base)
    write(repo, ".gitattributes", "*.md text eol=crlf\n"); commit(repo, "chore(repo): checkout line endings")
    expect("a root .gitattributes changes the installed surface", lib.surface_differs(repo, base, "HEAD", UNIT))
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("... and is classified as a patch rather than left unexplained", not cls.problems and str(cls.expected) == "0.1.1", str(cls.problems))
    tmp.cleanup()


def case_attribute_scope() -> None:
    """The attributes git applies to each installed file are part of the
    installed surface, as git reports them at each revision. A `.gitattributes`
    that reaches no installed file, or an edit that changes nothing git applies,
    releases nothing; one that changes an installed file's attributes is a
    patch. A git that cannot report them refuses."""
    for path, text in (("docs/.gitattributes", "*.md text eol=crlf\n"), ("plugins/other/.gitattributes", "*.md text eol=crlf\n"),
                       (".claude-plugin/.gitattributes", "*.md text eol=crlf\n"), (".gitattributes", "# a comment only\n"),
                       (".gitattributes", "*.unknown-kind binary\n")):
        tmp = tempfile.TemporaryDirectory()
        repo, base = make_repo(Path(tmp.name))
        write(repo, path, text)
        commit(repo, "chore(repo): an attributes file")
        cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
        expect(f"V2 green: {path} ({text.strip()}) releases nothing (no installed file's attributes change)",
               not cls.problems and cls.outcome == "none" and not lib.surface_differs(repo, base, "HEAD", UNIT), f"{cls.outcome} {cls.problems}")
        surface = lib.unit_surface_commits(repo, lib.commits_in_range(repo, f"{base}..HEAD"), UNIT)
        expect(f"V2 green: ... and the commit that adds it is not on the surface", surface == [], str(surface))
        tmp.cleanup()

    # a comment-only edit of an attributes file that does apply releases nothing
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    write(repo, ".gitattributes", "*.md text eol=crlf\n")
    manifest = read_json(repo, f"{UNIT}/.claude-plugin/plugin.json"); manifest["version"] = "0.1.1"
    write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", manifest)
    released = commit(repo, "chore(release): 0.1.1")
    sh(repo, "git", "tag", "-a", f"{NAME}--v0.1.1", "-m", "release", released)
    write(repo, ".gitattributes", "# line endings for Markdown\n*.md text eol=crlf\n")
    commit(repo, "chore(repo): explain the line endings")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=released)
    expect("V2 green: a comment-only edit of an attributes file that applies releases nothing",
           not cls.problems and cls.outcome == "none" and not lib.surface_differs(repo, released, "HEAD", UNIT), f"{cls.outcome} {cls.problems}")
    tmp.cleanup()

    for path, text in ((".gitattributes", "*.md text eol=crlf\n"), ("plugins/.gitattributes", "*.md text eol=crlf\n"),
                       (f"{UNIT}/.gitattributes", "*.md text eol=crlf\n"), (".claude-plugin/.gitattributes", "*.json text eol=crlf\n")):
        tmp = tempfile.TemporaryDirectory()
        repo, base = make_repo(Path(tmp.name))
        write(repo, path, text)
        commit(repo, "chore(repo): checkout line endings")
        cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
        expect(f"V2 red: {path} ({text.strip()}) changes an installed file's attributes and is a patch",
               not cls.problems and cls.outcome == "release" and str(cls.expected) == "0.1.1" and lib.surface_differs(repo, base, "HEAD", UNIT),
               f"{cls.outcome} {cls.expected} {cls.problems}")
        tmp.cleanup()

    # git that cannot report the attributes at a revision refuses
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    write(repo, ".gitattributes", "*.md text eol=crlf\n")
    commit(repo, "chore(repo): checkout line endings")
    stub = Path(tmp.name) / "bin"
    stub.mkdir()
    real_git = shutil.which("git")
    (stub / "git").write_text(f'#!/bin/sh\nfor a in "$@"; do [ "$a" = check-attr ] && {{ echo "error: unknown option source" >&2; exit 129; }}; done\nexec {real_git} "$@"\n')
    (stub / "git").chmod(0o755)
    saved = os.environ["PATH"]
    os.environ["PATH"] = f"{stub}:{saved}"
    try:
        try:
            got, raised = lib.surface_differs(repo, base, "HEAD", UNIT), ""
        except lib.GitError as exc:
            got, raised = None, str(exc)
        expect("a git that cannot report attributes at a revision refuses, never reads as no change",
               "cannot report the attributes" in raised, f"returned {got!r}")
    finally:
        os.environ["PATH"] = saved
    tmp.cleanup()


def case_absent_marketplace_manifest() -> None:
    """A commit that adds the marketplace manifest, or removes it, is a surface
    change the classifier sizes; it never crashes on the absent entry."""
    from fixtures import init_repo, empty_root  # noqa: E402
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo = init_repo(root)
    base = empty_root(repo)
    sh(repo, "git", "checkout", "-q", "-b", "release/engrava-v0.1.0")
    write_json(repo, ".claude-plugin/marketplace.json", {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]})
    added = commit(repo, "chore(marketplace): add the marketplace manifest on its own")
    write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", {"name": NAME, "version": "0.1.0", "description": "d"})
    commit(repo, "feat(plugin): add the bundle")
    try:
        surface = lib.unit_surface_commits(repo, lib.commits_in_range(repo, f"{base}..HEAD"), UNIT)
        crashed = ""
    except IndexError as exc:
        surface, crashed = [], f"IndexError: {exc}"
    expect("a commit that adds the marketplace manifest on its own is classified, not a crash", not crashed, crashed)
    expect("... and it is on the installed surface", any(c.sha == added for c in surface), str([c.header for c in surface]))
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("... and the first release is classified", not cls.problems and cls.outcome == "first-release", str(cls.problems))
    tmp.cleanup()

    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    sh(repo, "git", "rm", "-q", ".claude-plugin/marketplace.json")
    removed = commit(repo, "chore(marketplace): remove the marketplace manifest")
    try:
        surface = lib.unit_surface_commits(repo, lib.commits_in_range(repo, f"{base}..HEAD"), UNIT)
        differs = lib.surface_differs(repo, base, "HEAD", UNIT)
        crashed = ""
    except IndexError as exc:
        surface, differs, crashed = [], False, f"IndexError: {exc}"
    expect("a commit that removes the marketplace manifest is classified, not a crash", not crashed, crashed)
    expect("... it is on the installed surface, and the surface differs from the release",
           [c.sha for c in surface] == [removed] and differs, f"{[c.header for c in surface]} {differs}")
    tmp.cleanup()

    # a root commit that adds only the marketplace manifest: nothing comes before it
    tmp = tempfile.TemporaryDirectory()
    repo = init_repo(Path(tmp.name))
    write_json(repo, ".claude-plugin/marketplace.json", {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]})
    root = commit(repo, "chore(marketplace): add the marketplace manifest")
    try:
        surface, crashed = lib.unit_surface_commits(repo, lib.commits_in_range(repo, root), UNIT), ""
    except (IndexError, lib.GitError) as exc:
        surface, crashed = [], f"{type(exc).__name__}: {exc}"
    expect("a root commit that adds only the marketplace manifest is on the surface, not an error", [c.sha for c in surface] == [root] and not crashed, crashed or str(surface))
    tmp.cleanup()

    # main's version is a floor only when it can be read; an unreadable one is a problem, not skipped
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    sh(repo, "git", "checkout", "-q", "main")
    data = json.loads((repo / UNIT / ".claude-plugin/plugin.json").read_text()); data["version"] = "one point two"
    write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data); main_head = commit(repo, "chore(plugin): an unreadable version on main")
    sh(repo, "git", "checkout", "-q", "-B", "staging", main_head)
    write(repo, f"{UNIT}/fix.md", "x\n"); commit(repo, "fix(plugin): a fix")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=main_head)
    expect("a main whose manifest version is not X.Y.Z is a problem for the classifier, not a skipped floor", any("not X.Y.Z" in p for p in cls.problems), str(cls.problems))
    tmp.cleanup()


def case_revert_merge() -> None:
    """A revert is exact when git's own revert merge (`merge-tree` with the
    reverted commit as its base) completes without a conflict and gives the
    revert's tree."""
    def head_findings(repo: Path) -> list[str]:
        return lib.revert_form_findings(repo, lib.commits_in_range(repo, "HEAD~1..HEAD")[0])

    def block(name: str, value: str) -> str:
        # the identifying line is more than three lines from the changed one, and the
        # three lines on each side of the changed line are the same in every block
        return f"[{name}]\nowner = team\nretries = 3\ntimeout = 30\nlevel = info\nenabled = {value}\nlevel = info\ntimeout = 30\nretries = 3\n\n"

    filler = "".join(f"# note {i}\n" for i in range(len(block("x", "no").splitlines())))

    def settings(alpha: str, beta: str, inserted: bool = False) -> str:
        return (filler if inserted else "") + block("alpha", alpha) + block("beta", beta)

    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    path = f"{UNIT}/settings.ini"
    write(repo, path, settings("no", "no")); commit(repo, "docs(plugin): add the settings")
    write(repo, path, settings("no", "yes"))
    feature = commit(repo, "feat(plugin): enable beta")
    # meanwhile: alpha is enabled too, and a block of notes moves alpha to beta's old lines
    write(repo, path, settings("yes", "yes", inserted=True)); commit(repo, "feat(plugin): enable alpha, with notes")
    after_insert = (repo / path).read_text().splitlines()
    feature_lines = settings("no", "yes").splitlines()
    beta_line = next(i for i, line in enumerate(feature_lines) if line == "enabled = yes")
    expect("setup: after the insertion, alpha's changed line sits where beta's was, with the same three lines around it",
           after_insert[beta_line] == "enabled = yes" and after_insert[beta_line - 5] == "[alpha]" and feature_lines[beta_line - 5] == "[beta]"
           and after_insert[beta_line - 3:beta_line] == feature_lines[beta_line - 3:beta_line]
           and after_insert[beta_line + 1:beta_line + 4] == feature_lines[beta_line + 1:beta_line + 4], "\n".join(after_insert))
    # the wrong revert undoes alpha, which sits at beta's old position: beta stays enabled
    write(repo, path, settings("no", "yes", inserted=True))
    commit(repo, f"revert: feat(plugin): enable beta\n\nThis reverts commit {feature}.")
    got = head_findings(repo)
    expect("V3 red: a revert that undoes the identical block that moved into the original's position, not the original, is refused",
           any("does not give the revert's tree" in x for x in got), str(got))
    sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
    revert_of(repo, feature)
    expect("setup: git revert itself undoes beta", (repo / path).read_text() == settings("yes", "no", inserted=True), (repo / path).read_text())
    got = head_findings(repo)
    expect("V3 green: the revert git computes, which undoes beta, passes", got == [], str(got))
    tmp.cleanup()

    # an exact revert made after an unrelated edit two lines from the reverted one
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    path = f"{UNIT}/notes.md"
    lines = [f"line {i}\n" for i in range(1, 13)]
    write(repo, path, "".join(lines)); commit(repo, "docs(plugin): add notes")
    lines[5] = "line six, changed\n"
    write(repo, path, "".join(lines)); feature = commit(repo, "fix(plugin): change line six")
    lines[7] = "line eight, changed too\n"
    write(repo, path, "".join(lines)); commit(repo, "fix(plugin): change line eight, unrelated")
    revert_of(repo, feature)
    got = head_findings(repo)
    expect("V3 green: an exact revert made after an unrelated edit within the patch's context lines passes", got == [], str(got))
    tmp.cleanup()

    # a revert whose merge conflicts, resolved by hand
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    path = f"{UNIT}/notes.md"
    write(repo, path, "alpha\nbeta\ngamma\n"); commit(repo, "docs(plugin): add notes")
    write(repo, path, "alpha\nbeta, changed\ngamma\n"); feature = commit(repo, "fix(plugin): change beta")
    write(repo, path, "alpha\nbeta, changed again\ngamma\n"); commit(repo, "fix(plugin): change beta again")
    conflict = subprocess.run(["git", "revert", "--no-commit", feature], cwd=repo, capture_output=True, text=True)
    expect("setup: git revert stops on a conflict", conflict.returncode != 0, conflict.stdout + conflict.stderr)
    write(repo, path, "alpha\nbeta\ngamma\n")
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "-c", "core.editor=true", "commit", "-q", "-m", f"revert: fix(plugin): change beta\n\nThis reverts commit {feature}.")
    got = head_findings(repo)
    expect("V3 red: a revert that needed a hand-resolved conflict is refused", any("conflict" in x for x in got), str(got))
    tmp.cleanup()

    # a git too old for merge-tree --merge-base is an error, never a pass
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    write(repo, f"{UNIT}/feature.md", "a\n"); feature = commit(repo, "feat(skill): add a thing in the bundle")
    revert_of(repo, feature)
    real_version = lib._git_version
    lib._git_version = lambda repo_root: (2, 39)
    try:
        got, raised = head_findings(repo), ""
    except lib.GitError as exc:
        got, raised = [], str(exc)
    finally:
        lib._git_version = real_version
    expect("V3 red: with a git older than 2.40 the revert check fails with a message instead of passing", "2.40 or later" in raised, f"{raised!r} {got}")
    tmp.cleanup()

    # a feature edits a file, a later commit renames it, and git reverts the
    # feature cleanly at the new path; an intervening executable-bit change
    # likewise leaves an exact revert exact
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    old_path, new_path = f"{UNIT}/notes.md", f"{UNIT}/guide.md"
    text = "".join(f"line {i}\n" for i in range(1, 13))
    write(repo, old_path, text); commit(repo, "docs(plugin): add notes")
    write(repo, old_path, text.replace("line 6\n", "line six, changed\n")); feature = commit(repo, "fix(plugin): change line six")
    sh(repo, "git", "mv", old_path, new_path); commit(repo, "docs(plugin): rename the notes to the guide")
    revert_of(repo, feature)
    expect("setup: git reverts the feature at the renamed path", (repo / new_path).read_text() == text and not (repo / old_path).exists(), "")
    got = head_findings(repo)
    expect("V3 green: an exact revert at the path the file was renamed to passes (the changed paths differ, the revert merge decides)", got == [], str(got))
    sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
    (repo / new_path).chmod(0o755); commit(repo, "chore(plugin): make the guide executable")
    revert_of(repo, feature)
    got = head_findings(repo)
    expect("V3 green: ... and so does one made after an intervening executable-bit change", got == [], str(got))
    write(repo, new_path, text + "an extra line\n"); sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-q", "--amend", "--no-edit")
    got = head_findings(repo)
    expect("V3 red: ... while the same revert carrying another edit is refused", any("does not give the revert's tree" in x for x in got), str(got))
    tmp.cleanup()

    # a revert of the root commit takes the empty tree as the other side
    tmp = tempfile.TemporaryDirectory()
    repo = init_repo(Path(tmp.name))
    write(repo, "NOTES.md", "a\n"); root = commit(repo, "docs(repo): add notes")
    revert_of(repo, root)
    got = head_findings(repo)
    expect("V3 green: an exact revert of a root commit passes", got == [], str(got))
    tmp.cleanup()

    # a revert of a merge commit depends on the parent chosen, so it is refused
    # even when it is exactly what `git revert -m 1` makes
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name))
    sh(repo, "git", "checkout", "-q", "-b", "side")
    write(repo, f"{UNIT}/side.md", "a\n"); commit(repo, "docs(plugin): add a side note")
    sh(repo, "git", "checkout", "-q", "staging")
    sh(repo, "git", "merge", "-q", "--no-ff", "side", "-m", "docs(plugin): merge the side note")
    merge = sh(repo, "git", "rev-parse", "HEAD")
    sh(repo, "git", "revert", "--no-commit", "-m", "1", merge)
    sh(repo, "git", "-c", "core.editor=true", "commit", "-q", "-m", f"revert: docs(plugin): merge the side note\n\nThis reverts commit {merge}.")
    got = head_findings(repo)
    expect("V3 red: a revert of a merge commit is refused, though git revert -m 1 made it", any("reverts a merge commit" in x for x in got), str(got))
    tmp.cleanup()


def _hide_blob(repo: Path, ref: str, path: str):
    """Make the blob of `path` at `ref` unreadable by removing its loose object
    file; returns a function that puts it back."""
    oid = sh(repo, "git", "rev-parse", f"{ref}:{path}")
    obj = repo / ".git" / "objects" / oid[:2] / oid[2:]
    assert obj.is_file(), f"{path} at {ref} is not a loose object"
    data = obj.read_bytes()
    obj.unlink()

    def restore() -> None:
        obj.write_bytes(data)
    return restore


def _script(repo: Path, script: str, *args: str) -> tuple[int, str]:
    result = subprocess.run([sys.executable, str(repo / "scripts" / script), *args], cwd=repo, capture_output=True, text=True)
    return result.returncode, result.stdout + result.stderr


def case_floor_without_tags() -> None:
    """The version main declares is a floor whether or not a release tag is
    found here. With no release tag in the clone, origin (a local bare
    repository in these tests) is asked which tags it holds: a tag there means
    the clone lacks the tags, and refuses; none there and main at 0.1.0 is the
    first release merged and not yet tagged, sized as the first release; none
    there and any other version refuses; an origin that cannot be asked
    refuses. A checkout that declares its tags complete is not asked."""
    def clone_of(root: Path, origin: Path, *flags: str) -> Path:
        clone = root / "clone"
        sh(root, "git", "clone", "-q", *flags, f"file://{origin}", str(clone))
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "T"), ("commit.gpgsign", "false")):
            sh(clone, "git", "config", key, value)
        return clone

    def classify(clone: Path, complete: bool = False):
        saved = os.environ.pop(lib.TAGS_COMPLETE_ENV, None)
        if complete:
            os.environ[lib.TAGS_COMPLETE_ENV] = "1"
        try:
            return lib.classify_release(clone, UNIT, "HEAD", main_ref="refs/remotes/origin/main")
        finally:
            os.environ.pop(lib.TAGS_COMPLETE_ENV, None)
            if saved is not None:
                os.environ[lib.TAGS_COMPLETE_ENV] = saved

    def shown(cls) -> str:
        return f"{cls.outcome} {cls.expected} {cls.problems}"

    # a --no-tags clone after 0.1.0, whose origin holds the tag
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo, base = real_repo(root)
    sh(repo, "git", "checkout", "-q", "main")
    origin = root / "origin.git"
    sh(root, "git", "clone", "-q", "--bare", str(repo), str(origin))
    expect("(the bare origin holds the release tag)", f"{NAME}--v0.1.0" in sh(origin, "git", "tag", "--list"))
    clone = clone_of(root, origin, "--no-tags")
    sh(clone, "git", "checkout", "-q", "-b", "release/engrava-v0.1.1")
    write(clone, f"{UNIT}/fix.md", "a fix\n"); commit(clone, "fix(plugin): a fix")
    expect("(the clone has no tag)", sh(clone, "git", "tag", "--list") == "")
    cls = classify(clone)
    expect("V4 red: a --no-tags clone whose origin holds a release tag does not size a release as the first one",
           cls.outcome != "first-release" and any("no release tag was found" in p and "declares 0.1.0" in p and f"origin holds {NAME}--v0.1.0" in p for p in cls.problems), shown(cls))
    code, out = run("release_prepare.py", clone, "--main-ref", "refs/remotes/origin/main", local=True)
    expect("V4 red: ... release-prepare refuses there and says to fetch the tags",
           code == 1 and "git fetch --tags" in out and sh(clone, "git", "log", "-1", "--format=%s") == "fix(plugin): a fix", out)
    sh(clone, "git", "fetch", "-q", "--tags")
    cls = classify(clone)
    expect("V4 green: ... and once the tags are fetched the fix is a patch, 0.1.1", not cls.problems and str(cls.expected) == "0.1.1", shown(cls))
    tmp.cleanup()

    def untagged(version: str):
        """A main that declares `version` with no release tag anywhere: an
        empty root, then the merged release commit; a bare origin of it; a
        clone with a correction branch."""
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        repo = init_repo(root)
        from fixtures import empty_root  # noqa: E402
        empty_root(repo)
        scaffold(repo, version); commit(repo, f"chore(release): engrava {version}")
        origin = root / "origin.git"
        sh(root, "git", "clone", "-q", "--bare", str(repo), str(origin))
        clone = clone_of(root, origin)
        sh(clone, "git", "checkout", "-q", "-b", f"release/engrava-v{version}")
        write(clone, f"{UNIT}/fix.md", "a correction\n"); commit(clone, "fix(plugin): correct the release")
        return tmp, clone

    tmp, clone = untagged("0.1.0")
    expect("(no release tag here or on origin)", sh(clone, "git", "tag", "--list") == "" and sh(clone, "git", "ls-remote", "--tags", "origin") == "")
    cls = classify(clone)
    expect("V4 green: no release tag on origin and main at 0.1.0 (merged, not yet tagged): the correction branch is sized as the first release, 0.1.0",
           cls.outcome == "first-release" and str(cls.expected) == "0.1.0" and not cls.problems, shown(cls))
    sh(clone, "git", "remote", "set-url", "origin", str(Path(tmp.name) / "no-such-origin.git"))
    cls = classify(clone)
    expect("V4 red: ... the same clone with an origin that cannot be reached refuses and says why, never the first release",
           cls.outcome != "first-release" and any("origin cannot be asked" in p and "could not be reached" in p for p in cls.problems), shown(cls))
    main_sha = sh(clone, "git", "rev-parse", "refs/remotes/origin/main")
    sh(clone, "git", "remote", "remove", "origin")
    sh(clone, "git", "update-ref", "refs/remotes/origin/main", main_sha)
    cls = classify(clone)
    expect("V4 red: ... and so does the same clone with no origin remote",
           cls.outcome != "first-release" and any("no origin remote" in p for p in cls.problems), shown(cls))
    cls = classify(clone, complete=True)
    expect("V4 green: ... while a checkout that declares its tags complete (CI) is decided by its local tags: 0.1.0",
           cls.outcome == "first-release" and str(cls.expected) == "0.1.0" and not cls.problems, shown(cls))
    tmp.cleanup()

    tmp, clone = untagged("0.2.0")
    cls = classify(clone)
    expect("V4 red: no release tag on origin and main at 0.2.0 refuses: only 0.1.0 may stand without a tag",
           cls.outcome != "first-release" and cls.expected is None and any("declares 0.2.0" in p and "only 0.1.0" in p for p in cls.problems), shown(cls))
    cls = classify(clone, complete=True)
    expect("V4 red: ... and so it does where the tags are declared complete",
           cls.outcome != "first-release" and any("only 0.1.0" in p for p in cls.problems), shown(cls))
    tmp.cleanup()


def case_unreadable_file() -> None:
    """A file that is in the tree but cannot be read is an error, never an
    absent file: absence is decided by `git ls-tree`, and every reader turns
    the error into a finding or a non-zero exit."""
    tmp = tempfile.TemporaryDirectory()
    repo, base = make_repo(Path(tmp.name), with_changelog=True)
    changelog = f"{UNIT}/CHANGELOG.md"

    def raises(fn) -> str:
        try:
            got = fn()
        except lib.GitError as exc:
            return str(exc)
        return f"returned {got!r}"

    expect("a file in the tree is read", lib.read_bytes_at(repo, "HEAD", changelog).startswith(b"# Changelog"))
    expect("a path not in the tree is absent (None)", lib.read_bytes_at(repo, "HEAD", f"{UNIT}/NOPE.md") is None)
    got = raises(lambda: lib.read_bytes_at(repo, "HEAD", f"{UNIT}/"))
    expect("a directory path with a trailing slash names no file: absent, never the first entry git lists under it", got == "returned None", got)
    got = raises(lambda: lib.read_bytes_at(repo, "HEAD", f"{UNIT}/*.md"))
    expect("a path is literal, never a pattern: a glob names no file", got == "returned None", got)
    got = raises(lambda: lib.read_bytes_at(repo, "refs/heads/nope", changelog))
    expect("a ref that does not resolve raises, never reads as absent", not got.startswith("returned"), got)
    for name, fn in (("path_exists_at", lambda: lib.path_exists_at(repo, "refs/heads/nope", changelog)),
                     ("list_tree_at", lambda: lib.list_tree_at(repo, "refs/heads/nope", UNIT)),
                     ("list_tracked_entries_at", lambda: lib.list_tracked_entries_at(repo, "refs/heads/nope", UNIT))):
        got = raises(fn)
        expect(f"{name} on a ref that does not resolve raises, never reads as absent or empty", not got.startswith("returned"), got)
    expect("path_exists_at: a file is present, a missing path and a directory are not",
           lib.path_exists_at(repo, "HEAD", changelog) and not lib.path_exists_at(repo, "HEAD", f"{UNIT}/NOPE.md")
           and not lib.path_exists_at(repo, "HEAD", UNIT))
    got = raises(lambda: lib.read_bytes_at(repo, "HEAD", UNIT))
    expect("a directory is not a file: it raises, and its listing is never returned as content", not got.startswith("returned"), got)
    restore = _hide_blob(repo, "HEAD", changelog)
    got = raises(lambda: lib.read_bytes_at(repo, "HEAD", changelog))
    expect("a file whose object cannot be read raises, never reads as absent", "could not read" in got, got)
    restore()
    restore = _hide_blob(repo, "HEAD", f"{UNIT}/.claude-plugin/plugin.json")
    got = raises(lambda: lib.read_manifest_at(repo, "HEAD", f"{UNIT}/.claude-plugin/plugin.json"))
    expect("an unreadable manifest raises through read_manifest_at, never reads as absent", not got.startswith("returned"), got)
    got = raises(lambda: lib.read_json_at(repo, "HEAD", f"{UNIT}/.claude-plugin/plugin.json"))
    expect("... and through read_json_at", not got.startswith("returned"), got)
    restore()
    tmp.cleanup()

    # every script that reads a file at a ref, on its own copy of the scripts
    tmp = tempfile.TemporaryDirectory()
    repo, base = real_repo(Path(tmp.name))
    mcp = f"{UNIT}/.mcp.json"

    def no_traceback(out: str) -> bool:
        return "Traceback" not in out

    restore = _hide_blob(repo, "HEAD", mcp)
    code, out = _script(repo, "check_release_version.py", "verify", UNIT, "--main-ref", base)
    expect("the version guard: an unreadable .mcp.json is a finding that it cannot be read, not that it is absent",
           code == 1 and "cannot be read" in out and "is absent" not in out and no_traceback(out), out)
    restore()

    readme = f"{UNIT}/README.md"
    restore = _hide_blob(repo, "HEAD", readme)
    code, out = _script(repo, "check_readme_range_consistency.py", "verify", UNIT, "--ref", "HEAD")
    expect("the README range check: an unreadable README is a finding with git's reason",
           code == 1 and f"{readme}: could not be read at HEAD (" in out and no_traceback(out), out)
    restore()

    restore = _hide_blob(repo, "HEAD", changelog)
    code, out = _script(repo, "release_tag.py", "notes", "--version", "0.1.0")
    expect("the release notes: an unreadable CHANGELOG refuses on one line, and is not called absent",
           code == 1 and "does not exist" not in out and len(out.strip().splitlines()) == 1 and no_traceback(out), out)
    restore()

    sh(repo, "git", "checkout", "-q", "-b", "release/engrava-v0.1.1")
    write(repo, f"{UNIT}/fix.md", "a fix\n"); commit(repo, "fix(plugin): a fix")
    restore = _hide_blob(repo, "HEAD", changelog)
    head = sh(repo, "git", "rev-parse", "HEAD")
    code, out = prepare_release(repo, base)
    expect("release-prepare: an unreadable CHANGELOG refuses on one line, and nothing is written or committed",
           code == 1 and "REFUSED" in out and len(out.strip().splitlines()) == 1 and no_traceback(out)
           and sh(repo, "git", "rev-parse", "HEAD") == head and sh(repo, "git", "status", "--porcelain") == "", out)
    restore()
    code, out = prepare_release(repo, base)
    expect("(release-prepare runs once the CHANGELOG reads again)", code == 0, out)
    restore = _hide_blob(repo, "HEAD", changelog)
    code, out = _script(repo, "check_release_pull_request.py", "--main-ref", base, "--host-validator", "skip")
    expect("the release check: an unreadable CHANGELOG is refused as unreadable, not as absent",
           code == 1 and "cannot be read" in out and "does not exist" not in out and no_traceback(out), out)
    restore()
    tmp.cleanup()


def case_unresolvable_base() -> None:
    """Every script that measures against main exits non-zero with one line
    when the base does not resolve: an explicit ref that names no commit, or no
    main at all."""
    tmp = tempfile.TemporaryDirectory()
    repo, base = real_repo(Path(tmp.name))
    write(repo, f"{UNIT}/fix.md", "a fix\n"); commit(repo, "fix(plugin): a fix")
    sh(repo, "git", "checkout", "-q", "-b", "release/engrava-v0.1.1")
    scripts = [
        ("audit_release_tag.py",),
        ("check_bump_state.py", "verify", UNIT),
        ("check_no_release_pull_request.py", "--lane-state", "open"),
        ("check_release_pull_request.py", "--host-validator", "skip"),
        ("check_release_version.py", "verify", UNIT),
        ("release_missing.py",),
        ("release_prepare.py",),
    ]

    def one_line_refusal(code: int, out: str) -> bool:
        lines = out.strip().splitlines()
        return code != 0 and "Traceback" not in out and len(lines) == 1

    for ref, why in (("refs/heads/nope", "does not resolve to a commit"), ("origin/main", "refs/remotes/origin/main does not exist")):
        for script, *args in scripts:
            code, out = _script(repo, script, *args, "--main-ref", ref)
            expect(f"{script} with the base {ref}: one line, non-zero", one_line_refusal(code, out) and why in out, f"exit {code}\n{out}")
    for script in ("check_commit_grammar.sh", "check_private_names_local.sh"):
        result = subprocess.run(["bash", str(repo / "scripts" / script), "refs/heads/nope"], cwd=repo, capture_output=True, text=True)
        out = result.stdout + result.stderr
        expect(f"{script} with a base that does not resolve: one line, non-zero",
               one_line_refusal(result.returncode, out) and "does not resolve to a commit" in out, f"exit {result.returncode}\n{out}")
    sh(repo, "git", "branch", "-m", "main", "trunk")
    for script, *args in scripts:
        if script in ("check_bump_state.py", "check_release_version.py"):
            args = [*args, "--default-main-ref"]
        code, out = _script(repo, script, *args)
        expect(f"{script} with no main at all: one line, non-zero", one_line_refusal(code, out) and "neither" in out, f"exit {code}\n{out}")
    tmp.cleanup()


def case_tracked_attributes_only() -> None:
    """Only the tracked `.gitattributes` files count. A personal attributes
    file (core.attributesFile, $XDG_CONFIG_HOME/git/attributes,
    ~/.config/git/attributes) or the clone's own info/attributes that already
    sets what the tracked file adds would hide the change if git read it; each
    leaves the result as it is without them."""
    rule = "*.md text eol=crlf\n"

    def personal(root: Path, repo: Path, kind: str) -> dict[str, str]:
        if kind == "core.attributesFile":
            (root / "mine").write_text(rule)
            (root / "global-config").write_text(f"[core]\n\tattributesFile = {root / 'mine'}\n")
            return {"GIT_CONFIG_GLOBAL": str(root / "global-config")}
        if kind == "core.attributesFile given on the command line":
            (root / "mine").write_text(rule)
            return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.attributesFile", "GIT_CONFIG_VALUE_0": str(root / "mine")}
        if kind == "XDG_CONFIG_HOME/git/attributes":
            (root / "xdg" / "git").mkdir(parents=True)
            (root / "xdg" / "git" / "attributes").write_text(rule)
            return {"XDG_CONFIG_HOME": str(root / "xdg")}
        if kind == "~/.config/git/attributes":
            (root / "home" / ".config" / "git").mkdir(parents=True)
            (root / "home" / ".config" / "git" / "attributes").write_text(rule)
            return {"HOME": str(root / "home"), "XDG_CONFIG_HOME": ""}
        info = Path(sh(repo, "git", "rev-parse", "--path-format=absolute", "--git-common-dir")) / "info"
        info.mkdir(exist_ok=True)
        (info / "attributes").write_text(rule)
        return {}

    for kind in ("core.attributesFile", "core.attributesFile given on the command line", "XDG_CONFIG_HOME/git/attributes",
                 "~/.config/git/attributes", "info/attributes"):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        repo, base = make_repo(root)
        write(repo, ".gitattributes", rule)
        commit(repo, "chore(repo): checkout line endings")
        extra = personal(root, repo, kind)
        saved = {name: os.environ.get(name) for name in extra}
        os.environ.update(extra)
        try:
            seen = sh(repo, "git", "check-attr", "eol", "--", f"{UNIT}/README.md")
            expect(f"(setup: git itself reads {kind} here)", "crlf" in seen, seen)
            cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
            expect(f"V2 red: a tracked .gitattributes that changes an installed file's attributes is a patch even where {kind} already sets the same",
                   not cls.problems and cls.outcome == "release" and str(cls.expected) == "0.1.1" and lib.surface_differs(repo, base, "HEAD", UNIT),
                   f"{cls.outcome} {cls.expected} {cls.problems}")
            expect(f"V2 green: ... and the attributes reported at the base are the tracked ones only (no eol from {kind})",
                   all(("eol", "crlf") not in pairs for pairs in lib.surface_attributes(repo, base, UNIT).values()), "")
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        tmp.cleanup()


def case_remote_state() -> None:
    """Locally, main and the release tags are read as origin (a local bare
    repository here) holds them: a fresh clone passes; a stale origin/main, a
    release tag the clone lacks, and an origin that cannot be reached each
    refuse, with "fetch first" for the first two. Everywhere, CI included, a
    release tag whose commit declares another version is refused."""
    # a mistaken local tag: engrava--v0.9.0 on a commit whose manifest says 0.1.0
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo, base = real_repo(root)
    sh(repo, "git", "tag", "-a", f"{NAME}--v0.9.0", "-m", "a mistake", base)
    skill = repo / UNIT / "skills/memory/SKILL.md"
    skill.write_text(skill.read_text() + "\nA documentation change.\n")
    commit(repo, "docs(skill): clarify the memory skill")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V4 red: a local release tag engrava--v0.9.0 on a commit declaring 0.1.0 is refused, never sized from (0.9.1)",
           cls.expected is None and any(f"{NAME}--v0.9.0" in p and "declares '0.1.0', not 0.9.0" in p for p in cls.problems), f"{cls.outcome} {cls.expected} {cls.problems}")
    sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.9.1")
    code, out = run("release_prepare.py", repo, "--main-ref", base)
    expect("V4 red: ... release-prepare refuses it too, with the CI flag set (the check is not local only)",
           code == 1 and "declares '0.1.0', not 0.9.0" in out and "0.9.1" not in sh(repo, "git", "log", "-1", "--format=%s"), out)
    sh(repo, "git", "tag", "-d", f"{NAME}--v0.9.0")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V4 green: ... and without the mistaken tag the change is a patch, 0.1.1", not cls.problems and str(cls.expected) == "0.1.1", f"{cls.problems}")
    tmp.cleanup()

    # a fresh clone of a bare origin, then origin moves on
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo, base = real_repo(root)
    sh(repo, "git", "checkout", "-q", "main")
    origin = root / "origin.git"
    sh(root, "git", "clone", "-q", "--bare", str(repo), str(origin))
    clone = root / "clone"
    sh(root, "git", "clone", "-q", f"file://{origin}", str(clone))
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "T"), ("commit.gpgsign", "false")):
        sh(clone, "git", "config", key, value)
    sh(clone, "git", "checkout", "-q", "-b", "release/engrava-v0.1.1")
    skill = clone / UNIT / "skills/memory/SKILL.md"
    skill.write_text(skill.read_text() + "\nA fix.\n")
    commit(clone, "fix(skill): correct the memory skill")
    saved = os.environ.pop(lib.TAGS_COMPLETE_ENV, None)
    try:
        expect("V4 green: a fresh clone holds main and the tags as origin does", lib.remote_state_problems(clone) == [], str(lib.remote_state_problems(clone)))
        code, out = run("check_bump_state.py", clone, "verify", UNIT, "--main-ref", "refs/remotes/origin/main", local=True)
        expect("V4 green: ... and the bump-state guard runs in it as a maintainer's clone", code == 0, out)
        # origin's main moves on: a commit lands there that this clone has not fetched
        write(repo, "NOTES.md", "a later note\n"); commit(repo, "docs(repo): a later note")
        sh(origin, "git", "fetch", "-q", str(repo), "main:main")
        problems = lib.remote_state_problems(clone)
        expect("V4 red: a stale origin/main (origin has moved) refuses with fetch first", any("origin/main" in p and "fetch first" in p for p in problems), str(problems))
        prefixes = {"release_prepare.py": "release-prepare", "check_bump_state.py": "bump-state guard", "check_release_version.py": "release-version guard",
                    "check_release_pull_request.py": "release check", "check_no_release_pull_request.py": "no-release check"}
        for script, args in (("release_prepare.py", ("--main-ref", "refs/remotes/origin/main")),
                             ("check_bump_state.py", ("verify", UNIT, "--main-ref", "refs/remotes/origin/main")),
                             ("check_release_version.py", ("verify", UNIT, "--main-ref", "refs/remotes/origin/main")),
                             ("check_release_pull_request.py", ("--main-ref", "refs/remotes/origin/main", "--host-validator", "skip")),
                             ("check_no_release_pull_request.py", ("--main-ref", "refs/remotes/origin/main", "--lane-state", "open"))):
            code, out = run(script, clone, *args, local=True)
            first = (out.splitlines() or [""])[0]
            expect(f"V4 red: ... {script} refuses there itself, before anything else, with fetch first",
                   code == 1 and first.startswith(f"{prefixes[script]}: REFUSED -- this clone does not hold main and the release tags as origin does")
                   and "fetch first" in out, out)
        os.environ[lib.TAGS_COMPLETE_ENV] = "1"
        code, out = run("release_prepare.py", clone, "--main-ref", "refs/remotes/origin/main")
        del os.environ[lib.TAGS_COMPLETE_ENV]
        expect("V4 green: ... while CI's flag (a fresh full checkout) skips the comparison", "fetch first" not in out, out)
        sh(clone, "git", "fetch", "-q", "--tags", "origin")
        expect("V4 green: once fetched, the clone holds main and the tags as origin does", lib.remote_state_problems(clone) == [], str(lib.remote_state_problems(clone)))
        # a release tag origin holds and the clone lacks
        sh(origin, "git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "tag", "-a", f"{NAME}--v0.2.0", "-m", "release", "main")
        problems = lib.remote_state_problems(clone)
        expect("V4 red: a release tag origin holds and the clone lacks refuses with fetch first",
               any(f"{NAME}--v0.2.0" in p and "lacks" in p and "fetch first" in p for p in problems), str(problems))
        sh(origin, "git", "tag", "-d", f"{NAME}--v0.2.0")
        sh(clone, "git", "remote", "set-url", "origin", str(root / "no-such-origin.git"))
        problems = lib.remote_state_problems(clone)
        expect("V4 red: an origin that cannot be reached refuses", any("could not be reached" in p for p in problems), str(problems))
        sh(clone, "git", "remote", "remove", "origin")
        problems = lib.remote_state_problems(clone)
        expect("V4 red: a clone with no origin refuses", any("no origin remote" in p for p in problems), str(problems))
    finally:
        if saved is not None:
            os.environ[lib.TAGS_COMPLETE_ENV] = saved
    tmp.cleanup()


def case_remote_tags_both_ways() -> None:
    """The clone's release tags must be origin's both ways: a local release tag
    origin lacks (a merged first release tagged by hand while the rehearsal is
    pending) would size a correction as 0.1.1 instead of 0.1.0, so it refuses;
    so does a local tag of the same name on another object."""
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo, base = real_repo(root)
    sh(repo, "git", "tag", "-d", f"{NAME}--v0.1.0")
    sh(repo, "git", "checkout", "-q", "main")
    origin = root / "origin.git"
    sh(root, "git", "clone", "-q", "--bare", str(repo), str(origin))
    clone = root / "clone"
    sh(root, "git", "clone", "-q", f"file://{origin}", str(clone))
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "T"), ("commit.gpgsign", "false"), ("tag.gpgsign", "false")):
        sh(clone, "git", "config", key, value)
    sh(clone, "git", "checkout", "-q", "-b", "release/engrava-v0.1.0")
    skill = clone / UNIT / "skills/memory/SKILL.md"
    skill.write_text(skill.read_text() + "\nA correction.\n")
    commit(clone, "fix(skill): correct the memory skill")
    saved = os.environ.pop(lib.TAGS_COMPLETE_ENV, None)
    try:
        expect("V4 green: (setup) no release tag on either side: the clone is origin's", lib.remote_state_problems(clone) == [], str(lib.remote_state_problems(clone)))
        sh(clone, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", "made by hand", "refs/remotes/origin/main")
        problems = lib.remote_state_problems(clone)
        expect("V4 red: a local release tag origin lacks, while main declares 0.1.0, refuses",
               any(f"{NAME}--v0.1.0" in p and "which origin does not" in p for p in problems), str(problems))
        code, out = run("release_prepare.py", clone, "--main-ref", "refs/remotes/origin/main", local=True)
        expect("V4 red: ... release-prepare refuses it rather than size the correction as 0.1.1",
               code == 1 and "which origin does not" in out and "0.1.1" not in sh(clone, "git", "log", "-1", "--format=%s"), out)
        sh(clone, "git", "tag", "-d", f"{NAME}--v0.1.0")
        sh(origin, "git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "tag", "-a", f"{NAME}--v0.1.0", "-m", "release", "main")
        sh(clone, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", "another object", "refs/remotes/origin/main")
        problems = lib.remote_state_problems(clone)
        expect("V4 red: a local release tag of origin's name on another object refuses", any("holds on another object" in p for p in problems), str(problems))
    finally:
        if saved is not None:
            os.environ[lib.TAGS_COMPLETE_ENV] = saved
    tmp.cleanup()


def case_system_attributes_off() -> None:
    """The attribute comparison runs check-attr with GIT_ATTR_NOSYSTEM=1, so a
    machine-wide attributes file cannot hide a tracked attribute change. A
    system file cannot be faked without root, so a stand-in git records the
    environment each check-attr call gets."""
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo, base = make_repo(root)
    write(repo, ".gitattributes", "*.md text eol=crlf\n")
    commit(repo, "chore(repo): checkout line endings")
    real_git = shutil.which("git")
    stub, log = root / "bin", root / "check-attr.log"
    stub.mkdir()
    (stub / "git").write_text(
        f'#!/bin/sh\nfor a in "$@"; do [ "$a" = check-attr ] && echo "nosystem=${{GIT_ATTR_NOSYSTEM:-unset}}" >> "{log}"; done\n'
        f'exec {real_git} "$@"\n'
    )
    (stub / "git").chmod(0o755)
    saved = os.environ["PATH"]
    os.environ["PATH"] = f"{stub}{os.pathsep}{saved}"
    try:
        differs = lib.surface_differs(repo, base, "HEAD", UNIT)
    finally:
        os.environ["PATH"] = saved
    calls = log.read_text().splitlines() if log.exists() else []
    expect("V2 red: every check-attr call of the attribute comparison runs with GIT_ATTR_NOSYSTEM=1",
           differs and calls and all(line == "nosystem=1" for line in calls), str(calls))
    tmp.cleanup()


def case_revert_proof_everywhere() -> None:
    """A revert cancels its commit only once git's revert merge proves it the
    exact inverse. A conflict-resolved partial revert that keeps the original
    revert message, next to a separate bundle fix, is refused by the classifier,
    so preparation, the release-version guard (the pre-push path) and the
    bump-state guard refuse it too, rather than count only the fix."""
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo, base = real_repo(root)
    sh(repo, "git", "checkout", "-q", "-b", "release/engrava-v0.1.1")
    write(repo, f"{UNIT}/skills/memory/extra-a.md", "a\n")
    write(repo, f"{UNIT}/skills/memory/extra-b.md", "b\n")
    feat = commit(repo, "feat(skill): add two notes")
    (repo / UNIT / "skills/memory/extra-a.md").unlink()
    commit(repo, f"revert: feat(skill): add two notes\n\nThis reverts commit {feat}.")
    skill = repo / UNIT / "skills/memory/SKILL.md"
    skill.write_text(skill.read_text() + "\nA fix.\n")
    commit(repo, "fix(skill): correct the memory skill")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V3 red: a partial revert in the revert form is refused by the classifier, not counted away (never 0.1.1)",
           cls.expected is None and any("not exactly" in p and "inverse" in p for p in cls.problems), f"{cls.outcome} {cls.expected} {cls.problems}")
    for script, args in (("release_prepare.py", ("--main-ref", base)),
                         ("check_release_version.py", ("verify", UNIT, "--head-ref", "HEAD", "--main-ref", base)),
                         ("check_bump_state.py", ("verify", UNIT, "--main-ref", base)),
                         ("check_bump_state.py", ("verify", UNIT, "--base-ref", base))):
        code, out = run(script, repo, *args)
        expect(f"V3 red: ... {script} {args[0]} {args[-2]} refuses it", code == 1 and "inverse" in out, out)
    expect("V3 red: ... and nothing was prepared", sh(repo, "git", "log", "-1", "--format=%s") == "fix(skill): correct the memory skill", "")
    tmp.cleanup()

    # the same before the first release: main is the empty root
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo, base = real_repo(root, released=False)
    sh(repo, "git", "checkout", "-q", "-b", "release/engrava-v0.1.0")
    commit(repo, "feat(plugin): add the memory bundle")
    write(repo, f"{UNIT}/skills/memory/extra-a.md", "a\n")
    write(repo, f"{UNIT}/skills/memory/extra-b.md", "b\n")
    feat = commit(repo, "feat(skill): add two notes")
    (repo / UNIT / "skills/memory/extra-a.md").unlink()
    commit(repo, f"revert: feat(skill): add two notes\n\nThis reverts commit {feat}.")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V3 red: ... and before the first release, where the notes would leave the feature out",
           any("not exactly" in p and "inverse" in p for p in cls.problems), f"{cls.outcome} {cls.expected} {cls.problems}")
    tmp.cleanup()


def case_stale_revert() -> None:
    """A rebase that replays a feature and its revert rewrites the feature's
    hash, while the revert's message still names the old one. That revert names
    a commit that is not its ancestor: it is refused everywhere the classifier
    runs, with a message saying to make the revert again, never left standing
    beside the feature it no longer cancels (which would size MINOR, not PATCH)."""
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo, base = real_repo(root)
    sh(repo, "git", "checkout", "-q", "-b", "release/engrava-v0.1.1")
    write(repo, f"{UNIT}/skills/memory/extra.md", "a\n")
    feat = commit(repo, "feat(skill): add a note")
    sh(repo, "git", "revert", "--no-edit", feat)
    sh(repo, "git", "commit", "-q", "--amend", "-m", f"revert: feat(skill): add a note\n\nThis reverts commit {feat}.")
    skill = repo / UNIT / "skills/memory/SKILL.md"
    skill.write_text(skill.read_text() + "\nA fix.\n")
    commit(repo, "fix(skill): correct the memory skill")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("(setup: before the replay the pair cancels and the fix is a patch, 0.1.1)", not cls.problems and str(cls.expected) == "0.1.1", f"{cls.problems} {cls.expected}")
    # The replay: the same three commits on a new parent, as a rebase leaves them.
    replayed = sh(repo, "git", "rev-list", "--reverse", f"{base}..HEAD").split()
    sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.1.1", base)
    (repo / "NOTES.md").write_text("a note outside the bundle\n")
    commit(repo, "docs(repo): add a note outside the bundle")
    for sha in replayed:
        sh(repo, "git", "cherry-pick", "--allow-empty", sha)
    new_feat = sh(repo, "git", "rev-parse", "HEAD~2")
    expect("(setup: the feature's hash changed and the revert still names the old one)",
           new_feat != feat and f"This reverts commit {feat}." in sh(repo, "git", "log", "-1", "--format=%B", "HEAD~1"), new_feat)
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V3 red: a revert naming a commit that is not its ancestor is refused by the classifier (never sized MINOR, 0.2.0)",
           cls.expected is None and any("not an ancestor" in p and "revert again" in p for p in cls.problems), f"{cls.outcome} {cls.expected} {cls.problems}")
    for script, args in (("release_prepare.py", ("--main-ref", base)),
                         ("check_release_version.py", ("verify", UNIT, "--head-ref", "HEAD", "--main-ref", base)),
                         ("check_bump_state.py", ("verify", UNIT, "--main-ref", base)),
                         ("check_bump_state.py", ("verify", UNIT, "--base-ref", base))):
        code, out = run(script, repo, *args)
        expect(f"V3 red: ... {script} {args[0]} {args[-2]} refuses it and says to make the revert again",
               code == 1 and "not an ancestor" in out and "revert again" in out, out)
    expect("V3 red: ... and nothing was prepared", sh(repo, "git", "log", "-1", "--format=%s") == "fix(skill): correct the memory skill", "")
    tmp.cleanup()

    # the same before the first release, where nothing else would refuse it
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo, base = real_repo(root, released=False)
    sh(repo, "git", "checkout", "-q", "-b", "release/engrava-v0.1.0")
    commit(repo, "feat(plugin): add the memory bundle")
    sh(repo, "git", "commit", "-q", "--allow-empty", "-m",
       f"revert: feat(plugin): add something\n\nThis reverts commit {'1' * 40}.")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V3 red: ... and before the first release, a revert naming a commit the branch does not hold is refused",
           any("not an ancestor" in p for p in cls.problems), f"{cls.outcome} {cls.expected} {cls.problems}")
    tmp.cleanup()


def case_ci_flag_only_on_actions() -> None:
    """CI's shortcut (PLUGIN_RELEASE_TAGS_COMPLETE=1: the checkout's own tags
    decide, origin is not asked) holds only on a GitHub Actions runner. The
    same flag inherited by a shell elsewhere is ignored, and the clone is
    compared with origin as usual."""
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo, base = real_repo(root)
    saved = os.environ.get("GITHUB_ACTIONS")
    try:
        os.environ["PLUGIN_RELEASE_TAGS_COMPLETE"] = "1"
        os.environ["GITHUB_ACTIONS"] = "true"
        expect("V4 green: on a GitHub Actions runner the flag holds and origin is not asked", lib.remote_state_problems(repo) == [], "")
        for value in (None, "", "1", "True", "yes"):
            if value is None:
                os.environ.pop("GITHUB_ACTIONS", None)
            else:
                os.environ["GITHUB_ACTIONS"] = value
            problems = lib.remote_state_problems(repo)
            expect(f"V4 red: with the flag inherited and GITHUB_ACTIONS {'unset' if value is None else repr(value)}, the clone is still compared with origin (none here, so it refuses)",
                   any("no origin remote" in p for p in problems), str(problems))
    finally:
        if saved is None:
            os.environ.pop("GITHUB_ACTIONS", None)
        else:
            os.environ["GITHUB_ACTIONS"] = saved
    sh(repo, "git", "checkout", "-q", "-b", "release/engrava-v0.1.1")
    skill = repo / UNIT / "skills/memory/SKILL.md"
    skill.write_text(skill.read_text() + "\nA fix.\n")
    commit(repo, "fix(skill): correct the memory skill")
    env = {**os.environ, "PLUGIN_RELEASE_TAGS_COMPLETE": "1"}
    env.pop("GITHUB_ACTIONS", None)
    result = subprocess.run([sys.executable, str(repo / "scripts" / "release_prepare.py"), "--main-ref", base], cwd=repo, capture_output=True, text=True, env=env)
    expect("V4 red: release-prepare in a shell that inherited the flag, off GitHub Actions, still asks origin and refuses without it",
           result.returncode == 1 and "origin" in result.stdout + result.stderr and sh(repo, "git", "log", "-1", "--format=%s") == "fix(skill): correct the memory skill",
           result.stdout + result.stderr)
    tmp.cleanup()


def case_tag_appears_after_the_first_comparison() -> None:
    """Off a GitHub Actions runner, a PLUGIN_RELEASE_TAGS_COMPLETE=1 left in the
    environment changes nothing anywhere. Main declares 0.1.0 and no release tag
    exists here or on origin when the clone is first compared with origin; a tag
    then appears on origin. The release-version guard still asks origin when it
    finds no tag here, and refuses 0.1.0 rather than sizing it as the first."""
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    repo, base = real_repo(root)
    sh(repo, "git", "tag", "-d", f"{NAME}--v0.1.0")
    sh(repo, "git", "checkout", "-q", "main")
    origin = root / "origin.git"
    sh(root, "git", "clone", "-q", "--bare", "--no-tags", str(repo), str(origin))
    sh(repo, "git", "remote", "add", "origin", f"file://{origin}")
    sh(repo, "git", "fetch", "-q", "origin")
    sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.1.0", "refs/remotes/origin/main")
    first_comparison = lib.remote_state_problems
    calls = []

    def compare_then_tag(repo_root: Path) -> list[str]:
        problems = first_comparison(repo_root)
        calls.append(problems)
        sh(origin, "git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "tag", "-a",
           f"{NAME}--v0.1.0", "-m", "release", "main")
        return problems

    saved = os.environ.pop("GITHUB_ACTIONS", None)
    os.environ[lib.TAGS_COMPLETE_ENV] = "1"
    lib.remote_state_problems = compare_then_tag
    try:
        import check_release_version as guard
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = guard.main(["check_release_version.py", "verify", UNIT, "--repo-root", str(repo),
                               "--main-ref", "refs/remotes/origin/main"])
    finally:
        lib.remote_state_problems = first_comparison
        if saved is not None:
            os.environ["GITHUB_ACTIONS"] = saved
    expect("(setup: the first comparison with origin found nothing amiss, the tag appeared after it)",
           calls == [[]] and f"{NAME}--v0.1.0" in sh(origin, "git", "tag"), str(calls))
    expect("V4 red: off Actions with the CI flag at 1, a tag that appears on origin after the first comparison still refuses 0.1.0",
           code == 1 and f"origin holds {NAME}--v0.1.0" in err.getvalue(), err.getvalue())
    tmp.cleanup()


def case_ci_flag_read_in_one_place() -> None:
    """PLUGIN_RELEASE_TAGS_COMPLETE and GITHUB_ACTIONS are read in one helper
    alone, `tags_complete_shortcut`; every other place asks it."""
    import ast
    offenders = []
    for path in sorted(SCRIPTS.glob("*.py")):
        tree = ast.parse(path.read_text())
        allowed: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "tags_complete_shortcut" and path.name == "plugin_release_lib.py":
                allowed |= {id(inner) for inner in ast.walk(node)}
            if isinstance(node, ast.Assign) and path.name == "plugin_release_lib.py" and \
                    any(isinstance(t, ast.Name) and t.id == "TAGS_COMPLETE_ENV" for t in node.targets):
                allowed |= {id(inner) for inner in ast.walk(node)}
        for node in ast.walk(tree):
            named = (isinstance(node, ast.Name) and node.id == "TAGS_COMPLETE_ENV") or \
                    (isinstance(node, ast.Attribute) and node.attr == "TAGS_COMPLETE_ENV") or \
                    (isinstance(node, ast.Constant) and isinstance(node.value, str) and
                     ("PLUGIN_RELEASE_TAGS_COMPLETE" in node.value or "GITHUB_ACTIONS" in node.value) and
                     len(node.value) < 40)  # a name, not prose that mentions it
            if named and id(node) not in allowed:
                offenders.append(f"{path.name}:{node.lineno}")
    expect("V4: the CI flag and GITHUB_ACTIONS are read only inside tags_complete_shortcut", not offenders, str(offenders))


def _malformed_revert_repo(root: Path, body: str, released: bool = True) -> tuple[Path, str]:
    """A feature, its revert whose body is `body` instead of the one form, and
    a separate fix, on a release branch."""
    repo, base = real_repo(root, released=released)
    if not released:
        commit(repo, "feat(plugin): add the memory bundle")
    sh(repo, "git", "checkout", "-q", "-b", "release/engrava-v0.1.1" if released else "release/engrava-v0.1.0")
    write(repo, f"{UNIT}/skills/memory/extra.md", "a\n")
    feat = commit(repo, "feat(skill): add a note")
    sh(repo, "git", "revert", "--no-commit", feat)
    commit(repo, "revert: feat(skill): add a note\n\n" + body.format(sha=feat, short=feat[:12]))
    skill = repo / UNIT / "skills/memory/SKILL.md"
    skill.write_text(skill.read_text() + "\nA fix.\n")
    commit(repo, "fix(skill): correct the memory skill")
    return repo, base


def case_malformed_revert() -> None:
    """A `revert:` commit whose body has no line exactly `This reverts commit
    <40-hex>.` cannot be paired; it is refused on every path, naming the one
    form, never counted as an ordinary commit."""
    form = "This reverts commit <full 40-character hash>."
    tmp = tempfile.TemporaryDirectory()
    repo, base = _malformed_revert_repo(Path(tmp.name), "This reverts commit {sha}")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V3 red: a revert whose final period is missing is refused by the classifier, naming the form (never sized 0.2.0)",
           cls.expected is None and any(form in p for p in cls.problems), f"{cls.outcome} {cls.expected} {cls.problems}")
    for script, args in (("release_prepare.py", ("--main-ref", base)),
                         ("check_release_version.py", ("verify", UNIT, "--main-ref", base)),
                         ("check_bump_state.py", ("verify", UNIT, "--main-ref", base)),
                         ("check_bump_state.py", ("verify", UNIT, "--base-ref", base))):
        code, out = run(script, repo, *args)
        expect(f"V3 red: ... {script} {' '.join(a for a in args if a.startswith('--'))} refuses it and names the form",
               code == 1 and form in out, out)
    expect("V3 red: ... and nothing was prepared",
           sh(repo, "git", "log", "-1", "--format=%s") == "fix(skill): correct the memory skill", "")
    # Prepared by hand as the feature alone would size it, the pre-push guard
    # (what the hook runs for a push to release/engrava-v0.2.0) refuses it too.
    sh(repo, "git", "checkout", "-q", "-B", "release/engrava-v0.2.0")
    manifest = read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")
    manifest["version"] = "0.2.0"
    write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", manifest)
    commit(repo, "chore(release): engrava 0.2.0")
    code, out = run("check_release_version.py", repo, "verify", UNIT, "--main-ref", base, "--branch-version", "0.2.0")
    expect("V3 red: ... and the pre-push guard refuses a branch prepared by hand as 0.2.0, naming the form",
           code == 1 and form in out, out)
    tmp.cleanup()
    for body, what in (("This reverts commit {short}.", "a short hash"),
                       ("This reverts commit {sha}. See the notes.", "extra text on the line"),
                       ("This reverts commit {sha}..", "a stray period"),
                       ("This reverts an earlier change.", "no hash at all")):
        tmp = tempfile.TemporaryDirectory()
        repo, base = _malformed_revert_repo(Path(tmp.name), body)
        cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
        expect(f"V3 red: ... and so is one with {what}", cls.expected is None and any(form in p for p in cls.problems),
               f"{cls.outcome} {cls.expected} {cls.problems}")
        tmp.cleanup()
    tmp = tempfile.TemporaryDirectory()
    repo, base = _malformed_revert_repo(Path(tmp.name), "This reverts commit {sha}", released=False)
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V3 red: ... and before the first release", cls.expected is None and any(form in p for p in cls.problems),
           f"{cls.outcome} {cls.expected} {cls.problems}")
    tmp.cleanup()
    # the one form still pairs: an exact revert of the feature leaves the fix, a patch
    tmp = tempfile.TemporaryDirectory()
    repo, base = _malformed_revert_repo(Path(tmp.name), "This reverts commit {sha}.")
    cls = lib.classify_release(repo, UNIT, "HEAD", main_ref=base)
    expect("V3 green: ... while the one form pairs, and the fix alone is a patch, 0.1.1",
           not cls.problems and str(cls.expected) == "0.1.1", f"{cls.outcome} {cls.problems}")
    tmp.cleanup()


def main() -> int:
    case_sizes()
    case_round3_classifier_properties()
    case_round4()
    case_round5()
    case_bump_state_agrees()
    case_revert_form()
    case_attribute_scope()
    case_absent_marketplace_manifest()
    case_revert_merge()
    case_unreadable_file()
    case_unresolvable_base()
    case_floor_without_tags()
    case_remote_state()
    case_tracked_attributes_only()
    case_remote_tags_both_ways()
    case_system_attributes_off()
    case_revert_proof_everywhere()
    case_stale_revert()
    case_ci_flag_only_on_actions()
    case_tag_appears_after_the_first_comparison()
    case_ci_flag_read_in_one_place()
    case_malformed_revert()
    if FAILURES:
        print(f"✗ release classifier: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ release classifier: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
