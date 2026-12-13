#!/usr/bin/env python3
"""Guard 2 — a change matching one of twelve mechanically-detectable, breaking
shapes must carry a breaking marker somewhere in the range, or it is refused.

Guard 1 (`check_release_version.py`) catches an under-sized bump on a
*marked* commit. This guard catches the opposite failure: a change that
should have carried the marker and did not — restricted to the subset a
machine can see without judging intent. What it explicitly cannot see, and
must not be credited with covering, is a component whose supported
*behaviour* changed while nothing mechanical about it did; that is a
judgement call for review to make, and it lives in prose and intent, not
here.

## The twelve arms, and the exact JSON path (or git-detected shape) each reads

 1. Changed store location — any `mcpServers.<key>.env.<VAR>` whose name
    contains `PATH` (case-insensitive), compared by value. On the shipped
    bundle this is `mcpServers.engrava.env.ENGRAVA_DB_PATH`.
 2. The `engrava-mcp` dependency specifier — the argument in
    `mcpServers.<key>.args` naming `engrava-mcp` followed by anything that
    is not itself part of a package name (see `plugin_release_lib`'s
    `_DEPENDENCY_ARG_PATTERN`, which no longer requires one of a few
    recognised operators — an unrecognised one, e.g. `~=`, is still
    recognised as an attempted specifier and fails as malformed, not as
    silently absent). Its PRESENCE is checked explicitly first (see
    `dependency_arg_count`): the specifier appearing where it did not, or
    disappearing where it did, is itself a finding — this is what closes
    the gap where removing it entirely used to vanish from both this arm
    (which used to fire only when BOTH sides had one) and arm 11 (which
    always excludes it, so a removal that arm 11 also stopped seeing was
    invisible to the whole guard). When exactly one specifier is present on
    each side, its value is compared as a version-range SET relation (see
    `plugin_release_lib.range_is_subset`), not a string diff, and per
    `plugin_release_lib`'s narrowing 2 (module docstring), a specifier not
    in the required `>=X.Y[.Z],<Z.W[.V]` shape — on EITHER side — is
    refused rather than interpreted. **Before any of that comparison runs
    at all**, `verify` below checks head_ref's specifier shape
    UNCONDITIONALLY via `plugin_release_lib.mcp_dependency_shape_findings`
    — this is what catches a malformed specifier that is IDENTICAL on both
    sides (so the comparison above would never even parse it), that sits
    on a marked-breaking commit, or that is the unit's first release: none
    of those states used to reach this arm's own comparison logic at all.
    That same precondition also enforces multiplicity (exactly one
    specifier per server) unconditionally at head_ref — this arm's own
    `dependency_arg_count` comparison below still catches a count that
    CHANGES between two refs (including a baseline that itself already had
    more than one), but only the precondition catches head_ref carrying
    two-or-more (or zero) on a first release or under a breaking marker,
    where this arm's own comparison never runs at all.
 3. Changed marketplace name — the root marketplace manifest's top-level
    `name`.
 4. Changed marketplace entry name — the unit's own entry's `name` inside
    the marketplace manifest's `plugins` array, matched by `source`.
 5. Changed plugin name — the unit's own `plugin.json` `name`.
 6. Changed server key — `mcpServers` losing a key with no config-identical
    replacement (see docstring on `_diff_server_keys` for the exact
    rename-vs-removal heuristic and its limit). Gaining a new key with no
    such match is a compatible addition and is not flagged.
 7. Raised declared minimum host version — **NOT APPLICABLE, evidenced, not
    invented.** Neither `plugin.json` nor a marketplace entry has a
    recognised field for this. Verified 2026-09-07 against Claude Code
    2.1.263: adding `"minHostVersion": "2.0.0"` to either file and running
    `claude plugin validate --strict` reports `Unknown field 'minHostVersion'.
    Claude Code ignores it at load time.` and exits 1 under `--strict`. There
    is no field to compare, so this arm is a documented no-op rather than a
    silently dropped one.
 8. Removed component — a skill directory, or a command/agent file, present
    at the baseline and absent at head, that git's rename detection (arm 9)
    does not explain.
 9. Renamed component — the same inventory, detected via
    `git diff --name-status -M100%` on `<unit>/skills`, `<unit>/commands`,
    `<unit>/agents`: a pure rename (identical content) is attributed here,
    not to (8), even though both leave the old name absent.
10. Changed server command — `mcpServers.<key>.command`.
11. Changed server arguments — `mcpServers.<key>.args`, **excluding** the one
    element matched by arm 2's pattern, compared as an ordered list (so
    added, removed, reordered arguments and a changed executable name all
    trip it; the dependency specifier's value does not, since arm 2 alone
    governs it).
12. Changed server transport — `mcpServers.<key>.type` if present, else
    `"stdio"` when `command` is set or `"url"` when `url` is set instead.

Arms (10)-(12) are three independent checks over the same server object,
deliberately: a checker that only reads `command` would satisfy a change to
`args` or transport while ignoring it.

## Component inventory (arms 8/9)

The component inventory is the set of `(kind, name)` pairs from immediate
subdirectories of `<unit>/skills/` (`kind="skill"`, `name` = the directory
name) and immediate files of `<unit>/commands/` and `<unit>/agents/`
(`kind="command"`/`"agent"`, `name` = the file's stem). MCP server keys are
NOT part of this inventory — arm 6 already covers them, on its own
rename-vs-removal heuristic, and counting them twice would let one guard's
message contradict the other's about the same change.

## Baseline

The unit's newest release tag (`<name>--vX.Y.Z`), resolved by
`plugin_release_lib.resolve_baseline`, the same way the release-version guard
resolves it. The commits that count are the ones the classifier counts: those
that survive revert cancellation and touch the unit's surface, so a breaking
marker on a commit a later revert cancelled exempts nothing. `--base-ref`
overrides tag resolution, for testing against an explicit commit.

**No baseline (first release): passes with an explicit message.** There is
nothing to compare against, so this guard does not — and must not be read
as — covering anything about the first bundle version before it is tagged.

## The marketplace-manifest precondition

Before any of the above — including the no-baseline/first-release branch,
which used to return OK before this guard ever read the marketplace manifest
at all — `verify` checks `head_ref`'s root marketplace manifest against
`plugin_release_lib.marketplace_manifest_findings` and refuses outright if it
is not readable, not strictly valid JSON, not an object, or carries no entry
resolving for this unit. Neither `.githooks/pre-push` nor
`scripts/audit_release_tag.py` calls this guard, so it cannot inherit guard
1's copy of the same check; it needs its own.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from plugin_release_lib import (
    exit_on_git_error,
    one_line,
    MARKETPLACE_REL,
    GitError,
    RangeSyntaxError,
    VersionRange,
    any_breaking_marker,
    classify_release,
    commits_in_range,
    dependency_arg_count,
    find_dependency_arg,
    is_dependency_arg,
    list_tree_at,
    marketplace_manifest_findings,
    mcp_dependency_shape_findings,
    path_exists_at,
    range_is_subset,
    read_json_at,
    repo_root_from,
    unit_relative_path,
    refuse_unless_remote_state,
    resolve_main_ref,
    stale_revert_problems,
    surviving_surface_commits,
    unproven_revert_problems,
)

Component = tuple[str, str]  # (kind, name)


@dataclass(frozen=True)
class UnitState:
    plugin_json: dict | None
    marketplace: dict | None
    mcp: dict | None
    components: frozenset[Component]


def _mcp_servers(mcp: dict | None) -> dict:
    if not isinstance(mcp, dict):
        return {}
    servers = mcp.get("mcpServers", {})
    return servers if isinstance(servers, dict) else {}


def _marketplace_entry(manifest: dict | None, unit_rel: str) -> dict:
    if not isinstance(manifest, dict):
        return {}
    plugins = manifest.get("plugins", [])
    if not isinstance(plugins, list):
        return {}
    wanted = unit_rel if unit_rel.startswith("./") else f"./{unit_rel}"
    for entry in plugins:
        if not isinstance(entry, dict):
            continue
        source = entry.get("source", "")
        normalised = source if source.startswith("./") else f"./{source}"
        if normalised.rstrip("/") == wanted.rstrip("/"):
            return entry
    return {}


def component_inventory(repo_root: Path, ref: str, unit_rel: str) -> frozenset[Component]:
    """The (kind, name) identities actually DEFINED at ref.

    A skill is its `SKILL.md`, not its directory: a directory that survives
    with the definition file removed (e.g. only a stray asset left behind)
    is not a present skill, and crediting the directory's mere existence as
    presence let a removed skill definition through undetected. Commands and
    agents don't have this hole -- `list_tree_at` already lists the
    definition FILE itself for them, not a directory that could outlive it.
    """
    inventory: set[Component] = set()
    for name in list_tree_at(repo_root, ref, f"{unit_rel}/skills"):
        if path_exists_at(repo_root, ref, f"{unit_rel}/skills/{name}/SKILL.md"):
            inventory.add(("skill", name))
    for kind, subdir in (("command", "commands"), ("agent", "agents")):
        for name in list_tree_at(repo_root, ref, f"{unit_rel}/{subdir}"):
            inventory.add((kind, PurePosixPath(name).stem))
    return frozenset(inventory)


def load_state(repo_root: Path, ref: str, unit_rel: str) -> UnitState:
    plugin_json = read_json_at(repo_root, ref, f"{unit_rel}/.claude-plugin/plugin.json")
    marketplace = read_json_at(repo_root, ref, MARKETPLACE_REL)
    mcp = read_json_at(repo_root, ref, f"{unit_rel}/.mcp.json")
    components = component_inventory(repo_root, ref, unit_rel)
    return UnitState(
        plugin_json=plugin_json if isinstance(plugin_json, dict) else None,
        marketplace=marketplace if isinstance(marketplace, dict) else None,
        mcp=mcp if isinstance(mcp, dict) else None,
        components=components,
    )


def _component_renames(
    repo_root: Path, base_ref: str, head_ref: str, unit_rel: str
) -> set[tuple[Component, Component]]:
    """Pure renames (`R100`) inside skills/commands/agents between two refs. A
    diff git cannot produce raises `GitError`: it is never an empty set of
    renames."""
    result = subprocess.run(
        [
            "git",
            "diff",
            "--name-status",
            "-z",
            "-M100%",
            base_ref,
            head_ref,
            "--",
            f"{unit_rel}/skills",
            f"{unit_rel}/commands",
            f"{unit_rel}/agents",
        ],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise GitError(
            f"the component rename check could not compare {base_ref} with {head_ref}: "
            + (result.stderr.decode("utf-8", "replace").strip() or f"git diff exited {result.returncode}")
        )

    def identity(path: str) -> Component | None:
        rel = path[len(unit_rel) + 1 :]
        parts = rel.split("/")
        if len(parts) < 2:
            return None
        kind_dir, rest = parts[0], parts[1]
        if kind_dir == "skills":
            return ("skill", rest)
        if kind_dir == "commands":
            return ("command", PurePosixPath(rest).stem)
        if kind_dir == "agents":
            return ("agent", PurePosixPath(rest).stem)
        return None

    renames = set()
    # `-z`: NUL-separated, so a name with non-ASCII characters is not quoted.
    fields = [f.decode("utf-8", "replace") for f in result.stdout.split(b"\0")]
    index = 0
    while index < len(fields):
        status = fields[index]
        if status.startswith(("R", "C")) and index + 2 < len(fields):
            if status.startswith("R"):
                old_id, new_id = identity(fields[index + 1]), identity(fields[index + 2])
                if old_id and new_id and old_id != new_id:
                    renames.add((old_id, new_id))
            index += 3
        else:
            index += 2
    return renames


def _diff_components(
    repo_root: Path, base_ref: str, head_ref: str, unit_rel: str, old: UnitState, new: UnitState
) -> list[str]:
    findings = []
    renames = _component_renames(repo_root, base_ref, head_ref, unit_rel)
    renamed_old = {pair[0] for pair in renames}
    renamed_new = {pair[1] for pair in renames}

    for old_id, new_id in sorted(renames):
        findings.append(
            f"arm 9 (renamed component): {old_id[0]} {old_id[1]!r} -> {new_id[1]!r}"
        )

    removed = (old.components - new.components) - renamed_old
    for kind, name in sorted(removed):
        findings.append(f"arm 8 (removed component): {kind} {name!r}")

    return findings


def _diff_server_keys(old_servers: dict, new_servers: dict) -> tuple[list[str], set[str]]:
    """Arm 6: a server key removed, or renamed with no other change.

    JSON object keys carry no rename history the way git tracks files, so
    this applies a narrow, stated heuristic rather than inventing one that
    claims more than it can prove: when exactly one key disappears and
    exactly one key appears in the same diff, and the new key's config
    (command, args, env, type/url) is IDENTICAL to the old key's, it is
    reported as a rename. Any other shape — multiple keys changing at once,
    or an appearing key whose config differs from the vanished one's — is
    reported as a plain removal for every vanished key, and the appearing
    key(s) are treated as compatible additions. This is a documented
    simplification, not a general graph-matching rename detector; the
    shipped bundle has exactly one server, which this covers exactly.

    Returns (findings, keys_to_skip_in_other_arms) — the second element lets
    a detected rename's PAIR of keys be excluded from the plain
    command/args/transport arms below, so a rename is not ALSO reported as
    "command changed" for the same underlying edit.
    """
    removed_keys = set(old_servers) - set(new_servers)
    added_keys = set(new_servers) - set(old_servers)
    findings: list[str] = []
    skip: set[str] = set()

    if len(removed_keys) == 1 and len(added_keys) == 1:
        old_key = next(iter(removed_keys))
        new_key = next(iter(added_keys))
        if old_servers[old_key] == new_servers[new_key]:
            findings.append(f"arm 6 (changed server key): {old_key!r} -> {new_key!r}")
            return findings, {old_key, new_key}

    for key in sorted(removed_keys):
        findings.append(f"arm 6 (changed server key): {key!r} removed")
    return findings, skip


def _transport_of(server: dict) -> str:
    if "type" in server:
        return str(server["type"])
    if "command" in server:
        return "stdio"
    if "url" in server:
        return "url"
    return "unknown"


def _diff_servers(old_servers: dict, new_servers: dict, skip_keys: set[str]) -> list[str]:
    findings = []
    common = (set(old_servers) & set(new_servers)) - skip_keys
    for key in sorted(common):
        old_server = old_servers[key] if isinstance(old_servers[key], dict) else {}
        new_server = new_servers[key] if isinstance(new_servers[key], dict) else {}

        # Arm 1: store location -- any PATH-like env var value.
        old_env = old_server.get("env", {}) if isinstance(old_server.get("env"), dict) else {}
        new_env = new_server.get("env", {}) if isinstance(new_server.get("env"), dict) else {}
        for var in sorted(set(old_env) | set(new_env)):
            if "PATH" not in var.upper():
                continue
            if old_env.get(var) != new_env.get(var):
                findings.append(
                    f"arm 1 (changed store location): mcpServers.{key}.env.{var} "
                    f"{old_env.get(var)!r} -> {new_env.get(var)!r}"
                )

        # Arm 2: the engrava-mcp dependency specifier. PRESENCE and COUNT are
        # checked explicitly and FIRST -- not derived from whether
        # `find_dependency_arg` happens to return a match on each side --
        # because comparing only "when both sides have one" is exactly the
        # gap that let the specifier's outright removal disappear from both
        # this arm and arm 11 (which always excludes it). See the module
        # docstring's arm 2 entry.
        old_args = old_server.get("args", []) if isinstance(old_server.get("args"), list) else []
        new_args = new_server.get("args", []) if isinstance(new_server.get("args"), list) else []
        old_count = dependency_arg_count(old_args, "engrava-mcp")
        new_count = dependency_arg_count(new_args, "engrava-mcp")

        if old_count != new_count:
            findings.append(
                f"arm 2 (engrava-mcp dependency specifier count changed): mcpServers.{key} "
                f"{old_count} -> {new_count} occurrence(s) in args"
            )
        elif old_count > 1:
            # More than one candidate on BOTH sides -- which pair changed is
            # ambiguous. Fail CLOSED rather than guess.
            findings.append(
                f"arm 2 (multiple engrava-mcp dependency specifiers, refused rather than "
                f"compared): mcpServers.{key}"
            )
        elif old_count == 1:
            old_range_text = find_dependency_arg(old_args, "engrava-mcp")
            new_range_text = find_dependency_arg(new_args, "engrava-mcp")
            assert old_range_text is not None and new_range_text is not None
            if old_range_text != new_range_text:
                try:
                    old_range = VersionRange.parse(old_range_text)
                    new_range = VersionRange.parse(new_range_text)
                except RangeSyntaxError as exc:
                    # Fail CLOSED: a specifier not in the required
                    # '>=X.Y,<Z.W' shape (narrowing 2) must not be silently
                    # treated as compatible just because it could not be
                    # compared. See RangeSyntaxError.
                    findings.append(
                        f"arm 2 (engrava-mcp specifier not in the required '>=X.Y,<Z.W' shape, "
                        f"refused rather than silently accepted -- unparseable as that shape): "
                        f"mcpServers.{key} {old_range_text!r} -> {new_range_text!r} ({exc})"
                    )
                else:
                    if not range_is_subset(old_range, new_range):
                        findings.append(
                            f"arm 2 (narrowed engrava-mcp range): mcpServers.{key} "
                            f"{old_range_text!r} -> {new_range_text!r}"
                        )
        # old_count == new_count == 0: never present on either side, nothing
        # for this arm to compare.

        # Arm 10: server command.
        if old_server.get("command") != new_server.get("command"):
            findings.append(
                f"arm 10 (changed server command): mcpServers.{key}.command "
                f"{old_server.get('command')!r} -> {new_server.get('command')!r}"
            )

        # Arm 11: server arguments, excluding the dependency specifier -- the
        # WHOLE argument (e.g. "engrava-mcp>=0.6,<0.7"), not just the range
        # portion arm 2 compares. Arm 2 alone governs that argument's value;
        # if this arm also read it, widening the range would have to both
        # pass (arm 2) and refuse (a changed argument string) at once.
        def _positional(args: list[str]) -> list[str]:
            # The specifier's VALUE is arm 2's alone, but its POSITION is part of the
            # command: it is replaced by a marker where it stands, so a swap of the
            # specifier and the executable (or any move) is a changed argument list.
            return ["<engrava-mcp specifier>" if is_dependency_arg(arg, "engrava-mcp") else arg for arg in args]

        if _positional(old_args) != _positional(new_args):
            findings.append(
                f"arm 11 (changed server arguments): mcpServers.{key}.args "
                f"{old_args!r} -> {new_args!r}"
            )

        # Arm 12: transport.
        if _transport_of(old_server) != _transport_of(new_server):
            findings.append(
                f"arm 12 (changed server transport): mcpServers.{key} "
                f"{_transport_of(old_server)!r} -> {_transport_of(new_server)!r}"
            )

    return findings


def diff_states(
    repo_root: Path, base_ref: str, head_ref: str, unit_rel: str, old: UnitState, new: UnitState
) -> tuple[list[str], list[str]]:
    """Returns (findings, notes) -- findings are refusals, notes are FYI-only."""
    findings: list[str] = []

    # Arm 3: marketplace name.
    old_market_name = (old.marketplace or {}).get("name")
    new_market_name = (new.marketplace or {}).get("name")
    if old_market_name != new_market_name:
        findings.append(f"arm 3 (changed marketplace name): {old_market_name!r} -> {new_market_name!r}")

    # Arm 4: this unit's own marketplace entry name.
    old_entry_name = _marketplace_entry(old.marketplace, unit_rel).get("name")
    new_entry_name = _marketplace_entry(new.marketplace, unit_rel).get("name")
    if old_entry_name != new_entry_name:
        findings.append(
            f"arm 4 (changed marketplace entry name): {old_entry_name!r} -> {new_entry_name!r}"
        )

    # Arm 5: plugin.json name.
    old_plugin_name = (old.plugin_json or {}).get("name")
    new_plugin_name = (new.plugin_json or {}).get("name")
    if old_plugin_name != new_plugin_name:
        findings.append(f"arm 5 (changed plugin name): {old_plugin_name!r} -> {new_plugin_name!r}")

    # Arm 6, then 1/2/10/11/12 on the surviving common servers.
    old_servers = _mcp_servers(old.mcp)
    new_servers = _mcp_servers(new.mcp)
    key_findings, skip_keys = _diff_server_keys(old_servers, new_servers)
    findings.extend(key_findings)
    findings.extend(_diff_servers(old_servers, new_servers, skip_keys))

    # Arm 7: not applicable. See module docstring. Recorded, not silently
    # skipped, so a reader of the output can see it was considered.
    findings_note_only = [
        "arm 7 (raised declared minimum host version): NOT APPLICABLE -- no such field exists "
        "in plugin.json or a marketplace entry; claude plugin validate --strict rejects it as "
        "an unrecognised field (verified 2026-09-07 against Claude Code 2.1.263)."
    ]

    # Arms 8/9: component inventory.
    findings.extend(_diff_components(repo_root, base_ref, head_ref, unit_rel, old, new))

    return findings, findings_note_only


def verify(
    repo_root: Path,
    unit_dir: Path,
    base_ref_override: str | None,
    head_ref: str,
    main_ref: str | None = None,
) -> int:
    unit_rel = unit_relative_path(repo_root, unit_dir)

    # Precondition, checked before ANY of this guard's own exemptions --
    # including the first-release / --base-ref branches just below, which
    # used to let a malformed HEAD marketplace manifest through unexamined
    # whenever they returned before `load_state` ever ran (a first release
    # never reached ANY read of the marketplace manifest at all). This
    # guard is not reachable from `.githooks/pre-push` or
    # `audit_release_tag.py` (neither calls it), so it needs its own copy
    # of this check rather than inheriting it from guard 1. See
    # plugin_release_lib.marketplace_manifest_findings.
    marketplace_findings = marketplace_manifest_findings(repo_root, head_ref, unit_rel)
    if marketplace_findings:
        print(
            f"bump-state guard: REFUSED -- the marketplace manifest at {head_ref} is invalid "
            f"for {unit_rel}:",
            file=sys.stderr,
        )
        for finding in marketplace_findings:
            print(f"  - marketplace manifest: {finding}", file=sys.stderr)
        return 1

    # Precondition, checked before ANY of this guard's own exemptions: a
    # malformed engrava-mcp dependency specifier at head_ref is refused
    # whether or not a baseline tag exists (the no-baseline branch below
    # used to return OK first), whether or not a breaking marker is present
    # anywhere in the surface (the marker branch below used to return OK
    # first), and whether or not the value differs from base_ref's (the
    # comparison in diff_states/arm 2 only ever ran when the two strings
    # differed, so an identical malformed value on both sides was never
    # examined). Canonical shape is a property of head_ref's specifier
    # alone -- see plugin_release_lib.mcp_dependency_shape_findings.
    shape_findings = mcp_dependency_shape_findings(repo_root, head_ref, unit_rel)
    if shape_findings:
        print(
            f"bump-state guard: REFUSED -- {unit_rel}'s .mcp.json at {head_ref} carries a "
            "malformed dependency specifier (arm 2):",
            file=sys.stderr,
        )
        for finding in shape_findings:
            print(f"  - arm 2 (malformed engrava-mcp dependency specifier): {finding}", file=sys.stderr)
        return 1

    if base_ref_override:
        base_ref = base_ref_override
        baseline_label = base_ref_override
        try:
            commits = commits_in_range(repo_root, f"{base_ref}..{head_ref}")
        except GitError as exc:
            print(f"bump-state guard: could not read the commit range: {one_line(exc)}", file=sys.stderr)
            return 1
        surface, pairs = surviving_surface_commits(repo_root, commits, unit_rel)
        unproven = stale_revert_problems(repo_root, commits) + unproven_revert_problems(repo_root, pairs)
        if unproven:
            print("bump-state guard: REFUSED -- the release cannot be classified:", file=sys.stderr)
            for problem in unproven:
                print(f"  - {problem}", file=sys.stderr)
            return 1
    else:
        classification = classify_release(repo_root, unit_rel, head_ref, main_ref, allow_rename=True)
        if classification.problems:
            print("bump-state guard: REFUSED -- the release cannot be classified:", file=sys.stderr)
            for problem in classification.problems:
                print(f"  - {problem}", file=sys.stderr)
            return 1
        if classification.baseline is None:
            print(
                f"bump-state guard: OK -- {unit_rel} has no release tag yet, so there is no "
                "baseline to compare against. This does not check the first release; it exempts "
                "it outright, rather than failing open silently or blocking it."
            )
            return 0
        base_ref = classification.baseline.tag
        baseline_label = f"{base_ref} ({classification.baseline.version})"
        print(
            f"bump-state guard: classification {classification.outcome} {classification.level.name} "
            f"{classification.expected if classification.expected else '-'} "
            f"({len(classification.survivors)} surviving commit(s))"
        )
        surface = list(classification.survivors)

    old = load_state(repo_root, base_ref, unit_rel)
    new = load_state(repo_root, head_ref, unit_rel)

    if any_breaking_marker(surface):
        print(
            f"bump-state guard: OK -- a breaking marker is present in {unit_rel}'s surface "
            f"between {baseline_label} and {head_ref}; guard 1 governs the bump size for a "
            "marked change, not this guard."
        )
        return 0

    findings, notes = diff_states(repo_root, base_ref, head_ref, unit_rel, old, new)

    for note in notes:
        print(f"bump-state guard: {note}")

    if findings:
        print(
            f"bump-state guard: REFUSED -- {len(findings)} unmarked breaking change(s) between "
            f"{baseline_label} and {head_ref}:",
            file=sys.stderr,
        )
        for finding in findings:
            print(f"  - {finding}", file=sys.stderr)
        return 1

    print(
        f"bump-state guard: OK -- no unmarked breaking change detected between {baseline_label} "
        f"and {head_ref}."
    )
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    verify_parser = subparsers.add_parser("verify", help="Check one unit's surface for an unmarked breaking change.")
    verify_parser.add_argument("unit_dir", type=Path)
    verify_parser.add_argument("--repo-root", type=Path, default=None)
    verify_parser.add_argument(
        "--base-ref", default=None, help="Override tag resolution with an explicit ref (for testing)."
    )
    verify_parser.add_argument("--head-ref", default="HEAD")
    verify_parser.add_argument(
        "--main-ref", default=None, help="Examine the commits since this ref (default: since the newest release tag)."
    )
    verify_parser.add_argument(
        "--default-main-ref", action="store_true", help="Use refs/remotes/origin/main, or refs/heads/main when that does not exist."
    )

    args = parser.parse_args(argv[1:])
    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from(Path.cwd())

    if args.command == "verify":
        stale = refuse_unless_remote_state(repo_root, "bump-state guard")
        if stale is not None:
            return stale
        main_ref = resolve_main_ref(repo_root, args.main_ref) if (args.main_ref or args.default_main_ref) else None
        return verify(repo_root, args.unit_dir, args.base_ref, args.head_ref, main_ref)

    parser.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":
    sys.exit(exit_on_git_error(main, sys.argv))
