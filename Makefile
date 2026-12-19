# Gate and worktree entry points installed by `tk align --fix makefile`.
# The gate itself is `tk gate`: languages are detected from the tracked files
# and each stage family (format, lint, types, docs, security, tests at 100%
# coverage, dead code, audit, e2e) runs with the tools of the detected
# language. Replace one stage with your own recipe by declaring a target
# gate-<category> (format, lint, types, docs, security, tests, deadcode,
# audit, e2e): tk gate then runs it instead of its default.
TK ?= tk

.PHONY: gate check format install-toolchain wt-create wt-destroy wt-prune wt-list

gate check:
	$(TK) gate

install-toolchain:
	$(TK) gate --install

# Parallel work: one linked worktree per ticket branch, next to the checkout.
# BRANCH must be an existing branch (<kind>/<id>[-slug]); nothing is forced.
wt-create:
	@test -n "$(BRANCH)" || { echo "usage: make wt-create BRANCH=<existing branch>"; exit 1; }
	git worktree add "$(CURDIR)/../$(notdir $(CURDIR))-$(subst /,-,$(BRANCH))" "$(BRANCH)"

wt-destroy:
	@test -n "$(BRANCH)" || { echo "usage: make wt-destroy BRANCH=<branch>"; exit 1; }
	git worktree remove "$(CURDIR)/../$(notdir $(CURDIR))-$(subst /,-,$(BRANCH))"

wt-prune:
	git worktree prune

wt-list:
	git worktree list

# C, C++ and Kotlin: tk gate has no built-in stage for these languages, and the
# only sources of this repository in them are the L9 tests of the input paths.
# Every stage runs that suite: it compiles the C and C++ against the pinned
# upstream sources with -Wall -Wextra -Werror and runs the Kotlin checks with
# the tree's kotlinc (or says NOT RUN when no tree is present, as CI does).
gate-lint-c gate-tests-c gate-lint-c++ gate-tests-c++ gate-lint-kotlin gate-tests-kotlin:
	bash tests/l9/test.sh
