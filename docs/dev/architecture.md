# C3X2 architecture

Home Assistant (HA) manages the station over SSH, exchanges status and
events with the [station agent](native-agent.md) over HTTPS, and negotiates
local WebRTC sessions for live media. The optional [Smart Home panel](panel.md)
is a separate display client. The doorbell card runs in the HA frontend.
Neither the display client nor the browser needs the station's credentials.

## Operating model

| Boundary | Responsibility |
| --- | --- |
| HA configuration entry | Connection details, pinned SSH host key, station identity, credentials and options |
| Station RAM | Agent, temporary adapters, display client and protected configuration |
| Station storage | Saved configuration, SSH provisioning and, by default, Wi-Fi changes, logs and visitor recordings |
| HA storage | Visitor history, optional saved media, automation definitions and Recorder data |

HA prepares the RAM copy before starting the agent. The copy protects new
accesses to the covered configuration tree. Existing open files, other
storage and writes at boot remain outside its scope. The flash counters
include activity from the entire device. Their delta cannot identify
which program wrote data or measure physical wear.

Reloading HA preserves an existing RAM copy. **End RAM mode** disables
the entry and attempts to remove the agent. The copy remains active
until the station restarts. A station restart discards changes held in
RAM. An enabled HA entry can then start a fresh session. See
[storage choices](../c3x2/1-setup.md#what-stays-on-the-device) and
[removal](../c3x2/4-update-and-removal.md).

## Where a ring goes

The indoor station rings regardless of the selected destination. The
setting determines which remote client can answer the next outdoor call.
A station event in HA does not mean that HA owns the media session.

```mermaid
flowchart LR
    Entrance[Outdoor unit] --> Station[Indoor station]
    Station --> Display[Local display]
    Station --> Route{Call destination}
    Route -->|Manufacturer app| Cloud[Manufacturer service]
    Cloud --> App[Mobile app]
    Route -->|Home Assistant| Agent[RAM agent]
    Agent -->|Local signalling| HA[Home Assistant]
    Station -->|Ring event via agent| HA
    HA --> Card[Doorbell card]
```

## Installation flow

1. `config_flow.py` handles discovery, connection setup and options.
   `api.py` checks the SSH host key and parses the status probe. The
   station identity binds the entry independently of its network address.
2. On entry load, `device_installer.running_agent()` checks the current
   version and authenticated identity. A matching agent can keep serving
   HA during a temporary SSH outage. Recovery rechecks protection later.
3. For a new installation, `device_installer.py` verifies the destination
   and `ram_guard.py` prepares and checks the protected configuration.
   The installer serializes uploads, verifies the bundle manifest and
   refuses to replace unfamiliar files. It checks for an idle station
   before changes that would interrupt a call.
4. The RAM installer adds two firewall exceptions for the Home Assistant
   address on the interface SSH arrived at: TCP on the agent port and UDP
   on all ports (media). It adds no blocking rule; other hosts stay subject
   to the station's own firewall. It activates
   requested features on supported builds. An unexpected target checksum
   causes the corresponding change to be skipped and reported. HA checks
   agent health and identity before accepting the installation.
   Settings of the call adapter come with `original-am`. One of them,
   `free-channel`, applies only on the expected build; otherwise it is
   skipped. The result is reported in `local-am-ready`.
   A change of the setting restarts the call services through the restart
   flag; a failed run restarts them with the former setting.
5. The entry can wait for background installation without holding up HA
   startup. `Recovery` handles a missing agent, busy station or temporary
   connection loss. Identity and credential failures require separate
   handling. See [troubleshooting](../c3x2/3-troubleshooting.md).

## Data flow

The integration lives in `custom_components/bticino_c3x2/`. Start with
`__init__.py` for platform setup, entry unload and removal.

| Area | Main modules | Behaviour |
| --- | --- | --- |
| Status | `coordinator.py`, `agent_client.py`, `flash.py` | Poll station status every 60 seconds. Track storage health and write counters separately. |
| Events | `floor_bus.py`, `bus_frames.py`, `call_registry.py` | Share one bus subscription per entry. Update call state before dispatching events. |
| Devices | `inventory.py`, `manual.py`, `unit_platforms.py` | Combine discovered modules with explicit button and entrance assignments. |
| Attribution | `action_events.py`, `answer_source.py` | Correlate requests with reports and retain the distinction between observed and inferred sources. |
| Control | `control.py`, `service_target.py`, `next_ring.py` | Resolve the target again before sending a command. Consume a one-time unlock window before dispatch. |
| Sessions | `session_diagnostics.py`, `session_entities.py`, `diagnostics.py` | Expose current and previous state, timing and sanitized error information. |
| Frontend | `frontend.py`, `repairs.py`, `blueprint_installer.py` | Register the card, support dashboard setup and install automation templates. |

Action attribution uses a 200 ms correlation window. Duplicate reports
can be suppressed in that window. Reconnection or inventory changes
invalidate pending matches. A request confirmation does not establish
physical movement of a lock. A timeout after dispatch must not trigger
automatic repetition.

## Media flow

1. `door_stream.py` coordinates a live view, incoming call or Home Call.
   `native_session.py` reserves an owner-scoped local session through
   the agent. An incoming call must match the current call ID.
2. `door_rtc.py` prepares the station peer using the local IPv4 route.
   The agent reports the source address it observes as `ha_address`.
   HA advertises that address to the station, including across source NAT.
   The browser negotiates its own peer independently. Working HTTPS does
   not establish UDP reachability.
3. The station and HA exchange signalling for that reservation. HA can
   resume an interrupted event subscription once before sending an offer.
   A changed event epoch or persistent gap ends negotiation. A ring
   preview can show video before anyone accepts the call.
4. `camera.py`, `viewer.py` and `talk.py` manage viewers and talk access.
   Closing an individual viewer and hanging up a call are separate actions.
   `door_audio.py`, `audio_filters.py`, `outdoor_audio.py` and
   `audio_calibration.py` handle audio in HA. `door_sound.py` manages
   station-side settings. HA and station hum filters are mutually exclusive.

Selected camera feeds **on the panel** use a separate playback path.
See [camera playback diagnostics](panel.md#camera-playback-diagnostics)
for the difference between receiving media in HA and displaying it.

### On-demand viewing

```mermaid
sequenceDiagram
    participant UI as HA camera or card
    participant HA as Home Assistant
    participant A as Station agent
    participant S as Station media
    UI->>HA: Open live view
    HA->>A: Reserve the selected entrance
    alt Session available
        HA->>A: Send local offer and candidates
        A-->>HA: Answer and candidates
        S-->>HA: Encoded media over WebRTC
        HA-->>UI: Video over a separate viewer connection
        opt Talk enabled and microphone permitted
            UI->>HA: Microphone audio
            HA->>S: Outgoing audio
        end
        UI->>HA: Close the last viewer
        HA->>A: End this view
    else Station busy
        A-->>HA: Reservation declined
        HA-->>UI: Report the failed start
    end
```

### Outdoor call during a view

```mermaid
flowchart TD
    Ring[New outdoor ring] --> Event[Publish station ring]
    Event --> Destination{HA selected for calls?}
    Destination -->|No| Skip[Leave remote pickup to the app]
    Destination -->|Yes| Current{Current HA session}
    Current -->|View| Stop[Detach viewers and stop the view]
    Stop --> Wait[Wait for the matching call offer]
    Current -->|Idle| Wait
    Current -->|Another call| Keep[Keep the active call]
    Wait --> Preview[Show ring preview]
    Preview -->|Answer this call| Talk[Start conversation]
    Preview -->|Ring ends| Close[Release session]
    Talk -->|Hang up| Close
```

These diagrams show the integration's decisions. A preview alone does
not accept a call. A floor bell produces its own event and never asks
for an outdoor media session.

## Work while the panel is visible

The panel session subscribes to the current page and header. Camera
selection and playback policy live in `panel_camera.py`. A page change
cancels the previous camera task. Station previews that cannot be shown
do not need a polling task. `panel_history.py` batches visible sensors
by resolution. Hourly tiles share a Recorder query with statistics cards.
Ten-minute graphs use one extra short-term query for the visible sensors
at that resolution, bounded by the longest visible time span plus a baseline.
Each tile holds up to 144 points. A new ten-minute interval invalidates only
the fine series. The hourly boundary resets both. Empty results wait up to
15 minutes or the next interval. Failed queries and late samples retry after a minute.

`visitor_journal.py` owns retention and visit lookup. The panel freezes
the order of visit IDs when entering the page. Two rows of two visits
are visible. The view can also hold one row above and one below.
The panel feed rechecks photo identity after encoding. A deleted or expired
visit must not reappear after an asynchronous read.

The wall editor and integration options share page validation.
During a session, slots are grouped once per page. Clock and date boards
update from local time. Picture elements keep one fitted background until
the image changes or the page closes. HA draws off the event loop and
suppresses duplicate frames when the touch targets also match.

## Visitors and announcements

- `visitor_journal.py` tracks outcomes independently of image saving.
  `snapshots.py` handles saved images. A missed call requires an observed
  end without an answer observed at this station. Another station can
  answer independently. Journal indexes are sorted when records arrive.
  Reading the counter checks the oldest visit and recording for expiry
  before counting, without rebuilding the indexes on each status update.
- `ring_capture.py` and `capture_files.py` handle HA recordings. Station
  messages use `recordings.py`, `video_messages.py` and `media.py`.
- `speech.py` and `reception.py` handle visitor replies. The indoor
  speaker uses `media_player.py` and `chimes.py`. Speech providers,
  transcription and image description services may process data outside
  the LAN. See [privacy](../../PRIVACY.md).

## Test boundaries

Use the [agent build and checks](../../native_agent/README.md) for native
changes. Python tests use a simulated station and agent doubles. The
[repository gate](../legal.md#repository-gate) checks project files.
Report skipped tests. Automated tests cannot confirm physical sound,
camera output, network roaming or flash wear. Keep door and light actions out of
automated tests.

## Home Assistant quality checks

See the [rule-by-rule assessment](quality.md) for scope and remaining work.

Use a Python 3.14 environment with `requirements-dev.txt`. The development
pin selects the Core and frontend used in CI. The installation minimum is
listed in `hacs.json`. To review the entire integration, run:

```sh
python -m pytest -q --cov=custom_components.bticino_c3x2 --cov-report=term-missing
python -m coverage report --include='*/bticino_c3x2/__init__.py,*/bticino_c3x2/config_flow.py,*/bticino_c3x2/diagnostics.py,*/bticino_c3x2/flash.py,*/bticino_c3x2/media_sdp.py,*/bticino_c3x2/memory_diagnostics.py,*/bticino_c3x2/panel_choices.py,*/bticino_c3x2/panel_conditions.py,*/bticino_c3x2/panel_design_view.py,*/bticino_c3x2/panel_gauge.py,*/bticino_c3x2/panel_scripts.py,*/bticino_c3x2/panel_tile_import.py,*/bticino_c3x2/stt_transcribe.py,*/bticino_c3x2/wire.py' --fail-under=100
python -m mypy --strict --explicit-package-bases --follow-imports=silent --enable-error-code deprecated \
  custom_components/bticino_c3x2/{action_events,agent_client,agent_transport,answer_source,api,audio_options,blueprint_installer,bus_frames,chimes,contract_base,device_trigger,devices,diagnostics,display_overlay,door_session,door_sound,event_report}.py \
  custom_components/bticino_c3x2/{flash,frontend,manual,media_cache,media_sdp,memory_diagnostics,notify,panel_access,panel_card_flow,panel_choices,panel_command,panel_conditions,panel_design_view,panel_drawing,panel_entry,panel_extras,panel_gauge,panel_history,panel_jobs,panel_language,panel_launch}.py \
  custom_components/bticino_c3x2/{panel_power,panel_power_stats,panel_render,panel_scripts,panel_ssh,panel_status,panel_tile_import,picture_buffer,picture_clock,picture_profiles,ram_cleanup,ram_guard}.py \
  custom_components/bticino_c3x2/{service_target,spectral_audio,ssh_key,stt_transcribe,targets,tasks,video_messages,wire}.py
```

Check each module against the [HA quality rules](https://contributors.home-assistant.io/core/quality-scale/rules/).
CI requires full line coverage for integration setup, the configuration flow, diagnostics, flash
counters, memory sampling, media offers, tile choices, panel conditions, editor navigation, gauge thresholds, script buttons, dashboard imports, speech recognition and JSON decoding. The wall editor uses one shared view model in `panel_design_view.py` for
navigation, page selection, labels and input rows. The page and tile editors
use the same threshold validation in `panel_gauge.py`. The strict typing
check includes device registration, automation triggers, audio equalization, frontend registration, panel input, drawing primitives, event delivery, video buffering
and task cleanup. The command above lists the modules checked by CI. The rest
of the package is not yet typed strictly.

Each station's coordinator owns its event history. Its WebSocket command is
the only way to read it. A subscription resolves the current entry
and filters individual rows by entity permissions. Unload closes subscribers.

The agent client accepts an injected HTTP transport. Setup probes use the
HA session. A loaded station uses its own bounded connector so a disconnect
can close that station's sockets, including pending reads. Any change to
session ownership must preserve that isolation and the per-station TLS context.
Check reconnect and unload with `tests/test_agent_link.py` and
`tests/test_lifecycle.py`.

## Before each push

1. Review the outgoing commits and assets for provenance, private data,
   third-party code and missing notices. Check the [distribution guidance](../legal.md).
2. Compare setup, defaults, translations, removal and privacy instructions
   with the actual controls. Check links and example data.
3. Review duplicate logic, unused code, ownership of background tasks and
   cleanup after disconnect. Remove dead code and reconcile conflicting
   paths. Compare CPU, peak memory, network requests
   and recorder writes for idle and active sessions.
4. Run lint, formatting, tests and the repository check. Build one archive,
   scan it and verify its contents against the tested installation.
5. Before publication, record hardware results separately from simulations.
   Include the tested build, remaining gaps and any regressions. Recheck
   affected workflows after fixes and keep test records outside Git.
