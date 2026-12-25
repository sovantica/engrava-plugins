#!/usr/bin/env python3
"""The environment check: a workflow other than `release.yml` must not
declare an environment, and `release.yml` must declare its one literally.

The GitHub environment `release` holds the release App's credentials and
admits only the branch `main`. A pull request that adds an environment to
another workflow, or makes `release.yml`'s environment an expression, is how a
credential could be reached from somewhere review does not expect, so it is
refused here:

 - in any workflow but `release.yml`, any `environment:` key is a finding,
   wherever it sits in the parsed document;
 - in `release.yml`, an `environment` must be declared, by the job that
   releases, as the literal `release` (or a mapping whose `name` is the
   literal `release`). A value that is an expression, `${{ ... }}`, or
   anything else is a finding.

This guards against mistakes. It is not a boundary: a pull request can change
this check too, so the boundary stays what the repository's rulesets and the
reviewer of the release pull request make it.

    python3 scripts/check_workflow_environments.py [WORKFLOWS_DIR]
"""

from __future__ import annotations

import sys
from pathlib import Path

from workflow_yaml import YamlError, load

RELEASE_WORKFLOW = "release.yml"
LITERAL = "release"


def _job_environments(document: object) -> list[tuple[str, object]]:
    jobs = document.get("jobs") if isinstance(document, dict) else None
    found: list[tuple[str, object]] = []
    if isinstance(jobs, dict):
        for job_id, job in jobs.items():
            if isinstance(job, dict) and "environment" in job:
                found.append((job_id, job["environment"]))
    return found


def _any_environment_key(node: object) -> bool:
    """An `environment` key anywhere in the parsed document, however written
    (quoted, in a flow mapping), as a second net behind the job-level read."""
    if isinstance(node, dict):
        return any(key == "environment" or _any_environment_key(value) for key, value in node.items())
    if isinstance(node, list):
        return any(_any_environment_key(item) for item in node)
    return False


def findings_for(workflows_dir: Path) -> list[str]:
    """Every workflow is PARSED with this repository's YAML reader, never
    searched with a line pattern: a quoted `"environment":` key and a
    declaration inside a flow mapping are keys like any other. A workflow the
    reader cannot read is a finding: what cannot be read cannot be shown free
    of an environment."""
    findings: list[str] = []
    files = sorted(list(workflows_dir.glob("*.yml")) + list(workflows_dir.glob("*.yaml")))
    seen_release = False
    for path in files:
        try:
            document = load(path.read_text(encoding="utf-8"))
        except (YamlError, UnicodeDecodeError) as exc:
            findings.append(f"{path.name} could not be read, so it cannot be shown to declare no environment: {exc}")
            continue
        if path.name != RELEASE_WORKFLOW:
            if _any_environment_key(document):
                findings.append(f"{path.name} declares an environment; only {RELEASE_WORKFLOW} may")
            continue
        seen_release = True
        declared = _job_environments(document)
        if not declared:
            findings.append(f"{path.name} declares no environment; the release job needs `environment: {LITERAL}`")
        for job_id, value in declared:
            name = value.get("name") if isinstance(value, dict) else value
            if name != LITERAL:
                findings.append(
                    f"{path.name}: job '{job_id}' declares the environment {name!r}, which must be the literal "
                    f"'{LITERAL}', not an expression or anything else"
                )
    if not seen_release:
        findings.append(f"{RELEASE_WORKFLOW} does not exist")
    return findings


def main(argv: list[str]) -> int:
    directory = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent.parent / ".github" / "workflows"
    findings = findings_for(directory)
    if findings:
        print("workflow environment check: REFUSED", file=sys.stderr)
        for finding in findings:
            print(f"  - {finding}", file=sys.stderr)
        return 1
    print(f"workflow environment check: OK ({directory})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
