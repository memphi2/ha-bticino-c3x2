"""The call's sound uses the live view's relays, and only away from home."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.bticino_c3x2 import door_rtc, talk, viewer

SERVERS = [SimpleNamespace(urls="turn:relay.example", username="u", credential="c")]


@pytest.mark.parametrize(
    ("remote", "cloud", "expected"),
    [
        ("127.0.0.2", False, ()),
        ("1.1.1.1", False, tuple(SERVERS)),
        ("127.0.0.1", True, tuple(SERVERS)),
        (None, False, ()),
    ],
)
def test_relays_are_given_only_to_a_browser_outside(
    monkeypatch, remote, cloud, expected
):
    monkeypatch.setattr(viewer, "async_get_ice_servers", lambda hass: list(SERVERS))
    monkeypatch.setattr(viewer, "is_cloud_connection", lambda hass: cloud)
    request = SimpleNamespace(remote=remote) if remote else None
    monkeypatch.setattr(viewer, "current_request", Mock(get=lambda: request))
    assert viewer.relay_servers(object()) == expected


def test_a_talk_leg_is_built_with_the_relays_it_is_given():
    seen = []
    rtc = SimpleNamespace(new_peer=lambda servers=(): seen.append(servers) or Mock())
    receiver = Mock()
    talk.Leg(rtc, receiver, SERVERS)
    talk.Leg(rtc, receiver)
    assert seen == [SERVERS, ()]


def test_a_peer_carries_the_relays():
    peer = door_rtc.new_peer(SERVERS)
    server = peer._RTCPeerConnection__configuration.iceServers[0]
    assert (server.urls, server.username, server.credential) == (
        "turn:relay.example",
        "u",
        "c",
    )
