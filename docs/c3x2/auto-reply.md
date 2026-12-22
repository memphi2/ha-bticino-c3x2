# Automatic quick reply

Use this optional automation to speak to a visitor if nobody answers in time.
It answers the outdoor call, plays your sentence and hangs up. It neither
opens the door nor uses a microphone.

1. Enable live video and set **Call destination** to **Home Assistant**.
   Check the [quick reply settings](2-use.md#quick-replies) with a manual reply.
2. Open **Settings > Automations & scenes > Blueprints** and choose
   **BTicino C3X2 Automatic quick reply**.
3. Select the outdoor unit under **Entrance**. Enter a delay from
   1 to 60 seconds (default 10) and a sentence of up to 200 characters.
   Save one automation per entrance. Disable the automation to stop future replies.

The delay starts with the doorbell event. Once it expires, the speech
provider still needs time to generate the audio. If the call ends first, the visitor hears nothing. Use a local
speech provider to keep the sentence on your network.

Only calls attributed directly to the selected entrance qualify. A floor
bell, an assumed default entrance or a restored event cannot start a reply.
An answer, a changed call or loss of the live camera cancels the wait.
The quick reply action checks the call again after preparing speech.
An occupied call is left alone. There is no retry.

Avoid running visitor reception, another automatic reply or a recording
on the same ring. **Run actions** cannot
reproduce a real doorbell event.

## Check the result

Review the automation trace for the selected entrance. Confirm that the
event came from the expected unit and the call was still ringing after the
delay. For interactive prompts, use [visitor reception](2-use.md#visitor-reception)
instead of combining both automations on one call.
