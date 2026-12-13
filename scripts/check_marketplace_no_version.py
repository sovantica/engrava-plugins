#!/usr/bin/env python3
"""Refuse a `version` key in the two places the marketplace manifest must not declare one.

Why this exists, and why the host's own validator does not cover it: `plugin.json`
is the sole authoritative declaration of a bundle's version. A marketplace entry —
or the marketplace manifest itself — declaring its own `version` is a second
declaration that can silently drift from the first. `claude plugin validate
--strict` only reports a *divergent* entry version (one that disagrees with the
plugin's own manifest); an entry that duplicates the manifest's version exactly
passes that validator with no warning at all, which is exactly the state that can
drift unnoticed later. This script checks presence, not divergence, so it catches
the case the host validator is silent about.

Two refusals, and they are deliberately narrow:

1. Any entry under `plugins` carries a `version` key **directly**, whatever its
   value.
2. The marketplace manifest carries a top-level `version` key.

It does **not** reject a `version` appearing at any depth. A nested one can be
legitimate — the version of a package an entry sources from is not a declaration
of the bundle's own version — so a recursive refusal would be wrong rather than
merely strict.

Plain JSON reading, no third-party dependency, so it runs in CI unchanged.

Exit code 0 = clean, 1 = at least one finding.
"""

from __future__ import annotations

import sys
from pathlib import Path

from plugin_release_lib import JsonReadError, exit_on_git_error, strict_json_decode

DEFAULT_MANIFEST = Path(".claude-plugin/marketplace.json")


def check(manifest_path: Path) -> list[str]:
    """Return the list of problems found in the manifest at manifest_path."""
    problems: list[str] = []

    try:
        raw = manifest_path.read_bytes()
    except OSError as exc:
        return [f"{manifest_path}: could not read file ({exc})"]

    # Routed through the one strict decoder every manifest read on this
    # repository's release path uses (see `plugin_release_lib.
    # strict_json_decode`) -- plain `json.loads` on `.read_text(encoding=
    # "utf-8")` used to (a) let a duplicate key or a NaN/Infinity constant
    # in this file parse clean, invisibly, and (b) raise an UNCAUGHT
    # `UnicodeDecodeError` on invalid UTF-8/UTF-16 input, since
    # `UnicodeDecodeError` is a `ValueError`, not an `OSError`, and was
    # never caught by the `except OSError` above.
    try:
        manifest = strict_json_decode(raw)
    except JsonReadError as exc:
        return [f"{manifest_path}: {exc}"]

    if not isinstance(manifest, dict):
        return [f"{manifest_path}: top level is not a JSON object"]

    if "version" in manifest:
        problems.append(
            f"{manifest_path}: top-level 'version' key is present "
            f"(value: {manifest['version']!r}). The marketplace manifest must "
            "never declare a version of its own."
        )

    plugins = manifest.get("plugins", [])
    if isinstance(plugins, list):
        for index, entry in enumerate(plugins):
            if isinstance(entry, dict) and "version" in entry:
                name = entry.get("name", f"index {index}")
                problems.append(
                    f"{manifest_path}: plugin entry '{name}' carries a 'version' "
                    f"key (value: {entry['version']!r}). plugin.json is the sole "
                    "authoritative declaration of a bundle's version -- an entry "
                    "here, even one that currently matches, is a second place it "
                    "could drift from."
                )

    return problems


def main(argv: list[str]) -> int:
    manifest_path = Path(argv[1]) if len(argv) > 1 else DEFAULT_MANIFEST
    problems = check(manifest_path)

    if problems:
        print("marketplace version presence check: FAILED", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    print(f"marketplace version presence check: OK ({manifest_path} carries no version key)")
    return 0


if __name__ == "__main__":
    sys.exit(exit_on_git_error(main, sys.argv))
