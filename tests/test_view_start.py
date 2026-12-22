"""Simulate the station's initial RTP discontinuity with the pinned receiver."""

from types import SimpleNamespace

from aiortc.jitterbuffer import JitterBuffer
from aiortc.rtp import RtpPacket

from custom_components.bticino_c3x2 import door_rtc


def packet(seq, stamp, marker=1):
    item = RtpPacket(sequence_number=seq & 65535, timestamp=stamp, marker=marker)
    item._data = bytes([seq % 256])
    return item


def test_start_gap_releases_complete_pictures_and_requests_keyframe(monkeypatch):
    clock = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(door_rtc, "time", clock)
    now = 100
    stock = JitterBuffer(512, is_video=True)
    view = door_rtc.ViewStartBuffer(512)
    for buffer in (view, stock):
        assert len(buffer.add(packet(65530, 0))[1]) == 1
        assert buffer.add(packet(13, 28800)) == (False, [])
    now += 0.13
    assert stock.add(packet(14, 32400)) == (False, [])
    pli, frames = view.add(packet(14, 32400))
    assert pli and [x.timestamp for x in frames] == [28800, 32400]
    assert view.add(packet(12, 25200), retransmitted=True) == (False, [])
    assert len(view.add(packet(15, 36000))[1]) == 1
    now += 2
    assert view.add(packet(17, 43200)) == (False, [])
    now += 0.25
    assert view.add(packet(18, 46800)) == (False, [])


def test_reordered_and_fragmented_keyframes(monkeypatch):
    now = 0
    monkeypatch.setattr(door_rtc, "time", SimpleNamespace(monotonic=lambda: now))
    view = door_rtc.ViewStartBuffer(512)
    assert view.add(packet(7, 0, 0)) == (False, [])
    assert view.add(packet(9, 0)) == (False, [])
    now += 0.08
    pli, frames = view.add(packet(8, 0, 0), retransmitted=True)
    assert not pli and frames[0].data == bytes([7, 8, 9])
    assert view.add(packet(10, 3600, 0)) == (False, [])
    now += 0.2
    assert view.add(packet(11, 3600, 0)) == (False, [])
    assert view.add(packet(13, 3600)) == (False, [])
    now += 0.14
    pli, frames = view.add(packet(14, 7200))
    assert pli and [x.data for x in frames] == [bytes([14])]
