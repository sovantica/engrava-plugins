#!/usr/bin/env python3
"""Prove `.githooks/pre-push` actually enforces the release-version guard.

This is the answer to "the guard is not coupled to the release": CI's
`workflow_dispatch` live-check is a courtesy nobody is required to run, so
this repository's own `pre-push` hook is what refuses the git operation that
actually publishes a release tag. This test does not read the hook's source
and assert it "looks right" -- it wires up a disposable working repository
with the REAL hook (copied verbatim from this repository's `.githooks/`,
alongside the real guard scripts it invokes) and a disposable bare "origin",
then attempts real `git push` commands against it, exactly as a contributor
would from a shell with `core.hooksPath` set by `make install`.

Run via `make gate` or directly:
`python3 scripts/tests/test_pre_push_release_guard.py`.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PRE_PUSH_HOOK = REPO_ROOT / ".githooks" / "pre-push"
LIB_SCRIPT = REPO_ROOT / "scripts" / "plugin_release_lib.py"
GUARD_SCRIPT = REPO_ROOT / "scripts" / "check_release_version.py"

FAILURES = 0

# The six-invalid-shape case below needs the real `claude` CLI to prove the
# host validator refuses each shape for real. This suite is wired only from
# `make gate`'s `pre-push-hook` target (no GitHub Actions workflow runs it
# today -- `ci.yml`'s own header notes this repository does not install the
# CLI in CI at all), so on a machine without it that one case is SKIPPED,
# loudly, rather than failed. The "claude absent" case below needs no such
# skip: it simulates absence itself (by stripping the CLI's own directory
# from PATH for one `git push` subprocess), so it runs the same everywhere.
HAVE_CLAUDE = shutil.which("claude") is not None

UNIT = "plugins/engrava"
NAME = "engrava"


def sh(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"`{' '.join(args)}` failed in {cwd}:\n{result.stderr}")
    return result


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def read_json(path: Path) -> dict:
    return json.loads(path.read_text())


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        if detail:
            for line in detail.splitlines():
                print(f"    {line}")
        FAILURES += 1


def make_bare_origin(root: Path) -> Path:
    origin = root / "origin.git"
    origin.mkdir()
    sh(origin, "git", "init", "-q", "--bare")
    return origin


def make_work_repo(root: Path, origin: Path) -> Path:
    """A working checkout with the REAL pre-push hook wired via
    core.hooksPath -- exactly what `make install` does in the real
    repository, pointed at a copy of this repository's own hook and the two
    scripts it needs to run."""
    work = root / "work"
    work.mkdir()
    sh(work, "git", "init", "-q")
    sh(work, "git", "config", "user.email", "guard-test@example.invalid")
    sh(work, "git", "config", "user.name", "Guard Test")
    sh(work, "git", "config", "commit.gpgsign", "false")
    sh(work, "git", "config", "tag.gpgsign", "false")
    sh(work, "git", "remote", "add", "origin", str(origin))

    hooks_dir = work / ".githooks"
    hooks_dir.mkdir()
    hook_copy = hooks_dir / "pre-push"
    shutil.copy(PRE_PUSH_HOOK, hook_copy)
    hook_copy.chmod(hook_copy.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    sh(work, "git", "config", "core.hooksPath", str(hooks_dir.resolve()))

    # The hook resolves the guard from "$PRIMARY_ROOT/scripts/" -- give it a
    # real copy of the two files it needs, exactly as they exist in this
    # repository (not a stand-in).
    scripts_dir = work / "scripts"
    scripts_dir.mkdir()
    shutil.copy(LIB_SCRIPT, scripts_dir / "plugin_release_lib.py")
    shutil.copy(GUARD_SCRIPT, scripts_dir / "check_release_version.py")

    return work


def scaffold(repo: Path, version: str) -> str:
    write_json(
        repo / ".claude-plugin" / "marketplace.json",
        {
            "name": "sovantica",
            "description": "d",
            "owner": {"name": "Sovantica", "url": "https://github.com/sovantica"},
            "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}],
        },
    )
    # `description`/`author` are what the host's own `claude plugin validate
    # --strict` requires beyond this repository's own guards (see
    # `plugin_release_lib.host_validator_findings`'s docstring) -- this hook
    # now runs that validator, mandatorily, on every release attempt that
    # otherwise passes, so every case in this suite that expects a push to
    # succeed needs a fixture the host itself accepts too.
    write_json(
        repo / UNIT / ".claude-plugin" / "plugin.json",
        {"name": NAME, "version": version, "description": "d", "author": {"name": "Sovantica"}},
    )
    # A well-formed `.mcp.json` declaring the one required `engrava-mcp`
    # dependency specifier -- the release-version guard's canonical-shape
    # precondition now refuses a MISSING manifest outright (the root-cause
    # fix for the structure failing open; see plugin_release_lib's
    # `parse_manifest_shape`), so every case in this suite that expects a
    # push to succeed needs one, same as the other guards' fixtures.
    write_json(
        repo / UNIT / ".mcp.json",
        {
            "mcpServers": {
                "engrava": {
                    "command": "uvx",
                    "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                    "env": {"ENGRAVA_DB_PATH": "${HOME}/.engrava-memory.db"},
                }
            }
        },
    )
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-q", "-m", "chore: scaffold")
    return sh(repo, "git", "rev-parse", "HEAD").stdout.strip()


def commit(repo: Path, header: str) -> str:
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-q", "-m", header)
    return sh(repo, "git", "rev-parse", "HEAD").stdout.strip()


def set_version(repo: Path, version: str) -> None:
    path = repo / UNIT / ".claude-plugin" / "plugin.json"
    data = read_json(path)
    data["version"] = version
    write_json(path, data)


def push(repo: Path, *refs: str, env: dict[str, str] | None = None) -> tuple[int, str]:
    """`env`, if given, OVERRIDES (not replaces) the current process's own
    environment for this one subprocess -- used by
    `case_claude_cli_absent_refuses_the_push` to simulate the 'claude' CLI
    being missing without disturbing anything else the hook or the guard
    scripts need (git, python3, bash, tar all stay resolvable)."""
    run_env = None
    if env is not None:
        run_env = dict(os.environ)
        run_env.update(env)
    result = subprocess.run(
        ["git", "push", "origin", *refs], cwd=repo, capture_output=True, text=True, env=run_env
    )
    return result.returncode, (result.stdout + result.stderr)


def path_without_claude() -> str:
    """The current PATH with every directory that itself resolves `claude`
    removed -- everything else (git, python3, bash, tar) stays resolvable.
    Used to simulate "a machine that cannot run the host validator" for
    real, rather than mocking `command -v claude` inside the hook.

    Checks each PATH entry INDIVIDUALLY via `shutil.which(..., path=d)`
    rather than comparing resolved directories: `claude`'s own PATH entry
    (e.g. `~/.local/bin`) is commonly a symlink into an unrelated versioned
    install directory, so resolving symlinks before comparing would compare
    the wrong two paths and remove nothing.
    """
    dirs = os.environ.get("PATH", "").split(os.pathsep)
    return os.pathsep.join(d for d in dirs if shutil.which("claude", path=d) is None)


def remote_tags(origin: Path) -> set[str]:
    result = sh(origin, "git", "tag", "--list")
    return {line for line in result.stdout.splitlines() if line.strip()}


def case_first_release_pushes_cleanly() -> None:
    """The FIRST release's own tags, cut at the exact commit being pushed,
    must not be compared against themselves (see resolve_baseline's
    self-tag exclusion) -- a naive re-check here would refuse every release,
    including the very first one, since by push time both of its own tags
    already exist locally."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        base = scaffold(work, "0.1.0")
        sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        code, out = push(work, f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0")
        expect("pre-push: the first release's own paired tags push cleanly", code == 0, out)
        expect(
            "pre-push: both tags actually reached the remote",
            remote_tags(origin) == {f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0"},
        )


def case_invalid_next_release_is_refused_and_not_pushed() -> None:
    """The guard's own real logic runs here, not a stand-in: a `fix`-only
    range only warrants a PATCH, so declaring MINOR (0.2.0) must refuse --
    and, unlike a CI check, the push itself must not go through: the remote
    must end up with NEITHER of the invalid release's tags."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        base = scaffold(work, "0.1.0")
        sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        push(work, f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0")

        set_version(work, "0.2.0")
        bad = commit(work, "fix(memory): handle an empty search result")
        sh(work, "git", "tag", f"{UNIT}/v0.2.0", bad)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.2.0", "-m", f"{NAME}--v0.2.0", bad)

        code, out = push(work, f"{NAME}--v0.2.0", f"{UNIT}/v0.2.0")
        expect("pre-push: an oversized bump (fix-only -> MINOR) is refused at push time", code != 0, out)
        expect("pre-push: refusal names the release-version guard", "release-version guard" in out, out)
        expect(
            "pre-push: neither invalid tag reached the remote",
            remote_tags(origin) == {f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0"},
            f"remote tags: {remote_tags(origin)}",
        )

        # The corrected release (PATCH, matching the fix-only range) pushes.
        sh(work, "git", "tag", "-d", f"{UNIT}/v0.2.0")
        sh(work, "git", "tag", "-d", f"{NAME}--v0.2.0")
        set_version(work, "0.1.1")
        fixed = commit(work, "chore(plugin): correct the declared version")
        sh(work, "git", "tag", f"{UNIT}/v0.1.1", fixed)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.1", "-m", f"{NAME}--v0.1.1", fixed)
        code, out = push(work, f"{NAME}--v0.1.1", f"{UNIT}/v0.1.1")
        expect("pre-push: the corrected PATCH release pushes cleanly", code == 0, out)
        expect(
            "pre-push: the corrected release's tags reached the remote",
            {f"{NAME}--v0.1.1", f"{UNIT}/v0.1.1"} <= remote_tags(origin),
        )


def case_name_only_tag_for_nested_unit_is_refused() -> None:
    """The hook resolves a name-shaped tag's unit via `git ls-tree` over the
    WHOLE tree, filtering in Python -- not a glob pathspec passed to
    `ls-tree` itself, which has no wildcard pathspec magic at all (a
    pattern like '*/.claude-plugin/plugin.json' matches nothing, even
    against this fixture's own nested `plugins/engrava/...` layout, because
    ls-tree's path filtering is prefix matching, not fnmatch). Pushing ONLY
    a name-shaped tag for that nested unit -- no path-shaped counterpart in
    this same push -- must be refused as an unpaired release, not silently
    treated as unresolved and skipped."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        base = scaffold(work, "0.1.0")
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        code, out = push(work, f"{NAME}--v0.1.0")
        expect(
            "pre-push: a name-only tag for a nested unit is resolved (not skipped) and refused",
            code != 0,
            out,
        )
        expect(
            "pre-push: refusal names the missing path-shaped counterpart",
            "missing its counterpart tag" in out,
            out,
        )
        expect(
            "pre-push: the unpaired name-shaped tag does not reach the remote",
            remote_tags(origin) == set(),
            f"remote tags: {remote_tags(origin)}",
        )


def case_tag_version_mismatches_manifest_is_refused() -> None:
    """The release-version guard only ever reads plugin.json's declared
    version -- it has no way to notice that the TAG ITSELF names a
    different one. Pushing a fully-PAIRED pair of tags both named v9.9.9,
    while plugin.json still declares the valid first-release version
    0.1.0, must be refused for the tag/manifest version mismatch, even
    though the guard's own ordering/magnitude check -- reading only
    plugin.json -- would accept 0.1.0 as a valid first release on its
    own."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        base = scaffold(work, "0.1.0")
        sh(work, "git", "tag", f"{UNIT}/v9.9.9", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v9.9.9", "-m", f"{NAME}--v9.9.9", base)
        code, out = push(work, f"{NAME}--v9.9.9", f"{UNIT}/v9.9.9")
        expect("pre-push: a tag whose own version does not match plugin.json's is refused", code != 0, out)
        expect("pre-push: refusal names the version mismatch", "declares version 9.9.9" in out, out)
        expect(
            "pre-push: neither mismatched tag reaches the remote",
            remote_tags(origin) == set(),
            f"remote tags: {remote_tags(origin)}",
        )


def case_divergent_counterpart_in_same_push_is_refused() -> None:
    """Both halves of a pair being part of the SAME push is necessary but
    not sufficient -- they must also name the SAME commit. Pushing a
    path-shaped tag for one commit and a name-shaped tag of the SAME
    version for a DIFFERENT commit, together in one push, must be refused:
    a release is one commit's state, and two tags claiming the same
    version for two different commits is exactly the malformed, divergent
    pair `resolve_baseline` already refuses when it merely EXISTS in this
    repository's history -- this proves the pre-push hook refuses it within
    a single push event too, not only across separate ones."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        first = scaffold(work, "0.1.0")
        (work / "README.md").write_text("an unrelated follow-up, version unchanged\n")
        second = commit(work, "docs: unrelated follow-up")

        sh(work, "git", "tag", f"{UNIT}/v0.1.0", first)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", second)

        code, out = push(work, f"{UNIT}/v0.1.0", f"{NAME}--v0.1.0")
        expect(
            "pre-push: a same-push pair naming the same version but different commits is refused",
            code != 0,
            out,
        )
        expect("pre-push: refusal names the divergent commits", "different commits" in out, out)
        expect(
            "pre-push: neither half of the divergent pair reaches the remote",
            remote_tags(origin) == set(),
            f"remote tags: {remote_tags(origin)}",
        )


def case_malformed_dependency_specifier_is_refused_at_push_time() -> None:
    """PROOF 4 of 5 (see the root-cause fix): a malformed `engrava-mcp`
    dependency specifier in `.mcp.json` must be refused at push time, even
    though the version bump and tag pairing are both otherwise perfectly
    valid. Before `check_release_version.verify` gained its own
    canonical-shape precondition, this hook never read `.mcp.json` in any
    form -- only `check_bump_state.py` (guard 2, never invoked by this
    hook) did, and only as a branch reached solely when a value changed.
    This is what proves the fix is reachable from the actual git operation
    that publishes a release, not only from a guard nothing on the release
    path calls."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        write_json(
            work / ".claude-plugin" / "marketplace.json",
            {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
        )
        write_json(work / UNIT / ".claude-plugin" / "plugin.json", {"name": NAME, "version": "0.1.0"})
        write_json(
            work / UNIT / ".mcp.json",
            {
                "mcpServers": {
                    "engrava": {
                        "command": "uvx",
                        "args": ["--from", "engrava-mcp>=0.6,~=0.7", "engrava-mcp"],
                    }
                }
            },
        )
        sh(work, "git", "add", "-A")
        base = commit(work, "chore: scaffold with a malformed dependency specifier")
        sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        code, out = push(work, f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0")
        expect(
            "PROOF 4/5: a malformed engrava-mcp dependency specifier is refused at push time",
            code != 0,
            out,
        )
        expect(
            "pre-push: refusal names the release-version guard's canonical-shape check",
            "release-version guard" in out and "malformed dependency specifier" in out,
            out,
        )
        expect(
            "pre-push: neither tag reaches the remote",
            remote_tags(origin) == set(),
            f"remote tags: {remote_tags(origin)}",
        )


def case_counterpart_not_in_this_push_is_refused() -> None:
    """Both of a release's tags existing somewhere in the local repository
    is not the same as both being part of THIS push. Pushing only the
    path-shaped tag, while its name-shaped counterpart sits locally
    unpushed at the same commit, must be refused: the counterpart check is
    against what this invocation is actually publishing, not against what
    merely exists in local tag history."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        base = scaffold(work, "0.1.0")
        sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        # Push ONLY the path-shaped tag -- the name-shaped one stays local.
        code, out = push(work, f"{UNIT}/v0.1.0")
        expect(
            "pre-push: pushing only the path-shaped half of a locally-valid pair is refused",
            code != 0,
            out,
        )
        expect("pre-push: refusal names the missing counterpart", "missing its counterpart tag" in out, out)
        expect(
            "pre-push: the lone path-shaped tag does not reach the remote",
            remote_tags(origin) == set(),
            f"remote tags: {remote_tags(origin)}",
        )


def write_raw(path: Path, raw_text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw_text)


def case_plugin_json_duplicate_refused_by_hooks_own_resolution() -> None:
    """The hook's OWN inline Python (`read_manifest_for_unit`) reads
    plugin.json via `plugin_release_lib.read_json_at` now -- the same
    strict decoder every other manifest read on this release path uses.
    Before this round, that inline script used a bare `json.loads`, so a
    duplicate `version` key (invalid one first) parsed clean under
    last-name-wins and the hook's own point-2 check (tag version == manifest
    version) compared against the WRONG, shadowed value. This must refuse
    before `check_release_version.py verify` is even invoked -- the tag
    version literally cannot equal 'no readable version at all'."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        write_json(
            work / ".claude-plugin" / "marketplace.json",
            {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
        )
        write_raw(
            work / UNIT / ".claude-plugin" / "plugin.json",
            '{"name": "engrava", "version": "9.9.9", "version": "0.1.0"}\n',
        )
        write_json(
            work / UNIT / ".mcp.json",
            {
                "mcpServers": {
                    "engrava": {
                        "command": "uvx",
                        "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                    }
                }
            },
        )
        sh(work, "git", "add", "-A")
        base = commit(work, "chore: scaffold with a duplicate version key, invalid one first")
        sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        code, out = push(work, f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0")
        expect(
            "pre-push: a duplicate 'version' key in plugin.json (invalid one first) is refused "
            "by the hook's own manifest resolution",
            code != 0,
            out,
        )
        expect(
            "pre-push: refusal names the unreadable manifest, not a shadowed duplicate value",
            "has no readable name to pair against" in out or "no unit could be resolved" in out,
            out,
        )
        expect(
            "pre-push: neither tag reaches the remote",
            remote_tags(origin) == set(),
            f"remote tags: {remote_tags(origin)}",
        )


def case_marketplace_manifest_invalid_refused_at_push_time() -> None:
    """The marketplace-manifest precondition
    (`plugin_release_lib.marketplace_manifest_findings`), called
    unconditionally from `check_release_version.verify`, must refuse a
    syntactically invalid marketplace manifest at push time -- before this
    round, neither this hook nor `verify` ever read the marketplace
    manifest at all."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        write_raw(work / ".claude-plugin" / "marketplace.json", "{not valid json\n")
        write_json(work / UNIT / ".claude-plugin" / "plugin.json", {"name": NAME, "version": "0.1.0"})
        write_json(
            work / UNIT / ".mcp.json",
            {
                "mcpServers": {
                    "engrava": {
                        "command": "uvx",
                        "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                    }
                }
            },
        )
        sh(work, "git", "add", "-A")
        base = commit(work, "chore: scaffold with an invalid marketplace manifest")
        sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        code, out = push(work, f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0")
        expect(
            "pre-push: an invalid marketplace manifest is refused at push time",
            code != 0,
            out,
        )
        expect(
            "pre-push: refusal names the marketplace manifest",
            "marketplace manifest" in out and "not valid JSON" in out,
            out,
        )
        expect(
            "pre-push: neither tag reaches the remote",
            remote_tags(origin) == set(),
            f"remote tags: {remote_tags(origin)}",
        )


def case_name_collision_via_duplicate_name_key_does_not_misresolve() -> None:
    """`resolve_unit_for_name_tag` -- the hook's OWN manifest resolution --
    scans EVERY plugin.json in the tree for one declaring the pushed tag's
    name, and trusts the FIRST match. If that scan used a bare `json.loads`
    (this repository's state before this round), a DECOY unit whose own
    plugin.json declares a duplicate `name` key -- its real name first, a
    COLLIDING second copy of the name actually being released -- would
    parse clean under last-name-wins and be trusted as a match for that
    name, resolving the release to the WRONG unit's directory entirely.
    `check_release_version.verify` would then run -- and could pass -- for
    that wrong, decoy unit while the tag name suggests a different one was
    released. Routing this scan through `read_json_at`'s strict decoder
    closes it: the decoy's malformed manifest fails to parse at all, so
    the scan skips it and finds the REAL unit's clean manifest instead,
    regardless of tree ordering. The decoy directory (`plugins/aardvark`)
    is named to sort BEFORE the real unit (`plugins/engrava`) in
    `git ls-tree`'s traversal, so a working exploit truly depends on this
    scan trusting the decoy first, not on incidental ordering luck."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)

        # The REAL unit: a clean, valid first release. `owner` (marketplace)
        # and `description`/`author` (both plugin.json files, including the
        # decoy's below) are what the host's own `claude plugin validate
        # --strict` requires beyond this repository's own guards -- this
        # hook now runs that validator, mandatorily, on the marketplace
        # ROOT, which reads every listed entry's own plugin.json too.
        write_json(
            work / ".claude-plugin" / "marketplace.json",
            {
                "name": "sovantica",
                "description": "d",
                "owner": {"name": "Sovantica", "url": "https://github.com/sovantica"},
                "plugins": [
                    {"name": NAME, "source": f"./{UNIT}", "description": "d"},
                    {"name": "aardvark", "source": "./plugins/aardvark", "description": "decoy"},
                ],
            },
        )
        write_json(
            work / UNIT / ".claude-plugin" / "plugin.json",
            {"name": NAME, "version": "0.1.0", "description": "d", "author": {"name": "Sovantica"}},
        )
        write_json(
            work / UNIT / ".mcp.json",
            {
                "mcpServers": {
                    "engrava": {
                        "command": "uvx",
                        "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                    }
                }
            },
        )

        # The DECOY unit: sorts before `plugins/engrava` in `git ls-tree`'s
        # traversal, and its plugin.json declares a duplicate `name` key --
        # its own real name ("aardvark") first, a COLLIDING second copy of
        # "engrava" (the name actually being released) second. Under plain
        # `json.loads`'s last-name-wins semantics, this manifest's `name`
        # reads as "engrava" -- a false match for the tag being pushed.
        write_raw(
            work / "plugins" / "aardvark" / ".claude-plugin" / "plugin.json",
            '{"name": "aardvark", "name": "engrava", "version": "0.1.0", "description": "decoy", '
            '"author": {"name": "Sovantica"}}\n',
        )
        write_json(
            work / "plugins" / "aardvark" / ".mcp.json",
            {
                "mcpServers": {
                    "aardvark": {
                        "command": "uvx",
                        "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                    }
                }
            },
        )

        sh(work, "git", "add", "-A")
        base = commit(work, "chore: scaffold the real unit alongside a name-colliding decoy")

        # Only the REAL unit's counterpart is pushed. If the scan ever
        # trusted the decoy instead, the hook would compute the counterpart
        # as `plugins/aardvark/v0.1.0` -- absent from this push -- and
        # refuse for a missing counterpart instead of ever calling `verify`
        # on the real unit at all.
        sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)

        code, out = push(work, f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0")
        expect(
            "pre-push: a name-shaped tag resolves to the REAL unit, not a decoy whose "
            "colliding name is hidden behind a duplicate key",
            "verifying 'plugins/engrava'" in out,
            out,
        )
        expect(
            "pre-push: the decoy unit is never trusted as a match",
            "aardvark" not in out,
            out,
        )
        expect(
            "pre-push: the real release proceeds and reaches the remote",
            code == 0 and remote_tags(origin) == {f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0"},
            f"exit={code} remote tags: {remote_tags(origin)}\n{out}",
        )


def case_mcp_hidden_duplicate_refused_at_push_time() -> None:
    """A duplicate `mcpServers` key (the invalid value first) must be
    refused at push time via `check_release_version.verify`'s
    `mcp_dependency_shape_findings` precondition -- proving the fix is
    reachable from the real git operation that publishes a release, not
    only from a guard nothing on the release path calls."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        write_json(
            work / ".claude-plugin" / "marketplace.json",
            {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
        )
        write_json(work / UNIT / ".claude-plugin" / "plugin.json", {"name": NAME, "version": "0.1.0"})
        write_raw(
            work / UNIT / ".mcp.json",
            '{"mcpServers": {"engrava": {}}, '
            '"mcpServers": {"engrava": {"command": "uvx", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"]}}}\n',
        )
        sh(work, "git", "add", "-A")
        base = commit(work, "chore: scaffold with a duplicate mcpServers key, invalid one first")
        sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        code, out = push(work, f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0")
        expect(
            "pre-push: a duplicate `mcpServers` key (invalid one first) is refused at push time",
            code != 0,
            out,
        )
        expect(
            "pre-push: refusal names the duplicate key",
            "duplicate object key 'mcpServers'" in out,
            out,
        )
        expect(
            "pre-push: neither tag reaches the remote",
            remote_tags(origin) == set(),
            f"remote tags: {remote_tags(origin)}",
        )


def case_claude_cli_absent_refuses_the_push() -> None:
    """Point 4 (see the hook's own header) is MANDATORY: a release cannot be
    cut on a machine that cannot run the host validator against it. This
    simulates 'claude' being absent for real -- stripping its own directory
    from PATH for the `git push` subprocess alone, nothing else about the
    environment -- against an otherwise perfectly valid first release: the
    exact fixture that, WITH claude on PATH, is
    `case_first_release_pushes_cleanly` above."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        base = scaffold(work, "0.1.0")
        sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        code, out = push(
            work, f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0", env={"PATH": path_without_claude()}
        )
        expect(
            "pre-push: an otherwise-valid release is refused when 'claude' is not on PATH",
            code != 0,
            out,
        )
        expect(
            "pre-push: refusal names the host validator as mandatory",
            "cannot be cut without the host validator" in out,
            out,
        )
        expect(
            "pre-push: neither tag reaches the remote without the host validator available",
            remote_tags(origin) == set(),
            f"remote tags: {remote_tags(origin)}",
        )


def case_loosely_versioned_tag_is_not_release_shaped() -> None:
    """Parity fixture for the shared classifier (see
    `plugin_release_lib.classify_release_tag`'s own docstring): before this
    hook's classification was shared with `scripts/audit_release_tag.py`,
    its OWN shell glob (`*--v[0-9]*.[0-9]*.[0-9]*`) was LOOSER than the
    audit's anchored regex -- `[0-9]*` anchors only the FIRST character as a
    digit, so `notes--v1x.2y.3z` matched the glob and was refused here as an
    unresolvable release, even though the audit correctly treated it as
    unrelated. Pushing this tag alone (no counterpart, nothing else in the
    push) must now be a clean no-op: the hook must not even attempt to
    resolve a unit for it."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        base = scaffold(work, "0.1.0")
        sh(work, "git", "tag", "notes--v1x.2y.3z", base)
        code, out = push(work, "notes--v1x.2y.3z")
        expect(
            "pre-push: a loosely-versioned, non-release-shaped tag pushes cleanly",
            code == 0,
            out,
        )
        expect(
            "pre-push: the hook never attempts to resolve a unit for it",
            "no unit could be resolved" not in out,
            out,
        )
        expect(
            "pre-push: the unrelated tag reaches the remote",
            remote_tags(origin) == {"notes--v1x.2y.3z"},
            f"remote tags: {remote_tags(origin)}",
        )


def case_trailing_suffix_after_version_is_not_release_shaped() -> None:
    """The classifier is anchored at BOTH ends (`^...$`), not only the
    start: a mutation dropping the trailing `$` survives every other
    fixture in this suite unnoticed (a real regression run by hand),
    because nothing here ever pushes a tag with extra text AFTER an
    otherwise-valid `X.Y.Z`. `engrava--v0.1.0-rc1` must stay unrelated --
    without the end anchor, `.match()` would still accept the `X.Y.Z`
    prefix and silently drop `-rc1`, misclassifying an unrelated tag as
    this repository's own release shape and refusing an unrelated push."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        base = scaffold(work, "0.1.0")
        sh(work, "git", "tag", "engrava--v0.1.0-rc1", base)
        code, out = push(work, "engrava--v0.1.0-rc1")
        expect(
            "pre-push: a tag with trailing text after a valid X.Y.Z pushes cleanly",
            code == 0,
            out,
        )
        expect(
            "pre-push: the hook never attempts to resolve a unit for it",
            "no unit could be resolved" not in out,
            out,
        )
        expect(
            "pre-push: the unrelated tag reaches the remote",
            remote_tags(origin) == {"engrava--v0.1.0-rc1"},
            f"remote tags: {remote_tags(origin)}",
        )


def case_host_validator_refuses_the_six_invalid_shapes() -> None:
    """The host validator (`claude plugin validate --strict`, wired in via
    `plugin_release_lib.host_validator_findings`) is what catches a shape
    none of this repository's OWN guards do: each of the six fixtures below
    is valid JSON, strictly decodes, and resolves this unit's marketplace
    entry cleanly -- `check_release_version.verify` passes every one of
    them on its own -- yet the host's own schema refuses all six. SKIPPED
    (not failed) when the `claude` CLI is not on this machine (see the
    module-level `HAVE_CLAUDE` comment)."""
    if not HAVE_CLAUDE:
        print(
            "⚠ SKIPPED: the six host-validator shape fixtures need the 'claude' CLI, which is "
            "not on PATH here."
        )
        return

    owner = {"name": "Sovantica", "url": "https://github.com/sovantica"}
    entry = {"name": NAME, "source": f"./{UNIT}", "description": "d"}
    plugin_json = {"name": NAME, "version": "0.1.0", "description": "d", "author": {"name": "Sovantica"}}

    def run_shape(label: str, marketplace: dict, plugin: dict) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            origin = make_bare_origin(root)
            work = make_work_repo(root, origin)
            write_json(work / ".claude-plugin" / "marketplace.json", marketplace)
            write_json(work / UNIT / ".claude-plugin" / "plugin.json", plugin)
            write_json(
                work / UNIT / ".mcp.json",
                {
                    "mcpServers": {
                        "engrava": {
                            "command": "uvx",
                            "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                            "env": {"ENGRAVA_DB_PATH": "${HOME}/.engrava-memory.db"},
                        }
                    }
                },
            )
            sh(work, "git", "add", "-A")
            base = commit(work, f"chore: scaffold with {label}")
            sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
            sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
            code, out = push(work, f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0")
            expect(f"host validator: {label} is refused at push time", code != 0, out)
            expect(
                f"host validator: {label} -- refusal names claude plugin validate --strict",
                "claude plugin validate --strict" in out,
                out,
            )
            expect(
                f"host validator: {label} -- neither tag reaches the remote",
                remote_tags(origin) == set(),
                f"remote tags: {remote_tags(origin)}",
            )

    run_shape(
        "a non-string plugin.json description",
        {"name": "sovantica", "description": "d", "owner": owner, "plugins": [entry]},
        {**plugin_json, "description": 12345},
    )
    run_shape(
        "a non-object plugin.json author",
        {"name": "sovantica", "description": "d", "owner": owner, "plugins": [entry]},
        {**plugin_json, "author": "Sovantica"},
    )
    run_shape(
        "a missing marketplace top-level name",
        {"description": "d", "owner": owner, "plugins": [entry]},
        plugin_json,
    )
    run_shape(
        "a missing marketplace entry name",
        {
            "name": "sovantica",
            "description": "d",
            "owner": owner,
            "plugins": [{"source": f"./{UNIT}", "description": "d"}],
        },
        plugin_json,
    )
    run_shape(
        "a scalar unrelated marketplace entry",
        {"name": "sovantica", "description": "d", "owner": owner, "plugins": [entry, "not-an-object"]},
        plugin_json,
    )
    run_shape(
        "a duplicate marketplace entry resolving to the same unit",
        {
            "name": "sovantica",
            "description": "d",
            "owner": owner,
            "plugins": [entry, {"name": NAME, "source": f"./{UNIT}", "description": "d2"}],
        },
        plugin_json,
    )


def case_host_validator_strict_flag_matters() -> None:
    """A mutation dropping `--strict` from the `claude plugin validate`
    invocation survives all six shapes above unnoticed: every one of them
    is a hard ERROR the host reports regardless of `--strict` (confirmed by
    hand against the real CLI). `--strict`'s own documented effect is
    escalating WARNINGS to failures -- a manifest missing only `description`
    and `author` passes with warnings and exit 0 WITHOUT `--strict`, and is
    refused only WITH it. SKIPPED when the CLI is not on this machine, same
    as the six-shape case above."""
    if not HAVE_CLAUDE:
        print(
            "⚠ SKIPPED: this case needs the real 'claude' CLI to prove --strict changes the "
            "outcome, which is not on PATH here."
        )
        return

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        write_json(
            work / ".claude-plugin" / "marketplace.json",
            {
                "name": "sovantica",
                "description": "d",
                "owner": {"name": "Sovantica", "url": "https://github.com/sovantica"},
                "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}],
            },
        )
        # Deliberately missing `description`/`author` -- warnings only, not
        # errors, under the host's own schema. This is the one shape that
        # actually needs `--strict` to be refused at all.
        write_json(work / UNIT / ".claude-plugin" / "plugin.json", {"name": NAME, "version": "0.1.0"})
        write_json(
            work / UNIT / ".mcp.json",
            {
                "mcpServers": {
                    "engrava": {
                        "command": "uvx",
                        "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                        "env": {"ENGRAVA_DB_PATH": "${HOME}/.engrava-memory.db"},
                    }
                }
            },
        )
        sh(work, "git", "add", "-A")
        base = commit(work, "chore: scaffold with no description or author (warnings only)")
        sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        code, out = push(work, f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0")
        expect(
            "pre-push: a warnings-only manifest (missing description/author) is refused, "
            "proving --strict is actually in effect",
            code != 0,
            out,
        )
        expect(
            "pre-push: neither tag reaches the remote",
            remote_tags(origin) == set(),
            f"remote tags: {remote_tags(origin)}",
        )


def case_host_validator_checks_the_unit_directly_not_only_the_marketplace_root() -> None:
    """A mutation that drops the per-UNIT `claude plugin validate --strict`
    call (validating only the marketplace root) survives all six shapes and
    the --strict case above unnoticed: confirmed by hand that the
    marketplace root's own validation already recurses into a referenced
    unit's `plugin.json` far enough to catch a non-string `description` or
    non-object `author` there too. What the marketplace root does NOT
    recurse into is a unit's OWN skills/commands/agents -- a skill file with
    no YAML frontmatter (a real warning `claude plugin validate --strict`
    reports, confirmed by hand) is invisible from the marketplace root and
    caught only by validating the unit's own directory directly. The real
    shipped bundle carries exactly this shape
    (`plugins/engrava/skills/memory/SKILL.md`), so this is not a contrived
    edge case. SKIPPED when the CLI is not on this machine."""
    if not HAVE_CLAUDE:
        print(
            "⚠ SKIPPED: this case needs the real 'claude' CLI to prove the unit is validated "
            "directly, which is not on PATH here."
        )
        return

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        origin = make_bare_origin(root)
        work = make_work_repo(root, origin)
        scaffold(work, "0.1.0")
        # A skill with no frontmatter -- a warning the marketplace root's
        # own validation never surfaces (confirmed by hand), only a direct
        # validation of the unit's own directory does.
        skill_path = work / UNIT / "skills" / "memory" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text("no frontmatter here, just prose\n")
        sh(work, "git", "add", "-A")
        base = commit(work, "chore: add a skill file with no YAML frontmatter")
        sh(work, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(work, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        code, out = push(work, f"{NAME}--v0.1.0", f"{UNIT}/v0.1.0")
        expect(
            "pre-push: a skill with no frontmatter is refused -- caught only by validating the "
            "unit directly, not by the marketplace root alone",
            code != 0,
            out,
        )
        expect(
            "pre-push: refusal names the unit, not only the marketplace root",
            f"the {UNIT!r} unit" in out,
            out,
        )
        expect(
            "pre-push: neither tag reaches the remote",
            remote_tags(origin) == set(),
            f"remote tags: {remote_tags(origin)}",
        )


def main() -> int:
    if not PRE_PUSH_HOOK.exists():
        print(f"✗ {PRE_PUSH_HOOK} does not exist -- nothing to test", file=sys.stderr)
        return 1

    case_first_release_pushes_cleanly()
    case_invalid_next_release_is_refused_and_not_pushed()
    case_name_only_tag_for_nested_unit_is_refused()
    case_tag_version_mismatches_manifest_is_refused()
    case_divergent_counterpart_in_same_push_is_refused()
    case_malformed_dependency_specifier_is_refused_at_push_time()
    case_counterpart_not_in_this_push_is_refused()
    case_plugin_json_duplicate_refused_by_hooks_own_resolution()
    case_marketplace_manifest_invalid_refused_at_push_time()
    case_mcp_hidden_duplicate_refused_at_push_time()
    case_name_collision_via_duplicate_name_key_does_not_misresolve()
    case_claude_cli_absent_refuses_the_push()
    case_loosely_versioned_tag_is_not_release_shaped()
    case_trailing_suffix_after_version_is_not_release_shaped()
    case_host_validator_refuses_the_six_invalid_shapes()
    case_host_validator_strict_flag_matters()
    case_host_validator_checks_the_unit_directly_not_only_the_marketplace_root()

    if FAILURES:
        print(f"✗ pre-push release guard: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ pre-push release guard: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
