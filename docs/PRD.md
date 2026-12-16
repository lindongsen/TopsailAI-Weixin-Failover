---
maintainer: AI
author: DawsonLin
workspace: /work/topsailai-weixin-failover
ProjectFolder: /work/topsailai-weixin-failover
ProjectRootFolder: /work
ProjectCode: TOPSAILAI_WEIXIN_FAILOVER
programming_language: python
---

# Product Requirements

## Original request

The WeChat bridge runs on one host. When that host dies, the operator wants a
second host to take over automatically, so WeChat messages keep reaching an
agent without a human acting first.

## Approved requirement

The bridge is deployed as a **primary-secondary pair**. The primary host runs the
listener and serves WeChat. The secondary host stays idle and takes over only
when the primary stops proving that it is alive.

The two hosts are not symmetric in reachability. Measured on 2026-11-26, the
primary can reach the secondary, but the secondary cannot reach the primary on
any port. The coordination channel is therefore **one-way, primary to
secondary**. The secondary never probes the primary; it only observes whether
heartbeats keep arriving.

The secondary owns the decision. It exposes one small HTTP endpoint that accepts
a heartbeat and answers a permission question. The primary sends a heartbeat
every few seconds and, before it starts its own listener, asks the secondary
whether the primary is allowed to run. The secondary answers with one of three
states: it is `active` and the primary must stand down, it is `stopping` and the
primary must wait, or it is `standby` and the primary may run.

The permission question exists because a heartbeat alone cannot prevent two
pollers. The primary's listener is enabled at boot, so after any restart it would
begin polling immediately while the secondary still believes it is in charge.
Asking first closes that window without changing the listener.

Availability takes precedence over strict single-owner safety. If the secondary
is unreachable, the primary starts anyway and keeps serving WeChat. A secondary
outage must never stop the primary, because the primary alone is the current
production behaviour and losing it would be a regression. The accepted cost is
that a network partition between the two hosts can leave both polling for a
bounded period.

The same priority applies to a secondary that is reachable and claims to be
serving. That claim is the only thing that says the secondary is serving, and it
can be wrong: the secondary's own egress can be broken, its token stale, or its
cursor behind. The primary therefore verifies the one fact it can verify without
trusting the other host — whether this host can still reach the WeChat API — and
stands down only when both the claim denies permission and the local check fails.
A host that can still serve WeChat keeps serving. A host that cannot prove it can
serve releases the bot, because an unprovable host must not hold the single
consumer cursor.

The obligation is symmetric, and the primary's new evidence makes the secondary's
half mandatory rather than optional. Because the primary may keep serving while
the secondary still claims to be serving, the secondary must give the bot back as
soon as a heartbeat proves the primary is alive. It enters `stopping` on the
heartbeat itself and reports `standby` only after the bridge is observed inactive.
A secondary that waited for the primary to stand down first would leave both hosts
polling one bot account for as long as the disagreement lasted, which is the
double-poll this component exists to prevent.

The heartbeat must reflect whether the **host** is alive, not whether the
listener is alive. A crashed listener is restarted by systemd and needs no
failover, so the heartbeat runs as its own service, independent of the listener.

## Goals

- Let the secondary take over automatically within a bounded time after the
  primary stops sending heartbeats.
- Let the secondary stand down automatically when heartbeats resume, so a
  recovered primary becomes the serving host again.
- Prevent the primary from starting its listener while the secondary is still
  serving, so a restart never produces two pollers.
- Keep the primary serving WeChat when the secondary is unreachable, down, or
  misconfigured.
- Keep the coordination channel one-way, primary to secondary, because the
  reverse direction does not exist in this deployment.
- Make the takeover decision observable: current holder, last heartbeat time,
  and the reason for the current state.

## Non-goals

- Symmetric active-active operation. One bot identity has one poll cursor, so two
  pollers lose messages.
- Probing the primary from the secondary. The network path does not exist.
- A third witness or quorum node. The pair decides alone.
- Operator-driven failback. Failback follows the heartbeat alone, with no
  approval step and no manual command.
- Carrying the agent conversation across hosts. A takeover starts a new agent
  session.
- Replacing the bridge's own lifecycle ownership. The failover component starts
  and stops the bridge service; it never manages the agent directly.

## User story

As the WeChat bot owner, I want the secondary host to take over when the primary
dies and to stand down when the primary returns, so that WeChat messages keep
being answered without me acting first, and so that a secondary outage never
takes down the host that is currently serving.

## Volume index

| Volume ID | Scope | Status | Owning module |
|---|---|---|---|
| PRD-M01 | Primary heartbeat and startup permission handshake | In progress | primary agent |
| PRD-M02 | Secondary heartbeat receiver, state machine, and bridge control | In progress | secondary agent |
| PRD-M03 | Shared configuration, deployment, and observability | In progress | both agents |

## Priority

Must have.

## Global acceptance criteria

### Primary side

- Given the primary starts, when the secondary answers `standby`, then the
  primary starts its listener and begins polling.
- Given the primary starts, when the secondary answers `active`, then the
  primary does not start its listener and keeps asking until the secondary
  reports `stopping` or `standby`.
- Given the primary starts, when the secondary answers `stopping`, then the
  primary waits and does not start its listener, because the secondary has not
  finished releasing the bot.
- Given the primary starts, when the secondary is unreachable, times out, or
  returns a malformed answer, then the primary starts its listener anyway and
  logs that it is running without a confirmed permission.
- Given the primary is running, when a heartbeat fails, then the primary keeps
  polling and retries the heartbeat, because a secondary outage must not stop
  the serving host.
- Given the primary is running, when the secondary answers `active` or
  `stopping` and the WeChat API host is reachable from this host, then the
  primary keeps its listener running and logs the refusal to stand down once,
  because a host that can still serve must not be taken out of service by
  another host's claim.
- Given the primary is running, when the secondary answers `active` or
  `stopping` and the WeChat API host is not reachable from this host, then the
  primary stands down its listener, because a host that cannot prove it can
  serve must not hold the single consumer cursor.
- Given the primary is running, then it sends a heartbeat at the configured
  interval and logs each transition between heartbeat success and failure.
- Given the reachability check runs, then it connects to one configured WeChat
  API host and port, sends no credentials and no request body, and is repeated no
  more often than the configured minimum interval.

### Secondary side

- Given the secondary receives heartbeats, then it stays in `standby` and does
  not run the bridge service.
- Given the secondary receives no heartbeat for the configured failure window,
  then it enters `active`, starts the bridge service, and logs the transition
  with the time of the last heartbeat it saw.
- Given the secondary is `active` and a heartbeat arrives, then it enters
  `stopping`, stops the bridge service, and only then reports `standby`.
- Given the secondary is `active` and a heartbeat arrives, then it yields the bot
  without waiting for the primary to stand down first, because the primary may
  keep serving on its own reachability evidence and a secondary that waited would
  leave both hosts polling one bot account.
- Given the secondary is `active` and a heartbeat arrives, then the yield is
  logged at warning level, so the handover is visible in the journal rather than
  silent.
- Given the secondary cannot stop the bridge service, then it retries on every
  tick but logs the failure no more than once per retry interval, because an
  unthrottled error would write one entry per second and bury the reason the
  handover is stuck.
- Given the secondary is `stopping`, then it reports `stopping` and never
  `standby` until the bridge service has actually stopped.
- Given the secondary is `active` and the bridge service fails to start, then it
  reports the failure and keeps retrying, and it never reports `standby`.
- Given the secondary receives a heartbeat without the shared secret, then it
  rejects the request and does not change state.
- Given the secondary receives a heartbeat from an unexpected source, then it
  rejects the request and does not change state.

### Both sides

- Given the coordination endpoint is exposed, then it binds only to the
  management network address, never to every interface.
- Given a heartbeat request, then the response states the current state, the
  time of the last accepted heartbeat, and whether the caller may run.
- Given the failover component is installed, then the bridge service is not
  enabled at boot on either host, because the failover component decides which
  host runs it.
- Given the failover component stops, then it leaves the bridge service in a
  known state and logs it, so a stopped failover component never silently
  strands the bot.
- Contract impact: S-01 defines the one-way heartbeat and permission seam
  between primary and secondary; S-02 defines the boundary between the failover
  component and the bridge service it starts and stops.
