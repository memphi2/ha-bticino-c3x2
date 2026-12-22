"""Verify release inputs and compare the finished archive with the Git tree."""

import argparse
import hashlib
import json
import stat
import subprocess
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = "custom_components/bticino_c3x2/"
PROGRAMS = {
    "native_agent": (
        "device_agent/c3x2-agent",
        "device_agent/c3x2-am-link",
        "device_agent/libc3x2-am-local.so",
        "device_agent/libc3x2-av-owner.so",
    ),
    "panel": ("c3x2-panel", "favourite.bin", "PANEL_NOTICES"),
}
DOCS = ("LICENSE", "NOTICE", "PRIVACY.md", "THIRD_PARTY_NOTICES")
BUILD = {"scripts/release.sh", "scripts/relink.sh", "panel/build-release.sh"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def tracked():
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    return sorted(names.decode().rstrip("\0").split("\0"))


def inputs(root, names, group):
    files = {
        name: digest((root / name).read_bytes())
        for name in names
        if name in BUILD
        or (group == "panel" and name == "native_agent/VERSION")
        or (
            name.startswith(group + "/")
            and not name.startswith(group + "/tests/")
            and not name.endswith((".md", "/build-lock.json"))
        )
    }
    return digest(json.dumps(files, sort_keys=True).encode())


def check_inputs(root, names):
    outputs = {}
    for group, files in PROGRAMS.items():
        lock = json.loads((root / group / "build-lock.json").read_text())
        if lock["inputs_sha256"] != inputs(root, names, group):
            raise ValueError(f"{group} build inputs changed")
        if set(lock["outputs"]) != set(files):
            raise ValueError(f"Unexpected {group} output list")
        outputs.update(lock["outputs"])
    return outputs


def expected(root, names, outputs):
    files = {
        name.removeprefix(COMPONENT): digest((root / name).read_bytes())
        for name in names
        if name.startswith(COMPONENT) or name in DOCS
    }
    if files.keys() & outputs.keys():
        raise ValueError("Build output in checkout")
    files.update(outputs)
    manifest = "".join(
        f"{files[name]}  {name.removeprefix('device_agent/')}\n"
        for name in sorted(files)
        if name.startswith("device_agent/")
    )
    files["device_agent/manifest"] = digest(manifest.encode("ascii"))
    return files


def verify_zip(path, files):
    with ZipFile(path) as archive:
        if (
            len(archive.infolist()) != len(files)
            or set(archive.namelist()) != files.keys()
        ):
            raise ValueError("Missing, additional or duplicate archive entries")
        for info in archive.infolist():
            name = info.filename
            mode = info.external_attr >> 16
            executable = (
                name in PROGRAMS["native_agent"]
                or name == "c3x2-panel"
                or (
                    name.startswith("device_agent/")
                    and name.endswith((".sh", ".bash", "/wrapper-am", "/wrapper-av"))
                )
            )
            if mode != stat.S_IFREG | (0o755 if executable else 0o644):
                raise ValueError(f"Unexpected file type or mode: {name}")
            if digest(archive.read(info)) != files[name]:
                raise ValueError(f"Archive content mismatch: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, nargs="?")
    parser.add_argument("--write-locks", action="store_true")
    args = parser.parse_args()
    names = tracked()
    if args.write_locks:
        if not args.archive:
            parser.error("Supply the independently reviewed build archive")
        with ZipFile(args.archive) as z:
            manifests = {
                group: {
                    "inputs_sha256": inputs(ROOT, names, group),
                    "outputs": {n: digest(z.read(n)) for n in files},
                }
                for group, files in PROGRAMS.items()
            }
        outputs = {
            n: v for lock in manifests.values() for n, v in lock["outputs"].items()
        }
        verify_zip(args.archive, expected(ROOT, names, outputs))
        for group, lock in manifests.items():
            (ROOT / group / "build-lock.json").write_text(
                json.dumps(lock, indent=2) + "\n"
            )
    outputs = check_inputs(ROOT, names)
    if args.archive:
        verify_zip(args.archive, expected(ROOT, names, outputs))


if __name__ == "__main__":
    main()
