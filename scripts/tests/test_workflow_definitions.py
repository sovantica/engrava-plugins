#!/usr/bin/env python3
"""Hold the workflow definitions to the properties the release process depends
on, and prove the environment check refuses what it must.

A workflow cannot be run from a test, so this reads its text, with the small
reader in `scripts/workflow_yaml.py`. That is a weaker proof than running it,
and it is used for what text can show: every workflow parses; every `run`
script is valid shell; `release.yml` declares its environment literally and is
the only workflow that declares one; the App token is minted without naming an
owner or another repository, from the two secrets, after every gate and before
the tag; inputs never reach a shell through `${{ }}`; and the private-name
check never checks out or runs the pull request's code. Each property is paired
with a deliberately broken copy that the check must refuse.

Run via `make workflows-test` or directly:
`python3 scripts/tests/test_workflow_definitions.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))

from check_workflow_environments import findings_for  # noqa: E402
from workflow_yaml import load  # noqa: E402

WORKFLOWS = SCRIPTS.parent / ".github" / "workflows"
FAILURES = 0


def expect(label: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        FAILURES += 1
        for line in detail.splitlines():
            print(f"    {line}")


def doc(name: str) -> dict:
    return load((WORKFLOWS / name).read_text())


def steps(name: str, job: str | None = None) -> list[dict]:
    jobs = doc(name)["jobs"]
    job = job or next(iter(jobs))
    return jobs[job]["steps"]


def step(name: str, title: str, job: str | None = None) -> dict:
    return next(s for s in steps(name, job) if s.get("name") == title)


def runs(name: str) -> list[str]:
    return [s["run"] for job in doc(name)["jobs"].values() for s in job["steps"] if "run" in s]


def case_every_workflow_parses_and_its_shell_is_valid() -> None:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        try:
            parsed = load(path.read_text())
            ok = isinstance(parsed, dict) and "jobs" in parsed and "on" in parsed and "name" in parsed
            detail = ""
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, str(exc)
        expect(f"{path.name} parses and has name, on and jobs", ok, detail)
        if not ok:
            continue
        bad = []
        for script in runs(path.name):
            result = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
            if result.returncode != 0:
                bad.append(result.stderr.strip())
        expect(f"{path.name}: every run script is valid shell", not bad, "\n".join(bad))


def case_release_workflow() -> None:
    name = "release.yml"
    d = doc(name)
    jobs = d["jobs"]
    expect("release.yml: one job, which declares `environment: release` literally", list(jobs) == ["release"] and jobs["release"]["environment"] == "release", str(jobs.get("release", {}).get("environment")))
    expect("release.yml triggers on push to main and on dispatch only", set(d["on"]) == {"push", "workflow_dispatch"} and d["on"]["push"]["branches"] == ["main"], str(d["on"]))
    expect("release.yml: top-level permissions are exactly contents: read", d["permissions"] == {"contents": "read"}, str(d["permissions"]))
    expect("release.yml: one release at a time, never cancelled", d["concurrency"] == {"group": "release", "cancel-in-progress": "false"}, str(d["concurrency"]))
    token = step(name, "Mint the release App token")
    with_ = token["with"]
    expect("release.yml: the App token is minted from the two secrets", with_["app-id"] == "${{ secrets.RELEASE_APP_ID }}" and with_["private-key"] == "${{ secrets.RELEASE_APP_PRIVATE_KEY }}", str(with_))
    expect("release.yml: the token names no owner and no other repository", not ({"owner", "repositories"} & set(with_)), str(with_))
    expect("release.yml: the token asks for contents write only", [k for k in with_ if k.startswith("permission-")] == ["permission-contents"], str(with_))
    names = [s["name"] for s in steps(name) if "name" in s]
    order = ["Refuse to run from any ref but main", "Scan the new head of main for private names", "Decide what this run does", "Run the tree gates on this commit", "Read the release notes", "Confirm this commit is still the tip of main", "Mint the release App token", "Create the tag on this commit", "Find the release tags on main that have no GitHub Release", "Mint the release App token for the missing releases", "Create every missing GitHub Release from its tag's CHANGELOG section"]
    positions = [names.index(n) for n in order]
    expect("release.yml: the decision and every gate come before the token, and the token before the tag", positions == sorted(positions), str(positions))
    expect("release.yml: the tree gates are the one shared list (check_release_tree.py), with the host validator required",
           step(name, "Run the tree gates on this commit")["run"].strip() == "python3 scripts/check_release_tree.py --host-validator require", step(name, "Run the tree gates on this commit")["run"])
    tip = step(name, "Confirm this commit is still the tip of main")
    expect("release.yml: before any token is minted it fetches main and refuses unless this commit is still its tip",
           "fetch --no-tags origin main" in tip["run"] and "$GITHUB_SHA" in tip["run"] and tip["if"] == "steps.plan.outputs.action == 'create'", tip["run"])
    tag_run = step(name, "Create the tag on this commit")["run"]
    expect("release.yml: the tag step checks the tip of main again, with the token, before it creates the tag",
           "ls-remote origin refs/heads/main" in tag_run and tag_run.index("ls-remote") < tag_run.index("git tag -a"), tag_run)
    expect("release.yml: missing GitHub Releases are looked for on EVERY run (no condition), and created from the tag's own notes",
           "if" not in step(name, "Find the release tags on main that have no GitHub Release")
           and "release_tag.py notes --head \"${tag}^{commit}\"" in step(name, "Create every missing GitHub Release from its tag's CHANGELOG section")["run"], "")
    expect("release.yml: the tag is created only for the `create` action", step(name, "Create the tag on this commit")["if"] == "steps.plan.outputs.action == 'create'")
    expect("release.yml: the late token is minted only when a Release is missing and no tag was just created",
           step(name, "Mint the release App token for the missing releases")["if"] == "steps.missing.outputs.list != '' && steps.plan.outputs.action != 'create'")
    scan = step(name, "Scan the new head of main for private names")
    expect("release.yml: the private-name scan runs on every run (no condition), with the list from a secret",
           "if" not in scan and "secrets.PRIVATE_NAMES_LIST" in scan["env"]["PRIVATE_NAMES_LIST"], str(scan))
    expect("release.yml: it comes before the plan and before every tag step",
           names.index("Scan the new head of main for private names") < min(names.index(n) for n in ("Decide what this run does", "Mint the release App token", "Create the tag on this commit")), str(names))
    run_ = scan["run"]
    expect("release.yml: it scans the head commit alone (message, author, committer, its change against its first parent), with the parent's scanner and the parent's exemptions",
           '-- -n 1 "$GITHUB_SHA"' in run_ and 'git show "${parent}:scripts/scan_private_names.py"' in run_ and 'exemptions="$parent"' in run_
           and "--no-info-exemptions" in run_ and 'parent="$(git rev-parse --verify --quiet "${GITHUB_SHA}^1")"' in run_, run_)
    expect("release.yml: the commit's own scanner and exemptions only when the parent is the empty root, and otherwise a parent without a scanner fails",
           "empty_tree=4b825dc642cb6eb9a060e54bf8d69288fbee4904" in run_ and 'exemptions="$GITHUB_SHA"' in run_
           and run_.index("$empty_tree") < run_.index('exemptions="$GITHUB_SHA"') and "holds no scanner and is not the empty root" in run_ and 'exit "$status"' in run_, run_)
    expect("release.yml: no other step scans with the checkout's own scanner", "Scan this commit for private names" not in names, str(names))
    stray = [s for script in runs(name) for s in re.findall(r"\$\{\{[^}]*\}\}", script)]
    expect("release.yml: no `${{ }}` expression reaches a run script (inputs go through env)", not stray, str(stray))
    token_users = [s["name"] for s in steps(name) if "name" in s and "steps.app-token.outputs.token" in str(s.get("env", {}))]
    expect("release.yml: only the tag and Release steps read the token", token_users == ["Create the tag on this commit", "Create every missing GitHub Release from its tag's CHANGELOG section"], str(token_users))
    unpinned = [s["uses"] for s in steps(name) if "uses" in s and not re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", s["uses"])]
    expect("release.yml: every action is pinned by commit id", not unpinned, str(unpinned))
    expect("release.yml: the checkout does not persist its credentials", step(name, "Check out main with its tags")["with"]["persist-credentials"] == "false")
    expect("release.yml: refuses to run from any ref but main", 'refs/heads/main' in step(name, "Refuse to run from any ref but main")["run"])


def case_environment_check() -> None:
    expect("the environment check passes on this repository's workflows", findings_for(WORKFLOWS) == [], str(findings_for(WORKFLOWS)))

    def variant(edit) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "workflows"
            shutil.copytree(WORKFLOWS, target)
            edit(target)
            return findings_for(target)

    def add_env_to_ci(t: Path) -> None:
        p = t / "ci.yml"
        p.write_text(p.read_text().replace("  hygiene:\n    name: Repo hygiene\n", "  hygiene:\n    name: Repo hygiene\n    environment: release\n"))

    got = variant(add_env_to_ci)
    expect("V7 red: a pull request adding an environment to another workflow is refused", any("ci.yml" in f and "only release.yml may" in f for f in got), str(got))

    def add_env_elsewhere(t: Path) -> None:
        p = t / "private-names.yml"
        p.write_text(p.read_text().replace("  fork:\n", "  fork:\n    environment:\n      name: release\n"))

    got = variant(add_env_elsewhere)
    expect("V7 red: the mapping form in another workflow is refused too", any("private-names.yml" in f for f in got), str(got))

    def expression(t: Path) -> None:
        p = t / "release.yml"
        p.write_text(p.read_text().replace("    environment: release\n", "    environment: ${{ inputs.target }}\n"))

    got = variant(expression)
    expect("V7 red: making release.yml's environment an expression is refused", any("must be the literal" in f for f in got), str(got))

    def other_name(t: Path) -> None:
        p = t / "release.yml"
        p.write_text(p.read_text().replace("    environment: release\n", "    environment: staging\n"))

    got = variant(other_name)
    expect("V7 red: release.yml declaring another environment is refused", any("'staging'" in f for f in got), str(got))

    def none(t: Path) -> None:
        p = t / "release.yml"
        p.write_text(p.read_text().replace("    environment: release\n", ""))

    got = variant(none)
    expect("V7 red: release.yml declaring no environment is refused", any("declares no environment" in f for f in got), str(got))

    def quoted_key(t: Path) -> None:
        p = t / "ci.yml"
        p.write_text(p.read_text().replace("  hygiene:\n    name: Repo hygiene\n", "  hygiene:\n    name: Repo hygiene\n    \"environment\": release\n"))

    got = variant(quoted_key)
    expect("V7 red: a quoted \"environment\": key in another workflow is refused", any("ci.yml" in f and "only release.yml may" in f for f in got), str(got))

    def flow_mapping(t: Path) -> None:
        p = t / "ci.yml"
        p.write_text(p.read_text().replace("  hygiene:\n    name: Repo hygiene\n", "  hygiene:\n    name: Repo hygiene\n    strategy: {environment: release, max-parallel: 1}\n"))

    got = variant(flow_mapping)
    expect("V7 red: an environment inside a flow mapping is refused, as a declaration and not as unreadable YAML", any("ci.yml declares an environment" in f for f in got), str(got))

    def unreadable(t: Path) -> None:
        p = t / "ci.yml"
        p.write_text(p.read_text() + "\njobs2: &anchor\n  x: 1\n")

    got = variant(unreadable)
    expect("V7 red: a workflow the YAML reader cannot read is a finding, not a pass", any("could not be read" in f for f in got), str(got))

    def escaped_key(t: Path) -> None:
        p = t / "ci.yml"
        p.write_text(p.read_text().replace("  hygiene:\n    name: Repo hygiene\n", "  hygiene:\n    name: Repo hygiene\n    \"envir\\u006fnment\": release\n"))

    got = variant(escaped_key)
    expect("V7 red: a quoted key written with an escape (\"envir\\u006fnment\") is unreadable, so refused", any("ci.yml could not be read" in f for f in got), str(got))

    def explicit_key_flow(t: Path) -> None:
        p = t / "ci.yml"
        p.write_text(p.read_text().replace("  hygiene:\n    name: Repo hygiene\n", "  hygiene:\n    name: Repo hygiene\n    strategy: {? environment: release, max-parallel: 1}\n"))

    got = variant(explicit_key_flow)
    expect("V7 red: an explicit `? environment` key in a flow mapping is unreadable, so refused (not read as the key '? environment')", any("ci.yml could not be read" in f for f in got), str(got))

    def explicit_key_block(t: Path) -> None:
        p = t / "ci.yml"
        p.write_text(p.read_text().replace("  hygiene:\n    name: Repo hygiene\n", "  hygiene:\n    name: Repo hygiene\n    ? environment\n    : release\n"))

    got = variant(explicit_key_block)
    expect("V7 red: an explicit key in block form is unreadable too", any("ci.yml could not be read" in f for f in got), str(got))
    for text in ("a: {? apple: 1}\n", "? apple\n: 1\n", "a: {*alias : 1}\n"):
        try:
            load(text)
            ok = False
        except Exception:  # noqa: BLE001
            ok = True
        expect(f"the reader refuses key syntax it does not decode: {text.strip()!r}", ok)

    def mapping_ok(t: Path) -> None:
        p = t / "release.yml"
        p.write_text(p.read_text().replace("    environment: release\n", "    environment:\n      name: release\n"))

    got = variant(mapping_ok)
    expect("V7 green: release.yml's mapping form with the literal name passes", got == [], str(got))

    def commented(t: Path) -> None:
        p = t / "ci.yml"
        p.write_text(p.read_text() + "\n# environment: release is only mentioned here\n")

    got = variant(commented)
    expect("V7 green: a comment that mentions an environment is not a declaration", got == [], str(got))


def case_pull_request_workflow() -> None:
    name = "release-pull-request.yml"
    d = doc(name)
    expect("release-pull-request.yml triggers on pull requests into main", d["on"]["pull_request"]["branches"] == ["main"], str(d["on"]))
    jobs = d["jobs"]
    expect("release-pull-request.yml: the release check applies to release/engrava-v* heads", jobs["release-check"]["if"] == "startsWith(github.head_ref, 'release/engrava-v')")
    expect("release-pull-request.yml: the no-release check applies to every other head", jobs["no-release-check"]["if"] == "!startsWith(github.head_ref, 'release/engrava-v')")
    release_run = jobs["release-check"]["steps"][-1]["run"]
    expect("release-pull-request.yml: the host validator is required in CI", "--host-validator require" in release_run and "--main-ref refs/remotes/origin/main" in release_run, release_run)
    pin = lambda text: re.search(r'CLAUDE_CODE_VERSION: "([^"]+)"', text).group(1)  # noqa: E731
    expect("release-pull-request.yml: the Claude Code pin equals release.yml's", pin((WORKFLOWS / name).read_text()) == pin((WORKFLOWS / "release.yml").read_text()))
    checkout = jobs["release-check"]["steps"][1]
    expect("release-pull-request.yml: it checks out the pull request's head, not the merge ref", checkout["with"]["ref"] == "${{ github.event.pull_request.head.sha }}" and checkout["with"]["fetch-depth"] == "0")
    first = jobs["release-check"]["steps"][0]
    expect("release-pull-request.yml: a release from a fork is refused before anything is checked out",
           first["name"] == "Refuse a release from a fork" and "HEAD_REPO" in first["env"] and "exit 1" in first["run"], str(first))
    expect("release-pull-request.yml: the release check is told the head and base repositories", "--head-repo" in release_run and "--base-repo" in release_run, release_run)
    for job in ("release-check", "no-release-check"):
        confirm = [st for st in jobs[job]["steps"] if st.get("name") == "Confirm the checkout is the event's head"]
        expect(f"release-pull-request.yml: {job} fails if the checkout is not the event's head SHA", len(confirm) == 1 and "$HEAD_SHA" in confirm[0]["run"] and confirm[0]["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}", str(confirm))
    no_release_run = jobs["no-release-check"]["steps"][-1]["run"]
    expect("release-pull-request.yml: the no-release check is told the head and base repositories, and the lane state (closed unless the variable is true)",
           "--head-repo" in no_release_run and "--base-repo" in no_release_run and "--lane-state" in no_release_run and "state=closed" in no_release_run, no_release_run)
    expect("release-pull-request.yml: the lane variable reaches the script through env", "ENGRAVA_PLUGINS_NO_RELEASE_LANE_OPEN" in jobs["no-release-check"]["steps"][-1]["env"]["LANE_OPEN"])
    for job in ("release-check", "no-release-check"):
        last = jobs[job]["steps"][-1]
        expect(f"release-pull-request.yml: {job} hands the pull request's title and body to the check through env, never into the script text",
               last["env"].get("PR_TITLE") == "${{ github.event.pull_request.title }}" and last["env"].get("PR_BODY") == "${{ github.event.pull_request.body }}"
               and '--pr-title="$PR_TITLE"' in last["run"] and '--pr-body="$PR_BODY"' in last["run"] and "github.event.pull_request.title" not in last["run"], str(last))
    expect("release-pull-request.yml: an edited title or body runs the checks again", "edited" in d["on"]["pull_request"]["types"], str(d["on"]))
    expect("release-pull-request.yml: it holds no secret and no write permission", "secrets." not in (WORKFLOWS / name).read_text() and d["permissions"] == {"contents": "read"})


def case_private_name_workflow() -> None:
    name = "private-names.yml"
    text = (WORKFLOWS / name).read_text()
    d = doc(name)
    expect("private-names.yml: pull_request for this repository, pull_request_target for forks", set(d["on"]) == {"pull_request", "pull_request_target"}, str(d["on"]))
    same, fork = d["jobs"]["same-repository"], d["jobs"]["fork"]
    expect("private-names.yml: the same-repository job runs on pull_request only, for a head in this repository",
           same["if"] == "github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository", str(same["if"]))
    expect("private-names.yml: the fork job runs on pull_request_target only, for a head outside this repository",
           fork["if"] == "github.event_name == 'pull_request_target' && github.event.pull_request.head.repo.full_name != github.repository", str(fork["if"]))
    expect("private-names.yml: the required job names are documented in the file", "require BOTH jobs by name" in text and "Scan a pull request from this repository" in text and "Scan a pull request from a fork" in text)
    # the same-repository job
    steps_ = same["steps"]
    base_checkout, head_checkout = steps_[0], steps_[1]
    expect("private-names.yml: the same-repository job checks out the BASE revision (its scanner) into base/",
           base_checkout["with"]["ref"] == "${{ github.event.pull_request.base.sha }}" and base_checkout["with"]["path"] == "base" and base_checkout["with"]["persist-credentials"] == "false", str(base_checkout))
    expect("private-names.yml: ... and the event's head SHA, never the mutable ref, as data into head/ with a full history",
           head_checkout["with"]["ref"] == "${{ github.event.pull_request.head.sha }}" and head_checkout["with"]["path"] == "head" and head_checkout["with"]["fetch-depth"] == "0" and head_checkout["with"]["persist-credentials"] == "false", str(head_checkout))
    confirm = steps_[2]
    expect("private-names.yml: ... and fails if the head checkout is not that SHA", confirm["name"] == "Confirm the head checkout is the event's head" and "$HEAD_SHA" in confirm["run"] and "-C head" in confirm["run"], str(confirm))
    choose = next(st for st in steps_ if st.get("id") == "scanner")
    expect("private-names.yml: the base revision's scanner is the one given the list; the head's runs only when the base has none",
           "base/scripts/scan_private_names.py" in choose["run"] and "head/scripts/scan_private_names.py" in choose["run"]
           and choose["run"].index("base/scripts") < choose["run"].index("head/scripts"), choose["run"])
    for title in ("Scan the title", "Scan the body", "Scan the commits"):
        st = next(x for x in steps_ if x.get("name") == title)
        expect(f"private-names.yml: '{title}' runs the scanner the choice made, nothing else from the head", st["env"]["SCANNER"] == "${{ steps.scanner.outputs.path }}" and '"$SCANNER"' in st["run"], str(st))
    commits = next(st for st in steps_ if st.get("name") == "Scan the commits")
    expect("private-names.yml: the commits of base..head are read from head/ as data, exemptions from the revision the choice named, never the info file",
           "--repo head" in commits["run"] and '--exemptions-rev "$EXEMPTIONS_REV"' in commits["run"] and "--no-info-exemptions" in commits["run"] and '"${BASE_SHA}..${HEAD_SHA}"' in commits["run"]
           and commits["env"]["EXEMPTIONS_REV"] == "${{ steps.scanner.outputs.exemptions }}", str(commits))
    base_branch, _, rest = choose["run"].partition("elif")
    bootstrap_branch, _, other_branch = rest.partition("\n          else") if "\n          else" in rest else rest.partition("\nelse")
    expect("private-names.yml: with a base scanner exemptions come from the BASE sha only",
           'exemptions=$BASE_SHA' in base_branch and "HEAD_SHA" not in base_branch.replace("exemptions=$BASE_SHA", ""), base_branch)
    expect("private-names.yml: the head's scanner and exemptions are used only when the base has no scanner AND is the empty tree AND the branch is release/engrava-v0.1.0",
           "4b825dc642cb6eb9a060e54bf8d69288fbee4904" in choose["run"] and '"$HEAD_REF" = "release/engrava-v0.1.0"' in bootstrap_branch
           and "rev-parse" in bootstrap_branch and "empty_tree" in bootstrap_branch
           and "exemptions=$HEAD_SHA" in bootstrap_branch and "path=head/scripts/scan_private_names.py" in bootstrap_branch, bootstrap_branch)
    expect("private-names.yml: with no base scanner and any other pull request the job FAILS before the list is written",
           "exit 1" in other_branch and "::error::" in other_branch and "exemptions=" not in other_branch and "path=" not in other_branch, other_branch)
    write_idx = [i for i, st in enumerate(steps_) if st.get("name") == "Write the list"][0]
    choose_idx = [i for i, st in enumerate(steps_) if st.get("id") == "scanner"][0]
    expect("private-names.yml: the scanner is chosen (or the job fails) before the list is written", choose_idx < write_idx, f"{choose_idx} {write_idx}")
    expect("private-names.yml: the head branch reaches the script through env", choose["env"]["HEAD_REF"] == "${{ github.head_ref }}", str(choose["env"]))
    expect("private-names.yml: the same-repository job never fetches a mutable ref", "refs/pull" not in text and "git fetch" not in text)
    # the fork job
    fork_uses = [st["uses"].split("@")[0] for st in fork["steps"] if "uses" in st]
    expect("private-names.yml: the fork job uses only checkout", fork_uses == ["actions/checkout"], str(fork_uses))
    fork_checkout = fork["steps"][0]
    expect("private-names.yml: the fork job's checkout names no ref, so it is the base repository's own code", "ref" not in fork_checkout["with"] and fork_checkout["with"]["persist-credentials"] == "false", str(fork_checkout))
    fork_runs = "\n".join(st["run"] for st in fork["steps"] if "run" in st)
    executed = sorted(set(re.findall(r"python3 (\S+)", fork_runs)))
    expect("private-names.yml: the fork job runs only scripts/scan_private_names.py from the base checkout", executed == ["scripts/scan_private_names.py"], str(executed))
    banned = [w for w in ("npm ", "pip ", "make ", "bash scripts", "./scripts", "git checkout", "git switch", "git merge", "git rebase", "git fetch", "head.sha", "head.ref") if w in fork_runs]
    expect("private-names.yml: the fork job never checks out, fetches, builds or installs the pull request's code", not banned, str(banned))
    look = next(st for st in fork["steps"] if st.get("id") == "scanner")
    expect("private-names.yml: the fork job FAILS (does not succeed) when the base has no scanner", "exit 1" in look["run"] and "does not pass" in look["run"], look["run"])
    expect("private-names.yml: the file's comment no longer calls a missing scanner a skip", "skipped when the base has none" not in text and "FAILS when the base has no scanner" in text)
    expect("private-names.yml: the fork job reads the title and the body only, through env",
           next(st for st in fork["steps"] if st.get("name") == "Scan the title")["env"]["PR_TITLE"] == "${{ github.event.pull_request.title }}"
           and next(st for st in fork["steps"] if st.get("name") == "Scan the body")["env"]["PR_BODY"] == "${{ github.event.pull_request.body }}"
           and "scan_private_names.py commits" not in fork_runs, "")
    stray = [m for script in runs(name) for m in re.findall(r"\$\{\{[^}]*\}\}", script)]
    expect("private-names.yml: no `${{ }}` expression reaches a run script (everything goes through env)", not stray, str(stray))
    expect("private-names.yml: the list comes from a repository secret", "secrets.PRIVATE_NAMES_LIST" in text)
    expect("private-names.yml: top-level permissions are exactly contents: read", d["permissions"] == {"contents": "read"})


def case_full_main_ref() -> None:
    abbreviation = re.compile(r"(?<!refs/remotes/)(?<![\w/])origin/main")
    bad = {p.name: abbreviation.findall("\n".join(runs(p.name))) for p in WORKFLOWS.glob("*.yml") if abbreviation.search("\n".join(runs(p.name)))}
    expect("no workflow passes the abbreviation origin/main (an ordinary tag of that name would shadow the branch)", not bad, str(bad))
    makefile = (SCRIPTS.parent / "Makefile").read_text()
    code_lines = [line for line in makefile.splitlines() if not line.lstrip().startswith("#") and abbreviation.search(line)]
    expect("the Makefile's base is a full ref", not code_lines, str(code_lines))
    expect("the workflows pass refs/remotes/origin/main to every script that takes a base",
           all("refs/remotes/origin/main" in "\n".join(runs(n)) for n in ("release-pull-request.yml", "release.yml", "release-tag-audit.yml")), "")


def case_bootstrap_exemption_wording() -> None:
    """The one exemption read from a pull request's head is cited as the rule
    states it, the first release pull request's, and nothing broader."""
    rule = "the first release pull request, whose base is the empty root, reads exemptions from its own head, which the Owner reviews whole before the merge"
    for where, text in (("private-names.yml", (WORKFLOWS / "private-names.yml").read_text()), ("test_bootstrap_scan.py", (HERE / "test_bootstrap_scan.py").read_text())):
        flat = " ".join(line.strip().lstrip("#").strip() for line in text.splitlines())
        expect(f"{where} cites the first release pull request's exemption from its own head, as the rule states it", rule in flat, flat[:400])
        expect(f"{where} gives no broader reason for reading the head's exemptions", "adds no trust" not in flat, "")


def case_fork_guard() -> None:
    name = "fork-guard.yml"
    text = (WORKFLOWS / name).read_text()
    d = doc(name)
    expect("fork-guard.yml runs on pull_request_target into main, so the workflow is the base branch's", set(d["on"]) == {"pull_request_target"} and d["on"]["pull_request_target"]["branches"] == ["main"], str(d["on"]))
    job = d["jobs"]["refuse-fork"]
    expect("fork-guard.yml: the required check is named 'Refuse a pull request from a fork'", job["name"] == "Refuse a pull request from a fork", job["name"])
    expect("fork-guard.yml: it checks nothing out, uses no action and holds no permission or secret",
           all("uses" not in st for st in job["steps"]) and d["permissions"] == {} and "secrets." not in text, str(job))
    step_ = job["steps"][0]
    expect("fork-guard.yml: it compares the event's head repository with the base repository and fails when they differ",
           step_["env"]["HEAD_REPO"] == "${{ github.event.pull_request.head.repo.full_name }}" and step_["env"]["BASE_REPO"] == "${{ github.repository }}"
           and '"$HEAD_REPO" != "$BASE_REPO"' in step_["run"] and "exit 1" in step_["run"], str(step_))
    expect("fork-guard.yml: the file names it as the check branch protection requires for both lanes", "both lanes" in text and "Refuse a pull request from a fork" in text)
    header = " ".join(line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("#"))
    expect("fork-guard.yml: the file says the check is required only once the first release pull request has merged, because that pull request's empty base holds no workflow",
           "once the first release pull request has merged" in header and "holds no workflow" in header and "not required before then" in header, header)
    contributing = " ".join((WORKFLOWS.parent.parent / "CONTRIBUTING.md").read_text().split())
    expect("CONTRIBUTING says the same: required once the first release pull request has merged, and why",
           "required once the first release pull request has merged" in contributing and "holds no workflow" in contributing, "")
    for where, said in (("fork-guard.yml", header), ("CONTRIBUTING", contributing)):
        expect(f"{where}: a required check is matched by name, so fork workflows do not run while private, wait for the Owner's approval once public, and the Owner merges no fork pull request",
               "matched by its name" in said and "while the repository is private, workflows do not run for pull requests from forks" in said
               and "waits for the Owner's approval" in said and "the Owner merges no pull request from a fork" in said, said)
    expect("the head-executed checkers keep their own refusal as a second line", "--head-repo" in doc("release-pull-request.yml")["jobs"]["release-check"]["steps"][-1]["run"] and "--head-repo" in doc("release-pull-request.yml")["jobs"]["no-release-check"]["steps"][-1]["run"])


def case_other_workflows() -> None:
    audit = doc("release-tag-audit.yml")
    expect("release-tag-audit.yml runs after each release run, daily and on dispatch", audit["on"]["workflow_run"]["workflows"] == ["Release"] and "schedule" in audit["on"] and "workflow_dispatch" in audit["on"], str(audit["on"]))
    guard = (WORKFLOWS / "branch-name-guard.yml").read_text()
    staging = re.search(r"STAGING='([^']+)'", guard).group(1)
    ok = [b for b in ("release/engrava-v0.1.0", "release/engrava-v10.20.30") if re.match(staging, b)]
    bad = [b for b in ("release/v0.2.0", "hotfix/v1.0.0", "release/other-v0.2.0", "release/engrava-v0.1", "release/engrava-v0.1.0-rc.1") if re.match(staging, b)]
    expect("branch-name-guard.yml admits release/engrava-vX.Y.Z and no other release or hotfix shape", len(ok) == 2 and not bad, f"{ok} {bad}")
    script = (SCRIPTS / "check_branch_name.sh").read_text()
    same = all(re.search(rf"{var}='([^']+)'", script).group(1) == re.search(rf"{var}='([^']+)'", guard).group(1) for var in ("KEBAB", "STAGING"))
    expect("scripts/check_branch_name.sh holds the same two shapes as the workflow", same)
    for branch, want in (("docs/install-line", 0), ("release/engrava-v0.1.0", 0), ("release/v0.1.0", 1), ("Feature/x", 1), ("docs/" + "a" * 50, 1)):
        got = subprocess.run(["bash", str(SCRIPTS / "check_branch_name.sh"), branch], capture_output=True, text=True).returncode
        expect(f"check_branch_name.sh {'accepts' if want == 0 else 'refuses'} {branch[:30]}", got == want, str(got))
    check_line = next(line for line in (SCRIPTS.parent / "Makefile").read_text().splitlines() if line.startswith("check:"))
    expect("make check runs the workflow-environment check", "workflow-environments" in check_line.split(), check_line)
    gone = [w for w in ("release-version-guard.yml", "bump-state-guard.yml") if (WORKFLOWS / w).exists()]
    expect("the workflows that described pull requests into release/* or pushing tags are gone", not gone, str(gone))
    stale = [p.name for p in WORKFLOWS.glob("*.yml") if re.search(r"release/\*\*|branches:.*release", p.read_text())]
    expect("no workflow triggers on release/* branches", not stale, str(stale))


def case_release_head_scan() -> None:
    """Run the release workflow's scan step itself, its shell script as the file
    holds it, on fixtures: a hit in the head commit of main fails it, a clean
    head passes, the first release takes the commit's own scanner and
    exemptions, and a parent with no scanner that is not the empty root fails."""
    import hashlib
    import os

    script = step("release.yml", "Scan the new head of main for private names")["run"]
    sentinel = "zzsentinel-person"
    line = f"shared-template-line {sentinel}"

    def git(repo: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()

    def repo_with_root(root: Path) -> Path:
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "T"), ("commit.gpgsign", "false")):
            git(repo, "config", key, value)
        git(repo, "commit", "-q", "--allow-empty", "-m", "chore(repo): initialize repository")
        return repo

    def first_release(repo: Path, message: str = "chore(release): 0.1.0") -> str:
        (repo / "scripts").mkdir(exist_ok=True)
        shutil.copy(SCRIPTS / "scan_private_names.py", repo / "scripts" / "scan_private_names.py")
        (repo / ".gitignore").write_text(f"# header\n{line}\n")
        (repo / ".github").mkdir(exist_ok=True)
        (repo / ".github" / "private-name-exemptions.txt").write_text(f"{hashlib.sha256(line.encode()).hexdigest()}  .gitignore\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", message)
        return git(repo, "rev-parse", "HEAD")

    def run_step(repo: Path, sha: str, tmp: Path) -> tuple[int, str]:
        runner = tmp / "runner"
        runner.mkdir(exist_ok=True)
        env = {**os.environ, "GITHUB_SHA": sha, "RUNNER_TEMP": str(runner), "PRIVATE_NAMES_LIST": sentinel}
        result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], cwd=repo, capture_output=True, text=True, env=env)
        return result.returncode, result.stdout + result.stderr

    with tempfile.TemporaryDirectory() as tmp:
        repo = repo_with_root(Path(tmp))
        head = first_release(repo)
        code, out = run_step(repo, head, Path(tmp))
        expect("release.yml scan: the first release (empty root parent) runs its own scanner with its own exemptions, and passes", code == 0 and "empty root" in out, out)
        (repo / "notes.md").write_text("clean\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"docs(repo): a squash message edited to name {sentinel}")
        code, out = run_step(repo, git(repo, "rev-parse", "HEAD"), Path(tmp))
        expect("release.yml scan: a later head whose message carries the sentinel fails, with the parent's scanner", code != 0 and "message" in out and "parent's scanner" in out, out)
        git(repo, "reset", "-q", "--hard", "HEAD~1")
        (repo / "docs").mkdir()
        (repo / "docs" / "note.md").write_text(f"{line}\n")
        (repo / ".github" / "private-name-exemptions.txt").write_text(
            (repo / ".github" / "private-name-exemptions.txt").read_text() + f"{hashlib.sha256(line.encode()).hexdigest()}  docs/note.md\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "docs(repo): add a note and exempt it in the same commit")
        code, out = run_step(repo, git(repo, "rev-parse", "HEAD"), Path(tmp))
        expect("release.yml scan: a later head's own new exemption is not honoured (exemptions come from its parent)", code != 0 and "added content" in out, out)
        git(repo, "reset", "-q", "--hard", "HEAD~1")
        (repo / "notes.md").write_text("clean\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "docs(repo): a clean note")
        code, out = run_step(repo, git(repo, "rev-parse", "HEAD"), Path(tmp))
        expect("release.yml scan: a clean later head passes", code == 0, out)

    with tempfile.TemporaryDirectory() as tmp:
        repo = repo_with_root(Path(tmp))
        (repo / "README.md").write_text("no scanner here\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "docs(repo): a readme")
        head = first_release(repo)
        code, out = run_step(repo, head, Path(tmp))
        expect("release.yml scan: a parent with no scanner that is not the empty root fails", code != 0 and "not the empty root" in out, out)


def case_audit_head_scan() -> None:
    """The daily tag audit also scans the head commit of main (origin/main in
    its checkout) the way release.yml scans each new head: its own job, no
    condition, the parent's scanner and exemptions; a hit fails it."""
    import hashlib
    import os

    audit = doc("release-tag-audit.yml")
    job = audit["jobs"].get("head-scan", {})
    scan = next((s for s in job.get("steps", []) if s.get("name") == "Scan the head of main for private names"), {})
    checkout = next((s for s in job.get("steps", []) if str(s.get("uses", "")).startswith("actions/checkout@")), {})
    expect("release-tag-audit.yml: a job scans the head of main, on every trigger (no condition on the job or the step)",
           bool(scan) and "if" not in job and "if" not in scan, str(job)[:300])
    expect("release-tag-audit.yml: ... with the secret list, the head of origin/main and the parent's scanner",
           "secrets.PRIVATE_NAMES_LIST" in str(scan.get("env")) and "refs/remotes/origin/main" in scan.get("run", "")
           and "--exemptions-rev" in scan.get("run", "") and "GITHUB_SHA" not in scan.get("run", ""), scan.get("run", ""))
    expect("release-tag-audit.yml: ... from a checkout of the whole history", str(checkout.get("with", {}).get("fetch-depth")) == "0", str(checkout))
    script = scan.get("run", "exit 1")
    sentinel = "zzsentinel-person"
    line = f"shared-template-line {sentinel}"

    def git(repo: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()

    def run_step(repo: Path, tmp: Path, listed: str = sentinel) -> tuple[int, str]:
        git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        runner = tmp / "runner"
        runner.mkdir(exist_ok=True)
        env = {name: value for name, value in os.environ.items() if name != "GITHUB_SHA"}
        env.update(RUNNER_TEMP=str(runner), PRIVATE_NAMES_LIST=listed)
        result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], cwd=repo, capture_output=True, text=True, env=env)
        return result.returncode, result.stdout + result.stderr

    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "T"), ("commit.gpgsign", "false")):
            git(repo, "config", key, value)
        git(repo, "commit", "-q", "--allow-empty", "-m", "chore(repo): initialize repository")
        (repo / "scripts").mkdir()
        shutil.copy(SCRIPTS / "scan_private_names.py", repo / "scripts" / "scan_private_names.py")
        (repo / ".gitignore").write_text(f"# header\n{line}\n")
        (repo / ".github").mkdir()
        (repo / ".github" / "private-name-exemptions.txt").write_text(f"{hashlib.sha256(line.encode()).hexdigest()}  .gitignore\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "chore(release): 0.1.0")
        code, out = run_step(repo, Path(tmp))
        expect("release-tag-audit.yml scan: the first release (empty root parent) runs its own scanner and passes", code == 0 and "empty root" in out, out)
        (repo / "notes.md").write_text("clean\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"docs(repo): a squash message edited to name {sentinel}")
        code, out = run_step(repo, Path(tmp))
        expect("release-tag-audit.yml scan: a head of main whose message carries the sentinel fails the audit", code != 0 and "message" in out and "parent's scanner" in out, out)
        git(repo, "reset", "-q", "--hard", "HEAD~1")
        (repo / "notes.md").write_text(f"{sentinel}\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "docs(repo): a note")
        code, out = run_step(repo, Path(tmp))
        expect("release-tag-audit.yml scan: a head of main whose content carries the sentinel fails the audit", code != 0 and "added content" in out, out)
        git(repo, "reset", "-q", "--hard", "HEAD~1")
        (repo / "notes.md").write_text("clean\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "docs(repo): a clean note")
        code, out = run_step(repo, Path(tmp))
        expect("release-tag-audit.yml scan: a clean head of main passes", code == 0, out)
        code, out = run_step(repo, Path(tmp), listed="")
        expect("release-tag-audit.yml scan: with no list configured it fails rather than passing unscanned", code != 0 and "not configured" in out, out)


def case_classifier_checkouts_hold_every_tag() -> None:
    """Every workflow that runs a script that classifies a release checks out
    the whole history with every tag, and says so with
    PLUGIN_RELEASE_TAGS_COMPLETE=1, so its local tags decide whether a release
    tag exists; a checkout without the tags would size a release from none."""
    classifying = ("check_release_pull_request.py", "check_no_release_pull_request.py", "check_bump_state.py",
                   "audit_release_tag.py", "check_release_version.py", "release_prepare.py", "release_missing.py",
                   "make check", "make gate")
    seen = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text()
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        if not any(name in code for name in classifying):
            continue
        seen.append(path.name)
        blocks = re.findall(r"uses: actions/checkout@[^\n]*\n((?:[ \t]+(?:with:|[a-z-]+:)[^\n]*\n)*)", code)
        expect(f"{path.name}: runs the classifier, and every checkout fetches the whole history with every tag",
               bool(blocks) and all("fetch-depth: 0" in b and "fetch-tags: true" in b for b in blocks), str(blocks))
        expect(f"{path.name}: ... and declares its tags complete for the whole workflow",
               re.search(r"^env:\n(?:[ \t]+[^\n]*\n)*?  PLUGIN_RELEASE_TAGS_COMPLETE: \"1\"\n", code, re.MULTILINE) is not None, "")
    expect("the workflows that classify are the release, release pull request and tag audit ones",
           seen == ["release-pull-request.yml", "release-tag-audit.yml", "release.yml"], str(seen))
    for path in sorted(WORKFLOWS.glob("*.yml")):
        if path.name not in seen:
            expect(f"{path.name}: classifies nothing, so it does not declare tags complete", "PLUGIN_RELEASE_TAGS_COMPLETE" not in path.read_text(), "")


def case_agent_instructions() -> None:
    """The instructions for coding agents describe the no-release lane as
    CONTRIBUTING.md does, and point there: its commit types, that a tracked
    attribute on an installed file counts as what users install, and that the
    lane opens only after the first release has been installed and checked."""
    root = SCRIPTS.parent
    for rel in ("AGENTS.md", ".cursorrules", ".github/copilot-instructions.md"):
        text = " ".join((root / rel).read_text().split())
        expect(f"{rel}: names the no-release lane and points to CONTRIBUTING.md's \"Branches and pull requests\"",
               "no-release lane" in text and '"Branches and pull requests" in `CONTRIBUTING.md`' in text, "")
        expect(f"{rel}: names the lane's commit types, the attribute rule and when the lane opens",
               all(f"`{t}`" in text for t in ("ci", "docs", "chore", "test", "build", "refactor", "style"))
               and "`.gitattributes`" in text and "installed file counts as a change to what users install" in text
               and "only once the first release has been installed and checked" in text, "")
        expect(f"{rel}: no longer says such a change opens an ordinary pull request", "opens an ordinary pull request" not in text, "")


def main() -> int:
    case_every_workflow_parses_and_its_shell_is_valid()
    case_release_workflow()
    case_release_head_scan()
    case_audit_head_scan()
    case_environment_check()
    case_pull_request_workflow()
    case_private_name_workflow()
    case_fork_guard()
    case_bootstrap_exemption_wording()
    case_full_main_ref()
    case_other_workflows()
    case_classifier_checkouts_hold_every_tag()
    case_agent_instructions()
    if FAILURES:
        print(f"✗ workflow definitions: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("✓ workflow definitions: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
