"""Dynamic panel display files and the settings copy's isolation."""

import json

import pytest

from custom_components.bticino_c3x2.display_overlay import DisplayFiles
from custom_components.bticino_c3x2.ram_guard import CONFIG_SHADOW


def files(*, extra=False, prefix="abcdef"):
    modules = [
        {"type": "BNVL", "subSystem": "SCS", "id": f"{prefix}-0000-000000000001"}
    ]
    favourites = [{"type": "sample", "pvtId": str(i)} for i in range(3)]
    if extra:
        modules.append(
            {
                "type": "BNOT",
                "subSystem": "SCS",
                "id": f"{prefix}-1111-000000000002",
                "hidden": False,
                "name": "Other",
            }
        )
        favourites.append({"type": "ActivationType.Generic", "pvtId": "242"})
    return DisplayFiles(
        json.dumps({"jsonrpc": "2.0", "modules": modules, "extra": True}).encode(),
        json.dumps(favourites).encode(),
    )


@pytest.mark.parametrize("extra", [True, False])
def test_first_favourite_preserves_others(extra):
    from custom_components.bticino_c3x2.targets import parse_modules

    original = files(extra=extra)
    view = original.with_smart_home()
    assert original == files(extra=extra)
    favs = json.loads(view.favourites)
    assert favs[0]["type"] == "ActivationType.Generic"
    assert favs[1:] == json.loads(original.favourites)
    obj = json.loads(view.modules)
    actor = obj["modules"].pop()
    assert actor["name"] == "Smart Home"
    assert actor["id"].startswith("abcdef-")
    assert (
        actor["id"]
        != json.loads(files(prefix="001122").with_smart_home().modules)["modules"][-1][
            "id"
        ]
    )
    assert parse_modules([dict(actor, pvtAddr=favs[0]["pvtId"])]) == ()
    assert obj == json.loads(original.modules)


@pytest.mark.parametrize(
    "bad",
    [
        DisplayFiles(b"{}", b"[]"),
        DisplayFiles(files().modules, b"[null]"),
        DisplayFiles(files().modules, b'[{"type":"a","type":"b","pvtId":"x"}]'),
        DisplayFiles(files().modules.replace(b"abcdef-", b"x-"), files().favourites),
        DisplayFiles(
            files(extra=True).modules.replace(b"abcdef-", b"001122-", 1),
            files().favourites,
        ),
        DisplayFiles(files().modules, files().with_smart_home().favourites),
        DisplayFiles(files().with_smart_home().modules, files().favourites),
    ],
)
def test_conflicts(bad):
    with pytest.raises(ValueError):
        bad.with_smart_home()


def test_settings_shadow_covers_temporary_files_and_cleanup():
    import subprocess

    script = CONFIG_SHADOW
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    assert 'cp -a --sparse=always --reflink=never "$cfg/." "$d/display/"' in script
    assert 'mount --rbind "$d/display" "$cfg"' in script
    assert "gui_file=$cfg/0/gui_settings.json" in script
    release = script.split("config_release() {")[1].split("\n}")[0]
    assert release.index('umount "$cfg"') < release.index("sha256sum -c")


def test_usb_is_masked_before_discovery_or_copy():
    import shlex
    import subprocess

    script = CONFIG_SHADOW
    child = shlex.split(script.split("unshare -m /bin/sh -c ", 1)[1])[0]
    subprocess.run(["sh", "-n"], input=child, text=True, check=True)
    for name in ("usbkey", "usbkey_dir"):
        assert (
            child.index("mount --make-rprivate /")
            < child.index(f'test ! -L "$cfg/{name}"')
            < child.index(f' "$cfg/{name}"', child.index("mount --bind"))
            < child.index("find ")
            < child.index("du -sk")
            < child.index("cp -a")
        )
    assert script.index("    prepare_usb ||") < script.index("mount --rbind")
    assert script.index("mount --rbind") < script.index("    usb_ready ||")


@pytest.mark.parametrize(
    "parent,child,options,expected",
    [
        (2, 4, "ro,noatime", 0),
        (1, 3, "ro,noatime", 1),
        (2, 3, "ro,noatime", 1),
        (2, 4, "rw,noatime", 1),
        (2, 4, "ro,relatime", 1),
        (2, 5, "ro,noatime", 1),
    ],
)
def test_usb_checks_visible_mount_pair(tmp_path, parent, child, options, expected):
    import subprocess

    from custom_components.bticino_c3x2.ram_guard import _USB

    mounts = tmp_path / "mounts"
    mounts.write_text(
        "1 0 1:1 / /cfg rw - ext4 disk rw\n"
        "3 1 1:2 / /cfg/usbkey_dir rw,relatime - vfat disk rw\n"
        "2 1 0:1 / /cfg rw - tmpfs tmpfs rw\n"
        f"4 2 1:2 / /cfg/usbkey_dir {options} - vfat disk rw\n"
    )
    script = (
        _USB.replace("/proc/self/mountinfo", '"$mounts"')
        + """
mounts=$1
visible_mount_id() {
    if test "$1" = /cfg; then echo "$pid"; else echo "$cid"; fi
}
pid=$2
cid=$3
usb_readonly /cfg/usbkey_dir
"""
    )
    result = subprocess.run(
        ["bash", "-c", script, "test", mounts, str(parent), str(child)], check=False
    )
    assert result.returncode == expected


@pytest.mark.parametrize("fail_at", [0, 1, 2])
def test_usb_read_only_mounts_and_partial_cleanup(tmp_path, fail_at):
    import subprocess

    from custom_components.bticino_c3x2.ram_guard import _USB

    for folder in ("source", "display"):
        (tmp_path / folder / "usbkey_dir").mkdir(parents=True)
        (tmp_path / folder / "usbkey").touch()
    (tmp_path / "source/usbkey").write_bytes(b"image")
    # Model file and directory binds, including a failure before remount.
    script = (
        """
set -eu
d=$1
cfg=$d/source
count=0
fail_at=$2
echo "2 0 3 4 $d/display rw - tmpfs tmpfs rw" > "$d/mounts"
mountpoint() { test -d "$2"; }
mount() {
    if test "$1" = --bind; then
        rm -r "$3" && ln -s "$2" "$3"
        echo "1$count 2 3 4 $3 rw - vfat disk ro" >> "$d/mounts"
    else
        test "$2" = remount,bind,ro,noatime || return 1
        count=$((count+1))
        test "$count" != "$fail_at" || return 1
        sed -i '$s/rw/ro,noatime/' "$d/mounts"
    fi
}
umount() { unlink "$1"; }
"""
        + _USB.replace("/proc/self/mountinfo", '"$d/mounts"')
        + """
visible_mount_id() {
    case "$1" in
        "$d/display") echo 2 ;;
        "$d/display/usbkey") echo 10 ;;
        "$d/display/usbkey_dir") echo 11 ;;
        *) return 1 ;;
    esac
}
if prepare_usb; then
    test "$fail_at" = 0
    test "$(cat "$d/display/usbkey")" = image
    sed -i 's/ro,noatime/rw/' "$d/mounts"
    if usb_readonly "$d/display/usbkey"; then exit 1; fi
else
    test "$fail_at" != 0
fi
usb_release "$d/display"
"""
    )
    subprocess.run(["bash", "-c", script, "test", tmp_path, str(fail_at)], check=True)
    assert not any(path.is_symlink() for path in (tmp_path / "display").iterdir())
    assert (tmp_path / "source/usbkey").read_bytes() == b"image"


def test_favourite_inputs_and_command(monkeypatch, tmp_path):
    import shlex
    import subprocess

    from custom_components.bticino_c3x2 import panel_favourite as panel

    path = tmp_path / "favourite.bin"
    path.write_bytes(b"sample")
    monkeypatch.setattr(panel, "LAUNCHER", path)
    with pytest.raises(ValueError):
        panel.prepare(files())
    monkeypatch.setattr(panel, "LAUNCHER_SHA", panel.digest(path.read_bytes()))
    with pytest.raises(ValueError):
        panel.prepare(files())
    path.write_bytes(bytes(panel._LAUNCHER_SIZE))
    monkeypatch.setattr(panel, "LAUNCHER_SHA", panel.digest(path.read_bytes()))
    cmd, payload = panel.prepare(files())
    view = files().with_smart_home()
    assert payload.startswith(path.read_bytes()) and payload.endswith(
        view.modules + view.favourites
    )
    assert (
        len(payload)
        == len(view.modules + view.favourites) + len(path.read_bytes()) + 24
    )
    script = shlex.split(cmd)[-1]
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    assert script.index("trap restore EXIT") < script.index("mount --bind")
    assert script.index('restart_display "$patch_mapping"') < script.index(
        "echo ACTIVE"
    )
    assert "stat -Lc %d /run" in script
    assert "umount -l" in script and "read -r -t 180" in script
    assert "reboot" not in script
    assert script.index('sha "$input_sha" "$app"') < script.index(
        'cp "$app" candidate.so'
    )
    assert script.index('sha "$candidate_sha" candidate.so') < script.index(
        "mount --bind"
    )


@pytest.mark.parametrize(
    "failure", [None, "open", "before", "after", "outside", "source"]
)
def test_display_range_checks_are_independent(tmp_path, failure):
    """Both local checks must reject even with matching whole-file digests."""
    import subprocess
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    original = b"example"
    result = b"excelle"
    payload = result[2:6]
    (tmp_path / "input").write_bytes(original)
    (tmp_path / "launcher").write_bytes(payload)
    script = Path(panel.__file__).with_suffix(".bash").read_text()
    functions = script[
        script.index("range_matches()") : script.index("\nbuild_display\n")
    ]
    before = panel.digest(original[2:6])
    after = panel.digest(payload)
    row = [
        2,
        4,
        "input" if failure == "source" else "launcher",
        0,
        after if failure == "before" else before,
        before if failure == "after" else after,
    ]
    if failure == "open":
        # A row without digests relies on the whole-file sums alone.
        row[4:] = ["-", "-"]
    command = (
        "set -eu\napp=input\n"
        f"input_sha={panel.digest(original)}\n"
        f"candidate_sha={panel.digest(original if failure == 'outside' else result)}\n"
        f"ranges='{' '.join(map(str, row))}'\n"
        + script[script.index("sha() {") : script.index("receive() {")]
        + functions
        + "\nbuild_display\n"
    )
    proc = subprocess.run(["bash", "-c", command], cwd=tmp_path, check=False)
    assert (proc.returncode == 0) == (failure in (None, "open"))
    assert (tmp_path / "input").read_bytes() == original
    candidate = (tmp_path / "candidate.so").read_bytes()
    if failure == "before":
        assert candidate == original
    elif failure != "source":
        assert candidate == result


def test_flash_baseline_is_set_only_on_first_activation(tmp_path):
    import subprocess

    from custom_components.bticino_c3x2.ram_guard import _START, _STORAGE_CHECK

    stats = tmp_path / "stat"
    guard = tmp_path / "guard"
    script = (
        """
d=$1
cfg=$2
stat() { if test "$4" = /var/volatile; then echo tmpfs; else echo ext4; fi; }
protected() { test -f "$d/active"; }
config_prepare() { :; }
config_release() { :; }
"""
        + _STORAGE_CHECK
        + _START.replace("/sys/block/mmcblk2/stat", str(stats))
    )
    for value in ("initial", "updated"):
        stats.write_text(value)
        subprocess.run(["bash", "-c", script, "test", guard, tmp_path], check=True)
        assert (guard / "flash-start").read_text() == "initial"


@pytest.mark.parametrize("storage", ["ram_empty", "ram_copy", "device"])
def test_archive_modes(tmp_path, storage):
    import subprocess

    from custom_components.bticino_c3x2 import ram_guard

    cfg = tmp_path / "source"
    src = cfg / "47/messages"
    src.mkdir(parents=True, mode=0o750)
    (src / "previous").write_text("old")
    dest = tmp_path / "display/47/messages"
    dest.mkdir(parents=True)
    # Model the bind with a reference to a disposable archive.
    script = (
        """
set -eu
d=$1
cfg=$d/source
storage=$2
stat() {
    if test "$1" = -f; then echo ext4; else command stat "$@"; fi
}
mount() {
    if test "$1" = --bind; then
        rmdir "$3" && ln -s "$2" "$3"
    else
        test "$4" = size=64m,nosuid,nodev,noexec,mode=0700
    fi
}
"""
        + ram_guard._STORAGE_CHECK
        + ram_guard._ARCHIVE
        + "\nprepare_archive"
    )
    subprocess.run(["bash", "-c", script, "test", tmp_path, storage], check=True)
    assert (tmp_path / "archive-mode").read_text() == storage
    assert (dest / "previous").exists() == (storage != "ram_empty")
    assert dest.stat().st_mode == src.stat().st_mode
    (dest / "new").write_text("new")
    assert (src / "new").exists() == (storage == "device")
    assert (src / "previous").read_text() == "old"


def test_archive_and_kept_folders_are_hidden_before_copy():
    from custom_components.bticino_c3x2 import ram_guard

    child = ram_guard._COPY_CONFIG
    assert (
        child.index("for part in 47/messages $keep")
        < child.index('mount --bind "$d/empty" "$cfg/$part"')
        < child.index("du -sk")
        < child.index("cp -a")
    )
    assert "size=48m," in ram_guard.CONFIG_SHADOW


def test_options_choose_what_stays_on_the_device():
    import shlex

    from custom_components.bticino_c3x2 import ram_guard

    def chosen(options):
        script = shlex.split(ram_guard.command(options=options))[-1]
        return script[script.rindex("\nstorage=") :].split("\n")[1:3]

    everything = ["storage=device", "keep='72/connman 70'"]
    assert chosen(None) == chosen({}) == everything
    assert chosen(
        {
            ram_guard.RECORDINGS: "ram_copy",
            "wifi_settings_on_device": False,
            "station_logs_on_device": True,
        }
    ) == ["storage=ram_copy", "keep=70"]
    off = dict.fromkeys(ram_guard.KEPT, False)
    assert chosen(off) == ["storage=device", "keep=''"]
    with pytest.raises(ValueError):
        ram_guard.command(options={ram_guard.RECORDINGS: "other"})


@pytest.mark.parametrize("keep", ["72/connman 70", "72/connman", ""])
def test_kept_folders_reach_the_device(tmp_path, keep):
    import subprocess

    from custom_components.bticino_c3x2 import ram_guard

    folders = ("72/connman", "70")
    for tree in ("source", "display"):
        for part in folders:
            (tmp_path / tree / part).mkdir(parents=True)
            (tmp_path / tree / part / "file").write_text(tree)
    # Model the bind with a reference to the original folder.
    script = (
        """
set -eu
d=$1
cfg=$d/source
keep=$2
mount() { rm -r "$3" && ln -s "$2" "$3"; }
stat() { echo ext4; }
mountpoint() { test -e "$d/bound"; }
"""
        + ram_guard._STORAGE_CHECK
        + ram_guard._KEEP
        + """
kept_ready
prepare_kept
if test -n "$keep"; then ! kept_ready; fi
touch "$d/bound"
kept_ready
"""
    )
    subprocess.run(["bash", "-c", script, "test", tmp_path, keep], check=True)
    for part in folders:
        (tmp_path / "display" / part / "file").write_text("changed")
        original = (tmp_path / "source" / part / "file").read_text()
        assert (original == "changed") == (part in keep.split())


def test_a_folder_the_station_lacks_is_not_kept(tmp_path):
    import subprocess

    from custom_components.bticino_c3x2.ram_guard import _KEEP

    (tmp_path / "source").mkdir()
    script = "set -eu\nd=$1\ncfg=$d/source\nkeep=70\n" + _KEEP
    subprocess.run(
        ["bash", "-c", script + "prepare_kept\nkept_ready", "test", tmp_path],
        check=True,
    )
    assert not (tmp_path / "kept").exists()


@pytest.mark.parametrize("left", [None, "pending", "active"])
def test_an_unfinished_start_is_taken_back(tmp_path, left):
    import subprocess

    from custom_components.bticino_c3x2.ram_guard import _START, _STORAGE_CHECK

    guard = tmp_path / "guard"
    if left:
        guard.mkdir(mode=0o700)
        (guard / left).write_text("full")
        (guard / "settings.sha256").write_text("outdated")
    script = (
        """
d=$1
cfg=$2
stat() {
    if test "$1" = -c; then echo 0:700
    elif test "$4" = /var/volatile; then echo tmpfs; else echo ext4; fi
}
protected() { test "$(cat "$d/active" 2>/dev/null)" = full && test -f "$d/copied"; }
config_prepare() { echo sums > "$d/settings.sha256"; $3 || return 1; : > "$d/copied"; }
config_release() { rm -f "$d/copied"; test ! -f "$d/settings.sha256"; }
""".replace("$3", "$works")
        + _STORAGE_CHECK
        + _START
    )

    def start(works):
        return subprocess.run(
            ["bash", "-c", f"works={works}\n{script}", "test", guard, tmp_path],
            check=False,
        ).returncode

    if left == "active":
        # An active protection that fails its check is never replaced.
        assert start("true") == 1 and (guard / "active").exists()
        return
    # The station changed its settings during the copy: the next start works.
    assert start("false") != 0 and not guard.exists()
    assert start("true") == 0 and (guard / "active").exists()


@pytest.mark.parametrize("failing", ["", "original", "restart_display"])
def test_a_failed_restore_still_clears_the_station(tmp_path, failing):
    import subprocess
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    script = Path(panel.__file__).with_name("panel_favourite.bash").read_text()

    def part(name):
        return (
            f"{name}() {{" + script.split(f"\n{name}() {{")[1].split("\n}")[0] + "\n}\n"
        )

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    for name in ("launcher", "candidate.so", "modules", "favourites", "request"):
        (scratch / name).touch()
    body = (
        "set -eu\nd=$1\ncd $d\nflag=$d.flag\nmarker=$d/active\nreload=1\n"
        "shortcut=0\ndefault_mapping=x\ndest=(a b c)\nsrc=(d e f)\n"
        'flock() { :; }\nlocked() { "$@"; }\nstation_idle() { :; }\numount() { :; }\n'
        f'step() {{ echo "$1" >> $d.log; test "$1" != "{failing}"; }}\n'
        "original() { step original; }\nrestart_display() { step restart_display; }\n"
        + part("cleanup")
        + part("restore")
        + "trap restore EXIT\nreason=timeout\nfalse\n"
    )
    done = subprocess.run(
        ["bash", "-c", body, "test", scratch],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.stdout == ("FAILED\n" if failing else "RESTORED timeout\n")
    assert not scratch.exists()
    log = (tmp_path / "scratch.log").read_text().split()
    assert log == ["original", "restart_display"]


@pytest.mark.parametrize("elapsed", [0, 30])
def test_lease_renewals_do_not_each_check_the_display(elapsed):
    import subprocess
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    script = Path(panel.__file__).with_name("panel_favourite.bash").read_text()
    loop = script[script.index("display_ok()") :]
    body = (
        "set -eu\nowner=\npatch_mapping=x\n"
        "gui() { echo gui >&2; return 1; }\nsleep() { :; }\n"
        + loop.replace("checked=$SECONDS", f"checked=$((SECONDS - {elapsed}))", 1)
        + '\necho "end ${reason:-}"\n'
    )
    done = subprocess.run(
        ["bash", "-c", body],
        input="keep\nkeep\nkeep\n",
        capture_output=True,
        text=True,
        check=False,
    )
    if elapsed:
        # A due check that fails twice ends the lease for the display.
        assert done.stdout == "end display\n" and done.stderr == "gui\ngui\n"
    else:
        # Renewals within 20 s leave the display alone until the input ends.
        assert done.stdout == "end closed\n" and done.stderr == ""


def test_playback_defers_display_before_staging(tmp_path):
    import subprocess
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    script = Path(panel.__file__).with_name("panel_favourite.bash").read_text()
    start = script.index("busy()")
    end = script.index('cd "$d"')
    result = subprocess.run(
        [
            "bash",
            "-c",
            "set -eu\nd=$1\nshortcut=0\nflag=$1.flag\n"
            "protected() { :; }\nsound_closed() { return 1; }\n" + script[start:end],
            "test",
            tmp_path / "stage",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 75 and result.stdout == "BUSY\n"
    assert not (tmp_path / "stage").exists()


@pytest.mark.parametrize("phase", ["activate", "restore"])
@pytest.mark.parametrize("interruption", ["call", "playback", "after_request", "none"])
def test_display_request_excludes_call_services(tmp_path, phase, interruption):
    """Use the real request and a delayed supervisor, with no station access."""
    import subprocess
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    script = Path(panel.__file__).with_name("panel_favourite.bash").read_text()
    functions = script[script.index("restart_display()") : script.index("\noriginal\n")]
    request = next(line for line in script.splitlines() if line.endswith(" >request"))
    activation = script[script.index('restart_display "$patch_mapping"') :].split(
        "flock -u 9", 1
    )[0]
    body = """
set -eu
d=$PWD
flag=$d/flag
marker=$d/active
shortcut=0
default_mapping=default
patch_mapping=patch
dest=()
reload=0
interruption=$1
pidof() { echo old; }
gui() { echo new; }
flock() { :; }
locked() { "$@"; }
station_idle() { [[ $interruption != call ]]; }
sound_closed() { [[ $interruption != playback ]]; }
busy() { exit 75; }
cleanup() { :; }
original() { interruption=$late; }
sleep() {
    if [[ -e $flag ]]; then
        if [[ $interruption == after_request ]]; then interruption=call; fi
        cat "$flag" >>processed
        rm "$flag"
    else
        echo waited >>waits
        interruption=none
    fi
}
"""
    body += functions + "\n" + request + "\n"
    if phase == "restore":
        body += "reload=1\nlate=$interruption\ninterruption=none\nrestore\n"
    else:
        body += activation + "test $reload = 1\n"
    result = subprocess.run(
        ["bash", "-c", body, "test", interruption],
        cwd=tmp_path,
        timeout=3,
        check=False,
    )
    delayed = interruption in {"call", "playback"}
    if phase == "activate" and delayed:
        assert result.returncode == 75
        assert not (tmp_path / "processed").exists()
    else:
        assert result.returncode == 0
        assert (tmp_path / "processed").read_text() == "gui-c300xii\n"
        assert (tmp_path / "waits").exists() == delayed
    assert not (tmp_path / "flag").exists()


def test_appended_shortcut_needs_both_original_digests():
    from custom_components.bticino_c3x2.panel_favourite import digest

    original = files()
    data = json.loads(original.favourites)
    base = json.dumps(data, separators=(",", ":")).encode()
    shortcut = json.loads(original.with_smart_home().favourites)[0]
    source = DisplayFiles(original.modules, json.dumps([*data, shortcut]).encode())
    module_sha, fav_sha = digest(original.modules), digest(base)
    restored = source.without_appended_shortcut(module_sha, fav_sha)
    assert restored.with_smart_home() == original.with_smart_home()
    for a, b in [(None, None), ("wrong", fav_sha), (module_sha, "wrong")]:
        with pytest.raises(ValueError):
            source.without_appended_shortcut(a, b).with_smart_home()
    for changed in [
        [shortcut, *data],
        [*data, shortcut, shortcut],
        [*data, {**shortcut, "name": "Other"}],
    ]:
        with pytest.raises(ValueError):
            DisplayFiles(
                original.modules, json.dumps(changed).encode()
            ).without_appended_shortcut(module_sha, fav_sha).with_smart_home()


@pytest.mark.parametrize(
    "event", ["ready", "switch", "busy", "unrelated", "missing", "stale"]
)
def test_inventory_controls_restart_once(tmp_path, event):
    """Use a simulated supervisor without any station or bus access."""
    import subprocess
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    script = Path(panel.__file__).with_suffix(".bash").read_text()
    functions = script[
        script.index("sync_controller()") : script.index("repair_base()")
    ]
    body = (
        functions
        + """
set -eu
d=$PWD
flag=$d/flag
base_inventory=base
panel_inventory=panel
echo bt_answering_machine >controller
event=$1
inventory() {
    case $event in
        missing) return 1 ;;
        unrelated) echo unknown ;;
        ready) echo base ;;
        *) echo panel ;;
    esac
}
am() { if [[ -e processed ]]; then echo new; else echo old; fi; }
station_idle() { [[ $event != busy ]]; }
sound_closed() { :; }
sleep() {
    if [[ -e $flag ]]; then
        cat "$flag" >>processed
        rm "$flag"
        if [[ $event == switch ]]; then event=ready; fi
    fi
}
for n in 1 2; do
    if sync_controller base; then echo confirmed; else echo pending; fi
done
"""
    )
    result = subprocess.run(
        ["bash", "-c", body, "test", event],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=3,
        check=True,
    )
    assert (
        result.stdout.splitlines()
        == (["confirmed"] if event in ("ready", "switch") else ["pending"]) * 2
    )
    if event in ("switch", "stale"):
        assert (tmp_path / "processed").read_text() == "bt_answering_machine\n"
    else:
        assert not (tmp_path / "processed").exists()


def test_restarts_wait_while_the_agent_holds_a_session(tmp_path):
    import fcntl
    import subprocess
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    script = Path(panel.__file__).with_suffix(".bash").read_text()
    start = script.index("locked() {")
    body = (
        script[start : script.index("\n}\n", start) + 3]
        + """
agent=$PWD
locked echo restarted
echo "status $?"
"""
    )

    def run():
        return subprocess.run(
            ["bash", "-c", body],
            cwd=tmp_path,
            text=True,
            capture_output=True,
            timeout=3,
            check=True,
        ).stdout.splitlines()

    with (tmp_path / "restart.lock").open("a") as session:
        fcntl.flock(session, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert run() == ["status 75"]
    assert run() == ["restarted", "status 0"]
    with (tmp_path / "restart.lock").open("a") as session:
        fcntl.flock(session, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_restore_waits_for_inventory_before_releasing_display(tmp_path):
    import subprocess
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    script = Path(panel.__file__).with_suffix(".bash").read_text()
    body = (
        script[script.index("restore() {") : script.index("\noriginal\n")]
        + """
set -eu
d=$PWD
flag=$d/flag
marker=$d/active
shortcut=1
reload=1
dest=(app modules favourites)
src=(app modules favourites)
touch app modules favourites
default_mapping=default
base_inventory=base
modules=checksum
sha() { :; }
flock() { :; }
station_idle() { :; }
umount() { echo "remove ${!#}"; rm "${!#}"; }
locked() { "$@"; }
sync_controller() { echo "check $1"; [[ -f ready ]]; }
sleep() { touch ready; }
original() { :; }
restart_display() { echo "display $1"; }
cleanup() { :; }
reason=closed
trap restore EXIT
"""
    )
    result = subprocess.run(
        ["bash", "-c", body],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=3,
        check=True,
    )
    assert result.stdout.splitlines() == [
        "remove modules",
        "check base",
        "check base",
        "remove favourites",
        "remove app",
        "display default",
        "RESTORED closed",
    ]


def test_two_favourites_are_ordered_and_reserved():
    from custom_components.bticino_c3x2.display_overlay import virtual_panel

    source = files(extra=True)
    view = source.with_smart_home((36, 34))
    favs = json.loads(view.favourites)
    assert [row["pvtId"] for row in favs[:2]] == ["236", "234"]
    assert favs[2:] == json.loads(source.favourites)
    rows = json.loads(view.modules)["modules"][-2:]
    assert [m["name"] for m in rows] == ["Smart Home", "Alarm"]
    assert all(virtual_panel(m) for m in rows)
    assert rows[0]["id"] != rows[1]["id"]
    for slots in ((36, 36), (36, 42), (42,), (0,), (True,), (96,), ()):
        with pytest.raises(ValueError):
            source.with_smart_home(slots)


def test_display_lease_survives_repeated_restart(tmp_path, monkeypatch):
    import os
    import select
    import subprocess
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    root = tmp_path / "session"
    root.mkdir(mode=0o700)
    (root / "active").touch()
    monkeypatch.setattr(panel, "ROOT", str(root))
    owner = panel._lease_key("example", False, (1,))
    script = Path(panel.__file__).with_suffix(".bash").read_text()
    loop = script[script.index("display_ok()") :]
    body = (
        "set -eu\nowner=$1\nshortcut=0\ndest=()\npatch_mapping=x\n"
        "gui() { echo checked >> checks; }\n" + loop + '\necho "done ${reason:-}"\n'
    )
    with subprocess.Popen(
        ["bash", "-c", body, "test", owner],
        cwd=root,
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as supervisor:
        try:
            supervisor.stdin.write("restart\n")
            supervisor.stdin.flush()
            import time

            deadline = time.monotonic() + 2
            while not (root / "renew").is_fifo():
                assert time.monotonic() < deadline
                time.sleep(0.01)
            fd = os.open(root / "renew", os.O_RDWR | os.O_NONBLOCK)
            try:
                foreign = panel._lease_key("another", False, (1,))
                os.write(fd, f"claim {foreign} {'f' * 32}\n".encode())
            finally:
                os.close(fd)
            for message in ("restart\n", "", "stop\n"):
                import shlex

                with subprocess.Popen(
                    shlex.split(panel._resume_command(owner)),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    text=True,
                ) as client:
                    assert select.select([client.stdout], [], [], 2)[0]
                    assert client.stdout.readline() == "ACTIVE\n"
                    client.communicate("keep\n" + message, timeout=2)
                    assert client.returncode == 0
            assert supervisor.wait(timeout=2) == 0
            assert supervisor.stdout.read() == "done \n"
            assert (root / "checks").read_text().splitlines() == ["checked"] * 6
        finally:
            if supervisor.poll() is None:
                supervisor.kill()


def test_display_grace_expires_without_a_new_owner(tmp_path):
    import subprocess
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    script = Path(panel.__file__).with_suffix(".bash").read_text()
    loop = script[script.index("display_ok()") :]
    result = subprocess.run(
        ["bash", "-c", "set -eu\nowner=a\n" + loop.replace("SECONDS+180", "SECONDS+1")],
        cwd=tmp_path,
        input="",
        text=True,
        timeout=3,
        check=True,
    )
    assert result.returncode == 0
    assert (tmp_path / "renew").is_fifo()


@pytest.mark.parametrize("shortcut,slots", [(True, (1,)), (False, (2,))])
def test_changed_shortcut_releases_waiting_layout(tmp_path, shortcut, slots):
    import os
    import subprocess
    import time
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    script = Path(panel.__file__).with_suffix(".bash").read_text()
    loop = script[script.index("display_ok()") :]
    old = panel._lease_key("same", False, (1,))
    new = panel._lease_key("same", shortcut, slots)
    body = "set -eu\nowner=$1\n" + loop + '\ntest -z "$reason"\n'
    with subprocess.Popen(
        ["bash", "-c", body, "test", old], cwd=tmp_path, stdin=subprocess.DEVNULL
    ) as proc:
        try:
            end = time.monotonic() + 2
            while not (tmp_path / "renew").is_fifo():
                assert time.monotonic() < end
                time.sleep(0.01)
            fd = os.open(tmp_path / "renew", os.O_RDWR | os.O_NONBLOCK)
            try:
                os.write(fd, f"claim {new} {'f' * 32}\n".encode())
                assert proc.wait(timeout=2) == 0
                assert not (tmp_path / "attached").exists()
            finally:
                os.close(fd)
        finally:
            if proc.poll() is None:
                proc.kill()


def test_only_a_locked_window_extends_display_grace(tmp_path):
    import fcntl
    import socket
    import subprocess
    from pathlib import Path

    from custom_components.bticino_c3x2 import panel_favourite as panel

    script = Path(panel.__file__).with_suffix(".bash").read_text()
    loop = script[script.index("display_ok()") :]
    loop = loop.replace("SECONDS+180", "SECONDS+1").replace("SECONDS+20", "SECONDS+1")
    body = "set -eu\nowner=a\npatch_mapping=x\ngui() { echo ok >&2; }\n" + loop
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as window:
        window.bind(str(tmp_path / "window.sock"))
        with (tmp_path / "active").open("w") as marker:
            fcntl.flock(marker, fcntl.LOCK_EX)
            with subprocess.Popen(
                ["bash", "-c", body],
                cwd=tmp_path,
                stdin=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as supervisor:
                try:
                    import select

                    supervisor.stdin.write(b"restart\n")
                    supervisor.stdin.flush()
                    assert select.select([supervisor.stderr], [], [], 3)[0]
                    assert supervisor.stderr.readline() == b"ok\n"
                    assert supervisor.poll() is None
                    fcntl.flock(marker, fcntl.LOCK_UN)
                    assert supervisor.wait(timeout=3) == 0
                finally:
                    if supervisor.poll() is None:
                        supervisor.kill()
