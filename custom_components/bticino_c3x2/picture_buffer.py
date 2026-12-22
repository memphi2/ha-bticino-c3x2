"""Bound the live H.264 backlog independently of session ownership."""

import asyncio

type Reader = asyncio.Queue[bytes | None]

# Pictures a slow reader may fall behind before it is resynchronised.
BACKLOG = 90
GROUP_PICTURES = 150
GROUP_BYTES = 4 * 1024 * 1024
# A four-byte Annex B delimiter contains this three-byte prefix as its suffix.
START_CODE = b"\x00\x00\x01"


def has_unit(picture: bytes, types: tuple[int, ...]) -> bool:
    """Whether the Annex B picture holds a NAL unit of one of these types."""
    at = picture.find(START_CODE)
    while at != -1 and at + len(START_CODE) < len(picture):
        if picture[at + len(START_CODE)] & 31 in types:
            return True
        at = picture.find(START_CODE, at + len(START_CODE))
    return False


def starts_picture_group(picture: bytes) -> bool:
    """True for a picture that a decoder can start from (SPS or IDR slice)."""
    return has_unit(picture, (5, 7))


class PictureBuffer:
    def __init__(self) -> None:
        self.readers: dict[Reader, bool] = {}
        self.group: list[bytes] | None = None
        self.group_bytes = 0

    def join(self, queue: Reader) -> None:
        self.readers[queue] = self.group is not None
        for picture in self.group or ():
            queue.put_nowait(picture)

    def end(self) -> None:
        for reader in self.readers:
            reader.put_nowait(None)
        self.readers.clear()
        self.group = None
        self.group_bytes = 0

    def push(self, data: bytes) -> bool:
        key = starts_picture_group(data)
        if key:
            self.group = [data]
            self.group_bytes = len(data)
        elif self.group is not None:
            self.group.append(data)
            self.group_bytes += len(data)
            if len(self.group) > GROUP_PICTURES or self.group_bytes > GROUP_BYTES:
                self.group = None
        for queue, started in self.readers.items():
            if queue.qsize() >= BACKLOG:
                # Drop the backlog and let this reader restart at a key picture.
                while not queue.empty():
                    queue.get_nowait()
                self.readers[queue] = started = False
            if started or key:
                self.readers[queue] = True
                queue.put_nowait(data)
        return key
