# Quick checks after an update

Use one Home Assistant instance. Close other camera viewers. Check that
the integration and agent versions match in the downloaded diagnostics.
If you have automations that unlock a door on a ring, make sure they are
inactive before testing. Leave locks and alarm controls untouched.

## Before testing

Use normal visits for the checks below. Keep a note of the version, time,
actual control used and outcome. Skip hardware you do not have and record
the gap. A passing automated check cannot confirm what appeared on the
display or what a visitor heard.

## One walk through the panel

1. Open Smart Home from the station. Compare one tile with its HA state.
   If available, check the Alarmo status and open contacts without arming.
   Tap the weather header, switch forecast intervals and go back.
2. Swipe to Cameras. On a network camera, check the preview and then
   movement in the live picture. Go back. For a C300X camera, try Back
   during playback. Check that the session ends and the panel stays
   responsive. The panel should keep playing past 20 seconds if the source
   stays active and you leave the view open.
3. Return to the station. Check touch, brightness and the absence of a
   repeated busy tone. In HA, verify the session is idle and compare the
   flash counters before and after the walk.

## Optional hum check

If you use [hum learning](2-use.md#learn-the-hum-filter), check the result
on the button for the selected entrance. Device learning selects a station
profile. HA learning reports the cuts for that entrance. Only one filter
should be active. A failed measurement should leave the old settings intact.
Check that the view closed and the session returned to idle.

## One ring

With call destination set to Home Assistant and automatic replies off,
let one outdoor ring expire unanswered. **Station ring** should update
once for one press. Check the outdoor unit's event if the entrance was
identified. Check that the picture closes,
one visit appears and one missed-call event arrives. Check the visitor
photo if saving images is enabled. Opening history should cause no new alert.

## During normal use

- If there is a wired floor bell, enable **Floor bell** and check its next
  press. **Station ring** should keep its old timestamp. No camera should start.
- Answer the next visit in the doorbell card. Check audio in both
  directions and hang up. Compare the answer source in session diagnostics.
- Check app and station answers on separate visits. Choose the app as
  destination before testing its answer. An uncertain source can remain
  unknown. Restore your preferred destination afterwards.
- Test an automatic reply on a separate agreed call. It answers the call,
  so it cannot double as the missed-call test.
- Check the event source at the next intentional use of the local door
  control. No extra door opening is needed.

If a check fails, note the time, the page or camera and the last action.
Save diagnostics before reloading. Review them for private information
before sharing. See [troubleshooting](3-troubleshooting.md).

## Optional wall editor

1. On a trusted display check that editing starts enabled. Tap the pencil and check
   that the current tab stays selected. Tap a tile. Its settings should
   open without operating the device.
2. Drag a tile to another position, undo, then close. Confirm that the
   original order remains in HA.
3. Give a test sensor a short display name and save. Check the name on
   the station without leaving Smart Home. Restore the name and
   disable editing when finished.
