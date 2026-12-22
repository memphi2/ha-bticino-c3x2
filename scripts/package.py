"""Build the installation archive."""

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components/bticino_c3x2"


def runtime_files():
    """Use explicit runtime globs, never incidental files in the worktree."""
    for pattern in (
        "*.py",
        "display_builds.json",
        "icons.json",
        "manifest.json",
        "strings.json",
        "services.yaml",
        "panel_favourite.bash",
        "brand/*.png",
        "frontend/c3x2-doorbell-card.js",
        "frontend/c3x2-pages.js",
        "blueprints/*.yaml",
        "translations/*.json",
    ):
        for path in sorted(COMPONENT.glob(pattern)):
            if (
                not path.is_file()
                or path.is_symlink()
                or not path.resolve().is_relative_to(COMPONENT)
            ):
                raise ValueError(f"Unexpected runtime path {path.name}")
            yield path


AGENT_PROGRAMS = {
    "c3x2-agent",
    "c3x2-am-link",
    "libc3x2-am-local.so",
    "libc3x2-av-owner.so",
}


def agent_files(agent):
    """Check release output independently of the files in the source checkout."""
    manifest = agent / "manifest"
    if agent.is_symlink() or manifest.is_symlink() or not manifest.is_file():
        raise ValueError(
            f"Missing or invalid agent manifest at {manifest}. Run the ARM64 bundle build first."
        )
    sources = ROOT / "native_agent"
    scripts = {
        path.name: path for path in (sources / "scripts").iterdir() if path.is_file()
    }
    scripts["version"] = sources / "VERSION"
    expected = AGENT_PROGRAMS | scripts.keys()
    files = {"manifest": manifest.read_bytes()}
    for line in files["manifest"].decode("ascii").splitlines():
        digest, _, name = line.partition("  ")
        if name not in expected or name in files:
            raise ValueError("Invalid agent manifest entry")
        path = agent / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Invalid agent file {name}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Invalid agent checksum for {name}")
        if name in AGENT_PROGRAMS:
            if data[:6] != b"\x7fELF\x02\x01" or data[18:20] != b"\xb7\x00":
                raise ValueError(f"Expected an ARM64 agent file: {name}")
        elif data != scripts[name].read_bytes():
            raise ValueError(f"Agent file differs from source: {name}")
        files[name] = data
    if files.keys() != expected | {"manifest"}:
        raise ValueError("Incomplete station agent")
    return files


# The launcher the integration accepts (panel_favourite.LAUNCHER_SHA).
LAUNCHER_SHA = "0efc81bb23565d6a70475b77d9b8a3d005d9a7a1a0d20c918008e808dfb349f2"


def panel_files(build_dir, lvgl):
    """Include the optional ARM64 client and notices from its build inputs."""
    binary = (build_dir / "c3x2-panel").read_bytes()
    if binary[:6] != b"\x7fELF\x02\x01" or binary[18:20] != b"\xb7\x00":
        raise ValueError("Expected an ARM64 panel")
    launcher = (build_dir / "favourite.bin").read_bytes()
    if hashlib.sha256(launcher).hexdigest() != LAUNCHER_SHA:
        raise ValueError("Unexpected panel launcher")
    return {
        "favourite.bin": launcher,
        "c3x2-panel": binary,
        "PANEL_NOTICES": panel_notices(build_dir, lvgl),
    }


def panel_notices(build_dir, lvgl):
    """Every notice of code compiled into the panel, read from its build inputs."""
    fonts = lvgl / "scripts/generators/built_in_font/font_license"
    notices = [
        (
            "LVGL 9.6.1 with TJpgDec and cubic Bezier easing, Montserrat and Font "
            "Awesome 5 font subsets, Wayland client header and protocols. Uses the system GStreamer and GLib "
            "shared libraries (GStreamer: LGPL-2.0-or-later, GLib: LGPL-2.1-or-later)."
        )
    ]
    notices += [
        path.read_text()
        for path in (
            lvgl / "LICENCE.txt",
            fonts / "Montserrat/OFL.txt",
            fonts / "FontAwesome5/LICENSE.txt",
            lvgl / "src/libs/tjpgd/LICENSE.txt",
        )
    ]
    # The easing code in lv_math.c carries its own MIT notice.
    source = (lvgl / "src/misc/lv_math.c").read_text()
    start = source.find(" * cubic-bezier Reference:")
    if start < 0:
        raise ValueError("Missing cubic Bezier notice")
    notices.append(
        source[source.rindex("/*", 0, start) : source.index("*/", start) + 2]
    )
    header = (build_dir / "wayland-client-protocol.h").read_text()
    start, end = header.find("<pre>"), header.find("</pre>")
    if start < 0 or end < start:
        raise ValueError("Missing Wayland client notice")
    notices.append(header[start + 5 : end].rstrip(" *"))
    for name in ("protocol.c", "output.c", "dmabuf.c", "viewport.c"):
        source = (build_dir / name).read_text()
        start = source.index("/*", source.index("*/") + 2)
        license_text = source[start : source.index("*/", start) + 2]
        if "Copyright" not in license_text or "Permission" not in license_text:
            raise ValueError("Missing protocol notice")
        notices.append(license_text)
    if any(not notice.strip() for notice in notices):
        raise ValueError("Empty panel notice")
    return "\n\n".join(notices)


def build(destination, panel, agent):
    if set(panel) != {"c3x2-panel", "favourite.bin", "PANEL_NOTICES"}:
        raise ValueError("Incomplete panel")
    bundle = agent_files(agent)
    files = list(runtime_files())
    version = json.loads((COMPONENT / "manifest.json").read_text())["version"]
    if version != bundle["version"].decode("ascii").strip():
        raise ValueError("Integration and agent versions differ")
    entries = {
        path.relative_to(COMPONENT).as_posix(): path.read_bytes() for path in files
    }
    entries.update({f"device_agent/{name}": data for name, data in bundle.items()})
    entries.update(panel)
    for name in ("NOTICE", "LICENSE", "THIRD_PARTY_NOTICES", "PRIVACY.md"):
        entries[name] = (ROOT / name).read_bytes()
    with ZipFile(destination, "w") as archive:
        for name, data in sorted(entries.items()):
            # Ignore checkout timestamps, process umask and host platform.
            info = ZipInfo(name, (2000, 1, 1, 0, 0, 0))
            info.create_system = 3
            executable = (
                name == "c3x2-panel"
                or name.startswith("device_agent/")
                and (
                    name.split("/")[1] in AGENT_PROGRAMS
                    or name.endswith((".bash", ".sh", "/wrapper-am", "/wrapper-av"))
                )
            )
            info.external_attr = (0o100755 if executable else 0o100644) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)


if __name__ == "__main__":
    dist = ROOT / "dist"
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--panel-cache", type=Path, default=Path.home() / ".cache/c3x2-panel"
    )
    parser.add_argument(
        "--agent-dir", type=Path, default=ROOT / "native_agent/build/device_agent"
    )
    parser.add_argument("--lvgl", type=Path)
    parser.add_argument("--output", type=Path, default=dist / "bticino_c3x2.zip")
    args = parser.parse_args()
    cache = args.panel_cache
    files = panel_files(cache / "build/9.6.1/arm64", args.lvgl or cache / "lvgl")
    destination = args.output
    destination.parent.mkdir(exist_ok=True, parents=True)
    temporary = destination.with_suffix(".tmp")
    try:
        build(temporary, files, args.agent_dir)
        with ZipFile(temporary) as archive:
            if archive.testzip() is not None:
                raise ValueError("Invalid archive")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
