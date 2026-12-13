#!/usr/bin/env python3
"""Prove `scripts/release_prepare.py` (`make release-prepare`): it writes the
computed version and one topmost CHANGELOG section and nothing else; with no
release tag it writes 0.1.0, and run again before the tag it keeps 0.1.0 and
that section; a hand-written section for the computed version is kept byte for
byte (moved to the top if it is not there), and with it deleted the notes are
generated; the notes leave out a cancelled revert pair.

Run via `make release-prepare-test` or directly:
`python3 scripts/tests/test_release_prepare.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from fixtures import UNIT, commit, init_repo, make_repo, read_json, revert_of, scaffold, sh, write, empty_root  # noqa: E402

PREPARE = HERE.parent / "release_prepare.py"
FAILURES = 0


def prepare(repo: Path, *args: str) -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, str(PREPARE), "--repo-root", str(repo), "--main-ref", "main", *args],
        capture_output=True, text=True, cwd=repo,
    )
    return result.returncode, result.stdout + result.stderr


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        for line in detail.splitlines():
            print(f"    {line}")


def files_in_last_commit(repo: Path) -> list[str]:
    return sh(repo, "git", "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()


def staging(repo: Path, version: str) -> None:
    sh(repo, "git", "checkout", "-q", "-B", f"release/engrava-v{version}")


def case_after_a_release() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        staging(repo, "0.2.0")
        write(repo, f"{UNIT}/cancelled.md", "x\n")
        f = commit(repo, "feat(skill): add a thing that will be undone")
        revert_of(repo, f)
        write(repo, f"{UNIT}/kept.md", "x\n")
        commit(repo, "feat(skill): add a thing that stays")
        write(repo, f"{UNIT}/fixed.md", "x\n")
        commit(repo, "fix(plugin): correct a detail")
        write(repo, "NOTES.md", "outside\n")
        commit(repo, "docs(repo): reword a note outside the bundle")
        before_manifest = (repo / UNIT / ".claude-plugin/plugin.json").read_text()
        before_changelog = (repo / UNIT / "CHANGELOG.md").read_text()

        code, out = prepare(repo)
        expect("V4: prepare succeeds", code == 0, out)
        subject = sh(repo, "git", "log", "-1", "--format=%s")
        expect("V4: the last commit is chore(release): 0.2.0", subject == "chore(release): 0.2.0", subject)
        expect("V4: that commit holds the manifest and the CHANGELOG and nothing else",
               sorted(files_in_last_commit(repo)) == [f"{UNIT}/.claude-plugin/plugin.json", f"{UNIT}/CHANGELOG.md"], str(files_in_last_commit(repo)))
        manifest = (repo / UNIT / ".claude-plugin/plugin.json").read_text()
        expect("V4: the manifest differs only in its version line",
               manifest == before_manifest.replace('"version": "0.1.0"', '"version": "0.2.0"') and manifest != before_manifest, manifest)
        changelog = (repo / UNIT / "CHANGELOG.md").read_text()
        expect("V4: the new section is topmost", changelog.index("## [0.2.0]") < changelog.index("## [0.1.0]"), changelog)
        after_bytes = (repo / UNIT / "CHANGELOG.md").read_bytes()
        before_bytes = before_changelog.encode()
        split = before_bytes.index(b"## [0.1.0]")
        expect("V4: everything outside the new topmost section is the earlier file, byte for byte",
               after_bytes.startswith(before_bytes[:split]) and after_bytes.endswith(before_bytes[split:]), changelog)
        expect("V4: the notes carry what stays and what was fixed",
               "- Add a thing that stays" in changelog and "- Correct a detail" in changelog)
        expect("V4: the notes leave out the cancelled pair", "undone" not in changelog, changelog)
        expect("V4: the notes leave out a commit outside the bundle", "outside" not in changelog.split("## [0.1.0]")[0], changelog)
        head = sh(repo, "git", "rev-parse", "HEAD")
        code, out = prepare(repo)
        expect("V4: preparing again changes nothing and says so", code == 0 and sh(repo, "git", "rev-parse", "HEAD") == head and "already prepared" in out, out)


def case_first_release() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        root = empty_root(repo)
        staging(repo, "0.1.0")
        scaffold(repo, "0.0.1", with_changelog=True)
        commit(repo, "feat(plugin): add the memory bundle")
        code, out = prepare(repo, "--main-ref", root)
        expect("V4: with no release tag, prepare succeeds", code == 0, out)
        expect("V4: with no release tag it writes 0.1.0", read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")["version"] == "0.1.0")
        changelog = (repo / UNIT / "CHANGELOG.md").read_text()
        expect("V4: the hand-written 0.0.1 section stays, a generated 0.1.0 is topmost and appears once",
               changelog.count("## [0.1.0]") == 1 and changelog.index("## [0.1.0]") < changelog.index("## [0.0.1]"), changelog)

    # a hand-written section for the computed version, topmost: kept byte for byte
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        root = empty_root(repo)
        staging(repo, "0.1.0")
        scaffold(repo, "0.1.0", with_changelog=True)
        commit(repo, "feat(plugin): add the memory bundle")
        before = (repo / UNIT / "CHANGELOG.md").read_bytes()
        code, out = prepare(repo, "--main-ref", root)
        after = (repo / UNIT / "CHANGELOG.md").read_bytes()
        expect("V4 green: a bundle already at 0.1.0 with its own 0.1.0 section is prepared", code == 0 and sh(repo, "git", "log", "-1", "--format=%s") == "chore(release): 0.1.0", out)
        expect("V4 green: the hand-written 0.1.0 section is kept byte for byte (the file is unchanged)", after == before, after.decode())
        # run again: still the same, and nothing is added
        head = sh(repo, "git", "rev-parse", "HEAD")
        code, out = prepare(repo, "--main-ref", root)
        expect("V4 green: run again before the tag it keeps 0.1.0 and that section", code == 0 and sh(repo, "git", "rev-parse", "HEAD") == head and (repo / UNIT / "CHANGELOG.md").read_bytes() == before, out)
        # edit the section by hand inside the release commit, run again: the edit stays
        (repo / UNIT / "CHANGELOG.md").write_text(before.decode().replace("A hand-written note", "An edited note"))
        sh(repo, "git", "commit", "-q", "-a", "--amend", "--no-edit")
        code, out = prepare(repo, "--main-ref", root)
        expect("V4 green: a section edited by hand in the release commit survives another preparation", code == 0 and "An edited note" in (repo / UNIT / "CHANGELOG.md").read_text(), out)

    # a hand-written section that is not topmost: moved to the top, byte for byte
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        root = empty_root(repo)
        staging(repo, "0.1.0")
        scaffold(repo, "0.1.0", with_changelog=True)
        text = (repo / UNIT / "CHANGELOG.md").read_text()
        section = text[text.index("## [0.1.0]"):]
        older = "## [0.0.9]\n\n### Added\n\n- An older hand-written note.\n\n"
        (repo / UNIT / "CHANGELOG.md").write_text(text[: text.index("## [0.1.0]")] + older + section)
        commit(repo, "feat(plugin): add the memory bundle")
        code, out = prepare(repo, "--main-ref", root)
        got = (repo / UNIT / "CHANGELOG.md").read_text()
        expect("V4 green: a hand-written section that is not topmost is moved to the top", code == 0 and got.index("## [0.1.0]") < got.index("## [0.0.9]") and got.count("## [0.1.0]") == 1, got)
        expect("V4 green: the moved section is byte for byte the hand-written one, followed by the one blank-line separator and the rest unchanged",
               (repo / UNIT / "CHANGELOG.md").read_bytes() == (text[: text.index("## [0.1.0]")] + section + ("" if section.endswith("\n\n") else "\n") + older).encode(), got)

    # byte exactness of the earlier text: CRLF line endings, no trailing newline, trailing spaces
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        staging(repo, "0.2.0")
        odd = b"# Changelog  \r\n\r\nPreamble with trailing spaces.   \r\n\r\n## [0.1.0]  \r\n\r\n- an old note\r\n\r\n\r\n"
        (repo / UNIT / "CHANGELOG.md").write_bytes(odd)
        write(repo, f"{UNIT}/kept.md", "x\n")
        commit(repo, "feat(skill): add a thing")
        code, out = prepare(repo)
        after = (repo / UNIT / "CHANGELOG.md").read_bytes()
        first = odd.index(b"## [0.1.0]")
        expect("V4: earlier text with CRLF endings, trailing spaces and extra blank lines is kept byte for byte",
               code == 0 and after.startswith(odd[:first]) and after.endswith(odd[first:]) and after.count(b"## [0.2.0]") == 1, repr(after))
        # a file with no trailing newline, section hand-written LAST and moved up
        (repo / UNIT / "CHANGELOG.md").write_bytes(b"# Changelog\n\n## [0.1.0]\n\n- old\n\n## [0.2.0]\n\n- mine")
        sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
        (repo / UNIT / "CHANGELOG.md").write_bytes(b"# Changelog\n\n## [0.1.0]\n\n- old\n\n## [0.2.0]\n\n- mine")
        commit(repo, "docs(changelog): write the 0.2.0 notes by hand")
        code, out = prepare(repo)
        after = (repo / UNIT / "CHANGELOG.md").read_bytes()
        expect("V4: a hand-written last section without a trailing newline is moved up byte for byte, with one separator",
               code == 0 and after == b"# Changelog\n\n## [0.2.0]\n\n- mine\n\n## [0.1.0]\n\n- old\n\n", repr(after))

    # with the section deleted, notes are generated
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        root = empty_root(repo)
        staging(repo, "0.1.0")
        scaffold(repo, "0.1.0", with_changelog=True)
        text = (repo / UNIT / "CHANGELOG.md").read_text()
        (repo / UNIT / "CHANGELOG.md").write_text(text[: text.index("## [0.1.0]")])
        commit(repo, "feat(plugin): add the memory bundle")
        code, out = prepare(repo, "--main-ref", root)
        got = (repo / UNIT / "CHANGELOG.md").read_text()
        expect("V4 red/green: with that section deleted, the notes are generated from the commits",
               code == 0 and "- Add the memory bundle" in got and "hand-written" not in got and got.count("## [0.1.0]") == 1, got)

    # later release: a hand-written section for the computed version
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        staging(repo, "0.2.0")
        write(repo, f"{UNIT}/kept.md", "x\n")
        text = (repo / UNIT / "CHANGELOG.md").read_text()
        mine = "## [0.2.0]\n\n### Added\n\n- Written by hand, with care.\n\n"
        (repo / UNIT / "CHANGELOG.md").write_text(text.replace("## [0.1.0]", mine + "## [0.1.0]", 1))
        commit(repo, "feat(skill): add a thing that stays")
        code, out = prepare(repo)
        got = (repo / UNIT / "CHANGELOG.md").read_text()
        expect("V4 green: after a release, a hand-written section for the computed version is kept and the commits' notes are not added",
               code == 0 and "Written by hand, with care." in got and "Add a thing that stays" not in got and got.count("## [0.2.0]") == 1
               and read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")["version"] == "0.2.0", got)


def case_refusals() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp))
        write(repo, f"{UNIT}/a.md", "x\n")
        commit(repo, "feat(skill): add a thing")
        code, out = prepare(repo)
        expect("V4 red: on a branch that is not release/engrava-v* it refuses", code == 1 and "staging branch" in out, out)
        staging(repo, "0.2.0")
        write(repo, "stray.txt", "x\n")
        code, out = prepare(repo)
        expect("V4 red: a dirty working tree is refused", code == 1 and "not clean" in out, out)
        (repo / "stray.txt").unlink()
        code, out = prepare(repo)
        expect("V4 green: the same branch, clean, prepares", code == 0, out)
        write(repo, f"{UNIT}/b.md", "x\n")
        commit(repo, "fix(skill): a later change after the release commit")
        code, out = prepare(repo)
        expect("V4 red: a release commit that is no longer last is refused, not duplicated", code == 1 and "not the last" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp))
        staging(repo, "0.2.0")
        write(repo, "NOTES.md", "outside\n")
        commit(repo, "docs(repo): a note outside the bundle")
        before = sh(repo, "git", "rev-parse", "HEAD")
        code, out = prepare(repo)
        expect("V4 red: a net-zero change releases nothing and writes nothing",
               code == 1 and "nothing to release" in out and sh(repo, "git", "rev-parse", "HEAD") == before
               and sh(repo, "git", "status", "--porcelain") == "", out)


def case_round4() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        staging(repo, "0.2.0")
        write(repo, f"{UNIT}/kept.md", "x\n")
        commit(repo, "feat(skill): add a thing")
        hook = repo / ".git" / "hooks" / "commit-msg"
        hook.write_text("#!/usr/bin/env bash\necho 'refused by the hook' >&2\nexit 1\n")
        hook.chmod(0o755)
        code, out = prepare(repo)
        expect("V4 red: a commit refused by a hook is reported", code == 1 and "refused by the hook" in out, out)
        expect("V4 red: ... and the tree is left as it was found (nothing staged, nothing edited)", sh(repo, "git", "status", "--porcelain") == "", sh(repo, "git", "status", "--porcelain"))
        hook.unlink()
        code, out = prepare(repo)
        expect("V4 green: the retry works", code == 0 and sh(repo, "git", "log", "-1", "--format=%s") == "chore(release): 0.2.0", out)

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        staging(repo, "0.2.0")
        text = (repo / UNIT / "CHANGELOG.md").read_text()
        mine = "## [0.2.0]\n\n- Written by hand.\n\n"
        (repo / UNIT / "CHANGELOG.md").write_text(text.replace("## [0.1.0]", mine + "## [0.1.0]", 1) + "\n" + mine.rstrip("\n") + "\n")
        write(repo, f"{UNIT}/kept.md", "x\n")
        commit(repo, "feat(skill): add a thing")
        code, out = prepare(repo)
        expect("V4 red: a CHANGELOG with the version's section twice is refused, even when one is topmost", code == 1 and "more than one section for 0.2.0" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        staging(repo, "0.2.0")
        # a last section that has no newline at its end, moved above a section: structure must hold
        (repo / UNIT / "CHANGELOG.md").write_bytes(b"# Changelog\n\nIntro.\n\n## [0.2.0]\n\n- mine\n\n## [0.1.0]\n\n- old")
        write(repo, f"{UNIT}/kept.md", "x\n")
        commit(repo, "feat(skill): add a thing")
        code, out = prepare(repo)
        after = (repo / UNIT / "CHANGELOG.md").read_text()
        expect("V4 green: a hand-written topmost section whose structure is intact is kept", code == 0 and after.index("## [0.2.0]") < after.index("## [0.1.0]"), out)


def case_created_changelog() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp))  # no CHANGELOG in the unit at all
        staging(repo, "0.2.0")
        write(repo, f"{UNIT}/kept.md", "x\n")
        commit(repo, "feat(skill): add a thing")
        hook = repo / ".git" / "hooks" / "commit-msg"
        hook.write_text("#!/usr/bin/env bash\nexit 1\n")
        hook.chmod(0o755)
        code, out = prepare(repo)
        expect("V4 red: a refused commit is reported when preparation created the CHANGELOG", code == 1 and "REFUSED" in out, out)
        expect("V4 red: ... and the CHANGELOG it created is removed, the manifest restored, nothing staged",
               not (repo / UNIT / "CHANGELOG.md").exists() and sh(repo, "git", "status", "--porcelain") == "", sh(repo, "git", "status", "--porcelain"))
        hook.unlink()
        code, out = prepare(repo)
        expect("V4 green: the retry works and creates the CHANGELOG", code == 0 and (repo / UNIT / "CHANGELOG.md").exists(), out)


def case_fixture_snapshot() -> None:
    """The fixture that copies this repository's tree raises when `git stash
    create` fails, rather than reading the failure as a clean tree and copying
    the last commit."""
    import fixtures
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "source"
        root.mkdir()
        sh(root, "git", "init", "-q", "-b", "main")
        sh(root, "git", "config", "user.email", "t@example.invalid")
        sh(root, "git", "config", "user.name", "T")
        sh(root, "git", "config", "commit.gpgsign", "false")
        write(root, f"{UNIT}/.claude-plugin/plugin.json", '{"name": "engrava", "version": "0.1.0"}\n')
        commit(root, "chore(repo): the committed tree")
        (root / ".git" / "index").write_text("not an index file")  # git stash create now fails (exit 128)
        probe = subprocess.run(["git", "archive", "HEAD"], cwd=root, capture_output=True)
        expect("setup: the last commit is still readable, so a fixture that ignored the failure would copy it", probe.returncode == 0, probe.stderr.decode())
        dest = Path(tmp) / "dest"
        dest.mkdir()
        real_root = fixtures.REAL_ROOT
        fixtures.REAL_ROOT = root
        try:
            fixtures.copy_real_tree(dest)
            raised = ""
        except RuntimeError as exc:
            raised = str(exc)
        finally:
            fixtures.REAL_ROOT = real_root
        expect("fixture: a failed git stash create raises instead of copying the last commit", "stash create" in raised, raised or "no exception")


def case_restore_failures() -> None:
    """When the release commit is refused, every failure to undo the edits is
    reported, and a path whose presence in HEAD could not be read is never
    removed. git is a pass-through stub on PATH that fails one command once the
    refusing hook has run."""
    real_git = shutil.which("git")
    assert real_git is not None

    def attempt(root: Path, failing: str) -> tuple[Path, int, str]:
        repo, base = make_repo(root, with_changelog=True)
        staging(repo, "0.2.0")
        write(repo, f"{UNIT}/kept.md", "x\n")
        commit(repo, "feat(skill): add a thing")
        marker = root / "refused"
        hook = repo / ".git" / "hooks" / "commit-msg"
        hook.write_text(f"#!/usr/bin/env bash\ntouch '{marker}'\necho 'refused by the hook' >&2\nexit 1\n")
        hook.chmod(0o755)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "git"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            f"if [ -e '{marker}' ]; then\n"
            "  for word in \"$@\"; do\n"
            f"    case \"$word\" in {failing}) echo \"stub: git $word failed\" >&2; exit 128 ;; esac\n"
            "  done\n"
            "fi\n"
            f"exec '{real_git}' \"$@\"\n"
        )
        stub.chmod(0o755)
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        result = subprocess.run(
            [sys.executable, str(PREPARE), "--repo-root", str(repo), "--main-ref", "main"],
            capture_output=True, text=True, cwd=repo, env=env,
        )
        return repo, result.returncode, result.stdout + result.stderr

    with tempfile.TemporaryDirectory() as tmp:
        repo, code, out = attempt(Path(tmp), "reset")
        expect("V4 red: a failed unstage after a refused commit is reported, with the refusal itself",
               code == 1 and "stub: git reset failed" in out and "refused by the hook" in out and "could not all be undone" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo, code, out = attempt(Path(tmp), "ls-tree|cat-file")
        manifest = repo / UNIT / ".claude-plugin" / "plugin.json"
        expect("V4 red: a failed read of HEAD is reported, not taken as an absent path", code == 1 and "could not be read" in out, out)
        expect("V4 red: ... and the manifest HEAD holds is not removed", manifest.exists(), out)


def case_failure_before_the_commit() -> None:
    """The recovery starts before the first write: a second write that fails, or
    a `git add` that fails, leaves the tree as it was found, nothing staged,
    and the run refused."""
    real_git = shutil.which("git")
    assert real_git is not None

    def prepared(root: Path) -> tuple[Path, bytes, bytes]:
        repo, base = make_repo(root, with_changelog=True)
        staging(repo, "0.2.0")
        write(repo, f"{UNIT}/kept.md", "x\n")
        commit(repo, "feat(skill): add a thing")
        manifest = (repo / UNIT / ".claude-plugin" / "plugin.json").read_bytes()
        changelog = (repo / UNIT / "CHANGELOG.md").read_bytes()
        return repo, manifest, changelog

    def untouched(repo: Path, manifest: bytes, changelog: bytes) -> bool:
        return ((repo / UNIT / ".claude-plugin" / "plugin.json").read_bytes() == manifest
                and (repo / UNIT / "CHANGELOG.md").read_bytes() == changelog
                and sh(repo, "git", "status", "--porcelain") == ""
                and sh(repo, "git", "log", "-1", "--format=%s") == "feat(skill): add a thing")

    with tempfile.TemporaryDirectory() as tmp:
        repo, manifest, changelog = prepared(Path(tmp))
        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").write_text(f'#!/usr/bin/env bash\n[ "$1" = add ] && {{ echo "stub: git add failed" >&2; exit 128; }}\nexec \'{real_git}\' "$@"\n')
        (bin_dir / "git").chmod(0o755)
        result = subprocess.run(
            [sys.executable, str(PREPARE), "--repo-root", str(repo), "--main-ref", "main"],
            capture_output=True, text=True, cwd=repo, env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        )
        out = result.stdout + result.stderr
        expect("V4 red: a failed git add is refused, and the written manifest and CHANGELOG are undone",
               result.returncode == 1 and "stub: git add failed" in out and untouched(repo, manifest, changelog), out)

    with tempfile.TemporaryDirectory() as tmp:
        repo, manifest, changelog = prepared(Path(tmp))
        target = repo / UNIT / "CHANGELOG.md"
        target.chmod(0o444)
        try:
            code, out = prepare(repo)
        finally:
            target.chmod(0o644)
        if os.geteuid() == 0:
            expect("(a read-only file cannot be made unwritable for root; the failed second write is not exercised)", True)
        else:
            expect("V4 red: a second write that fails is refused, and the first write (the manifest) is undone",
                   code == 1 and "writing and staging the release edits failed" in out and untouched(repo, manifest, changelog), out)


def case_commit_that_cannot_start() -> None:
    """A `git commit` that cannot even be started (an OSError from the launch)
    is inside the recovery too: the edits are undone and the run refused."""
    import contextlib
    import io

    sys.path.insert(0, str(PREPARE.parent))
    import release_prepare

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = make_repo(Path(tmp), with_changelog=True)
        staging(repo, "0.2.0")
        write(repo, f"{UNIT}/kept.md", "x\n")
        commit(repo, "feat(skill): add a thing")
        manifest = (repo / UNIT / ".claude-plugin" / "plugin.json").read_bytes()
        changelog = (repo / UNIT / "CHANGELOG.md").read_bytes()
        real_run = subprocess.run

        def failing_commit(args, *rest, **kwargs):
            if list(args[:2]) == ["git", "commit"]:
                raise OSError("stub: the commit could not be launched")
            return real_run(args, *rest, **kwargs)

        out = io.StringIO()
        subprocess.run = failing_commit
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = release_prepare.main(["release_prepare.py", "--repo-root", str(repo), "--main-ref", "main"])
        finally:
            subprocess.run = real_run
        text = out.getvalue()
        expect("V4 red: a git commit that cannot be started is refused, and the written manifest and CHANGELOG are undone",
               code == 1 and "could not be started" in text
               and (repo / UNIT / ".claude-plugin" / "plugin.json").read_bytes() == manifest
               and (repo / UNIT / "CHANGELOG.md").read_bytes() == changelog
               and sh(repo, "git", "status", "--porcelain") == ""
               and sh(repo, "git", "log", "-1", "--format=%s") == "feat(skill): add a thing", text)


def main() -> int:
    case_after_a_release()
    case_first_release()
    case_refusals()
    case_round4()
    case_created_changelog()
    case_fixture_snapshot()
    case_restore_failures()
    case_failure_before_the_commit()
    case_commit_that_cannot_start()
    if FAILURES:
        print(f"✗ release-prepare: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ release-prepare: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
