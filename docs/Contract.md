---
maintainer: AI
author: DawsonLin
workspace: /work/topsailai-weixin-failover
ProjectFolder: /work/topsailai-weixin-failover
ProjectRootFolder: /work
ProjectCode: TOPSAILAI_WEIXIN_FAILOVER
programming_language: python
---

# Engineering Contract

## Purpose

This document defines the boundaries of the WeChat bridge failover component:
the one-way coordination seam between the primary and the secondary, and the
boundary between this component and the bridge service it starts and stops.

## Boundary map

| Seam | Side A | Side B | Direction | Contract owner |
|---|---|---|---|---|
| S-01 | Primary host | Secondary host | Primary to secondary only | This component |
| S-02 | This component | `topsailai-weixin.service` | Component to bridge | This component |

## S-01 Primary to secondary coordination seam

The seam is **one-way**. The primary initiates every exchange; the secondary
never calls back and never probes the primary. This is not a design preference
but a measured property of the deployment: on 2026-11-26 the primary reached the
secondary on a non-SSH port, while the secondary reached the primary on no port
at all.

Transport class: HTTP over the management network, one request per exchange,
bounded by a short timeout. The endpoint binds one management address, never
every interface.

### Exchanged semantics

Two operations, both initiated by the primary:

- **Heartbeat.** The primary reports that it is alive. The secondary records the
  arrival time and changes no state when it is already in `standby`.
- **Permission request.** The primary asks whether it may run its listener. The
  secondary answers with its current state.

The response always carries the same three facts: the current state, the time of
the last accepted heartbeat, and whether the caller may run. The state is exactly
one of:

| State | Meaning | May the primary run? |
|---|---|---|
| `active` | The secondary is serving WeChat | No |
| `stopping` | The secondary is releasing the bot and has not finished | No |
| `standby` | The secondary is not serving and holds nothing | Yes |

`stopping` exists because stopping the bridge is not instantaneous. The listener
finishes an in-flight long poll before it exits, and the service unit allows a
bounded stop timeout. Reporting `standby` before the service has actually stopped
would let the primary start while the secondary still polls, which is exactly the
double-poller condition this seam exists to prevent.

### Authentication

Every request carries a shared secret. A request without it, or with a wrong
value, is rejected and changes no state. The secret is configuration, never a
constant in source, and it is never logged.

A rejected request is not a state transition. It must not be able to force the
secondary into `active` by suppressing heartbeats, which is why the secret is
required rather than optional.

### Error behavior

- A malformed or unauthenticated request is rejected with an error and changes
  no state.
- A request that arrives while the secondary is transitioning is answered with
  the current state, never with a guess about the state it is moving toward.
- The secondary never infers the primary's health from anything except the
  arrival time of an accepted heartbeat.

### Timeout and retry principle

The primary retries a failed heartbeat at the configured interval and never
treats one failure as a state change. The secondary declares the primary absent
only after a configured failure window has elapsed with no accepted heartbeat,
and that window is measured from the last accepted heartbeat, not from the last
attempted one.

### Compatibility rule

The response shape is a compatibility commitment: adding a field is allowed,
removing or renaming one is not. The state vocabulary is closed; a new state
requires a coordinated change on both hosts, because an unknown state must be
treated as "not permitted" by the primary.

## S-02 Failover component to bridge service boundary

This component starts and stops `topsailai-weixin.service`. It does not manage
the agent, the bot token, the poll cursor, or the bridge socket.

Direction: this component to the bridge service, through the service manager
only.

Exchanged semantics: start, stop, and observe active state. Nothing else.

### Required semantics

- The component decides **when** the bridge runs; the bridge decides **how** it
  runs. No bridge configuration is rewritten by this component.
- A stop releases the bot, not the agent. The bridge distinguishes a restart from
  an operator stop by an explicit marker, and only `scripts/stop.sh` writes that
  marker. This component therefore stops the service without one, so the bridge
  reads the exit as a restart and preserves the agent: the target record survives
  and the next listener start adopts the live process. Writing the marker here
  would make a failover stand-down indistinguishable from an operator stop and
  would terminate an agent that is mid-task.
- A start must be confirmed by observing the service become active. A submitted
  start is not a running service.
- The component never signals a bridge or agent process directly, never reads
  the bridge's private state files to infer liveness, and never opens the bridge
  socket.

### Error behavior

- A failed start is reported and retried; it never produces a `standby` answer,
  because the secondary would then claim it holds nothing while it holds the
  bot.
- A failed stop is reported and retried; the state stays `stopping` until the
  service is observed inactive.
- A service that is already in the desired state is not an error.

### Ownership and invariants

- The bridge service is **not** enabled at boot on either host. Boot-time
  ownership belongs to this component, because an enabled bridge would poll
  before any permission decision was made.
- Exactly one host may have the bridge service active at a time, except during
  the bounded partition window described below.
- The secondary's answer is the only authority the primary consults before
  starting. The primary does not consult its own history, a cached answer, or a
  local file.
- A stand-down requires two independent facts: the secondary denies permission,
  **and** the primary cannot reach the WeChat API host. The secondary's claim
  alone never stops a host that can still serve, because the claim is the only
  evidence that the secondary is serving and it can be wrong.
- The local reachability check is an observation, never an authorisation. It can
  prevent a stand-down; it can never cause a start. Starting still requires the
  secondary's permission, so the check cannot reintroduce the double-poll this
  seam exists to prevent.
- The reachability check fails closed. A check that cannot run is treated as "this
  host cannot prove it can serve", which permits a stand-down. This is the
  opposite direction from the heartbeat rule, and deliberately so: a missing
  heartbeat must not stop the serving host, while a missing reachability proof
  must not authorise serving.
- The secondary yields the bot as soon as a heartbeat proves the primary is
  alive. Yielding is an obligation, not a courtesy: the primary may keep serving
  on its own reachability evidence even while the secondary claims to be serving,
  so a secondary that refused to yield would leave two pollers on one bot account
  for as long as the disagreement lasted. The secondary therefore enters
  `stopping` on the heartbeat itself and reports `standby` only after the bridge
  is observed inactive.

### Accepted degradation

Availability outranks strict single-owner safety by explicit decision. When the
secondary is unreachable, the primary starts and keeps serving. The accepted
consequence is that a partition can leave both hosts polling until the partition
heals, at which point the secondary stops and the primary continues. This
component must therefore log the degraded start clearly, so the condition is
visible rather than silent.

## Forbidden crossings

- No secondary-to-primary request of any kind, including health probes.
- No direct process signalling of the bridge or the agent.
- No reading of the bridge's private state files to infer liveness.
- No opening of the bridge socket.
- No rewriting of bridge configuration by this component.
- No unauthenticated state transition.
- No `standby` answer while the bridge service is active or stopping.
- No coordination endpoint bound to every interface.
- No reachability probe against any host other than the one configured WeChat API
  host, and no port range or scan. The probe is one TCP connection to one
  configured host and port.
- No credential, token, request body, or bot traffic in a reachability probe. It
  proves the path, not the identity.
- No reachability probe without the configured minimum interval. An unthrottled
  probe would let a flapping secondary turn this host into a repeated connector
  against a third party's host, which is unacceptable from a cloud address.
