#!/usr/bin/env python3
"""Prove Guard 2 (`scripts/check_bump_state.py`) refuses every unmarked
breaking state it claims to detect, and accepts the compatible ones.

Same method as `test_release_version_guard.py`: every case builds a
disposable git repository under a temporary directory and invokes the real
script against it via subprocess. See that file's docstring for why.

Run via `make gate` or directly:
`python3 scripts/tests/test_bump_state_guard.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
GUARD = REPO_ROOT / "scripts" / "check_bump_state.py"

FAILURES = 0

UNIT = "plugins/engrava"
NAME = "engrava"

DEFAULT_MCP = {
    "mcpServers": {
        "engrava": {
            "command": "uvx",
            "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
            "env": {"ENGRAVA_DB_PATH": "${HOME}/.engrava-memory.db"},
        }
    }
}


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


def init_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    sh(repo, "git", "init", "-q")
    sh(repo, "git", "config", "user.email", "guard-test@example.invalid")
    sh(repo, "git", "config", "user.name", "Guard Test")
    sh(repo, "git", "config", "commit.gpgsign", "false")
    sh(repo, "git", "config", "tag.gpgsign", "false")
    return repo


def base_repo(root: Path) -> tuple[Path, str]:
    """A one-unit repo, tagged 0.1.0 with a paired tag, with a memory skill."""
    repo = init_repo(root)
    write_json(
        repo / ".claude-plugin" / "marketplace.json",
        {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
    )
    write_json(repo / UNIT / ".claude-plugin" / "plugin.json", {"name": NAME, "version": "0.1.0"})
    write_json(repo / UNIT / ".mcp.json", json.loads(json.dumps(DEFAULT_MCP)))
    (repo / UNIT / "skills" / "memory").mkdir(parents=True)
    (repo / UNIT / "skills" / "memory" / "SKILL.md").write_text("---\nname: memory\n---\ncontent\n")
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-q", "-m", "chore: scaffold")
    base = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
    sh(repo, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
    return repo, base


def commit(repo: Path, header: str, body: str | None = None) -> str:
    sh(repo, "git", "add", "-A")
    args = ["git", "commit", "-q", "-m", header]
    if body:
        args += ["-m", body]
    sh(repo, *args)
    return sh(repo, "git", "rev-parse", "HEAD").stdout.strip()


def run_guard(repo: Path, head: str = "HEAD") -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, str(GUARD), "verify", UNIT, "--repo-root", str(repo), "--head-ref", head],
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


def mcp_path(repo: Path) -> Path:
    return repo / UNIT / ".mcp.json"


def marketplace_path(repo: Path) -> Path:
    return repo / ".claude-plugin" / "marketplace.json"


def plugin_json_path(repo: Path) -> Path:
    return repo / UNIT / ".claude-plugin" / "plugin.json"


def case_arm1_store_location() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["env"]["ENGRAVA_DB_PATH"] = "${HOME}/.engrava/new-location.db"
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): move the default database location")
        code, out = run_guard(repo)
        expect("arm 1: an unmarked changed store location is refused", code, out, 1, "arm 1")


def case_arm2_narrowed_range() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.65,<0.7", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): narrow the dependency range")
        code, out = run_guard(repo)
        expect("arm 2: an unmarked narrowed engrava-mcp range is refused", code, out, 1, "arm 2")


def case_arm3_marketplace_name() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        manifest = read_json(marketplace_path(repo))
        manifest["name"] = "sovantica-renamed"
        write_json(marketplace_path(repo), manifest)
        commit(repo, "fix(marketplace): rename the marketplace")
        code, out = run_guard(repo)
        expect("arm 3: an unmarked changed marketplace name is refused", code, out, 1, "arm 3")


def case_arm4_entry_name() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        manifest = read_json(marketplace_path(repo))
        manifest["plugins"][0]["name"] = "engrava-renamed"
        write_json(marketplace_path(repo), manifest)
        commit(repo, "fix(marketplace): rename this unit's entry")
        code, out = run_guard(repo)
        expect("arm 4: an unmarked changed marketplace entry name is refused", code, out, 1, "arm 4")


def case_arm5_plugin_name() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        manifest = read_json(plugin_json_path(repo))
        manifest["name"] = "engrava-renamed"
        write_json(plugin_json_path(repo), manifest)
        commit(repo, "fix(plugin): rename the plugin")
        code, out = run_guard(repo)
        expect("arm 5: an unmarked changed plugin.json name is refused", code, out, 1, "arm 5")


def case_arm6_server_key() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"] = {"engrava-memory": mcp["mcpServers"]["engrava"]}
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): rename the server key")
        code, out = run_guard(repo)
        expect("arm 6: an unmarked renamed server key is refused", code, out, 1, "arm 6")

    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        write_json(mcp_path(repo), {"mcpServers": {}})
        commit(repo, "fix(mcp): remove the server entry")
        code, out = run_guard(repo)
        expect("arm 6: an unmarked removed server key (no replacement) is refused", code, out, 1, "arm 6")


def case_arm7_not_applicable() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        (repo / "README.md").write_text("unrelated\n")
        commit(repo, "docs: unrelated change")
        code, out = run_guard(repo)
        expect(
            "arm 7: recorded as NOT APPLICABLE (no minimum-host-version field exists to plant against)",
            code,
            out,
            0,
            "arm 7 (raised declared minimum host version): NOT APPLICABLE",
        )


def case_arm8_removed_component() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        sh(repo, "git", "rm", "-rq", f"{UNIT}/skills/memory")
        commit(repo, "fix(skill): remove the memory skill")
        code, out = run_guard(repo)
        expect("arm 8: an unmarked removed component is refused", code, out, 1, "arm 8")


def case_arm8_removed_definition_file_directory_survives() -> None:
    """A skill is its SKILL.md, not its directory. Deleting SKILL.md while
    another file (e.g. a stray reference asset) stays behind in the same
    directory must still count as the skill's removal -- a check based on
    directory presence alone would see "memory" still listed and miss it."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        (repo / UNIT / "skills" / "memory" / "reference.txt").write_text("kept\n")
        commit(repo, "chore(skill): add a reference file to the memory skill")
        sh(repo, "git", "rm", "-q", f"{UNIT}/skills/memory/SKILL.md")
        commit(repo, "fix(skill): delete the memory skill's definition file")
        code, out = run_guard(repo)
        expect(
            "arm 8: deleting SKILL.md while another file remains in its directory is still refused",
            code, out, 1, "arm 8",
        )


def case_arm9_renamed_component() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        sh(repo, "git", "mv", f"{UNIT}/skills/memory", f"{UNIT}/skills/remembering")
        commit(repo, "fix(skill): rename the memory skill")
        code, out = run_guard(repo)
        expect("arm 9: an unmarked renamed component is refused (distinct from arm 8)", code, out, 1, "arm 9")


def case_arm10_server_command() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["command"] = "npx"
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): change the launch command")
        code, out = run_guard(repo)
        expect("arm 10: an unmarked changed server command is refused", code, out, 1, "arm 10")


def case_arm11_server_arguments() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"].append("--verbose")
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): add a launch argument")
        code, out = run_guard(repo)
        expect("arm 11: an unmarked changed server argument (excluding the dependency specifier) is refused", code, out, 1, "arm 11")


def case_arm11_excludes_only_the_dependency_specifier() -> None:
    """Arm 11 excludes ONLY the dependency-specifier argument (arm 2's own
    concern) from the arguments it compares -- not any argument that merely
    shares the package's name. Changing the BARE executable-name argument
    (which happens to be literally "engrava-mcp" in the default fixture,
    with no version operator) must still be caught by arm 11: a guard whose
    exclusion is broad enough to also drop this argument (e.g. matching on
    the package name as a prefix rather than requiring the version-operator
    suffix arm 2 itself requires) would let a changed launch executable
    through undetected."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        args = mcp["mcpServers"]["engrava"]["args"]
        assert args[-1] == "engrava-mcp"  # the bare executable argument, no version operator
        args[-1] = "engrava-mcp-server"
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): change the launch executable name")
        code, out = run_guard(repo)
        expect(
            "arm 11: a changed bare executable argument (distinct from the dependency specifier) is refused",
            code, out, 1, "arm 11",
        )


def case_arm12_server_transport() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"] = {
            "url": "https://mcp.example.invalid/engrava",
            "env": mcp["mcpServers"]["engrava"]["env"],
        }
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): switch to a remote transport")
        code, out = run_guard(repo)
        expect("arm 12: an unmarked changed server transport is refused", code, out, 1, "arm 12")


def case_widened_range_and_added_component_pass() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.5,<0.8", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "feat(mcp): widen the supported engrava-mcp range")
        code, out = run_guard(repo)
        expect("case 13: a widened engrava-mcp range with no marker passes", code, out, 0, "OK")

    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        (repo / UNIT / "skills" / "recall").mkdir(parents=True)
        (repo / UNIT / "skills" / "recall" / "SKILL.md").write_text("---\nname: recall\n---\ncontent\n")
        commit(repo, "feat(skill): add a recall skill")
        code, out = run_guard(repo)
        expect("case 13: an added component with no marker passes", code, out, 0, "OK")


def case_range_set_relation() -> None:
    # Reordered clauses (upper bound first): narrowing 2 requires the lower
    # bound first, then the upper bound -- a rewrite with the clauses
    # swapped is not the canonical shape and must be refused, not treated
    # as an equivalent rewrite.
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp<0.7,>=0.6", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "chore(mcp): reorder the range clauses")
        code, out = run_guard(repo)
        expect(
            "case 14: a specifier with the clauses reordered is refused as non-canonical",
            code, out, 1, "arm 2",
        )

    # Proper subset (narrower): refused.
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.62,<0.65", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): narrow the range to a proper subset")
        code, out = run_guard(repo)
        expect("case 14: a proper subset range is refused", code, out, 1, "arm 2")

    # Proper superset (wider both ends): passes.
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.4,<0.9", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "feat(mcp): widen the range on both ends")
        code, out = run_guard(repo)
        expect("case 14: a proper superset range passes", code, out, 0, "OK")


def case_missing_bound_is_noncanonical_refused() -> None:
    """Narrowing 2 requires BOTH bounds always, in the fixed order
    `>=X.Y,<Z.W` -- an upper-only specifier (no lower bound) is not that
    shape at all, and must be refused as non-canonical rather than read
    with open-ended / infinity semantics on the missing side."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp<0.7", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "chore(mcp): declare an upper-only range")
        code, out = run_guard(repo)
        expect(
            "arm 2: an upper-only specifier (missing the lower bound) is refused as non-canonical",
            code, out, 1, "arm 2",
        )


def case_three_component_version_with_zero_patch_is_unchanged() -> None:
    """Narrowing 2's canonical shape allows an OPTIONAL patch component on
    either bound, defaulting to 0 where omitted -- so a rewrite from
    `>=0.6,<0.7` to `>=0.6.0,<0.7.0` names the identical range and must
    pass, not be refused as a different, non-canonical shape."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6.0,<0.7.0", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "chore(mcp): rewrite the range with explicit (unchanged) patch components")
        code, out = run_guard(repo)
        expect(
            "arm 2: an explicit-patch rewrite of an unchanged range passes",
            code, out, 0, "OK",
        )


def case_patch_precise_floor_is_canonical_but_still_a_narrowing() -> None:
    """The legitimate release this narrowing used to BLOCK OUTRIGHT: a
    patch-precise floor such as `>=0.6.1,<0.7` used to fail
    `VersionRange.parse` as non-canonical no matter what it was compared
    against -- the shape itself was inexpressible. Now it parses, and is
    evaluated on ordinary narrow/widen terms like any other canonical
    range: raising the floor past the baseline's `0.6` admits strictly
    fewer versions on the low end, so it is correctly flagged as a
    narrowing (not as "non-canonical") when unmarked -- proving the value
    was UNDERSTOOD, not merely rejected -- and accepted once a breaking
    marker is present, exactly like any other narrowing guard 1 governs."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6.1,<0.7", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): require at least the patch release with the fix")
        code, out = run_guard(repo)
        expect(
            "arm 2: a patch-precise floor parses and is flagged as a NARROWING (not a shape refusal) when unmarked",
            code, out, 1, "narrowed engrava-mcp range",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6.1,<0.7", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(
            repo,
            "fix(mcp)!: require at least the patch release with the fix",
            "BREAKING CHANGE: installs below 0.6.1 are no longer supported.",
        )
        code, out = run_guard(repo)
        expect(
            "arm 2: the same patch-precise floor passes once marked breaking -- it is expressible, not permanently blocked",
            code, out, 0, "OK",
        )


def case_patch_component_on_upper_bound_only_is_canonical() -> None:
    """Mirror of the previous case: the patch component appears on the
    UPPER bound only (`>=0.6,<0.7.0`), the lower bound has none. Both
    bounds' patch component is independently optional."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6,<0.7.0", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "chore(mcp): spell the ceiling with an explicit patch component")
        code, out = run_guard(repo)
        expect(
            "arm 2: a patch component on the upper bound only (>=0.6,<0.7.0) is canonical and passes",
            code, out, 0, "OK",
        )


def case_duplicated_clause_is_noncanonical_refused() -> None:
    """Narrowing 2 requires EXACTLY one lower bound then one upper bound --
    a THIRD clause repeating one of them is not the canonical shape, even
    though the first two clauses alone would be, and must be refused."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6,<0.7,<0.8", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "chore(mcp): duplicate the upper-bound clause")
        code, out = run_guard(repo)
        expect(
            "arm 2: a duplicated upper-bound clause is refused as non-canonical",
            code, out, 1, "arm 2",
        )


def case_reordered_and_patch_combined_is_noncanonical_refused() -> None:
    """The reordering refusal (case_range_set_relation) still holds once a
    patch component is in the mix -- widening the shape to allow an
    optional patch must not accidentally relax the fixed clause order."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp<0.7,>=0.6.1", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "chore(mcp): reorder the clauses with a patch-precise floor")
        code, out = run_guard(repo)
        expect(
            "arm 2: reordered clauses are refused as non-canonical even with a patch component present",
            code, out, 1, "arm 2",
        )


def case_unrecognised_operator_is_malformed_not_absent() -> None:
    """`_DEPENDENCY_ARG_PATTERN` used to require one of a fixed set of
    recognised operators (`>=`, `<=`, `>`, `<`, `==`) immediately after the
    package name to even recognise an arg as THE dependency specifier at
    all -- so an unrecognised leading operator such as `~=` was classified
    as "no specifier present" (dependency_arg_count saw 0 on that side)
    rather than as a malformed one. Planted where head's specifier uses
    `~=` for BOTH clauses (so the whole value is unrecognisable as the
    canonical shape, not merely one clause of an otherwise-valid pair), on
    a FIRST RELEASE (no baseline tag at all): this isolates RECOGNITION
    from any count comparison. Narrowing 2's multiplicity rule ALSO refuses
    zero recognised specifiers, so a reverted allowlist (which would see
    zero here, the value being unrecognisable) still exits 1 -- checking
    only the exit code, or the generic "arm 2"/"malformed dependency
    specifier" wrapper text every finding shares, does not distinguish that
    from this being caught for the right reason. Asserting the SHAPE
    diagnostic's own text is what does: it only appears when something WAS
    recognised as the specifier and then failed to parse, never when the
    count itself was the problem."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        write_json(
            marketplace_path(repo),
            {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
        )
        write_json(plugin_json_path(repo), {"name": NAME, "version": "0.1.0"})
        mcp = json.loads(json.dumps(DEFAULT_MCP))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp~=0.6,~=0.7", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "chore: scaffold with a compatible-release operator")
        code, out = run_guard(repo)
        expect(
            "arm 2: an unrecognised leading operator (~=) on BOTH clauses is caught by the SHAPE "
            "diagnostic specifically, not merely a count-of-zero one",
            code, out, 1, "is not the required '>=X.Y[.Z],<Z.W[.V]' shape",
        )


def case_narrowed_upper_bound_only_refused() -> None:
    """Mirror of arm 2's lower-bound narrowing case (`case_arm2_narrowed_range`),
    against narrowing 2's fixed two-bound shape: only the UPPER bound
    narrows (>=0.6,<0.9 -> >=0.6,<0.7); the lower bound is UNCHANGED.
    Baseline is retagged to the wider upper bound first so this exercises
    upper-bound narrowing in isolation. Guard 2's dependency-range
    comparison used to be tested for adding a lower bound to an open
    upper-only range, but under narrowing 2 both bounds are always
    present, so the equivalent regression is narrowing the upper side
    alone -- an implementation that dropped or never wired up the
    upper-bound half of `range_is_subset` would let exactly this through."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6,<0.9", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "chore(mcp): declare a wider upper bound")
        base = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(repo, "git", "tag", "-af", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)

        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): narrow the upper bound only")
        code, out = run_guard(repo)
        expect(
            "arm 2: narrowing only the upper bound (lower bound unchanged) is refused",
            code, out, 1, "arm 2",
        )


def case_dependency_specifier_removed_is_refused() -> None:
    """Arm 2 (comparing the specifier's VALUE) used to run only when both
    the old and new args carried one, and arm 11 (server arguments) always
    excludes the specifier argument from what it compares. Removing the
    specifier entirely used to disappear between the two: arm 2 saw nothing
    to compare (new side has none), and arm 11's exclusion stripped it from
    the old side too, so the stripped lists matched. Presence/count is now
    checked explicitly and first (see `dependency_arg_count`), so this must
    be refused."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): drop the version constraint on engrava-mcp")
        code, out = run_guard(repo)
        expect(
            "arm 2: removing the dependency specifier entirely is refused, not invisible to "
            "both arm 2 and arm 11",
            code, out, 1, "arm 2",
        )


def case_unparseable_range_fails_closed() -> None:
    """A specifier not in the required `>=X.Y,<Z.W` shape (narrowing 2) must
    REFUSE, not silently pass as if the change were absent. Planted as a
    second clause using a compatible-release operator ("~=") the guard's
    grammar does not recognise -- the first clause is left valid (">=0.6")
    so the argument is still recognised as THE dependency specifier at all
    (arm 2's own regex requires a recognised operator immediately after the
    package name), and the failure comes from `VersionRange.parse` itself
    refusing the shape it cannot fully match, not from the specifier going
    unrecognised."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6,~=0.7", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): add a compatible-release clause to the range")
        code, out = run_guard(repo)
        expect(
            "arm 2: a specifier this guard cannot parse as the canonical shape fails closed "
            "(refused), not silently accepted",
            code, out, 1, "arm 2",
        )


def case_incomparable_range_refuses() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        # Old: [0.6, 0.7). New: [0.65, 0.75) -- adds 0.7.x-0.74.x, drops 0.6.x-0.649.x.
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.65,<0.75", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "fix(mcp): shift the supported range")
        code, out = run_guard(repo)
        expect(
            "case 15: an incomparable range (adds some versions, removes others) is refused",
            code,
            out,
            1,
            "arm 2",
        )


def case_no_baseline() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        write_json(
            marketplace_path(repo),
            {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
        )
        write_json(plugin_json_path(repo), {"name": NAME, "version": "0.1.0"})
        write_json(mcp_path(repo), json.loads(json.dumps(DEFAULT_MCP)))
        commit(repo, "chore: scaffold")
        code, out = run_guard(repo)
        expect("case 16: with no release tag, guard 2 passes with an explicit no-baseline message", code, out, 0, "no baseline")


def case_after_a_tag_exists_ordinary_change_passes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        (repo / "README.md").write_text("an ordinary doc change\n")
        commit(repo, "docs: clarify the README")
        code, out = run_guard(repo)
        expect("case 16: after a tag exists, an ordinary unrelated change still passes", code, out, 0, "OK")


def case_trailing_whitespace_is_noncanonical_refused() -> None:
    """`VersionRange.parse` used to `.strip()` its input before matching,
    so a specifier padded with trailing whitespace passed a check
    advertised as exact. The check is now matched against the text as
    given -- this plants trailing whitespace on an otherwise-canonical
    specifier and must see it refused."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6,<0.9 ", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "chore(mcp): widen the range with a trailing space")
        code, out = run_guard(repo)
        expect(
            "arm 2: a specifier with trailing whitespace is refused, not silently stripped",
            code, out, 1, "arm 2",
        )


def case_precondition_fires_on_a_marked_commit() -> None:
    """PROOF 1 of 5 (see the root-cause fix): a malformed dependency
    specifier at head_ref must be refused even when the range also carries
    a breaking marker. Guard 2 used to exempt the WHOLE range the moment
    any_breaking_marker(surface) was true, short-circuiting before arm 2 --
    or any arm -- ever ran. The canonical-shape check is now a precondition
    checked before that exemption, so this must refuse."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        mcp = read_json(mcp_path(repo))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6,~=0.7", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(
            repo,
            "feat(mcp)!: rework the server wiring",
            "BREAKING CHANGE: unrelated to the dependency specifier above.",
        )
        code, out = run_guard(repo)
        expect(
            "PROOF 1/5: a malformed specifier is refused even on a commit carrying a breaking marker",
            code, out, 1, "arm 2",
        )


def case_precondition_fires_on_a_first_release() -> None:
    """PROOF 2 of 5: a malformed dependency specifier must be refused even
    when the unit has no release tag yet. Guard 2 used to return OK with an
    explicit "no baseline" message before any arm -- including arm 2 -- ever
    ran. The canonical-shape check is now a precondition checked before that
    exemption too."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        write_json(
            marketplace_path(repo),
            {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
        )
        write_json(plugin_json_path(repo), {"name": NAME, "version": "0.1.0"})
        mcp = json.loads(json.dumps(DEFAULT_MCP))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6,~=0.7", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        commit(repo, "chore: scaffold with a malformed dependency specifier")
        code, out = run_guard(repo)
        expect(
            "PROOF 2/5: a malformed specifier is refused even with no baseline tag (first release)",
            code, out, 1, "arm 2",
        )


def case_precondition_fires_when_unchanged_on_both_sides() -> None:
    """PROOF 3 of 5: a malformed dependency specifier that is IDENTICAL
    between the baseline and head_ref must still be refused. Arm 2's own
    comparison only ever parsed the value when `old_range_text !=
    new_range_text`, so an unmarked commit that changes something else
    entirely (leaving the malformed specifier untouched on both sides)
    used to sail through with the specifier never examined at all. The
    canonical-shape check reads head_ref alone -- it does not care whether
    base_ref's value differs."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        write_json(
            marketplace_path(repo),
            {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
        )
        write_json(plugin_json_path(repo), {"name": NAME, "version": "0.1.0"})
        mcp = json.loads(json.dumps(DEFAULT_MCP))
        mcp["mcpServers"]["engrava"]["args"] = ["--from", "engrava-mcp>=0.6,~=0.7", "engrava-mcp"]
        write_json(mcp_path(repo), mcp)
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "chore: scaffold with a malformed dependency specifier")
        base = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(repo, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)

        (repo / "README.md").write_text("an unrelated follow-up; the malformed specifier is untouched\n")
        commit(repo, "docs: unrelated follow-up")
        code, out = run_guard(repo)
        expect(
            "PROOF 3/5: a malformed specifier unchanged since the baseline is still refused",
            code, out, 1, "arm 2",
        )


def case_two_specifiers_on_a_first_release_refused() -> None:
    """Multiplicity (narrowing 2) must be refused unconditionally, not only
    when guard 2's OWN diff logic (`elif old_count > 1: fail closed`) runs
    -- and that diff logic never runs at all on a first release, since
    `verify` returns "OK -- no baseline" before ever comparing old/new
    counts. Two canonical (individually well-formed) engrava-mcp specifiers
    in one server, with no release tag yet, must still be refused by the
    precondition itself."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        write_json(
            marketplace_path(repo),
            {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
        )
        write_json(plugin_json_path(repo), {"name": NAME, "version": "0.1.0"})
        mcp = json.loads(json.dumps(DEFAULT_MCP))
        mcp["mcpServers"]["engrava"]["args"] = [
            "--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp>=0.6,<0.8", "engrava-mcp",
        ]
        write_json(mcp_path(repo), mcp)
        commit(repo, "chore: scaffold with the specifier declared twice")
        code, out = run_guard(repo)
        expect(
            "two canonical engrava-mcp specifiers in one server are refused even with no baseline tag",
            code, out, 1, "exactly one is required",
        )


def write_marketplace_raw(repo: Path, raw_text: str) -> None:
    path = marketplace_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw_text)


def write_plugin_json_raw(repo: Path, raw_text: str) -> None:
    path = plugin_json_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw_text)


def write_mcp_raw(repo: Path, raw_text: str) -> None:
    path = mcp_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw_text)


def case_marketplace_precondition_duplicate_and_nan() -> None:
    """Guard 2 is not reachable from `.githooks/pre-push` or
    `audit_release_tag.py` (neither calls it) -- it needs its OWN copy of
    the marketplace-manifest precondition, not an inherited one. Proved
    here directly against a baselined repo (`base_repo`), so this exercises
    the precondition, not merely the first-release short-circuit."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        write_marketplace_raw(
            repo,
            '{"name": "sovantica", "plugins": [], '
            '"plugins": [{"name": "engrava", "source": "./plugins/engrava", "description": "d"}]}\n',
        )
        commit(repo, "chore(marketplace): duplicate the plugins array, invalid one first")
        code, out = run_guard(repo)
        expect(
            "guard 2: the marketplace manifest's duplicate 'plugins' key (invalid one first) is "
            "refused",
            code, out, 1, "duplicate object key 'plugins'",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        write_marketplace_raw(
            repo,
            '{"name": "sovantica", '
            '"plugins": [{"name": "engrava", "source": "./plugins/engrava", "description": "d"}], '
            '"extra": NaN}\n',
        )
        commit(repo, "chore(marketplace): plant a NaN constant in an unchecked field")
        code, out = run_guard(repo)
        expect(
            "guard 2: the marketplace manifest carrying the non-standard `NaN` constant is "
            "refused",
            code, out, 1, "non-standard constant",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        write_json(marketplace_path(repo), {"name": "sovantica", "plugins": []})
        commit(repo, "chore(marketplace): remove this unit's own entry")
        code, out = run_guard(repo)
        expect(
            "guard 2: a marketplace manifest with no resolving entry for this unit is refused",
            code, out, 1, "no entry resolves",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        write_marketplace_raw(repo, "[]\n")
        commit(repo, "chore(marketplace): corrupt the manifest into a JSON array")
        code, out = run_guard(repo)
        expect(
            "guard 2: a marketplace manifest whose root is a JSON array is refused, and named "
            "as such",
            code, out, 1, "is a list, not an object",
        )


def case_marketplace_precondition_fires_on_a_first_release() -> None:
    """The marketplace precondition must fire even with no release tag yet
    -- guard 2's own no-baseline branch used to return OK before EVER
    reading the marketplace manifest (or anything else)."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        write_marketplace_raw(repo, "{not valid json\n")
        write_json(plugin_json_path(repo), {"name": NAME, "version": "0.1.0"})
        write_json(mcp_path(repo), json.loads(json.dumps(DEFAULT_MCP)))
        commit(repo, "chore: scaffold with an invalid marketplace manifest")
        code, out = run_guard(repo)
        expect(
            "guard 2: an invalid marketplace manifest is refused even with no baseline tag "
            "(first release)",
            code, out, 1, "not valid JSON",
        )


def case_plugin_json_duplicate_and_nan_refused() -> None:
    """`plugin.json` now reads through the same strict decoder as
    everything else (`read_json_at` -> `strict_json_decode`). A decode
    failure folds to `None` there, which this guard's own arm 5 (changed
    plugin name) then reports as a name change to `None` -- an indirect
    route to the same refusal, proved here directly."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        write_plugin_json_raw(
            repo, '{"name": "engrava", "version": "9.9.9", "version": "0.2.0"}\n'
        )
        commit(repo, "chore(plugin): duplicate the version field, invalid one first")
        code, out = run_guard(repo)
        expect(
            "guard 2: plugin.json's duplicate 'version' key (invalid one first) is refused",
            code, out, 1, "arm 5",
        )

    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        write_plugin_json_raw(repo, '{"name": "engrava", "version": "0.2.0", "note": NaN}\n')
        commit(repo, "chore(plugin): plant a NaN constant in an unchecked field")
        code, out = run_guard(repo)
        expect(
            "guard 2: plugin.json carrying the non-standard `NaN` constant is refused",
            code, out, 1, "arm 5",
        )


def case_mcp_hidden_duplicate_reaches_guard2() -> None:
    """One representative hidden-duplicate case (see
    `test_release_version_guard.py`'s fuller sweep), proved here again
    specifically because guard 2 is not reachable from the hook or the
    audit -- it must refuse this on its own, via the same
    `mcp_dependency_shape_findings` precondition guard 1 already proves
    this against."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        write_mcp_raw(
            repo,
            '{"mcpServers": {"engrava": {}}, '
            '"mcpServers": {"engrava": {"command": "uvx", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"]}}}\n',
        )
        commit(repo, "chore(mcp): duplicate the top-level mcpServers key, invalid one first")
        code, out = run_guard(repo)
        expect(
            "guard 2: a duplicate top-level `mcpServers` key (an invalid empty server first) is "
            "refused",
            code, out, 1, "duplicate object key 'mcpServers'",
        )


def case_transport_discriminant_value_reaches_guard2() -> None:
    """One representative transport-discriminant-value case (see
    `test_release_version_guard.py`'s fuller sweep), proved here again for
    the same reason as `case_mcp_hidden_duplicate_reaches_guard2`."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        write_mcp_raw(repo, '{"mcpServers": {"engrava": {"url": null}}}\n')
        commit(repo, "chore(mcp): set url to null")
        code, out = run_guard(repo)
        expect(
            "guard 2: `url: null` is refused, not accepted as a url-transport server",
            code, out, 1, "url is None, not a non-empty string",
        )


def case_breaking_marker_exempts_the_whole_range() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, _ = base_repo(Path(tmp))
        manifest = read_json(plugin_json_path(repo))
        manifest["name"] = "engrava-renamed"
        write_json(plugin_json_path(repo), manifest)
        commit(
            repo,
            "feat(plugin)!: rename the plugin",
            "BREAKING CHANGE: install coordinates change; users must reinstall under the new name.",
        )
        code, out = run_guard(repo)
        expect(
            "a breaking marker anywhere in the range exempts guard 2 (guard 1 governs the bump size)",
            code,
            out,
            0,
            "OK",
        )


def case_rename_check_that_cannot_run() -> None:
    """The component rename check never reads a git failure as "no renames":
    called on a ref git cannot read it raises, and when its own diff fails in
    the guard, the guard refuses instead of passing."""
    import os
    import shutil
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import check_bump_state as cbs
    from plugin_release_lib import GitError

    with tempfile.TemporaryDirectory() as tmp:
        repo, base = base_repo(Path(tmp))
        try:
            got, raised = cbs._component_renames(repo, "refs/heads/nope", "HEAD", UNIT), ""
        except GitError as exc:
            got, raised = None, str(exc)
        ok = "could not compare" in raised
        print(("✓ " if ok else "✗ ") + "the rename check on a ref git cannot read raises, never returns an empty set")
        if not ok:
            global FAILURES
            FAILURES += 1
            print(f"    returned {got!r}")

        # a pure rename, with the rename diff itself failing: refused, never passed
        sh(repo, "git", "mv", f"{UNIT}/skills/memory", f"{UNIT}/skills/remembering")
        (repo / UNIT / "skills" / "memory").mkdir()
        (repo / UNIT / "skills" / "memory" / "SKILL.md").write_text("---\nname: memory\n---\ncontent\n")
        commit(repo, "fix(skill): copy the memory skill under a second name")
        stub = Path(tmp) / "bin"
        stub.mkdir()
        real_git = shutil.which("git")
        (stub / "git").write_text(
            f'#!/bin/sh\nfor a in "$@"; do [ "$a" = "-M100%" ] && {{ echo "fatal: simulated failure" >&2; exit 128; }}; done\nexec {real_git} "$@"\n'
        )
        (stub / "git").chmod(0o755)
        result = subprocess.run(
            [sys.executable, str(GUARD), "verify", UNIT, "--repo-root", str(repo), "--head-ref", "HEAD"],
            capture_output=True, text=True, env={**os.environ, "PATH": f"{stub}:{os.environ['PATH']}"},
        )
        out = result.stdout + result.stderr
        expect("the guard whose rename diff fails refuses with a message, and does not pass", result.returncode, out, 1, "component rename check could not compare")


def main() -> int:
    case_arm1_store_location()
    case_arm2_narrowed_range()
    case_arm3_marketplace_name()
    case_arm4_entry_name()
    case_arm5_plugin_name()
    case_arm6_server_key()
    case_arm7_not_applicable()
    case_arm8_removed_component()
    case_arm8_removed_definition_file_directory_survives()
    case_arm9_renamed_component()
    case_rename_check_that_cannot_run()
    case_arm10_server_command()
    case_arm11_server_arguments()
    case_arm11_excludes_only_the_dependency_specifier()
    case_arm12_server_transport()
    case_widened_range_and_added_component_pass()
    case_range_set_relation()
    case_missing_bound_is_noncanonical_refused()
    case_three_component_version_with_zero_patch_is_unchanged()
    case_patch_precise_floor_is_canonical_but_still_a_narrowing()
    case_patch_component_on_upper_bound_only_is_canonical()
    case_duplicated_clause_is_noncanonical_refused()
    case_reordered_and_patch_combined_is_noncanonical_refused()
    case_unrecognised_operator_is_malformed_not_absent()
    case_narrowed_upper_bound_only_refused()
    case_dependency_specifier_removed_is_refused()
    case_unparseable_range_fails_closed()
    case_incomparable_range_refuses()
    case_trailing_whitespace_is_noncanonical_refused()
    case_precondition_fires_on_a_marked_commit()
    case_precondition_fires_on_a_first_release()
    case_precondition_fires_when_unchanged_on_both_sides()
    case_two_specifiers_on_a_first_release_refused()
    case_no_baseline()
    case_after_a_tag_exists_ordinary_change_passes()
    case_breaking_marker_exempts_the_whole_range()
    case_marketplace_precondition_duplicate_and_nan()
    case_marketplace_precondition_fires_on_a_first_release()
    case_plugin_json_duplicate_and_nan_refused()
    case_mcp_hidden_duplicate_reaches_guard2()
    case_transport_discriminant_value_reaches_guard2()

    if FAILURES:
        print(f"✗ bump-state guard: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ bump-state guard: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
