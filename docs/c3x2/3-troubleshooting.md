# Classe 300X2: Troubleshooting

**Step 3 of 4:** [1. Setup](1-setup.md) | [2. Use](2-use.md) |
**3. Troubleshooting** | [4. Update and removal](4-update-and-removal.md)

Download diagnostics from the integration entry soon after a problem.
Note which camera, card or display action failed and when. Compare the
integration version with `data.agent_version` and check `data.reachable`.
Review diagnostics before sharing. Keep keys, tokens and media URLs private.

## Find the failing step

| Symptom | First check | Next step |
| --- | --- | --- |
| Station unreachable | Check the station's Wi-Fi and the route from the HA host. | Compare the time with router roaming events. A lit display does not confirm connectivity. |
| No first video frame | Look for `no_picture` and the error stage in the session diagnostics. | Check [live video](#no-live-picture) and the selected camera. |
| Picture arrives, then freezes | Look for `picture_stalled` or the first panel stop reason under `data.smart_home_camera`. | Check whether the source itself stopped. Try a smaller stream if scaling is active. |
| Ring is visible but cannot be answered | Compare the call destination, current phase and pickup. | The destination affects future calls. Another participant may already have answered. |
| Unknown pickup or missed call | Review `data.session.outdoor_calls` before a reload. | A feed interruption clears the in-memory evidence. An unknown outcome is not a missed call. |

## Flash storage

Open **Diagnostics > Flash storage** on the device page. The main state
reflects the eMMC spare block reserve. **Normal** indicates sufficient
reserve, **Warning** indicates low reserve and **Critical** raises a Home
Assistant repair. **Unknown** means the device supplied no usable status.
Health is checked at startup, on reconnect and daily, and hourly while it is **Unknown**. The attributes show
estimated wear ranges, RAM overlay usage and write counts for both periods.

Download diagnostics and look under `data.flash_writes`. The counters cover
the whole eMMC, including writes by other processes. Both `since_boot` and
`since_ram_protection` show completed writes, 512-byte sectors and bytes.
These are host writes, not physical flash wear. The baseline survives HA
restarts and agent updates in the same station boot. A missing baseline
or a counter reset gives a null delta. The section is omitted when
the device counters cannot be read.

## Setup Errors

| Message | What to check |
| --- | --- |
| Could not reach the station. | Check the station address, SSH port and IPv4 route from Home Assistant. |
| SSH authentication failed. / Could not read the private key with the supplied passphrase. | User `root`, the private key that belongs to the authorised public key, its passphrase. |
| The server presented an unexpected host key. | The station shows another SSH host key than the one stored at setup. If you know why (for example the SSH access was set up again), use **Reconfigure**; otherwise treat it as a warning. A replaced station is a different station: add it as a new entry. |
| The station model does not match C3X2. | The station is not a Classe 300X2. |
| Unsupported firmware, userspace or agent protocol. Firmware 1.2.1 is required. | Check that the station runs firmware `1.2.1` and that the installed agent matches the integration. |
| A permanent station identity is unavailable. | The station's Wi-Fi interface reports no fixed MAC address. |
| The station is in a call or a session. | Try again when the station is idle. |
| The agent could not be installed on the station. | `/var/volatile` must be in RAM, `/var/volatile/c3x2-agent` must not belong to anybody else, and the station must see Home Assistant at an IPv4 address. The Home Assistant log names the failed step. |
| The agent was started but does not answer on its port. | Another program on the agent port, or a firewall between Home Assistant and the station. |
| The agent files shipped with the integration are damaged. | Install the integration files again. |
| The agent reports a different station. | The address now belongs to another station. |

## The Entry Is Unavailable After a Station Restart

A station restart removes the agent from RAM. Home Assistant notices that
the agent no longer answers and installs it again in the background: first
right away, then after 60, 120, 300, 600 and 900 seconds, every 60 seconds
while the station is busy. **Reload** on the integration starts a new
attempt at once.

## Home Assistant Asks for New Credentials

When SSH login fails, at setup or while it puts the agent back after a
station restart, Home Assistant starts **Update SSH credentials**
(re-authentication). Enter the current password or key; the address, user
and stored host key stay the same.

A changed SSH host key and another station at the stored address each
raise a Repair under **Settings > Repairs**. Use
**Reconfigure** with the
station's current address and access; the Repair goes once the station
answers as the entry's own. A replaced station is a different station:
delete the entry and add the new one.

## No Live Picture

- The feature **Enable live video** (**Configure > Video > Live video**) must be on, and the station must run firmware `1.2.1`.
- Diagnostics: `station_install.patches` shows whether `original-am` was
  applied or skipped, and why.
- A view does not start while the screen of a station on the same bus is
  on: turn on **Configure → Video → Multiple indoor stations →
  Free the video channel while the screen is on** for the C3X2. Switched on
  while its screen is lit, it takes effect after the screen next goes dark. `station_install.patches` shows `free-channel` as
  `active`, or as skipped with the reason: `original_am_inactive` without
  the live picture, `anchor_mismatch` when the station's program is not the
  expected one; nothing is changed then.
- After a failed start, check **Last session error** under **Active session**.
  Its `last_error_stage` attribute identifies the step. The downloaded
  diagnostics keep recent attempts under `data.session.transitions`.
- At `prepare_offer`, `udp_bind_failed` means HA could not open a UDP
  socket on the route to the station. Check the local IPv4 interface
  inside HA. `ambiguous_udp_route` means more than one candidate remained.
  Both failures occur before HA sends the offer.
- At `send_ice`, `ice_rejected` means the agent rejected the advertised
  route. Check whether TCP and UDP leave HA through the same address.
- With Docker bridge or source NAT, use the bundled agent. It reports the
  IPv4 address it sees for each session. Home Assistant uses that address
  automatically. A working agent connection only confirms TCP connectivity.
- Across VLANs, check that Home Assistant can send UDP to the station's
  negotiated media ports and receive replies. Use the same outbound IPv4
  for SSH, agent requests and UDP. Keep the station on a trusted network.
- The browser has its own WebRTC connection to Home Assistant. If the
  session diagnostics show a received picture, compare playback in a
  browser on the local network with playback over the remote connection.

## Smart Home panel issues

- **Favorite missing** — Check **Smart Home → Station shortcuts** for the first
  favorite, select at least one tile and enable live video. Choose **Finish**.
  Check `data.smart_home_display` and `data.smart_home_favourite` when present.
  Only one HA instance should manage these pages.
- **Panel closes unexpectedly** — Check the inactivity setting, incoming
  calls and HA connectivity. Download diagnostics and review
  `data.smart_home_last_exit` and `data.smart_home_last_seconds`.
  `feed_disconnected` means the event connection ended. `feed_reset` means
  the event stream restarted. `status_unavailable` means HA lost the station
  status. These codes alone cannot identify a Wi-Fi issue. For
  `heartbeat_timeout`, check `data.smart_home_heartbeat` for the sender stage.
  `incoming_call` means the panel yielded to a call or bell event.
  `local_call_priority` means the panel received a local call signal or
  lost local call monitoring. Connection errors can also mark the end of
  an HA session while the window remains visible with an offline message.
- **Preview but no live picture** — A camera may supply snapshots without a
  usable video source. Check the [camera settings](smart-home.md#cameras)
  and `data.smart_home_camera.end`. A positive packet count means HA sent
  video. It cannot confirm what appeared on the display.
- **C300X view returns to the tiles** — Check `data.smart_home_camera.end`
  before retrying. Back, a camera switch or the source ending closes the view.
  The panel has no separate C300X playback limit.
  If a busy tone persists after leaving, close other viewers and check
  the remote station's active session before retrying.

## The Card Says "Listening Only"

Open Home Assistant over HTTPS and allow the browser to use the microphone.
Check the microphone permission of the companion app if applicable.
For the standard HA camera view see [two-way audio](native-talk.md).

## The Card Does Not Update

The card's address changes with every change of the card file. After an
update, restart Home Assistant and reload the dashboard page; if the card
still looks old, reload without cache.

## Station Wi-Fi Drops

Check the station's current access point, signal and address. If an access
point switches off overnight, confirm the station reconnects through another
one. Check the router's client list and that HA can reach the station.

On firmware 1.2.1, [Keep Wi-Fi connected](2-use.md#station-patches)
can help while the router answers a ping. It cannot guarantee roaming.
Once connectivity returns, HA retries automatically.

Next: [4. Update and removal](4-update-and-removal.md).

## Media and memory diagnostics

Download integration diagnostics and check `media_readiness` for station
reachability, live video configuration, the event feed, outdoor units and
the last setup problem. Reading diagnostics does not start a camera.
Home Assistant Repairs reports known configuration, routing or component
failures. A first picture clears the media warning.

Enable **Show browser WebRTC statistics** in the doorbell card editor
(`show_webrtc_stats: true`). The visible player reads local reception
statistics every two seconds. Look for increasing lost packets, jitter
in milliseconds, dropped frames and decoding time per frame. The browser
may omit some fields. These values describe the browser connection.
They stay in the browser.

Enable integration debug logging to compare active integration tasks and
tracked Python objects over time. Normal refreshes trigger at most one
sample per ten minutes across all entries. The first sample is the baseline.
Positive changes identify types to investigate. Counts alone cannot prove
a memory leak. Disable debug logging after the comparison.
