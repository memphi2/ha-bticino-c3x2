# Smart Home tile reference

Use [Smart Home settings](smart-home.md) to add entities to **Favorites**,
**More** or a custom page. Tap the tile name or icon for details.
The tables describe built-in controls. A device may expose only some of
them. The panel checks the current state and supported features again when
you tap. An unavailable tile cannot send a command.

**View** means the tile displays information. Actions such as editing an
event or installing an update still require Home Assistant. Swipe across a list or use the arrows above it to see more choices.
Changing pages leaves the selected value unchanged. The editor keeps changes on the panel until you confirm. Cancel discards them.
Password fields stay hidden.

- **Text** opens a QWERTZ keyboard in German and QWERTY in English. Tap the text
  to move the cursor, hold backspace to delete repeatedly, or tap the bin to
  clear the field. The editor supports up to 96 printable ASCII characters
  including spaces, plus German umlauts and ß. Entity limits can be shorter.
  Values that cannot be displayed in full start with a blank field.
- **Numbers** show the available range, step and unit. Confirm becomes
  available when the value fits. The keypad uses the local decimal separator.
- **Dates and times** use scroll wheels. Swipe a column or tap the adjacent
  value. Switching to a shorter month moves an invalid day to its last day.
- **Calendar** opens the date and time first. Choose Next to enter a title.
  Return with the arrow to adjust the time. An earlier end time means the
  next day. The start and end times must differ.
- **Timers** use hours, minutes and seconds for a new duration. To adjust
  a running timer by a signed number of seconds, use the separate keypad.

For a shared display, start with read-only information such as a temperature
sensor or a forecast. Check permissions separately for locks and alarms.
Treat each assigned script as an action available to anyone at the panel.

## Customize a tile

1. Add the entity to a panel page. In **Smart Home**, expand the page and select the pencil
   beside the entity. It applies to every overview containing that entity.
   The dedicated alarm page and expanded views keep their own controls.
2. Set the name, icon, accent color and up to six state fields. Choose a
   horizontal or vertical layout. The wall editor offers extra fields by
   entity type. For example, show a media source, mute state and volume
   together, or a light effect and white temperature in kelvin.
   Under **Content**, hide the name, icon or state independently. Keep at
   least one visible unless the tile displays a camera or image. Hide all
   three for an unobstructed picture. Hiding an icon removes its touch
   target. The body keeps its own actions and details keep the entity name.
   **Compact** and **Medium** reduce the
   height within the existing slot. Width accepts 1–12 columns. A fixed
   page grid takes priority. A hidden tile leaves its slot empty.
3. Choose separate tap, hold and double-tap actions for the body and icon.
   By default the body opens details. The icon toggles a supported device
   or opens details. Hold and double tap are off. A double-tap binding
   delays a single tap by 275 ms. A direct action can press the selected
   button or run the selected scene or script. Under **Interactions**,
   choose **Go to** with a panel page, **Assist** for the station microphone,
   or an action for this entity. For a sequence, assign a script to the tile
   in HA first, then select it under **Run**. Anyone at the panel can use it.
   Page links follow reordering. Select the destination again after renaming
   a custom page. A missing page or disabled Assist does nothing.
4. Choose a feature and optionally a second one for the same entity.
   For example, combine brightness with color temperature or cover position
   with tilt. Tall tiles show both rows. On short tiles use the arrow to
   switch controls. Both rows share the tile's preset list.
   For selection helpers choose **Option buttons** for direct selection or
   **Open choices** to open the full list. Alarm controls open details.
5. Review the settings and choose **Finish**. Remove the entry to restore
   the original panel layout for that entity.

### Sensor graphs

Choose **Trend graph** under **Features**. Set **History in hours** from 1
to 24 and **Graph resolution** to hourly or every 10 minutes. The default
shows 24 completed hours. The finer graph needs short-term Recorder
statistics. It combines two five-minute means per point. Energy meters use
changes between cumulative totals. The detail view shows the number of
available intervals. Missing measurements leave gaps.

Set either graph limit or both to compare sensors on a fixed scale. Points
outside the range are drawn at the nearest edge. The displayed average or
energy total still uses the original readings. **Displayed unit** under
**Content** changes the label only. For a different scale, select a sensor
that already provides converted values.

The [HA Sensor card](https://www.home-assistant.io/dashboards/sensor/)
import accepts line graphs within this range, both detail levels, axis
limits, unit labels and panel colors. Longer ranges and custom themes are
not offered for import.

### Choose a tile feature

Select a feature matching the entity and its current capabilities. On a
native tile the panel shows up to three buttons per row. For longer lists it
shows two choices and an arrow to the other options in the detail view.
For default mode lists the active option stays visible and uses the tile accent.

To customize either row, open **Features** and choose a mode or command
feature. Select up to 16 entries in the order you want. Clear the selection
to restore the device defaults. Both rows use independent lists. For
example, choose Heat and Cool in the first climate row and Low, Medium
and High in the second fan mode row. Select **Dropdown** to save space.
More than three explicitly selected options open a list automatically.
The panel uses labeled buttons for the HA icons style. A dropdown without
a selection filter shows up to 16 available modes. Use details for the rest.

Mode filters cover climate, fan presets, humidifiers, water heaters,
media sources and sound modes, and vacuum speed. Command filters cover
timers, counters, vacuums, mowers and media playback. Only commands that
apply to the current device state are shown. Filtering a row changes
its shortcuts and leaves permissions and the detail screen unchanged.

| Entity | Available examples |
| --- | --- |
| Light | Choose favorite brightness levels, adjust white temperature, choose an effect, open the color wheel or enter up to three favorite colors as `#RRGGBB`. |
| Cover and valve | Set position, control slats or enter one to three favorite percentages from 0 to 100. |
| Climate and water heater | Select operating modes, fan settings, horizontal or vertical swing, presets or favorite target temperatures in the HA temperature unit. |
| Fan and humidifier | Adjust speed with +/−, select direction, oscillation, speed, preset, humidity or mode. Save favorite speeds or humidity targets. |
| Media player | Adjust volume with buttons, favorite levels or a slider. Switch tracks or jump 15 seconds in either direction. Show album, track number, reported position and duration. Select source, playback or sound mode. Add mute, shuffle, repeat, stop or power buttons. |
| Remote and selection helpers | Choose an activity or option directly from the tile. |
| Automation and image processing | Run with conditions or request a new scan. |
| Notifications and announcements | Open details to compose a message or announcement. |
| Timer | Start, pause, resume or cancel. Choose up to three durations in seconds for idle timers. Show remaining time, finish time and elapsed progress. Adjust a running timer by 30 seconds in either direction within its duration. |
| Counter | Increase, decrease, reset or enter a value. Choose up to three signed integer favorites. The progress bar uses the entity’s minimum and maximum and requires both. |
| Select and input select | Step through options in order. At either end only the available direction appears. |
| Number and input number | Use minus and plus for one configured step at a time. |
| Vacuum and mower | Choose equipment commands or vacuum fan speed. Commands can start equipment immediately. |
| Sensor and number | Set a read-only value bar with a minimum and maximum. Numeric inputs also support a slider, step buttons or favorite values. |
| Weather | Show temperature or precipitation probability for up to three forecast intervals. Only visible forecasts are requested. |
| Date, time and text | Open the editor controls in details. Date and time helpers offer only the parts they store. Password inputs remain hidden. |
| Calendar and tasks | Open details to create a new event or task if the provider allows it. |
| Lock, alarm and update | Open the relevant controls in details. Lock and alarm permissions and confirmation still apply. |

For a battery, select **Value bar** and open **Color thresholds**. Add
red at 0, orange at 20 and green at 50. At exactly 20% the bar turns orange.
Below the first threshold the bar uses the tile color. The icon keeps its own
state color. On the wall, enter a number and a color together, for example
`20 #ffa600`. Clear the entry to remove it. You can set up to 16 different
starting values. Hex colors, named colors and opaque RGB values are supported.

The [HA bar gauge feature](https://www.home-assistant.io/dashboards/features/#bar-gauge)
imports named thresholds (`severity`) or explicit color levels (`segments`).
When both are present, the explicit levels take precedence.

Imported sensor line graphs show at most 24 hours. Longer whole-hour
ranges use the latest 24 hours. The source dashboard stays unchanged.

A [Gauge card](https://www.home-assistant.io/dashboards/gauge/) becomes a
semicircular gauge. It supports a custom range, unit, base color, severity
thresholds and up to 16 segments. **Needle** shows the entire scale and
points to the current reading. Turn it off to fill the arc up to the
reading. A segment label replaces the displayed reading. Changing the unit
changes the suffix only. The original sensor value remains available in
details. A gauge and a value bar on the same tile share their range and
thresholds. Import rejects conflicting scales.

For example, choose **Gauge** for a battery sensor, set the range to 0–100,
and add a red band from 0 with the label *Charge soon* and a green band
from 20 without a label. At 19% the tile says *Charge soon*. At 20% it
shows the reading again. To apply a scale to several sensors, use a
[Gauge page](panel-cards.md#readings-and-history).

Enter each favorite separately in **Favorite values** or **Favorite light
colors**. These values belong to the panel. Selecting a favorite runs its
action immediately. Change the values when switching to a different unit.

In the wall editor choose **Features**, then enter up to three comma-separated
values. For example, enter `18, 20.5, 22` for a thermostat in Celsius. Use a
decimal point for temperatures and numbers. In HA options enter each value
separately. The current value is highlighted. Values outside the device's
range or between its steps are hidden. Fans show the nearest supported
speed once per level. A brightness of zero turns a light off.

For a media player, combine track buttons with 15-second jumps in the second
row. Jumps require a seekable item with a known position and duration.
Changing tracks invalidates pending jumps. The position label uses the last
value reported by HA and does not request updates every second.

### Preview and import

Edit and preview a **Tile** in the Home Assistant dashboard editor.
Save it there, then choose **Smart Home → Import dashboard tiles**.
Choose a dashboard and submit. Select one tile per entity or submit an empty selection to return without importing. Review the imported settings
before finishing. Import replaces those entities' tile settings once.
It never changes the dashboard or adds entities to panel pages.

The importer also offers compatible Button, Entity, Picture entity, Light,
Thermostat, Humidifier, Media control, To-do list, Timer list, Sensor, Gauge, Plant status,
Weather forecast and Alarm panel cards as native tiles. The older Entity
button format uses the Button settings. A sensor line graph becomes a
trend. Weather cards can show current conditions, a forecast preview or both.
The import supports daily, hourly and twice-daily forecasts, whole-degree
temperatures and a second reading. The automatic reading shows the high and
low for the first forecast interval. When the provider omits either value,
the panel uses precipitation amount, then current humidity. You can also
choose a specific reading under **State content**, including dew point,
apparent temperature, wind direction, gusts, cloud cover, visibility and
UV index. A missing measurement stays blank or shows a dash.
Media controls use playback buttons. Tasks and alarms open the respective
panel controls with their existing permissions. For picture cards select
the same camera for the entity and preview, and keep the camera view on
Auto. Button cards respect **Show name**, **Show icon** and **Show state**.
Picture entity cards show only the selected footer labels.
The panel loads a preview first. Tap to open the camera. A button's
gestures apply to its icon too. Cards with incompatible options are omitted
from the list. Custom dashboard cards require their own frontend.

The preview shows the dashboard layout. The station draws its own icons,
fits the card into a fixed grid and limits text fields to 48 characters.
Only camera and image entities have previews. Visibility can follow the
entity's availability, raw state or numeric range. Under **Visibility**,
choose **Compare using** to test a reported attribute instead of the state.
For example, set **Brightness** and **Above** `127` to show a light above
half brightness. Missing attributes hide the tile. **Above** and **Below** exclude their endpoints. Set either or both for a numeric range. Do not rely on visibility to
restrict access.

The optional **Code overrides** field accepts supported tile properties.
For example, to display the state and last change with no icon action, use

```yaml
state_content:
  - state
  - last_changed
time_format: time
icon_tap_action:
  action: none
```

When importing a tile, multiple numeric conditions on the tile entity combine
into the tightest range. Multiple state conditions keep only matching states
and remove excluded ones. Combining numeric and state tests in one tile or
using contradictory limits prevents import.

Code overrides take precedence. Imported actions can press a button, run a script or scene,
switch power, move covers, slats or valves, control playback or volume,
adjust counters, control timers, run a vacuum or mower, or scan an image.
They must target the tile entity and take no extra parameters. Anyone at the station
can use them. Browser navigation, arbitrary service calls, conditions on
other entities and more than two features per tile are unsupported.
A warning next to a tile lists gestures the panel cannot run. By default
the entire selection is rejected. Choose **Disable unsupported gestures**
to set only those gestures to **No action** on the panel. Review the
remaining actions before saving. Unsupported layout or visibility options
still block import.

### Add a script button

Under **Smart Home → Tile scripts**, choose the tile entity,
a unique label of up to 24 characters and a script with no required fields.
For example, attach a script that starts a favorite radio station to a
media player. The button follows that entity across pages. Anyone at the
panel can start it. Review every action in the script before enabling it.

Add up to eight scripts per entity and 64 assignments overall. Locks, alarm
panels, cameras, images, weather and calendars use dedicated detail views
without script buttons. For a sensor, switch between the graph and its script buttons in the detail view.

## Lights, climate and equipment

| Entity domain | Built-in tile functions | Limits |
| --- | --- | --- |
| `light` | Switch, dim, choose white temperature, color or effect | White uses the light's white mode when available. Other color lights use RGB white. Brightness zero switches off. |
| `switch`, `input_boolean` | Switch on or off | Requires a known on/off state. |
| `cover` | Open, stop, close, set position and adjust slats | Slats support open, stop, close and tilt angle when available. |
| `valve` | Open, stop, close and set position | The position slider needs a reported position. |
| `climate` | Power, temperature dial, HVAC mode, preset, humidity, fan and both swing directions | The dial needs one target and its range. In range mode, move the band with +/− or adjust each limit separately. |
| `water_heater` | Power, temperature dial, operation mode and away mode (also available on the tile) | Temperature adjustment requires an active unit with a single target. |
| `humidifier` | Power, target humidity and operating mode | The slider needs humidity bounds. |
| `fan` | Power, speed, oscillation, direction and preset | The tile and detail sliders use the speed steps reported by the fan. |
| `vacuum` | Start, pause, stop, return to dock, locate, spot clean and select fan speed | Pause appears during cleaning. Select a mapped room for area cleaning. Set up room mappings in HA. |
| `lawn_mower` | Start, pause, stop and return to dock | Pause appears during mowing. |
| `remote` | Power and activity selection | Configure commands in HA. |
| `infrared`, `radio_frequency` | View transmitter state | Use HA to learn and send codes. |
| `group` | View group state | A light group exposed as `light` uses the light controls. |

## Entry, safety and media

Locks and alarms start read-only. Enable each one under
[Permissions](smart-home.md#energy-and-alarms). Anyone at the station can
use enabled controls. Opening a lock can release a physical door. Check
which devices a scene, button or script affects before adding it.

Under **Features**, select **Alarm modes** to choose which controls appear
for that alarm on every page. The same selection applies to the dedicated
alarm page. Leave the selection unset to use every supported mode. Select
**Disarm** if you want to turn the alarm off from the panel. The panel
still asks for confirmation and any required code.

Importing an [Alarm panel card](https://www.home-assistant.io/dashboards/alarm-panel/)
keeps its arming choices and Disarm. Without a `states` list, the arming choices
are Home and Away. Importing an [Alarm modes feature](https://www.home-assistant.io/dashboards/features/#alarm-modes)
uses its `modes` list, which can also omit Disarm. Neither import grants control
permission. A mode is available only when the entity supports it in its current state.

| Entity domain | Built-in tile functions | Limits |
| --- | --- | --- |
| `lock` | Lock, unlock or release the latch | Available actions depend on lock state and support for opening. Enter a code when required. |
| `alarm_control_panel` | Disarm or arm home, away, night, vacation or custom bypass | Alarmo can show open and bypassed sensors, mode blockers and a delay skip action. No panic trigger. |
| `siren` | Start, stop and select a tone | Selecting a tone or confirming a start sounds the siren. If supported, enter 1–3600 seconds, 1–100% volume or both separated by a space (e.g. `5 20`). |
| `camera` | Preview, open full screen, switch cameras and return | The panel station's own camera uses still images. See [camera modes](smart-home.md#cameras) for sound and provider limits. |
| `image` | View and refresh a still image | No live stream. |
| `image_processing` | View state and request a scan | The provider handles analysis. |
| `media_player` | Power, play, pause, stop, previous, next, seek with the playback bar or jump by 15 seconds, volume, mute, shuffle, repeat, source, sound mode and group or ungroup speakers | Seek requires duration and position. Browse folders and play items on supported players. Group with an available standalone player from the same HA entry on another configured tile. Compatibility depends on the provider. |
| `assist_satellite` | Send a typed announcement | Requires an idle satellite with announcement support. |
| `notify` | Send a typed message | The selected notification entity determines delivery. |
| `tts`, `stt`, `wake_word`, `conversation`, `ai_task` | View provider state | Choose the provider and target in HA. See [indoor announcements](2-use.md#spoken-announcements-indoors). |

## Tasks, helpers and automation

| Entity domain | Built-in tile functions | Limits |
| --- | --- | --- |
| `automation` | Enable, disable or run with conditions | Triggering checks the automation's conditions. |
| `scene` | Activate | Edit the scene in HA. |
| `script` | Start or stop | No parameter form. |
| `button`, `input_button` | Press | A first press is possible before a timestamp exists. |
| `counter` | Increment, decrement, reset or enter a value | Integer values only. |
| `timer` | Start, pause, resume, adjust, cancel or finish | Start with 1–86400 seconds or resume a paused timer. Adjust by a signed number of seconds within the original duration. Finishing can trigger automations. |
| `number`, `input_number` | Slide, move by one step or tap **Set value** to enter an exact number | Enter a value within the range using the configured step size. Use a comma or period for decimals. |
| `select`, `input_select` | Choose an option on the tile or in details | Edit the available options in HA. |
| `text`, `input_text` | Edit plain text | Entity length limits apply. |
| `date`, `time`, `datetime`, `input_datetime` | Enter date, time or both | Select the date and 24-hour time with the wheels. |
| `timer_list` | Active timer count | Tap a timer to pause, resume, add or remove a minute, cancel, finish or remove it. **New timer** starts one with the entered duration. |
| `todo` | Add, complete, reopen or rename tasks, set due dates and times, change descriptions or delete individual tasks | Confirm before clearing a due date or description or deleting a task. Choose **Edit tasks**, then a task and the field to change. Open tasks appear first. The editor loads the current due date in local time and pre-fills supported titles and descriptions up to 96 characters. Editing requires a unique item ID and provider support. |
| `calendar` | View event title, start and up to 50 upcoming entries over seven days | Create timed or all-day events. Edit existing events in HA. See [calendar reminders](2-use.md#blueprints). |
| `schedule` | View schedule state | Edit time blocks in HA. |
| `update` | View versions, skip a version or undo a skip | Automatic updates restrict skipping. Install updates in HA. |
| `persistent_notification` | View state when an entity exists | Panel messages use [a separate action](smart-home.md#calendar-forecast-and-messages). |

## Measurements and presence

| Entity domain | Built-in tile functions | Limits |
| --- | --- | --- |
| `sensor` | View reading, unit and hourly or ten-minute history | Charts need Recorder statistics. A header temperature sensor opens its details. |
| `binary_sensor` | View state with device-specific labels | Labels depend on device class. |
| `event` | View the last event and its reported source or time | A question mark marks an inferred source. |
| `alert` | View idle, active or acknowledged state | Acknowledge in HA. |
| `plant` | View health, problems, moisture, temperature, conductivity, brightness, peak brightness and battery | Measurements depend on the configured sensors. |
| `tag` | View last scan time | Tag and scanner IDs are omitted from the summary. |
| `remember_the_milk` | View account status | Manage tasks with a to-do tile. |
| `configurator` | View setup status | Complete setup in HA. |
| `weather` | View temperature, conditions, forecast ranges and rain probability for up to 50 periods per forecast type | Forecasts require provider support. Tap the header weather reading to open them. |
| `air_quality` | View air quality state | Available measurements depend on the provider. |
| `sun` | View horizon state and elevation | Elevation appears when supplied. |
| `person`, `device_tracker` | View presence or location | Trackers may report battery level. |
| `zone` | View people count | Edit boundaries in HA. |
| `proximity`, `geo_location` | View reported state | No interactive map. |
