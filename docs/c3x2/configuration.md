# Configure your station

Open **Settings → Devices & services → BTicino C3X2** and choose
**Configure** beside the station you want to change.

## Review access first

During setup, wall editing and the voice assistant are separate switches.
Both default to on. Review them before confirming, especially on a shared
station. You can change them later without repeating setup.

| Setting | Where to find it |
| --- | --- |
| Allow editing on the wall display | **Smart Home** |
| Voice assistant on the station | **Smart Home → Header and display** |
| Smart Home and alarm favorites | **Smart Home → Station shortcuts**, directly below the header section |
| Lock and alarm controls | **Smart Home → Locks and alarms with controls** |

Wall editing lets anyone at the panel add and operate controls. Assist can
send speech and text to your chosen providers. See [Privacy](../../PRIVACY.md).

## Choose a starting point

- **Doorbell only** — configure the entrance, call destination and door
  assignment. Leave the optional panel unconfigured.
- **Shared indoor screen** — review visitor visibility, cameras, scripts
  and lock permissions before adding the first page.
- **Low traffic** — leave periodic camera previews off and prefer a
  smaller source for panel playback. The HA stream provider may still
  contact its own servers.

## Where to make a change

| I want to… | Open |
| --- | --- |
| Give an entrance its own lock or light | **Devices and buttons** → **Assign buttons to entrances** |
| Change the order of visible pages and their tiles | **Smart Home → Pages on the display** |
| Add script buttons to tile details | **Smart Home → Tile scripts** |
| Copy tile settings from a dashboard | **Smart Home → Import dashboard tiles** |
| Show estimated remaining stair light time | **Devices and buttons → Event filters → Stair light duration** |
| Choose which actions generate events | **Devices and buttons** → **Event filters** |
| Enable the live picture and Home Call | **Video → Live video** → **Enable live video** |
| Route calls to HA or the app | Station device page → **Call destination**, with live video on |
| Adjust resolution, frame rate or night detection | **Video → Picture quality** |
| [Learn the hum filter](2-use.md#learn-the-hum-filter) | Outdoor unit → **Learn hum filter** |
| [Remove a learned profile](2-use.md#learn-the-hum-filter) | **Audio** → **Restore audio defaults** |
| Hear visitors more clearly | **Audio** → **Incoming audio** |
| Adjust what visitors hear | **Audio** → **My microphone** |
| Adjust [audio levels or hum filtering](2-use.md#level-and-hum-calibration) | **Audio** → **Level and hum calibration** |
| Choose a voice and language | **Speech and AI → Quick replies and announcements** |
| Let other stations start a view while the screen is on | **Video** → **Multiple indoor stations** → [Free the video channel](2-use.md#free-the-video-channel) |
| Change when the station takes a photo | **Video** → **Visitor images** |
| Decide where visitor recordings are kept | **System and maintenance → Storage and flash protection → Visitor recordings** |
| Read messages as text or describe photos | **Speech and AI → Transcribe messages** or **Describe visitor images** |
| Show a room, energy, forecast or calendar | [Smart Home](smart-home.md#build-a-room-from-an-ha-area) |
| Put lights, climate or an alarm on the display | [Smart Home](smart-home.md) |
| Add a [camera feed](smart-home.md#cameras) | **Smart Home → Pages on the display → TV and cameras** |
| Show the latest visits, set the return time or choose a weather entity | **Smart Home** |
| Show Smart Home or Alarm on the BTicino home screen | **Smart Home** → **Station shortcuts** |
| Allow individual locks and alarms | **Smart Home → Locks and alarms with controls** |
| Pause automatic agent installation | **System and maintenance** → [End RAM mode](4-update-and-removal.md#end-ram-mode) |
| Choose whether Wi-Fi changes and logs survive a restart | **System and maintenance** → **Storage and flash protection** |

**Picture quality**, **Multiple indoor stations** and **Visitor images** appear when live video is enabled. With live video off, **Audio** is hidden. **Speech and AI → Quick replies and announcements** remains available.
You can turn it on and edit these pages in the same visit. **Smart Home**
requires firmware 1.2.1. Configure it on one HA instance per station.
Adding your first page requests a display restart.
The first favorite requires live video. Disable that favorite before
turning live video off.

**Review physical access.** Visitors near the panel can see all retained
visits and photos by default when history is available. You can hide them
under **Smart Home**. Anyone with access to the panel can also
run assigned scripts. See [tile controls](panel-entities.md).

For everyday changes such as **Call destination**, ringer or answering
machine, open the station’s **device page**. To change SSH credentials,
choose **Reconfigure** on the integration entry.

See [Edit on the wall display](smart-home.md#edit-on-the-wall-display) to arrange tiles.

## Save once

1. Submit each form to update your draft. Return to the main menu with
   **Back**. You can revisit a page before saving.
2. Choose **Finish**. If prompted, review the impact and select **Apply
   changes**. Leave it unchecked to return to the menu. Closing the dialog
   before saving discards the draft.
3. If a call or stream is active, end it before retrying a required reload.
   Reloading can briefly interrupt the display and call service.

Storage changes apply at the next manual **station restart**. Check
[what stays on the device](1-setup.md#what-stays-on-the-device) first.
Changes in RAM disappear when the station restarts.

**End RAM mode** has its own confirmation. It acts immediately, discards
unsaved edits and disables this integration entry. See
[Update and removal](4-update-and-removal.md) before using it.

[All settings and defaults](../reference.md#options) · [Everyday use](2-use.md)
