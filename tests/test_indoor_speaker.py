"""Indoor announcements without an attached speaker."""

import asyncio
import subprocess
import wave
from contextlib import asynccontextmanager
from io import BytesIO
from threading import Event
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import homeassistant.components
import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.bticino_c3x2 import media_player as mp

SOURCE = "media-source://tts/tts.example?message=test"


def sound():
    buf = BytesIO()
    with wave.open(buf, "wb") as file:
        file.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        file.writeframes(b"\xff\x3f" * 960)
    return buf.getvalue()


@pytest.fixture
def player(monkeypatch):
    process = MagicMock(exit_status=None)
    process.stdin.drain = AsyncMock()
    process.wait = AsyncMock(
        side_effect=lambda **kw: setattr(process, "exit_status", 0)
    )
    ssh = MagicMock()
    ssh.run = AsyncMock(return_value=NS(stdout=b"station\n", exit_status=0))
    ssh.create_process.return_value.__aenter__.return_value = process

    @asynccontextmanager
    async def acquire():
        yield ssh

    station = NS(
        last_update_success=True,
        door_stream=None,
        data=NS(firmware=mp.SUPPORTED_FIRMWARE, identity="station"),
        feed=NS(ready=True, closed=False, sessions=NS(kind=None, busy=False)),
        smart_home=NS(ssh=NS(acquire=acquire)),
    )
    entry = NS(
        unique_id="station",
        runtime_data=station,
        data={"host_key": "key", "private_key": "secret"},
    )
    hass = NS(
        config=NS(components={"tts"}),
        async_create_task=asyncio.create_task,
        async_add_executor_job=asyncio.to_thread,
    )
    found = []
    asyncio.run(mp.async_setup_entry(hass, entry, found.extend))
    (speaker,) = found
    speaker.hass = hass
    speaker.async_write_ha_state = MagicMock()
    monkeypatch.setattr(
        homeassistant.components,
        "tts",
        NS(async_get_media_source_audio=AsyncMock(return_value=("wav", sound()))),
        raising=False,
    )
    return speaker, ssh, process


def test_speech_only_and_limited_gain(player):
    speaker, ssh, process = player
    assert not speaker.entity_registry_enabled_default
    asyncio.run(speaker.async_play_media("music", SOURCE, announce=True))
    ssh.create_process.assert_called_once_with(mp.PLAY, encoding=None)
    data = b"".join(call.args[0] for call in process.stdin.write.call_args_list)
    assert len(data) == 2880 * 4
    assert speaker.volume_level == 0.4
    assert 1100 < max(memoryview(data).cast("h")) < 1200
    process.stdin.write_eof.assert_called_once()
    process.wait.assert_awaited_once_with(check=True)
    assert speaker.state == "idle"


@pytest.mark.parametrize(
    "reason", ["url", "busy", "identity", "unsupported", "credentials"]
)
def test_rejected(player, reason):
    speaker, ssh, _ = player
    if reason in ("unsupported", "credentials"):
        if reason == "unsupported":
            speaker.coordinator.data.firmware = "unknown"
        else:
            speaker.entry.data.clear()
        add = MagicMock()
        asyncio.run(mp.async_setup_entry(speaker.hass, speaker.entry, add))
        add.assert_not_called()
        return
    if reason == "busy":
        speaker.coordinator.feed.sessions.kind = "call"
    if reason == "identity":
        ssh.run.return_value.stdout = b"another"
    with pytest.raises(HomeAssistantError):
        asyncio.run(
            speaker.async_play_media(
                "music", "https://example.org" if reason == "url" else SOURCE
            )
        )
    ssh.create_process.assert_not_called()
    if reason != "identity":
        homeassistant.components.tts.async_get_media_source_audio.assert_not_called()


@pytest.mark.parametrize("reason", ["stop", "incoming", "lost"])
def test_interrupt(player, reason):
    speaker, _, process = player

    async def exercise():
        first = asyncio.Event()
        process.stdin.write.side_effect = lambda data: first.set()
        task = asyncio.create_task(speaker.async_play_media("music", SOURCE))
        await asyncio.wait_for(first.wait(), 3)
        if reason == "stop":
            await speaker.async_media_stop()
        elif reason == "incoming":
            speaker.coordinator.feed.sessions.kind = "waiting"
        else:
            speaker.coordinator.feed.ready = False
        await task

    asyncio.run(exercise())
    process.stdin.write.assert_called_once()
    process.terminate.assert_called_once()
    assert speaker.state == "idle"


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [("normal", "on\noff\n"), ("failed", "on\noff\n"), ("busy", ""), ("call", "on\n")],
)
def test_output_restore(tmp_path, scenario, expected):
    card = tmp_path / "card"
    (card / "pcm0p/sub0").mkdir(parents=True)
    (card / "id").write_text("tas")
    (card / "pcm0p/sub0/status").write_text("closed")
    mixer = tmp_path / "mixer"
    mixer.write_text("""#!/bin/bash
if [[ $1 == -q ]]; then
    echo "$6" >> changes
elif [[ $4 == name=EN_HP_RING && -e ringing ]]; then
    echo 'values=on,on'
else
    echo 'values=off'
fi
""")
    mixer.chmod(0o700)
    if scenario == "busy":
        (tmp_path / "ringing").touch()
    command = {"failed": "exit 3", "call": "touch ringing"}.get(scenario, "true")
    script = mp._ROUTE.replace("/proc/asound/card2", "./card").replace(
        "/usr/bin/amixer", "./mixer"
    )
    result = subprocess.run(
        ["/bin/bash", "-c", script + command], cwd=tmp_path, timeout=5, check=False
    )
    assert (result.returncode == 0) == (scenario in ("normal", "call"))
    changes = tmp_path / "changes"
    assert (changes.read_text() if changes.exists() else "") == expected


def test_browse_chimes(player):
    speaker, ssh, _ = player
    speaker.hass.config.language = "de"
    browse = speaker.async_browse_media
    root = asyncio.run(browse())
    assert len(root.children) == 2
    for folder, prefix, numbers in zip(
        root.children, ("ring", "chime"), (range(8, 15), range(1, 16)), strict=True
    ):
        page = asyncio.run(browse(folder.media_content_type, folder.media_content_id))
        assert not page.can_play
        assert [x.media_content_id for x in page.children if x.can_play] == [
            f"{prefix}:{n}" for n in numbers
        ]
    with pytest.raises(mp.chimes.BrowseError):
        asyncio.run(browse(None, "unknown"))
    ssh.run.assert_not_called()


@pytest.mark.parametrize(
    "source",
    ["ring:7", "ring:15", "chime:0", "chime:16", "chime:1;invalid", "ring:8\n"],
)
def test_chime_id(player, source):
    speaker, ssh, _ = player
    with pytest.raises(HomeAssistantError):
        asyncio.run(speaker.async_play_media("music", source))
    ssh.run.assert_not_called()


def stereo():
    buf = BytesIO()
    with wave.open(buf, "wb") as file:
        file.setparams((2, 2, 16000, 0, "NONE", "NONE"))
        file.writeframes(b"\xff\x3f" * 1920)
    return buf.getvalue()


@pytest.mark.parametrize(
    "reason",
    [
        "dnd",
        "schedule",
        "quiet",
        "unknown",
        "wrong",
        "too_big",
        "mono",
        "short",
        "ring:8",
        "chime:15",
        "stop",
    ],
)
def test_chimes(player, monkeypatch, reason):
    speaker, ssh, process = player
    station = speaker.coordinator
    station.ringer_lock = asyncio.Lock()
    # Volume and do-not-disturb come from the last status poll.
    mode = {"dnd": 1, "schedule": 2}.get(reason, 0)
    station.dnd = None if reason == "unknown" else {"mode": mode}
    station.data.raw = {"ring_volume": 0 if reason == "quiet" else 50}
    payload = {"too_big": bytes(400001), "mono": sound(), "short": stereo()[:-8]}.get(
        reason, stereo()
    )
    identity = b"other" if reason == "wrong" else b"station"
    ssh.run.side_effect = [NS(stdout=identity, exit_status=0), NS(stdout=payload)]
    if reason == "stop":

        async def stop():
            first = asyncio.Event()
            process.stdin.write.side_effect = lambda data: first.set()
            task = asyncio.create_task(speaker.async_play_media("music", "ring:9"))
            await asyncio.wait_for(first.wait(), 3)
            await speaker.async_media_stop()
            await task

        asyncio.run(stop())
        process.terminate.assert_called_once()
    elif ":" in reason:
        asyncio.run(speaker.async_play_media("music", reason))
        assert ssh.run.await_args.kwargs["encoding"] is None
        assert "head -c 400001" in ssh.run.await_args.args[0]
        if reason == "ring:8":
            assert "call1.wav" in ssh.run.await_args.args[0]
        assert max(memoryview(process.stdin.write.call_args.args[0]).cast("h")) == 819
        process.wait.assert_awaited_once()
    else:
        with pytest.raises(HomeAssistantError):
            asyncio.run(speaker.async_play_media("music", "ring:9"))
        ssh.create_process.assert_not_called()
    assert speaker.state == "idle"
    homeassistant.components.tts.async_get_media_source_audio.assert_not_called()


def test_chime_resolves_only_known_targets(tmp_path, monkeypatch):
    known = tmp_path / "tone.wav"
    known.write_bytes(stereo())
    other = tmp_path / "other.wav"
    other.write_bytes(b"other")
    current = tmp_path / "assigned.wav"
    current.symlink_to(known)
    monkeypatch.setattr(mp.chimes, "TONES", {"chime:1": str(known)})
    monkeypatch.setattr(mp.chimes, "RINGS", {"ring:8": str(current)})
    command = ["/bin/sh", "-c", mp.chimes.command("ring:8")]
    assert subprocess.check_output(command, timeout=2) == known.read_bytes()
    current.unlink()
    current.symlink_to(other)
    failed = subprocess.run(command, check=False, capture_output=True, timeout=2)
    assert failed.returncode and not failed.stdout


def test_visitor_mp4_uses_station_speaker_and_releases_on_stop(player, tmp_path):
    import av
    import numpy as np
    from PIL import Image

    from custom_components.bticino_c3x2.capture_files import describe_clip, output_path
    from custom_components.bticino_c3x2.panel_camera import CameraView
    from custom_components.bticino_c3x2.ring_capture import mux

    speaker, ssh, process = player
    entry = speaker.entry
    entry.options = {}
    hass = speaker.hass
    hass.config.media_dirs = {"local": str(tmp_path)}
    path = output_path(hass)
    path.parent.mkdir()
    encoder = av.CodecContext.create("libx264", "w")
    encoder.width, encoder.height, encoder.pix_fmt = 320, 192, "yuv420p"
    encoder.options = {"preset": "ultrafast", "tune": "zerolatency"}
    pics = [
        (
            i / 10,
            bytes(
                encoder.encode(
                    av.VideoFrame.from_image(Image.new("RGB", (320, 192), "green"))
                )[0]
            ),
        )
        for i in range(5)
    ]
    samples = (np.sin(np.arange(24000) * 0.1) * 16000).astype("int16")
    mux(path, pics, samples)
    record = {"id": "a", "clip": describe_clip(hass, path)}
    entry.runtime_data.snapshots = NS(
        journal=NS(closed=False, items=lambda: [record], current=lambda _: record)
    )

    async def run():
        writer = MagicMock()
        writer.drain = AsyncMock()
        handler = CameraView(hass, entry, writer)
        handler.visitors.load()
        handler.select({144: "_visit0"}, 144, play=True)
        await asyncio.wait_for(handler.task, 3)
        ssh.create_process.assert_called_once_with(mp.PLAY, encoding=None)
        data = b"".join(call.args[0] for call in process.stdin.write.call_args_list)
        assert 23000 <= len(data) // 4 <= 26000
        assert 500 < max(memoryview(data).cast("h")) < 2500
        process.stdin.write_eof.assert_called_once()
        assert writer.write.call_args.args[0] == b"CLIP_END 144 1\n"
        assert len(writer.write.call_args_list) == 6
        process.reset_mock()
        handler.select({144: "_visit0"}, 144, play=True)
        async with asyncio.timeout(2):
            while not process.stdin.write.called:
                await asyncio.sleep(0.01)
        await handler.close()
        process.terminate.assert_called_once()
        entry.runtime_data.feed.sessions.busy = True
        handler.select({144: "_visit0"}, 144, play=True)
        await asyncio.wait_for(handler.task, 3)
        assert ssh.create_process.call_count == 2
        assert writer.write.call_args.args[0] == b"CLIP_END 144 1\n"

    asyncio.run(run())


def test_live_camera_sound_uses_the_station_speaker_until_the_view_ends(
    player, monkeypatch
):
    from custom_components.bticino_c3x2 import panel_camera as cam
    from custom_components.bticino_c3x2.panel_sound import Samples

    speaker, ssh, process = player
    entry = speaker.entry
    entry.options = {}
    release = Event()

    def fake(source, index, stop, *, verify_ssl, resize, sound):
        yield Samples(b"\x00\x04" * 1920)
        yield cam.packet(index, "H", 320, 192, b"data")
        release.wait(2)

    monkeypatch.setattr(cam, "demux", fake)
    monkeypatch.setattr(
        cam.camera,
        "get_camera_from_entity_id",
        lambda *_: NS(stream_source=AsyncMock()),
    )
    monkeypatch.setattr(
        cam.camera,
        "async_get_stream_source",
        AsyncMock(return_value="rtsp://example.invalid/live"),
    )

    kept = MagicMock(async_load=AsyncMock(return_value=None))
    monkeypatch.setattr(cam, "sound_store", MagicMock(return_value=kept))

    async def run():
        writer = MagicMock()
        writer.drain = AsyncMock()
        handler = cam.CameraView(speaker.hass, entry, writer)
        handler.platform = MagicMock(return_value="generic")
        handler._lower_streams = MagicMock(return_value=[])
        handler.task = asyncio.current_task()
        view = asyncio.create_task(handler.stream(48, "camera.x"))
        handler.task = view
        async with asyncio.timeout(2):
            # The sound and the first picture, in whatever order they arrive.
            while not process.stdin.write.called or writer.write.call_count < 2:
                if view.done():
                    view.result()
                    pytest.fail("Camera stopped before audio")
                await asyncio.sleep(0.01)
        ssh.create_process.assert_called_once_with(mp.LISTEN, encoding=None)
        # Half way up the slider, where a new entry starts.
        process.stdin.write.assert_called_once_with(b"\x00\x01" * 1920)
        assert [call.args[0] for call in writer.write.call_args_list] == [
            b"SOUND 48 1 50\n",
            b"%48 H 320 192 0 4\ndata",
        ]
        # A ring takes the speaker: the view goes on in silence.
        entry.runtime_data.feed.sessions.kind = "ring"
        handler.sound.offer(Samples(b"\x02\x00" * 1920))
        async with asyncio.timeout(2):
            while (
                not process.terminate.called
                or writer.write.call_args.args[0] != b"SOUND 48 0 50\n"
            ):
                await asyncio.sleep(0.01)
        process.stdin.write.assert_called_once()
        assert writer.write.call_args.args[0] == b"SOUND 48 0 50\n"
        assert not view.done()
        release.set()
        await asyncio.wait_for(view, 2)
        assert handler.sound is None

    asyncio.run(run())


@pytest.mark.parametrize(("saved", "expected"), [(0.7, 0.7), (None, 0.4), (3, 0.4)])
def test_volume_outlasts_a_restart(player, monkeypatch, saved, expected):
    speaker, _ssh, _process = player
    last = None if saved is None else mp._Volume(saved)
    monkeypatch.setattr(
        speaker, "async_get_last_extra_data", AsyncMock(return_value=last)
    )
    monkeypatch.setattr(mp.CoordinatorEntity, "async_added_to_hass", AsyncMock())
    asyncio.run(speaker.async_added_to_hass())
    assert speaker.volume_level == expected


def test_volume_is_stored_while_the_station_is_unavailable(player):
    # Attributes are not kept for an unavailable entity; the restore data is.
    speaker, _ssh, _process = player
    speaker._attr_volume_level = 0.65
    assert speaker.extra_restore_state_data.as_dict() == {"volume_level": 0.65}
