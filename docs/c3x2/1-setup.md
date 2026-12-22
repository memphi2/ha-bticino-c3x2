# Classe 300X2: Setup

**Step 1 of 4:** **1. Setup** | [2. Use](2-use.md) |
[3. Troubleshooting](3-troubleshooting.md) | [4. Update and removal](4-update-and-removal.md)

This page takes a Classe 300X2 from SSH access to a working doorbell card in
Home Assistant.

## Requirements

- Home Assistant `2026.12.3` or newer.
- A Classe 300X2 with firmware `1.2.1`. Other firmware versions are unsupported.
- Home Assistant must reach the station over trusted IPv4 networks.
  Separate subnets can work with routing and UDP connectivity. For Docker
  bridge or source NAT, SSH, agent requests and media must reach the station
  from the same IPv4 address. See [network checks](3-troubleshooting.md#no-live-picture).
- Root SSH access on the station (next section).

## Enable SSH on the Station

Arrange authorised root SSH access separately before starting. The integration
does not install SSH or provide firmware. Have the station's address and
your private key or password ready. Keep secrets out of screenshots,
diagnostics shared publicly and dashboard YAML.

## Install the Integration

Use `bticino_c3x2.zip` from the
[release list](https://github.com/memphi2/ha-bticino-c3x2/releases).
GitHub's automatic source archives lack the built display client.

1. Extract the contents of `bticino_c3x2.zip` directly into
   `custom_components/bticino_c3x2/` in the Home Assistant configuration folder.
2. Check that `manifest.json`, `device_agent/` and `c3x2-panel` are directly
   inside that folder. Avoid an extra nested `bticino_c3x2/` directory.
3. Restart Home Assistant. The [Smart Home display](smart-home.md) is
   included and optional.

If your integration manager supports custom repositories, add
`https://github.com/memphi2/ha-bticino-c3x2` as an **Integration** and
select **BTicino C3X2**. Check the version it offers before installing.
Use only one installation method.

### Check the installation folder

Open the folder containing the integration's manifest. A complete
installation includes these entries at the same level.

```text
custom_components/bticino_c3x2/
  manifest.json
  device_agent/
  frontend/
  blueprints/
  c3x2-panel
  favourite.bin
  PANEL_NOTICES
```

If the panel is missing, replace the whole installation with the matching
archive. Keep the included licenses and notices alongside the binaries.

## Add the Station

**Found automatically:** a station on firmware `1.2.1` announces itself in
the network. Home Assistant then shows **BTicino C3X2 found** under
**Settings > Devices & services**. Choose **Add** and fill in the SSH fields
below. The address is already known.

**By hand:**

1. Go to **Settings > Devices & services > Add integration** and choose
   **BTicino C3X2**.
2. Fill in the form:

| Field | What to enter |
| --- | --- |
| **Host** | The station's IP address. Give it a fixed address (DHCP reservation) in your router. |
| **SSH port** | `22`. |
| **SSH private key** | The private key whose public key is authorised on the station. Leave empty to log in with a password. |
| **Private key passphrase** | Only if the key has one. |
| **Username** | `root`. |
| **Password** | Only if you log in with a password instead of a key. |

Home Assistant stores the SSH host key the station shows at this first
connection and requires the same key for every later connection. Connect
from a network you trust for this first step.

## Choose the Features

After SSH verification, choose the **Basic settings** and confirm to start
the agent. The default audio and picture settings are ready to use.

| Setting | Default | What it does |
| --- | --- | --- |
| Enable live video | On | Enables the entrance picture, Home Call and video for door calls on firmware 1.2.1. |
| Call destination | Home Assistant | Select Home Assistant or the manufacturer app for future calls. This choice appears with live video enabled. |
| Visitor recordings | Device storage | Keeps recordings across restarts. The two RAM modes lose new recordings on restart. |
| Allow editing on the wall display | On | Anyone at the display can add controls, including door release buttons. Change under **Smart Home**. |
| Voice assistant on the station | On | Anyone at the display can use Assist. HA can open the microphone even with the panel closed. Cloud providers may receive speech and text. Change under **Smart Home → Header and display**. |

### What stays on the device

Home Assistant runs the station on a RAM copy of its configuration. Changes
in the copy are lost when the station restarts. The USB image and its
contents stay on device storage. The RAM view exposes both as read-only.
A running RAM session keeps its layout until the station restarts.

Choose **System and maintenance > Storage and flash protection** for Wi-Fi
settings, logs and answering machine recordings.

| Option | Default | Off or in RAM |
| --- | --- | --- |
| Keep Wi-Fi settings on the device | On | A Wi-Fi network or password changed at the station is lost at its restart. The station then uses the previous one and can stay offline. |
| Keep station logs on the device | On | Logs the station saves when it restarts are lost. |
| Visitor recordings | Device storage | See the next table. |

| Visitor recordings | Existing station messages | New recordings and deletions |
| --- | --- | --- |
| Device storage (default) | Original archive is visible | Permanent |
| RAM – start empty | Hidden during RAM operation | Discarded at station reboot |
| RAM – copy existing recordings | A temporary copy is visible | Discarded at station reboot |

Both RAM modes use a separate 64 MiB limit. If this fills up, recordings
can fail without taking space from the configuration volume. If the
existing archive does not fit, copying fails and the agent is not
installed. Choose another mode then. The
setting applies only to the station answering machine. HA visitor history is
separate.

A change of these options takes effect when HA next builds the protection
after a station reboot. Reloading HA leaves the running one in place.

## What Happens When You Submit

Start while the station is idle. Home Assistant checks the station and
its identity, prepares the protected configuration and verifies the matching
agent in RAM. The station permits access from HA for the agent (TCP
`8477` by default) and media traffic. Keep these ports on your trusted LAN.

Live video can briefly interrupt the call and media services during setup.
Wait for the station to become available. If it is busy, end any calls and
views before retrying. For connection failures, see
[setup errors](3-troubleshooting.md#setup-errors).

The agent and optional display client run from RAM. Protection covers
new accesses to the protected configuration. Existing open files, station
boot activity and other storage can still produce writes. Check
[Flash storage](3-troubleshooting.md#flash-storage) to track the totals.

## Change the Features Later

See the [configuration guide](configuration.md) for a visual menu overview.
Open **Configure > Video > Live video** for live video. Change
the **Call destination** afterwards on the station device page. **System and maintenance > Station software**
contains the optional local internet check, which can hide actual outages.
Use **Video > Multiple indoor stations** to
[free the video channel](2-use.md#free-the-video-channel).

Return to the main menu and choose **Finish** to save. Confirm any reload
or storage change. Closing the dialog before saving discards the draft.
**End RAM mode** is a separate action with its own immediate confirmation.

## Add the Card

After setup, **Settings > Repairs** offers **Add the Lovelace card**. Ring
once at each entrance first: an outdoor unit that the station does not list
appears in Home Assistant only after its first ring. Then run the Repair,
choose a storage-mode dashboard and view, and confirm. It adds the station
card and, if you keep **Include additional entrances** on, one card per
further entrance. Nothing changes until you confirm.

You can also add the card by hand: **Edit dashboard > Add card > BTicino
C3X2 Doorbell**. The card is loaded by the integration. You can skip manual resource registration.

## Verify the installation

Open the station device page and check **Agent** and **Active session**.
If you enabled live video, open the live picture from the card and close
it again. This may wake the entrance camera. Door and light buttons
operate real equipment. Check their [assignments](../reference.md#assign-buttons-to-entrances)
before using them.

Continue to [2. Use](2-use.md).
