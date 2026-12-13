"""Disposable git repositories the release tests build, shared by the suites.

A fixture is a unit (`plugins/engrava`) with a `plugin.json`, a marketplace
entry and an `.mcp.json`, plus a script and a note outside the bundle, released
at a version by an annotated tag `engrava--vX.Y.Z` on `main`, with a work
branch cut from there. Nothing here touches the real repository.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

UNIT = "plugins/engrava"
NAME = "engrava"


def sh(cwd: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise RuntimeError(f"`{' '.join(args)}` failed in {cwd}:\n{result.stderr}")
    return result.stdout if "-z" in args else result.stdout.strip()


def write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def write_json(repo: Path, rel: str, data: object) -> None:
    write(repo, rel, json.dumps(data, indent=2) + "\n")


def read_json(repo: Path, rel: str) -> dict:
    return json.loads((repo / rel).read_text())


def init_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    sh(repo, "git", "init", "-q", "-b", "main")
    for key, value in (
        ("user.email", "t@example.invalid"),
        ("user.name", "T"),
        ("commit.gpgsign", "false"),
        ("tag.gpgsign", "false"),
    ):
        sh(repo, "git", "config", key, value)
    return repo


def commit(repo: Path, message: str) -> str:
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-q", "-m", message)
    return sh(repo, "git", "rev-parse", "HEAD")


def scaffold(repo: Path, version: str, with_changelog: bool = False) -> None:
    write_json(
        repo,
        ".claude-plugin/marketplace.json",
        {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
    )
    write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", {"name": NAME, "version": version, "description": "d"})
    write_json(
        repo,
        f"{UNIT}/.mcp.json",
        {"mcpServers": {"engrava": {"command": "uvx", "args": ["--from", "engrava-mcp>=0.8,<0.9", "engrava-mcp"]}}},
    )
    write(repo, f"{UNIT}/README.md", "readme\n")
    write(repo, "scripts/tool.py", "print(1)\n")
    write(repo, "NOTES.md", "notes\n")
    if with_changelog:
        write(
            repo,
            f"{UNIT}/CHANGELOG.md",
            "# Changelog\n\nAll notable changes to this bundle are documented here.\n"
            "Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).\n\n"
            f"## [{version}]\n\n### Added\n\n- A hand-written note for {version}.\n",
        )


def make_repo(root: Path, version: str = "0.1.0", with_changelog: bool = False) -> tuple[Path, str]:
    """A repository whose `main` is released at `version`; returns it and the
    released commit, with the work branch `staging` checked out."""
    repo = init_repo(root)
    scaffold(repo, version, with_changelog)
    base = commit(repo, "chore(repo): scaffold")
    sh(repo, "git", "tag", "-a", f"{NAME}--v{version}", "-m", "release", base)
    sh(repo, "git", "checkout", "-q", "-b", "staging")
    return repo, base


def empty_root(repo: Path) -> str:
    """The root commit of a repository that has nothing yet: the EMPTY TREE, as
    the real repository's first commit is."""
    sh(repo, "git", "commit", "-q", "--allow-empty", "-m", "chore(repo): initialize repository")
    return sh(repo, "git", "rev-parse", "HEAD")


def revert_of(repo: Path, sha: str) -> str:
    """An exact revert in the one form: `revert: <header>` and the full hash."""
    header = sh(repo, "git", "log", "-1", "--format=%s", sha)
    sh(repo, "git", "revert", "--no-commit", sha)
    return commit(repo, f"revert: {header}\n\nThis reverts commit {sha}.")


REAL_ROOT = Path(__file__).resolve().parent.parent.parent
PREPARE = REAL_ROOT / "scripts" / "release_prepare.py"
RELEASE_CHECK = REAL_ROOT / "scripts" / "check_release_pull_request.py"
NO_RELEASE_CHECK = REAL_ROOT / "scripts" / "check_no_release_pull_request.py"


SYNTHETIC_CHANGELOG = (
    "# Changelog\n\nAll notable changes to this bundle are documented here.\n"
    "Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).\n\n"
    "## [{version}]\n\n### Added\n\n- A synthetic note for {version}.\n"
)


def copy_real_tree(repo: Path, version: str = "0.1.0") -> None:
    """This repository's tracked tree, built from GIT OBJECTS (`git archive`), with
    the tests left out, so a fixture runs its own copy of every guard on a
    realistic tree (README, seam paragraph, the bundle). Modes and symlinks are
    kept and nothing untracked is included. When the working tree has staged or
    tracked edits, `git stash create` turns them into a commit object first
    (without touching the working tree or the stash), so a test of an uncommitted
    change to a script still runs it. A `git stash create` that fails raises: its
    empty output would otherwise read as a clean tree, and the tests would run
    the last commit instead of the code in front of them. The bundle's CHANGELOG is NOT the
    repository's own: it is a synthetic one-section file for `version`, so a
    fixture does not change when the real file gains a section. The manifest
    declares `version`."""
    identity = {**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    snapshot = subprocess.run(["git", "stash", "create"], cwd=REAL_ROOT, capture_output=True, text=True, env=identity)
    if snapshot.returncode != 0:
        raise RuntimeError(f"`git stash create` failed in {REAL_ROOT}, so the working tree cannot be snapshotted:\n{snapshot.stderr}")
    stash = snapshot.stdout.strip()
    archive = subprocess.run(
        ["git", "archive", stash or "HEAD", "--", ".", ":(exclude)scripts/tests"], cwd=REAL_ROOT, capture_output=True, check=True
    )
    subprocess.run(["tar", "-x", "-C", str(repo)], input=archive.stdout, check=True)
    write(repo, f"{UNIT}/CHANGELOG.md", SYNTHETIC_CHANGELOG.format(version=version))
    manifest = read_json(repo, f"{UNIT}/.claude-plugin/plugin.json")
    manifest["version"] = version
    write_json(repo, f"{UNIT}/.claude-plugin/plugin.json", manifest)


def run(script: str, repo: Path, *args: str, local: bool = False) -> tuple[int, str]:
    """A script of the fixture's own copy, run in the fixture. With `local`, it
    runs as in a maintainer's clone, not CI: PLUGIN_RELEASE_TAGS_COMPLETE is
    removed, so it asks origin whether main and the tags are current."""
    env = {name: value for name, value in os.environ.items() if not (local and name == "PLUGIN_RELEASE_TAGS_COMPLETE")}
    result = subprocess.run(
        [sys.executable, str(repo / "scripts" / script), *args],
        cwd=repo, capture_output=True, text=True, env=env,
    )
    return result.returncode, result.stdout + result.stderr


def real_repo(root: Path, released: bool = True, version: str = "0.1.0") -> tuple[Path, str]:
    """The real tree as `main`. With `released`, it is tagged `engrava--v0.1.0`
    (the tree declares 0.1.0), and a work branch `work` is checked out. Without,
    `main` is an empty root commit and the tree is not committed yet."""
    repo = init_repo(root)
    if released:
        copy_real_tree(repo, version)
        base = commit(repo, "chore(repo): the released tree")
        sh(repo, "git", "tag", "-a", f"{NAME}--v{version}", "-m", "release", base)
    else:
        base = empty_root(repo)
        copy_real_tree(repo, version)
    sh(repo, "git", "checkout", "-q", "-b", "work")
    return repo, base


def prepare_release(repo: Path, base: str) -> tuple[int, str]:
    return run("release_prepare.py", repo, "--main-ref", base)
