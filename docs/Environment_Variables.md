---
maintainer: AI
author: DawsonLin
workspace: /work/topsailai-weixin-failover
ProjectFolder: /work/topsailai-weixin-failover
ProjectRootFolder: /work
ProjectCode: TOPSAILAI_WEIXIN_FAILOVER
programming_language: python
---

# Environment Variables

Every key is read once at the entry point and converted into an explicit
configuration object. No business logic reads the environment.

All keys share the prefix `TOPSAILAI_WEIXIN_FAILOVER_`.

## Required

| Key | Role | Default | Meaning |
|---|---|---|---|
| `ROLE` | both | none | `primary` or `secondary`. Any other value is a startup error. |
| `SECRET` | both | none | Shared secret every coordination request must present. An empty value is a startup error, because it would let any host forge a heartbeat and silence the secondary. |

## Role-specific

| Key | Role | Default | Meaning |
|---|---|---|---|
| `SECONDARY_URL` | primary | none | Base URL of the secondary endpoint, for example `http://<secondary-address>:18700`. Required when `ROLE=primary`. |
| `LISTEN_ADDRESS` | secondary | none | The one management address the endpoint binds. Required when `ROLE=secondary`; binding every interface is forbidden. |
| `LISTEN_PORT` | secondary | `18700` | TCP port the endpoint binds. |

## Timing

| Key | Default | Meaning |
|---|---|---|
| `HEARTBEAT_INTERVAL_S` | `5` | How often the primary proves it is alive. |
| `FAILURE_WINDOW_S` | `20` | Seconds without an accepted heartbeat before the primary is considered absent. Must exceed `HEARTBEAT_INTERVAL_S`, otherwise a single missed heartbeat declares the primary absent. |
| `TAKEOVER_DELAY_S` | `10` | Extra delay after the failure window, so a brief outage does not trigger a takeover. |
| `REQUEST_TIMEOUT_S` | `3` | Per-request timeout for one coordination call. |
| `START_RETRY_INTERVAL_S` | `30` | Seconds between start attempts after a failed one. A missing or broken bridge unit fails instantly, so retrying on every tick would call `systemctl start` once per second forever and flood the journal. |

## Bridge service

| Key | Default | Meaning |
|---|---|---|
| `BRIDGE_UNIT` | `topsailai-weixin.service` | The systemd unit this component starts and stops. |

## WeChat reachability check

The primary checks whether it can still reach the WeChat API before it stands
down. The check is one TCP connection plus a TLS handshake with certificate
verification, to one configured host and port. It sends no credentials and no
request body.

| Key | Default | Meaning |
|---|---|---|
| `WECHAT_PROBE_HOST` | `ilinkai.weixin.qq.com` | The WeChat API host to check. This is the SDK default the bridge itself uses, so a successful check proves the path the bridge needs rather than generic internet access. |
| `WECHAT_PROBE_PORT` | `443` | TCP port to check. |
| `WECHAT_PROBE_TIMEOUT_S` | `3` | Connect and handshake timeout. A blackholed path fails fast instead of stalling the loop. |
| `WECHAT_PROBE_MIN_INTERVAL_S` | `30` | Minimum seconds between two real checks. A shorter interval reuses the previous answer, so a flapping secondary cannot turn this host into a repeated connector against a third party's host. |

## Notes

- A numeric value that is not a positive number is a startup error, not a silent
  fallback to the default.
- The secret is never logged.
- The endpoint binds exactly one address. `0.0.0.0` is rejected by configuration
  validation because it exposes the seam to every attached network.
