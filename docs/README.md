# C3X2 documentation

[Deutsch](c3x2/de.md) · [Project overview](../README.md) · [Privacy](../PRIVACY.md)

## Get started

1. [Check compatibility and install](c3x2/1-setup.md). Review SSH access,
   network requirements and the storage choices before connecting.
2. [Configure a station](c3x2/configuration.md). Choose a call destination,
   assign entrances and decide which controls belong on the shared display.
3. [Use the doorbell](c3x2/2-use.md). Check the live picture, talk controls,
   visitor history and audio settings.
4. [Verify the installation](c3x2/verification.md). For missing features or a
   connection problem, follow [Troubleshooting](c3x2/3-troubleshooting.md).
5. [Update or remove](c3x2/4-update-and-removal.md). Read this before
   restarting a station with recordings or settings held in RAM.

## Find a feature

| Task | Guide |
| --- | --- |
| Design a page | [Wall editor](c3x2/smart-home.md#edit-on-the-wall-display) |
| Choose a layout or control | [Layouts and data sources](c3x2/panel-cards.md) · [Entity controls](c3x2/panel-entities.md) |
| Answer or review calls | [Camera microphone](c3x2/native-talk.md) · [Automatic reply](c3x2/auto-reply.md) · [Missed calls](c3x2/missed-calls.md) |
| Create an automation | [Chimes](c3x2/chimes.md) · [Entities, events and actions](reference.md) |

## Maintain the integration

- [Home Assistant quality scale](dev/quality.md) lists the evidence and gaps for each rule.
- [Architecture and checks](dev/architecture.md) covers setup, calls, media
  and what to verify before publishing.
- [Agent API](dev/native-agent.md) and [agent builds](../native_agent/README.md)
  describe the station component.
- [Display client](dev/panel.md)
  explain where rendering, permissions and settings are handled.
- [Distribution and provenance](legal.md) lists the required notices and
  the limits of automated checks.
