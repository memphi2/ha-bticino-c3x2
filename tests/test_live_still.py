"""A camera image during a stream decodes each picture once."""

from fractions import Fraction

import pytest

from custom_components.bticino_c3x2 import video

av = pytest.importorskip("av")


def h264(count, size=(64, 48)):
    """Annex B pictures of one group: a key picture, then the others."""
    try:
        encoder = av.CodecContext.create("libx264", "w")
    except (av.FFmpegError, ValueError):
        pytest.skip("no H.264 encoder")
    encoder.width, encoder.height = size
    encoder.pix_fmt = "yuv420p"
    encoder.time_base = Fraction(1, 25)
    encoder.options = {"tune": "zerolatency", "g": "1000"}
    encoder.max_b_frames = 0
    pictures = []
    for number in range(count):
        frame = av.VideoFrame(*size, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes([number * 7 % 256]) * plane.buffer_size)
        frame.pts = number
        pictures.extend(bytes(packet) for packet in encoder.encode(frame))
    pictures.extend(bytes(packet) for packet in encoder.encode(None))
    return pictures


def test_pictures_are_decoded_once_and_a_new_group_starts_over(monkeypatch):
    pictures = h264(12)
    decoded = []
    packet = av.Packet

    def counted(data):
        decoded.append(len(data))
        return packet(data)

    monkeypatch.setattr(av, "Packet", counted)
    still = video.LiveStill()
    group = list(pictures[:6])
    first = still.jpeg_of(group, tuple(group))
    assert first and first.startswith(b"\xff\xd8")
    assert len(decoded) == 6
    # Nothing new: the same JPEG, nothing decoded.
    assert still.jpeg_of(group, tuple(group)) is first
    assert len(decoded) == 6
    # Two more pictures: only those are decoded.
    group.extend(pictures[6:8])
    assert still.jpeg_of(group, tuple(group)) != first
    assert len(decoded) == 8
    # Less quality gives a smaller file.
    coarse = video.live_jpeg(tuple(group), quality=50)
    assert len(coarse) < len(video.live_jpeg(tuple(group), quality=95))
    decoded[8:] = []
    # Another size of the same picture is encoded again, not decoded again.
    assert still.jpeg_of(group, tuple(group), 32, 24)
    assert len(decoded) == 8
    # A new group (another list) starts a new decoder.
    other = list(pictures[:3])
    assert still.jpeg_of(other, tuple(other))
    assert len(decoded) == 11


def test_rejected_pictures_give_no_image():
    still = video.LiveStill()
    group = [b"\x00\x00\x00\x01\x65garbage"]
    assert still.jpeg_of(group, tuple(group)) is None
    assert still.jpeg_of([], ()) is None


@pytest.mark.parametrize(
    ("saved", "used"),
    [(None, 90), (50, 50), (95, 95), (49, 90), (96, 90), ("80", 90), (True, 90)],
)
def test_only_a_quality_in_range_is_used(saved, used):
    assert video.jpeg_quality({"snapshot_jpeg_quality": saved}) == used
