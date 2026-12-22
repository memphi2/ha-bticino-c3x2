# Classe 300X2: Use

**Step 2 of 4:** [1. Setup](1-setup.md) | **2. Use** |
[3. Troubleshooting](3-troubleshooting.md) | [4. Update and removal](4-update-and-removal.md)

[Find a setting](configuration.md) · [Display setup](smart-home.md) ·
[Camera and calls](#live-picture-ring-answering-and-home-call) ·
[Sound](#audio-settings) · [Visitor history](#visitor-images-and-history) ·
[Automations](#automations) · [Reference](../reference.md)

## When values update

Home Assistant requests station status at setup and every 60 seconds.
Changes to the station's modules and visitor messages can trigger an earlier
refresh. Storage counters update with status. The station checks flash health
at setup, then daily if it reported a known condition or hourly if unknown.

Rings and button presses arrive on a separate local event connection.
If that connection drops, the integration checks the current state when
it reconnects. A missed ring during the outage may appear in visitor
history without triggering a new doorbell automation. Check `media_readiness.event_feed_ready`
in the [diagnostics](3-troubleshooting.md) when status updates but events
are missing.

## Doorbell Card

The integration ships the **BTicino C3X2 Doorbell** card and loads it
itself. Its editor offers seven card types:

| Card type | Shows |
| --- | --- |
| **Station (indoor monitor)** | The current call of the whole station: picture, answer and end, door and stair light, Home Call. Optionally pinned to one entrance. |
| **Outdoor entrance** | One outdoor unit with camera: its picture, its door and its saved images. |
| **Outdoor entrance without camera (audio only)** | One outdoor unit without camera. |
| **Actuator** | One door or light device. |
| **Intercom** | One intercom: call it and hang up. |
| **Camera** | One CCTV camera: its picture and its saved images. |
| **Session diagnostics** | Read-only view of the current and previous session, pickup, picture timing and errors. |

For a support dashboard, add **BTicino C3X2 Doorbell**, select **Session
diagnostics** and choose the indoor station. The card only reads entities
already available in Home Assistant. It does not open a camera, take a call
or request the microphone. [How to read the values](../reference.md#session-diagnostics).

Choose **Doorstation + Home Call** (default), **Doorstation only** or
**Home Call only** under **Mode**. You can hide door or light buttons,
choose an entrance's controls, browse saved media and adjust the Home Call
ringback tone and volume. Opening an idle dashboard leaves the camera off.

## Live Picture, Ring Answering and Home Call

On firmware 1.2.1, turn on **Enable live video** in
[Video → Live video](configuration.md). New entries have it enabled by default.

| To do this | On the station card |
| --- | --- |
| Watch an entrance | Choose **Show entrance**. Use **End** to release it when finished. |
| Answer a ring | Wait for the entrance image. Choose **Answer** to accept the call and hear the visitor. In automations, the `answer_call` and `hangup_call` actions do the same. |
| Speak to the visitor | Open HA over HTTPS and grant microphone access. Without it, the card shows **Listening only**. |
| End a conversation | Choose **End**. The card can rejoin an active call after a dashboard reload or a lost picture. |
| Call someone inside | Choose **Call indoor station**. Answer on the indoor station. The card can end the call even while it is ringing. |

Select **Home Assistant** or **Manufacturer app** with **Call destination**
on the station device page. Changes apply
to future rings. With live video off, calls go to the manufacturer app.
The indoor station still rings.

### Which control should I use?

- **End** closes your live view. A different viewer may keep the camera active.
- **Answer** takes the current entrance call. A preview or a microphone
  permission prompt alone does not answer it.
- **End** ends the conversation. If you answered in the browser and close
  it, the call ends a few seconds later unless you return.
- **Call indoor station** calls the indoor station. Use the entrance camera for a
  view outside.

If the picture never appears, check [the session and stream](3-troubleshooting.md#no-live-picture)
before retrying. Repeated starts can operate the camera relay.

### Adjust the live image

Tap the sliders during a view or ring. Opening the controls leaves the
call unanswered. Adjust brightness, contrast or saturation in 10% steps.
Sharpness ranges from −1 to 3 and hue from −128 to 127 where supported.
Set `show_picture_controls: false` to hide the icon.

Changes affect the shared picture, including new recordings. HA remembers
confirmed changes and reapplies them at the next view or ring. **Driver
defaults** clears the saved overrides for **Shared**. For **Day** or
**Night**, it stores the default values in that profile.

### Picture Quality

**Configure > Video > Picture quality** (shown with the live picture on) sets, for
every new view or call and without a station restart:

- **Picture size:** **Device default** or one of the listed
  sizes from 1920 × 1080 down to 400 × 288, each with its aspect ratio.
  A size larger than the camera's own picture cannot add detail.
- **Frame rate:** slider, 1–30 pictures per second.
- **Bitrate:** slider, 100–30720 kbit/s.

Leave optional encoder fields empty to keep the station's values.
**Maximum H.264 compression** limits the quantizer used for WebRTC. Lower
values may cost bandwidth. **Keyframe interval** counts frames. At 15 fps,
eight frames span about half a second. A shorter interval may help a viewer
joining midstream. Both controls are experimental.

For **25 fps**, start with **960 × 576**, **25 fps** and **4000 kbit/s**.
Leave both compression and keyframe interval empty so the station uses its
own keyframe spacing. A low maximum QP
can push traffic well above the target bitrate, especially with frequent
keyframes. If playback stutters, clear both overrides before raising the
bitrate. Measure steady playback separately from the first two seconds,
when buffered pictures can arrive in bursts.

**Picture profile** starts on **Shared**. For separate settings, choose
**Day**, open a new view and adjust the sliders. Repeat for **Night**.
The first adjustment stores all available slider values for that profile.
**Driver defaults** sets only the selected profile to the driver defaults.

With **Automatic**, HA selects once per view or ring. It chooses Night
below the threshold (37% by default) and Day at or above it. The station
may omit the brightness reading. In that case the sliders stay hidden
and HA leaves the image unchanged. The camera attributes
`picture_profile` and `picture_luma_percent` show the selection and reading.
An empty profile leaves the current device values in place.

### Audio settings

Open **Configure → Audio** to adjust each area separately.
Choose **Restore audio defaults**, confirm and choose **Finish** to apply the recommendations for new installations
for incoming audio, microphone, buffers, diagnostics and expert settings.
Settings under **Speech and AI** stay unchanged.

**Fixed gain on the station** applies at the entrance, even with automatic
volume off. HA sets 12 dB by default. To come close to the station's own
receive profile, select **Station** noise reduction and turn off the hum
filter, voice clarity and automatic volume. **Fixed microphone gain in HA** affects
your voice going to the visitor. It defaults to 0 dB.

### Learn the hum filter

On an outdoor unit with video, choose one of the two configuration buttons.
Leave the entrance quiet for 20 seconds. HA opens a view with incoming
sound and closes it automatically. The browser microphone stays off.

- **Learn hum filter · Device** selects Natural or Strong for the whole
  station from the detected frequencies. The button shows the measured
  frequencies within the device range and the selected mode. Frequencies
  above 312 Hz are ignored. If all peaks are above that limit, use HA.
- **Learn hum filter · Home Assistant** saves narrow cuts per entrance.
  HA compares the same audio before and after filtering during the second
  half. Only stable frequencies reduced by at least 6 dB each are saved.
  The button shows frequencies, median reduction in dB and time.
  Entrances without a learned profile play unfiltered in Learned mode.

Learning on either side keeps the other profile saved. Only one side
filters at a time. A call interrupts learning. If the measurement fails,
the previous settings are kept. No recording is saved.

To remove a result, open **Audio → Restore audio defaults**. Only saved
measurements have checkboxes. Clear the station measurement to remove
its result while keeping the selected Natural or Strong mode. Clear HA
filters to remove the learned frequencies for all entrances. If Learned
is active, this turns filtering off. Leave **Reset all audio settings**
unchecked to preserve gain, voice processing and other audio choices.
Return to the main menu and select **Finish**.

### Level and hum calibration

Open the entrance view with sound on the doorbell card in a second tab.
Enable the browser microphone if you want to calibrate it too. Anyone at
the entrance can hear it. Use one viewer. Choose **Audio → Level and hum
calibration**, enable **Start measurement** and submit.

1. Keep both sides quiet for two seconds.
2. Speak at the entrance for five seconds.
3. Speak into the browser microphone for five seconds.
4. Submit after 12 seconds, select the proposed changes, then end the
   view before choosing **Finish**. Check the result in a new view.

For hum calibration, set **Hum filter** to **Off**, save and reopen the
view first. During the quiet interval HA looks for stable narrow peaks
in the received sound. The detector holds half a second of samples in RAM
and discards the buffer at the end. No audio is saved. **Measured** uses
only those frequencies in HA. Choose it or keep your settings. The
station's own filter is learned with [**Learn hum filter ·
Device**](#learn-the-hum-filter). Every HA hum mode disables the station
hum filter.

HA keeps level statistics in memory. It estimates gain from the median active
level, targeting −20 dBFS with 3 dB of peak headroom and at most 6 dB
change per run. Constant or insufficient input yields no suggestion.
The incoming level is measured after station processing. Station automatic
gain control skips the incoming adjustment. The microphone measurement
precedes HA gain and includes any browser processing. Both settings apply
to the station entry across entrances and browsers. This measures digital
levels, not acoustic loudness at the outdoor speaker.

### Incoming audio

Use **Incoming audio** for what you hear from the entrance. Changes at the
station affect the source. HA filters run locally on received sound and can
also affect new recordings.

- If voices sound thin, try **Natural**. For steady hum use **Precise** or
  **Adaptive**. Both replace the station's bass cut with narrow filters in HA.
- If voices sound metallic, try **Preserve speech**. It reduces suppression
  by a quarter in the speech bands. **Spectral** turns station suppression
  off and applies up to 6 dB in HA instead. To adjust station strength,
  choose **Station** or **Preserve speech**.
- Choose one voice enhancement and one volume mode. Station gain control
  includes its target level in the choice. The HA compressor limits peaks.
- **Incoming audio > Hum, noise and wind** groups the noise filters.
  Station gain control disables and hides pause attenuation.

### Outdoor speaker

Adjust what the visitor hears. The bundled card requests browser gain control
by default. Choose **Off**, **Peak limiter only** or **Compressor with peak
limiter** to request that the browser disable automatic gain. Browsers may
ignore this request. Echo cancellation and noise suppression remain requested.
Home Call keeps its own microphone behaviour.

Try the high-pass filter for rumble, voice presence for dull consonants or
the de-esser for sharp S sounds. Microphone filters require re-encoding.
Normalisation is enabled on new installations. It adjusts a prepared announcement as a whole, independently of
the microphone. It can reduce loud clips or boost quiet clips by up to 12 dB.

### Audio connection and diagnostics

New installations use FEC with PLC fallback and audio timestamps. For uneven Wi-Fi, try the buffer for the affected
direction. This may add delay. Opus FEC uses redundant data from the station.
PLC estimates one lost 20 ms packet. Combined mode prefers FEC when available.
Both depend on local Opus support. Audio timestamps preserve short gaps to
reduce drift against the picture. Diagnostics include packet statistics
during an active session without saving audio.

## Outdoor Units

Open an outdoor unit under the station to find the following entities.

- **Doorbell ring event** and a **Call** sensor (Idle, Ringing, Answered,
  Viewing), when the station reports its calls;
- **Door unlock**, when the station's configuration names a lock for it,
  and a **Door** event that fires with every press of that lock, whoever
  pressed it, when the station also reports its calls;
- **Camera** and **Save images**, with the live picture on;
- **Door contact** sensor, once a door contact report names the unit.

An outdoor unit that the station does not list appears after its first
ring.

## Door and Stair Light

The station's configuration lists its doors and lights. Home Assistant
creates a button for each visible module with a unique bus address.
Doors also require secure lock to be explicitly off. A door that belongs to a known
outdoor unit appears as that unit's **Door unlock** button. Each press sends
one request. Its confirmation does not tell you whether the door opened.
If a request times out, check the door before trying again.

## Visitor Images and History

With the live picture on, Home Assistant saves one image for every ring and
every start of a view. A ring's image is the station's own ring photo.
Images are in **Media > BTicino C3X2 > \<station\> - Stream images** and in
the card when **Browse saved media** is on. Saving pictures of visitors can
be regulated where you live; see the [privacy notice](../../PRIVACY.md).

**JPEG quality of the original** changes the station encoder for new photos,
including those used by the app. Leave it empty for device settings.
The separate HA quality setting only controls images encoded by HA.

In **Configure > Video > Visitor images**, **Take photo after video starts** sets
when the station takes its automatic JPEG, including the photo used by
the app. Choose 0 for the device default or 1–4 seconds.
The default is 3 seconds. Timing starts with the video and assumes 25 frames per second. A short call can end before a photo is taken.

Under **Saved images in Home Assistant**, the wait applies only to a manual live view.
HA checks for the photo after the longer of the two delays. For example, a
station photo at 3 s and a 5 s wait mean HA checks after 5 s. Waiting longer
does not change the original picture. If the photo is missing, HA can use
a frame from the stream. Doorbell photos skip this wait. You can also set
retention (default 14 days), JPEG quality (50–95, default 90, also used
for camera stills) and the date and time stamp. At most 1,000 images and 128 MB per device are
kept. The retention also applies while the live picture is off. A ring's image belongs to the ringing outdoor unit, a view's image to
the outdoor unit or CCTV camera it shows. The **Save images** switches on the
station, on each outdoor unit and on each CCTV camera turn saving off.

## Quick Replies

When you cannot talk, Home Assistant can say one sentence to the visitor,
for example "Please leave the parcel at the door." It answers the ringing
call, says the sentence at the outdoor unit with text-to-speech and hangs
up. This needs no microphone.

- **Card:** enter your sentences under **Quick replies** in the card editor.
  While a call rings, each sentence is a button under the picture: up to
  five, each up to 200 characters.
- **Phone:** enter up to three sentences in the
  [Android or iOS phone alert](#blueprints).
- **Automations:** `bticino_c3x2.reply_to_call` with `message`
  ([Reference](../reference.md#actions)).

**Configure > Speech and AI > Quick replies and announcements** sets the speech service and the language; left
empty, Home Assistant's default engine speaks. A reply requires **Home Assistant** as the **Call destination**. If the visitor has left or someone
answered at the station, nothing is said. A recording and a reply do not run
at the same time: the second one is refused.

## Visitor reception

Optional, off until you run the action. Set **Call destination** to **Home Assistant** and choose an Assist pipeline with Wyoming speech recognition
and speech synthesis running on your own network. Use the same language for
the prompts and the pipeline. Test both engines in Assist first.

In an automation triggered by a new state of the outdoor unit's doorbell
event, select **Greet and listen to a visitor**. Replace the camera and pipeline IDs below
with your own. The call ID must come from the triggering ring.

```yaml
action: bticino_c3x2.receive_visitor
target:
  entity_id: camera.entrance
data:
  call_id: "{{ trigger.to_state.attributes.call_id }}"
  pipeline_id: "your_pipeline_id"
  greeting: "Hello. Are you delivering a parcel?"
  phrase: "parcel"
  reply: "Please leave it by the door."
  fallback: "Please try again later."
  listen_seconds: 8
```

The action prepares both responses before answering. It looks for the
phrase as consecutive whole words, ignoring case. It cannot infer meaning.
Even “no parcel” matches “parcel”. Silence or a timeout selects the fallback.
The action ends the call after speaking unless someone takes over in HA.
It does not run voice commands. See the [privacy notice](../../PRIVACY.md#visitor-reception).

## Recording a Ring

Recording a visitor's picture and voice can be regulated where you live;
see the [privacy notice](../../PRIVACY.md).

The card does not record. Create an automation from the blueprint **BTicino
C3X2 Ring capture**: select the outdoor units under **Entrance**
and the length (5 seconds by default, 1–15). **Include audio** is on by
default and **answers the call** to record sound; the recording hangs up at
its end, unless somebody answered or joined the call meanwhile. Turn it off
for pictures only; then the call keeps ringing.

MP4 files go to `/media/c3x2/` and show up in the card's history and in
**Media > BTicino C3X2 > \<station\> - Ring captures**. The image retention
removes a recording from these lists, never its file; manage the files in
Home Assistant. A ring's clip can be about a second longer than asked for, as
it begins with the pictures that were already there. A recording without a
ring starts 3 seconds after the picture, once the camera has switched on.
Recording without a ring and all fields:
[Reference](../reference.md#actions).

## Camera microphone

See [Talk through the Home Assistant camera view](native-talk.md) to use the microphone without the card.

## Missed calls and one-time entry

The [missed call sensor and event](missed-calls.md) use the visitor history.
For a spoken message after a delay, see [automatic replies](auto-reply.md).

**Anyone who rings at the selected entrance during the window can open the
door.** Use this only when supervising an expected arrival. The station
reports the entrance, not the visitor's identity. Both call and caller
reports rely on the same station connection.

In **Developer tools → Actions**, select **Unlock once on next ring**
(`bticino_c3x2.arm_next_ring`) and the outdoor unit's door button.
Set 1–30 minutes (default 5), or send 0 to that target to cancel.
Administrators and automations or scripts can arm it.
Keep one window per station. The action requires a known station address,
an available lock and a live video doorbell call with an exact caller match.
A conflicting entrance, connection loss, reload or timeout clears the window.
There is no retry. A cancellation cannot retract a command already sent.

Listen for `bticino_c3x2_next_ring` with the button's `entity_id` and
`status` of `armed`, `cancelled`, `expired`, `requested`, `failed` or `unknown`.
An unknown result means the door may already have opened.
A confirmed request does not report whether the door moved.

## Visitor Description and Transcription

Both are off until you choose a service under **Configure > Speech and AI**.

- **Image description service:** with live video enabled, the visitor image saved for
  a ring is described in one sentence. It appears in the **Visitor description** sensor and on the
  image in the card. **Instructions** replaces the built-in question.
- **Speech recognition service:** what a visitor says in a ring recording with
  sound or in a new video message is written down. The text appears with the
  recording in the card's history; the one of the newest video message is an
  attribute of **Unread messages**.

Image and sound go to the service you choose, which can be a cloud service:
[Privacy](../../PRIVACY.md#visitor-description-and-transcription).

## Video Messages

When the station reports its message archive, its video messages are listed
in **Media > BTicino C3X2 > \<station\>**, newest first. Home Assistant
reads a message from the station when you play it and puts the station's
AVI or MKV file into an MP4 with PyAV. The H.264 picture is copied unchanged;
only the sound is converted to AAC.

Playing a message marks it as read, as opening it on the panel does. The
station stores that itself. With **Visitor recordings** on device storage
(the default) it stays after a restart; in the RAM modes it does not.

## Station Settings and Sensors

- **Ring volume**, **Outdoor conversation volume** and
  **Indoor conversation volume** (0–100 %). Home Assistant reads the stored
  value back after each change.
- **Do not disturb**: **Ringtone on**, **Silent for a while** or **Always
  silent**. **Silent duration** sets the hours of a silence
  for a while (1–12); the station ends it by itself. The station's panel
  keeps the setting and shows it. A schedule set
  on the panel shows as unknown; choosing a mode replaces it.
- **Answering machine** turns the station's voice messages on and off.
  The attribute `greeting_message_enabled` shows whether the
  greeting is on.
- **Panel brightness** keeps the last reported level while the display
  sleeps. Wake the display before changing it. Enable **Panel backlight**
  to track whether the display is lit.
- **Open Smart Home on the station display** shows your configured pages
  on the physical station.
- **Wi-Fi power save** under Configuration is on by default: the station's
  Wi-Fi chip sleeps between packets. Turn it off
  for faster answers on the network, for example quicker live video and call
  setup. The chip then stays awake and uses a little more power. The agent
  applies the setting at once and checks every 30 seconds whether the driver
  came back with power save on. Nothing is stored permanently on the station: after a
  station restart Home Assistant sets it again with the next connection.
  Turning the switch on again lets the chip sleep again.
- **Reboot** under Configuration restarts the station. The agent and every
  patch live in RAM and go with it; Home Assistant installs them again as
  soon as the station answers.
- **Unread messages** includes the total and latest recording time when available.
- **Controls** includes call destination, ring volume, do not disturb and
  answering machine. Silent duration is available only during temporary silence.
- **Configuration** includes conversation volumes, panel brightness, image
  storage, Wi-Fi power save and reboot.
- **Diagnostics** includes Agent, Processor, Uptime, Flash storage and Active
  session. Available memory, Wi-Fi signal and Panel backlight are disabled
  by default.

## Station Patches

On firmware 1.2.1, open **Configure → System and maintenance → Station
software → Temporary station settings**. **Keep Wi-Fi connected** is on by
default. It avoids unnecessary Wi-Fi restarts while the router responds to
a ping. A weak signal or a roaming interruption can still cause a disconnect.

The integration applies temporary changes in RAM. Live video controls
`original-am` and [incoming audio](#incoming-audio) controls `door-sound`.
The option [Free the video channel while the screen is on](#free-the-video-channel)
controls `free-channel`; it needs `original-am`.
To check which changes took effect, download diagnostics and review
`data.station_install.patches`. If a required file differs from the
expected version, the integration skips the corresponding change.

### Free the video channel

By default, while a station's screen is on, a view on another station or
in Home Assistant does not start until that screen goes dark. Open
**Configure → Video → Multiple indoor stations** and turn on
**Free the video channel while the screen is on**, then choose **Finish**.
The C3X2 then no longer reserves the channel when its screen wakes. A
running view or call still blocks as before, and door calls ring and show
their picture as before.

The option is off by default and appears with live video on firmware 1.2.1.
Saving restarts the station's call services once. While a call or session
runs, saving waits until the station is idle. Switched on while the screen
is lit, it takes effect after the screen next goes dark. Nothing is stored
permanently on the station: Home Assistant applies the choice again after a station
restart. Turning it off restores the default. Other stations on
the bus keep their own behaviour.

## Automations

For direct calls and broadcasts see the [intercom filters](../reference.md#device-triggers).

### Choose a doorbell

| When to react | Choose one event entity |
| --- | --- |
| Any outdoor entrance rings | **Station ring** on the indoor station. The entrance may still be unknown. |
| A particular entrance rings | **Doorbell ring event** on that outdoor unit. Use this for entrance-specific blueprints. |
| Someone presses the wired button outside the apartment | **Floor bell** on the indoor station. Enable it first in the station's entity list. It has no camera. |

Each uses the Home Assistant doorbell device class and the `ring` event.
An outdoor press can update both the station and the identified entrance.
Choose one trigger per automation to avoid duplicate notifications.

Every other event has its own entity, on the device it belongs to:

| Event entity | Device | Reports |
| --- | --- | --- |
| **Door** | Outdoor unit | The unit's lock was pressed, and by whom. |
| **Stair light** | Station | The stair light was switched on. |
| **Activation** | Actuator | The actuator was pressed. |
| **Intercom call** | Station | A call between indoor units, and its end. |
| **Call outcome** | Outdoor unit | A call of this entrance was answered, ended or missed. |

Each device offers the device triggers of its enabled event entities; see
the [trigger list](../reference.md#device-triggers). In the station card
editor enable **Show station event history** to see the last 25 events of
the station and its devices. Expand **Events** below the controls to read
them. The option applies to a station card without a fixed entrance and
needs the **Station ring** entity enabled.
Under **Configure > Devices and buttons**, use **Add or edit buttons** to
add a missing door, light or actuator button. Choose **Assign buttons to
entrances** to link a door and light to each entrance. See
[manual functions and assignments](../reference.md#add-or-edit-buttons).

**Configure > Devices and buttons > Event filters** limits door, stair
light and actuator events to requests made on this station
([Reference](../reference.md#event-filters)).

### Blueprints

The integration copies these blueprints to
`blueprints/automation/bticino_c3x2/`; they are listed under **Settings >
Automations & scenes > Blueprints**. An update replaces only copies you have
not edited. A blueprint you changed in Home Assistant stays as it is; delete
it to get the current version at the next start. HA refreshes only registered
automations that use an updated blueprint. Reload automations without an ID
manually. If the blueprint folder is not writable, the station still works.

| Blueprint | Does |
| --- | --- |
| **BTicino C3X2 Automatic quick reply** | [Speaks a reply](auto-reply.md) after 1–60 seconds if the visitor is still ringing. |
| **BTicino C3X2 Calendar reminder** | Displays the calendar title and local start time for 12 seconds. |
| **BTicino C3X2 Doorbell notification** | Runs your own action on a ring. Does not answer. |
| **BTicino C3X2 Ring Call Android phone alert** | Rings an Android phone with **Answer**, **Hang up** and **Open**; optional [quick replies](#quick-replies). |
| **BTicino C3X2 Ring Call iOS phone alert** | Rings an iPhone (critical sound) with **Answer**, **Hang up** and **Open**; optional [quick replies](#quick-replies). |
| **BTicino C3X2 Ring capture** | Records a clip on a ring. With a phrase entered, it compares what was said in that recording with the exact phrase (needs a speech-to-text entity) and can open the door of the outdoor unit that rang (off by default). |
| **BTicino C3X2 Visitor description announcement** | Says the visitor description of a ring on speakers in the house. |

For calendar reminders, select a calendar and an indoor station with Smart Home enabled. The reminder appears 15 minutes before the event by default. Choose a different lead time if needed. All-day reminders count back from midnight and show only the title. The message fits 48 characters. Enable **Wake the display** to show the title even when Smart Home is closed. Anyone nearby can read it. Busy stations can miss reminders.

The doorbell blueprints ask for the **Entrance**: one or more outdoor units.
They react to the **Doorbell ring event** of those units, which names the
entrance. The phone alerts and the ring capture require **Home Assistant** as the
**Call destination**. **Answer** opens the dashboard you enter, and the
doorbell card there takes the call that rings when the page opens; a later
call is not answered by it. Talking needs Home Assistant over HTTPS
and the microphone permission of the app. A phone alert ends when an unlock is requested for
the ringing unit. If **Answer** or a quick reply fails while the
visitor still rings, the alert comes back.

Events on Home Assistant's event bus: [Reference](../reference.md#events).

### Spoken announcements indoors

On firmware 1.2.1 with SSH configured, enable the **Indoor speaker** entity
on the indoor station. This experimental player is disabled by default.
Choose a text-to-speech provider in Home Assistant. For fully local speech
use a local provider such as Piper. Replace both example entity IDs.

```yaml
action: tts.speak
target:
  entity_id: tts.piper
data:
  media_player_entity_id: media_player.indoor_speaker
  message: "Your next appointment starts in fifteen minutes."
```

The announcement volume starts at 40%, keeps your setting across restarts and has a software ceiling.
It leaves the station volume unchanged. Use **Stop** to interrupt speech.
Calls take priority. Send one short announcement at a time (up to 40 seconds).
The player also offers [15 chimes and seven ringtone assignments](chimes.md). Audio is streamed over SSH
without saving a recording on the station. Indoor playback is supported on
firmware 1.2.1.

Next: [3. Troubleshooting](3-troubleshooting.md).

## Call controls and timed media

During a ring the card uses `bticino_c3x2.unlock_call` with the entrance
door button as its target and the current `call_id`. This opens a physical
door. The integration checks the active call, caller, session and button
assignment again before sending. If the calling entrance cannot be
confirmed, the action fails. The idle door button remains a manual action.

Use the following actions in automations with live video enabled.

| Action in `bticino_c3x2` | Target and effect |
| --- | --- |
| `start_live_view` | Target the station camera or an entrance camera. Hold the view for another viewer to join. Start returns after the first picture. |
| `stop_live_view` | Release the hold for the same target. Other viewers can keep the picture running. |
| `start_home_call` | Target the indoor station camera to ring the station. The action waits for media readiness. It supplies no microphone or speech. |
| `stop_home_call` | End the Home Call initiated by the action. |

Both start actions accept `duration_seconds` from 1 to 600, including
setup time. The default is 30. A busy station can reject a start. Stopping
an automation leaves independent browser calls alone.

## Messages and stair light

With Smart Home configured, choose the station's **Smart Home message**
entity in **Notifications → Send a notification** (`notify.send_message`).
Enter 1–48 characters. This wakes the panel if idle and shows the message
for 12 seconds. A call blocks delivery. Use `bticino_c3x2.panel_message`
with `wake: false` for delivery only while Smart Home is open.

Under **Devices and buttons → Event filters**, set **Stair light duration**
to the actual timer setting in seconds. Zero disables the estimate.
Each observed activation restarts the matching button's
`estimated_on_until` deadline. The card calculates the countdown locally.
Loss of the event connection clears the estimate. It is not lamp feedback.
