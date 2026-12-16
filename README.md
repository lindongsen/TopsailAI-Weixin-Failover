---
maintainer: AI
author: DawsonLin
workspace: /work/topsailai-weixin-failover
ProjectFolder: /work/topsailai-weixin-failover
ProjectRootFolder: /work
ProjectCode: TOPSAILAI_WEIXIN_FAILOVER
programming_language: python
---

# WeChat Bridge Failover

Keeps exactly one host polling the WeChat bot. The primary serves WeChat and
proves it is alive; the secondary takes over when the proof stops and stands down
when it resumes.

## Why the coordination is one-way

Measured on 2026-11-26: the primary reaches the secondary on a non-SSH port, but
the secondary reaches the primary on no port at all. The secondary therefore
never probes the primary. It only observes whether heartbeats keep arriving.

## Why a heartbeat alone is not enough

The bridge listener is enabled at boot, so after any restart the primary would
begin polling immediately while the secondary still believes it is in charge.
The primary therefore asks the secondary for permission before starting, and the
secondary answers with one of three states:

| State | Meaning | May the primary run? |
|---|---|---|
| `active` | The secondary is serving WeChat | No |
| `stopping` | The secondary is releasing the bot | No |
| `standby` | The secondary holds nothing | Yes |

`stopping` exists because stopping the bridge is not instantaneous: the listener
finishes an in-flight long poll, and the unit allows a bounded stop timeout.

## Availability outranks strict single-owner safety

When the secondary is unreachable, the primary starts anyway and keeps serving.
A secondary outage must never stop the host that is currently serving. The
accepted cost is that a partition can leave both hosts polling until it heals.

## Layout

```text
src/weixin_failover/   coordinator, bridge control, endpoint, primary client
tests/unit/            unit tests, one file per module
deploy/                systemd units for both roles
deploy/deb/            Debian control, postinst and postrm
scripts/               install-service.sh
config/                failover.env.example
docs/                  PRD, Contract, Deployment, Environment_Variables
```

## Quick start

```bash
make build
make test
```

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

Then follow `docs/Deployment.md` to install one role on each host.

## Documents

| Document | Purpose |
|---|---|
| `docs/PRD.md` | Requirements, goals, non-goals, acceptance criteria |
| `docs/Contract.md` | Seams, ownership, invariants, forbidden crossings |
| `docs/Deployment.md` | Install and verify on both hosts |
| `docs/Environment_Variables.md` | Every configuration key |
