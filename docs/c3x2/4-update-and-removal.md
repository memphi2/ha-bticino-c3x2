# Update, pause or remove the integration

[1. Setup](1-setup.md) | [2. Use](2-use.md) |
[3. Troubleshooting](3-troubleshooting.md) | **4. Update and removal**

## Update

1. Close live views and Smart Home. Wait for any call to end. Save a Home
   Assistant backup before changing versions.
2. Update through your integration manager or replace
   `custom_components/bticino_c3x2/` with the contents of the new
   [installation archive](1-setup.md#install-the-integration). Keep the
   integration, agent, card and panel together.
3. Restart Home Assistant **once**. Allow time for the station to reconnect.
   Reload the dashboard in your browser to pick up the card.
4. Check **Download diagnostics** on the integration. For this build,
   the integration and `data.agent_version` should both show `0.9.2`.
   Review the [configuration](configuration.md) and run the
   [quick checks](verification.md) before resuming automations.

With **Configure → System and maintenance → Station software → Keep the
station agent up to date** enabled (default), HA replaces a different
agent version in RAM. The station can briefly interrupt the display and
call service. During a call, HA retries later. With automatic updates off,
HA reports a version mismatch in Repairs. It still installs a missing agent
after a station reboot. Storage changes require a fresh station boot.

### Verify or roll back

Check both the agent version and the [station diagnostics](3-troubleshooting.md).
A matching version number alone cannot distinguish two builds of one version.
For manual updates replace the entire folder, including the agent manifest.
If you need to roll back, restore the matching HA backup and restart HA.
An HA backup cannot recover settings or recordings discarded from station RAM.

## Change the Connection

If Home Assistant reports a missing or invalid agent TLS key, choose
**Reconfigure** and confirm SSH access. This creates a new key for the
existing entry and keeps its settings.

Use **Reconfigure** on the integration entry to change the address, SSH
port or credentials for the same station. Verify the station identity and
any host key change before continuing. Add a replacement station as a new
entry. See [connection troubleshooting](3-troubleshooting.md#home-assistant-asks-for-new-credentials).

## End RAM mode

Use this to pause the integration while keeping the HA entry and its settings.

1. Close the display panel, streams and calls. Wait for any update to finish.
   Disable any other HA entries that manage the same station.
2. Choose **Configure → System and maintenance → End RAM mode** and confirm.
   This discards unsaved edits, disables the entry and attempts to remove
   the agent and its temporary changes. Check for an error before leaving.
3. The protected configuration remains in RAM until you **manually restart
   the station**. Make sure you can lose changes and recordings held in RAM.
   Check [storage choices](1-setup.md#what-stays-on-the-device) first.
4. Leave the entry disabled to keep the agent off. Re-enable it to resume.

Restarting HA alone leaves the station's RAM configuration in place.
Restarting the station while HA is enabled allows HA to install again.

## Remove

Delete the integration entry under **Settings → Devices & services**.
HA attempts removal over SSH and retries briefly if a call is active.
If removal fails, check the HA log. With all managing entries removed or
disabled, a manual station restart clears the remaining temporary files and
restores the saved configuration. This preserves existing SSH provisioning.

Removing the entry deletes its visitor history and the visitor images past
their retention. Review the other saved files in HA's media folder,
including `c3x2/snapshots/`, ring recordings under `c3x2/` and
`c3x2/captures/`, and the phrase check's files under `c3x2/analysis/`, and
remove any unwanted copies. Map tiles stay under `bticino_c3x2_maps` in the
configuration folder. The [privacy notice](../../PRIVACY.md#what-stays-after-removal)
lists everything that stays.
Review dashboard cards, automations and blueprints under
`blueprints/automation/bticino_c3x2/` separately.

Removing the last station also removes the card from the dashboard
resources. After removing the last station, uninstall the integration
using the tool you installed it with, or remove
`custom_components/bticino_c3x2/` for a manual installation. Restart Home
Assistant.
