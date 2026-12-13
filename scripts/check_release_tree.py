#!/usr/bin/env python3
"""Every guard that reads the tree at HEAD and needs no commit history, in one
command: repository hygiene, the marketplace no-version check, the
README-range guard, the marketplace manifest's own findings (readable, exactly
one entry for the unit), the `.mcp.json` dependency-shape check, and the host
validator.

It is the one list the release pull-request check, the no-release check and the
release workflow's pre-tag step all run (`pr_check_common.tree_guards`), so the
step before the tag runs no fewer guards than the check that let the commit in.

    python3 scripts/check_release_tree.py [--unit plugins/engrava]
        [--host-validator require|auto|skip]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from plugin_release_lib import exit_on_git_error, repo_root_from, unit_relative_path
from pr_check_common import Findings, tree_guards


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--unit", type=Path, default=Path("plugins/engrava"))
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--host-validator", choices=("require", "auto", "skip"), default="auto")
    args = parser.parse_args(argv[1:])
    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from(Path.cwd())
    findings = Findings("release tree check")
    tree_guards(findings, repo_root, unit_relative_path(repo_root, args.unit), args.host_validator)
    return findings.report("every guard that reads the tree passed.")


if __name__ == "__main__":
    sys.exit(exit_on_git_error(main, sys.argv))
