# Reference

Use this reference to configure a station and build automations. For
walkthroughs, see the [user guide](c3x2/2-use.md) and [panel controls](c3x2/panel-entities.md).

[Options](#options) · [Entities](#entities) · [Actions](#actions) ·
[Device triggers](#device-triggers) · [Events](#events) · [Card](#card)

## Options

Open **Settings > Devices & services > BTicino C3X2 > Configure**.
See the [configuration guide](c3x2/configuration.md) for the menu layout.
Each form returns to its menu. **Finish** saves the draft together and
requests confirmation for storage changes or a reload. A reload may briefly
interrupt the display and call service. If a call is active, wait for it
to end and choose **Finish** again. Close the dialog to discard the draft.

### Video and call destination

Open **Video → Live video** to enable **Picture quality**, **Visitor images** and **Multiple indoor stations**. **Audio** then appears in the main menu. Choose **Call destination** on the station device page. Set SSH credentials with
**Reconfigure**. See [Setup](c3x2/1-setup.md#choose-the-features) for defaults.

### Smart Home

See [Smart Home on the station display](c3x2/smart-home.md) for examples.
On supported firmware, configure individual pages
and rooms. In **Smart Home**, use **Header and display** for the
weather, **Pages on the display** for page order and **Station shortcuts** to add a favorite to the
home screen.
The [wall editor](c3x2/smart-home.md#edit-on-the-wall-display)
can change shared tiles and custom pages.
Review **Smart Home → Locks and alarms with controls** before granting control of locks or alarms to
anyone at the display.
**Voice assistant on the station** (default on) adds the
[voice assistant](c3x2/smart-home.md#voice-assistant): a talk button on the
panel and the station as a voice satellite. Anyone at the display can then
speak to the chosen assistant without signing in. Switch it off to remove
both.

### Devices and buttons

Open **Configure > Devices and buttons** to see names, functions and bus
addresses for supported, visible devices. The list identifies the default
entrance and links door unlock buttons to their outdoor units. Entrances
learned from calls appear separately. An entry does not confirm that a
camera or intercom is reachable.

**Refresh devices** refreshes the station list in Home Assistant.
If the read fails, a warning marks the last known list. Opening the overview
and refreshing it do not operate any equipment or change station settings.

#### Add or edit buttons

Open **Add or edit buttons** to add, edit or remove up to 16 HA buttons.
Choose a door lock, stair light or actuator and enter a name and the full
bus address from your installation records. Keep the leading digit and
any interface suffix. Lights start with `1`, actuators with `2`, and locks
with `1` or `2`. Only locks and lights accept interface suffixes such as
`#3`. HA checks for address conflicts on every inventory refresh, including
hidden and protected functions. A free address does not verify its purpose.

Saving reloads the integration. The station configuration stays unchanged.
A button can open a real door. Verify the address before pressing it.

#### Assign buttons to entrances

Choose the entrance, then a door lock, stair light and actuator. **Automatic** uses
the matching station lock and the existing card settings. Select a manual
lock explicitly. **None** disables the link and leaves the standalone button
available. A lock can be assigned explicitly to one entrance. Several
entrances can share a light.

The lock choice applies to the entrance button, door events and actions
that use the entrance lock. The light choice filters the buttons on the
doorbell card. A card that hides the light still hides it. If an assigned
target disappears, HA does not substitute another. Renaming a manual
button keeps its links. Changing its address or type, or removing it,
sets its existing links to **None**.

#### Event filters

Under **Devices and buttons > Event filters**, choose **Only local door
unlock events**, **Only local stair light events** and **Only local actuator
commands** independently. All three
start off. Each filter applies to the event entity, its device trigger and
the HA event: the **Door** event of an outdoor unit, the station's **Stair
light** event and an actuator's **Activation** event. It leaves controls,
door contacts and ringing unchanged.

The matching bundled agent is required. Each press report carries its
full bus `address` and a `source` describing the observed request path.

| Source | Evidence | Passes local filter |
| --- | --- | --- |
| `agent` | Request from this station's agent, including HA | Yes |
| `station` | Request made at this station's display | Yes |
| `service` | Request that reached the station through the manufacturer service | Yes |
| `bus` | No matching local request observed | No |
| `unknown` | Conflicting or unrecognised local request | No |

For actuators, filter by the address shown under **Devices and buttons**.
The station reports a press once, after the matching bus notification.
Releases and replayed notifications do not trigger it. If a lock and an
actuator share the same command, HA reports neither. The actuator filter
accepts `agent` and `station`. There is no separate app attribution for
actuators.

A service request can originate from the app. A panel-format request can
come from another local client. A missed request can hide a local press.
Never use the source as proof of identity or permission to unlock a door.
The event reports a command. Only a separate contact reports door position.

### Picture Quality

Choose **Video → Picture quality**. Open **Image optimization** for profiles and **Advanced settings** for compression and keyframes.

| Option | Control | Values | Empty means |
| --- | --- | --- | --- |
| Picture size | Drop-down | Device default, 1920 × 1080, 960 × 576, 800 × 480, 720 × 576, 688 × 480, 640 × 480, 640 × 384, 400 × 288 | — |
| Picture profile | Drop-down | Shared, Day, Night, Automatic | Shared |
| Night threshold | Slider | 1–99% | 37% |
| Maximum H.264 compression | Optional integer | QP 24–48 | Device setting |
| Keyframe interval | Optional integer | 1–30 frames | Device setting |
| Frame rate | Slider | 1–30 per second | Device default |
| Bitrate | Slider | 100–30720 kbit/s | Device default |

### Visitor Snapshot

Choose **Video > Visitor images**. Open **Original photo on the station** for the source image. Open **Saved images in Home Assistant** for the copy, retention and timestamp.

| Option | Range | Empty means |
| --- | --- | --- |
| JPEG quality of the original | 50–95 | Device setting |
| Take photo after video starts | 0 for device timing or 1–4 s at 25 fps | 3 s |
| Wait before checking for a live view photo | 1–300 s | 3 s |
| Keep saved images for | 1–365 days | 14 days |
| JPEG quality for HA images | 50–95 | 90 |
| Write date and time into saved images | On/off | On |

### Audio settings

Open [Configure → Audio](c3x2/2-use.md#audio-settings) to change individual settings.
The browser controls microphone gain in Browser mode. HA processes all other outdoor speaker adjustments before sending audio.
**Restore audio defaults** applies the recommendations below, including hidden settings.
The form shows **Default** for new installations and **Device default** for the station’s original settings.
**Device default** keeps the station's own values. Names ending in **· HA** or **· Station** show where an option runs.

| Area | Option | Choices | New installation or reset |
| --- | --- | --- | --- |
| Incoming audio | Fixed gain on the station | 0–24 dB | 12 dB |
| | Automatic volume | Station at −20, −18 or −16 dB, HA compressor, Off | Off |
| | Lower noise in pauses | On/off | Default Off |
| | Voice clarity | Voice presence · Station, Dynamic · HA, Off | Voice presence · Station |
| Incoming audio > Hum, noise and wind | Hum filter | Natural or Strong on the station, Precise, Adaptive, Learned per entrance or Measured in HA, Off | Natural |
| | Noise reduction | Station, Preserve speech, Spectral, Off | Preserve speech |
| | Noise reduction strength | 1–24 dB for Station or Preserve speech | 18 dB |
| | Wind filter | On/off | Default Off |
| My microphone | Fixed microphone gain in HA | −12 to +12 dB | 0 dB |
| | Microphone level control | Browser, Off, limiter, compressor with limiter | Browser |
| My microphone > Microphone filters in HA | High-pass filter, Voice presence, De-esser | Individual switches | Off |
| Quick replies and announcements | Normalize replies and announcements | On/off | On |
| Dropouts and delay | Recover missing audio | FEC, PLC, both, Off | Both |
| | Use audio timestamps | On/off | On |
| | Audio diagnostics | On/off | Off |
| Dropouts and delay > Buffers for unstable Wi-Fi | Adaptive receive buffer, Adaptive microphone buffer | Separate switches, 2–4 packets | Off |
| Station audio experiments | Remove artificial background noise | On/off | Device default Off |
| | Duplex level 1 (experimental) | On/off | Device default Off |
| | Disable station AI postfilter (experimental) | On/off | Device default Off |

**Learned** and **Measured** are separate options. Use the
[learning buttons](c3x2/2-use.md#learn-the-hum-filter) for a station
profile or a per-entrance HA filter; the same section describes removing it. Use [level and hum calibration](c3x2/2-use.md#level-and-hum-calibration)
for the Measured setting. Selecting an HA filter disables station hum filtering.

### Speech

Open **Speech and AI > Quick replies and announcements**.

| Option | Empty means |
| --- | --- |
| Speech service | Home Assistant's default engine |
| Language | The engine's language |

### AI

Open **Speech and AI > Describe visitor images** or **Transcribe messages**. Instructions appear after choosing a description service.

| Option | Empty means |
| --- | --- |
| Image description service | Visitor images are not described. |
| Instructions | The built-in instructions: one short sentence in Home Assistant's language. At most 1,000 characters. |
| Speech recognition service | Recordings and video messages are not transcribed. |

### System and maintenance

**Station software** controls updates and temporary station settings.
**Storage and flash protection** controls visitor recordings, Wi-Fi settings and logs.
The local internet check is under **Station software**. The video channel
setting is under **Video → Multiple indoor stations**. **End RAM mode**
acts immediately after its own confirmation and discards pending edits.

| Option | Default | Meaning |
| --- | --- | --- |
| Answer the station’s internet check locally | Off | The station can appear online even during an outage. |
| Free the video channel while the screen is on | Off | Live video on, firmware `1.2.1`. On: while this station's screen is on, other stations and Home Assistant can still start a view. Saving restarts the station's call services once, when no call or session runs; switched on while the screen is lit, it takes effect after the screen next goes dark. See [Free the video channel](c3x2/2-use.md#free-the-video-channel). |
| Keep the station agent up to date | On | Install the agent shipped with the integration when the station runs another version. |
| Visitor recordings | Device storage | Where the station's answering machine keeps its messages; see [What stays on the device](c3x2/1-setup.md#what-stays-on-the-device). |
| Keep Wi-Fi settings on the device | On | Off, Wi-Fi settings changed at the station are lost at its restart. |
| Keep station logs on the device | On | Off, logs the station saves at its restart are lost. |
| Temporary station settings | Keep Wi-Fi connected | Station patches to apply; see [Station patches](c3x2/2-use.md#station-patches). |

## Entities

### Station

| Entity | Type | Present when |
| --- | --- | --- |
| Door unlock / stair light buttons (station's names) | Button | The station lists a visible door (secure lock off) or light with a unique address that does not belong to a known outdoor unit. Attribute `scs_address`. |
| Open Smart Home on the station display | Button | Smart Home pages and the panel app are available. |
| Reboot | Button (configuration) | The agent has its maintenance access. Restarts the station; Home Assistant puts the agent back afterwards. |
| Do not disturb | Select: Ringtone on, Silent for a while, Always silent | The station's panel answers for its do not disturb setting. A schedule set on the panel shows as unknown. |
| Silent duration | Number, 1–12 h | Available during temporary silence only. |
| Wi-Fi power save | Switch (configuration) | The agent has its maintenance access. On: the station's Wi-Fi chip may sleep. Off: the agent keeps the station's Wi-Fi power save off. |
| Ring volume | Number, % | The station reports the value. |
| Outdoor conversation volume, Indoor conversation volume | Number (configuration), % | The station reports the value. |
| Panel brightness | Number (configuration), %, disabled by default | Keeps the last known level in standby. Changes require a lit display. |
| Call destination | Select (Home Assistant or Manufacturer app) | Live picture on, firmware `1.2.1`, an outdoor unit with a valid address. |
| Answering machine | Switch | The station reports the answering machine's state. Attribute `greeting_message_enabled`. |
| Save images | Switch (configuration) | Live picture on. |
| Doorbell camera | Camera | Live picture on, firmware `1.2.1`, an outdoor unit with a valid address. |
| Station ring | Doorbell event (`ring`) | Outdoor calls, even before HA knows the entrance. Enabled by default. |
| Floor bell | Doorbell event (`ring`) | Wired floor bell. Disabled by default. |
| Stair light | Event (`activated`, with `address` and `source`) | The stair light was switched on. See [Events](#events). |
| Intercom call | Event (`incoming`, `outgoing`, `ended`) | A call between indoor units that involves this station. |
| Panel backlight | Diagnostic binary sensor, disabled by default | The station reports it. |
| Agent | Binary sensor, diagnostic | Connection with the last known agent version. |
| [Missed calls](c3x2/missed-calls.md) | Sensor | Live video enabled. Counts missed outdoor calls retained in visitor history. |
| [Indoor speaker](c3x2/chimes.md) | Media player, disabled by default | Firmware 1.2.1 with SSH configured. Plays announcements, assigned ringtones and 15 selectable chimes. |
| [Assist satellite](c3x2/smart-home.md#voice-assistant) | Assist satellite | Firmware 1.2.1 with SSH configured and **Voice assistant on the station** switched on. Announcements, conversations and questions on the station's speaker and microphone, without a wake word. |
| Talk to Assist | Button | With **Assist satellite**. The station listens and the assistant takes what is said. |
| Assistant, Finished speaking detection | Configuration selects | With **Assist satellite**. Which assistant answers at the station, and how soon a pause ends listening. The assistant needs speech recognition and speech output. |
| Unread messages | Sensor | The unread count, total count, latest recording modification time when available and optional transcript. |
| Visitor description | Sensor | Live video enabled and an image description service chosen. |
| Processor | Diagnostic sensor | Usage in whole percent between two samples, with core count, temperature and clock speed when available. Recorder omits temperature and clock speed. |
| Available memory | Diagnostic sensor, disabled by default | Available KiB with total KiB, used KiB and percentage when reported. Used memory is total minus available. |
| Wi-Fi | Diagnostic sensor, disabled by default | Signal strength in dBm with frequency in MHz. |
| Flash storage | Diagnostic sensor | eMMC reserve status with write counters, lifetime estimates and RAM overlay usage. |
| Uptime | Diagnostic sensor | Time of the last station startup. |

### Session diagnostics

**Active session** shows an outdoor call, camera view, Home Call, intercom,
another session or confirmed idle. The same sensor exposes the latest
`display_busy` indication and `last_session_error`. A busy indication may
persist after a session ends. The error `no_picture` means the first frame
never arrived. The error `picture_stalled` means frames stopped arriving.

**Active session** includes the observed origin (`session_origin`), camera
address (`active_camera`), elapsed seconds at the last state change
(`session_duration`), SCS code (`scs_state`) and most recent pickup
(`last_answer_source`). These are attributes of one sensor.
Check its other attributes for the phase, assigned recipient,
last media event, last completed duration and whether HA received a picture.
Assignment does not confirm pickup. A timeout does not establish a busy bus.
An unconfirmed session expires to unknown after ten minutes.
The card counts elapsed time locally between state changes. Recorder keeps
the session type with `session_origin`, `last_answer_source` and
`last_session_error`; the other session attributes remain live only. The flash
write counters and overlay usage also remain live attributes only. Flash
health and RAM protection status stay in history.

The integration diagnostic download includes up to 24 recent transitions
without camera addresses, call IDs or media payloads. A lost feed clears
this in-memory history. After reconnect, readings stay unknown until fresh
evidence arrives.

The **Session diagnostics** card reads this sensor. A dash means
there is no observation. A busy display may coincide with an idle bus.
For the current ring, compare `recipient` with `answer_source`. The latter
stays empty until pickup can be attributed. `answer_evidence` distinguishes a
confirmed HA pickup from inferred app or display pickup. Check
`pickup_signals` for the observed controls, display status and audio channel.
The diagnostics download counts command origins in `command_sources` before
local filtering. An unmatched bus event cannot identify another station.
`overlaps` retains up to eight competing requests, the display busy signal
and which observation HA kept. This describes HA's session tracking only.

An entrance camera exposes `actuator_address` for a single matching
station actuator or one explicitly assigned under **Devices and buttons**. This link
does not change the door command. Manual actuators require selection.

- `first_picture_ms` measures time from the first session observation to the
  first complete picture received by HA. Browser rendering can take longer.
- `scs_codes` retains up to 16 consecutive code changes. `scs_context` gives
  a broad interpretation when available. A communication code alone cannot
  tell who answered. Unrecognized codes remain numeric.
- `previous_session` preserves the most recent session summary, including
  duration, first picture timing, assignment, pickup, error and final phase.
  The end reason distinguishes reported idle, a session ending, replacement
  and observation expiry. Expiry sends no command. A reconnect resets the
  summary. Home Assistant Recorder can retain entity history separately.

- Download diagnostics and inspect `data.session.outdoor_calls` to compare
  the last eight completed entrance calls, newest first. Opening a camera
  leaves this list intact. `offsets_ms` measures each observation relative
  to the answer. Negative values precede it. Missing observations are
  omitted. Late audio can appear here even if the answer source stays
  unknown. This list lives in memory until the station feed reconnects.
  It adds no entity or Recorder history.

### Outdoor Unit

Every outdoor unit is a device below the station. It has the name the station
gives it, else **Outdoor unit \<address\>**.

| Entity | Type | Present when |
| --- | --- | --- |
| Doorbell ring event | Event (`ring`) | Calls are heard. |
| Call outcome | Event (`answered`, `ended`, `missed`) | Calls are heard. `missed` needs live video. See [Events](#events). |
| Call | Sensor: Idle, Ringing, Answered, Viewing | Calls are heard. |
| Door unlock | Button | The station lists a lock for this unit. |
| Camera | Camera | Live picture on. |
| Save images | Switch (configuration) | Live picture on. |
| Door contact | Binary sensor | A door contact report named the unit. |
| Door | Event (`opened`, with `call_id` and `source`) | The station lists a lock for this unit. |

The **Door** event fires with a press of the unit's lock and names who
pressed it in `source`; `call_id` is set while the unit rings. It reports a
command to the lock. Only the door contact reports the door's position. A
lock that belongs to no known outdoor unit has its own **Door** event where
its button is.

### Actuators, Intercoms and CCTV Cameras

Every actuator, intercom and CCTV camera the station lists is a device of its
own below the station, as in the C300X integration.

| Device | Entity | Type | What it does |
| --- | --- | --- | --- |
| Actuator | Named as on the station | Button | Presses and releases the actuator. |
| Actuator | Activation | Event (`executed`, with `address` and `source`) | The actuator was pressed, by whatever pressed it. Present when its press can be told apart from every other module's. |
| Internal or external intercom | Call | Button | Calls that unit from the station. |
| CCTV camera | Named as on the station | Camera | Opens the camera's view, without sound. Live picture on. |
| CCTV camera | Save images | Switch (configuration) | Live picture on. |
| All three | Bus address | Sensor (diagnostic) | The address from the station's list. |
| Station | General call, Pager call | Button | Present when the station lists them. |
| Station | Hang up intercom call | Button | Ends the intercom call Home Assistant started. |

A module the station no longer lists loses its device and entities; one
it still lists cannot be deleted.

The card types **Actuator**, **Intercom** and **Camera** each show one such
device. An intercom card offers the hang-up in place of the call while the
call Home Assistant started runs.
These cards have no station field: the device list names every such device
with its address and station.

### Intercom requests

Select the station itself on an Intercom card to show **General call** and
**Pager call** together when both are configured. The buttons request a
call on the station. Audio stays on the station. A request does not prove
that another person answered. Home Assistant only offers to end its own
confirmed request. On disconnect, a conflicting session, or after ten
minutes without an end signal, it drops that control without sending a
hang-up.

The **Intercom call** station trigger accepts optional filters
`direction` (`incoming` or `outgoing`), `call_type` (`internal`, `external`,
`general`, `pager`), `peer_address` (the direct peer's address as shown
in the event) and `phase` (`ringing` or `ended`). Broadcasts are reported only for this station's outgoing
requests. The active session sensor exposes `intercom_direction`,
`intercom_kind` and `intercom_peer`. Diagnostics omit the peer address.

## Actions

### Panel message

An administrator or automation can show a message of up to 48 characters
for 12 seconds. Target the station's Smart Home button. By default the
action requires an open panel. Set `wake: true` to open it when the station
is idle. A new message replaces the previous one.

```yaml
action: bticino_c3x2.panel_message
target:
  entity_id: button.example_show_smart_home
data:
  message: Garden window open
  wake: false
```

The station's notification entity shows the same kind of message through
`notify.send_message` and wakes an idle panel. Any user who may control that
entity can use it.

### Live view and home call

| Action | Fields | Does |
| --- | --- | --- |
| `bticino_c3x2.start_live_view`, `bticino_c3x2.stop_live_view` | `duration_seconds` (1–600, default 30) on start | Holds the entrance picture open for other viewers, or ends that hold. |
| `bticino_c3x2.start_home_call`, `bticino_c3x2.stop_home_call` | `duration_seconds` (1–600, default 30) on start | Rings the indoor station without a microphone, or ends that call. |
| `bticino_c3x2.unlock_call` | Required `call_id` | Opens the door of the ringing entrance if the call is still the one named. |

Non-administrators need control of the entrance camera for these actions.

### Live picture controls

Call `bticino_c3x2.camera_picture` on an active entrance camera. Omit
all settings to read the available controls. Pass one `control` and
`value` pair to change a setting. Pass `reset: true` alone to restore
the available driver defaults. With the Shared profile it removes the HA
overrides for the station; a Day or Night profile keeps the driver defaults
as its values.
The optional `picture_session` from the camera prevents a command from
applying to a later session.

| Control | Range | Step | Driver default |
| --- | --- | --- | --- |
| `brightness`, `contrast`, `saturation` | 0–100% | 10% | 50% |
| `sharpness` | −1 to 3 | 1 | 0 |
| `hue` | −128 to 127 | 1 | 0 |

All entrances share the station’s video source. Changes may also affect
the panel, app and recordings. The settings do not apply to IP cameras.

### Ring actions

Every action requires an explicit target, even with one station. Choose a
station or outdoor unit by device or entity. An outdoor unit's target acts
only on that unit's call.
`call_id` (attribute of the doorbell event and the camera) makes an action
refuse every other call. Non-administrators need control of the doorbell
camera for the first three; the last three are for administrators.

| Action | Fields | Does |
| --- | --- | --- |
| `bticino_c3x2.answer_call` | `call_id` | Answers the ringing call. |
| `bticino_c3x2.hangup_call` | `call_id` | Ends or declines the call. |
| `bticino_c3x2.reply_to_call` | `message` (1–200 characters), `call_id`, `tts_engine`, `language` | Answers, says the sentence and hangs up. Returns `call_id`, `played` and `duration`. |
| `bticino_c3x2.receive_visitor` | Required `call_id`, `pipeline_id`, `greeting`, `phrase`, `reply`, `fallback`. Optional `listen_seconds` (2–15, default 8). | [One spoken question](c3x2/2-use.md#visitor-reception) and a fixed response. Returns `call_id`, `matched`, `played`. |
| `bticino_c3x2.capture_doorbell_call` | `capture_mode` (`ring`, `on_demand`), `call_id`, `duration_seconds` (1–15, default 5), `include_audio` (default on), `output_path`, `wav_output_dir`, `announcement_path` | Records the ring, or without a ring (`on_demand`) the idle entrance. With sound a ring is answered. The clip of a ring can be about a second longer: it begins with the pictures that were already there. `on_demand` leaves out the first 3 seconds of the view, while the camera switches on. Returns the recording's metadata. |
| `bticino_c3x2.evaluate_ring_analysis` | `expected_phrase`, `unlock_on_match` (default off), `capture_path`, `decision_path` | Compares the transcript of the latest recording with the phrase and writes the result to a JSON file. Opens the door only for an exact match in a ring recording at most 60 seconds old, once per recording. |

A recording is written below `/media/c3x2/`: the MP4, and as
`latest.raw.wav`, `frame_01.jpg` to `frame_03.jpg` and `latest.capture.json`
the sound, three pictures and the metadata of the newest one. Paths in the
fields must lie below that folder.

### Unlock once on next ring

**Anyone ringing at the selected entrance during the window can trigger the lock.**
Only use this action for supervised arrivals. Target the outdoor unit’s door
button with `bticino_c3x2.arm_next_ring`. Set `minutes` to 1–30 (default 5)
or 0 to cancel. A request can already have reached the lock when cancelled.
See [use and restrictions](c3x2/2-use.md) before enabling this action.

## Device Triggers

A device offers the triggers of its enabled event entities. Disable an
event entity to remove its triggers.

| Trigger | Device | Event entity | Filters |
| --- | --- | --- | --- |
| Doorbell pressed | Station | Station ring | |
| Doorbell pressed | Outdoor unit | Doorbell ring event | |
| Floor bell pressed | Station | Floor bell | |
| Door unlock started | Outdoor unit, or where the lock's button is | Door | `source` |
| Stair light activated | Station | Stair light | `source`, `address` including any interface suffix |
| Device activation executed | Actuator | Activation | `source` |
| Intercom call | Station | Intercom call | `direction`, `call_type`, `peer_address`, `phase` |
| Call answered | Outdoor unit | Call outcome | `source` |
| Call ended, Missed call | Outdoor unit | Call outcome | |

A trigger offers the sources that can occur for it.

| Trigger | Sources |
| --- | --- |
| Door unlock started, Stair light activated | `agent`, `station`, `service`, `bus`, `unknown` |
| Device activation executed | `agent`, `station`, `bus`, `unknown` |
| Call answered | `ha`, `display`, `app`, `unknown` |

Use the entrance's own device to act on one entrance. A door contact has
Home Assistant's own triggers of its binary sensor.

## Events

Each event entity shows the time of its last event. Open it to inspect the
event type and its attributes.

| Event entity | Device | Event types | Attributes |
| --- | --- | --- | --- |
| Station ring | Station | `ring` | `source`, `call_id` when known |
| Floor bell | Station | `ring` | `source` |
| Doorbell ring event | Outdoor unit | `ring` | `call_id`, `unit`, `unit_name`, `attribution` |
| Door | Outdoor unit | `opened` | `call_id`, `source` |
| Stair light | Station | `activated` | `address`, `source` |
| Activation | Actuator | `executed` | `address`, `source` |
| Intercom call | Station | `incoming`, `outgoing`, `ended` | `direction`, `kind`, `peer`, `phase`, and `reason` once ended |
| Call outcome | Outdoor unit | `answered`, `ended`, `missed` | See below |

The [action sources](#event-filters) identify a request path. They cannot
identify a person. A lock request alone does not establish that the door opened.
The entrance can become known after the initial ring: **Station ring** fires
at once, the entrance's **Doorbell ring event** once the entrance is known.
The card reads the **Station ring** timestamp for its ring alert. The
separate **Floor bell** event has no camera or call ID.

**Intercom call** reports a call the station places or receives, and its
end. `phase` is `ringing` or `ended`; `reason` is `end_frame` for a hang-up
and `station_idle` when the station went idle. The station does not report
who answered an intercom call.

**Call outcome** reports on the entrance the call rang at, the unit its
**Doorbell ring event** named. `session_kind` is `outdoor_call`. A Home Call
has no outcome event; the station's session sensor shows it.

| Event type | Attributes |
| --- | --- |
| `answered` | `source` (`ha`, `display`, `app`, `unknown`), `attribution`, `call_id`, `unit`, `unit_name`, `session_kind` |
| `ended` | `call_id`, `unit`, `unit_name`, `duration_ms`, `session_kind` |
| `missed` | `call_id`, `unit`, `unit_name`, `session_kind` |

For a pickup, `ha` means confirmed Home Assistant pickup. An inferred
`app` or `display` pickup has `attribution: inferred`. Unresolved sources
remain `unknown`. Call duration covers the observed session including
ringing. A camera view is no call: the **Call** sensor of the outdoor unit
and the station's session sensor show it.

Every event entity also fires one event on Home Assistant's event bus. The
device triggers listen to it.

| Event | Data | Fired when |
| --- | --- | --- |
| `bticino_c3x2_call` | `device_id` of the entity's device, `type` (`doorbell_pressed`, `floor_bell_pressed`, `door_unlock_started`, `stair_light_activated`, `activation_executed`, `intercom_call`, `call_answered`, `call_ended`, `call_missed`), `event_type`, and the event's attributes that have a value | An event entity fires. A filtered press fires nothing. Loading history is silent. |
| `bticino_c3x2_next_ring` | `entity_id`, `status` | Window armed, cancelled or expired, or an unlock request reported as requested, failed or unknown. |
| `bticino_c3x2_visitor_journal_changed` | `entry_id` | The visitor history changed. |

## Card

Type `custom:c3x2-doorbell-card`. The visual editor sets:

| Key | Values |
| --- | --- |
| `card_type` | `station` (default), `outdoor_unit`, `audio_unit`, `actuator`, `intercom`, `camera`, `diagnostics` |
| `station` | The station device. |
| `device_id` | The outdoor unit or actuator device (other card types). |
| `mode` | `auto` (Doorstation + Home Call), `doorbell_call`, `home_call` |
| `title` | Card title. |
| `unit_id` | Pin the station card to one entrance. |
| `show_webrtc_stats` | Off by default. Shows the browser's WebRTC reception statistics under the live picture. |
| `show_picture_controls` | Enabled by default. Set to `false` to hide the live picture sliders. |
| `show_event_history` | Off by default. Show up to 25 recent events on an unpinned station card. Home Assistant keeps the list in memory only and sends it to cards that show it; it resets when the integration reloads. |
| `show_door_unlock`, `show_stair_light`, `show_media_history` | `false` hides the part. |
| `quick_replies` | Up to five sentences of up to 200 characters, shown as buttons while a call rings. |
| `door_unlock_entity`, `stair_light_entity` | The door and light to use when the station has several. During a call the door shows only if it belongs to the calling entrance. |
| `ringback_tone`, `ringback_volume` | Home Call ringback tone and its volume (0–100). |
