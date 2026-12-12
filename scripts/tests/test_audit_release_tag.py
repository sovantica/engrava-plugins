#!/usr/bin/env python3
"""Prove `scripts/audit_release_tag.py` -- the CI-only detection job wired
by `.github/workflows/release-tag-audit.yml` -- resolves both release-tag
shapes (including a name-shaped tag for a NESTED unit, the exact case
`.githooks/pre-push`'s own `git ls-tree` pathspec used to fail to resolve)
and runs the same guard `pre-push` does.

Same method as the other guard test suites: every case builds a disposable
git repository and invokes the real script via subprocess.

Run via `make gate` or directly:
`python3 scripts/tests/test_audit_release_tag.py`.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = REPO_ROOT / "scripts" / "audit_release_tag.py"

FAILURES = 0

UNIT = "plugins/engrava"
NAME = "engrava"

# The six-invalid-shape case below needs the real `claude` CLI -- it proves
# the audit's host-validator step against the ACTUAL host validator, not a
# stand-in. This suite runs in CI too (see `test-suite` in
# `.github/workflows/release-tag-audit.yml`), and CI does not install the
# CLI (that workflow's own comment says so), so that one case is SKIPPED,
# loudly, rather than failed, exactly mirroring the disclosed-gap behaviour
# `audit_release_tag.py` itself reports when it runs without the CLI.
HAVE_CLAUDE = shutil.which("claude") is not None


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
    # `plugin_release_lib.host_validator_findings`'s docstring) -- every
    # case in this suite that expects the audit to reach exit 0 runs that
    # validator now, so this fixture must satisfy it, not only this
    # repository's own version/shape checks.
    write_json(
        repo / UNIT / ".claude-plugin" / "plugin.json",
        {"name": NAME, "version": version, "description": "d", "author": {"name": "Sovantica"}},
    )
    # A well-formed `.mcp.json` declaring the one required `engrava-mcp`
    # dependency specifier -- `check_release_version.verify`'s canonical-
    # shape precondition now refuses a MISSING manifest outright (the root-
    # cause fix for the structure failing open; see plugin_release_lib's
    # `parse_manifest_shape`), so every case in this suite that expects the
    # audit to reach exit 0 needs one, same as the other guards' fixtures.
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


def run_audit(repo: Path, tag_name: str) -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), tag_name],
        cwd=repo / "scripts",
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


def prepare(repo: Path) -> None:
    """Give the disposable repo its own copy of the two scripts it needs,
    exactly as a real checkout has them side by side."""
    scripts_dir = repo / "scripts"
    scripts_dir.mkdir(exist_ok=True)
    for name in ("plugin_release_lib.py", "check_release_version.py", "audit_release_tag.py"):
        (scripts_dir / name).write_text((REPO_ROOT / "scripts" / name).read_text())


def case_path_shaped_tag_valid_first_release() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        base = scaffold(repo, "0.1.0")
        sh(repo, "git", "tag", f"{UNIT}/v0.1.0", base)
        code, out = run_audit(repo, f"{UNIT}/v0.1.0")
        expect("path-shaped tag: a valid first release is audited OK", code, out, 0, "OK")


def case_name_shaped_tag_for_nested_unit_resolves() -> None:
    """The exact case `.githooks/pre-push`'s broken `ls-tree` glob pathspec
    used to fail on: a name-shaped tag for a unit nested two levels deep
    (`plugins/engrava`, this fixture's own layout)."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        base = scaffold(repo, "0.1.0")
        sh(repo, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        code, out = run_audit(repo, f"{NAME}--v0.1.0")
        expect(
            "name-shaped tag for a nested unit resolves and is audited OK",
            code, out, 0, "OK",
        )


def case_invalid_release_is_refused() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        base = scaffold(repo, "0.2.0")  # not the fixed first-release version
        sh(repo, "git", "tag", f"{UNIT}/v0.2.0", base)
        code, out = run_audit(repo, f"{UNIT}/v0.2.0")
        expect("an invalid first release is refused", code, out, 1, "REFUSED")


def case_unresolvable_name_shaped_tag_is_refused() -> None:
    """A release-SHAPED tag (matches `<name>--vX.Y.Z`) whose declared name
    resolves to no unit's plugin.json anywhere in the tree used to be
    silently classified the same as an ordinary, non-release tag ("nothing
    to audit", exit 0). It is release-shaped and UNRESOLVABLE -- refused,
    not skipped."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        scaffold(repo, "0.1.0")
        base = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(repo, "git", "tag", "-a", "ghost--v0.1.0", "-m", "ghost--v0.1.0", base)
        code, out = run_audit(repo, "ghost--v0.1.0")
        expect(
            "an unresolvable name-shaped release tag is refused, not treated as nothing to audit",
            code, out, 1, "REFUSED",
        )


def case_tag_version_mismatches_manifest_is_refused() -> None:
    """`check_release_version.verify` only ever reads plugin.json's
    declared version -- it has no way to notice the TAG ITSELF names a
    different one. A `v9.9.9` tag over a commit whose manifest declares the
    valid first-release version `0.1.0` used to pass, because `verify`
    alone was asked and it never reads the tag name."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        base = scaffold(repo, "0.1.0")
        sh(repo, "git", "tag", f"{UNIT}/v9.9.9", base)
        code, out = run_audit(repo, f"{UNIT}/v9.9.9")
        expect(
            "a tag whose own encoded version does not match the manifest's is refused",
            code, out, 1, "declares version 9.9.9",
        )


def case_divergent_counterpart_is_refused() -> None:
    """A counterpart tag that EXISTS but names a different commit must be
    refused -- this is the one thing still checkable after the fact (see
    the module docstring): not whether the two were pushed together, but
    whether a counterpart that is present at all agrees on the commit."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        first = scaffold(repo, "0.1.0")
        (repo / "README.md").write_text("an unrelated follow-up, version unchanged\n")
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "docs: unrelated follow-up")
        second = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(repo, "git", "tag", f"{UNIT}/v0.1.0", first)
        sh(repo, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", second)
        code, out = run_audit(repo, f"{UNIT}/v0.1.0")
        expect(
            "a counterpart tag naming a different commit is refused",
            code, out, 1, "different commits",
        )


def case_matching_counterpart_passes() -> None:
    """A counterpart tag that exists and names the SAME commit is exactly
    the ordinary, fully-paired release shape -- it must not be refused
    merely because a counterpart happens to be present."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        base = scaffold(repo, "0.1.0")
        sh(repo, "git", "tag", f"{UNIT}/v0.1.0", base)
        sh(repo, "git", "tag", "-a", f"{NAME}--v0.1.0", "-m", f"{NAME}--v0.1.0", base)
        code, out = run_audit(repo, f"{UNIT}/v0.1.0")
        expect(
            "a fully-paired release with a matching counterpart at the same commit passes",
            code, out, 0, "OK",
        )


def case_malformed_dependency_specifier_is_refused_by_audit() -> None:
    """PROOF 5 of 5 (see the root-cause fix): a malformed `engrava-mcp`
    dependency specifier in `.mcp.json` must be refused here too, through
    `check_release_version.verify`'s own precondition -- this audit calls
    only that guard, and until the precondition existed there, this script
    never read `.mcp.json` in any form, same as the pre-push hook."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        write_json(
            repo / ".claude-plugin" / "marketplace.json",
            {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
        )
        write_json(repo / UNIT / ".claude-plugin" / "plugin.json", {"name": NAME, "version": "0.1.0"})
        write_json(
            repo / UNIT / ".mcp.json",
            {
                "mcpServers": {
                    "engrava": {
                        "command": "uvx",
                        "args": ["--from", "engrava-mcp>=0.6,~=0.7", "engrava-mcp"],
                    }
                }
            },
        )
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "chore: scaffold with a malformed dependency specifier")
        base = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(repo, "git", "tag", f"{UNIT}/v0.1.0", base)
        code, out = run_audit(repo, f"{UNIT}/v0.1.0")
        expect(
            "PROOF 5/5: a malformed engrava-mcp dependency specifier is refused through the audit",
            code, out, 1, "malformed dependency specifier",
        )


def write_raw(path: Path, raw_text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw_text)


def case_plugin_json_duplicate_refused_by_audit() -> None:
    """`plugin.json` is read here via `plugin_release_lib.read_json_at` --
    the same strict decoder every other manifest read on this release path
    uses. A duplicate `version` key (the invalid one first) used to parse
    clean under plain `json.loads`'s last-name-wins semantics; now the
    whole manifest fails to decode, folds to `None`, and this audit's own
    dict/name/version check refuses it -- the exact reproduction the review
    named, proved through the audit specifically."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        write_json(
            repo / ".claude-plugin" / "marketplace.json",
            {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
        )
        write_raw(
            repo / UNIT / ".claude-plugin" / "plugin.json",
            '{"name": "engrava", "version": "9.9.9", "version": "0.1.0"}\n',
        )
        write_json(
            repo / UNIT / ".mcp.json",
            {
                "mcpServers": {
                    "engrava": {
                        "command": "uvx",
                        "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                    }
                }
            },
        )
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "chore: duplicate the version key, invalid one first")
        base = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(repo, "git", "tag", f"{UNIT}/v0.1.0", base)
        code, out = run_audit(repo, f"{UNIT}/v0.1.0")
        expect(
            "audit: a duplicate 'version' key in plugin.json (invalid one first) is refused",
            code, out, 1, "no readable name/version",
        )


def case_marketplace_manifest_invalid_refused_by_audit() -> None:
    """`check_release_version.verify`'s marketplace-manifest precondition,
    called unconditionally, must refuse a syntactically invalid marketplace
    manifest here too -- this audit calls only that guard, and until the
    precondition existed there, this script never read the marketplace
    manifest in any form."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        write_raw(repo / ".claude-plugin" / "marketplace.json", "{not valid json\n")
        write_json(repo / UNIT / ".claude-plugin" / "plugin.json", {"name": NAME, "version": "0.1.0"})
        write_json(
            repo / UNIT / ".mcp.json",
            {
                "mcpServers": {
                    "engrava": {
                        "command": "uvx",
                        "args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"],
                    }
                }
            },
        )
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "chore: scaffold with an invalid marketplace manifest")
        base = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(repo, "git", "tag", f"{UNIT}/v0.1.0", base)
        code, out = run_audit(repo, f"{UNIT}/v0.1.0")
        expect(
            "audit: an invalid marketplace manifest is refused through the audit",
            code, out, 1, "marketplace manifest",
        )


def case_mcp_hidden_duplicate_refused_by_audit() -> None:
    """A duplicate `mcpServers` key (the invalid value first) must be
    refused here too, through `check_release_version.verify`'s
    `mcp_dependency_shape_findings` precondition."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        write_json(
            repo / ".claude-plugin" / "marketplace.json",
            {"name": "sovantica", "plugins": [{"name": NAME, "source": f"./{UNIT}", "description": "d"}]},
        )
        write_json(repo / UNIT / ".claude-plugin" / "plugin.json", {"name": NAME, "version": "0.1.0"})
        write_raw(
            repo / UNIT / ".mcp.json",
            '{"mcpServers": {"engrava": {}}, '
            '"mcpServers": {"engrava": {"command": "uvx", '
            '"args": ["--from", "engrava-mcp>=0.6,<0.7", "engrava-mcp"]}}}\n',
        )
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "chore: duplicate the mcpServers key, invalid one first")
        base = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(repo, "git", "tag", f"{UNIT}/v0.1.0", base)
        code, out = run_audit(repo, f"{UNIT}/v0.1.0")
        expect(
            "audit: a duplicate `mcpServers` key (invalid one first) is refused through the audit",
            code, out, 1, "duplicate object key 'mcpServers'",
        )


def case_unresolvable_tag_ref_is_refused() -> None:
    """The tag-ref-resolution branch (`run_git(..., "rev-parse",
    f"{tag_name}^{{commit}}")` raising `GitError`, `main`'s `return 1`
    right after) is reached only when a release-SHAPED tag name was never
    actually created as a git ref at all. Every other case in this suite
    creates the tag it audits before invoking the script -- nothing
    exercised the unresolved-ref branch itself, so mutating its `return 1`
    to `return 0` left this whole suite green. Invoke the audit directly
    against a release-shaped tag name (`classify_tag` resolves the shape)
    that names no git ref anywhere in this repository."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        scaffold(repo, "0.1.0")
        # Deliberately no `git tag` call: f"{UNIT}/v9.9.9" is release-shaped
        # but was never created, so `git rev-parse <tag>^{commit}` must fail.
        code, out = run_audit(repo, f"{UNIT}/v9.9.9")
        expect(
            "a release-shaped tag name that was never created as a git ref is refused",
            code, out, 1, "could not resolve",
        )


def case_non_release_tag_is_a_no_op() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        base = scaffold(repo, "0.1.0")
        sh(repo, "git", "tag", "some-unrelated-tag", base)
        code, out = run_audit(repo, "some-unrelated-tag")
        expect("an ordinary, non-release-shaped tag is a no-op", code, out, 0, "nothing to audit")


def case_loosely_versioned_tag_is_not_release_shaped() -> None:
    """Parity fixture: `classify_tag` (now `plugin_release_lib.
    classify_release_tag`, shared with `.githooks/pre-push`) must treat
    `notes--v1x.2y.3z` as unrelated -- its version portion is not a literal
    `X.Y.Z` -- exactly as it always has. This is the SAME classifier the
    hook now uses (see that module's docstring): before it was shared, the
    hook's own shell glob was looser than this regex and misclassified this
    exact tag as release-shaped, refusing an unrelated push. This audit
    never had that defect, but proves the shared classifier still agrees
    with itself here after the refactor."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        base = scaffold(repo, "0.1.0")
        sh(repo, "git", "tag", "notes--v1x.2y.3z", base)
        code, out = run_audit(repo, "notes--v1x.2y.3z")
        expect(
            "a loosely-versioned, non-release-shaped tag stays a no-op",
            code, out, 0, "nothing to audit",
        )


def case_trailing_suffix_after_version_is_not_release_shaped() -> None:
    """The classifier is anchored at BOTH ends (`^...$`), not only the
    start: a mutation dropping the trailing `$` survives every other
    fixture in this suite unnoticed (a real regression run by hand),
    because nothing here ever pushes a tag with extra text AFTER an
    otherwise-valid `X.Y.Z`. `engrava--v0.1.0-rc1` must stay unrelated --
    without the end anchor, `.match()` would still accept the `X.Y.Z`
    prefix and silently drop `-rc1`, misclassifying an unrelated tag
    (e.g. a release-candidate or backup naming scheme) as this
    repository's own release shape."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        base = scaffold(repo, "0.1.0")
        sh(repo, "git", "tag", "engrava--v0.1.0-rc1", base)
        code, out = run_audit(repo, "engrava--v0.1.0-rc1")
        expect(
            "a tag with trailing text after a valid X.Y.Z stays a no-op",
            code, out, 0, "nothing to audit",
        )


def case_host_validator_refuses_the_six_invalid_shapes() -> None:
    """The host validator (`claude plugin validate --strict`, wired in via
    `plugin_release_lib.host_validator_findings`) is what catches a shape
    none of this repository's OWN guards do: each of the six fixtures below
    is valid JSON, strictly decodes, and resolves this unit's marketplace
    entry cleanly -- `check_release_version.verify` passes every one of
    them on its own -- yet the host's own schema refuses all six. SKIPPED
    (not failed) when the `claude` CLI is not on this machine: this suite
    also runs in CI, which does not install the CLI (see
    `.github/workflows/release-tag-audit.yml`'s own comment), and that is
    exactly the disclosed gap this script's own message names, not
    something this test should paper over by silently passing."""
    if not HAVE_CLAUDE:
        print(
            "⚠ SKIPPED: the six host-validator shape fixtures need the 'claude' CLI, which is "
            "not on PATH here -- the same disclosed gap release-tag-audit.py itself reports "
            "when it runs without the CLI."
        )
        return

    owner = {"name": "Sovantica", "url": "https://github.com/sovantica"}
    entry = {"name": NAME, "source": f"./{UNIT}", "description": "d"}
    plugin_json = {"name": NAME, "version": "0.1.0", "description": "d", "author": {"name": "Sovantica"}}

    def run_shape(label: str, marketplace: dict, plugin: dict) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = init_repo(Path(tmp))
            prepare(repo)
            write_json(repo / ".claude-plugin" / "marketplace.json", marketplace)
            write_json(repo / UNIT / ".claude-plugin" / "plugin.json", plugin)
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
            sh(repo, "git", "commit", "-q", "-m", f"chore: scaffold with {label}")
            base = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
            sh(repo, "git", "tag", f"{UNIT}/v0.1.0", base)
            code, out = run_audit(repo, f"{UNIT}/v0.1.0")
            expect(
                f"host validator: {label} is refused by the audit",
                code, out, 1, "claude plugin validate --strict rejected this release",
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
    escalating WARNINGS to failures -- a manifest missing only
    `description` and `author` passes with warnings and exit 0 WITHOUT
    `--strict`, and is refused only WITH it. SKIPPED when the CLI is not on
    this machine, same as the six-shape case above."""
    if not HAVE_CLAUDE:
        print(
            "⚠ SKIPPED: this case needs the real 'claude' CLI to prove --strict changes the "
            "outcome, which is not on PATH here."
        )
        return

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        write_json(
            repo / ".claude-plugin" / "marketplace.json",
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
        write_json(repo / UNIT / ".claude-plugin" / "plugin.json", {"name": NAME, "version": "0.1.0"})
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
        sh(repo, "git", "commit", "-q", "-m", "chore: scaffold with no description or author")
        base = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(repo, "git", "tag", f"{UNIT}/v0.1.0", base)
        code, out = run_audit(repo, f"{UNIT}/v0.1.0")
        expect(
            "audit: a warnings-only manifest (missing description/author) is refused, proving "
            "--strict is actually in effect",
            code, out, 1, "claude plugin validate --strict rejected this release",
        )


def case_host_validator_checks_the_unit_directly_not_only_the_marketplace_root() -> None:
    """A mutation that drops the per-UNIT `claude plugin validate --strict`
    call (validating only the marketplace root) survives all six shapes and
    the --strict case above unnoticed -- confirmed by hand that the
    marketplace root's own validation already recurses far enough into a
    referenced unit's `plugin.json` to catch a non-string `description` or
    non-object `author` there too. What it does NOT recurse into is a
    unit's OWN skills/commands/agents: a skill file with no YAML
    frontmatter is invisible from the marketplace root and caught only by
    validating the unit's own directory directly -- confirmed by hand. The
    real shipped bundle carries exactly this shape
    (`plugins/engrava/skills/memory/SKILL.md`), so this is not contrived.
    SKIPPED when the CLI is not on this machine."""
    if not HAVE_CLAUDE:
        print(
            "⚠ SKIPPED: this case needs the real 'claude' CLI to prove the unit is validated "
            "directly, which is not on PATH here."
        )
        return

    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp))
        prepare(repo)
        base = scaffold(repo, "0.1.0")
        skill_path = repo / UNIT / "skills" / "memory" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text("no frontmatter here, just prose\n")
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "chore: add a skill file with no YAML frontmatter")
        base = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(repo, "git", "tag", f"{UNIT}/v0.1.0", base)
        code, out = run_audit(repo, f"{UNIT}/v0.1.0")
        expect(
            "audit: a skill with no frontmatter is refused -- caught only by validating the "
            "unit directly, not by the marketplace root alone",
            code, out, 1, f"the {UNIT!r} unit",
        )


def main() -> int:
    case_path_shaped_tag_valid_first_release()
    case_name_shaped_tag_for_nested_unit_resolves()
    case_invalid_release_is_refused()
    case_unresolvable_name_shaped_tag_is_refused()
    case_tag_version_mismatches_manifest_is_refused()
    case_divergent_counterpart_is_refused()
    case_matching_counterpart_passes()
    case_malformed_dependency_specifier_is_refused_by_audit()
    case_plugin_json_duplicate_refused_by_audit()
    case_marketplace_manifest_invalid_refused_by_audit()
    case_mcp_hidden_duplicate_refused_by_audit()
    case_unresolvable_tag_ref_is_refused()
    case_non_release_tag_is_a_no_op()
    case_loosely_versioned_tag_is_not_release_shaped()
    case_trailing_suffix_after_version_is_not_release_shaped()
    case_host_validator_refuses_the_six_invalid_shapes()
    case_host_validator_strict_flag_matters()
    case_host_validator_checks_the_unit_directly_not_only_the_marketplace_root()

    if FAILURES:
        print(f"✗ release-tag-audit: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ release-tag-audit: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
