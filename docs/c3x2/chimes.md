# Play a chime indoors

On firmware 1.2.1, enable the **Indoor speaker** entity and configure
SSH for the station. Open the player's media browser and select a sound.
Browsing is silent. Selecting a track plays it once on the indoor station.
You can interrupt playback with **Stop**.

- **Choose a chime** offers 15 numbered sounds. Use `chime:1` through
  `chime:15` for a fixed choice.
- **Assigned ringtones** follows your station's current assignments. If you
  change an assignment, the next playback uses the newly selected sound.

| Assignment | Media ID |
| --- | --- |
| Call 1 through Call 4 | `ring:8` through `ring:11` |
| Intercom C | `ring:12` |
| Intercom F | `ring:13` |
| Door | `ring:14` |

## Use an automation

Replace the example player ID with your indoor speaker. This action plays
the current Door ringtone. It leaves the door lock and call state alone.

```yaml
action: media_player.play_media
target:
  entity_id: media_player.indoor_speaker
data:
  media_content_type: music
  media_content_id: "ring:14"
```

## Volume and interruptions

The player scales the sound by both the station's ring volume and the
player volume, with the same output ceiling as [spoken announcements](2-use.md#spoken-announcements-indoors).
It leaves the station volume unchanged. Chimes require a nonzero ring
volume and **Do not disturb** set to **Ringtone on**. A configured schedule
also suppresses playback. If either setting cannot be read, playback
stays silent.

Calls take priority. A busy station declines playback. An incoming call
or a lost connection stops the chime. There is no automatic replay.
Home Assistant reads the sound from the station for each request and
keeps it in memory only. You do not need a speech provider for chimes.

## Choose between a chime and speech

Use a numbered chime for a fixed sound or an assignment to follow the
station settings. For a spoken message, use the indoor speaker with
[HA text-to-speech](2-use.md#spoken-announcements-indoors). A
[quick reply](auto-reply.md) instead speaks to a visitor outside.

## If you hear nothing

Check that the [indoor speaker](2-use.md#spoken-announcements-indoors)
entity is enabled and idle. Check its player volume, ring volume and
Do not disturb settings before testing a single sound. To keep the same
sound after changing station assignments, select a numbered chime.
