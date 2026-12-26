# Canonical entry points for this repository. Agents and contributors call
# these targets rather than copying commands out of the documentation.
.PHONY: workflow-environments help install check test gate hooks-active release-prepare release-check no-release-check \
	branch-name commit-grammar private-names bump-state-check breaking-change-marker \
	marketplace-version-guard plugin-validate hygiene readme-range-check \
	release-version-guard bump-state-guard readme-range-consistency pre-push-hook release-tag-audit \
	classifier release-prepare-test release-check-test no-release-check-test release-tag-test \
	pr-text-test workflows-test commit-msg-chain hooks-active-test release-missing-test hygiene-test bootstrap-scan-test session-start-hook-test

BLUE  := \033[0;34m
GREEN := \033[0;32m
RESET := \033[0m

# The ref a branch is measured against: refs/remotes/origin/main when this clone has it,
# else main. Override with `make check MAIN=<ref>`.
MAIN ?= $(shell git rev-parse --verify --quiet refs/remotes/origin/main >/dev/null && echo refs/remotes/origin/main || echo refs/heads/main)
UNIT := plugins/engrava
BRANCH := $(shell git rev-parse --abbrev-ref HEAD)

help:
	@echo ""
	@echo "$(BLUE)engrava-plugins$(RESET)"
	@echo ""
	@echo "  install          Install this repository's git hooks into the git directory + install commitlint"
	@echo "  check            The local gate, run before each squash into a staging branch and before a push:"
	@echo "                   hooks, branch name, commit grammar, hygiene, README range, marketplace,"
	@echo "                   host validator, bump-state, private names, and on a release/engrava-v* branch"
	@echo "                   the release check (NO_RELEASE_LANE=1 runs the no-release check on any other"
	@echo "                   branch; a push of such a branch from a maintainer's clone runs it anyway)"
	@echo "  test             Every fixture-based test suite"
	@echo "  gate             check + test (what CI runs)"
	@echo "  release-prepare  On a release/engrava-v* branch: write the version and the notes, commit them"
	@echo "  release-check    The release pull-request check, on the current branch"
	@echo "  no-release-check The no-release pull-request check, on the current branch"
	@echo "  hooks-active     Confirm core.hooksPath and the private-name list are actually wired"
	@echo ""

# There is nothing to pip-install here: the repository carries no package.
# What `install` does is copy the hooks, with the scripts they run, into the
# clone's git directory and point core.hooksPath there, and put commitlint where
# the hook can find it. Run it from the primary checkout -- the script refuses to
# run from a linked worktree, and says why.
install:
	@bash scripts/install_hooks.sh

# core.hooksPath has gone silently unset in this repository family before, and a
# hook that has quietly stopped running is worse than no hook at all: the
# absence of failures reads as a pass. In a maintainer's clone this also fails
# when the private-name list is not configured.
hooks-active:
	@bash scripts/check_hooks_active.sh

branch-name:
	@bash scripts/check_branch_name.sh

commit-grammar:
	@bash scripts/check_commit_grammar.sh $(MAIN)

private-names:
	@bash scripts/check_private_names_local.sh $(MAIN)

# The `!` / `BREAKING CHANGE:` rule in .commitlintrc.js, run through the real
# commitlint binary on every refusal and acceptance shape.
breaking-change-marker:
	@bash scripts/check_breaking_change_marker.sh

# Fail if any marketplace entry, or the marketplace manifest itself, carries a
# `version` key: plugin.json is the sole declaration of a bundle's version.
marketplace-version-guard:
	@python3 scripts/check_marketplace_no_version.py

# Local-only in this form: it skips loudly when the `claude` CLI is not on PATH.
# The release pull-request check runs it from a pinned Claude Code version.
plugin-validate:
	@if command -v claude >/dev/null 2>&1; then \
		echo "$(BLUE)>> claude plugin validate --strict .$(RESET)"; \
		claude plugin validate --strict . && \
		echo "$(BLUE)>> claude plugin validate --strict $(UNIT)$(RESET)" && \
		claude plugin validate --strict $(UNIT); \
	else \
		echo "$(BLUE)>> claude plugin validate skipped: the 'claude' CLI is not on PATH$(RESET)"; \
	fi

hygiene:
	@python3 scripts/check_repo_hygiene.py

# The working tree, not the last commit: `make check` runs BEFORE a commit.
readme-range-check:
	@python3 scripts/check_readme_range_consistency.py verify $(UNIT) --working-tree

# Unmarked breaking changes since the newest release tag, over the commits that
# survive revert cancellation.
bump-state-check:
	@python3 scripts/check_bump_state.py verify $(UNIT) --main-ref $(MAIN)

# The release pull-request check, and the no-release one. `check` runs the
# first on a release/engrava-v* branch, and the second when NO_RELEASE_LANE=1
# says this branch is going to main through its own pull request. Without it,
# the pre-push hook still runs the no-release check on every push of a branch
# that is not a staging branch (from a maintainer's clone), so forgetting the
# flag publishes nothing.
release-check:
	@python3 scripts/check_release_pull_request.py --main-ref $(MAIN)

# The lane state is the repository variable ENGRAVA_PLUGINS_NO_RELEASE_LANE_OPEN
# (exactly 'true' opens it; unset or any other value is closed, as on the
# server). The check reads it through `gh` for the repository the origin remote
# names; a missing `gh`, or any failure other than an unset variable, refuses
# with a message.
no-release-check:
	@python3 scripts/check_no_release_pull_request.py --main-ref $(MAIN) --lane-state from-gh

# A workflow that declares an environment other than release.yml's, or cannot be read.
workflow-environments:
	@python3 scripts/check_workflow_environments.py

# Compute the version, write it and the notes, commit them as the branch's last
# commit. See scripts/release_prepare.py.
release-prepare:
	@python3 scripts/release_prepare.py --main-ref $(MAIN)

# The local gate. It does not run the test suites (`make test`): it checks the
# branch in front of you, with every check that needs no GitHub.
check: hooks-active branch-name commit-grammar workflow-environments breaking-change-marker marketplace-version-guard plugin-validate hygiene readme-range-check bump-state-check private-names
	@if echo "$(BRANCH)" | grep -Eq '^release/engrava-v[0-9]+\.[0-9]+\.[0-9]+$$'; then \
		echo "$(BLUE)>> release check ($(BRANCH))$(RESET)"; \
		python3 scripts/check_release_pull_request.py --main-ref $(MAIN) || exit 1; \
	elif [ "$(NO_RELEASE_LANE)" = "1" ]; then \
		echo "$(BLUE)>> no-release check (not a staging branch)$(RESET)"; \
		$(MAKE) --no-print-directory no-release-check || exit 1; \
	else \
		echo "$(BLUE)>> not a staging branch: no release check here; a push of this branch runs the no-release check (NO_RELEASE_LANE=1 runs it now)$(RESET)"; \
	fi
	@echo "$(GREEN)>> check PASSED$(RESET)"

# --- the test suites ---------------------------------------------------------
# Each target runs the FIXTURE-BASED TEST SUITE of one script or hook: disposable
# git repositories the test builds itself, never this checkout's history.

release-version-guard:
	@python3 scripts/tests/test_release_version_guard.py

bump-state-guard:
	@python3 scripts/tests/test_bump_state_guard.py

readme-range-consistency:
	@python3 scripts/tests/test_readme_range_consistency.py

classifier:
	@python3 scripts/tests/test_release_classifier.py

release-prepare-test:
	@python3 scripts/tests/test_release_prepare.py

release-check-test:
	@python3 scripts/tests/test_release_pull_request_check.py

no-release-check-test:
	@python3 scripts/tests/test_no_release_pull_request_check.py

release-tag-test:
	@python3 scripts/tests/test_release_tag_plan.py

release-missing-test:
	@python3 scripts/tests/test_release_missing.py

hygiene-test:
	@python3 scripts/tests/test_repo_hygiene.py

bootstrap-scan-test:
	@python3 scripts/tests/test_bootstrap_scan.py

release-tag-audit:
	@python3 scripts/tests/test_audit_release_tag.py

# The bundle's SessionStart hook, as shipped (not a fixture): the real hooks.json
# and note must pass, run from a copy of the bundle in a directory with a space in
# its name, and each broken copy must fail for its own reason.
session-start-hook-test:
	@python3 scripts/tests/test_session_start_hook.py

# .githooks/pre-push against a REAL disposable working repo + bare remote and
# real `git push` attempts: refused for a release tag, refused for a private
# name in a message, an author, a committer or added content.
pre-push-hook:
	@python3 scripts/tests/test_pre_push_release_guard.py

commit-msg-chain:
	@python3 scripts/tests/test_commit_msg_guard_chain.py

hooks-active-test:
	@python3 scripts/tests/test_hooks_active.py

pr-text-test:
	@python3 scripts/tests/test_open_pull_request.py

workflows-test:
	@python3 scripts/tests/test_workflow_definitions.py

test: release-version-guard bump-state-guard readme-range-consistency classifier \
	release-prepare-test release-check-test no-release-check-test release-tag-test release-missing-test hygiene-test bootstrap-scan-test release-tag-audit session-start-hook-test \
	pre-push-hook commit-msg-chain hooks-active-test pr-text-test workflows-test
	@echo "$(GREEN)>> test PASSED$(RESET)"

# What CI runs: the local gate and every suite.
gate: check test
	@echo "$(GREEN)>> gate PASSED$(RESET)"
