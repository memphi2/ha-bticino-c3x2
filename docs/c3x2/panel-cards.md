# Smart Home page layouts

Open **Smart Home**. Under **Pages on the display**, select **Add** and
choose a standard page or type a custom name. Submit the list. Standard
pages offer matching entities only. Energy and Visitor history skip this step.
Use **Add room** to create a page from a Home Assistant area.
Rooms preview matching tiles on an automatically sized grid.
New blank custom grids start at four columns and two rows. Fixed layouts ignore these values.
**Edit card settings** opens additional controls for supported layouts.
Check the page name at the top, adjust its settings and continue.
Choose **Finish** in the main menu to apply the draft. Changing the layout
resets its options. For per-entity controls, see [Customize a tile](panel-entities.md#customize-a-tile).

Create up to five custom pages. Each accepts up to eight entities, or
16 for Tiles, Gauge, Area, Entities, Glance, Grid, Horizontal stack,
Vertical stack, Conditional, Active alerts and Activity.

For these layouts, set **Columns** and **Rows** from 1 to 4. Leave either
blank for automatic sizing. For example, 2 columns and 2 rows show four
tiles at a time. Use the header arrows on Tiles or the arrows below the
other cards to see the rest. A 4 × 4 page shows all 16 at once.
The page grid takes precedence over individual tile sizes.
See [room selection and automatic updates](smart-home.md#build-a-room-from-an-ha-area). The default
**Tiles** layout keeps the usual tile gestures and controls. The other
layouts display one full-page card. Tap a value, marker label or graph
legend to open entity details. A custom tap action on the same entity
also applies here. For example, a toggle switches the device immediately.
Back returns from details to the card.
Use the arrows on a paged card to see additional rows.

For layouts other than Tiles, HA draws the visible card locally and sends a compressed image to the
panel. The panel handles touch and navigation without a browser. Use **By card** in the wall editor to add a page, **Heading** to start a
text page or **Shortcut** to choose an entity and configure its tap actions.
The panel runs the layouts described here. It cannot embed web pages or
execute dashboard JavaScript, arbitrary templates or custom Lovelace cards.

## Locations

Select **Map** and explicitly choose people, device trackers, zones,
geolocation entities or sensors with latitude and longitude attributes.
The page fits the locations, draws zone and accuracy circles where available
and labels each marker. Use + and − to zoom, the arrows to pan and **Fit**
to return to the initial view. A grid appears wherever map tiles are missing.

The initial maximum zoom is 16 by default and accepts 1–19. Trail history
is off by default. Choose 1–24 hours to show recent positions from Recorder.
Anyone at the panel can see the selected locations and trails. Choose only
entities you want to share.

Under **Smart Home → Header and display**, enable **Online street maps**
(default off) to see streets on map pages and when tapping people or trackers.
Turn it off here to stop online requests for all pages on this station.
While a map is open, HA requests the visible tiles from `tile.openstreetmap.org`.
The OpenStreetMap Foundation can infer the displayed area and sees HA's
public IP address. Requests identify the panel by name and release version.
The integration diagnostics show `panel_version` after the panel has opened.

Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)
under the ODbL. The [Foundation's tile policy](https://operations.osmfoundation.org/policies/tiles/)
prohibits offline use and bulk downloads. Service is not guaranteed and
access can be blocked without notice. [Report a map issue](https://www.openstreetmap.org/fixthemap).

HA draws markers and trails locally. It keeps
up to 256 tiles (12 MiB) in memory and revalidates expired tiles when needed.
The grid remains usable if the service is unavailable.

Local tiles take priority. Supply your own authorized 256 × 256 PNG tiles under
`<HA config>/bticino_c3x2_maps/{zoom}/{x}/{y}.png` using XYZ numbering.
Each file must be at most 1 MiB. Enable **Use local map tiles** and enter
the attribution required by your provider in **Map credit**.
For local files, use a source that permits
offline storage and display. Check that the entire required credit fits.
For OpenStreetMap data, follow the [attribution and ODbL requirements](https://www.openstreetmap.org/copyright)
and the terms of your tile provider. The [standard OSM tile service](https://operations.osmfoundation.org/policies/tiles/)
does not permit offline downloads.

## Readings and history

| Layout | Data and card options |
| --- | --- |
| Gauge | Numeric readings. Defaults to 0–100. Enable **Needle** to show the full scale. Set distinct green, yellow and red thresholds in any order. |
| History graph | Numeric readings share a scale. Colored bands show how long each state lasted, for example when a door was unlocked. Set **History in hours** from 1 to 24, default 6. |
| Statistic | Select 1–24 completed hours. Show the average of hourly means, the recorded minimum or maximum, or the difference between cumulative sums. A missing endpoint leaves the difference blank. |
| Statistics graph | Lines or grouped bars for 1–24 completed hours. Automatic uses means or cumulative sums. Choose minimum, maximum, mean, sum or hourly change. Changes require consecutive sums. |
| Distribution | Shares of absolute readings and their absolute total. Use matching units. |
| Energy balance | Signed total and shares by magnitude. Select matching units and opposite signs for import and export. |
| Activity | Recent recorded state changes. Set **History in hours** from 1 to 24, default 6. Text inputs are excluded. |
| Active alerts | Shows selected entities in `on`, `active`, `problem`, `triggered` or `notifying`. |

For a battery gauge, try red from 0, yellow from 20 and green from 50.
For a high temperature warning, reverse the color order. Each threshold
includes its starting value.

**Color bands** accepts up to 16 thresholds. Each has a start, an opaque
color and an optional label. These bands take precedence over the three
named thresholds. On the wall, enter `20 #ffa600 | Low` for a labeled band
or `50 #34cc91` to show the reading again. Clear a band to delete it.
The base color applies when no bands or thresholds are set. A custom unit
changes the suffix only. All gauges on the page share these settings.
For separate scales, add individual gauges as tile features.

Use similar scales for graphs. Unknown and unavailable states leave gaps.
History and activity exclude text inputs. Activity and trails retain up to
128 records per entity. History graphs read up to 8,192 recent changes per
entity within the selected period. Dense series are grouped into 128 time
intervals. Each interval retains its endpoints, numeric extremes and a gap
if a reading was missing. Older readings beyond the limit are omitted.
Recorder exclusions can leave gaps.
Energy balance uses the selected sensor values directly. It does not
read the Energy dashboard or calculate daily consumption from counters.

## Groups and information

| Layout | Display |
| --- | --- |
| Area | Availability, lights on, open covers and valves, and entity values. |
| Entities | Six rows per view. |
| Glance | Choose whether to show the name, icon and state. Keep at least one visible. Lights, switches, temperatures and battery sensors have dedicated symbols. Other entities use initials. Automatic columns fit up to four items across. |
| Grid | Defaults to three columns and up to two rows. |
| Horizontal stack | Up to four values side by side. |
| Vertical stack | Up to four values above each other. |
| Clock | HA local time or a selected time zone. Digital clocks offer 12 or 24 hours and an optional date. Show seconds on either clock to refresh every second while visible. Analog clocks support numbers, Roman numerals, tick spacing and an optional border. |
| Date | Monthly calendar highlighting today. Use the arrows to change month and tap the month label to return to today. |
| Entity filter | Show active entities or filter each row by state or numeric range. |
| Picture glance | Select an image entity and show up to four live values at a time along its lower edge. Tap a value for its assigned action. |

For **Grid**, **Horizontal stack** and **Vertical stack**, choose the
presentation of each pinned entry in **Page settings**. Mix values,
buttons, headings, gauges and history graphs. A gauge inside a grid or
stack uses the entity tile’s limits, segment colors and needle setting.
The tile also supplies the displayed value and unit. Set the history span from
1 to 24 hours for the whole stack. The default is six hours. A heading uses
the entity name and ignores taps. **Clock first** reserves one of the
16 places for the current time. Leave the dimensions blank for the
default arrangements above. These layouts do not nest whole dashboards.

On an **Area** page, use **Show power switches** to enable immediate
switching for individual pinned lights, switches, input booleans, fans
or humidifiers. Tap the switch on the right to change power. Tap the
rest of the row for details. Automatically added devices keep their
detail links. A new device never gets a direct switch automatically.

Clock and Date have no entity slots. Markdown can be used without entities.

**Conditional** requires at least one pinned entity. Choose **Check entity**
only for a direct comparison. Rules can select their own entities. A condition controls the whole page. **Entity filter**
applies the same tests to each row separately. **Show as** offers a list,
glance, gauges, a grid or a horizontal or vertical stack.

Enter raw states separated by commas, for example `home,work`. Enable
**Reverse condition** to exclude them. **Above** and **Below** exclude their limits.
In **Add condition**, choose **At least** or **At most** to include the limit.
**Compare using** selects the entity state or a reported attribute.
For example, filter climate entities by **Current temperature** with
**At most** and a value of `18`. Missing attributes fail the comparison,
including **Except**. Use raw HA values without units.
On a conditional page a limit can also be another pinned entity ID,
for example `input_number.target`. Add conditions to compare other pinned
entities. You can leave the primary comparison empty when you add a rule.
All tests must pass unless you enable **Match any condition**.
Missing, hidden or unavailable values fail the individual test. If every
page is hidden, the first tab stays accessible for editing. Conditions
control presentation only.

**Markdown** supports plain text, headings, list lines and values from
entities selected on this page. Use `{sensor.temperature}` for the
displayed value or `{{ states('sensor.temperature') }}` for the raw state.
These are literal substitutions. HTML and Jinja are not evaluated.
For example, enter the following in **Page text**.

```text
# Office
- Temperature {sensor.office_temperature}
- Humidity {sensor.office_humidity}
```

**Picture elements** uses an HA image entity as a background. Select
**Background image**, then add a row in **Label positions** for each
pinned entity you want to place. For example, enter 25 for **From left**
and 30 for **From top** to place a label a quarter of the way across
the image and 30% down. Unspecified positions use a grid.
Use a small static floor plan, up to 8 MiB and 16 megapixels.
