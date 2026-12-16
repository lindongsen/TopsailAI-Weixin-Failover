---
maintainer: AI
author: DawsonLin
workspace: /work/topsailai-weixin-failover
ProjectFolder: /work/topsailai-weixin-failover
ProjectRootFolder: /work
ProjectCode: TOPSAILAI_WEIXIN_FAILOVER
programming_language: python
---

# Deployment

Two hosts run the same package in different roles. The primary serves WeChat and
proves it is alive. The secondary receives those proofs and owns the decision to
start or stop the bridge.

## Roles and hosts

| Role | Host | Address | Responsibility |
|---|---|---|---|
| `primary` | the serving host | reaches the secondary over the management network | Serve WeChat, send a heartbeat every 5 s, ask permission before starting the bridge |
| `secondary` | the standby host | one management address | Receive heartbeats, run the state machine, start and stop `topsailai-weixin.service` |

The link is one-directional by necessity: the primary reaches the secondary, and
the secondary cannot reach the primary on any port. Every coordination message
therefore travels primary to secondary, and the secondary answers on the same
connection.

## What must be true before installing

The failover component decides *who* runs the bridge. It cannot make the bridge
work on a host that was never able to run it. On the secondary these gaps block a
real takeover and must be closed first.

| Gap | Check | Why it blocks takeover | Status on the secondary |
|---|---|---|---|
| `topsailai` CLI on PATH | `command -v topsailai` | The bridge unit launches the agent through this CLI; without it every message fails with `spawn_failed` | **closed** — symlinked into a directory on `PATH` |
| Bridge package installed | `dpkg -l topsailai-weixin` | There is no code to run | **closed** — `0.1.0` reinstalled from a clean `HEAD` export, 20 listener modules present |
| Credentials present | `ls {bridge_state_dir}/credentials.json` | The bridge exits with `not logged in yet` | **closed** — copied from the primary, 214 bytes, mode `600`, MD5 verified |
| `ALLOWED_USERS` non-empty | inspect the bridge config | An empty allowlist lets any stranger who finds the bot drive the agent | **open** — must be set on the host that runs the service, never shipped in the package |
| Interactive mode | `INTERACTIVE_MODE` must be `1` | `1` is required: it is what makes the agent ask for input, and only that prompt fires `BEFORE_INPUT_MESSAGE`. With `0` the operator is never told the agent is waiting | **closed** — `settings.yaml` ships `"1"` |
| Workspace populated | `ls {workspace}` | The agent answers without project context | **open** — the shipped workspace holds only `.topsailai/settings.yaml` |
| Bridge unit installed | `systemctl cat topsailai-weixin.service` | There is nothing to start | **closed** — installed `disabled` and `inactive`, so start authority stays with the coordinator |

An earlier revision of this table said interactive mode must not be `1`. That was
wrong and is corrected above: `agent_shell_base.py` resolves `interactive_enabled`
from `TOPSAILAI_INTERACTIVE_MODE` and, when false, replaces
`func_print_pre_input_message` with a no-op, which is the `BEFORE_INPUT_MESSAGE`
hook. The agent blocks on the session FIFO either way; only the operator notice
depends on this value.

A stop here releases the bot, not the agent. The component stops the unit without
writing the explicit-stop marker, so the bridge reads the exit as a restart and
preserves the agent: the target record survives and the next listener start adopts
the live process. Writing the marker would make a failover stand-down
indistinguishable from an operator stop and would terminate an agent that is
mid-task.

## Install from the package

The coordinator ships as a Debian package, so a host does not need the source
tree. The package installs under `/opt/topsailai-weixin-failover` and seeds the
operator configuration; it never carries the shared secret.

Build it once on a development host:

```bash
make deb
make verify-package
```

`verify-package` proves three things before the file is usable: no runtime, test
or credential path is inside the package; the live shared secret is absent; and
both unit templates still carry their install-time placeholders, so the package
works on any host rather than only the one that built it.

Install it on each host:

```bash
dpkg -i topsailai-weixin-failover_<version>_all.deb
```

`postinst` seeds `/opt/topsailai-weixin-failover/config/failover.env` from the
shipped template with mode `0600`. It does not start or enable the unit, because
the coordinator refuses to start without a secret.

Then edit that file and install the role unit:

```bash
$EDITOR /opt/topsailai-weixin-failover/config/failover.env
/opt/topsailai-weixin-failover/scripts/install-service.sh primary
systemctl start weixin-failover-primary.service
```

`config/failover.env` is deliberately not a conffile. dpkg removes a conffile on
purge, and that file holds the shared secret, so losing it would force a
coordinated re-provisioning of both hosts. It survives `dpkg -r` and
`dpkg -P`; delete it explicitly only when the host should leave the pair.

To install on a remote host, pass the host as a parameter. The target refuses to
run without it rather than guessing a machine:

```bash
make deploy DEPLOY_HOST=<ssh-host>
```

## Install the primary

1. Install the package, or place the source tree at a stable path. The unit
   embeds the absolute path at install time, so moving the directory afterwards
   requires reinstalling. The package path is `/opt/topsailai-weixin-failover`;
   see "Install from the package" above.

2. Set the shared secret in the configuration. The package seeds it from the
   template; a source-tree install copies it first.

   ```bash
   cp config/failover.env.example config/failover.env
   ```

   Set `ROLE="primary"`, `SECRET` to the shared value, and `SECONDARY_URL` to the
   secondary management address. Leave `LISTEN_ADDRESS` empty; the primary does
   not listen.

3. Install and start the unit.

   ```bash
   make install-primary
   systemctl start weixin-failover-primary.service
   ```

4. Confirm the heartbeat reaches the secondary.

   ```bash
   journalctl -u weixin-failover-primary.service -n 20 --no-pager
   ```

   A healthy primary logs a successful permission answer and leaves the bridge
   running.

## Install the secondary

1. Close every gap in the table above. Do not continue until each check passes.

2. Install the package, or place the source tree at a stable path. The package
   path is `/opt/topsailai-weixin-failover`; see "Install from the package"
   above.

3. Set the same secret as the primary in the configuration. The package seeds it
   from the template; a source-tree install copies it first.

   ```bash
   cp config/failover.env.example config/failover.env
   ```

   Set `ROLE="secondary"`, the same `SECRET`, and `LISTEN_ADDRESS` to the one
   management address. Leave `SECONDARY_URL` empty.

4. Install and start the unit.

   ```bash
   make install-secondary
   systemctl start weixin-failover-secondary.service
   ```

   The installer disables `topsailai-weixin.service` at boot. Boot-time ownership
   belongs to the failover component, so an enabled bridge would poll before any
   permission decision was made.

5. Confirm the endpoint answers and the bridge stays down while heartbeats
   arrive.

   ```bash
   journalctl -u weixin-failover-secondary.service -n 20 --no-pager
   systemctl is-active topsailai-weixin.service
   ```

   The bridge must report `inactive` while the primary is alive.

## Verified secondary behavior

Measured on 2026-11-26 after installing `weixin-failover-secondary.service` on
the secondary host. At that point the bridge unit did not exist there, so the
secondary was genuinely inert: it answered the seam but could never reach
`active`. The unit was installed afterwards, and the takeover drill below covers
the real behavior.

| Observation | Result |
|---|---|
| Endpoint bound | the configured management address and port |
| Answer with no heartbeat yet | `{"state": "standby", "may_run": true}` |
| Heartbeat accepted | `last_heartbeat_ms` advanced |
| Wrong secret | `401`, logged as `rejected unauthenticated /permission request` |
| Heartbeats stopped for 30 s | `no heartbeat for 30125 ms (threshold 30000 ms); taking over` |
| Start attempt on a missing unit | `systemctl start ... failed with 5: Unit ... not found`, state stays `standby` |
| Start attempts during 60 s of silence | `1`, not 60; the retry interval bounds it |
| Start attempts during 30 s of heartbeats | `0` |
| Bridge state while heartbeats arrive | `inactive` |

The last two rows are the ones that matter operationally: a missing bridge unit
must not turn into a once-per-second `systemctl start` loop, and a healthy primary
must keep the secondary from touching the bridge at all.

## Verified primary behavior

Measured on 2026-11-26 after installing `weixin-failover-primary.service` on
the primary host. The bridge was `enabled` and `active` before the install; the
installer disabled it at boot and the coordinator now owns that decision.

| Observation | Result |
|---|---|
| Unit state after install | `active`, `enabled` |
| Bridge state after install | `active`, `disabled` at boot |
| Startup sequence | `secondary reports standby; starting the listener` then `topsailai-weixin.service is active` |
| Heartbeat cadence | `last_heartbeat_ms` advanced every ~5 s across three probes |
| Start attempts in 5 min of steady state | `1`, the startup one |
| Boot path: bridge stopped, coordinator restarted | bridge returned to `active` within 10 s |
| Secondary stopped | primary stayed `active`, bridge stayed `active` |
| 45 s of continuous heartbeat failure | bridge still `active`, no listener stop |
| Failure logging | one `WARNING` per transition, not one per attempt |
| Secondary restarted | `heartbeat accepted` logged once, bridge unaffected |

The failure rows are the Plan B guarantee: an unreachable secondary must never
stop the host that is currently serving. The single warning per transition is
deliberate; logging every failed attempt would write a line every 5 s forever.

### Stand-down requires local evidence, not the secondary's claim

A non-permitting answer from the secondary is not by itself a reason to stop a
host that can still serve. The secondary's claim is the only thing that says it
is serving, and it can be wrong: its own egress may be broken, its token stale,
its cursor behind. Standing down on the claim alone takes a healthy host out of
service and leaves neither host serving, which is the opposite of the
availability priority this component exists to protect.

The primary therefore probes the WeChat API host before it yields, and stops
only when both conditions hold: the secondary withholds permission **and** this
host cannot reach WeChat. If the probe succeeds, the primary keeps the listener
running and logs one `WARNING` per transition, waiting for the secondary to
yield the bot.

| Property | Value |
|---|---|
| Probe target | one configured host and port, default `ilinkai.weixin.qq.com:443` |
| Probe operation | TCP connect plus TLS handshake with certificate verification |
| Credentials sent | none; no request body, no business traffic |
| Port scanning | none; a single fixed target, no range, no runtime-variable host |
| Minimum interval | 30 s, so a flapping secondary cannot turn the host into a scanner |
| Probe failure | treated as "cannot serve", so the host stands down |

The probe direction is deliberately the opposite of the heartbeat direction. A
lost heartbeat must never stop the serving host, because the secondary being
unreachable says nothing about this host's ability to serve. A failed probe must
stop it, because without evidence of reachability the host cannot justify holding
the single-consumer cursor.

The startup path is unchanged: a primary that is not yet serving still honours a
non-permitting answer, so a fresh start cannot double-poll.

Measured on 2026-12-09 with the real network and a stub `systemctl`:

| Case | Probe target | Result |
|---|---|---|
| Reachable | `ilinkai.weixin.qq.com:443` | `secondary reports active but ... is reachable (tcp and tls handshake succeeded); keeping the listener running and waiting for the secondary to yield the bot`; no `stop` |
| Unreachable | `192.0.2.1:443` (TEST-NET-1 blackhole) | `... is unreachable (TimeoutError: timed out); standing down the listener`; `stop` issued |

### The secondary yields when the primary is alive

Because the primary may now keep serving while the secondary claims to be
active, the secondary must actively hand the bot back. A heartbeat from the
primary moves the secondary to `stopping`, and it reports `standby` only after
its own listener settles `inactive`. The yield is logged as
`primary is alive again; yielding the bot back to it` so the handover is visible
in the journal rather than silent.

Two defects were fixed alongside it. The stop-failure log is throttled, and it
now uses the timestamp passed to `tick` rather than reading the clock again, so
an injected clock cannot make the throttle permanent. The coordinator also takes
a re-entrant lock, because the HTTP server handles each request on its own thread
while the main loop ticks; without it both threads could pass the `active` check
and each run the release path, which the drill reproduced as two
`released the bot` lines 1 ms apart.

### The coordinator-death gap, and its fix

Stopping only the coordinator used to leave the bridge polling. The secondary
then treated the primary as absent and took over, which meant two processes
polling one bot account. It was harmless at the time only because the secondary
had no bridge unit.

Both roles now release the bridge when the coordinator exits, so the heartbeat
and the listener share one lifetime. The release is guarded by "was it running",
and a failed release is logged as `ERROR` because the other host may then take
over while this one still polls.

The drill also exposed a second defect in the same area. `systemctl is-active`
reports `deactivating` while the listener is shutting down, and that state was
treated as released. The secondary therefore answered `standby` while its own
listener was still consuming messages, and the primary started polling on top of
it. Measured overlap was about 4 s. A transitional unit is now treated as still
owning the bot, and a stop is reported complete only after the unit settles
`inactive`.

### Takeover drill, measured

Run on 2026-11-26 with both coordinators installed and the bridge unit present on
both hosts. The drill stops the primary coordinator, waits for the secondary to
take over, then restarts the primary and waits for the secondary to stand down.

| Step | Observation |
|---|---|
| Baseline | primary `active`, local bridge `active`, secondary `standby`, secondary bridge `inactive` |
| Primary coordinator stopped | local bridge released to `inactive` within 4 s |
| Takeover | secondary reached `active` and started its bridge at t+20 s, inside the 30 s window |
| Secondary really polling | the secondary listener log shows a successful bot login |
| Primary restarted | coordinator `active`, local bridge stayed `inactive`; the primary did not start a listener while the secondary owned the bot |
| Stand-down | secondary held `stopping` until the secondary settled `inactive` at t+8 s, then reported `standby` |
| Primary resumed | local bridge `active` at t+12 s, after the secondary was fully released |
| Overlap | none; the primary never polled while the secondary was `active` or `deactivating` |

The stand-down row is the fix in action. Before it, the secondary reported
`standby` at t+2 s while the secondary was still `deactivating`, and the primary
started at t+4 s, so both polled for about 4 s.

## Shared secret

Both hosts must carry the same value. Generate one and copy it to both
configuration files.

```bash
openssl rand -hex 32
```

The secret is never logged. An empty secret is a startup error on both roles,
because it would let any host forge a heartbeat and silence the secondary.

## Credential provisioning

The bridge needs `{bridge_state_dir}/credentials.json` to start. The operator
decided that the secondary reuses the primary's credentials rather than logging
the bot account in a second time, because a second login may evict the primary
session and leave the bot unreachable during a failover.

The file was copied to the secondary host and verified:

| Check | Result |
|---|---|
| Size | 214 bytes, identical to the primary |
| Mode | `600`, owned by root |
| Checksum | matches the primary |
| Copied files | `credentials.json` only; no lock, socket, or log was transferred |

Copy only `credentials.json`. The rest of `.state/` holds runtime state that must
not be shared: a copied lock file or socket would make the secondary believe it
owns a session it does not have.

Two rules still apply to this file:

- **It is tracked by git.** `.gitignore` deliberately does not ignore `.state/`,
  so the token is in the repository and in `origin/main`. Treat the repository as
  secret material, and do not export the tree to anyone who should not hold the
  token.
- **`git archive` is unsafe here.** It includes tracked files, so
  `.state/credentials.json` travels with any source export. Never use
  `git archive` to hand this project to another host; copy the working tree or
  use `rsync` with an explicit exclude list.

Rotating the token means a new QR login on the primary and a fresh copy to the
secondary. Both hosts must hold the same token, or the standby cannot serve.

## Live verification

Run these checks in order. Each one proves a distinct behavior; a failure stops
the sequence.

| Check | Action | Expected |
|---|---|---|
| Steady state | Both units running | Secondary reports `standby`; bridge inactive on the secondary |
| Takeover | `systemctl stop weixin-failover-primary.service` on the primary host | Within the failure window plus the takeover delay, the secondary starts the bridge and reports `active` |
| Serving after takeover | Send a WeChat message | The secondary's agent answers |
| Stand-down | `systemctl start weixin-failover-primary.service` on the primary host | The secondary stops the bridge and returns to `standby` |
| Degraded start | Stop the secondary, restart the primary | The primary starts its bridge anyway and logs the degraded condition |

The takeover window is bounded by `FAILURE_WINDOW_S` plus `TAKEOVER_DELAY_S`,
which default to 20 s and 10 s. A stand-down is bounded by the bridge stop
timeout, which is 30 s.

## Accepted degradation

The primary keeps serving when the secondary is unreachable. This is deliberate:
a secondary outage must not stop WeChat service. The cost is that a network
partition between the hosts can leave both bridges polling at once, which may
duplicate or drop messages. The alternative, requiring permission before every
poll, would let a secondary outage stop the primary, which is worse.

## Operating notes

- The heartbeat unit is independent of the bridge unit. A crashed bridge is
  restarted by systemd and needs no failover, so the heartbeat must not be tied
  to the bridge's lifetime.
- The secondary allows 60 s to stop, more than the bridge's own 30 s stop
  timeout, so a stop in progress is not cut short.
- Failback is automatic once heartbeats resume. There is no approval step and no
  manual command.
- A takeover starts a new agent session. Conversation context from before the
  failure does not carry over.
