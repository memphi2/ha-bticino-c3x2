"""Checks of the offers and answers exchanged with the station.

Both directions are checked here before anything is passed on.
"""

from typing import TypedDict


class _Section(TypedDict):
    kind: str
    payloads: list[str]
    lines: list[str]


AUDIO_PAYLOAD = 111
STATION_VIDEO_PAYLOAD = 96
VIEW_VIDEO_PAYLOAD = 100


def _media_sections(sdp: str) -> list[_Section]:
    sections = []
    current: _Section | None = None
    for line in sdp.splitlines():
        if line.startswith("m="):
            parts = line.split()
            if len(parts) < 4:
                raise ValueError("Invalid media section")
            current = {
                "kind": parts[0][2:],
                "payloads": parts[3:],
                "lines": [],
            }
            sections.append(current)
        elif current is not None:
            current["lines"].append(line)
    return sections


def _validate_offer(
    sdp: str, *, video_direction: str, video_payload: int, native_station: bool = False
) -> None:
    """Require bundled Opus/111 and H.264 on ``video_payload``, as directed."""
    lines = sdp.splitlines()
    sections = _media_sections(sdp)
    order = [item["kind"] for item in sections]
    if native_station and order == ["video", "audio"]:
        video, audio = sections
        bundle, audio_mid, video_mid = "video0 audio1", "audio1", "video0"
    elif order == ["audio", "video"]:
        audio, video = sections
        bundle, audio_mid, video_mid = "0 1", "0", "1"
    else:
        raise ValueError("Unexpected offer media order")
    if audio["payloads"] != [str(AUDIO_PAYLOAD)] or video["payloads"] != [
        str(video_payload)
    ]:
        raise ValueError("Offer uses unexpected payload types")
    if f"a=group:BUNDLE {bundle}" not in lines:
        raise ValueError("Offer must bundle audio and video")
    if (
        f"a=mid:{audio_mid}" not in audio["lines"]
        or f"a=mid:{video_mid}" not in video["lines"]
    ):
        raise ValueError("Offer is missing media ids")
    if (
        "a=sendrecv" not in audio["lines"]
        or f"a={video_direction}" not in video["lines"]
    ):
        raise ValueError("Offer has unexpected media directions")
    if f"a=rtpmap:{AUDIO_PAYLOAD} opus/48000/2" not in [
        line.lower() for line in audio["lines"]
    ]:
        raise ValueError("Offer is missing Opus/111")
    if f"a=rtpmap:{video_payload} h264/90000" not in [
        line.lower() for line in video["lines"]
    ]:
        raise ValueError(f"Offer is missing H264/{video_payload}")


def validate_view_offer(sdp: str) -> None:
    """Require HA's own view offer: audio first, video recvonly on 100."""
    _validate_offer(sdp, video_direction="recvonly", video_payload=VIEW_VIDEO_PAYLOAD)


def validate_station_offer(sdp: str) -> None:
    """Require the station's offer: video sendonly on 96.

    Audio comes first, or video first with the MIDs ``video0`` and ``audio1``.
    """
    _validate_offer(
        sdp,
        video_direction="sendonly",
        video_payload=STATION_VIDEO_PAYLOAD,
        native_station=True,
    )
