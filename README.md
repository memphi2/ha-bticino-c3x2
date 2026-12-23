# BTicino Classe 300X2 for Home Assistant

[![License Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)

**Version 0.9.2 · Unofficial integration**

Watch your entrance, answer a ring, talk to visitors and control the door
and stair light from Home Assistant. The optional **Smart Home** panel
puts selected Home Assistant controls on the indoor station itself.

Home Assistant communicates with the station over your LAN. The core
features work without a manufacturer cloud connection. Services you select
for speech, transcription or image descriptions may use the internet.

[All guides](docs/README.md) · [Deutsch](docs/c3x2/de.md) · [Setup](docs/c3x2/1-setup.md) · [Configuration](docs/c3x2/configuration.md) ·
[Everyday use](docs/c3x2/2-use.md) · [Troubleshooting](docs/c3x2/3-troubleshooting.md) ·
[Update and removal](docs/c3x2/4-update-and-removal.md)

<p align="center">
  <img src="docs/images/readme/ha-doorbell-card-en.webp" alt="Doorbell card with a saved visitor image, play, call, door and light buttons" width="420">
  <img src="docs/images/readme/ha-garden-gate-card-en.webp" alt="Garden gate card with a saved image, play button and gate release" width="318">
</p>

The examples above illustrate the shared card design from the C300X project.

## Choose how calls reach you

The indoor station rings in either mode. Choose **Home Assistant** to
answer from the doorbell card or run an automatic reply. Choose
**Manufacturer app** to answer from the app. A change applies to the next
ring. An HA notification alone does not mean HA can answer that call.

**Installing manually?** Use the complete installation ZIP.
Install only `bticino_c3x2.zip`. The [source and relinking archive](docs/dev/panel.md#release-and-relinking) is for developers. After updating, check the
[installed version and first call](docs/c3x2/verification.md) before
enabling automations.

## Before installing

| Indoor station | What to use |
| --- | --- |
| Classe 300X2 (C3X2), firmware 1.2.1 only | This integration, including live video, calls and the optional panel. |
| Classe 300X or Classe 100X | See the [C300X integration](https://github.com/memphi2/ha-bticino-c300x). |

You need Home Assistant **2026.12.3 or newer**, trusted IPv4 connectivity
and existing [root SSH access](docs/c3x2/1-setup.md#enable-ssh-on-the-station).
One installation archive, `bticino_c3x2.zip`, includes the integration,
doorbell card, automation blueprints, station agent and display client.

**A station reboot discards changes made in its temporary configuration.**
This includes settings changed on the display. Wi-Fi settings, station
logs and visitor recordings use device storage by default. Review
[storage choices](docs/c3x2/1-setup.md#what-stays-on-the-device) before
changing them. Boot activity and other storage can still produce flash writes.

Home Assistant starts the agent in RAM and reconnects after a station reboot.
The station keeps its saved configuration and SSH provisioning. The integration
adds no startup hook. To stop automatic setup, use **Configure → System and
maintenance → End RAM mode**. The protected configuration remains in RAM until
you [manually restart the station](docs/c3x2/4-update-and-removal.md#end-ram-mode).

## First steps

**Before confirming setup**, review wall editing and Assist. Both default to
on. Anyone at the panel can add controls, including door release buttons,
or use the selected assistant. Home Assistant can open the microphone even
with the panel closed. Cloud providers may receive speech and text.
On shared stations, disable each feature you do not want to allow.
See [privacy and access](PRIVACY.md#smart-home-display).

1. [Install the integration and add the station](docs/c3x2/1-setup.md).
   Choose the destination for new calls, Home Assistant or the manufacturer app.
2. [Add the doorbell card](docs/c3x2/1-setup.md#add-the-card). Start a live
   view and close it. Use HTTPS for browser microphone access.
3. [Check your entrance assignments](docs/reference.md#assign-buttons-to-entrances)
   before using door controls. **Door actions can unlock a physical door.**
   A confirmed request does not prove that the door moved.

## What you can do

| Task | Guide |
| --- | --- |
| Watch an entrance, answer a ring or call the indoor station | [Doorbell card and Home Call](docs/c3x2/2-use.md#live-picture-ring-answering-and-home-call) |
| Speak from the standard HA camera view | [Camera microphone](docs/c3x2/native-talk.md) |
| Adjust picture profiles, audio levels and hum filtering | [Video](docs/c3x2/2-use.md#picture-quality) · [Calibration](docs/c3x2/2-use.md#level-and-hum-calibration) |
| View visitor photos, recordings and missed calls | [Visitor history](docs/c3x2/2-use.md#visitor-images-and-history) · [Missed calls](docs/c3x2/missed-calls.md) |
| Send a quick reply or greet a visitor automatically | [Automatic reply](docs/c3x2/auto-reply.md) · [Visitor reception](docs/c3x2/2-use.md#visitor-reception) |
| Announce a message indoors or play a ringtone | [Indoor speaker](docs/c3x2/2-use.md#spoken-announcements-indoors) · [Chimes](docs/c3x2/chimes.md) |
| Configure door, light, actuator, intercom and CCTV devices | [Devices](docs/reference.md#entities) · [Event filters](docs/reference.md#event-filters) |
| Set up phone alerts, calendar reminders or recording | [Automation blueprints](docs/c3x2/2-use.md#blueprints) |
| Review call errors, connection status and storage health | [Session diagnostics](docs/reference.md#session-diagnostics) · [Flash storage](docs/c3x2/3-troubleshooting.md#flash-storage) |

## Smart Home on the station

Use the [wall display](docs/c3x2/smart-home.md#edit-on-the-wall-display)
to arrange pages and preview tiles. Configure station shortcuts
under **Configure → Smart Home**. Set permissions under **Locks and alarms with controls**. Before enabling the
display, check who can view the visitor history and use each control.

[![Smart Home panel with example devices](docs/images/panel/tiles.webp)](docs/c3x2/smart-home.md)

The panel is optional. Choose favorites, rooms and camera feeds, browse
visitor images, check the weather or manage lighting, shades and heating.
Anyone with physical access can use the controls you expose. Review
the visitor page and any scripts before enabling the display. Visitor
history is visible by default once the panel has been configured.
Use one HA instance per station to manage the display.

[Set up the panel](docs/c3x2/smart-home.md) · [Page layouts and maps](docs/c3x2/panel-cards.md) · [Supported tiles and actions](docs/c3x2/panel-entities.md)

## Project information

[Reference](docs/reference.md) · [Privacy](PRIVACY.md) · [Security](SECURITY.md) ·
[Legal](docs/legal.md) · [Use at your own risk](docs/legal.md#use-at-your-own-risk) ·
[Developer guide](docs/dev/architecture.md) · [Station agent](docs/dev/native-agent.md)

Independent community project, not affiliated with, endorsed by, sponsored
by, or certified by BTicino, Legrand, Netatmo, Home Assistant, Nabu Casa,
OpenAI or Anthropic. This project ships no firmware, APKs or vendor
files and does not root a station. Distributed under the [Apache License
2.0](LICENSE) without warranty. Developed with AI assistance, including Codex and Claude.

### Support Testing

You can help test more installations by offering a power supply, distributor,
outdoor unit or bus camera in
[Discussions](https://github.com/memphi2/ha-bticino-c3x2/discussions/new?category=general).
You can also support development on Ko-fi. Contributions are optional.
All features and support remain free.

<p align="center">
  <a href="https://ko-fi.com/oliver7557"><img src="docs/images/readme/support-ko-fi.webp" alt="Support development on Ko-fi" width="260"></a>
</p>
