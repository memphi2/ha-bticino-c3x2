"""The offers HA accepts from the station and the view offer HA sends."""

import pytest

from custom_components.bticino_c3x2.media_sdp import (
    validate_station_offer,
    validate_view_offer,
)

STATION_OFFER = """\
v=0
o=- 1 1 IN IP4 192.0.2.10
s=-
t=0 0
a=group:BUNDLE 0 1
m=audio 4000 UDP/TLS/RTP/SAVPF 111
c=IN IP4 192.0.2.10
a=mid:0
a=sendrecv
a=rtpmap:111 opus/48000/2
a=rtcp-mux
m=video 4002 UDP/TLS/RTP/SAVPF 96
c=IN IP4 192.0.2.10
a=mid:1
a=sendonly
a=rtpmap:96 H264/90000
a=rtcp-mux
"""

VIEW_OFFER = (
    STATION_OFFER.replace(
        "m=video 4002 UDP/TLS/RTP/SAVPF 96", "m=video 4002 UDP/TLS/RTP/SAVPF 100"
    )
    .replace("a=rtpmap:96 H264/90000", "a=rtpmap:100 H264/90000")
    .replace("a=sendonly", "a=recvonly")
)


def test_station_offer_is_audio_first_and_bundled():
    validate_station_offer(STATION_OFFER)


def test_station_offer_may_be_video_first_with_named_mids():
    header, audio, video = STATION_OFFER.split("m=")
    offer = (
        header.replace("BUNDLE 0 1", "BUNDLE video0 audio1")
        + "m="
        + video.replace("a=mid:1", "a=mid:video0")
        + "m="
        + audio.replace("a=mid:0", "a=mid:audio1")
    )
    validate_station_offer(offer)
    with pytest.raises(ValueError):
        validate_station_offer(
            offer.replace("BUNDLE video0 audio1", "BUNDLE audio1 video0")
        )


def test_view_offer_uses_receive_only_video():
    validate_view_offer(VIEW_OFFER)
    with pytest.raises(ValueError):
        validate_view_offer(STATION_OFFER)


@pytest.mark.parametrize(
    "change",
    [
        lambda s: s.replace(
            "m=audio 4000 UDP/TLS/RTP/SAVPF 111",
            "m=video 4000 UDP/TLS/RTP/SAVPF 96",
            1,
        ),
        lambda s: s.replace("a=group:BUNDLE 0 1", "a=group:BUNDLE 0", 1),
        lambda s: s.replace("a=sendonly\na=rtpmap:96", "a=recvonly\na=rtpmap:96", 1),
        lambda s: s.replace("SAVPF 111", "SAVPF  opus", 1),
        lambda s: s.replace("SAVPF 111", "SAVPF", 1),
        lambda s: s.replace("a=mid:1", "a=mid:0", 1),
        lambda s: s.replace("opus/48000/2", "opus/48000/1", 1),
        lambda s: s.replace("H264/90000", "VP8/90000", 1),
    ],
)
def test_station_offer_rejects_other_media(change):
    with pytest.raises(ValueError):
        validate_station_offer(change(STATION_OFFER))


def test_station_sdp_keeps_only_its_own_route():
    from custom_components.bticino_c3x2 import door_rtc

    station = "192.0.2.10"
    own = "a=candidate:1 1 udp 2130706431 192.0.2.10 4000 typ host"
    lines = [
        "v=0",
        "c=IN IP4 192.0.2.10",
        own,
        # Another address, a reflexive route, TCP and the RTCP component.
        "a=candidate:2 1 udp 2130706431 198.51.100.7 4000 typ host",
        "a=candidate:3 1 udp 1694498815 192.0.2.10 4000 typ srflx raddr 0.0.0.0",
        "a=candidate:4 1 tcp 1518280447 192.0.2.10 9 typ host tcptype active",
        "a=candidate:5 2 udp 2130706430 192.0.2.10 4001 typ host",
    ]
    assert door_rtc._station_lines(lines, station) == lines[:3]
    for refused in ("c=IN IP4 198.51.100.7", "a=remote-candidates:1 192.0.2.10 4000"):
        with pytest.raises(ValueError):
            door_rtc._station_lines(["v=0", refused], station)
