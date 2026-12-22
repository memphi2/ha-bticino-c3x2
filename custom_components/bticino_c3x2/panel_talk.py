"""The station microphone for the camera shown on the panel.

It opens only by a tap on the display and only for a camera that Home
Assistant reports as able to take speech. Nothing is recorded or kept.
"""

import asyncio
import shlex
from contextlib import AsyncExitStack

import av
import numpy as np

from .media_player import RATE, speaker_idle

# One tap talks for at most this long. Another tap starts anew.
TALK_SECONDS = 60
# A source gets this long to take the microphone.
START_SECONDS = 10
# The microphone arrives in parts of 20 ms: two channels of 16 bit.
SAMPLES = RATE // 50
PART = SAMPLES * 4

# Hold an advisory lock on an existing directory. Never create a lock file.
# The reader ends as soon as the station needs its sound for a ring or a call,
# and every end returns the input switch to where it was found.
_MIC = rf"""
set -eu
exec 9</proc/asound/card1
/usr/bin/flock -n 9
[[ $(cat /proc/asound/card1/id) == microphone ]]
[[ $(cat /proc/asound/card1/pcm0c/sub0/status) == closed ]]
[[ $(cat /proc/asound/card2/id) == tas ]]
off() {{
    /usr/bin/amixer -c "$1" cget "name=$2" | grep -Eq 'values=off(,off)?$'
}}
free() {{
    off tas 'EXT HP2 Enable' && off tas EN_HP_RING && off tas EN_HP_VDE &&
        off tas EN_HP_NOECHO && off microphone EN_MIC
}}
input() {{
    /usr/bin/amixer -q -c microphone cset name=EN_MIC_NOECHO "$1"
}}
free || exit 1
off microphone EN_MIC_NOECHO
reader=
trap '[[ -z $reader ]] || kill "$reader" 2>/dev/null || true; input off' EXIT
trap 'exit 1' HUP TERM INT
input on
/usr/bin/timeout {TALK_SECONDS + 5} /usr/bin/arecord -q -D MIC_NOECHO -t raw \
    -f S16_LE -c 2 -r {RATE} --buffer-time=100000 &
reader=$!
while kill -0 "$reader" 2>/dev/null; do
    free || exit 1
    /bin/sleep 0.2
done
"""
CAPTURE = "exec /bin/bash -c " + shlex.quote(_MIC)


def two_way(entity):
    """Home Assistant's own answer: the camera declares speech and it is switched on."""
    capabilities = getattr(entity, "camera_capabilities", None)
    return getattr(capabilities, "two_way_audio", False) is True


def voice(data):
    """One part of the microphone as a frame. Only its first channel is speech.

    Both sides carry it, in the layout of the silence it alternates with.
    """
    samples = np.frombuffer(data, "<i2")[::2]
    frame = av.AudioFrame.from_ndarray(
        np.repeat(samples, 2).reshape(1, -1), format="s16", layout="stereo"
    )
    frame.sample_rate = RATE
    return frame


class Line:
    """Speech over the camera's own connection.

    A view of a camera that takes speech opens with a track to send on and
    sends silence. The microphone only changes what that track carries, so
    the connection and its picture stay as they are.
    """

    def __init__(self, talk):
        self.talk = talk
        # A picture of this connection reached the panel.
        self.shown = False
        # The connection ended while the microphone was open or opening.
        self.cut = False
        self._voice = None

    def connected(self, voice):
        """The camera's answer takes our sound: offer the button."""
        self._voice = voice
        self.talk.offer(self)

    def refuse(self):
        """The camera's answer takes no sound. The view goes on listening."""
        self._voice = None

    def closed(self):
        self._voice = None
        if self.talk.source is self:
            self.cut = self.talk.busy
            self.talk.withdraw()

    async def start(self):
        voice = self._voice
        return None if voice is None else voice.push

    def stop(self):
        """Silence again, without what was still waiting."""
        if self._voice is not None:
            self._voice.clear()


class LiveTalk:
    """The microphone of one live view.

    The camera's sound goes on while the microphone is open; speaker button
    and slider keep working. A ring, a call or a busy station ends the speech
    at once.
    """

    def __init__(self, view, index):
        self.view = view
        self.index = index
        self.source = None
        self.open = False
        self._owner = asyncio.current_task()
        self._task = None
        self._told = None

    @property
    def busy(self):
        return self._task is not None

    def offer(self, source):
        """The camera takes speech: offer the panel its microphone button."""
        self.source = source
        self._tell()

    def withdraw(self):
        self.source = None
        self.stop()
        self._tell()

    def ask(self, on):
        """The panel's microphone button."""
        if not on:
            self.stop()
        elif self.source is not None and self._task is None:
            self._task = asyncio.create_task(self._run(self.source))

    def stop(self):
        if self._task is not None:
            self._task.cancel()

    def _tell(self):
        state = 0 if self.source is None else 2 if self.open else 1
        if state != self._told and self.view.task is self._owner:
            self._told = state
            self.view.writer.write(f"TALK {self.index} {state}\n".encode())

    async def _run(self, source):
        try:
            if not speaker_idle(self.view.entry):
                return
            async with asyncio.timeout(START_SECONDS):
                push = await source.start()
            if push is None:
                return
            async with AsyncExitStack() as stack, asyncio.timeout(TALK_SECONDS):
                microphone = await self.view._speaker(stack, CAPTURE)
                if microphone is None:
                    return
                try:
                    self.open = True
                    self._tell()
                    while speaker_idle(self.view.entry) and self.source is source:
                        async with asyncio.timeout(1):
                            data = await microphone.stdout.readexactly(PART)
                        if push(voice(data)) is False:
                            break
                finally:
                    if microphone.exit_status is None:
                        microphone.terminate()
        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            pass
        finally:
            self.open = False
            self._task = None
            source.stop()
            self._tell()

    async def close(self):
        task = self._task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
