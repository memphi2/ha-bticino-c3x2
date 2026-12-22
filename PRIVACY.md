# Privacy Notice

## Before enabling the integration

Keep the agent on a trusted LAN. TLS 1.3 protects requests and responses
between Home Assistant and the agent, including ring photos, video messages,
events, commands and access tokens. HA generates a separate random key for
each station entry and provisions it over SSH. The station keeps it in RAM.
Protect HA backups like the station credentials.
Check who can access the indoor panel and HA media, the recording location
and the selected speech providers. Review [storage options](docs/c3x2/1-setup.md#what-stays-on-the-device)
before moving visitor recordings into RAM.

You operate this installation. Saving pictures of visitors, recording or
transcribing their voice and sending either to a provider can be regulated
where you live, for example by notice, consent or retention rules, in
particular when the camera sees shared or public areas. Check the rules that
apply to you before enabling these features. This project gives no legal
advice.

## Smart Home display

During setup, review **Allow editing on the wall display** and **Voice
assistant on the station** separately. Both start enabled. On a shared
station, turn off both before continuing unless everyone nearby should
have those permissions. Changing one does not disable the other.

Anyone near the display can see the selected information, including person
locations, appointment titles and times, power readings and messages. While
wall editing is on, a person at the display can find and see nearly every
entity: only hidden, diagnostic and configuration entities and password text
fields are left out.
Review area assignments before adding a room: its lights, covers
(including garage doors and gates), valves, switches, number and select
entities, persons, calendars and the station's own entities without a
category appear with working controls, also for devices assigned to that
area later. Avoid sensitive text in
messages, especially when an automation wakes the panel.

Anyone at the panel can open the selected cameras. While wall editing is
on, anyone at the panel can also add any camera or image entity, open its
live picture and switch periodic previews on. Home Assistant
requests their images or streams and sends picture data over the authenticated
panel connection. Camera URLs and credentials stay on the HA side. The panel
does not save video. Camera providers may use external services or start
recording independently. Periodic camera previews default to off. A visible
UniFi Protect tile can still request one image. A C300X doorbell tile can
show its cached image. The visitor page shows each visit's entrance, time
and outcome and its photo, and plays saved ring videos.
HA can resize high-resolution streams locally while the live view is open.
Anyone with physical access can also run scripts assigned to a tile. A
media player tile with a media library shows the names in Home Assistant's
media library and plays them on that player.

Panel actions and voice actions at the station run as Home Assistant
itself: per-user permissions do not restrict them and the logbook shows no
person.

The station has a notification entity. Any Home Assistant user who may
control it can put a text of up to 48 characters on the display and wake
it. The action `bticino_c3x2.panel_message` is for administrators and
automations.

The actions `start_live_view`, `stop_live_view`, `start_home_call`,
`stop_home_call`, `unlock_call`, `camera_picture`, `answer_call`,
`hangup_call` and `reply_to_call` are open to administrators, automations
and users who may control the entrance camera. `start_home_call` rings the
indoor station; `unlock_call` opens the door of the ringing entrance;
`reply_to_call` sends its sentence to the text-to-speech service. See the
[action reference](docs/reference.md#ring-actions).

**Voice assistant on the station** is on by default. A tap on the talk button
in the panel's title bar opens the station's microphone; there is no wake
word. To switch it off, open
**Settings → Devices & services → BTicino C3X2 → Configure → Smart Home →
Header and display** and clear **Voice assistant on the station**: the talk
button and the Assist satellite entity are then removed. While it is on, anyone at
the panel can talk to the Home Assistant assistant chosen for the station
without signing in, and use everything that is exposed to that assistant.
The microphone opens only for a tap on the talk button, for a press of
**Talk to Assist** in Home Assistant, or when Home Assistant starts a
conversation or asks a question on the station, also with the panel closed. It closes with the end of the speech, after one minute at
the latest, and at once for a ring or a call. If the assistant asks back,
the microphone opens again after its answer, each time for at most one
minute.

With the panel closed or the wall editor open, the station shows no sign
that its microphone is open, and a press of **Talk to Assist** plays no
sound. Any Home Assistant user who may control the **Talk to Assist** button
or the Assist satellite entity, and any automation, can open it this way for
up to one minute per turn; `assist_satellite.ask_question` returns the
recognised words to the caller. Switch the voice assistant off, or restrict
these two entities, if that is not wanted. Home Assistant passes the
speech to the speech recognition and the recognised words to the
conversation service of that assistant; with cloud services there, both
leave your network. The integration does not record or keep the speech, and
the panel shows the recognised words and the answer only during the run.
Home Assistant itself keeps the recognised words and answers of the last
runs in its Assist debug view, stores spoken answers in its text-to-speech
cache, and saves the sound if Assist audio debugging is configured; the
chosen conversation service may keep its own history. The answer text goes
to the assistant's speech output service. What is done by voice runs as Home
Assistant itself, as panel actions do.

While **Expose new entities** is on, which is Home Assistant's default,
Home Assistant exposes new climate devices, covers (including garage doors
and gates), fans, humidifiers, lights, media players, scenes, switches, to-do
lists, vacuums and water heaters to Assist, as well as binary sensors for
doors, garage doors, windows, openings, motion, presence and lock state, and
sensors for temperature, humidity, carbon monoxide, carbon dioxide, air
quality index, PM2.5, PM10 and volatile organic compounds; hidden, diagnostic and configuration
entities stay unexposed. Anyone at the display can operate what is exposed
by voice, also entities without a tile and while wall editing is off. Locks,
alarm panels, buttons and scripts are exposed only if you add them. Check
**Settings → Voice assistants → Expose** before leaving the voice assistant
on.

The voice assistant passes the speech of whoever talks at the station,
household members, guests and children included, to the chosen services.
Tell them, and prefer local speech services.

An announcement with a media address makes Home Assistant download that
file itself; the server behind the address sees Home Assistant's address.

### Layouts, location and history

Wall editing is on by default. While it is on, anyone at the station can
browse supported entity names and IDs, add controls, operate them, and
change shared layouts for everyone. That includes the energy and visitor
pages, the alarm page's extra action without PIN, the shared camera
settings and the return time. The wall search leaves out hidden,
diagnostic and configuration entities and password text fields. Everything
else can be added and used by anyone at the display: automations, sirens,
valves, notification entities, garage doors, scripts and cameras, and this
integration's own door release, staircase light and station restart buttons
and its switches and selectors that are not configuration entities. The
visitor page can be added back from the wall as well. Existing lock and alarm permissions still apply; they cover nothing
else. Switch wall editing off with **Allow editing on the wall display**
under **Smart Home**. Search terms and
draft edits travel over the panel connection. HA holds the draft in memory
until you save, discard or leave the session. Switch wall editing off when
the display is accessible to untrusted people.

Saved layouts, entity IDs, gesture choices and labels are stored in the HA config entry.
Avoid putting secrets into labels or text cards.

Tapping a person or device tracker tile shows its current location to anyone
at the station if coordinates are available. This detail view omits trails.
Location trails and charts can expose Recorder history to anyone at the
station. While wall editing is on, anyone at the station can create a map or
history page for any person, tracker or other entity, covering up to 24
hours. **Online street maps** is off by default. Maps then show a grid
or locally supplied tiles. When enabled, opening a map or tapping a person
or tracker can send tile requests to the OpenStreetMap Foundation. The
requests disclose the displayed area, HA's public IP address and the
application identifier `BTicino-C3X2-Panel/<version>`. The identifier
contains no email address, URL or installation-specific value.
Tile indices can reveal a home or a person's location. Names, precise marker
coordinates and trail points are drawn locally. HA caches tiles in memory
across sessions until eviction or restart. Pages configured for local tiles
stay local even when a file is missing. An image entity used as a
background can contact its own provider. HA keeps the fitted background in
memory while that page is open. Leaving a page does not erase the underlying
HA history, visitor files or map tiles.

## Local Data Flow

The station connection runs on your local network. Your chosen HA camera,
speech and analysis providers may process data outside that network.

- **SSH from Home Assistant to the station.** Home Assistant logs in with the
  SSH access you enter, reads the station's model, firmware and the MAC
  address of its Wi-Fi interface (its identity), and uploads the agent into
  the station's RAM. It does this at setup, after every station restart and
  when the integration brings a new agent release. The Smart Home display
  and sound played on the indoor station also run over SSH, for as long as
  they are in use.
- **The agent on the station.** A small program of this project answers
  Home Assistant over HTTPS on the agent port (default `8477`). Every request
  except a health check needs the agent token. The agent reads the station's
  local bus messages, its stored recordings and ring photos, and some system
  values (uptime, memory, CPU, Wi-Fi, panel backlight), and passes them to
  Home Assistant.
- **Firewall exceptions for Home Assistant.** The installation adds two
  firewall exceptions for the Home Assistant address on the interface SSH
  arrived at: TCP on the agent port and UDP on all ports (media). It adds no
  blocking rule; other hosts stay subject to the station's own firewall.
  Removing the installation or restarting the station removes the
  exceptions. If the station cannot be reached at removal, the agent, its
  configuration with the TLS key and both tokens and the exceptions stay in RAM until its
  next restart.
- **Video and sound.** Live video and call sound go from the station to Home
  Assistant and from there to the browser that shows the card; the browser's
  microphone sound goes the reverse way while you talk.

- **Phone alerts.** The phone blueprints send through the Home Assistant
  Companion app. Their text and the time of the ring pass through its push
  service, together with the camera's entity ID, the dashboard path, the
  notification's tags and action IDs and the quick-reply sentences. No
  picture is sent.

The project maintainers do not operate a service that collects or receives
device data. The integration sends nothing to the maintainers.

The integration does not change the station's own connection to the
manufacturer's service or its app pairing. While **Call destination** is set to
**Home Assistant**, the station hands the entrance's calls to Home
Assistant, and the manufacturer's app does not ring for them, also while Home
Assistant is not running. The setting lives in the station's RAM: after the
station restarts, the app rings again until Home Assistant has set the
station up again. A ring that already reached the manufacturer's service
before Home Assistant took it stays with the app.

## Data Stored by Home Assistant

Home Assistant may store:

- Config entry values: the station's address and SSH port, user name, SSH
  password or private key and its passphrase, the station's SSH host key
  (taken at the first connection and required for every later one), the
  agent port, the TLS key, the agent token and maintenance token, and your options.
- Entity state history if the recorder is enabled. Station events can include
  names, addresses, request sources and call times. The integration keeps
  the last 25 only in HA memory and sends them only to station cards that
  show the event history. The list is no state attribute, so Recorder,
  HA's saved entity states and backups do not contain it, and it starts
  empty after a reload. Individual events follow HA retention settings.
- Diagnostics generated through Home Assistant. They contain an allowlist of
  firmware, agent version, capabilities, counts of doors, lights and outdoor
  units, whether a description and a speech recognition service are chosen,
  whether the station is reachable, the installer's patch report, the
  display program's status, firmware version and hash, the status LED
  levels, the station's flash write counters and its storage's model name
  and wear indicators, and whether live video is ready (enabled, station
  reachable, outdoor unit configured, event feed ready, session active,
  last setup problem), and the voice assistant's state (enabled, supported,
  loaded, its state, whether the microphone is open, whether the chosen
  assistant has speech recognition and speech output, and how the last run
  ended; not which assistant is chosen and nothing that was said). While the
  station is connected they also contain the current and the previous
  session (kind, call ID, origin, phase, who answered, durations, errors and
  bus state codes), up to 24 recent session changes with their age in seconds,
  up to eight completed outdoor calls with relative timing and pickup
  evidence, calls that overlapped, counts of door, button and light requests by
  source, call sound statistics and the state of the Smart Home display and
  its camera view; no addresses, keys or credentials.
- Visitor images, when **Enable live video** is on: one image per ring and per view,
  in Home Assistant's media folder under `c3x2/snapshots/<device>/`. A
  ring's image is the station's own ring photo. Images are kept for 14 days
  by default (1 to 365 days), at most 1,000 images and 128 MB per device;
  they can carry a date and time stamp. Turning the **Save images** switch of
  the station or of an outdoor unit off stops new images there and hides the
  kept ones in the card and in this integration's media source only. The
  files lie in Home Assistant's media folder: every Home Assistant user can
  open them under **Media → My media**, also while the switch is off. Delete
  the files to remove them.
- The visitor history: ring times, entrance, whether the call was answered
  and the image that belongs to it, at most 1,000 visits, in Home Assistant's
  private storage (`.storage/bticino_c3x2.visitor_journal.<entry>`). A visit,
  with its description and transcript, is removed after the image retention
  (14 days by default).
  Removing the integration entry deletes it and the images past their
  retention; it keeps the other images.
- Ring recordings, only when you record: the MP4 in the media folder under
  `c3x2/`, which the integration never deletes, and the sound, three
  pictures and metadata of each recording below `c3x2/captures/`, with
  `latest.*` pointing to the newest. Starting a new recording deletes the
  sound, pictures and metadata of recordings older than an hour.
- The automation blueprints, copied to
  `blueprints/automation/bticino_c3x2/`.

Images, the visitor history and the station's recordings are served through
authenticated Home Assistant endpoints. They are also shown on the wall
display without a login, and the image and recording files lie in Home
Assistant's media folder. The live stream for Home
Assistant's own stream component is served without a Home Assistant login
at an address that carries a random token. The token is created when the
integration loads and stays valid until it is reloaded or Home Assistant
restarts. Anyone who has the address can open the entrance picture.

### What stays after removal

Removing the integration entry deletes the visitor history, the image
settings, the message transcripts, the display's sound setting and the
visitor images past their retention. It leaves:

- the other visitor images under `c3x2/snapshots/`;
- ring recordings (MP4) under `c3x2/`, with `latest.raw.wav`,
  `latest.capture.json` and `frame_01.jpg` to `frame_03.jpg` in that folder,
  and the working folders below `c3x2/captures/` that were younger than one
  hour when the last recording started (up to 64), with their sound,
  pictures and transcript;
- cards the repair flow wrote into a dashboard;
- the phrase check's files under `c3x2/analysis/`, or where the automation
  put them. The decision file keeps the expected phrase in clear text until
  you delete it;
- map tiles under `bticino_c3x2_maps` in the configuration folder;
- spoken replies, greetings and the voice assistant's answers in Home
  Assistant's text-to-speech cache;
- the automation blueprints.

## Data Stored on the Station

Home Assistant uploads the agent, credentials for its local connection and
optional display software into volatile storage. The station discards this
storage on reboot. HA can upload the software again on reconnect.

The configuration copy stays in RAM until a manual station restart, even
after integration removal. Settings changed in that copy are lost at reboot.
By default the visitor archive, Wi-Fi settings and station logs remain on
device storage. Review the [storage options](docs/c3x2/configuration.md)
before changing them. Firmware, open files and other services can still
write to persistent storage. The flash counters cover the whole device.

## Video and Audio

Doorbell video and sound go from the station to Home Assistant and from
there to the browser that shows the card or camera. The browser gets Home
Assistant's WebRTC ICE servers: by default the public STUN server
`stun.home-assistant.io`, which learns the public address of the browser's
network, and with Home Assistant Cloud also its TURN relays. When the
browser connects from outside your network or through Home Assistant Cloud,
Home Assistant uses the same servers, so picture and sound can pass through
such a relay. WebRTC encrypts them between Home Assistant and the browser; a
relay sees only encrypted packets and their addresses. Servers set under
`homeassistant: webrtc: ice_servers` in Home Assistant's configuration
replace the default STUN server. A camera that Home Assistant opens over
WebRTC for the Smart Home display uses that camera's own ICE servers the
same way.

Treat streams, saved images, recordings and backups that contain them as
sensitive data; who can see them is set by your Home Assistant users and
permissions.

Playing a video message marks it as read on the station, which keeps that
itself, and converts the station's file to MP4 with PyAV inside
Home Assistant; the conversion runs inside Home Assistant. Converted messages are
kept in memory for a short time only.

### Visitor reception

When explicitly invoked, visitor reception sends the guest's voice to the
Wyoming speech recognizer you selected in Assist and the configured prompts
to its speech synthesizer. Use local servers. The integration checks the
provider type but cannot verify what those servers do with the data.
The action returns a match flag and playback status with the call ID.
It does not save a recording or transcript. Assist debug traces may contain
recognized text, and audio debugging may retain sound. Check your Assist
and provider settings before enabling automatic answers.

### Visitor Description and Transcription

Nothing of this happens until you choose a service under **Configure → Speech and AI**.
With an **Image description service** (an AI Task entity), Home Assistant
sends the saved image of each ring, with the instructions, to that entity.
With a **Speech recognition service** (a speech-to-text entity), it sends
the sound of each ring recording and of each new video message. A cloud
entity passes them to its provider, a local one keeps them in your network.

The description and the transcript are kept with the visit in the visitor
history, the transcript also in the recording's metadata file until a new
recording deletes it (see above); a video message's transcript is kept until
the message is deleted on the station. The phrase check writes the
transcript and the expected phrase to a JSON file. The recorder, if enabled,
keeps the states of the **Visitor description** sensor, but not the
`latest_message_transcript` attribute of **Unread messages**.

For these two provider settings, downloaded diagnostics indicate only
whether each service is configured.

Manual and automatic quick replies send the sentence to the selected
text-to-speech engine or the HA default. Indoor announcements also use
the configured speech provider. A cloud provider may receive the text.
Numbered indoor chimes need no speech provider. Hum learning processes
incoming sound locally and stores filter settings without an audio recording.

## What Is Not Included

The repository intentionally excludes vendor firmware images, extracted
firmware, APKs, vendored source trees, network captures, local device backups, and
local secrets. The packaged binaries include third-party build components.
See [license notices](THIRD_PARTY_NOTICES) and the panel notices in the archive.
