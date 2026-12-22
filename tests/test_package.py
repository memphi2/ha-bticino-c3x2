"""One installable archive with explicit runtime assets."""

import hashlib
import json
import shutil
from zipfile import ZipFile

import pytest

from scripts import package


@pytest.fixture
def agent(tmp_path):
    directory = tmp_path / "build/device_agent"
    shutil.copytree(package.ROOT / "native_agent/scripts", directory)
    shutil.copyfile(package.ROOT / "native_agent/VERSION", directory / "version")
    for name in package.AGENT_PROGRAMS:
        (directory / name).write_bytes(b"\x7fELF\x02\x01" + bytes(12) + b"\xb7\x00")
    write_manifest(directory)
    return directory


def write_manifest(directory):
    (directory / "manifest").write_text(
        "".join(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
            for path in sorted(directory.iterdir())
            if path.name != "manifest"
        )
    )


def test_single_archive(tmp_path, agent):
    destination = tmp_path / "test.zip"
    panel = {"c3x2-panel": b"demo", "PANEL_NOTICES": "notice", "favourite.bin": b"demo"}
    with pytest.raises(ValueError):
        package.build(destination, {}, agent)
    package.build(destination, panel, agent)
    with ZipFile(destination) as archive:
        assert archive.testzip() is None
        version = json.loads(archive.read("manifest.json"))["version"]
        assert archive.read("device_agent/version").decode().strip() == version
        files = set(archive.namelist())
        assert len(files) == len(archive.namelist())
        assert files >= set(panel) | {
            "device_agent/manifest",
            "device_agent/c3x2-agent",
            "frontend/c3x2-doorbell-card.js",
            "frontend/c3x2-pages.js",
            "LICENSE",
            "NOTICE",
            "PRIVACY.md",
            "THIRD_PARTY_NOTICES",
            "manifest.json",
        }
        assert {f"device_agent/{p.name}" for p in agent.iterdir()} <= files
        assert not any(name.endswith((".c", ".h", ".o", ".zip")) for name in files)


def test_refuse_modified_agent(agent):
    binary = agent / "c3x2-agent"
    binary.write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum"):
        package.agent_files(agent)
    write_manifest(agent)
    with pytest.raises(ValueError, match="ARM64"):
        package.agent_files(agent)
    binary.unlink()
    write_manifest(agent)
    with pytest.raises(ValueError, match="Incomplete"):
        package.agent_files(agent)


def test_refuse_stale_or_extra_files(agent):
    (agent / "status.bash").write_text("changed")
    write_manifest(agent)
    with pytest.raises(ValueError, match="differs from source"):
        package.agent_files(agent)
    (agent / "a.sh").write_text("extra")
    write_manifest(agent)
    with pytest.raises(ValueError, match="manifest entry"):
        package.agent_files(agent)


def test_panel_notices_cover_every_compiled_component(tmp_path):
    build, lvgl = tmp_path / "build", tmp_path / "lvgl"
    fonts = lvgl / "scripts/generators/built_in_font/font_license"
    files = {
        lvgl / "LICENCE.txt": "LVGL licence",
        fonts / "Montserrat/OFL.txt": "Montserrat licence",
        fonts / "FontAwesome5/LICENSE.txt": "Font Awesome licence",
        lvgl / "src/libs/tjpgd/LICENSE.txt": "JPEG decoder licence",
        lvgl / "src/misc/lv_math.c": "int a;\n/**\n * cubic-bezier Reference:\n"
        " * Copyright easing\n * Permission easing\n */\nint b;\n",
        build / "wayland-client-protocol.h": "/**\n * <pre>\n * Copyright client\n"
        " * Permission client\n * </pre>\n */\nstruct wl_buffer;\n",
    }
    for name in ("protocol.c", "output.c", "dmabuf.c", "viewport.c"):
        files[build / name] = f"/* {name} */\n/* Copyright {name} Permission */\n"
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    notices = package.panel_notices(build, lvgl)
    for part in (
        "LVGL licence",
        "JPEG decoder licence",
        "Copyright easing",
        "Copyright client",
        "Copyright protocol.c",
        "Copyright output.c",
        "Copyright dmabuf.c",
        "Copyright viewport.c",
    ):
        assert part in notices
    assert "int b" not in notices and "struct wl_buffer" not in notices
    lvgl_notice = lvgl / "LICENCE.txt"
    lvgl_notice.write_text(" ")
    with pytest.raises(ValueError, match="Empty panel"):
        package.panel_notices(build, lvgl)
    lvgl_notice.write_text(files[lvgl_notice])
    # A build without the client header or the easing notice is refused.
    (build / "wayland-client-protocol.h").write_text("struct wl_buffer;\n")
    with pytest.raises(ValueError, match="Wayland client"):
        package.panel_notices(build, lvgl)
    (build / "wayland-client-protocol.h").write_text(
        files[build / "wayland-client-protocol.h"]
    )
    (lvgl / "src/misc/lv_math.c").write_text("int a;\n")
    with pytest.raises(ValueError, match="cubic Bezier"):
        package.panel_notices(build, lvgl)


def test_the_build_and_the_integration_name_the_same_files():
    from pathlib import Path

    from custom_components.bticino_c3x2 import api, panel_favourite

    assert package.LAUNCHER_SHA == panel_favourite.LAUNCHER_SHA
    builds = Path(panel_favourite.__file__).with_name("display_builds.json")
    assert json.loads(builds.read_text()) == {
        api.SUPPORTED_FIRMWARE: panel_favourite.INPUT_SHA
    }
    assert (
        f"supported_firmware={api.SUPPORTED_FIRMWARE}"
        in api.SCRIPT.read_text().splitlines()
    )


def test_local_json_stays_out_of_archive(tmp_path, monkeypatch):
    (tmp_path / "manifest.json").write_text("{}")
    (tmp_path / "local-settings.json").write_text("{}")
    monkeypatch.setattr(package, "COMPONENT", tmp_path)
    names = {path.name for path in package.runtime_files()}
    assert "manifest.json" in names
    assert "local-settings.json" not in names


def test_mismatched_version_keeps_existing_archive(tmp_path, monkeypatch, agent):
    (tmp_path / "manifest.json").write_text('{"version":"different"}')
    monkeypatch.setattr(package, "COMPONENT", tmp_path)
    destination = tmp_path / "existing.zip"
    destination.write_bytes(b"previous")
    panel = {"c3x2-panel": b"demo", "PANEL_NOTICES": "notice", "favourite.bin": b"demo"}
    with pytest.raises(ValueError, match="versions differ"):
        package.build(destination, panel, agent)
    assert destination.read_bytes() == b"previous"


def test_package_is_independent_of_mtime_and_order(tmp_path, agent):
    import os

    panel = {"c3x2-panel": b"demo", "PANEL_NOTICES": "notice", "favourite.bin": b"demo"}
    first, second = tmp_path / "first.zip", tmp_path / "second.zip"
    package.build(first, panel, agent)
    for path in agent.iterdir():
        os.utime(path, (1234567890, 1234567890))
    package.build(second, dict(reversed(panel.items())), agent)
    assert first.read_bytes() == second.read_bytes()
    with ZipFile(first) as archive:
        assert archive.namelist() == sorted(archive.namelist())
        assert all(
            info.date_time == (2000, 1, 1, 0, 0, 0) for info in archive.infolist()
        )
        assert (
            archive.getinfo("device_agent/c3x2-agent").external_attr >> 16 == 0o100755
        )
        assert archive.getinfo("manifest.json").external_attr >> 16 == 0o100644
