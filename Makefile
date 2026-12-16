# Author: DawsonLin
# Email: lin_dongsen@126.com
# Created: 2026-11-26
# Purpose: Unified build, test, package and install entry points for the
# failover coordinator.
#
# Bytecode and coverage output go to .tmp so the source tree stays clean.
#
# The package is assembled from an explicit allowlist, never from a copy of the
# working tree. `config/failover.env` holds the shared secret, so a tree copy
# would publish it inside the .deb. Every file that ships is named below, and
# `verify-package` proves the result.

SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c

PROJECT_DIR := $(CURDIR)
TMP_DIR := $(PROJECT_DIR)/.tmp
PYCACHE := $(TMP_DIR)/pycache
COVERAGE_FILE := $(TMP_DIR)/.coverage

PACKAGE := topsailai-weixin-failover

# ---- Version contract -------------------------------------------------------
# VERSION at the repository root is the single source of truth for the product
# version. It holds the base version only, for example 0.1.0, and it does not
# move during development; only a release changes it.
BASE_VERSION := $(shell cat VERSION 2>/dev/null || echo "0.0.0")

# Development build version: <base>-0.dev<commit-timestamp>.<short-commit>
# The timestamp comes from the commit, not from the build clock, so one commit
# produces one version on every machine and a clock step cannot invert the
# ordering. The revision starts with '0' so a development build sorts below its
# own release, whose revision starts with a non-zero digit.
COMMIT_TS := $(shell TZ=UTC git log -1 --format=%cd --date=format:%Y%m%d%H%M%S 2>/dev/null || echo "00000000000000")
COMMIT_SHORT := $(shell git rev-parse --short HEAD 2>/dev/null || echo "unknown")
DEV_VERSION := $(BASE_VERSION)-0.dev$(COMMIT_TS).$(COMMIT_SHORT)

# Release version: <base>-<revision>, revision defaults to 1.
REVISION ?= 1

ARCH := all
INSTALL_DIR := /opt/$(PACKAGE)

DIST_DIR := $(PROJECT_DIR)/dist
STAGE_DIR := $(TMP_DIR)/deb
STAGE_ROOT := $(STAGE_DIR)/$(PACKAGE)

# The deb file name depends on which version is being built.
# `make deb` (development) uses DEV_VERSION; `make release` overrides PKG_VERSION.
PKG_VERSION ?= $(DEV_VERSION)
DEB_FILE := $(DIST_DIR)/$(PACKAGE)_$(PKG_VERSION)_$(ARCH).deb

# Payload: runtime source, the unit templates, the operator installer and the
# configuration template. Tests, the virtual environment, the task ledger and
# the operator configuration stay out.
PAYLOAD_SRC := \
	src/weixin_failover/__init__.py \
	src/weixin_failover/bridge_control.py \
	src/weixin_failover/cli.py \
	src/weixin_failover/config.py \
	src/weixin_failover/coordinator.py \
	src/weixin_failover/heartbeat_sender.py \
	src/weixin_failover/protocol.py \
	src/weixin_failover/reachability.py \
	src/weixin_failover/server.py

PAYLOAD_DEPLOY := \
	deploy/weixin-failover-primary.service \
	deploy/weixin-failover-secondary.service

PAYLOAD_SCRIPTS := \
	scripts/install-service.sh

PAYLOAD_DOCS := \
	docs/Contract.md \
	docs/Deployment.md \
	docs/DEVELOPMENT.md \
	docs/Environment_Variables.md \
	docs/PRD.md

PAYLOAD_DATA := \
	README.md \
	README.zh-TW.md \
	VERSION \
	pyproject.toml \
	uv.lock \
	config/failover.env.example

PAYLOAD := $(PAYLOAD_SRC) $(PAYLOAD_DEPLOY) $(PAYLOAD_SCRIPTS) $(PAYLOAD_DOCS) $(PAYLOAD_DATA)

# Paths that must never appear in the package. Checked by verify-package.
#
# The two lists are matched differently on purpose. A forbidden FILE is matched
# against the whole entry, because a substring test would also reject the
# template `config/failover.env.example`, which must ship. A forbidden DIRECTORY
# is matched as a path prefix, because every file inside it is forbidden.
FORBIDDEN_FILES := \
	config/failover.env

FORBIDDEN_DIRS := \
	.venv/ \
	tests/ \
	.task/ \
	.pytest_cache/ \
	__pycache__/ \
	.git/

.DEFAULT_GOAL := help

.PHONY: help build test coverage package deb verify-package install-primary install-secondary deploy clean sync-check version release release-dry-run archive

help:
	@echo "Targets:"
	@echo "  build              sync dependencies and check every module compiles"
	@echo "  test               run the unit test suite"
	@echo "  coverage           run the unit suite with a coverage report"
	@echo "  package            assemble the .deb tree under .tmp/deb"
	@echo "  deb                development build: $(PACKAGE)_$(DEV_VERSION)_$(ARCH).deb"
	@echo "  verify-package     list the package contents and prove no secret ships"
	@echo "  install-primary    install the primary unit on this host"
	@echo "  install-secondary  install the secondary unit on this host"
	@echo "  deploy             copy the .deb to DEPLOY_HOST and install it"
	@echo "  sync-check         refuse when pyproject.toml version diverges from VERSION"
	@echo "  version            print the version strings this checkout produces"
	@echo "  release            release build: $(PACKAGE)_$(BASE_VERSION)-$(REVISION)_$(ARCH).deb, tag v$(BASE_VERSION), push"
	@echo "  release-dry-run    rehearsal for release: checks and prints, creates nothing"
	@echo "  archive            copy the built package to ARCHIVE_DIR (no default; must be passed)"
	@echo "  clean              remove dist and the temporary folder"

build:
	@echo "[build] syncing dependencies"
	@uv sync --quiet
	@echo "[build] checking modules compile"
	@PYTHONPYCACHEPREFIX=$(PYCACHE) uv run --quiet python -m compileall -q src
	@echo "[build] ok"

test:
	@echo "[test] running the unit suite"
	@PYTHONPYCACHEPREFIX=$(PYCACHE) uv run --quiet pytest --color=no -q tests/unit

coverage:
	@echo "[coverage] running the unit suite with coverage"
	@PYTHONPYCACHEPREFIX=$(PYCACHE) COVERAGE_FILE=$(COVERAGE_FILE) \
		uv run --quiet pytest --color=no -q tests/unit \
		--cov=weixin_failover --cov-report=term-missing

# Assemble the payload plus the Debian control files. The staging tree is
# rebuilt from scratch so a stale file can never survive into a package.
#
# The allowlist is checked against the source tree first: a module added to
# src/weixin_failover/ but forgotten here would ship an incomplete runtime, and
# the failure would appear only after systemd starts the unit.
package:
	@echo "[package] checking the allowlist covers every module"
	@missing="$$(comm -23 \
		<(ls src/weixin_failover/*.py | sort) \
		<(printf '%s\n' $(PAYLOAD_SRC) | sort))"; \
	if [ -n "$$missing" ]; then \
		echo "[package] FAIL: these modules are not in PAYLOAD_SRC:" >&2; \
		printf '  %s\n' $$missing >&2; \
		exit 1; \
	fi; \
	echo "[package] ok: every module is listed"
	@echo "[package] staging $(PACKAGE) $(PKG_VERSION) into $(STAGE_ROOT)"
	@rm -rf "$(STAGE_DIR)"
	@mkdir -p "$(STAGE_ROOT)$(INSTALL_DIR)" "$(STAGE_ROOT)/DEBIAN"
	@for file in $(PAYLOAD); do \
		install -D -m 0644 "$$file" "$(STAGE_ROOT)$(INSTALL_DIR)/$$file"; \
	done
	@for file in $(PAYLOAD_SCRIPTS); do \
		chmod 0755 "$(STAGE_ROOT)$(INSTALL_DIR)/$$file"; \
	done
	@install -m 0644 deploy/deb/control "$(STAGE_ROOT)/DEBIAN/control"
	@install -m 0755 deploy/deb/postinst "$(STAGE_ROOT)/DEBIAN/postinst"
	@install -m 0755 deploy/deb/postrm "$(STAGE_ROOT)/DEBIAN/postrm"
	@sed -i -e "s|__VERSION__|$(PKG_VERSION)|g" -e "s|__ARCH__|$(ARCH)|g" \
		-e "s|__INSTALL_DIR__|$(INSTALL_DIR)|g" "$(STAGE_ROOT)/DEBIAN/control"
	@sed -i -e "s|__INSTALL_DIR__|$(INSTALL_DIR)|g" \
		"$(STAGE_ROOT)/DEBIAN/postinst" \
		"$(STAGE_ROOT)/DEBIAN/postrm"
	@echo "[package] staged $$(find "$(STAGE_ROOT)" -type f | wc -l) files"

deb: package
	@mkdir -p "$(DIST_DIR)"
	@echo "[deb] building $(DEB_FILE)"
	@dpkg-deb --build --root-owner-group "$(STAGE_ROOT)" "$(DEB_FILE)"
	@echo "[deb] $$(du -h "$(DEB_FILE)" | cut -f1) $(DEB_FILE)"

# Three independent proofs: the file list must not contain a runtime, test or
# secret path; the extracted payload must not contain the live secret value; and
# the unit templates must still carry their install-time placeholders, because a
# baked absolute path would make the package unusable on any other host.
verify-package: deb
	@echo "[verify] package contents"
	@dpkg-deb -c "$(DEB_FILE)"
	@echo "[verify] checking forbidden paths"
	@listing="$$(dpkg-deb -c "$(DEB_FILE)" | awk '{print $$6}')"; \
	for path in $(FORBIDDEN_FILES); do \
		if grep -qxF -- "./opt/$(PACKAGE)/$$path" <<< "$$listing"; then \
			echo "[verify] FAIL: $$path is present in the package" >&2; \
			exit 1; \
		fi; \
	done; \
	for dir in $(FORBIDDEN_DIRS); do \
		if grep -qF -- "/$$dir" <<< "$$listing"; then \
			echo "[verify] FAIL: $$dir is present in the package" >&2; \
			exit 1; \
		fi; \
	done; \
	echo "[verify] ok: no runtime, test or credential path is present"
	@echo "[verify] checking the unit templates keep their placeholders"
	@rm -rf "$(TMP_DIR)/verify"; mkdir -p "$(TMP_DIR)/verify"
	@dpkg-deb -x "$(DEB_FILE)" "$(TMP_DIR)/verify"
	@for unit in $(PAYLOAD_DEPLOY); do \
		target="$(TMP_DIR)/verify$(INSTALL_DIR)/$$unit"; \
		for placeholder in __PROJECT_DIR__ __CONFIG_FILE__ __UV__; do \
			if ! grep -q -- "$$placeholder" "$$target"; then \
				echo "[verify] FAIL: $$unit lost $$placeholder" >&2; \
				exit 1; \
			fi; \
		done; \
	done; \
	echo "[verify] ok: both unit templates still resolve at install time"
	@echo "[verify] checking the payload for the live shared secret"
	@if [ -f config/failover.env ]; then \
		secret="$$(sed -n 's/^TOPSAILAI_WEIXIN_FAILOVER_SECRET=//p' config/failover.env | tr -d '"' | head -1)"; \
		if [ -n "$$secret" ]; then \
			if grep -rqF "$$secret" "$(TMP_DIR)/verify$(INSTALL_DIR)"; then \
				echo "[verify] FAIL: the shared secret is present in the package" >&2; \
				exit 1; \
			fi; \
			echo "[verify] ok: the shared secret is absent from the package"; \
		else \
			echo "[verify] skipped: config/failover.env has no secret to compare"; \
		fi; \
	else \
		echo "[verify] skipped: config/failover.env does not exist"; \
	fi
	@echo "[verify] checking the packaged installer is executable"
	@test -x "$(TMP_DIR)/verify$(INSTALL_DIR)/scripts/install-service.sh" \
		|| { echo "[verify] FAIL: install-service.sh is not executable" >&2; exit 1; }
	@echo "[verify] ok: install-service.sh is executable"

install-primary:
	@echo "[install] installing the primary unit"
	@./scripts/install-service.sh primary

install-secondary:
	@echo "[install] installing the secondary unit"
	@./scripts/install-service.sh secondary

# Install on a deployment host. The secret is deliberately not part of this
# target: it is placed out of band, because the package must never carry it.
#
# The host is a parameter, never a hardcoded machine. A project is a shared
# artifact, so one operator's hostname must not be baked into it. Pass the host
# explicitly, for example `make deploy DEPLOY_HOST=myhost`, or set DEPLOY_HOST in
# the environment. The target refuses to run without it instead of guessing.
DEPLOY_HOST ?=

deploy: verify-package
	@if [ -z "$(DEPLOY_HOST)" ]; then \
		echo "[deploy] ERROR: DEPLOY_HOST is not set" >&2; \
		echo "[deploy] usage: make deploy DEPLOY_HOST=<ssh-host>" >&2; \
		exit 1; \
	fi
	@echo "[deploy] copying $(DEB_FILE) to $(DEPLOY_HOST)"
	@scp -q "$(DEB_FILE)" "$(DEPLOY_HOST):/tmp/"
	@echo "[deploy] installing on $(DEPLOY_HOST)"
	@ssh "$(DEPLOY_HOST)" "dpkg -i /tmp/$(notdir $(DEB_FILE))"
	@echo "[deploy] installed; next: edit $(INSTALL_DIR)/config/failover.env, then run $(INSTALL_DIR)/scripts/install-service.sh"

clean:
	@echo "[clean] removing $(DIST_DIR) and $(TMP_DIR)"
	@rm -rf "$(DIST_DIR)" "$(TMP_DIR)"
	@echo "[clean] done"

# Refuse when pyproject.toml version diverges from the VERSION file.
# pyproject.toml carries a duplicate because uv requires the field; this target
# makes the divergence visible instead of silent.
sync-check:
	@pyproject_version="$$(sed -n 's/^version[[:space:]]*=[[:space:]]*"\(.*\)"/\1/p' pyproject.toml | head -1)"; \
	if [ "$$pyproject_version" != "$(BASE_VERSION)" ]; then \
		echo "[sync-check] FAIL: pyproject.toml version ($$pyproject_version) != VERSION ($(BASE_VERSION))" >&2; \
		exit 1; \
	fi; \
	echo "[sync-check] ok: pyproject.toml and VERSION agree on $(BASE_VERSION)"

# Print the version strings this checkout would produce, so a wrong value is
# visible before an artifact exists.
version:
	@echo "product version: $(BASE_VERSION)"
	@echo "dev version:     $(DEV_VERSION)"
	@echo "release version: $(BASE_VERSION)-$(REVISION)"
	@echo "commit:          $(COMMIT_SHORT)"

# Archive root. Deliberately no default: a silent default turns "forgot to pass
# it" into "archived somewhere nobody knows", which is the same as not
# archiving. An empty value fails instead.
ARCHIVE_DIR ?=
RELEASE_ARCHIVE_ROOT ?= /opt/artifacts

# Archive the packages already in dist. Separate from `deb` on purpose: a
# development build carries a timestamped version, so archiving every one of
# them would accumulate a directory per build.
archive:
	@if [ -z "$(ARCHIVE_DIR)" ]; then \
		echo "[archive] ERROR: ARCHIVE_DIR is empty; pass ARCHIVE_DIR=<absolute path>" >&2; \
		exit 1; \
	fi
	@sh scripts/archive-artifacts.sh \
		--deb-dir "$(DIST_DIR)" \
		--archive-root "$(ARCHIVE_DIR)" \
		--project $(PACKAGE)

# Release one version: build the package with the release version, archive it,
# create the annotated tag v0.x.y and push it. The whole chain lives in
# scripts/release.sh, and this recipe contains no `$(MAKE)`. That is deliberate
# and load-bearing: make executes a recipe line containing `$(MAKE)` even under
# `-n`, so a release target written that way would create and push the tag
# during a dry run. With the chain in a script, `make -n release` prints one
# line and executes nothing.
#
# Rehearse with `make release-dry-run`, which performs every read-only check and
# prints the commands without running them.
release:
	@sh scripts/release.sh $(REVISION)

# release-dry-run is the rehearsal for release. It proves the conditions hold
# and the version is right; it proves nothing about whether the build succeeds
# or the push is accepted.
release-dry-run:
	@sh scripts/release.sh --dry-run $(REVISION)
