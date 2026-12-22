"""Correlate one outdoor pickup with fresh, matching local observations."""

import re
from time import monotonic

_AUDIO = re.compile(r"\*#7\*\*31#([05])\*[0-9]{1,3}##")
WINDOW = 2.0
# A preview can already be playing while the user decides to answer.
PREVIEW_WINDOW = 6.0


class AnswerSource:
    """Keep ambiguous pickups unknown. Never infer pickup from routing alone."""

    def __init__(self) -> None:
        self.pressed: float | None = None
        self.released: float | None = None
        self.indication: tuple[bool, float] | None = None
        self.answered: float | None = None
        self.remote_stream: float | None = None
        self.negotiated = False
        self.channel: str | None = None
        self.audio_at: float | None = None
        self.saw_busy = False
        self.conflict = False
        self.candidate: str | None = None

    def request(self, frame: str, own: bool | None) -> None:
        if self.answered is not None or frame not in ("*8*84##", "*8*85##"):
            return
        now = monotonic()
        if own is not False:
            self.conflict = True
        elif frame == "*8*84##":
            self.pressed = now
            self.released = None
        elif self.pressed is not None and now - self.pressed <= WINDOW:
            self.released = now
        else:
            self.conflict = True

    def indicate(self, busy: bool) -> None:
        if self.answered is None:
            self.saw_busy |= busy
            self.indication = (busy, monotonic())
        elif self.candidate and (not self.indication or busy != self.indication[0]):
            # The display changed before audio corroborated the pending answer.
            self.conflict = True
            self.candidate = None

    def signals(self) -> list[str]:
        return [
            name
            for name, present in (
                ("key_pair", self.released is not None),
                ("incoming_stream", self.remote_stream is not None),
                (
                    "busy" if self.indication and self.indication[0] else "free",
                    self.indication is not None,
                ),
                (
                    "previously_busy",
                    self.saw_busy
                    and self.indication is not None
                    and not self.indication[0],
                ),
                ("remote_audio", self.channel == "5"),
                ("local_audio", self.channel == "0"),
                ("conflict", self.conflict),
            )
            if present
        ]

    def timings(self) -> dict[str, int]:
        """Signed offsets from the answer, without absolute times or identifiers."""
        if self.answered is None:
            return {}
        return {
            name: round((stamp - self.answered) * 1000)
            for name, stamp in (
                ("key_release", self.released),
                ("incoming_stream", self.remote_stream),
                ("display", self.indication[1] if self.indication else None),
                ("audio", self.audio_at),
            )
            if stamp is not None
        }

    def reset_stream(self, *, negotiated: bool = False) -> None:
        self.remote_stream = None
        self.negotiated = negotiated
        if self.candidate == "app":
            self.candidate = None
            self.conflict = True

    def incoming_stream(self) -> None:
        self.remote_stream = monotonic()

    def remote_pending(self) -> bool:
        return bool(
            self.indication
            and self.indication[0]
            and monotonic() - self.indication[1] <= WINDOW
        )

    def answer(self, recipient: str | None) -> None:
        self.answered = monotonic()
        if self.conflict or not self.indication:
            return
        busy, stamp = self.indication
        if self.answered - stamp > WINDOW:
            return
        if busy:
            if (
                recipient == "app"
                and self.remote_stream is not None
                and self.answered - self.remote_stream
                <= (PREVIEW_WINDOW if self.negotiated else WINDOW)
                and self.pressed is None
            ):
                self.candidate = "app"
        elif (
            self.released is not None
            and self.released <= stamp
            and self.answered - self.released <= WINDOW
        ):
            self.candidate = "display"

    def audio(self, frame: str) -> str | None:
        match = _AUDIO.fullmatch(frame)
        if not match or self.answered is None:
            return None
        if self.channel is not None:
            return None
        if self.audio_at is None:
            self.audio_at = monotonic()
        candidate, self.candidate = self.candidate, None
        if monotonic() - self.answered > WINDOW or self.conflict:
            return None
        self.channel = match[1]
        if candidate == ("app" if match[1] == "5" else "display"):
            return candidate
        if candidate:
            self.conflict = True
        return None
