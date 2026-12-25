#!/usr/bin/env python3
"""Prove `scripts/check_hooks_active.sh` (`make hooks-active`) and
`scripts/install_hooks.sh`: the hooks run from the copy installed in the git
directory, which must equal HEAD's tracked files; and the private-name
condition: a maintainer's clone, the one with the commit-msg leak
guard installed, fails when `privatenames.file` is unset or unreadable and
says how to set it; a contributor's clone passes without the list; a readable
list passes. The guard and commitlint are stubs.

Run via `make hooks-active-test` or directly:
`python3 scripts/tests/test_hooks_active.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

REAL = Path(__file__).resolve().parent.parent.parent
FAILURES = 0


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        for line in detail.splitlines():
            print(f"    {line}")


def check(repo: Path) -> tuple[int, str]:
    r = subprocess.run(["bash", "scripts/check_hooks_active.sh"], cwd=repo, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def install(repo: Path) -> tuple[int, str]:
    r = subprocess.run(["bash", "scripts/install_hooks.sh", "--no-commitlint"], cwd=repo, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def hooks_path(repo: Path) -> str:
    return subprocess.run(["git", "config", "--get", "core.hooksPath"], cwd=repo, capture_output=True, text=True).stdout.strip()


def installed(repo: Path) -> Path:
    """The installed copy core.hooksPath names: a versioned directory under
    `.git/engrava-hooks.d`."""
    return Path(hooks_path(repo))


def link_message(repo: Path) -> str:
    """What hooks-active and make install both say about a linked engrava-hooks.d."""
    root = (repo / ".git").resolve() / "engrava-hooks.d"
    return (f"✗ {root} is a link, and a linked directory of installed hook copies is refused.\n"
            "  Do not push until 'make check' passes again: the hooks may be reached through that link.\n"
            f"  First remove the link at {root}, then run 'make install' from the primary checkout.\n")


def hooks_root(repo: Path) -> Path:
    return (repo / ".git" / "engrava-hooks.d").resolve()


def clone(root: Path, maintainer: bool | str | None, guard: bool | None = None) -> Path:
    """A primary checkout whose hooks and the scripts they load are committed,
    installed into the git directory by the real install script. A maintainer's
    clone marks itself with the git setting and (by default) has the external
    leak guard installed; a contributor's records false; None leaves the setting
    unrecorded."""
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "T"), ("commit.gpgsign", "false")):
        git(repo, "config", key, value)
    (repo / "scripts").mkdir()
    for script in ("check_hooks_active.sh", "install_hooks.sh"):
        shutil.copy(REAL / "scripts" / script, repo / "scripts" / script)
    # the real scanner: the check reads both settings through it
    shutil.copy(REAL / "scripts" / "scan_private_names.py", repo / "scripts" / "scan_private_names.py")
    (repo / "scripts" / "plugin_release_lib.py").write_text("# plugin_release_lib.py\n")
    (repo / "scripts" / "tests").mkdir()
    (repo / "scripts" / "tests" / "test_x.py").write_text("# a test suite, never installed\n")
    for hook in ("commit-msg", "pre-push"):
        executable(repo / ".githooks" / hook, f"#!/usr/bin/env bash\n# the tracked {hook}\nexit 0\n")
    executable(repo / "node_modules" / ".bin" / "commitlint", "#!/usr/bin/env bash\necho '{}'\n")
    (repo / ".gitignore").write_text("node_modules/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore(repo): start")
    code, out = install(repo)
    if code != 0:
        raise RuntimeError(out)
    if maintainer is not None:
        git(repo, "config", "privatenames.maintainer", maintainer if isinstance(maintainer, str) else ("true" if maintainer else "false"))
    if (bool(maintainer) if guard is None else guard):
        executable(repo / ".git" / "hooks" / "commit-msg", "#!/usr/bin/env bash\nexit 0\n")
    return repo


def case_installed_copy() -> None:
    """The hooks run from the copy `make install` puts in the git directory. The
    check passes only when core.hooksPath is exactly that directory and the copy
    equals the tracked files at HEAD byte for byte, with nothing else in it;
    otherwise it says to run `make install`."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=False)
        path = hooks_path(repo)
        expect("install: core.hooksPath is the installed copy, a versioned directory in the git directory, an absolute path",
               Path(path).is_absolute() and Path(path).parent == hooks_root(repo) and Path(path).is_dir()
               and not Path(path).is_symlink(), path)
        expect("install: the hooks are at its top and executable, the scripts in its scripts/, the test suites left out",
               os.access(installed(repo) / "pre-push", os.X_OK) and os.access(installed(repo) / "commit-msg", os.X_OK)
               and (installed(repo) / "scripts" / "scan_private_names.py").is_file()
               and not (installed(repo) / "scripts" / "tests").exists(), "")
        code, out = check(repo)
        expect("V8 green: the installed copy, equal to HEAD, passes and says so", code == 0 and "installed copy" in out and "equals its tracked copy at HEAD" in out, out)
        (repo / "scripts" / "plugin_release_lib.py").write_text("# an uncommitted edit\n")
        code, out = check(repo)
        expect("V8 green: an uncommitted edit in the working tree changes nothing that runs, and the check still passes", code == 0, out)
        git(repo, "checkout", "--", "scripts/plugin_release_lib.py")

        git(repo, "config", "core.hooksPath", str(repo / ".githooks"))
        code, out = check(repo)
        expect("V8 red: a hooks path into the working tree fails and says to run make install",
               code == 1 and "not the installed copy" in out and "make install" in out, out)
        git(repo, "config", "core.hooksPath", "/tmp")
        code, out = check(repo)
        expect("V8 red: an unrelated hooks path fails", code == 1 and "not the installed copy" in out, out)
        git(repo, "config", "--unset", "core.hooksPath")
        code, out = check(repo)
        expect("V8 red: no hooks path fails", code == 1 and "not set" in out, out)
        install(repo)

        for rel, label in (("pre-push", "the pre-push hook"), ("commit-msg", "the commit-msg hook"),
                           ("scripts/scan_private_names.py", "the scanner"), ("scripts/plugin_release_lib.py", "a helper the hooks load")):
            original = (installed(repo) / rel).read_bytes()
            (installed(repo) / rel).write_bytes(original + b"# changed\n")
            code, out = check(repo)
            expect(f"V8 red: a changed installed copy of {label} fails, naming it and saying to run make install",
                   code == 1 and rel.split("/")[-1] in out and "differs" in out and "make install" in out, out)
            (installed(repo) / rel).write_bytes(original)
        (installed(repo) / "scripts" / "plugin_release_lib.py").unlink()
        code, out = check(repo)
        expect("V8 red: an installed copy that lacks a file fails", code == 1 and "plugin_release_lib.py" in out and "missing" in out, out)
        install(repo)
        executable(installed(repo) / "pre-commit", "#!/usr/bin/env bash\nexit 0\n")
        code, out = check(repo)
        expect("V8 red: a file in the installed directory that HEAD does not track fails, naming it", code == 1 and "pre-commit" in out and "does not track" in out, out)
        install(repo)
        code, out = check(repo)
        expect("V8 green: ... and make install puts it right", code == 0, out)

        # HEAD moves on without a new install: what runs is no longer what HEAD holds.
        (repo / "scripts" / "scan_private_names.py").write_text((repo / "scripts" / "scan_private_names.py").read_text() + "# a newer scanner\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "chore(scripts): a newer scanner")
        code, out = check(repo)
        expect("V8 red: after a commit that changes a script, the check fails until make install runs again",
               code == 1 and "scan_private_names.py" in out and "make install" in out, out)
        install(repo)
        code, out = check(repo)
        expect("V8 green: ... and passes once it has", code == 0, out)

        # An older commit checked out in the primary working tree does not touch
        # the installed copy.
        before = (installed(repo) / "pre-push").read_bytes()
        git(repo, "checkout", "-q", "HEAD~1")
        (repo / ".githooks" / "pre-push").write_text("#!/usr/bin/env bash\n# an older hook\nexit 0\n")
        git(repo, "checkout", "-q", "--", ".githooks/pre-push")
        git(repo, "checkout", "-q", "main")
        expect("an ordinary checkout leaves the installed hooks as they were", (installed(repo) / "pre-push").read_bytes() == before, "")

    # A linked worktree runs the one installed copy, from the primary checkout.
    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=False)
        worktree = Path(tmp) / "worktree"
        git(repo, "worktree", "add", "-q", "-b", "feature/x", str(worktree))
        code, out = check(worktree)
        expect("V8 green: a linked worktree whose tracked hooks equal the installed copy passes", code == 0, out)
        executable(worktree / ".githooks" / "pre-push", "#!/usr/bin/env bash\n# the branch's own pre-push\nexit 1\n")
        git(worktree, "add", "-A")
        git(worktree, "commit", "-q", "-m", "chore(repo): the branch's hooks")
        code, out = check(worktree)
        expect("V8 red: a linked worktree whose branch changes a hook fails: the installed copy is not what it tracks",
               code == 1 and "pre-push" in out and "differs" in out and "make install" in out, out)
        code, out = install(worktree)
        expect("install: refuses to run from a linked worktree and names the primary checkout", code == 1 and "linked worktree" in out and str(repo) in out, out)

    # what the check compares is every tracked file under .githooks and scripts,
    # so every script a hook loads, directly or through another, is on it
    text = (REAL / "scripts" / "check_hooks_active.sh").read_text()
    expect("the files hooks-active compares are every tracked file under .githooks and scripts, the test suites aside",
           'git ls-tree -r --name-only HEAD -- .githooks scripts > "$WORK/tracked"' in text
           and re.search(r"^\s*scripts/tests/\*\) continue ;;$", text, re.M) is not None, "")

    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=True, guard=False)
        (Path(tmp) / "names.txt").write_text("zzsentinel-person\n")
        git(repo, "config", "privatenames.file", str(Path(tmp) / "names.txt"))
        code, out = check(repo)
        expect("V8 red: a maintainer clone with a readable list but no external commit-msg guard fails and says how to install it", code == 1 and "leak guard is not installed" in out and "chmod +x" in out, out)
        executable(repo / ".git" / "hooks" / "commit-msg", "#!/usr/bin/env bash\nexit 0\n")
        code, out = check(repo)
        expect("V8 green: ... and passes once the guard is installed and executable", code == 0, out)


def case_boolean_spellings() -> None:
    """`privatenames.maintainer` is read as git reads a boolean: every spelling
    git accepts as true marks a maintainer's clone, every spelling of false a
    contributor's, and a value git refuses as a boolean fails the check."""
    for spelling in ("true", "TRUE", "True", "yes", "Yes", "on", "ON", "1"):
        with tempfile.TemporaryDirectory() as tmp:
            repo = clone(Path(tmp), maintainer=spelling)
            code, out = check(repo)
            expect(f"V8 red: privatenames.maintainer = {spelling!r} is a maintainer's clone, so an unset list fails",
                   code == 1 and "git config privatenames.file" in out, out)
    for spelling in ("false", "FALSE", "no", "off", "0"):
        with tempfile.TemporaryDirectory() as tmp:
            repo = clone(Path(tmp), maintainer=spelling, guard=False)
            code, out = check(repo)
            expect(f"V8 green: privatenames.maintainer = {spelling!r} is a contributor's clone, which passes without the list",
                   code == 0 and "contributor's clone" in out and "skipped" in out, out)
    for spelling in ("maybe", "ture", "yes please"):
        with tempfile.TemporaryDirectory() as tmp:
            repo = clone(Path(tmp), maintainer=spelling)
            (Path(tmp) / "names.txt").write_text("zzsentinel-person\n")
            git(repo, "config", "privatenames.file", str(Path(tmp) / "names.txt"))
            code, out = check(repo)
            expect(f"V8 red: privatenames.maintainer = {spelling!r}, which git refuses as a boolean, fails and says so",
                   code == 1 and "does not accept as a boolean" in out, out)


def case_role_and_list() -> None:
    """The role counts only from this clone's own configuration, and the list
    must be usable, not only readable."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=None)
        global_file = Path(tmp) / "global-gitconfig"
        global_file.write_text("[privatenames]\n\tmaintainer = false\n")
        r = subprocess.run(["bash", "scripts/check_hooks_active.sh"], cwd=repo, capture_output=True, text=True,
                           env={**os.environ, "GIT_CONFIG_GLOBAL": str(global_file)})
        expect("V8 red: a global privatenames.maintainer with nothing in the clone fails and says to record it in this clone",
               r.returncode == 1 and "has not recorded" in r.stderr and "in this clone" in r.stderr, r.stdout + r.stderr)
    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=True)
        (Path(tmp) / "names.txt").write_bytes("zzsentinel-person\n".encode("utf-16-le"))
        git(repo, "config", "privatenames.file", str(Path(tmp) / "names.txt"))
        code, out = check(repo)
        expect("V8 red: a readable list the scan cannot use (UTF-16) fails and names the problem", code == 1 and "cannot use" in out and "NUL byte" in out, out)


def case_fails_closed() -> None:
    """A step of the comparison that fails stops the check with a message: it
    never reads as "nothing extra" and so as a pass."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=False)
        code, out = check(repo)
        expect("(setup: the installed copy passes)", code == 0, out)
        # Each stub fails at once, its output empty: the step it runs in must
        # say so itself, not leave a later step to trip over what is missing.
        for tool, said in (("comm", "comm failed"), ("sort", "cannot be put in order"), ("sed", "cannot be put in order"),
                           ("find", "cannot be listed")):
            stubs = Path(tmp) / f"stub-{tool}"
            executable(stubs / tool, "#!/usr/bin/env bash\nexit 2\n")
            r = subprocess.run(["bash", "scripts/check_hooks_active.sh"], cwd=repo, capture_output=True, text=True,
                               env={**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"})
            expect(f"V8 red: a {tool} that fails, first on PATH, fails the check with a message saying so, instead of reporting no extra files",
                   r.returncode != 0 and said in r.stderr and "equals its tracked copy" not in r.stdout, r.stdout + r.stderr)
        stubs = Path(tmp) / "stub-git"
        real_git = shutil.which("git")
        executable(stubs / "git", f'#!/usr/bin/env bash\n[ "$1" = ls-tree ] && exit 128\nexec {real_git} "$@"\n')
        r = subprocess.run(["bash", "scripts/check_hooks_active.sh"], cwd=repo, capture_output=True, text=True,
                           env={**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"})
        expect("V8 red: a listing of HEAD's files that fails fails the check with a message, never an empty set to compare",
               r.returncode != 0 and "cannot be listed" in r.stderr, r.stdout + r.stderr)
        git(repo, "config", "core.hooksPath", "x")
        (repo / ".git" / "config").write_text((repo / ".git" / "config").read_text() + "[core\n")
        code, out = check(repo)
        expect("V8 red: a configuration git cannot read fails the check and says so, never reads as an unset hooks path",
               code != 0 and "cannot be read from the git configuration" in out and "not set" not in out, out)


def case_hooks_path_shape() -> None:
    """Only a versioned directory make install made counts: not the directory
    that holds them, not a link to one, not the single directory of the earlier
    layout."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=False)
        current = installed(repo)
        link = hooks_root(repo) / "current"
        link.symlink_to(current.name)
        for value, label in ((link, "a link to the installed copy"), (hooks_root(repo), "the directory that holds the copies"),
                             (hooks_root(repo) / "..", "a path that leaves it"), (hooks_root(repo) / "missing", "a copy that does not exist")):
            git(repo, "config", "core.hooksPath", str(value))
            code, out = check(repo)
            expect(f"V8 red: core.hooksPath at {label} fails and says to run make install", code == 1 and "not the installed copy" in out and "make install" in out, out)
        link.unlink()
        legacy = repo / ".git" / "engrava-hooks"
        shutil.copytree(current, legacy)
        git(repo, "config", "core.hooksPath", str(legacy.resolve()))
        code, out = check(repo)
        expect("V8 red: the single directory of the earlier layout fails and says to run make install", code == 1 and "make install" in out, out)
        code, out = install(repo)
        expect("install: from the earlier layout, the new copy is installed and named, and the old directory is left alone",
               code == 0 and legacy.is_dir() and installed(repo).parent == hooks_root(repo), out)
        code, out = check(repo)
        expect("V8 green: ... and the check passes", code == 0, out)

        # A directory of copies that is itself a link (into the working tree, say) is refused.
        moved = repo / "elsewhere"
        hooks_root(repo).rename(moved)
        (repo / ".git" / "engrava-hooks.d").symlink_to(moved)
        link = repo / ".git" / "engrava-hooks.d"
        code, out = check(repo)
        expect("V8 red: a copy reached through a linked engrava-hooks.d fails: the link is refused, no push until make check passes, remove the link (named), then make install",
               code == 1 and link_message(repo) in out and "follows the link" not in out, out)
        before = sorted(p.name for p in moved.iterdir())
        code, out = install(repo)
        expect("V8 red: ... and make install refuses it with the same words, writing nothing where the link points",
               code == 1 and link_message(repo) in out
               and sorted(p.name for p in moved.iterdir()) == before, out)


PROBE = r"""
__probe() {
  local hp
  hp="$(command git config --get core.hooksPath 2>/dev/null)" || hp=""
  {
    printf '@@ %s %s\n' "$__PROBE_STEP" "$hp"
    if [ -n "$hp" ] && [ -d "$hp" ]; then
      (cd "$hp" && command find . -type f -exec sha256sum {} + | LC_ALL=C sort -k2)
    fi
  } >> "$PROBE_LOG"
  __PROBE_STEP=$((__PROBE_STEP + 1))
}
__PROBE_STEP=0
trap '__probe' DEBUG
"""


def snapshots(log: Path) -> list[tuple[str, str]]:
    """(hooksPath, the set of its files with their digests) at every step."""
    out = []
    for block in log.read_text().split("@@ ")[1:]:
        head, _, body = block.partition("\n")
        out.append((head.partition(" ")[2], body))
    return out


def install_probed(repo: Path, log: Path) -> tuple[int, str]:
    probe = log.parent / "probe.sh"
    probe.write_text(PROBE)
    r = subprocess.run(["bash", "scripts/install_hooks.sh", "--no-commitlint"], cwd=repo, capture_output=True, text=True,
                       env={**os.environ, "BASH_ENV": str(probe), "PROBE_LOG": str(log)})
    return r.returncode, r.stdout + r.stderr


def digest_set(path: Path) -> str:
    lines = []
    for f in sorted(p for p in path.rglob("*") if p.is_file()):
        import hashlib
        lines.append(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  ./{f.relative_to(path)}")
    return "".join(sorted((line + "\n" for line in lines), key=lambda l: l.split("  ", 1)[1]))


def case_atomic_reinstall() -> None:
    """At every step of a reinstall core.hooksPath names a complete copy: the
    old one until the switch, the new one after it; and an install that stops
    part way leaves the old one in force."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=False)
        old = digest_set(installed(repo))
        (repo / "scripts" / "plugin_release_lib.py").write_text("# plugin_release_lib.py, a newer copy\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "chore(scripts): a newer helper")
        log = Path(tmp) / "probe.log"
        code, out = install_probed(repo, log)
        new = digest_set(installed(repo))
        seen = snapshots(log)
        bad = [step for step, (path, files) in enumerate(seen) if files not in (old, new)]
        expect("(setup: the probe ran at every step of the install, and the copy changed)", code == 0 and len(seen) > 20 and old != new, out + str(len(seen)))
        expect("V8 red: at every step of a reinstall, core.hooksPath names a complete copy, the old or the new",
               not bad, "\n".join(f"step {i}: {seen[i][0]}\n{seen[i][1]}" for i in bad[:3]))
        expect("V8 green: ... and the switch is one step: old before it, new after it",
               [files for _, files in seen] == sorted([files for _, files in seen], key=lambda f: f == new), "")
        expect("install: no copy is removed: the earlier one stays beside the one core.hooksPath now names",
               len(list(hooks_root(repo).iterdir())) == 2 and installed(repo).is_dir(), str(list(hooks_root(repo).iterdir())))

        # From the single directory of the earlier layout.
        legacy = repo / ".git" / "engrava-hooks"
        shutil.copytree(installed(repo), legacy)
        shutil.rmtree(hooks_root(repo))
        git(repo, "config", "core.hooksPath", str(legacy.resolve()))
        (repo / "scripts" / "plugin_release_lib.py").write_text("# plugin_release_lib.py, newer again\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "chore(scripts): a newer helper again")
        old = digest_set(legacy)
        log.unlink()
        code, out = install_probed(repo, log)
        new = digest_set(installed(repo))
        seen = snapshots(log)
        bad = [step for step, (path, files) in enumerate(seen) if files not in (old, new)]
        expect("V8 red: at every step of an install over the earlier layout, core.hooksPath names a complete copy",
               code == 0 and not bad and len(seen) > 20, out + "\n".join(f"step {i}: {seen[i][0]}\n{seen[i][1]}" for i in bad[:3]))

        # An install that stops part way (a copy that cannot be written).
        before_path, before = hooks_path(repo), digest_set(installed(repo))
        (repo / "scripts" / "plugin_release_lib.py").write_text("# plugin_release_lib.py, newest\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "chore(scripts): the newest helper")
        stubs = Path(tmp) / "stub-chmod"
        executable(stubs / "chmod", "#!/usr/bin/env bash\nexit 1\n")
        r = subprocess.run(["bash", "scripts/install_hooks.sh", "--no-commitlint"], cwd=repo, capture_output=True, text=True,
                           env={**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"})
        expect("V8 red: an install that stops part way leaves core.hooksPath on the old, complete copy, and no partial copy behind",
               r.returncode != 0 and hooks_path(repo) == before_path and digest_set(installed(repo)) == before
               and [p.name for p in hooks_root(repo).iterdir()] == [installed(repo).name], r.stdout + r.stderr)


def case_install_removes_nothing() -> None:
    """make install removes no copy: not the one it just named, whatever the
    clone's path holds; not one another install named; not the one a running
    git command read before the switch. And when it stops early it removes its
    own new copy only when git says for certain that core.hooksPath does not
    name it."""
    # A clone whose path holds pattern characters.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "release[1] * x"
        root.mkdir()
        repo = clone(root, maintainer=False)
        code, out = install(repo)
        expect("V8 red: in a clone at a path holding '[1]', '*' and a space, the copy core.hooksPath names exists after install, and the check passes",
               code == 0 and installed(repo).is_dir() and (installed(repo) / "pre-push").is_file() and check(repo)[0] == 0,
               out + check(repo)[1])

    # Two installs in sequence: both copies stay, the second is named.
    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=False)
        first = installed(repo)
        code, out = install(repo)
        second = installed(repo)
        expect("V8 red: two installs in sequence leave both copies, and core.hooksPath names the second",
               code == 0 and first != second and first.is_dir() and second.is_dir()
               and sorted(p.name for p in hooks_root(repo).iterdir()) == sorted([first.name, second.name]), out)

        # The switch is written, then the install stops; were the copy's
        # handler still armed, reading core.hooksPath back would fail (128).
        # The copy stays.
        real_git = shutil.which("git")
        stubs = Path(tmp) / "stub-git"
        executable(stubs / "git", f"""#!/usr/bin/env bash
if [ "$1 $2 $3" = "config --local core.hooksPath" ]; then {real_git} "$@"; exit 5; fi
if [ "$1 $2 $3 $4" = "config --local --get core.hooksPath" ]; then echo "fatal: bad config line" >&2; exit 128; fi
exec {real_git} "$@"
""")
        before = set(p.name for p in hooks_root(repo).iterdir())
        r = subprocess.run(["bash", "scripts/install_hooks.sh", "--no-commitlint"], cwd=repo, capture_output=True, text=True,
                           env={**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"})
        named = installed(repo)
        expect("V8 red: when an install stops right after writing core.hooksPath (a read of it would fail, 128), its new copy is kept, and core.hooksPath names a complete copy",
               r.returncode != 0 and named.name not in before and named.is_dir() and (named / "pre-push").is_file()
               and check(repo)[0] == 0, r.stdout + r.stderr + check(repo)[1])


def case_interrupted_then_another_install() -> None:
    """Install A writes core.hooksPath and is stopped before it finishes;
    meanwhile install B publishes its own copy. A's copy, which a push may
    already have read, is never removed."""
    real_git = shutil.which("git")
    for how, stop in (("fails", "exit 5"), ("is killed", "kill -TERM $PPID; exit 0")):
        with tempfile.TemporaryDirectory() as tmp:
            repo = clone(Path(tmp), maintainer=False)
            record = Path(tmp) / "a-wrote.txt"
            stubs = Path(tmp) / "stub-git"
            executable(stubs / "git", f"""#!/usr/bin/env bash
if [ "$1 $2 $3" = "config --local core.hooksPath" ] && [ ! -e '{record}' ]; then
  {real_git} "$@" || exit $?
  printf '%s' "$4" > '{record}'
  # install B, with the real git, publishes its own copy now
  PATH='{os.environ["PATH"]}' bash scripts/install_hooks.sh --no-commitlint >/dev/null 2>&1 || exit 7
  {stop}
fi
exec {real_git} "$@"
""")
            r = subprocess.run(["bash", "scripts/install_hooks.sh", "--no-commitlint"], cwd=repo, capture_output=True, text=True,
                               env={**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"})
            a_copy = Path(record.read_text()) if record.exists() else None
            expect(f"(setup: A wrote core.hooksPath, then B published another copy, then A {how})",
                   a_copy is not None and installed(repo) != a_copy and installed(repo).parent == hooks_root(repo)
                   and r.returncode != 0, r.stdout + r.stderr + str(a_copy))
            expect(f"V8 red: when install A {how} right after writing core.hooksPath and B has published since, A's copy still exists, whole",
                   a_copy is not None and (a_copy / "pre-push").is_file() and (a_copy / "scripts" / "scan_private_names.py").is_file(),
                   str(a_copy) + str(list(hooks_root(repo).iterdir())))


def main() -> int:
    case_role_and_list()
    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=False)
        code, out = check(repo)
        expect("a contributor's clone passes without the list, and says the scan is skipped", code == 0 and "contributor's clone" in out and "skipped" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=False, guard=True)
        code, out = check(repo)
        expect("an installed external guard alone does not make a clone a maintainer's: recorded false, no requirement", code == 0, out)

    for guard in (False, True):
        with tempfile.TemporaryDirectory() as tmp:
            repo = clone(Path(tmp), maintainer=None, guard=guard)
            (Path(tmp) / "names.txt").write_text("zzsentinel-person\n")
            git(repo, "config", "privatenames.file", str(Path(tmp) / "names.txt"))
            code, out = check(repo)
            expect(f"V8 red: a clone that has not recorded privatenames.maintainer fails and says how to record it (guard {'installed' if guard else 'absent'}, list set)",
                   code == 1 and "has not recorded" in out and "privatenames.maintainer true" in out and "privatenames.maintainer false" in out, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo = clone(Path(tmp), maintainer=True)
        code, out = check(repo)
        expect("V8 red: a clone marked privatenames.maintainer with privatenames.file unset fails and says how to set it", code == 1 and "git config privatenames.file" in out, out)
        git(repo, "config", "privatenames.file", str(Path(tmp) / "missing.txt"))
        code, out = check(repo)
        expect("V8 red: a list that cannot be read fails", code == 1 and "cannot be read" in out and "missing.txt" not in out, out)
        (Path(tmp) / "names.txt").write_text("zzsentinel-person\n")
        git(repo, "config", "privatenames.file", str(Path(tmp) / "names.txt"))
        code, out = check(repo)
        expect("V8 green: a maintainer's clone with a readable list passes", code == 0 and "list is readable" in out, out)
    case_installed_copy()
    case_fails_closed()
    case_hooks_path_shape()
    case_atomic_reinstall()
    case_install_removes_nothing()
    case_interrupted_then_another_install()
    case_boolean_spellings()
    if FAILURES:
        print(f"✗ hooks-active: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ hooks-active: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
