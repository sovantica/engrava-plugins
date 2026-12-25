#!/usr/bin/env python3
"""Prove the decision the release workflow takes on the head of `main`
(`scripts/release_tag.py plan`): create the tag, create nothing because it is
already on this commit, create nothing for a no-release commit, or fail. The
workflow itself runs on GitHub; this proves its decision on disposable
repositories.

Run via `make release-tag-test` or directly:
`python3 scripts/tests/test_release_tag_plan.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from fixtures import UNIT, commit, init_repo, make_repo, read_json, scaffold, sh, write, write_json, empty_root  # noqa: E402

TOOL = HERE.parent / "release_tag.py"
FAILURES = 0


def plan(repo: Path, *args: str) -> tuple[int, dict[str, str]]:
    r = subprocess.run([sys.executable, str(TOOL), "plan", "--repo-root", str(repo), *args], capture_output=True, text=True)
    return r.returncode, dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)


def expect(label: str, got: tuple[int, dict[str, str]], code: int, action: str, needle: str = "") -> None:
    global FAILURES
    ok = got[0] == code and got[1].get("action") == action and needle in got[1].get("reason", "")
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        print(f"    expected exit {code}, action {action}, reason containing {needle!r}; got {got}")


def first_release_repo(root: Path) -> tuple[Path, str]:
    repo = init_repo(root)
    empty_root(repo)
    scaffold(repo, "0.1.0", with_changelog=True)
    head = commit(repo, "feat(plugin): add the memory bundle")
    return repo, head


def case_first_release() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, head = first_release_repo(Path(tmp))
        expect("V6 red: the first release with no rehearsal record fails", plan(repo), 1, "fail", "needs the record")
        expect("V6 red: a failing rehearsal record fails", plan(repo, "--rehearsal-commit", head, "--rehearsal-result", "fail"), 1, "fail", "not 'pass'")
        expect("V6 red: a record naming another commit fails", plan(repo, "--rehearsal-commit", "0" * 40, "--rehearsal-result", "pass"), 1, "fail", "not this commit")
        expect("V6 green: a passing record naming this commit creates the tag", plan(repo, "--rehearsal-commit", head, "--rehearsal-result", "pass"), 0, "create", "engrava--v0.1.0")
    with tempfile.TemporaryDirectory() as tmp:
        repo, head = first_release_repo(Path(tmp))
        data = read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")
        data["version"] = "0.2.0"
        write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data)
        head = commit(repo, "chore(release): 0.2.0")
        expect("V6 red: a first release that declares anything but 0.1.0 fails", plan(repo, "--rehearsal-commit", head, "--rehearsal-result", "pass"), 1, "fail", "only accepted first release")
    for declared in ("0.1.0 ", " 0.1.0", "0.1.0\n", "v0.1.0", "0.1\u0660.0"):
        with tempfile.TemporaryDirectory() as tmp:
            repo, head = first_release_repo(Path(tmp))
            data = read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")
            data["version"] = declared
            write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data)
            head = commit(repo, "chore(release): 0.1.0")
            expect(f"V6 red: a manifest declaring {declared!r} is not exactly X.Y.Z, so no tag is made from it",
                   plan(repo, "--rehearsal-commit", head, "--rehearsal-result", "pass"), 1, "fail", "not a plain X.Y.Z")


def case_mistagged_release_tags() -> None:
    """Every release tag the planner reads must name the version its commit
    declares: an older 0.0.9 tag on a commit declaring 0.1.0 would otherwise
    make the head's 0.1.0 a later release, created without the first release's
    rehearsal record."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, head = first_release_repo(Path(tmp))
        sh(repo, "git", "tag", "-a", "engrava--v0.0.9", "-m", "a mistake", head)
        expect("V6 red: a 0.0.9 tag on a commit declaring 0.1.0 is refused, not taken as an earlier release", plan(repo), 1, "fail", "declares '0.1.0', not 0.0.9")
        sh(repo, "git", "tag", "-d", "engrava--v0.0.9")
        expect("V6 green (control): without it the first release needs its rehearsal record", plan(repo), 1, "fail", "needs the record")


def case_later_releases() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        sh(repo, "git", "checkout", "-q", "main")
        expect("V6 green: the tag already on this commit creates nothing", plan(repo), 0, "exists")

        write(repo, "NOTES.md", "a no-release lane commit\n")
        commit(repo, "docs(repo): a note")
        expect("V6 green: a tag on another commit with the surface unchanged creates nothing and passes", plan(repo), 0, "no-release")

        write(repo, f"{UNIT}/feature.md", "x\n")
        commit(repo, "feat(skill): change the surface without a new version")
        expect("V6 red: a tag on another commit with the surface changed fails", plan(repo), 1, "fail", "never moves")

        data = read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")
        data["version"] = "0.2.0"
        write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data)
        commit(repo, "chore(release): 0.2.0")
        expect("V6 green: a higher version whose tag does not exist is created", plan(repo), 0, "create", "engrava--v0.2.0")

        data["version"] = "0.0.9"
        write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data)
        commit(repo, "chore(release): 0.0.9")
        expect("V6 red: a version below the newest tag fails", plan(repo), 1, "fail", "below the newest")
        data["version"] = "0.1.0"
        write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data)
        commit(repo, "chore(release): 0.1.0")
        expect("V6 red: the newest tag's own version, on a changed surface, fails", plan(repo), 1, "fail", "never moves")


def case_name_and_order() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, head = first_release_repo(Path(tmp))
        data = read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")
        data["name"] = "other"
        write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data)
        head = commit(repo, "chore(plugin): rename the plugin consistently")
        expect("V6 red: a manifest whose name is not engrava is refused, so no tag outside engrava--v* is made", plan(repo, "--rehearsal-commit", head, "--rehearsal-result", "pass"), 1, "fail", "only 'engrava' is released")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        sh(repo, "git", "checkout", "-q", "main")
        write(repo, f"{UNIT}/feature.md", "x\n")
        data = read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")
        data["version"] = "0.2.0"
        write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data)
        newer = commit(repo, "feat(skill): the second release")
        sh(repo, "git", "tag", "-a", "engrava--v0.2.0", "-m", "r", newer)
        # restore the older surface and declare the older version again: a matching tag exists for 0.1.0
        sh(repo, "git", "checkout", "-q", base, "--", UNIT)
        commit(repo, "fix(skill): restore the older bundle")
        expect("V6 red: a head restoring an older version while a matching older tag exists fails as a rollback", plan(repo), 1, "fail", "below the newest")
        expect("V6 green (control): the newest release's own head is not a rollback", plan(repo, "--head", newer), 0, "exists")


def case_stopped_runs() -> None:
    """A run stopped before the tag left nothing behind, and one stopped after
    it is finished by the same decision: the tag does not exist (create) and
    the tag exists on this commit (exists, so only the Release is left)."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        sh(repo, "git", "checkout", "-q", "main")
        write(repo, f"{UNIT}/feature.md", "x\n")
        data = read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")
        data["version"] = "0.2.0"
        write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", data)
        head = commit(repo, "feat(skill): the release squash")
        expect("V6: a run stopped before the tag is dispatched again and creates it", plan(repo), 0, "create")
        sh(repo, "git", "tag", "-a", "engrava--v0.2.0", "-m", "r", head)
        expect("V6: a run stopped after the tag is dispatched again and creates no second tag", plan(repo), 0, "exists")


def case_notes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        r = subprocess.run([sys.executable, str(TOOL), "notes", "--repo-root", str(repo), "--version", "0.1.0"], capture_output=True, text=True)
        ok = r.returncode == 0 and "A hand-written note for 0.1.0." in r.stdout and "## [" not in r.stdout
        print(("✓ " if ok else "✗ ") + "notes prints the section body of a version")
        global FAILURES
        FAILURES += not ok
        r = subprocess.run([sys.executable, str(TOOL), "notes", "--repo-root", str(repo), "--version", "9.9.9"], capture_output=True, text=True)
        ok = r.returncode == 1 and "no section for 9.9.9" in r.stderr
        print(("✓ " if ok else "✗ ") + "notes fails when the version has no section")
        FAILURES += not ok


def main() -> int:
    case_first_release()
    case_mistagged_release_tags()
    case_later_releases()
    case_name_and_order()
    case_stopped_runs()
    case_notes()
    if FAILURES:
        print(f"✗ release tag decision: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ release tag decision: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
