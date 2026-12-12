# Canonical entry points for this repository. Agents and contributors call
# these targets rather than copying commands out of the documentation.
.PHONY: help install gate hooks-active breaking-change-marker marketplace-version-guard plugin-validate release-version-guard bump-state-guard readme-range-consistency pre-push-hook release-tag-audit check

BLUE  := \033[0;34m
GREEN := \033[0;32m
RESET := \033[0m

help:
	@echo ""
	@echo "$(BLUE)engrava-plugins$(RESET)"
	@echo ""
	@echo "  install       Wire this repository's git hooks + install commitlint"
	@echo "  gate          Static gate: hooks wired + repo hygiene + version guard tests (fast)"
	@echo "  check         Alias for gate — this repository has no test suite"
	@echo "  hooks-active  Confirm core.hooksPath is actually wired"
	@echo "  breaking-change-marker  Prove the !/BREAKING CHANGE: footer rule refuses"
	@echo "  marketplace-version-guard  Refuse a 'version' key in the marketplace manifest"
	@echo "  plugin-validate  Run 'claude plugin validate --strict' if the CLI is installed"
	@echo "  release-version-guard  Prove the release-version guard's fixtures refuse/accept correctly"
	@echo "  bump-state-guard  Prove the bump-state guard's fixtures refuse/accept correctly"
	@echo "  readme-range-consistency  Prove the README-range guard's fixtures refuse/accept correctly"
	@echo "  pre-push-hook  Prove .githooks/pre-push actually refuses an invalid release push"
	@echo "  release-tag-audit  Prove the CI-only post-push tag audit resolves and refuses correctly"
	@echo ""

# There is nothing to pip-install here: the repository carries no package.
# What `install` does is wire the commit-msg hook and put commitlint where the
# hook can find it. Run it from the primary checkout — the script refuses to
# run from a linked worktree, and says why.
install:
	@bash scripts/install_hooks.sh

# core.hooksPath has gone silently unset in this repository family before, and a
# hook that has quietly stopped running is worse than no hook at all: the
# absence of failures reads as a pass.
hooks-active:
	@bash scripts/check_hooks_active.sh

# The commitlint config's "breaking-change-marker-consistency" plugin rule
# enforces the CLAUDE.md biconditional (`!` iff a `BREAKING CHANGE:` footer).
# commitlint.yml in CI only lints the commits a PR actually contains, so it
# would never exercise the one-sided refusal cases unless a PR happened to
# write one. This runs both refusals (and both compliant shapes, and the
# ignored `revert:` case) through the real commitlint binary, so a regression
# is caught here before it ever reaches CI.
breaking-change-marker:
	@bash scripts/check_breaking_change_marker.sh

# Fail if any marketplace entry -- or the marketplace manifest itself --
# carries a `version` key. Plain JSON reading, no external dependency, so it
# runs in CI unchanged (see ci.yml). `claude plugin validate --strict` only
# reports a *divergent* entry version; an entry that merely duplicates
# plugin.json's version passes it with no warning, which is the case this
# guard exists to catch. See scripts/check_marketplace_no_version.py.
marketplace-version-guard:
	@python3 scripts/check_marketplace_no_version.py

# Local-only, and deliberately not part of what CI runs: CI does not install
# the Claude Code CLI (see ci.yml), so this skips loudly with a message
# instead of failing when `claude` is not on PATH. A contributor without the
# CLI still gets a passing `make gate`.
plugin-validate:
	@if command -v claude >/dev/null 2>&1; then \
		echo "$(BLUE)>> claude plugin validate --strict .$(RESET)"; \
		claude plugin validate --strict . && \
		echo "$(BLUE)>> claude plugin validate --strict plugins/engrava$(RESET)" && \
		claude plugin validate --strict plugins/engrava; \
	else \
		echo "$(BLUE)>> claude plugin validate skipped: the 'claude' CLI is not on PATH$(RESET)"; \
	fi

# The two version guards required before any bundle is released
# (release-version: ordering + magnitude; bump-state: unmarked breaking
# changes). Each target here runs that guard's FIXTURE-BASED TEST SUITE --
# disposable, throwaway git repositories the test script builds itself -- not
# a live assertion against this checkout. A live release check is a
# deliberate, external act (see check_release_version.py's module docstring
# and .github/workflows/release-version-guard.yml), never something an
# ordinary commit or `make gate` run triggers against the real repository.
release-version-guard:
	@python3 scripts/tests/test_release_version_guard.py

bump-state-guard:
	@python3 scripts/tests/test_bump_state_guard.py

# A restatement of the Engrava version line -- in a bundle's README chief
# among its tracked files -- must not contradict .mcp.json's own dependency
# specifier (see check_readme_range_consistency.py's module docstring for
# the exact recognition rules). This target runs the check's FIXTURE-BASED
# TEST SUITE; `gate` below also runs it against this checkout's OWN
# plugins/engrava, in --working-tree mode -- the unit's current TRACKED,
# git-indexable snapshot (the index plus any unstaged edits, layered on
# HEAD; see check_readme_range_consistency.py's _resolve_working_tree_ref
# for what that does and does not capture), since `make gate` runs BEFORE
# a commit and a gate that only ever sees the last commit would bless the
# very edit a contributor is about to make. CI runs the same script in its
# default, committed-ref mode instead (see ci.yml) -- there, "the last
# commit" and "the current index" are the same thing anyway, and a
# ref-based check is what a later audit of a specific commit needs.
readme-range-consistency:
	@python3 scripts/tests/test_readme_range_consistency.py

# .githooks/pre-push is what actually couples the release-version guard to a
# release (see that hook's own header, and check_release_version.py's "CI
# wiring, and what actually enforces this guard"). This proves it against a
# REAL, disposable working repo + bare remote and real `git push` attempts --
# not by reading the hook's source and asserting it looks right. This also
# proves the hook's MANDATORY `claude plugin validate --strict` step (see
# the hook's own header, point 4): refused when the CLI is absent from
# PATH, and refused for each of six manifest shapes that are valid JSON but
# not a shape the host itself accepts -- the six-shape cases are skipped,
# loudly, on a machine without the CLI installed.
pre-push-hook:
	@python3 scripts/tests/test_pre_push_release_guard.py

# scripts/audit_release_tag.py is the CI-only DETECTION job (see
# .github/workflows/release-tag-audit.yml and that script's own header) that
# runs after a release tag has already reached the remote -- it cannot
# prevent anything, only make a bad one visible in CI. This proves its
# fixture-based test suite, the same way the other guards' suites are
# proven.
release-tag-audit:
	@python3 scripts/tests/test_audit_release_tag.py

# Fast static gate. Mirrors ci.yml's job and additionally confirms the local
# commit-msg hook is still wired, since that hook is this repository's only
# defence for the message of a commit a local squash merge creates, and runs
# claude plugin validate locally when available.
gate: hooks-active breaking-change-marker marketplace-version-guard plugin-validate release-version-guard bump-state-guard readme-range-consistency pre-push-hook release-tag-audit
	@echo "$(BLUE)>> Repo hygiene$(RESET)"
	@python3 scripts/check_repo_hygiene.py
	@echo "$(BLUE)>> README range consistency (working tree)$(RESET)"
	@python3 scripts/check_readme_range_consistency.py verify plugins/engrava --working-tree
	@echo "$(GREEN)>> gate PASSED$(RESET)"

# This repository has no test suite to add on top of the static gate, so
# `check` and `gate` are deliberately the same thing. The alias exists because
# `make check` is the portfolio-wide habit.
check: gate
