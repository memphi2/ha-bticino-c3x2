# Optional C3X2 panel

The optional panel opens a 1024 × 600 LVGL window on
firmware 1.2.1. The standard installation archive includes the executable.
The station needs its configured SSH connection and a working event feed.
The favourite and the panel use separate channels on one SSH connection
per entry. Each checks station identity and RAM protection before launch.
Closing the last channel releases the connection.

[Panel setup and example screens](../c3x2/smart-home.md) · [Settings](../c3x2/configuration.md)

## Configure and open

1. Build the installation archive below. In the integration options choose
   **Smart Home**. Select up to 16 entities each for
   Favorites, Lighting, Climate, Shades, More and Alarms and areas. Use
   **Header and display** there to choose a weather entity or a temperature sensor
   for the header. Check **Smart Home → Locks and alarms with controls** and select **Finish** in the main menu. HA supplies the local clock. Empty pages stay hidden. Clear every selection to
   remove the launch button.
2. Select **Open Smart Home on the station display** on the station device in HA. The integration
   checks the agent identity and SSH host key, verifies the station again,
   checks the active RAM guard, and copies the executable into a private temporary directory in RAM.
   A sleeping screen uses the station’s saved brightness, rounded down to
   the hardware step. If the setting is unavailable, the panel uses level
   3 of 10. Opening on a lit display leaves its brightness unchanged. The window needs a
   compositor frame acknowledgement before HA reports a successful start.
3. Tap a card to expand it. Back closes a prompt or detail, then returns
   to the starting page. Back there exits. Calls, the configured idle
   timeout and explicit unloading take priority over the window.
   An action that takes longer than five seconds continues independently.
   The idle timeout defaults to 60 seconds after the last input.
4. A closed input channel or eight seconds without HA updates puts a
   displayed window into read-only mode. The agent signals calls locally.
   Without a recent local heartbeat the offline window yields the display.
   A separate 12-second watchdog covers a stalled event loop.
   Once HA verifies the station, lease and executable, a private Unix
   socket passes fresh SSH pipes to the existing window. It discards partial
   input, cancels playback and waits for a complete new page before
   enabling controls. No action queue survives a disconnect.

Anyone at the panel can use the selected controls. While wall editing is
on, which is the default, they can also search for entities, add them and
use them. Review any automations
that those entities trigger. HA resolves presses against current entity
states. The panel receives short labels and values over SSH and returns
a selection and any value or code entered on the panel. It receives no HA
credentials. HA sends detail controls only for the expanded entity. Each
press must still match an available action and its original parameters.

The expanded card requests one page of controls at a time. A slider
occupies two of the eight cells. Light controls send while moving, at most once per 100 ms
plus the final value on release. HA keeps only the latest pending value
for a busy light control. Other entity sliders and dials send on release.
A horizontal swipe on an option changes pages without issuing the command.
See [tile functions and limits](../c3x2/panel-entities.md) for all domains.

## Custom pages and rooms

Use **Smart Home → Pages on the display** to reorder pages or add up to five named tabs with an icon
and up to 16 entities on [grid layouts](../c3x2/panel-cards.md) or eight on fixed layouts. The first page in the list opens first. Drag the entities to rearrange tiles. Use the
arrow to shift the tabs by one column or drag the bar across several columns.
Pages with fewer tiles use wider cards.

With an area selected, pinned entities come first. The panel resolves
entity and device area assignments when opened and keeps slots stable
until it closes. It skips hidden, disabled, diagnostic and configuration
entities during automatic selection, which takes the domains listed in
`AUTO_DOMAINS` and never locks, alarm panels, cameras, buttons or scripts;
those are added only by choosing them. Anyone at the display can operate
the selected tiles.
Live subscriptions follow the visible page and header. Leaving an expanded
calendar or weather tile cancels its pending request.

Tap the name or icon for details. On mixed pages, supported tiles also
offer direct controls. Drag to dim a light or adjust a running fan.
Lights follow the drag. Fans change speed on release. Use the arrows
and stop button for blinds, or adjust the temperature with **−** and **+**.
The temperature between the buttons is the current reading. The target
appears above it. Media players can show previous, play or pause, and next.
The available buttons follow the current HA state and capabilities.
Locks and alarms keep their separate access controls.

## Sensors and energy

For a custom page with individual sensor charts, select an energy meter and a power sensor. The current
values come from HA states. The panel requests hourly statistics only for
visible sensors and reuses them within the session until the hour changes.
Tap a tile for the last 24 completed hours in HA local time.

- Lines show hourly means. The summary averages the available hourly means.
- Gold bars show the difference between adjacent hourly Recorder sums for
  energy sensors. The summary adds those hourly changes. A gap excludes
  any interval without both readings. Partial totals show the covered hours.
- Without usable statistics the graph shows up to 32 distinct readings
  observed in the session. These are spaced by change, without a time axis.
  A second reading is needed before a line appears.

Selected HA icon names map to local outline drawings with a device class
or domain fallback. Light color, HVAC activity, alerts and playback status
change the card accents. The panel reads the Home Assistant system language each time it opens.
The menu uses German or falls back to English. For visible tiles the
integration looks up translated states and choices in the HA cache by
entity, device class and domain. Control identifiers use the raw values. Browser profile
settings do not affect the shared station. Names and labels use the
available font characters: German umlauts and ß stay, other accented letters
lose their accent.

## Locks, alarms and Alarmo

Select up to 16 alarm entities under **Smart Home → Alarm → Alarms and areas**. The shield tab
opens the first area directly. Use **Next** in the header to change areas.
Without an explicit list the panel uses up to 16 alarms from your tiles.
Drag Alarm to the top under **Smart Home → Pages on the display**.

Alarm and lock controls start read-only. Select the entities you want to
operate under **Smart Home → Locks and alarms with controls**. A newly enabled alarm without
a tile goes to **Alarm** and a lock goes to **More**. Removing an entity
from every page also removes its permission.
Check what buttons, scenes and scripts do before adding them. They can
operate physical devices independently of these permissions.

Tap the action and confirm it. If the entity requests a code, enter it
on the masked keypad. Text input supports printable ASCII up to 32 characters.
Cancel, a page change, a security state change or 20 seconds of inactivity
clears the entry. The panel sends a code only on confirmation. The integration
does not save it. A confirmation alone does not authenticate a person.
Configure code requirements in the underlying lock or alarm integration.

For Alarmo, enable **Alarmo features**. Add individual areas or the master
as separate cards. The expanded view shows readiness per supported mode,
a countdown when available and up to 64 open or bypassed sensors. Scroll
vertically within the sensor list. Check the displayed alarm state
after each request. Alarmo can reject a code or report blocking sensors.

- **No exit delay** arms immediately on confirmation.
- **Bypass open** asks Alarmo to exclude open sensors for this arming.
  Review the sensors first. The excluded sensors may no longer trigger an alarm.
- During an exit countdown, **Arm now** ends the delay. During an entry
  countdown, **Trigger alarm now** immediately triggers the alarm after
  confirmation. Use **Disarm** to stop the entry countdown safely.

The native view uses the installed Alarmo integration directly and needs
no browser card. The local adapter reads mode readiness and expiry from
the selected Alarmo area or master. Those optional details depend on the
Alarmo version. The panel asks for codes on demand.
The dedicated alarm view retains its own layout. Dashboard tile styles apply to overview cards.

## Tile preview

The host executable accepts a panel initialization line, tile rows and a
snapshot terminator on standard input. Run it with `--preview` and redirect
standard output to a PPM file to inspect a single page. Use synthetic data.
`--check-tiles` exercises both the overview and expanded layout for each
single-slot snapshot and reports the count.

## Development checks

Check presentation, touch, return to the original interface, incoming calls
and interrupted SSH sessions separately. The panel launches from
HA by default. The first favourite requires a separate opt-in. Verify the default package separately.

## Build and run the panel

Use GNU Make, a C compiler, Wayland development headers, wayland-scanner,
wayland-protocols, xkbcommon, GLib and GStreamer core and base development headers. On Debian-based systems
the Wayland packages are libwayland-dev, libwayland-bin, wayland-protocols
and libxkbcommon-dev. An extracted development prefix can be supplied with
`PREFIX=/path/to/usr`. Keep dependencies and build output outside this tree.

```sh
cache="$HOME/.cache/c3x2-panel"
mkdir -p "$cache"
git clone --depth 1 --branch v9.6.1 https://github.com/lvgl/lvgl.git "$cache/lvgl"
test "$(git -C "$cache/lvgl" rev-parse HEAD)" = a57f5f6880774798fed780267f0c7f7ed28e4973
make -C panel -j4 test
demo="$cache/build/9.6.1/host/c3x2-panel-dev"
"$demo" 0 > "$cache/favorites.ppm"
"$demo" 1 > "$cache/lighting.ppm"
"$demo" 2 > "$cache/climate.ppm"
"$demo"
```

The test target builds two executables. `c3x2-panel` is the station
executable that the archive contains. `c3x2-panel-dev` holds the demo,
the screenshots and the self-tests; `make -C panel dev` builds it alone.
With no arguments the development client opens a Wayland window. Use the bottom tabs
to change pages. Back returns to Favorites, then exits. Only light and
climate controls change demo values. Restarting resets them. The test uses
LVGL pointer input in memory and needs no compositor.

## Release and relinking

Run from a clean Git checkout on Linux with Docker, Git, GNU tar and the
LVGL clone above. The release script exports the committed tree, pins the
Ubuntu image by digest and installs tools from a dated, signed Ubuntu
snapshot. No station or firmware image is required.

```sh
LVGL="$cache/lvgl" bash scripts/release.sh
(cd dist && sha256sum -c SHA256SUMS)
```

The build produces one installation ZIP, a source archive, SHA256SUMS and
NATIVE-SHA256SUMS for the six files inside the ZIP.
It builds twice in separate directories, once from the unpacked source
archive, and compares the entire ZIP byte for byte. A third build checks
that replacing the startup object affects all three programs using it.
The test binaries stay in the disposable container.

To reproduce a published ZIP, download all four files from the same
release. Check the checksums in that directory. The source archive includes
the exact project tree, LVGL inputs, Ubuntu sources and patches, package
versions and revision information. Docker needs network access to the
Ubuntu snapshot for the toolchain. The source archive is for developers
and does not belong in the HA configuration directory.

```sh
sha256sum -c SHA256SUMS
unzip -q bticino_c3x2.zip -d installation
(cd installation && sha256sum -c ../NATIVE-SHA256SUMS)
tar -xzf bticino_c3x2-sources.tar.gz
(cd source/ubuntu && sha256sum -c SHA256SUMS)
(cd source/project && bash scripts/release.sh relink ../../rebuilt)
cmp bticino_c3x2.zip rebuilt/bticino_c3x2.zip
```

For public releases, verify the GitHub build attestation with
`gh attestation verify bticino_c3x2.zip --repo OWNER/REPOSITORY`.
Repeat for the source archive and checksum files. Without attestations, the checksums alone do not authenticate the publisher.

For a modified build, edit the extracted project or LVGL files first.
To replace the ARM64 startup objects, supply an SDK directory with
`include/` and `lib/{crt1.o,crti.o,crtn.o,libc_nonshared.a}`. Keep the
output directory empty and outside the source tree. Use an ABI-compatible
SDK with no links to paths outside the mounted tree. To inspect or change
Ubuntu sources, run `dpkg-source -x` on the corresponding `.dsc` in
`source/ubuntu/` and follow that package's build instructions. The
container uses the supplied SDK for the startup objects. For modified
shared libraries or headers, adjust the library and include paths in
`scripts/relink.sh` and provide matching runtime libraries separately.

```sh
(cd source/project && REPLACEMENT_SDK=/path/to/sdk bash scripts/release.sh relink ../../modified)
```

## Local SDK build

For a local ARM64 build with your own startup objects install clang and
llvm-objcopy and set the same C3X2_SYSROOT, C3X2_CROSS and LLD variables as
for the native agent, pointing to an AArch64 development sysroot.

```sh
make -C panel -j4 ARCH=arm64
```

Verify window presentation and exit separately under a test compositor.
A rendered buffer does not establish physical touch support. The demo
uses LVGL's bundled Montserrat and symbol fonts. Run `make -C native_agent bundle`
with the same SDK before packaging the local build.
It includes LVGL, font and generated protocol notices.

```sh
python scripts/package.py --panel-cache "$cache"
unzip -t dist/bticino_c3x2.zip
```

The station executable has three modes. `--listen-guarded <directory>` takes
a private, owner-only directory. It waits for one exact `sh` or `al` Unix
datagram on `open.sock` or an open request from HA on stdin, then checks the
RAM guard and exits. HA keeps it waiting with a heartbeat on stdin; after one
minute without any message it exits. It never runs a command from the
message. `--live <lock-file>` opens the window with stdin and stdout
connected to HA. `--attach <directory>` connects to a running window
through `window.sock` in that directory and returns its exit code.

## Standby protection

The integration prepares one read-only display mount in RAM when pages,
rooms, the Energy page or the station shortcut are configured. The
default visitor page alone does not prepare it. This requests a display restart on an
idle station. The HA-only mode leaves the module list and favourites
untouched. Configure the panel on one HA instance per station.
Check `smart_home_display` in diagnostics. Opening requires `active`.
The display mount stays prepared between sessions. Only a live window
locks standby. The operating system releases the lock on exit or crash.
The launcher wakes a sleeping screen once at startup. There is no
background loop to turn the display back on.

## Smart Home favourite

This needs the live picture. Select at least one tile. Under **Smart Home > Station shortcuts**, enable **Show Smart Home as the first favorite**
on just one HA instance. To transfer control, disable this option on the
previous instance and wait for the station UI to return before enabling
it on the new instance. The operation restarts the display. If the live module list needs to
change, it also requests a separate call controller restart. Keep someone
at the station and wait for idle. A new call during a restart may be interrupted.

The installation archive contains our launcher and the LVGL client. The station
uses its installed firmware 1.2.1 display build as input. HA generates the
first favourite and optionally a second alarm favourite from the current
station inventory. Each has a separate virtual module. A direct alarm
request selects the first configured alarm without changing tab order.
Only the explicitly selected action is available on the alarm page.
No previous configuration export or manual actuator setup is needed.
Existing favourites retain their order. A conflicting slot, mixed inventory
or unsupported build prevents activation. The virtual tile is excluded
from HA actuator discovery.

In diagnostics, `display_build.status` is `ram_overlay` when the visible
display file is the same file as the panel candidate on tmpfs. The digest
then describes the active copy. It cannot verify the underlying firmware
file while the overlay is mounted.

When the connection ends, the station removes the temporary module list
first. It checks the original module identities before releasing the
display overlay. A busy station delays restoration. A missing reply does
not count as confirmation. The station sends at most one controller restart
request per transition. If the inventory stays unconfirmed, check the
station before trying to enable the shortcut again.

The station creates a temporary display image in RAM. Both the input and
the result must match their expected hashes before mounting. HA never
receives the display image. Diagnostics show the current state in
`smart_home_favourite`. Only `active` confirms the service restart.

The HA installer excludes the visitor archive before sizing and copying
the configuration into a 48 MiB tmpfs. HA binds the archive, the Wi-Fi
settings and the logs of the original storage into the copy
(`ram_guard.KEPT`) unless their options say otherwise, and mounts a separate
64 MiB archive for recordings in RAM. It excludes the USB image and its
mounted contents before sizing and copying. The guard exposes both
originals through read-only bind mounts with access-time updates disabled.
It verifies the mounts before and after publishing the tree.
The guard requires 128 MiB of available memory, no active
swap, at most 48 MiB of configuration source data and at least 16 MiB
free after the configuration copy. It rejects unexpected mounts
and links, and verifies original hashes after unmounting.
The HA installer publishes the copy for all station processes and keeps
it until a manual reboot, even after agent removal. Existing open files
can still reference the original storage. The installer does not change
the boot sequence.
Rendering the preview with a simulated inventory does not verify launch
or safe touch handling on the physical panel.

## Local launch request

With this option on, HA stages the client when the station is idle.
The listener binds an owner-only Unix socket on tmpfs. A single exact
`sh` (default page) or `al` (alarm page) datagram or a press of **Open Smart Home on the station display** requests the window.
HA checks station availability again before confirming display wake.
With either launch method, the live window holds an exclusive file lock
in RAM to postpone automatic standby. The waiting listener holds no lock.
On Back or inactivity the panel releases the lock before requesting standby.
It keeps its surface mapped while the idle display goes dark. A call takes
priority. The session selects the `performance` processor and memory clock
before each window starts. On every close, including a failure or timeout, it hands back the earlier setting once the display is
in standby. A setting the station changed in the meantime and a screen lit
for a call stay untouched. A crash releases the lock automatically. The panel still
uses the idle timeout selected in **Header and display**. Zero disables only the touch timeout.
No entity data flows while waiting. The listener exits after 60 seconds
without a heartbeat. HA prepares a new listener after Back and pauses
during calls. After failed starts it waits 2, 5, 15, 30 and then 60 seconds.
A new event connection interrupts that wait. When an established event
connection drops, HA retries it after two seconds. Further connection
failures back off independently. The panel still waits for verified identity
and idle call state. If the station restores its own favourite twice within ten minutes,
HA leaves it alone until the entry is reloaded. Unloading the integration stops the listener. An explicit stop requests
rollback immediately. HA renews display support every 20 seconds. At HA
shutdown the station allows three minutes for a replacement connection.
An abrupt disconnect keeps the remaining time since the last renewal.
The original process retains the mounts during this interval. A live
window holding the standby lock can extend it while the local agent
continues to monitor calls. A new
authenticated channel must match the entry and shortcut configuration.
The station checks the running display, mounted files and any shortcut
inventory before acknowledging the handover. On expiry it waits for idle
before detaching the display and shortcut mounts and restoring services. Unavailable call state can delay
rollback. The shared RAM guard stays mounted until manual reboot.

A horizontal drag requests a single snapshot of the adjacent page's
tile values. Camera frames, charts and board images wait for selection.
HA subscribes only to visible cards and the optional weather source.
Opening a page or a detail view requests a fresh snapshot. HA sends only
changed values afterwards, with a heartbeat at least every four seconds.
Closing the window removes the subscriptions. Visible updates wait for release so a
touch can finish while new readings arrive.

## Verification scope

Generating the two data files alone does not change what the first
favourite does. Never use a real actuator as a launch test.

The native test target also checks that the listener rejects partial and
oversized requests, removes its socket and exits on a lost input channel.

## Panel acceptance checklist

1. Build the client for the workstation and ARM64.
2. Select entities in HA and check the page order.
3. Check all eight slots at native resolution.
4. Toggle a simulated light and change its brightness.
5. Exercise the shade controls with simulated services.
6. Adjust the climate target within the configured range.
7. Update visible and hidden states while holding a button.
8. Check the RAM guard at staging and again on local launch.
9. Open the window from HA and through a local sender.
10. Exercise the first favourite in an isolated test environment.
11. Return twice and check socket cleanup, disconnect and call handling.
12. Verify the archive and repeat the complete path on the physical panel
    with a person present. Confirm touch, return, standby and incoming call
    priority before enabling the favourite for daily use.

For a repeatable window test, install Xvfb, xauth, Weston with the X11 backend
and kiosk shell, and xdotool. From the repository root run these commands
in the HA development environment. The script starts a private X server.
It uses simulated display power and HA services. The first favourite and
physical touchscreen require separate checks.

```sh
bash panel/check_wayland.sh "$cache/build/9.6.1/host/c3x2-panel"
```

## Visitor video

The overview keeps four visits visible and buffers one thumbnail row on
each side while the visitor page is open. HA sends only missing thumbnails
when the window moves. The panel moves a single strip locally. A W request
moves the thumbnail window independently of the animation. Only one request
can be outstanding. The next request uses the latest position, skipping
intermediate rows. VISIT_ROW updates the window without replacing the page.
The glide slows down with elapsed time and stops on touch. A change of visit or photo invalidates the cached
pixels. Opening a detail or leaving the page clears the window.
The overview checks the records for matching local clips. A
play request selects a visible visit at the current scroll offset. HA opens
the journal file by its verified name and size and sends compressed video
at the recorded timestamps. No camera session is started.

When an audio track exists, HA decodes it to stereo PCM and uses the indoor
speaker channel on the shared SSH connection. The speaker must be idle.
Playback ends on navigation, decoder failure or an incoming call. At normal
completion the panel requests the still photo again.

## Camera playback diagnostics

Camera stills travel as baseline JPEG in the announced size. The panel
decodes them with the TJpgDec decoder that LVGL includes. During one view,
HA skips a provider read for an unchanged image entity timestamp. Losing
availability clears the timestamp. Camera previews still use content hashes
because a camera can change its picture while its state stays idle.

HA forwards supported compressed video directly to the panel. HA first tries
smaller active streams for automatic Protect playback. For oversized URL
sources up to 4K, HA can decode and resize in the executor, sending JPEG
frames at up to 10 fps while the view is open. Station WebRTC sessions
keep their dedicated H.264 path. On Back, switching or timeout the panel
requests media stop only for its own sole, ready on-demand C300X viewer.


The panel first tries to import decoded NV12 frames directly into a Wayland
subsurface. The compositor scales the video beneath the panel controls.
Three import slots bound the number of outstanding frames. The decoder
keeps only the latest waiting frame. Explicit buffer modifiers must match
a layout advertised by the compositor. Compressed or incompatible buffers
use the socket renderer. If direct import is unavailable, the
panel uses its socket renderer and replays buffered startup data. Both paths
use the same image rectangle. Compressed input stays in order. With the
first imported frame the panel switches its window to a format with alpha
and, in the same window frame, declares only the bars around the picture as
opaque. The picture shows without any input. When the video ends the whole
window is opaque again.

### Live sound and smoothing

HA plays a live view's sound itself. The panel only shows the speaker button
and the volume slider.
`panel_sound.LiveSound` belongs to one live view. It receives 48 kHz stereo
PCM at the level the camera delivers and scales each part just before it
plays. The slider's level is a percentage; the share of full scale is its
square, so 50 % plays at a quarter and 100 % plays the sound as it arrived.
The result is clipped to 16 bit. A recorded visit keeps its fixed tenth of
full scale. For a C300X camera the view's WebRTC peer
decodes the audio track. For a URL source the demuxer decodes the first audio
track, beside forwarded and beside scaled pictures. Both decode only while
the view is unmuted. Another C3X2 station shares its view's sound beside
its pictures (`camera.EntranceStream.panel_pictures`), under the same checks
as the pictures: with the first picture of a view the button is offered, and
the view is opened for listening, as for a browser, only once the panel is
unmuted. The frames come from a listener tap of that session and are
converted only while unmuted. A ring's picture is shared without sound. A muted view of the other sources
learns that sound exists from the first compressed audio packet. The player opens the
indoor speaker channel on the shared SSH connection for the first sound, and
closes it on mute, on Back, when the station is no longer idle or when the
channel ends. After losing the speaker it stays muted until the button asks
again. At most one second of sound waits. Older sound is dropped.

| Direction | Line | Meaning |
|---|---|---|
| HA → panel | `SOUND <slot> <0\|1> <level>` | The open camera has sound. `1` means it is playing. `<level>` is the kept volume, 0 to 100. The panel shows the button in that state and the slider at that level, or at the bottom while muted. |
| Panel → HA | `S <slot> <0\|1>` | The button asks for muted (`0`) or playing (`1`). The button changes only with the next `SOUND` line. |
| Panel → HA | `S <slot> <level> <0\|1>` | The slider stands at `<level>`, 0 to 100. `0` while it is dragged, at most ten times a second; `1` when it is let go. |

HA accepts `S` only for the slot of the running live view with sound, and
drops a line with other fields or a level above 100. A dragged level changes
the playing sound at once and nothing else. A level above zero unmutes a
muted view. A level let go above zero is kept; let go at zero it mutes and
the kept level stays. The panel shows a level it let go at once, and the next
`SOUND` line corrects it. The panel accepts `SOUND` only for the open camera
and drops the state on every navigation.

### Live microphone

`panel_talk.LiveTalk` belongs to one live view. A source offers it the
microphone when Home Assistant's resolved `camera_capabilities.two_way_audio`
of that camera is true, so the Labs switch and the camera's own declaration
decide. Only then the panel shows the button.

| Direction | Line | Meaning |
|---|---|---|
| HA → panel | `TALK <slot> <0\|1\|2>` | `0` no microphone for the open camera, `1` offered, `2` open. The panel shows the button and its notice only in that state. |
| Panel → HA | `T <slot> <0\|1>` | The button asks to close (`0`) or open (`1`) the microphone. The button changes only with the next `TALK` line. |

HA accepts `T` only for the slot of the running live view and drops a line
with other fields. The panel accepts `TALK` only for the open camera and
drops the state on every navigation.

A request to open first checks that the station is idle and asks the source
to get ready. Then HA starts one reader for the
station microphone on the shared SSH connection (`panel_talk.CAPTURE`) and
passes each 20 ms part on as a frame that carries the first channel on
both sides. The view's sound is not touched: it plays on at its level while
the microphone is open, and the speaker button and the slider keep working.
The player and the reader hold separate locks and check only their own
device, so either may start first. Speech ends on a request to
close, on Back or a camera change, when the station is no longer idle, when
the reader ends, when the source no longer takes it, and after
`TALK_SECONDS`. HA does not store or log the sound.

The reader takes an advisory lock on the microphone card, requires the
capture device to be closed and the station's ring and call routes to be
off, and only then turns on the one input switch it needs. It checks the
routes five times a second and ends when one of them turns on. Every end of
the script, also a lost connection or a signal, ends the reader and turns
that switch off again. Nothing is written to a file.

For a C300X camera that takes speech the view's WebRTC peer offers two
audio sections from the start: the receive-only section for the camera's
sound first, as in a listening view, then a send-only section with a track
(`panel_rtc.Voice`) that sends silence. Sound and speech each get the format
the camera answers for their own section, which may differ; one shared
`sendrecv` section can carry only one of them. A request to open only
changes what the track carries, so nothing is negotiated and the picture
runs on; a request to close empties what still waited and the track is
silent again. The button is offered once the camera's answer takes the
send-only section (`panel_talk.Line`). A camera that does not take speech
gets the receive-only offer and no button.

Speech must not cost the picture. If such a view fails before its first
picture, or its connection ends while the microphone is open or opening,
`CameraView._listen_only` opens it again receive-only after the waits in
`LISTEN_RETRY_SECONDS`, one offer per wait, and without a button. It stops
at the first view that showed a picture; a view taken over by someone else
is not opened again.

For another C3X2 station the speech goes the way a browser viewer's does (`door_stream.voice`), under
the same checks as the shared pictures, after the view was opened for
sound; a ring is never spoken into.

HA keeps the level per config entry in its own storage
(`bticino_c3x2.panel_sound.<entry id>`), written a second after the last
change and removed with the entry. Nothing is stored on the station. A
missing or invalid stored level gives 50.

With **Smooth live video** on, `picture_clock.Pace` gives each picture a due
time: the sender's timestamp, brought to HA's clock by the least delayed
picture, plus 0.15 s. HA sends the picture to the panel at that time. The
clock follows a sender that runs up to 2 % slower and starts anew after a
jump of more than two seconds. Overdue pictures and pictures without an
arrival time go out at once, and a burst that fills the receive queue is not
held. Sound waits 0.15 s minus the 0.1 s the speaker channel buffers before it
plays. With smoothing off, pictures go out on arrival and sound follows by
that buffer. Scaled pictures carry the timestamp of the packet they were
decoded from, so they are paced like forwarded ones.

For a URL source in automatic mode, `CameraView._stream` passes on the
selected stream when it fits 1920 × 1088. Otherwise it tries, in this
order, the active lower tiers of a UniFi Protect camera, then the other
enabled stream entities of the same device, integration and config entry
(`_lower_streams`, for Protect `_protect_substream`). A candidate counts
only if it fails with `unsupported_resolution` before any packet went out;
any other failure ends the view. When nothing fits, the selected stream is
decoded and scaled in HA. A camera with a single stream entity is opened
once.

Check `smart_home_camera.end` in the integration diagnostics. The forwarded
packet count measures data sent by HA. It cannot confirm displayed frames.

- `decoder_stall` and `decoder_short` mean six seconds passed without a
  complete output frame. Only the latter received part of the next frame.
- `decoder_queue` means pending compressed data exceeded the 2 MiB limit.
- `decoder_eof`, `decoder_read` and `decoder_write` distinguish a closed
  output from socket errors in each direction.
- `decoder_start`, `decoder_memory` and `decoder_format` identify process
  creation, buffer allocation and changes to stream dimensions or codec.

## Voice assistant

`assist.Voice` runs one run at a time for the station's satellite entity
(`assist_satellite.StationAssist`): an announcement, or a conversation of
one or more turns. The entity and the panel's button exist only with the
option `smart_home_assist` on supported firmware with SSH configured. The
entity starts Home Assistant's assistant with
`async_accept_pipeline_from_satellite` and passes its events on; which
assistant answers and how soon a pause ends listening come from the two
selectors beside it.

| Direction | Line | Meaning |
|---|---|---|
| HA → panel | `ASSIST ON` | Before the first page only: show the talk button. Without it the panel refuses the other lines. |
| HA → panel | `ASSIST <state> <value>` | `0` idle, `1` listening, `2` working on the answer, `3` speaking, `4` failed. `<value>` is the microphone's level 0 to 100 while listening, the reason while failed (`1` not understood, `2` station busy, `3` assistant unavailable, `4` no speech recognition, `5` no speech output, `6` assistant not found) and `0` otherwise. |
| HA → panel | `SAID <0\|1> <text>` | The recognised words (`0`) or the answer (`1`), 1 to 64 characters in the panel's character set. Shown with states `2` and `3`. |
| Panel → HA | `H <0\|1>` | The button asks to start (`1`); a tap on the surface asks to end the run or put a shown failure away (`0`). The surface changes only with the next `ASSIST` line. |

The panel takes `ASSIST` and `SAID` like every other line: a line outside
these bounds ends the session. It draws the surface on its top layer, so it
stays over page changes, and moves a notice below it. A repeated state `1`
only moves the level bars. Words that arrive while idle are dropped, and
states `0` and `1` forget the words. While the state is not `0` the panel
does not close for inactivity; the time to return starts anew when the run
ends. The button is drawn where the pencil is drawn: on overview pages and
the alarm page, not in details and not in a camera's or recording's own
view.

HA accepts exactly `H 0` and `H 1` and drops any other `H` line, and all of
them while the wall editor is open or the option is off. It writes `ASSIST`
and `SAID` only between the panel's `READY` and its end, not during the
handover to a camera view and not while the editor is open. A panel that
opens during a run gets the current state and words after `READY`.

One turn: HA starts the microphone reader of the live microphone
(`panel_talk.CAPTURE`, with its lock, its checks and its limit
`TALK_SECONDS`) on the shared SSH connection, or on a connection of its own
when no panel session exists. The first part read shows that the reader's
checks passed; only then the panel is told state `1` and the assistant is
started. `assist.Speech` takes the first channel of each 20 ms part and
resamples it with PyAV from 48 kHz to 16 kHz, one channel of 16 bit. At
most one second waits for the assistant; older speech is dropped. The
reader is ended on the assistant's `stt-vad-end`, `stt-end`, `error` or
`run-end`, so the microphone is closed before any answer plays. The answer's
sound is read from Home Assistant's text-to-speech by the token of `tts-end`,
decoded like an announcement of the indoor speaker and played through
`media_player.PLAY` at the volume of the indoor speaker entity (40 % while
that has no state), limited to a quarter of full scale. If the assistant's
result asks to continue, the next turn follows the answer.

`announce` plays the optional chime and the words and returns when they were
heard. `start_conversation` and `ask_question` play their words and return
when the first turn begins. Home Assistant's own chime is read from its
file; other media is fetched from the address Home Assistant resolved,
within `MAX_SPEECH_BYTES` and `SPEECH_TIMEOUT`. A new request from Home
Assistant ends a running run first.

A run is refused, and a running one ends at once, when `speaker_idle` is
false, on a ring, call or restart event of the bus (`assist.CALL_EVENTS`),
when the bus connection is lost, or when the panel's camera view plays
sound or has its microphone open (`PanelSession.sound_in_use`). Opening a
camera's or a recording's own view on the panel ends a run before the view
starts. A run started with the button also ends when the panel closes; one
that Home Assistant started goes on. A failure is shown for
`ERROR_SECONDS`.

Before a conversation opens the microphone, `StationAssist.lacking` reads
the assistant the run would use. Without speech recognition or speech
output the panel's button ends in reason `4`, `5` or `6`, and the **Talk to
Assist** button and `start_conversation` raise the matching translated
error; each time one fixed warning is logged. The same reasons follow from
the assistant's own `stt-provider-missing` and `tts-not-supported`. Nothing of the speech is stored or logged.

### Verify a release before publication

Run `python scripts/check_release.py` to check the native input locks.
The release build also compares every ZIP entry with the tracked component,
the four release documents, the reconstructed agent manifest or a reviewed
output digest. The locks in `native_agent/` and `panel/` cover the build
recipes, source files, six native outputs and generated panel notices.
The release script pins the toolchain image, package snapshot and LVGL revision.

After changing a native input, build from a clean committed tree. The final
check rejects stale locks and leaves the candidate in `dist/`. Inspect the
source changes, build log, dependency notices and native checksums. Only
after reviewing the reproducible build, run
`python scripts/check_release.py --write-locks dist/bticino_c3x2.zip`.
Review and commit the lock changes, then rebuild from that commit.
Never refresh a lock merely to clear a failing check. Relinking with a
replacement library remains independent of the official build locks.
