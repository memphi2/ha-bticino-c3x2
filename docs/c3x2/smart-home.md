# Smart Home on the station display

<p align="center">
  <img src="../images/panel/tiles.webp" width="820" alt="Eight tiles showing a radio, power, fan, lock, lamp, blinds, heating and a window">
</p>

The optional panel puts selected Home Assistant entities on the indoor
station. The screenshots show our panel running on a desktop at 1024 × 600
with example entities. Tap the outdoor temperature in the header for the weather forecast or
the temperature sensor’s hourly statistics. Back restores the previous
view. History requires Recorder statistics for that sensor.

## Edit on the wall display

Editing is on by default. On shared stations, turn off **Configure →
Smart Home → Allow editing on the wall display**.
Anyone with physical access can search for entities, add controls and
save shared changes. The wall search leaves out hidden, diagnostic and
configuration entities except restart buttons, and password text fields. Manage lock and alarm
permissions in HA; door release buttons, garage doors and everything offered
as a button, switch, cover or script are not part of them and can be added
and used at the display.

1. Tap the pencil to edit the current page. Drag tiles in the grid or
   drag page tabs along the bottom bar. Drop a tile on another tab to move
   it to that page, or on an arrow at the top to move it to the adjacent
   grid section. For distant pages, tap a tile and choose **Move to page**
   or **Copy to page**. Only compatible destinations with space appear.
   Copies share settings. With more than eight tabs, drag a tab onto the
   arrow beside the tabs to pick its new position. The bottom **+** adds a page.
   Choose **Custom page** for a blank grid or **Room page** to select an HA area.
   Only active pages appear in the bottom bar. The **+** menu also lists
   missing built-in pages. Pick one and add its first tile, or choose
   **Energy** or **Visitors** for a dedicated view.
   Empty built-in templates stay hidden during normal use. Custom tile pages can
   be saved empty. When editing is enabled, tap **+** on an empty page to add
   a card or entity. Other card types may require an entity. Drag Visitors or Energy
   like any other tab. Those views do not accept individual tiles.
   The trash button on a tile removes it from this page only after confirmation.
   When a card requires an entity, removing its last entry prompts you to
   confirm removal of the entire page. Cancel to keep it or replace the entity.
   The bottom trash button removes the selected page. Built-in pages retain their
   assignments. Use **+** to bring one back. Removing a custom page deletes
   its layout when saved. Keep at least one usable page. If the alarm shortcut
   is active, disable it in HA before removing its page.
2. Tap **+** in the grid or header and choose how to add a card.
   - **By entity** lets you search by name or ID, browse all eligible entities
     or open an area, including **Unassigned**. Tap a suggestion as you type
     or confirm to scroll through the matches. Check the tile preview and use
     **Select more** to group entities. Choose **Add to page** for individual
     tiles or pick a suggested page card for the selection.
   - **By card** shows the available controls and page cards. Swipe sideways
     to browse. Pick a control to see matching entities. On Climate, for
     example, choose a thermostat or a water heater. **New page** keeps the
     current page intact. **Use this page** turns an empty custom grid into
     the chosen page card. Use the page pencil to adjust the layout and options.
3. Tap a tile to adjust content, gestures, features, visibility or layout.
   Use **Content → Change entity** to replace one tile in place on this page.
   The new entity keeps its own settings and permissions.
   Settings apply across pages. Search icons by name and preview colors,
   size, orientation and controls. Controls stay inactive while editing.
   Specialized cards use a simplified preview. Tap an **Auto** tile and
   choose **Pin and edit** to keep it in the layout. Pinning an automatic
   alarm page keeps the whole list together and leaves permissions unchanged.
   For a custom accent, enter a hex color such as `#3388ff`.
   Compact tiles move the tiles below them up in the same column.
4. Tap **Done** to return to the page and continue editing. Choose **Save**
   on the page when the entire draft is ready and confirm. HA saves your layout and displays the
   updated page in the same window. On a custom grid with multiple sections,
   saving keeps the current section visible. Undo takes you back to the
   section where you made the change. Removing the active page takes you
   to an available page.

For a Markdown page, choose **Card and area → Edit text**. Long lines
appear in sections of 96 characters. Use **Continue line** or **New line**
to add text up to 1,024 characters. Sections with characters outside the
keyboard alphabet stay read-only. Map pages only offer people, trackers,
geolocations, zones and sensors.

In **By card** and other paged menus, drag left or up for more choices,
right or down to go back. Release before a quarter of the panel moves
to stay on the same page. On Favorites or a
custom grid, choose **Map** and select a location to create a [map page](panel-cards.md#locations).
Tap a person or device tracker tile to see its current position when available.
Anyone at the display can see that location. Drag to move the map or pinch to
zoom. The view updates when you lift your fingers.

Swipe across the header to change dashboard pages. Swipe within a paged
card to browse its contents. In the entity picker and open sensor list,
flick vertically to scroll and tap to stop the list before choosing an item.

The circular arrow restores the previous draft. Back from the grid lets
you discard changes. A call, timeout or lost connection
discards unsaved edits. If someone changed the settings in HA, reopen the
editor to load them. Disable editing after setup on shared displays.

## Set up the first page

Configure display pages on one HA instance per station. When the station
is idle, loading the first page configuration prepares standby support in
RAM and requests a display restart. A page, a room,
the Energy page or the station shortcut count as configuration; the
visitor page alone does not. This also applies when you only use the HA
button. Wait for `smart_home_display` to show
`active` in the integration diagnostics before opening the panel.

1. Install the integration on firmware **1.2.1**. It includes the display client.
2. Open **Configure → Smart Home → Pages on the display**. Choose **Add**,
   select **Favorites**, then submit to choose your first entities. Drag the handles to place
   rooms, Energy and Visitor history among the other pages. Each row opens in place. The trash icon hides a standard page or deletes a custom page when you save.
3. Choose a weather entity or outdoor temperature sensor under **Header and display**.
   New pages appear in the draft with their settings expanded. Expand any page to rearrange its tiles. Room pages show pinned and automatically selected entities together.
   Removing a standard page hides its assignments. Removing a custom page deletes it.
4. Review **Smart Home → Locks and alarms with controls**, submit the form, then choose **Finish**
   and confirm the reload if requested.
5. On the station’s HA device page, press **Open Smart Home on the station
   display**. This also works without a favorite on the station.

To open the panel directly from the station, enable live video under
**Video → Live video**. Then choose **Smart Home → Station shortcuts → Show Smart Home
as the first favorite**. Enable this on only one HA instance. Applying
this change requests a display restart. Wait until
the station is idle. No manual actuator setup is needed.

### Open the alarm page directly

1. Under **Smart Home → Alarm**, choose the alarm panels.
   The first one opens by default. Existing permissions and PIN checks apply.
2. In **Smart Home → Station shortcuts**, turn on the first Smart Home favorite and
   **Show Alarm as second favorite**. Select two unused actuator addresses
   (defaults 95 and 92). Keep both free across the whole installation.
   The integration can only detect conflicts in the station inventory.
3. Optionally select an extra action in the same **Alarm** section.
   On the wall, open Alarm, tap the pencil, then choose **Alarm panel** and
   **Action without PIN**. Save once and reopen Smart Home to see both
   selections. Permissions remain separate in HA.
   A button above the open sensors runs a script or scene, presses a button,
   or toggles a switch or input boolean. Opening the page does not run it.
   **Anyone at the panel can use this button without a PIN.** Choose an
   action suitable for that access or leave the field empty.

## Choose a layout

Add a water heater to **Climate**, **Favorites** or **More**. Tap its
heading to see supported modes, power and away controls. The round dial
requires a single adjustable temperature with valid bounds and step.

Use **Lighting**, **Shades** and **Climate** for dedicated controls. Mix
different devices on **More** or create up to five named tabs in
**Pages on the display**. Choose a [page layout](panel-cards.md) for a map, graph, clock or other display. Give each a name and icon. Drag the first page to the top. Submit the page list to see additional settings for each
layout. For example, select the background and position labels for a
floor plan on the next form.

Drag the bottom bar to reveal more tabs. Drag across several tabs or flick to coast. Touch the bar to stop it. Tap a tab to open it. The arrow shows
the next tab and returns to the start at the end of the list. Drag the header, a tile or a free area at least a
quarter of the screen width to open the previous or next page.
Sliders, dials and paged lists keep their own gestures. The next page follows your finger. Shorter gestures slide back even on a fast flick. Each swipe changes exactly one page, regardless of speed. Swiping past the last page returns to the first.

When a page counter appears, swipe left for more items or right to go back.
A grid shows adjacent tiles as you drag. For views that load on demand,
the panel shows the destination name or page number first. Dragging alone
does not start another stream.
Swipe across a calendar or forecast row, a list of options, a light or shade
card, or a room in the climate list. Start away from sliders and buttons
to keep their controls unchanged. Swiping across an option keeps the current selection.

| Lighting | Climate |
| --- | --- |
| ![Lamp brightness, white temperature and color controls](../images/panel/lighting.webp) | ![Office thermostat with target, current temperature and modes](../images/panel/climate.webp) |
| Drag to dim. Tap the lamp name for color and temperature. | Adjust the target with the dial. Tap the heading for room settings. |

| Shades | Hot water |
| --- | --- |
| ![Vertical blind control with slat controls](../images/panel/shades.png) | ![Water heater dial with operating modes](../images/panel/water-heater.png) |
| Drag up to open or down to close. Release once to set the position. | Drag the dial or use the step buttons. |

The blind shows the percentage open. The handle follows your finger and
then returns to the position reported by HA. Open, stop and close are
available independently of position feedback when the cover supports them.

On a color light, drag around the wheel to choose the hue. Move toward the
center for white or toward the edge for a stronger color. Brightness, white
temperature and color follow your finger. If a lamp responds slowly,
the panel skips intermediate settings and sends the last value when
you let go. Drag brightness to zero to switch the light off.

The thermostat and hot water dials preview the target in steps supported
by the device. Tap a tile’s name or icon for details. Sliders send the new value when you
let go. Available controls follow the entity’s capabilities and state.
**Back** closes the current prompt or detail and restores its parent view.
From any other main tab, it jumps straight to the first tab in your configured
page order. On that first tab, **Back** closes Smart Home.

## Choosing tiles

Expand a page in **Smart Home** and select the pencil beside an entity to change its appearance and gestures. **Apply** updates the draft for every page with that entity. **Reset** restores the default tile everywhere. The trash icon removes the entity from this page only. Submit the form and select **Finish** to save. To start from a saved dashboard, choose **Import dashboard
tiles**. See [tile settings, preview and limits](panel-entities.md#customize-a-tile).

See the [tile reference and script buttons](panel-entities.md) for all supported domains.

Favorites, More and custom pages accept all entity platforms
listed by the installed Home Assistant Core, plus common helpers. Each
tile shows its state. Available actions depend on the domain and device
features. Selecting a tile can allow anyone at the panel to control it.

| Tile | Available controls |
| --- | --- |
| Valve | Open, stop, close and position |
| Humidifier | Power, humidity target and operating modes |
| Vacuum and lawn mower | Start, pause, stop and dock. Supported vacuums also offer spot cleaning, speed and locate |
| Remote and siren | Power and supported activities or tones. Tapping a tone sounds the siren |
| Automation | Enable, disable or run with conditions |
| Text, date and time | Enter a new value and confirm. Use YYYY-MM-DD and 24-hour HH:MM |
| Notification and to-do list | Send a message or add an item |
| Update | View versions, skip a release or clear a skip |

The panel keyboard accepts up to 96 characters: printable ASCII, German umlauts and ß. Password
entities are hidden. Image processing tiles can request a scan. Compatible Assist satellites can speak a typed message.
Use HA for provider-specific actions such as firmware
installation and remote command learning. Use the arrows above the controls to browse a long list without
changing the selected value.

### Media, tasks and cleaning

![Playback position, track controls and volume](../images/panel/media.png)

- Drag the playback bar to jump to a time in the current track. Releasing
  sends one seek request. The bar is available when a player supports seeking
  and reports a position and duration. Live radio may omit it.
- Tap **Browse media** on a compatible player. Open a folder, select a track
  or use **Back** to move up. The arrows page through the current folder.
  The [indoor speaker](chimes.md) offers the station's chimes here.
- Open a to-do list to add, complete or reopen tasks. Open tasks appear first. Reopening requires a stable
  task ID. A changed task must be selected again.
- For a vacuum with area cleaning, map rooms in HA first. Tapping
  **Clean** for a mapped room starts cleaning there immediately.

## Visitors

Tap the pencil on **Visitors** for **Missed visits only**. This filter
affects the display only. It never removes entries from the HA journal.

The **Visitor history** page is shown by default. It appears once
Smart Home has a page, a room, the Energy page or the station shortcut.
Remove **Visitor history** under **Smart Home → Pages on the display** if you want to hide visits. Anyone at the station can otherwise view all visits saved by this integration. Each card shows the entrance,
local date and time, and whether the call was answered or missed when known.
The header shows the visible range and total number of visits. Swipe up
for older visits or down for newer ones. Flick to continue scrolling through the photos. Touch the list to stop it.
In full screen the counter shows the individual visit number.
Horizontal swipes change tabs. Tap a photo to enlarge it, then swipe or use the
arrows to move one visit at a time across page boundaries. A person icon
stands in for missing photos. Opening this page never starts the camera.
A Play button marks a visit with a saved HA video. Tap Play on the card or
in the enlarged photo for full-screen playback. Clips with audio use the indoor speaker when available. Stop returns to the
photo. Back, swiping to another visit or closing Smart Home ends playback.
Leave the Visitors tab and return to refresh the list.

## Cameras

Choose **Smart Home → TV and cameras** and select up to 16 cameras or image entities. The panel shows four previews at a time. You can
also pin individual cameras to Favorites, More or a room. Rename
a camera in HA to change its title. Automatic room selection skips cameras.
Tap a tile for full screen. Swipe left or right across the picture or tap the arrows to switch cameras on that page.
Back closes playback. A door call takes priority. Image entities use the HA
image API and never start a stream. While visible, the panel checks their
update timestamps every 15 seconds by default or every five seconds in full
screen. It requests a new image only when the timestamp changes, the view
reopens or a previous request needs to be retried.

A live view plays the camera's sound on the station speaker when the camera
delivers sound and the station is free. A volume slider opens below the
title with the first sound; the speaker button next to the title opens it
again. Drag the slider to set the volume; the sound
follows while you drag. The level where you let go is kept for the next view
and the next panel window, and starts at 50 %. Dragged to the bottom, the
sound is muted. A tap on the speaker button brings muted sound back at the
kept level, and a tap while the slider is open mutes it. The slider closes
after four seconds without a touch. Muted or playing stays as chosen until
the panel closes. A ring, a call or an announcement takes the speaker. The
view then goes on in silence until you tap the button or raise the slider
again. Sound is
available for C300X doorbell cameras, for the camera of a second C3X2
station and for cameras that HA reads as a stream, also when HA has to scale
the stream down. The speaker button appears only when the camera delivers
sound. A second C3X2 station is heard while the panel opened the view
itself; during a ring at that station the picture stays silent. Set
**Start camera sound muted** under
**Display and sources** to open every view silent.

A microphone button next to the speaker button lets you speak to a camera
through the station's microphone. It appears only for a camera that Home
Assistant reports as able to take speech: enable **Two-way audio** under
Settings → System → Labs in Home Assistant 2026.12.3 or later, and for a C300X
doorbell camera also the two-way audio setting of that integration. It is
available for C300X doorbell cameras and for a view of a second C3X2
station. Other WebRTC cameras must also accept an audio return channel
when the view opens. HLS playback has no microphone button. Tap the button to open
the microphone and tap it again to close it. While it is open the button is
highlighted and **Microphone on** is shown next to it. The camera's sound
plays on while you speak, and the speaker button and the volume slider keep
working. The person at the entrance may hear an echo of their own voice;
lower the volume or mute the sound if that happens. The picture runs on while
you open and close the microphone. If a C300X rejects the microphone or
disconnects while you speak, the panel tries to reopen the view without
the microphone button. The
microphone never opens by itself. It closes on Back, on a change of camera,
on a ring or a call, when the station is busy, when the connection is lost
and after 60 seconds; tap again to go on. Home Assistant passes your speech
on and keeps none of it.

**Smooth live video** shows the pictures of a live view at the sender's own
intervals, with a delay of 0.15 seconds. Use it when the picture of a camera
looks unsteady although it arrives completely. It is off by default.
With sound on, the sound is delayed to match. It applies to every live
view: C300X doorbell cameras, a second C3X2 station and streams, direct or
scaled.

After an interruption, check `smart_home_camera` in the integration diagnostics.
It keeps the latest live source type, forwarded packet count and first observed
stop reason. Packets sent to the panel do not prove that the screen showed a frame.

- Periodic previews default to off. Set an interval of 5–120 seconds to request
  snapshots while the page is visible. The C300X doorbell
  tile shows its cached HA image once even with periodic previews off.
  Tapping the C300X tile in automatic mode starts live video. If that fails,
  the viewer shows an error because the cached image cannot refresh live.
  Other BTicino cameras skip previews. Ending a remote C3X2 or C300X stream also stops automatic image requests.
- UniFi Protect tiles request one snapshot when opened, even with periodic
  previews off. Automatic playback shows a stream error if live video fails.
  UniFi Protect cameras use the live source and RTSPS certificate setting of
  the selected HA camera. If diagnostics show `no_stream_source`, check
  whether that entity has live video enabled. For oversized streams,
  automatic mode checks active low and medium streams from the same
  Protect camera, even when their separate HA entities are disabled.
  It can also use an enabled lower-resolution entity for that camera.
  Package cameras are excluded from automatic camera switching. Live-only
  mode and explicitly selected sources use the selected feed directly,
  scaling it if necessary.
- For other providers, automatic playback tries a stream first, then refreshes a still every
  five seconds if the provider supports it. Choose **Still images only**
  or **Live stream only** to disable automatic switching.
  For an oversized stream, automatic playback first tries the other enabled
  stream entities of the same device and integration, for example a
  substream profile, and shows the first one that fits. Only when none fits
  does HA scale the selected stream. If such an entity shows a different
  lens, choose **Live stream only** or select the source yourself.
- For one main camera, optionally choose a second HA camera as its live
  source. Prefer a low-bitrate substream around 640 × 360 at 15 fps.
  The panel accepts H.264, H.265 and MJPEG directly up to 1920 × 1080.
  For larger streams up to 4K from any supported camera URL, HA scales the
  video to fit 704 × 400 at up to 10 fps while full screen is open. A smaller
  source avoids the extra CPU load on HA.
  The direct display path lets the compositor fit the decoded frame to
  the view. The fallback renderer uses a smaller intermediate image.
- Opening Smart Home or viewing a cached preview leaves the lit display
  on. When launched from the station favorite, the first live view from a C300X
  or another C3X2 may briefly blank the display while the panel switches to camera mode.
  Switching cameras in that session does not repeat this step.
- C300X live video uses Home Assistant's WebRTC provider with H.264.
  The view runs until Back, a camera switch or the end of the source.
  Other viewers can keep the source active.
  Back and camera switching close the panel's WebRTC session as the
  Home Assistant card does. Calls stay active.
  Tap the tile again to start another view.
  It decodes incoming audio only while the view is unmuted.
  For a second C3X2 configured in the same Home Assistant, the panel
  receives H.264 and the view's sound directly from the integration. The
  panel station’s own camera supports still images only. Other cameras
  can use a direct stream, Home Assistant's HLS output,
  WebRTC or a still image. Home Assistant reads HLS fragments and sends video
  and available sound to the panel. Camera URLs stay in Home Assistant.
  The camera diagnostics field `transport` identifies `direct`, `ha_hls` or
  `webrtc` for these cameras. A failed start can switch sources before the
  first picture. Leaving the view cancels playback.
  An image may be cached or a provider may start its camera to take one.

## Voice assistant

With **Smart Home → Header and display → Voice assistant on the station**
switched on, the station is a voice satellite of Home Assistant, and the
title bar of every page shows a talk button beside the pencil. The switch is
on by default; switch it off to remove the talk button and the Assist
satellite entity. There is no wake word. The microphone opens when you tap
the talk button, use **Talk to Assist** in HA or start a conversation or
question from HA, even with the panel closed. Cloud speech and conversation
providers may receive speech and text.

The assistant chosen for the station needs speech recognition
(speech-to-text) and speech output (text-to-speech), set under
**Settings → Voice assistants**. Without one of them the bar names what is
missing after a tap, and the microphone stays closed.

Tap the button and speak. A bar at the top shows that the station listens
and how loud it hears you, then the recognised words, then the answer while
it plays on the station speaker. Listening ends by itself when you stop
speaking, and after one minute at the latest. A tap on the bar ends the run
at any point. If the assistant asks back, the station listens again after
the answer. The bar stays while you change pages, and Smart Home does not
close for inactivity during a run.

The device page of the station gets four entities: **Assist satellite**,
**Talk to Assist**, **Assistant** to choose which of your Home Assistant
assistants answers (default: the preferred one) and **Finished speaking
detection**. A press of **Talk to Assist** makes the station listen like a
tap on the panel's button. Use the Home Assistant actions
`assist_satellite.announce`, `assist_satellite.start_conversation` and
`assist_satellite.ask_question` with **Assist satellite** to speak on the
station, to open a conversation or to ask a question from an automation.
These and the button work with the panel closed too; the microphone then
opens without a tap. With the panel closed or the wall editor open, the
station shows no sign of that, and **Talk to Assist** plays no sound. Any
Home Assistant user who may control that button or the Assist satellite can
do this; `assist_satellite.ask_question` returns the recognised words.
Starting a conversation needs an assistant other than Home Assistant's
built-in one. The volume follows the **Indoor speaker** entity, also while
that entity is disabled; spoken audio is limited to 40 seconds.

Rules that always hold:

- Microphone and speaker are never open together.
- A ring, a call or any other use of the station ends a run at once, and
  the display returns as it does today. While the station is in use, a
  request is refused.
- A camera opened to its full view, or a visitor recording, has the
  station's sound to itself: that view has no talk button, opening it ends
  a run, and Home Assistant cannot start one while that view plays sound or
  has its microphone open.
- The talk button never unlocks or switches anything by itself. What can
  be done by voice is what is exposed to the assistant in Home Assistant
  under **Settings → Voice assistants → Expose**, and anyone at the display
  can use it without signing in. While **Expose new entities** is on, the
  default, Home Assistant exposes new climate devices, covers (including
  garage doors and gates), fans, humidifiers, lights, media players,
  scenes, switches, to-do lists, vacuums and water heaters, binary sensors
  for doors, garage doors, windows, openings, motion, presence and lock
  state, and sensors for temperature, humidity, carbon monoxide, carbon
  dioxide, air quality index, PM2.5, PM10 and volatile organic compounds.
  Locks, alarm panels, buttons and
  scripts are exposed only if you add them. Check that list before leaving
  the voice assistant on.
- The speech goes to the speech recognition and conversation services of
  the chosen assistant. With cloud services in that assistant, it leaves
  your network. Home Assistant keeps the words and answers of the last runs
  in its Assist debug view and spoken answers in its text-to-speech cache.
  See [privacy](../../PRIVACY.md#smart-home-display).

## Build a room from an HA area

Under **Add room**, select an HA area and submit. The draft shows the matching
tiles in display order and a preview of the grid. Five tiles use 3 × 2, nine use
4 × 3. Open **Page layout** to set your own dimensions or change the icon.
Check area assignments in HA if a room is empty. Hidden, disabled, diagnostic
and configuration entities are skipped.

A room adds the area's lights, covers (including garage doors and gates),
climate devices, water heaters, humidifiers, valves, fans, media players,
switches, input booleans, vacuums, timers, counters, persons, weather,
sensors, binary sensors, air quality, calendars, to-do lists, number and
select entities, also input numbers and input selects. This includes the
station's own entities that have no category, such as its call destination,
do not disturb and answering machine, when the station's device is in that
area. Locks, alarm panels, cameras, buttons and scripts are never added
automatically; add them by choosing them. Anyone at the display can operate
the added tiles without signing in, also while wall editing is off. Devices
assigned to the area later appear on the next opening. For a fixed list,
change the room's list in HA or use a named custom page.

Rooms with up to 16 tiles follow HA area assignments when opened. A new light
can become operable automatically. Changing the list or card type in HA fixes
the selection, so removed tiles stay removed. When switching to a card without a
grid, the form keeps up to eight tiles, trimming only automatic suggestions. If you have selected
more than eight tiles yourself, choose which eight to keep before switching.
Larger rooms start as fixed
pages of up to 16 tiles each. The dashboard can hold five custom pages in total.

Tap a vacuum to start, pause, stop or send it home if supported. Start,
pause or cancel a timer and adjust or reset a counter directly. Add a person
or a to-do list to see presence or the number of open tasks.

Open a timer list to see the remaining times. Tap **Refresh** for a new
reading. Tap a timer to see its actions. **New timer** starts one with the
duration you enter. **Cancel** stops a timer silently; **Finish now** can
sound it. Removed timers disappear from the list.

For an exact setting, open the tile and tap the value button in the detail
view. Enter a target temperature, brightness, white temperature, humidity,
fan speed, blind or valve position, slat angle or volume. The keypad shows
the range and step. Fans with fractional speed steps use the slider.

For a selection helper, choose **Quick choices** in the tile features to
show up to three options directly. Longer lists show the previous and next
choices and a button for the full list. **Open choices** always opens the list.

## Calendar, forecast and messages

| Calendar | Weather |
| --- | --- |
| ![Upcoming appointments with times](../images/panel/agenda.webp) | ![Forecast with temperatures](../images/panel/forecast.webp) |

Add a calendar or weather entity to **Favorites** or **More**.
Tap it to see appointments for the next seven days or upcoming forecasts.
Swipe a row or tap an arrow to browse up to 50 entries, five at a time.
Blue and gold mark the low and high on the same temperature scale for
the five visible periods. A dot marks a single temperature. A drop shows
the chance of precipitation when your provider supplies it. Tap **Daily**, **Hourly** or **Day/night** to switch between
the forecasts your weather provider offers.

Under **Content**, choose **Forecast interval** to set the initial period for
the tile and its details. **Automatic** uses the first available period.
If your provider lacks the selected interval, the panel uses one it offers.
Enable **Round temperature** for whole degrees on the tile and its preview.
Forecast details keep tenths of a degree when provided.

Choose **High and low, precipitation or humidity** in **State content**
for the [weather card's automatic secondary reading](https://www.home-assistant.io/dashboards/weather-forecast/).
**Precipitation amount** uses the provider's unit. The drops in the
preview show the chance of rain in percent. Selecting a forecast reading
still requests the first interval when the preview row is disabled.
Select only current readings and turn off forecast rows to avoid that request.

The panel requests forecasts only for visible tiles and open details.
Opening details and returning to the same tile can reuse a forecast for up
to one minute. A different provider or interval requires its own data.

![Creating a one-hour or all-day event](../images/panel/add-event.png)

On a writable calendar choose **Add event** and enter one line.

| Duration | Example |
| --- | --- |
| **One hour** | `2028-04-15 16:00 Piano lesson` |
| **All day** | `2028-04-15 School holiday` |
| **Start and end** | `2028-04-15 18:30 20:00 Dinner` |

An earlier end time means the following day. Start and end must differ.
**Confirm** creates the event in the HA time zone. Open **Agenda** to see it if it falls in the next seven days.
Use HA to change or delete existing events.

| Mixed page | Notification |
| --- | --- |
| ![Weather, agenda and device tiles](../images/panel/today.webp) | ![Short message above the current page](../images/panel/notice.webp) |

Use [Panel message](../reference.md#panel-message) to show a short notice
from an automation. Waking a closed panel is optional.

## Energy dashboard

![Electricity today and current power on the wall display](../images/panel/flow.webp)

Choose **+ → Energy** at the bottom of the editor or enable **Smart Home →
Pages on the display → Add → Energy** in HA. No entity selection is needed. The panel reads the electricity sources
configured in the HA Energy dashboard. Configure power sensors there for
live watts and energy meters for daily kWh. The page shows solar generation,
grid import and export, battery charge and discharge, and hourly home use.

Use the pencil on **Energy** or expand **Energy** in the HA page list.
Choose the start view and switch individual views on or off. If the selected
start view is off, the first enabled view opens. Keep at least one view.

- **Overview** shows live watts and today's distribution. Tap the distribution
  to switch to hourly consumption. Tap again to return.
- **Power profile** plots five-minute mean power in kW since local midnight.
  Tap a legend item to hide or restore a curve. This requires Recorder power
  statistics. For hourly-only sources each hour uses its hourly mean.
  Energy readings alone cannot supply this chart.
- **Live power flow** shows the largest loads by area. Tap an area to see
  devices with power sensors in the Energy dashboard. Nested meters do not
  add to their parent's total. When more than five loads are active, the
  last row groups the remaining loads. Anyone at the panel can see these
  names and readings. Disable this view to keep them off the display.
- **Balance** uses hourly statistics for net grid import, solar self-use,
  self-sufficiency and low-carbon energy. The last gauge needs historical
  fossil fuel percentages from the CO2 Signal integration. Gauges without
  enough data are hidden.

A configured home meter takes priority. Otherwise the panel calculates
consumption from grid import minus export, solar generation and net battery
discharge. Live power follows the HA power flow dashboard. A meter with
only kWh readings does not cancel other live readings. An unavailable power
sensor contributes zero to the flow. A dash means no sensor is configured
for that flow. Daily totals require meter readings and follow HA local
time and depend on Recorder statistics. Reopen Smart Home after changing
the sources in HA.

## Energy and alarms

| Energy | Alarmo |
| --- | --- |
| ![Energy use and current power with hourly charts](../images/panel/energy.webp) | ![Alarm area showing an open window and readiness by mode](../images/panel/alarmo.webp) |
| Add an energy meter and a power sensor to a custom page. Tap for hourly history. | Choose areas under **Smart Home → Alarm → Alarms and areas**. Enable **Alarmo features** on the same page for sensor and mode details. |

Open the Alarm page to see the names of open contacts before arming.
When Alarmo supplies live checks, the list covers the selected area or all
areas of the master panel. Choosing a mode narrows the list to its blockers.
Motion detectors are ignored while disarmed. Bypassed sensors have a
separate label. Swipe up or down through the list of sensors.
Without live checks, the panel uses the sensor list reported by Alarmo.

Locks and alarms start read-only. Grant control individually in
**Smart Home → Locks and alarms with controls**. Anyone at the display can confirm an action. Require
a code in the lock or alarm integration if needed. Review scenes, buttons
and scripts too, since they can operate the same devices.

## Updates and standby

The panel uses the HA system language at launch. German and English
menus are available. Other languages use the English menu. Entity states
and supported modes use the translations HA has loaded for the device.
Your own names stay as entered. German umlauts and ß are shown, other
accented letters lose their accent. While open, it tracks the visible
entities and the selected header source. Changing pages switches the
subscription. Smart Home holds a standby lock during use. On exit or timeout
it releases the lock and keeps the last frame visible until the idle display
goes dark. Calls take priority. A process crash also releases the lock.

Under **Smart Home → Header and display → Close Smart Home after inactivity**, choose
15 or 30 seconds, 1, 2, 5, 10, 15 or 30 minutes, or **Never**. The default
is one minute after the last touch. Changes apply the next time you open
Smart Home. With **Never**, the screen stays on and a visible camera can
continue streaming while connected.

If HA or Wi-Fi drops, an open panel shows **Offline**. Visible overview
values may be stale. Back still works and the inactivity timer still
applies. Playback stops and unsaved edits are discarded. After reconnecting,
Smart Home opens the starting page with fresh values. Check the result of
any action interrupted by the outage before trying again.

A call, lost local call monitoring or removal of display support closes the
window. During an HA restart, display support normally stays in RAM for
three minutes. An open offline window can extend that period.

To remove the station shortcut, turn off the first favorite and save.
Clear all pages, rooms and the Energy page as well to remove the HA launch
button and the standby support.

[Configuration guide](configuration.md) · [Controls, charts and permissions](../dev/panel.md)
