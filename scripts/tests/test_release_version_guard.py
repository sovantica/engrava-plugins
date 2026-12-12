#!/usr/bin/env python3
"""Prove Guard 1 (`scripts/check_release_version.py`) refuses every state that
would let a bad release through, and accepts every state that is a genuinely
valid one.

Every case below builds a disposable, throwaway git repository under a
temporary directory -- never this checkout -- with the minimal shape a
bundle needs (a marketplace manifest, a unit's `plugin.json`, an `.mcp.json`)
and invokes the guard against it via subprocess, exactly as CI would. This is
what "watched refusing" means: the assertions below run the real script
against a real (if disposable) git history, not a description of what it
should do.

Run via `make gate` (see the Makefile's `release-version-guard` target) or
directly: `python3 scripts/tests/test_release_version_guard.py`.

Exit 0 = every case behaved as required. Exit 1 = at least one did not.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
GUARD = REPO_ROOT / "scripts" / "check_release_version.py"

FAILURES = 0


def sh(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"`{' '.join(args)}` failed in {cwd}:\n{result.stderr}")
    return result


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def init_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    sh(repo, "git", "init", "-q")
    sh(repo, "git", "config", "user.email", "guard-test@example.invalid")
    sh(repo, "git", "config", "user.name", "Guard Test")
    sh(repo, "git", "config", "commit.gpgsign", "false")
    sh(repo, "git", "config", "tag.gpgsign", "false")
    return repo


def scaffold(
    repo: Path,
    units: dict[str, str],  # unit_rel -> plugin_name
    versions: dict[str, str],  # unit_rel -> version
) -> str:
    """Write a marketplace manifest + one plugin.json per unit, commit, return the sha."""
    entries = [
        {"name": name, "source": f"./{unit}", "description": "d"}
        for unit, name in units.items()
    ]
    write_json(repo / ".claude-plugin" / "marketplace.json", {"name": "sovantica", "plugins": entries})
    for unit, name in units.items():
        write_json(repo / unit / ".claude-plugin" / "plugin.json", {"name": name, "version": versions[unit]})
        write_json(repo / unit / ".mcp.json", {"mcpServers": {}})
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-q", "-m", "chore: scaffold")
    return sh(repo, "git", "rev-parse", "HEAD").stdout.strip()


def commit(repo: Path, header: str, body: str | None = None) -> str:
    sh(repo, "git", "add", "-A")
    args = ["git", "commit", "-q", "-m", header]
    if body:
        args += ["-m", body]
    sh(repo, *args)
    return sh(repo, "git", "rev-parse", "HEAD").stdout.strip()


def set_version(repo: Path, unit: str, version: str) -> None:
    path = repo / unit / ".claude-plugin" / "plugin.json"
    data = json.loads(path.read_text())
    data["version"] = version
    write_json(path, data)


def tag_path_shaped(repo: Path, unit: str, version: str, at: str) -> str:
    name = f"{unit}/v{version}"
    sh(repo, "git", "tag", name, at)
    return name


def tag_name_shaped(repo: Path, plugin_name: str, version: str, at: str, annotated: bool = True) -> str:
    name = f"{plugin_name}--v{version}"
    if annotated:
        sh(repo, "git", "tag", "-a", name, "-m", name, at)
    else:
        sh(repo, "git", "tag", name, at)
    return name


def run_guard(repo: Path, unit: str, head: str = "HEAD") -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, str(GUARD), "verify", unit, "--repo-root", str(repo), "--head-ref", head],
        capture_output=True,
        text=True,
    )
    return result.returncode, (result.stdout + result.stderr)


def expect(label: str, exit_code: int, output: str, want_exit: int, want_substr: str | None = None) -> None:
    global FAILURES
    ok = exit_code == want_exit and (want_substr is None or want_substr in output)
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        print(f"    expected exit {want_exit}" + (f", output containing {want_substr!r}" if want_substr else ""))
        print(f"    got exit {exit_code}, output:")
        for line in output.splitlines():
            print(f"      {line}")
        FAILURES += 1


def branch_from(repo: Path, at: str, name: str) -> None:
    sh(repo, "git", "checkout", "-q", "-b", name, at)


UNIT = "plugins/engrava"
NAME = "engrava"


def base_repo(root: Path, base_version: str = "0.1.0") -> tuple[Path, str]:
    repo = init_repo(root)
    base_commit = scaffold(repo, {UNIT: NAME}, {UNIT: base_version})
    tag_path_shaped(repo, UNIT, base_version, base_commit)
    tag_name_shaped(repo, NAME, base_version, base_commit, annotated=True)
    return repo, base_commit


def case_1_marked_commit_ordering_and_magnitude() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        branch_from(repo, base, "under")
        set_version(repo, UNIT, "0.1.1")
        commit(
            repo,
            "fix!: correct the durable store path",
            "BREAKING CHANGE: existing users must move their database file.",
        )
        code, out = run_guard(repo, UNIT, "under")
        expect("case 1: undersized bump (0.1.1) on a marked commit is refused", code, out, 1, "REFUSED")

        branch_from(repo, base, "right")
        set_version(repo, UNIT, "0.2.0")
        commit(
            repo,
            "fix!: correct the durable store path",
            "BREAKING CHANGE: existing users must move their database file.",
        )
        code, out = run_guard(repo, UNIT, "right")
        expect("case 1: MINOR bump (0.2.0) for the same marked commit is accepted", code, out, 0, "OK")


def case_2_ordering_refuses_equal_and_lower() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        branch_from(repo, base, "equal")
        (repo / "NOTES.md").write_text("attempting a same-version release\n")
        commit(repo, "chore(plugin): re-declare the version")
        code, out = run_guard(repo, UNIT, "equal")
        expect("case 2: version equal to the last release tag is refused", code, out, 1, "not strictly greater")

        branch_from(repo, base, "lower")
        set_version(repo, UNIT, "0.0.9")
        commit(repo, "chore(plugin): lower the version by mistake")
        code, out = run_guard(repo, UNIT, "lower")
        expect("case 2: version lower than the last release tag is refused", code, out, 1, "not strictly greater")


def case_3_first_release_literal() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        code, out = run_guard(repo, UNIT)
        expect("case 3: first release accepts 0.1.0 with no tag present", code, out, 0, "OK")

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.2.0"})
        code, out = run_guard(repo, UNIT)
        expect("case 3: first release refuses 0.2.0 with no tag present", code, out, 1, "REFUSED")


def case_3b_tag_pairing() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        branch_from(repo, base, "feat-branch")
        set_version(repo, UNIT, "0.2.0")
        commit(repo, "feat(memory): add a new tool")
        code, out = run_guard(repo, UNIT, "feat-branch")
        expect(
            "case 3b: both tags at one commit (annotated name-shaped + lightweight path-shaped) is accepted",
            code,
            out,
            0,
            "OK",
        )

    # Name-shaped tag only -- the state a contributor reaches running the
    # host's `claude plugin tag` on its own.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        base = scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        tag_name_shaped(repo, NAME, "0.1.0", base, annotated=True)
        branch_from(repo, base, "feat-branch")
        set_version(repo, UNIT, "0.2.0")
        commit(repo, "feat(memory): add a new tool")
        code, out = run_guard(repo, UNIT, "feat-branch")
        expect(
            "case 3b: name-shaped tag only is refused, naming the missing path-shaped tag",
            code,
            out,
            1,
            "engrava/v0.1.0",
        )

    # Path-shaped tag only.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        base = scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        tag_path_shaped(repo, UNIT, "0.1.0", base)
        branch_from(repo, base, "feat-branch")
        set_version(repo, UNIT, "0.2.0")
        commit(repo, "feat(memory): add a new tool")
        code, out = run_guard(repo, UNIT, "feat-branch")
        expect(
            "case 3b: path-shaped tag only is refused, naming the missing name-shaped tag",
            code,
            out,
            1,
            "engrava--v0.1.0",
        )

    # Both present, divergent commits.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        base = scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        (repo / "README.md").write_text("unrelated follow-up\n")
        second = commit(repo, "docs: unrelated follow-up")
        tag_path_shaped(repo, UNIT, "0.1.0", base)
        tag_name_shaped(repo, NAME, "0.1.0", second, annotated=True)
        branch_from(repo, second, "feat-branch")
        set_version(repo, UNIT, "0.2.0")
        commit(repo, "feat(memory): add a new tool")
        code, out = run_guard(repo, UNIT, "feat-branch")
        expect(
            "case 3b: both tags present but on different commits is refused as divergent",
            code,
            out,
            1,
            "different commits",
        )


def case_a_rename_refused() -> None:
    """Narrowing 1 (see plugin_release_lib's module docstring): a plugin is
    never renamed in place. A plugin.json `name` change between the
    baseline release and head must be REFUSED outright -- not resolved by
    searching the name-shaped tag namespace under the OLD name the baseline
    release was cut under. The historical-name discovery machinery this
    used to require is gone; the guard now requires the plugin's name at
    the baseline commit to match its name at head, and refuses, naming the
    rename, when it does not -- even though the rename commit itself
    carries a breaking marker (guard 1 still governs bump SIZE for a marked
    change; it does not make a rename resolvable).

    An alias name-shaped tag ("engrava-renamed--v0.1.0") is planted at the
    SAME baseline commit, under the NEW name, alongside the normal
    "engrava--v0.1.0" tag base_repo() already cuts. Without it, disabling
    the name-equality check inside `resolve_baseline` still passes this
    case for the WRONG reason: with no tag under the new name at all,
    `resolve_baseline` would still refuse at its "no matching --v0.1.0 tag"
    branch regardless of whether the name check ran. With the alias tag in
    place, a fully-paired baseline resolves under the new name at 0.1.0 --
    the mutation described above then has nothing else left to refuse on,
    so only an intact name-equality check makes this case behave as
    required."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))  # tags "engrava" v0.1.0, both shapes, at `base`
        tag_name_shaped(repo, "engrava-renamed", "0.1.0", base, annotated=True)
        branch_from(repo, base, "renamed")
        plugin_json = repo / UNIT / ".claude-plugin" / "plugin.json"
        manifest = json.loads(plugin_json.read_text())
        manifest["name"] = "engrava-renamed"
        write_json(plugin_json, manifest)
        commit(
            repo,
            "feat(plugin)!: rename the plugin",
            "BREAKING CHANGE: install coordinates change; users must reinstall under the new name.",
        )
        set_version(repo, UNIT, "0.2.0")
        commit(repo, "fix(memory): unrelated small fix after the rename")
        code, out = run_guard(repo, UNIT, "renamed")
        expect(
            "case A: a plugin rename between the baseline release and head is refused outright, "
            "even with a fully-paired baseline resolvable under the new name",
            code, out, 1, "rename",
        )


def case_b_unpaired_newer_name_tag_refused() -> None:
    """An unpaired, newer name-shaped tag existing alongside an OLDER, fully
    paired release must not let that older pair silently stand in as the
    baseline. The malformed, higher-versioned state (someone ran
    `claude plugin tag` for the next release without cutting its path-shaped
    counterpart) must itself be refused, not quietly skipped past."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))  # a fully valid 0.1.0 pair at `base`
        (repo / "NOTES.md").write_text("an in-flight release attempt\n")
        stray_commit = commit(repo, "chore(plugin): prepare an in-flight release")
        tag_name_shaped(repo, NAME, "0.2.0", stray_commit, annotated=True)  # name tag only -- no path tag
        branch_from(repo, stray_commit, "candidate")
        set_version(repo, UNIT, "0.1.1")
        commit(repo, "fix(memory): unrelated fix")
        code, out = run_guard(repo, UNIT, "candidate")
        expect(
            "case B: an unpaired newer name-shaped tag is refused rather than silently using the older path baseline",
            code, out, 1, "REFUSED",
        )


def case_4_fix_and_perf_both_patch() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        branch_from(repo, base, "fix-only")
        set_version(repo, UNIT, "0.1.1")
        commit(repo, "fix(memory): handle an empty search result")
        code, out = run_guard(repo, UNIT, "fix-only")
        expect("case 4: fix-only range accepts a PATCH bump", code, out, 0, "OK")

        branch_from(repo, base, "perf-only")
        set_version(repo, UNIT, "0.1.1")
        commit(repo, "perf(memory): cache the connection")
        code, out = run_guard(repo, UNIT, "perf-only")
        expect("case 4: perf-only range accepts a PATCH bump", code, out, 0, "OK")


def case_5_feat_requires_minor() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        branch_from(repo, base, "under")
        set_version(repo, UNIT, "0.1.1")
        commit(repo, "feat(memory): add a new tool")
        code, out = run_guard(repo, UNIT, "under")
        expect("case 5: feat range refuses a PATCH bump", code, out, 1, "REFUSED")

        branch_from(repo, base, "right")
        set_version(repo, UNIT, "0.2.0")
        commit(repo, "feat(memory): add a new tool")
        code, out = run_guard(repo, UNIT, "right")
        expect("case 5: feat range accepts a MINOR bump", code, out, 0, "OK")


def case_6_oversized_bump_refused() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        branch_from(repo, base, "over")
        set_version(repo, UNIT, "0.2.0")
        commit(repo, "fix(memory): handle an empty search result")
        code, out = run_guard(repo, UNIT, "over")
        expect("case 6: fix-only range refuses an oversized MINOR bump", code, out, 1, "REFUSED")


def case_6b_multistep_jump_refused() -> None:
    """The rule is that the increment must match the map EXACTLY -- not just
    reach or exceed the right level. A same-shape jump of more than one step
    (two patches, two minors, two majors at once) is not a canonical
    single-step bump and must be refused even though its LEVEL matches what
    the commits demand. A guard that checks only "is the bump at least the
    required level" -- e.g. one that accepts any head > base with the right
    number of non-zero trailing components -- would let this through."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        branch_from(repo, base, "multi-patch")
        set_version(repo, UNIT, "0.1.2")
        commit(repo, "fix(memory): handle an empty search result")
        code, out = run_guard(repo, UNIT, "multi-patch")
        expect(
            "case 6b: a two-step PATCH jump (0.1.0 -> 0.1.2) is refused even though PATCH is the required level",
            code, out, 1, "REFUSED",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        branch_from(repo, base, "multi-minor")
        set_version(repo, UNIT, "0.3.0")
        commit(repo, "feat(memory): add a new tool")
        code, out = run_guard(repo, UNIT, "multi-minor")
        expect(
            "case 6b: a two-step MINOR jump (0.1.0 -> 0.3.0) is refused even though MINOR is the required level",
            code, out, 1, "REFUSED",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp), base_version="1.0.0")
        branch_from(repo, base, "multi-major")
        set_version(repo, UNIT, "3.0.0")
        commit(
            repo,
            "fix!: correct the durable store path",
            "BREAKING CHANGE: existing users must move their database file.",
        )
        code, out = run_guard(repo, UNIT, "multi-major")
        expect(
            "case 6b: a two-step MAJOR jump (1.0.0 -> 3.0.0) is refused even though MAJOR is the required level",
            code, out, 1, "REFUSED",
        )


def case_7_no_release_types() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        branch_from(repo, base, "unchanged")
        (repo / "NOTES.md").write_text("attempting a release at the unchanged version\n")
        commit(repo, "chore(plugin): re-declare the version")
        code, out = run_guard(repo, UNIT, "unchanged")
        expect(
            "case 7: no-release-type range refuses a release at the unchanged version",
            code,
            out,
            1,
            "not strictly greater",
        )

        branch_from(repo, base, "increased")
        set_version(repo, UNIT, "0.1.1")
        commit(repo, "test(memory): add a regression test")
        code, out = run_guard(repo, UNIT, "increased")
        expect(
            "case 7: no-release-type range refuses an increased version (the discriminating half)",
            code,
            out,
            1,
            "REFUSED",
        )


def case_8_above_1_0_0() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp), base_version="1.0.0")
        branch_from(repo, base, "under")
        set_version(repo, UNIT, "1.1.0")
        commit(repo, "fix!: correct the durable store path", "BREAKING CHANGE: users must move their database.")
        code, out = run_guard(repo, UNIT, "under")
        expect("case 8: above 1.0.0, a marked commit refuses a MINOR bump", code, out, 1, "REFUSED")

        branch_from(repo, base, "right")
        set_version(repo, UNIT, "2.0.0")
        commit(repo, "fix!: correct the durable store path", "BREAKING CHANGE: users must move their database.")
        code, out = run_guard(repo, UNIT, "right")
        expect("case 8: above 1.0.0, a marked commit accepts a MAJOR bump", code, out, 0, "OK")


def case_9_real_semver_comparison() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp), base_version="0.9.0")
        branch_from(repo, base, "numeric")
        set_version(repo, UNIT, "0.10.0")
        commit(repo, "feat(memory): add a new tool")
        code, out = run_guard(repo, UNIT, "numeric")
        expect("case 9: 0.9.0 -> 0.10.0 is accepted (numeric compare, not string)", code, out, 0, "OK")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        branch_from(repo, base, "malformed")
        set_version(repo, UNIT, "not-a-version")
        commit(repo, "chore(plugin): corrupt the version field")
        code, out = run_guard(repo, UNIT, "malformed")
        expect("case 9: a malformed version is refused", code, out, 1, "REFUSED")

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        branch_from(repo, base, "prerelease")
        set_version(repo, UNIT, "0.2.0-rc.1")
        commit(repo, "feat(memory): add a new tool")
        code, out = run_guard(repo, UNIT, "prerelease")
        expect(
            "case 9: a prerelease-tagged version is refused (this scheme has no prerelease channel)",
            code,
            out,
            1,
            "REFUSED",
        )


OTHER_UNIT = "plugins/other"
OTHER_NAME = "other"


def two_unit_repo(root: Path) -> tuple[Path, str]:
    repo = init_repo(root)
    base = scaffold(repo, {UNIT: NAME, OTHER_UNIT: OTHER_NAME}, {UNIT: "0.1.0", OTHER_UNIT: "0.1.0"})
    tag_path_shaped(repo, UNIT, "0.1.0", base)
    tag_name_shaped(repo, NAME, "0.1.0", base, annotated=True)
    tag_path_shaped(repo, OTHER_UNIT, "0.1.0", base)
    tag_name_shaped(repo, OTHER_NAME, "0.1.0", base, annotated=True)
    return repo, base


def case_11_unit_attribution() -> None:
    # (a) a feat under a DIFFERENT unit's directory leaves this unit's
    # required bump untouched -- a PATCH release for THIS unit still passes.
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = two_unit_repo(Path(tmp))
        branch_from(repo, base, "other-feat")
        set_version(repo, OTHER_UNIT, "0.2.0")
        commit(repo, "feat(other): add a capability to the OTHER bundle")
        set_version(repo, UNIT, "0.1.1")
        commit(repo, "fix(memory): unrelated small fix in THIS unit")
        code, out = run_guard(repo, UNIT, "other-feat")
        expect(
            "case 11a: a feat under a different unit's directory does not raise this unit's required bump",
            code,
            out,
            0,
            "OK",
        )

    # (b) shared top-level marketplace state (e.g. the marketplace's own
    # "name") is attributed to EVERY unit -- changing it demands a bump here.
    # Tested both ways, like case 1: an insufficient bump is refused and the
    # required one is accepted, so a guard that simply excludes shared state
    # (which would compute "no requirement" either way) cannot pass both.
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = two_unit_repo(Path(tmp))
        branch_from(repo, base, "shared-rename")
        manifest_path = repo / ".claude-plugin" / "marketplace.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["name"] = "sovantica-renamed"
        write_json(manifest_path, manifest)
        shared_rename_commit = commit(
            repo, "feat(marketplace)!: rename the marketplace", "BREAKING CHANGE: install coordinates change."
        )

        branch_from(repo, shared_rename_commit, "shared-rename-under")
        set_version(repo, UNIT, "0.1.1")
        commit(repo, "chore(plugin): re-declare version after shared rename")
        code, out = run_guard(repo, UNIT, "shared-rename-under")
        expect(
            "case 11b: a marked change to shared top-level marketplace state refuses an insufficient bump",
            code,
            out,
            1,
            "REFUSED",
        )

        branch_from(repo, shared_rename_commit, "shared-rename-right")
        set_version(repo, UNIT, "0.2.0")
        commit(repo, "chore(plugin): re-declare version after shared rename")
        code, out = run_guard(repo, UNIT, "shared-rename-right")
        expect(
            "case 11b: the same marked shared-state change accepts the required MINOR bump",
            code,
            out,
            0,
            "OK",
        )

    # (c) a marked change to ANOTHER unit's own marketplace entry leaves this
    # unit's required bump untouched.
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = two_unit_repo(Path(tmp))
        branch_from(repo, base, "other-entry-rename")
        manifest_path = repo / ".claude-plugin" / "marketplace.json"
        manifest = json.loads(manifest_path.read_text())
        for entry in manifest["plugins"]:
            if entry["source"] == f"./{OTHER_UNIT}":
                entry["name"] = "other-renamed"
        write_json(manifest_path, manifest)
        commit(repo, "feat(marketplace)!: rename the OTHER bundle's entry", "BREAKING CHANGE: its install coordinate changes.")
        set_version(repo, UNIT, "0.1.1")
        commit(repo, "fix(memory): unrelated small fix in THIS unit")
        code, out = run_guard(repo, UNIT, "other-entry-rename")
        expect(
            "case 11c: a marked rename of ANOTHER unit's own entry does not raise this unit's required bump",
            code,
            out,
            0,
            "OK",
        )

    # (d) the discriminating case: a marked rename of THIS unit's OWN entry,
    # followed by a fix inside its directory, must refuse a PATCH and accept
    # a MINOR.
    with tempfile.TemporaryDirectory() as tmp:
        repo, base = two_unit_repo(Path(tmp))
        branch_from(repo, base, "own-entry-rename-patch")
        manifest_path = repo / ".claude-plugin" / "marketplace.json"
        manifest = json.loads(manifest_path.read_text())
        for entry in manifest["plugins"]:
            if entry["source"] == f"./{UNIT}":
                entry["name"] = "engrava-renamed"
        write_json(manifest_path, manifest)
        commit(repo, "feat(marketplace)!: rename this unit's own entry", "BREAKING CHANGE: its install coordinate changes.")
        set_version(repo, UNIT, "0.1.1")
        commit(repo, "fix(memory): unrelated small fix in THIS unit")
        code, out = run_guard(repo, UNIT, "own-entry-rename-patch")
        expect(
            "case 11d: a marked rename of THIS unit's own entry refuses a PATCH release",
            code,
            out,
            1,
            "REFUSED",
        )

        branch_from(repo, base, "own-entry-rename-minor")
        manifest2 = json.loads(manifest_path.read_text())
        for entry in manifest2["plugins"]:
            if entry["source"] == f"./{UNIT}":
                entry["name"] = "engrava-renamed"
        write_json(manifest_path, manifest2)
        commit(repo, "feat(marketplace)!: rename this unit's own entry", "BREAKING CHANGE: its install coordinate changes.")
        set_version(repo, UNIT, "0.2.0")
        commit(repo, "fix(memory): unrelated small fix in THIS unit")
        code, out = run_guard(repo, UNIT, "own-entry-rename-minor")
        expect(
            "case 11d: the same marked rename of THIS unit's own entry accepts a MINOR release",
            code,
            out,
            0,
            "OK",
        )


def mcp_path(repo: Path, unit: str = UNIT) -> Path:
    return repo / unit / ".mcp.json"


def write_mcp_args(repo: Path, args: list[str], unit: str = UNIT) -> None:
    write_json(
        mcp_path(repo, unit),
        {
            "mcpServers": {
                "engrava": {
                    "command": "uvx",
                    "args": args,
                    "env": {"ENGRAVA_DB_PATH": "${HOME}/.engrava-memory.db"},
                }
            }
        },
    )


def write_mcp_raw(repo: Path, raw_text: str, unit: str = UNIT) -> None:
    """Write literal (possibly invalid-JSON) text as the unit's `.mcp.json`."""
    path = mcp_path(repo, unit)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw_text)


def write_mcp_bytes(repo: Path, raw_bytes: bytes, unit: str = UNIT) -> None:
    """Write literal (possibly non-UTF-8) bytes as the unit's `.mcp.json`."""
    path = mcp_path(repo, unit)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw_bytes)


def plugin_json_path(repo: Path, unit: str = UNIT) -> Path:
    return repo / unit / ".claude-plugin" / "plugin.json"


def marketplace_path(repo: Path) -> Path:
    return repo / ".claude-plugin" / "marketplace.json"


def write_plugin_json_raw(repo: Path, raw_text: str, unit: str = UNIT) -> None:
    """Write literal (possibly invalid-JSON) text as the unit's `plugin.json`."""
    path = plugin_json_path(repo, unit)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw_text)


def write_marketplace_raw(repo: Path, raw_text: str) -> None:
    """Write literal (possibly invalid-JSON) text as the root marketplace manifest."""
    path = marketplace_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw_text)


def case_12_mcp_dependency_shape_precondition() -> None:
    """Guard 1 itself -- not only the pre-push hook or the audit that call
    it -- must refuse each of the three ways recognition used to fail open
    (see `plugin_release_lib.mcp_dependency_shape_findings`'s own
    docstring). Before this case existed, NO test in this suite ever wrote
    a real `.mcp.json` server with `args` at all (`scaffold` only ever
    writes `{"mcpServers": {}}`), so a regression in the shared precondition
    -- reachable from this guard directly, with no diff or baseline
    involved -- could survive this whole file unnoticed."""
    # Bypass A: an embedded newline inside the specifier must not defeat
    # recognition (a bare `.` in the old pattern could not match across it).
    # Asserted against the SHAPE diagnostic specifically, not the generic
    # "malformed dependency specifier" wrapper text every finding shares --
    # removing `re.DOTALL` from `_DEPENDENCY_ARG_PATTERN` still leaves this
    # fixture refused (the newline-carrying argument is no longer recognised
    # as a specifier attempt at all, so it is refused for MULTIPLICITY --
    # zero recognised specifiers -- instead), so a generic wrapper-text
    # assertion cannot tell the two apart. See the rebuilt
    # `case_unrecognised_operator_is_malformed_not_absent` in
    # `test_bump_state_guard.py`, which the same reasoning is lifted from.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_args(repo, ["--from", "engrava-mcp>=0.6,\n<0.7", "engrava-mcp"])
        commit(repo, "chore(mcp): declare a specifier with an embedded newline")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 12a: an embedded newline in the dependency specifier is refused for its SHAPE, "
            "not merely recognised as absent",
            code, out, 1, "is not the required '>=X.Y[.Z],<Z.W[.V]' shape",
        )

    # Bypass B: two canonical specifiers in one server's args -- multiplicity
    # is refused unconditionally, not only when a guard's own diff logic
    # happens to run (it never does on a first release, which this is).
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_args(repo, ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp>=0.6,<0.8", "engrava-mcp"])
        commit(repo, "chore(mcp): declare the specifier twice")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 12b: two canonical engrava-mcp specifiers in one server are refused",
            code, out, 1, "exactly one is required",
        )

    # Bypass C: an inverted/empty interval (lower bound not below upper).
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_args(repo, ["--from", "engrava-mcp>=0.7.1,<0.7", "engrava-mcp"])
        commit(repo, "chore(mcp): declare an inverted interval")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 12c: an inverted interval (>=0.7.1,<0.7) is refused",
            code, out, 1, "not strictly below",
        )

    # Bypass D: nothing protects the EXACT package-prefix comparison
    # (`match.group(1) == package`) on its own -- an unrelated argument that
    # happens to carry a package-shaped prefix and an operator (here
    # "other-mcp>=1.0,<2.0", beside the real "engrava-mcp" specifier) must be
    # classified as UNRELATED and ignored, not counted as a second candidate.
    # A mutant that recognises any package-name-shaped prefix as "the"
    # specifier regardless of which package it names would see TWO
    # candidates here and wrongly refuse; this fixture requires success.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_args(
            repo,
            ["--from", "engrava-mcp>=0.6,<0.7", "other-mcp>=1.0,<2.0", "engrava-mcp"],
        )
        commit(repo, "chore(mcp): declare an unrelated package-shaped argument beside the specifier")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 12d: an unrelated package-shaped argument (other-mcp>=1.0,<2.0) beside the "
            "canonical specifier is ignored, not counted",
            code, out, 0, "OK",
        )


def write_mcp_servers(repo: Path, servers: dict, unit: str = UNIT) -> None:
    write_json(mcp_path(repo, unit), {"mcpServers": servers})


def case_13_bundle_wide_cardinality() -> None:
    """Multiplicity is bundle-wide, not per server (see
    `plugin_release_lib.mcp_dependency_shape_findings`'s module comment on
    why the per-server rule got a multi-server bundle wrong in both
    directions). Proved both ways, on a first release so no diff or
    baseline logic is involved."""
    # Direction 1: two DIFFERENT servers each declaring their OWN single
    # "engrava-mcp" specifier each individually satisfy a PER-SERVER "exactly
    # one" rule -- the bundle nonetheless carries the dependency twice, and
    # must be refused.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_servers(
            repo,
            {
                "engrava": {
                    "command": "uvx",
                    "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                },
                "engrava-secondary": {
                    "command": "uvx",
                    "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                },
            },
        )
        commit(repo, "chore(mcp): declare the specifier once in each of two servers")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 13a: two specifiers in DIFFERENT servers are refused bundle-wide, even though "
            "each server individually declares only one",
            code, out, 1, "exactly one is required",
        )

    # Direction 2: a legitimate, unrelated server whose `args` carry nothing
    # to do with "engrava-mcp" must not be refused for declaring the
    # specifier zero times -- only the bundle's TOTAL count is checked.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_servers(
            repo,
            {
                "engrava": {
                    "command": "uvx",
                    "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                },
                "other-service": {
                    "command": "npx",
                    "args": ["--yes", "some-other-tool", "--verbose"],
                },
            },
        )
        commit(repo, "chore(mcp): add an unrelated server with ordinary arguments")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 13b: a legitimate unrelated server with ordinary arguments passes -- it is not "
            "refused for declaring the specifier zero times",
            code, out, 0, "OK",
        )


def case_14_manifest_structural_findings() -> None:
    """The manifest's own STRUCTURE must fail closed, not just the argument
    classifier inside it: each of these deviations exited 0 through this
    guard before the root-cause fix (`plugin_release_lib.parse_manifest_shape`).
    Every one is proved here directly against guard 1 (see
    `test_pre_push_release_guard.py` and `test_audit_release_tag.py` for the
    same proof through the hook and the audit, and `test_bump_state_guard.py`
    for guard 2)."""
    # A root that is a JSON array, not an object.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(repo, "[]\n")
        commit(repo, "chore(mcp): corrupt the manifest into a JSON array")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 14a: a `.mcp.json` root that is a JSON array is refused, not silently skipped",
            code, out, 1, "not an object",
        )

    # Invalid JSON entirely -- must be CAUGHT, not raise an uncaught traceback.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(repo, "{not valid json\n")
        commit(repo, "chore(mcp): corrupt the manifest with invalid JSON")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 14b: invalid JSON is refused with a diagnostic, not an uncaught traceback",
            code, out, 1, "not valid JSON",
        )

    # `mcpServers` absent entirely.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(repo, "{}\n")
        commit(repo, "chore(mcp): remove mcpServers entirely")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 14c: a manifest with no `mcpServers` at all is refused, not treated as empty",
            code, out, 1, "`mcpServers` is absent",
        )

    # `mcpServers` present but not an object.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(repo, '{"mcpServers": "not-an-object"}\n')
        commit(repo, "chore(mcp): corrupt mcpServers into a string")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 14d: `mcpServers` that is not an object is refused",
            code, out, 1, "`mcpServers` is a str, not an object",
        )

    # A server entry that is not an object.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(repo, '{"mcpServers": {"engrava": "not-an-object"}}\n')
        commit(repo, "chore(mcp): corrupt the engrava server entry into a string")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 14e: a server entry that is not an object is refused",
            code, out, 1, "mcpServers.engrava is a str, not an object",
        )

    # A command-based server with no `args` at all.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(repo, '{"mcpServers": {"engrava": {"command": "uvx"}}}\n')
        commit(repo, "chore(mcp): drop args from the command-based server")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 14f: a command-based server with no `args` at all is refused",
            code, out, 1, "mcpServers.engrava.args is absent",
        )

    # `args` present but not a list.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(repo, '{"mcpServers": {"engrava": {"command": "uvx", "args": "engrava-mcp>=0.6,<0.7"}}}\n')
        commit(repo, "chore(mcp): corrupt args into a bare string")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 14g: `args` that is not a list is refused",
            code, out, 1, "mcpServers.engrava.args is a str, not a list",
        )

    # An `args` element that is not a string.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"command": "uvx", "args": ["--from", 7, "engrava-mcp"]}}}\n',
        )
        commit(repo, "chore(mcp): corrupt one args element into a number")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 14h: a non-string `args` element is refused",
            code, out, 1, "mcpServers.engrava.args[1] is a int, not a string",
        )

    # The file itself absent.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        mcp_path(repo, UNIT).unlink()
        commit(repo, "chore(mcp): remove .mcp.json entirely")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 14i: a missing `.mcp.json` is refused, not treated as nothing to check",
            code, out, 1, "the file is absent or unreadable",
        )


def case_15_transport_tagged_union() -> None:
    """The url/command carve-out in `plugin_release_lib._parse_server_shape`
    must be an explicit tagged union of exactly two transports, not one
    condition (`"command" not in server and "args" not in server`) standing
    in for both of them. Every fixture below is refused before this fix, and
    each is the ONLY one of the four that fails when its own branch of the
    fix is removed -- see the mutation sweep note in the commit this case
    was added in. `case_13b` above and `case 16` below already cover a
    legitimate url-only server and an unrelated ordinary server passing, so
    this case only adds the four refusals."""
    # A server naming neither transport at all -- the empty object. The old
    # single condition (`"command" not in server and "args" not in server`)
    # read this identically to a legitimate url-transport server and let it
    # through with no finding at all.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(repo, '{"mcpServers": {"engrava": {}}}\n')
        commit(repo, "chore(mcp): reduce the server entry to an empty object")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 15a: a server naming neither `url` nor `command` (the empty object) is refused",
            code, out, 1, "carries neither `url` nor `command`",
        )

    # `args` present, `command` absent -- there is no transport for `args` to
    # belong to. The old condition only skipped when BOTH `command` and
    # `args` were missing, so this server (carrying a canonical specifier,
    # which would otherwise satisfy guard 1's own dependency check) slipped
    # through as if it were a url-transport server.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"args": ["--from", "engrava-mcp>=0.6,<0.7", '
            '"engrava-mcp"]}}}\n',
        )
        commit(repo, "chore(mcp): drop command while keeping args")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 15b: `args` with no `command` is refused, not treated as a url-transport server",
            code, out, 1, "carries neither `url` nor `command`",
        )

    # `url` together with `command` -- naming both transports at once.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"url": "https://mcp.example.invalid/engrava", '
            '"command": "uvx"}}}\n',
        )
        commit(repo, "chore(mcp): add url alongside the existing command")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 15c: `url` together with `command` is refused, not accepted as either transport",
            code, out, 1, "carries `url` together with",
        )

    # `url` together with `args` (no `command`) -- same defect, the other
    # field.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"url": "https://mcp.example.invalid/engrava", '
            '"args": ["--verbose"]}}}\n',
        )
        commit(repo, "chore(mcp): add url alongside a bare args list")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 15d: `url` together with `args` is refused, not accepted as either transport",
            code, out, 1, "carries `url` together with",
        )

    # `url` together with `command` AND a fully valid `args` list (a string
    # list, no shape problems of its own). Distinct from case 15c: there,
    # `args` is absent, so an implementation that checks the url/command
    # conflict only AFTER first requiring `args` to be present would still
    # refuse this fixture for the wrong reason ("args is absent") and pass
    # 15c by accident. Here `args` fully validates on its own, so nothing
    # BUT the url/command tagged-union check itself can catch it -- proved
    # to matter: an earlier draft of this fix (`if has_url and not
    # has_command:` guarding the conflict, rather than `if has_url:` first)
    # passed 15c (refused for "args absent") while silently admitting this
    # fixture with zero findings.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"url": "https://mcp.example.invalid/engrava", '
            '"command": "uvx", "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"]}}}\n',
        )
        commit(repo, "chore(mcp): add url to an otherwise fully valid command-based server")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 15e: `url` together with a fully valid `command`+`args` pair is still refused",
            code, out, 1, "carries `url` together with",
        )

    # Legitimate behaviour intact: a url-only server, carrying no package
    # specifier, still passes with no finding at all.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo, '{"mcpServers": {"engrava": {"url": "https://mcp.example.invalid/engrava"}}}\n'
        )
        commit(repo, "chore(mcp): switch to a url-only remote transport")
        code, out = run_guard(repo, UNIT)
        expect("case 15f: a url-only server passes", code, out, 0, "OK")


def case_16_json_constants_rejected() -> None:
    """`json.loads` accepts the non-standard tokens `NaN`/`Infinity`/
    `-Infinity` by default (`json.loads('{"a": NaN}')` returns `{'a': nan}`
    with no error), even though none of the three is valid JSON. None is
    caught by any of this module's TYPE checks -- `command`'s value and an
    `env` entry's value are never validated as strings -- so a manifest
    carrying one in such a field parsed clean before this fix and reached a
    successful release. All three fixtures below plant their token in `env`,
    a field this module never type-checks, to prove the rejection happens at
    the JSON layer itself rather than being an accidental side effect of some
    other check. `-Infinity` gets its own fixture rather than riding on
    `Infinity`'s: `parse_constant` receives it as its own literal string, so
    a callback that pattern-matches `"NaN"`/`"Infinity"` by name and misses
    `"-Infinity"` would pass the first two fixtures and still fail this one
    silently."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"command": "uvx", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"], '
            '"env": {"ENGRAVA_TIMEOUT": NaN}}}}\n',
        )
        commit(repo, "chore(mcp): plant a NaN constant in an env value")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 16a: a manifest carrying the non-standard `NaN` constant is refused as invalid "
            "JSON",
            code, out, 1, "not valid JSON",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"command": "uvx", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"], '
            '"env": {"ENGRAVA_TIMEOUT": Infinity}}}}\n',
        )
        commit(repo, "chore(mcp): plant an Infinity constant in an env value")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 16b: a manifest carrying the non-standard `Infinity` constant is refused as "
            "invalid JSON",
            code, out, 1, "not valid JSON",
        )

    # `-Infinity` is a THIRD, separate token in `json.loads`'s constant
    # grammar -- distinct from `Infinity` at the callback level (`parse_constant`
    # receives the literal string `"-Infinity"`, not `"Infinity"` with a
    # separately-parsed sign). A fix that pattern-matches only `"NaN"` and
    # `"Infinity"` (e.g. `if constant in ("NaN", "Infinity"): raise ...`)
    # rejects the first two fixtures above and still silently accepts this
    # one -- proved by planting it here rather than assuming the other two
    # fixtures exercise it.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"command": "uvx", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"], '
            '"env": {"ENGRAVA_TIMEOUT": -Infinity}}}}\n',
        )
        commit(repo, "chore(mcp): plant a -Infinity constant in an env value")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 16c: a manifest carrying the non-standard `-Infinity` constant is refused as "
            "invalid JSON",
            code, out, 1, "not valid JSON",
        )


def case_17_plugin_json_strict_decode() -> None:
    """The root-cause fix: `plugin.json` is now read through the SAME strict
    decoder `.mcp.json` already used (`plugin_release_lib.
    strict_json_decode`, via `read_json_at`/`read_manifest_at`). Before this
    round, `plugin.json` was read with plain `json.loads` -- no
    `object_pairs_hook`, no `parse_constant` -- so a duplicate key (last-
    name-wins) or a NaN/Infinity constant parsed clean. Reproduced exactly
    as the review found it: a duplicate `version` where the INVALID one
    comes first, shadowed by a later, valid-looking duplicate."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_plugin_json_raw(
            repo,
            '{"name": "engrava", "version": "9.9.9", "version": "0.1.0"}\n',
        )
        commit(repo, "chore(plugin): duplicate the version field, invalid one first")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 17a: plugin.json's duplicate 'version' key (invalid one first) is refused, "
            "not silently resolved to the later, valid-looking duplicate",
            code, out, 1, "duplicate object key 'version'",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_plugin_json_raw(
            repo,
            '{"name": "engrava", "version": "0.1.0", "note": NaN}\n',
        )
        commit(repo, "chore(plugin): plant a NaN constant in an unchecked field")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 17b: plugin.json carrying the non-standard `NaN` constant is refused",
            code, out, 1, "non-standard constant",
        )


def case_18_marketplace_manifest_strict_decode_and_precondition() -> None:
    """The marketplace manifest is now (a) read through the same strict
    decoder as everything else, and (b) validated at head_ref UNCONDITIONALLY
    as a precondition (`plugin_release_lib.marketplace_manifest_findings`) --
    before this round, neither the pre-push hook nor the post-push audit
    ever read the marketplace manifest at all (both call only `verify`,
    which never touched it), so a syntactically invalid one, or one simply
    missing this unit's own entry, passed both untouched."""
    # A duplicate `plugins` key, invalid (empty) array first, a valid one
    # (carrying this unit's entry) second -- the exact "invalid one came
    # first" shape the review reproduced for plugin.json, here for the
    # marketplace manifest instead.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_marketplace_raw(
            repo,
            '{"name": "sovantica", "plugins": [], '
            '"plugins": [{"name": "engrava", "source": "./plugins/engrava", "description": "d"}]}\n',
        )
        commit(repo, "chore(marketplace): duplicate the plugins array, invalid one first")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 18a: the marketplace manifest's duplicate 'plugins' key (invalid one first) "
            "is refused",
            code, out, 1, "duplicate object key 'plugins'",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_marketplace_raw(
            repo,
            '{"name": "sovantica", '
            '"plugins": [{"name": "engrava", "source": "./plugins/engrava", "description": "d"}], '
            '"extra": NaN}\n',
        )
        commit(repo, "chore(marketplace): plant a NaN constant in an unchecked field")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 18b: the marketplace manifest carrying the non-standard `NaN` constant is "
            "refused",
            code, out, 1, "non-standard constant",
        )

    # Syntactically invalid marketplace manifest -- never checked by either
    # release path before the precondition existed.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_marketplace_raw(repo, "{not valid json\n")
        commit(repo, "chore(marketplace): corrupt the manifest with invalid JSON")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 18c: a syntactically invalid marketplace manifest at head_ref is refused by "
            "guard 1's own precondition",
            code, out, 1, "not valid JSON",
        )

    # A syntactically valid marketplace manifest that simply has no entry
    # for this unit.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_json(marketplace_path(repo), {"name": "sovantica", "plugins": []})
        commit(repo, "chore(marketplace): remove this unit's own entry")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 18d: a marketplace manifest with no resolving entry for this unit is refused",
            code, out, 1, "no entry resolves",
        )

    # A syntactically VALID marketplace manifest whose root is not an
    # object at all (a bare JSON array) -- `marketplace_manifest_findings`
    # must name this specifically ("is a list, not an object"), not merely
    # fall through to the generic "no entry resolves" message
    # `_marketplace_entry`'s own internal dict check would otherwise
    # produce for the same input.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_marketplace_raw(repo, "[]\n")
        commit(repo, "chore(marketplace): corrupt the manifest into a JSON array")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 18e: a marketplace manifest whose root is a JSON array is refused, and named "
            "as such",
            code, out, 1, "is a list, not an object",
        )


def case_19_mcp_hidden_duplicates() -> None:
    """The three ways a duplicate key inside `.mcp.json` used to hide an
    invalid value behind a later, valid-looking one -- reproduced exactly as
    the review named them, each with the INVALID value first. Before
    `object_pairs_hook` existed, plain `json.loads`'s last-name-wins
    semantics meant this guard only ever saw the second (valid) value, so
    each of these passed as if the first, invalid one had never been
    written."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {}}, '
            '"mcpServers": {"engrava": {"command": "uvx", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"]}}}\n',
        )
        commit(repo, "chore(mcp): duplicate the top-level mcpServers key, invalid one first")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 19a: a duplicate top-level `mcpServers` key (an invalid empty server first) "
            "is refused",
            code, out, 1, "duplicate object key 'mcpServers'",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {}, '
            '"engrava": {"command": "uvx", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"]}}}\n',
        )
        commit(repo, "chore(mcp): duplicate the engrava server key, invalid one first")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 19b: a duplicate server key (an invalid empty object first) is refused",
            code, out, 1, "duplicate object key 'engrava'",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"command": "uvx", "args": ["bogus"], '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"]}}}\n',
        )
        commit(repo, "chore(mcp): duplicate the args key, invalid one first")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 19c: a duplicate `args` key within one server (a zero-specifier list first) "
            "is refused",
            code, out, 1, "duplicate object key 'args'",
        )


def case_20_transport_discriminant_values() -> None:
    """The transport discriminant's VALUE, not just its presence.
    `_parse_server_shape` used to validate only that `url` XOR `command`+
    `args` was present -- not that `url`/`command` were actually strings, or
    that `env`'s values were strings, or that a `type` field agreed with the
    transport it sits on. `"url": null` and an object-valued `"command"`
    both reached the installed host before this fix, which rejects both."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(repo, '{"mcpServers": {"engrava": {"url": null}}}\n')
        commit(repo, "chore(mcp): set url to null")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 20a: `url: null` is refused, not accepted as a url-transport server",
            code, out, 1, "url is None, not a non-empty string",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"command": {"foo": "bar"}, '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"]}}}\n',
        )
        commit(repo, "chore(mcp): make command an object")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 20b: an object-valued `command` is refused, not accepted as a launch executable",
            code, out, 1, "command is {'foo': 'bar'}, not a non-empty string",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"command": "", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"]}}}\n',
        )
        commit(repo, "chore(mcp): make command an empty string")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 20c: an empty `command` string is refused",
            code, out, 1, "command is '', not a non-empty string",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"command": "uvx", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"], '
            '"env": {"ENGRAVA_TIMEOUT": 30}}}}\n',
        )
        commit(repo, "chore(mcp): make an env value a number")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 20d: a non-string `env` value is refused",
            code, out, 1, "env.ENGRAVA_TIMEOUT is a int, not a string",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"command": "uvx", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"], "type": "url"}}}\n',
        )
        commit(repo, "chore(mcp): declare an inconsistent transport type")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 20e: a `type` naming a different transport than url/command shape is refused",
            code, out, 1, "disagrees with the transport",
        )

    # `env`/`type` validation applies to the URL transport too, not only
    # stdio -- proved with its OWN negative fixtures rather than assumed
    # from the stdio-branch ones above, since `_validate_env_shape`/
    # `_validate_transport_type_shape` are called separately in each branch
    # of `_parse_server_shape` and a mutation dropping just one call site
    # would otherwise go unnoticed.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"url": "https://mcp.example.invalid/engrava", '
            '"env": {"TOKEN": 1}}}}\n',
        )
        commit(repo, "chore(mcp): make a url-transport server's env value a number")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 20h: a non-string `env` value on a url-transport server is refused",
            code, out, 1, "env.TOKEN is a int, not a string",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"url": "https://mcp.example.invalid/engrava", '
            '"type": "stdio"}}}\n',
        )
        commit(repo, "chore(mcp): declare a url-transport server's type as stdio")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 20i: a url-transport server with `type: stdio` is refused",
            code, out, 1, "disagrees with the transport",
        )

    # `"url": ""` specifically -- `_parse_server_shape`'s own check is
    # `not isinstance(url_value, str) or not url_value`, i.e. TWO
    # conditions, but every existing fixture only ever exercises the first
    # half (`"url": null` in case 20a above, not a string at all). A mutant
    # that drops the `or not url_value` half entirely -- accepting any
    # STRING, empty or not -- still refuses `null` (case 20a) and passes
    # every other case in this file unnoticed, because nothing here ever
    # tries an empty string specifically.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(repo, '{"mcpServers": {"engrava": {"url": ""}}}\n')
        commit(repo, "chore(mcp): make url an empty string")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 20j: an empty `url` string is refused, not accepted as a non-empty string",
            code, out, 1, "url is '', not a non-empty string",
        )

    # Legitimate behaviour intact: a url-only server with a valid env map
    # and a matching `type` still passes.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"url": "https://mcp.example.invalid/engrava", '
            '"env": {"TOKEN": "abc"}, "type": "url"}}}\n',
        )
        commit(repo, "chore(mcp): switch to a fully valid url-only remote transport")
        code, out = run_guard(repo, UNIT)
        expect("case 20f: a valid url-only server with env+type still passes", code, out, 0, "OK")

    # Legitimate behaviour intact: a stdio server with a matching `type`
    # still passes.
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {"command": "uvx", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"], "type": "stdio"}}}\n',
        )
        commit(repo, "chore(mcp): declare the existing stdio transport's type explicitly")
        code, out = run_guard(repo, UNIT)
        expect("case 20g: a valid stdio server with a matching `type` still passes", code, out, 0, "OK")


def case_21_utf8_and_depth() -> None:
    """Invalid UTF-8, UTF-16 input and excess nesting depth must be
    FINDINGS, not tracebacks. Before `strict_json_decode` existed, these
    reached `read_text_at`/`json.loads` as an uncaught `UnicodeDecodeError`
    or `RecursionError` -- a crash, not a refusal -- which contradicts the
    finding-based contract the rest of this parser follows."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_bytes(repo, b"\xff\xfe{}")
        commit(repo, "chore(mcp): corrupt the manifest with invalid UTF-8 bytes")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 21a: invalid UTF-8 bytes are refused as a finding, not an uncaught "
            "UnicodeDecodeError",
            code, out, 1, "not valid UTF-8",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_bytes(repo, '{"mcpServers": {}}'.encode("utf-16"))
        commit(repo, "chore(mcp): write the manifest as UTF-16 instead of UTF-8")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 21b: UTF-16-encoded input is refused as a finding, not an uncaught "
            "UnicodeDecodeError",
            code, out, 1, "not valid UTF-8",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_bytes(repo, ("[" * 10_000 + "]" * 10_000).encode("utf-8"))
        commit(repo, "chore(mcp): nest the manifest 10,000 levels deep")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 21c: a 10,000-level-deep manifest is refused as a finding, not an uncaught "
            "RecursionError",
            code, out, 1, "exceeds the maximum nesting depth",
        )


def case_22_depth_boundary_is_inclusive_of_exactly_100() -> None:
    """`_exceeds_max_json_nesting_depth`'s own contract is `depth >
    max_depth` -- STRICTLY more than 100 is refused, exactly 100 is not.
    Case 21c above proves refusal at 10,000 levels, but that alone cannot
    distinguish this contract from a mutant that refuses AT the ceiling too
    (`depth >= max_depth`): both reject 10,000 identically. Only a document
    nested to EXACTLY 100 levels tells the two apart -- it must be ACCEPTED
    end-to-end, not merely "not flagged for depth" -- and a document nested
    to EXACTLY 101 must still be refused, proving the fix did not also
    loosen the ceiling itself."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        # The root object is nesting level 1; a sibling field nested 99
        # levels deeper reaches EXACTLY 100 -- unchecked by any shape
        # validator here (only `mcpServers` is read), so it exists purely to
        # push the document's OVERALL bracket depth to 100 without
        # otherwise affecting the fully-valid `mcpServers` block beside it.
        probe = "[" * 99 + "]" * 99
        manifest_text = (
            '{"_depth_probe": ' + probe + ', "mcpServers": {"engrava": '
            '{"command": "uvx", "args": ["--from", "engrava-mcp>=0.6,<0.7", '
            '"engrava-mcp"], "env": {"ENGRAVA_DB_PATH": "x"}}}}'
        )
        write_mcp_raw(repo, manifest_text)
        commit(repo, "chore(mcp): nest an unrelated field exactly 100 levels deep")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 22a: a manifest nested to EXACTLY 100 levels is accepted, not refused for depth",
            code, out, 0, "OK",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_bytes(repo, ("[" * 101 + "]" * 101).encode("utf-8"))
        commit(repo, "chore(mcp): nest the manifest exactly 101 levels deep")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 22b: a manifest nested to EXACTLY 101 levels is refused for exceeding the "
            "depth ceiling",
            code, out, 1, "exceeds the maximum nesting depth",
        )


def case_23_package_prefix_not_miscounted() -> None:
    """The package match in `mcp_dependency_shape_findings` is EXACT
    equality (`match.group(1) == package`), not a prefix test. `other-mcp`
    (case 12d above) shares no prefix with `engrava-mcp` at all, so it
    cannot distinguish exact-match from a PREFIX-match mutant
    (`match.group(1).startswith(package)`) that would ALSO exclude it for
    an unrelated reason. `engrava-mcp-tools` does share `engrava-mcp` as a
    literal prefix -- and, because `-` is itself a package-charset
    character, `_DEPENDENCY_ARG_PATTERN` matches the WHOLE
    `engrava-mcp-tools` token as one candidate package name, not split at
    the hyphen. A prefix-match mutant would misclassify this as a SECOND
    `engrava-mcp` candidate and wrongly refuse this fixture for
    multiplicity; the real, exact-match implementation must ignore it and
    accept."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        scaffold(repo, {UNIT: NAME}, {UNIT: "0.1.0"})
        write_mcp_args(
            repo,
            ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp-tools>=1.0,<2.0", "engrava-mcp"],
        )
        commit(repo, "chore(mcp): declare an unrelated engrava-mcp-tools argument beside the specifier")
        code, out = run_guard(repo, UNIT)
        expect(
            "case 23: an unrelated engrava-mcp-tools argument sharing engrava-mcp's own prefix "
            "is ignored, not miscounted as a second candidate",
            code, out, 0, "OK",
        )


def main() -> int:
    case_1_marked_commit_ordering_and_magnitude()
    case_2_ordering_refuses_equal_and_lower()
    case_3_first_release_literal()
    case_3b_tag_pairing()
    case_a_rename_refused()
    case_b_unpaired_newer_name_tag_refused()
    case_4_fix_and_perf_both_patch()
    case_5_feat_requires_minor()
    case_6_oversized_bump_refused()
    case_6b_multistep_jump_refused()
    case_7_no_release_types()
    case_8_above_1_0_0()
    case_9_real_semver_comparison()
    case_11_unit_attribution()
    case_12_mcp_dependency_shape_precondition()
    case_13_bundle_wide_cardinality()
    case_14_manifest_structural_findings()
    case_15_transport_tagged_union()
    case_16_json_constants_rejected()
    case_17_plugin_json_strict_decode()
    case_18_marketplace_manifest_strict_decode_and_precondition()
    case_19_mcp_hidden_duplicates()
    case_20_transport_discriminant_values()
    case_21_utf8_and_depth()
    case_22_depth_boundary_is_inclusive_of_exactly_100()
    case_23_package_prefix_not_miscounted()

    if FAILURES:
        print(f"✗ release-version guard: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ release-version guard: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
