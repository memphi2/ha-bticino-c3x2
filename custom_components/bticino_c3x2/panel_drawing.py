"""Shared drawing primitives for native dashboard cards."""

import math
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import TypeVar

from PIL import Image, ImageDraw, ImageFont

Item = TypeVar("Item")
Rect = tuple[int, int, int, int]
Action = int | str

PALETTE = (
    "#68d6fa",
    "#79dfb3",
    "#ffbb78",
    "#beabff",
    "#f88d9b",
    "#efd96c",
    "#76aaff",
    "#cd91be",
)
WHITE = "#edf5fd"
MUTED = "#afc1d5"


@lru_cache(maxsize=1)
def system_font() -> str | None:
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/noto/NotoSans-Regular.ttf",
    ):
        if Path(path).is_file():
            return path
    return None


@lru_cache(maxsize=24)
def font(size: int) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, bool]:
    if path := system_font():
        try:
            return ImageFont.truetype(path, size), True
        except OSError:
            pass
    return ImageFont.load_default(size), False


LATIN = str.maketrans(
    {
        "ß": "ss",
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "Ä": "Ae",
        "Ö": "Oe",
        "Ü": "Ue",
        "µ": "u",
        "€": "EUR",
        "©": "(c)",
        "–": "-",
        "°": " deg ",
    }
)


def latin_label(text: str) -> str:
    """Keep unit symbols legible on systems with only Pillow's basic font."""
    normalized = unicodedata.normalize("NFKD", text.translate(LATIN))
    return normalized.encode("ascii", "ignore").decode().replace(" deg ", "°") or "-"


def number(value: str | float | None) -> float | None:
    if value is None:
        return None
    try:
        n = float(value)
        if abs(n) < 1e18:
            return n
    except (ValueError, TypeError, OverflowError):
        pass
    return None


class Canvas:
    def __init__(self, de: bool) -> None:
        self.de = de
        self.im = Image.new("RGB", (988, 424), "#0e1219")
        self.d = ImageDraw.Draw(self.im)
        self.targets: list[tuple[Rect, Action]] = []

    def color(self, n: int) -> str:
        return PALETTE[n % len(PALETTE)]

    def box(
        self, rect: Rect, action: Action | None = None, color: str = "#36485c"
    ) -> None:
        self.d.rounded_rectangle(rect, 16, fill="#1b2635", outline=color, width=2)
        if action is not None:
            self.targets.append((rect, action))

    def legend(self, x: int, y: int, name: str) -> None:
        """Keep the end of long names visible for numbered or room-specific series."""
        face = font(17)[0]
        if face.getlength(name) > 220:
            size = min(16, len(name) // 2)
            while size > 1 and face.getlength(name[:size] + "..." + name[-size:]) > 220:
                size -= 1
            name = name[:size] + "..." + name[-size:]
        self.text(x, y, name, 17, 220)

    def reading(self, x: int, y: int, name: str, value: str, width: int) -> None:
        """Reserve room for the measurement before clipping the caption."""
        size = 18
        full = f"{name} · {value}" if name and value else name or value
        face = font(size)[0]
        if not value or face.getlength(full) <= width:
            self.text(x, y, full, size, width)
            return
        space = min(width, math.ceil(face.getlength(value)))
        if space + 48 < width:
            self.text(x - width / 2, y, name, size, width - space - 12, MUTED, "lm")
            self.text(x + width / 2, y, value, size, space, WHITE, "rm")
        else:
            self.text(x, y, value, size, width)

    def text(
        self,
        x: float,
        y: float,
        label: object,
        size: int = 22,
        width: float = 880,
        color: str = WHITE,
        anchor: str = "mm",
    ) -> None:
        label = " ".join(str(label).split())[:160]
        f, unicode_font = font(size)
        if not unicode_font and not label.isascii():
            label = latin_label(label)
        if f.getlength(label) > width:
            lo, hi = 0, len(label)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if f.getlength(label[:mid] + "...") <= width:
                    lo = mid
                else:
                    hi = mid - 1
            label = label[:lo] + "..."
        self.d.text((x, y), label, font=f, anchor=anchor, fill=color)

    def message(self, msg: str | None = None) -> None:
        self.box((208, 168, 780, 256))
        self.text(494, 212, msg or ("Keine Daten" if self.de else "No data"), 24, 550)

    def page(self, items: list[Item], count: int, index: int) -> list[Item]:
        pages = math.ceil(len(items) / count)
        if pages <= 1:
            return items
        i = index % pages
        for x, label, action in [(8, "<", "prev"), (882, ">", "next")]:
            self.box((x, 369, x + 96, 421), action)
            self.text(x + 48, 394, label)
        self.text(494, 394, f"{i + 1} / {pages}")
        return items[i * count : (i + 1) * count]
