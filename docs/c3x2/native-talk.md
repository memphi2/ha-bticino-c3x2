# Talk through the Home Assistant camera view

In Home Assistant 2026.12.3 or later, enable **Two-way audio** under [Settings → System → Labs](https://contributors.home-assistant.io/core/development/labs/).
Open the station camera or a video-capable outdoor unit in Home Assistant.
Wait for the live picture, select the microphone and allow the browser to use it.
Use HTTPS and an account with control permission for that camera. Read-only
viewers can watch and listen. CCTV cameras have no microphone control.

Closing the stream releases its microphone. Switching the station to another
video session does not transfer microphone access. Open the new stream to talk
there. A conversation started from the intercom card takes priority while its
microphone is in use.

Opening the camera during a ring leaves the call unanswered. Use the [doorbell card](2-use.md#live-picture-ring-answering-and-home-call)
to answer or end a call. Closing a viewer does not hang up an active call.

## If the microphone is missing

Check browser permission for the current HA address, camera control rights
and whether another conversation is using the microphone. If the browser
or HA interface lacks the control, use the [doorbell card](2-use.md#doorbell-card).
See [connection checks](3-troubleshooting.md#no-live-picture) if even the
picture fails.
