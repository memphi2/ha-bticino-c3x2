# Station agent API

The [C3X2 agent](../../native_agent/README.md) exposes a local HTTPS API
for HA. The integration uses `agent_client.py` as its client. Provisioning,
agent updates and removal use SSH as described in the
[installation flow](architecture.md#installation-flow).

## Access

The base path is `/api/v1`. The default port is TCP 8477. The installation
adds two firewall exceptions for the Home Assistant address on the interface
SSH arrived at: TCP on the agent port and UDP on all ports (media). It adds
no blocking rule; other hosts stay subject to the station's own firewall.
Every connection requires TLS 1.3 with a per-entry pre-shared key (PSK),
X25519 and AES-128-GCM. HA generates 32 random bytes, uses their lowercase
hexadecimal representation as the PSK and sends it to the RAM installer
over the pinned SSH connection. The TLS identity is `c3x2`. There
is no HTTP fallback, early data or certificate enrollment.
Use a trusted network and keep the port off the public internet.

- `GET /health` is available without a bearer token after TLS authentication. This checks liveness and
  version. Use authenticated state to verify identity.
- Other requests require `Authorization: Bearer <token>`.
- Maintenance operations and bus commands outside the normal allowlist
  also require `X-Maintenance-Token`.
- Keep the TLS key and both tokens out of diagnostics, logs and example configurations.

When testing a connection, check health, then verify the authenticated
station identity. An HTTP success on the health endpoint alone cannot
verify the configured station or access to media.

## API contract

| Resource | Method | Purpose |
| --- | --- | --- |
| `/health`, `/state`, `/capabilities` | GET | Health, identity, connection state and advertised capabilities |
| `/status` | POST | Run the bundled status probe with the requested optional sections |
| `/modules` | GET | Read station inventory for device and button mapping |
| `/events` | GET | Subscribe to server-sent events |
| `/bus/frames` | POST | Submit a single validated request |
| `/dnd`, `/answering` | GET, POST | Read or change do not disturb and answering machine settings |
| `/panel` | POST | Adjust brightness while the display is lit |
| `/video/idle` | GET | Check whether a session can start |
| `/stream-settings` | POST | Set options for future streams; the answer is what is stored |
| `/recordings`, `/recordings/{id}/video` | GET | List station messages or stream a specific recording |
| `/ring-photo`, `/ring-photo/read` | GET, POST respectively | Read the photo stamp, then request a newer image |
| `/maintenance/entrance-recipient` | GET, POST | Select HA or the app for subsequent calls |
| `/maintenance/wifi`, `/maintenance/internet-check` | GET, POST | Read or change Wi-Fi power saving and the local connectivity check |
| `/maintenance/reboot` | POST | Restart the station |

## Connection lifetime

The event stream occupies its own connection. HA reuses HTTP/1.1 connections
for sequential JSON requests, with up to eight connections per loaded entry
including concurrent streams. HA expires idle connections after 90 seconds,
the agent after 120 seconds. No additional poll is required. Each request
still needs its own authorization. Archive transfers close after the last chunk.

A lost event connection or failed status connection clears the pool. The event
reader verifies identity on reconnect. A failed poll also starts the existing
RAM recovery with backoff. HA retains the credentials to restore the agent
after RAM loss. A transient Wi-Fi outage alone does not require a reboot.

## Events and command delivery

`Last-Event-ID` allows a client to resume from the bounded event history
of up to 32 entries. Consumers must handle a gap or changed epoch.
Reconnecting must not trigger an old ring as a new call.

A pending bus request occupies one slot. Overlap can return HTTP 503.
Once dispatched, the request can have a physical effect even if its
response is lost. The agent does not replay it. Check the actual state
before considering another action.

## Local media sessions

Check `local_rtc_configured` in capabilities before requesting live media.
Configuration does not guarantee current availability. An unavailable
local path can return `local_rtc_unavailable`.

| Request | Behaviour |
| --- | --- |
| `POST /local-sessions` | Reserve a live view or Home Call |
| `POST /calls/{call_id}/local-session` | Bind to a current incoming call |
| `GET /local-sessions/{owner}` | Read the reserved session; HA does not use it, the agent's tests do |
| `POST /local-sessions/{owner}/{command}` | Send a scoped signalling, acceptance, picture or close request |

Use the returned owner, epoch and generation together. The supported
backend is `original_am`. The response also supplies an event cursor,
SDP role and the HA address seen by the agent. Keep that reservation
separate from any browser session.

Signalling commands are `offer`, `answer` and `ice`. The `accept` command
answers a ringing call. The `picture` and `luma` commands require active
media. Use `close` to release the session. A new call requires a new
reservation. See [media flow](architecture.md#media-flow).
