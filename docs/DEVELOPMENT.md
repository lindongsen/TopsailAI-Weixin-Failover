---
maintainer: AI
author: DawsonLin
workspace: .
ProjectFolder: .
ProjectRootFolder: .
ProjectCode: TOPSAILAI_WEIXIN_FAILOVER
programming_language: python
---

# Development

Setup, build, test, package and release for the failover coordinator. Deployment
on the two hosts is in `docs/Deployment.md`; the requirements are in
`docs/PRD.md` and the boundaries in `docs/Contract.md`.

## Layout

```text
src/weixin_failover/   coordinator, bridge control, endpoint, primary client
tests/unit/            unit tests, one file per module
deploy/                systemd units for both roles
deploy/deb/            Debian control, postinst and postrm
scripts/               install-service.sh, release.sh, archive-artifacts.sh
config/                failover.env.example
docs/                  PRD, Contract, Deployment, Environment_Variables
```

## Setup and build

```bash
make build
make test
```

`make build` syncs the pinned dependencies and checks every module compiles.
`make test` runs the unit suite. Bytecode and coverage output go to `.tmp/`, so
the source tree stays clean.

## Package

```bash
make deb
make verify-package
```

`make deb` builds `dist/topsailai-weixin-failover_<version>_all.deb` from an
explicit allowlist, so the shared secret and the test tree never ship.
`make verify-package` proves that, and also proves both unit templates still
resolve their install-time placeholders. Install with `dpkg -i`; `postinst` seeds
`config/failover.env` with mode `0600` and does not start the unit.

## Version contract

`VERSION` at the repository root is the single source of truth for the product
version. It holds the base version only, for example `0.1.0`, and it does not
move during development; only a release changes it.

| Build | Version string | Command |
|---|---|---|
| Development | `0.x.y-0.dev<UTC commit time>.<short commit>` | `make deb` |
| Release | `0.x.y-<revision>`, revision defaults to 1 | `make release` |

`make sync-check` refuses when `pyproject.toml` disagrees with `VERSION`, because
`pyproject.toml` carries a duplicate of the version that uv requires.
`make version` prints the strings this checkout would produce.

`make release` is the only release entry point. It refuses on a dirty tree, an
uncommitted `VERSION`, a revision that is not a positive integer, or an existing
tag; builds the package with the release version; verifies the package's own
`Version` field; archives the package under `/opt/artifacts`; creates the
annotated tag `v0.x.y` on the commit; pushes the tag; and verifies it with
`git ls-remote --tags`. Rehearse it with `make release-dry-run`, which performs
every read-only check and prints the commands without running them.

## Archive

`make archive ARCHIVE_DIR=<absolute path>` copies the built package into
`{archive-root}/{project}/{package-version}/{short-commit}/` with a manifest.
`ARCHIVE_DIR` has no default on purpose: an archive is a record of a deployed
artifact, and a silent default would put it somewhere nobody looks.
