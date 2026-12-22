"""A fake station root for the RAM installer: no device, no mount, no firewall.

The installer script runs unchanged with ``C3X2_ROOT`` pointing here. Stand-ins
in ``test-bin`` record what it asks for; ``firmware`` plays the part of the
firmware that takes the restart flag and starts the named services again.
"""

import hashlib
import json
import os
import signal
import subprocess
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "native_agent/scripts"
AM = "home/bticino/bin/bt_answering_machine"
AV = "home/bticino/bin/bt_av_media"
WIFI = "etc/init.d/wifi.sh"
CONNMAN = "etc/init.d/connman"
SOUND = "etc/s2c_ecnr_16kHz_lec_send.conf"
IDENTITY = "00:11:22:33:44:55"
# Patch tables both ram-install.bash and device_installer.parse_patches refuse.
REFUSED_TABLES = (
    "x /etc/ssh/sshd_config {sha} file wrapper-am - next-start on",
    "x /home/bticino/cfg/extra/root-access/sshd_config {sha} file wrapper-am - next-start on",
    "x /etc/network/if-pre-up.d/iptables {sha} file wrapper-am - next-start on",
    "x /usr/sbin/dropbear {sha} file wrapper-am - next-start on",
    "x /etc/network/interfaces {sha} file wrapper-am - next-start on",
    "x /etc/../etc/passwd {sha} file wrapper-am - next-start on",
    "x etc/passwd {sha} file wrapper-am - next-start on",
    "x /etc/passwd short file wrapper-am - next-start on",
    "x /etc/passwd {sha} awk patch-wifi.awk - next-start on",
    "x /etc/passwd {sha} values patch-door-sound.awk {sha} next-start on",
    "x /etc/passwd {sha} file wrapper-am {sha} next-start on",
    "x /etc/passwd {sha} file wrapper-am - bt_daemon;reboot on",
    "x /etc/passwd {sha} file wrapper-am - next-start maybe",
    "x /etc/passwd {sha} file ../wrapper-am - next-start on",
    "x /etc/passwd {sha} file wrapper-am - next-start on extra",
    "x /etc/passwd {sha} file wrapper-am - next-start",
    "x /etc/a {sha} file wrapper-am - next-start on\nx /etc/b {sha} file wrapper-am - next-start off",
)
# The answering machine's call state on the bus; a missing file keeps it silent.
IDLE = "0"
BUSY = "4"

STUBS = {
    "id": '[ "${1-}" = -u ] && { echo 0; exit 0; }\nexec /usr/bin/id "$@"\n',
    "stat": """
if [ "$1" = -f ]; then cat "$C3X2_ROOT/fstype"; exit 0; fi
if [ "$1" = -c ] && [ "$2" = %u:%a ]; then
    shift 2; [ "$1" != -- ] || shift
    mode=$(/usr/bin/stat -c %a "$1") || exit 1
    echo "0:$mode"; exit 0
fi
exec /usr/bin/stat "$@"
""",
    "mount": """
echo "mount $*" >> "$C3X2_ROOT/log"
[ "$1" = --bind ] || exit 1
if [ -e "$C3X2_ROOT/fail-mount" ] && grep -qx "${3##*/}" "$C3X2_ROOT/fail-mount"; then exit 1; fi
# The path shows the replacement; the covered file stays what it is, aside.
mv "$3" "$C3X2_ROOT/covered/${3##*/}"
cp -p "$2" "$3"
echo "tmpfs $3 tmpfs rw 0 0" >> "$C3X2_ROOT/proc/mounts"
""",
    "umount": """
echo "umount $*" >> "$C3X2_ROOT/log"
[ "$1" = -l ] || exit 1
grep -q " $2 " "$C3X2_ROOT/proc/mounts" || exit 1
grep -v " $2 " "$C3X2_ROOT/proc/mounts" > "$C3X2_ROOT/proc/mounts.new"
mv "$C3X2_ROOT/proc/mounts.new" "$C3X2_ROOT/proc/mounts"
mv -f "$C3X2_ROOT/covered/${2##*/}" "$2"
""",
    "iptables": """
action=$1; shift
case "$action" in
-C) grep -Fxq -- "$*" "$C3X2_ROOT/rules" ;;
-I) chain=$1; shift 2; echo "$chain $*" >> "$C3X2_ROOT/rules"; echo "iptables -I $chain $*" >> "$C3X2_ROOT/log" ;;
-D) grep -Fxq -- "$*" "$C3X2_ROOT/rules" || exit 1
    grep -Fxv -- "$*" "$C3X2_ROOT/rules" > "$C3X2_ROOT/rules.new"
    mv "$C3X2_ROOT/rules.new" "$C3X2_ROOT/rules"; echo "iptables -D $*" >> "$C3X2_ROOT/log" ;;
*) exit 2 ;;
esac
""",
    "pidof": """
found=''
for name in "$@"; do
    [ -s "$C3X2_ROOT/pids/$name" ] && found="$found $(cat "$C3X2_ROOT/pids/$name")"
done
[ -n "$found" ] || exit 1
echo $found
""",
    "iw": 'echo "iw $*" >> "$C3X2_ROOT/log"\n',
    "mosquitto_rr": """
case "$*" in
*'*#8**35##'*)
    [ -s "$C3X2_ROOT/call-state" ] || exit 27
    printf '{"method":"mqttlcm.onRawFrame","params":{"rawFrame":"*#8**35*%s*0*0##"}}\\n' \\
        "$(cat "$C3X2_ROOT/call-state")" ;;
*)
    echo "mosquitto_rr $*" >> "$C3X2_ROOT/log"
    [ ! -e "$C3X2_ROOT/gui-stuck" ] || exit 1
    echo '{"result":{"replyFrame":"*#*1##"}}' ;;
esac
""",
    "reboot": 'echo reboot >> "$C3X2_ROOT/log"\n',
    "sleep": """
if [ "$1" = 190 ]; then
    echo watchdog >> "$C3X2_ROOT/log"
    for _ in $(seq 1 600); do
        [ -d "$C3X2_ROOT" ] || exit 1
        [ ! -e "$C3X2_ROOT/fire-watchdog" ] || exit 0
        /bin/sleep 0.05
    done
    exit 1
fi
"$C3X2_ROOT/firmware"
exec /bin/sleep 0.01
""",
    "firmware": """
flag=$C3X2_ROOT/var/tmp/flags/RESTART_SIGNAL_FLAG
dir=$C3X2_ROOT/var/volatile/c3x2-agent
[ -e "$flag" ] || exit 0
[ ! -e "$C3X2_ROOT/firmware-stuck" ] || exit 0
names=$(cat "$flag")
rm -f "$flag"
echo "restart $names" >> "$C3X2_ROOT/log"
for name in $(echo "$names" | tr , ' '); do
    for old in $(cat "$C3X2_ROOT/pids/$name" 2>/dev/null); do
        kill "$old" 2>/dev/null
        rm -rf "$C3X2_ROOT/proc/$old"
    done
    # A firmware service is not our child: it holds none of our files.
    /bin/sleep 600 > /dev/null 2>&1 8>&- 9>&- &
    pid=$!
    mkdir -p "$C3X2_ROOT/proc/$pid"
    target=$C3X2_ROOT/home/bticino/bin/$name
    if grep -q " $target " "$C3X2_ROOT/proc/mounts" && [ ! -e "$C3X2_ROOT/keeps-first-program" ]; then
        ln -s "$dir/stock/$name" "$C3X2_ROOT/proc/$pid/exe"
    else
        ln -s "$target" "$C3X2_ROOT/proc/$pid/exe"
    fi
    echo "$pid" > "$C3X2_ROOT/pids/$name"
done
am=$(cat "$C3X2_ROOT/pids/bt_answering_machine")
av=$(cat "$C3X2_ROOT/pids/bt_av_media")
if [ "$(readlink "$C3X2_ROOT/proc/$am/exe")" = "$dir/stock/bt_answering_machine" ] &&
   [ ! -e "$C3X2_ROOT/adapter-fails" ]; then
    # The adapter reads free-channel once, when the answering machine starts.
    channel=off
    if [ -f "$dir/free-channel" ]; then
        channel=free
        [ ! -e "$C3X2_ROOT/anchor-differs" ] || channel=anchor_mismatch
    fi
    echo "free-channel $channel" >> "$C3X2_ROOT/log"
    ( umask 077
      printf '{"version":1,"pid":%s,"av_pid":%s,"firmware":"1.2.1","backend":"original_am","instance":"%032d","home_call":true,"free_channel":"%s"}' \\
          "$am" "$av" 7 "$channel" > "$dir/local-am-ready" )
fi
""",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def table(root, *, am=True, wlan=True, am_default="live_view", wlan_default="off"):
    """A patch table like the shipped one, with the checksums of this fake root."""

    def sha(path):
        return digest((root / path).read_bytes())

    def generated(program, path):
        return digest(
            subprocess.run(
                ["awk", "-f", str(SCRIPTS / program), str(root / path)],
                check=True,
                capture_output=True,
            ).stdout
        )

    lines = ["# test table"]
    restart = "bt_answering_machine,bt_av_media"
    if wlan:
        lines += [
            (
                f"wlan-keepalive /{WIFI} {sha(WIFI)} awk patch-wifi.awk "
                f"{generated('patch-wifi.awk', WIFI)} next-start {wlan_default}"
            ),
            (
                f"wlan-keepalive /{CONNMAN} {sha(CONNMAN)} awk patch-connman.awk "
                f"{generated('patch-connman.awk', CONNMAN)} next-start {wlan_default}"
            ),
        ]
    lines.append(
        f"door-sound /{SOUND} {sha(SOUND)} values patch-door-sound.awk - next-start live_view"
    )
    if am:
        lines += [
            f"original-am /{AM} {sha(AM)} wrapper wrapper-am - {restart} {am_default}",
            f"original-am /{AV} {sha(AV)} wrapper wrapper-av - {restart} {am_default}",
        ]
    return ("\n".join(lines) + "\n").encode()


def release(version, program, patches, extra=None):
    """Version, files and manifest as ``device_installer.bundle`` returns them."""
    files = {
        "c3x2-agent": program,
        "c3x2-am-link": b"#!/bin/sh\nexit 0\n",
        "version": f"{version}\n".encode(),
        "patches.conf": patches,
        **{
            name: (SCRIPTS / name).read_bytes()
            for name in (
                "ram-install.bash",
                "station-idle.sh",
                "wrapper-am",
                "wrapper-av",
                "patch-wifi.awk",
                "patch-connman.awk",
                "patch-door-sound.awk",
            )
        },
        **(extra or {}),
    }
    manifest = "".join(f"{digest(data)}  {name}\n" for name, data in files.items())
    return version, files, manifest.encode()


class Station:
    def __init__(self, tmp_path):
        self.children = {}
        self.root = root = tmp_path.resolve() / "station"
        for name in (
            "var/volatile",
            "var/tmp/flags",
            "proc/sys/kernel/random",
            "proc/net",
            "home/bticino/bin",
            "etc/init.d",
            "sys/class/net/wlan0",
            "test-bin",
            "pids",
            "covered",
        ):
            (root / name).mkdir(parents=True)
        self.dir = root / "var/volatile/c3x2-agent"
        self.flag = root / "var/tmp/flags/RESTART_SIGNAL_FLAG"
        self.log = root / "log"
        self.log.write_text("")
        (root / "rules").write_text("")
        (root / "fstype").write_text("tmpfs\n")
        (root / "proc/mounts").write_text("/dev/mock / ext4 ro 0 0\n")
        (root / "proc/net/tcp").write_text("")
        (root / "proc/sys/kernel/random/uuid").write_text("u-u-i-d\n")
        (root / "sys/class/net/wlan0/address").write_text(IDENTITY + "\n")
        (root / "sys/model.xml").write_text(
            "<a>\n  <ver_webserver>1.2.1</ver_webserver>\n</a>\n"
        )
        (root / AM).write_bytes(b"original answering machine\n")
        (root / AV).write_bytes(b"original av media\n")
        # As many lines as the awk programs address.
        (root / WIFI).write_text("".join(f"wifi line {n}\n" for n in range(1, 73)))
        (root / CONNMAN).write_text(
            "".join(f"connman line {n}\n" for n in range(1, 97))
        )
        # The kinds of lines the entrance sound's profile has, with own values.
        (root / SOUND).write_text(
            "map map set pre_gain 2.00\nmap map set post_gain 4.00\n\n"
            "map agc set enable 0\nmap geq set enable 0\n"
            + "".join(f"map geq set gain {n} -2.00\n" for n in range(21))
            + "".join(f"map nr set att {n} 9.00\n" for n in range(21))
            + "map agc set ref -15.00\n"
        )
        for path in (AM, AV, WIFI, CONNMAN):
            (root / path).chmod(0o755)
        for name, text in STUBS.items():
            stub = root / ("firmware" if name == "firmware" else f"test-bin/{name}")
            stub.write_text("#!/bin/bash\n" + text.lstrip("\n"))
            stub.chmod(0o755)
        self.env = {
            **os.environ,
            "C3X2_ROOT": str(root),
            "PATH": f"{root}/test-bin:{os.environ['PATH']}",
        }
        self.flash = self.firmware_files()
        self.boot()

    def boot(self):
        """A started station: original services, empty RAM, a new boot id."""
        self.stop()
        subprocess.run(["rm", "-rf", str(self.dir)], check=True)
        for line in (self.root / "proc/mounts").read_text().splitlines()[1:]:
            target = Path(line.split()[1])
            (self.root / "covered" / target.name).replace(target)
        (self.root / "proc/mounts").write_text("/dev/mock / ext4 ro 0 0\n")
        (self.root / "rules").write_text("")
        self.flag.unlink(missing_ok=True)
        (self.root / "call-state").write_text(IDLE)
        for name in ("tas", "scs"):
            sound = self.root / f"proc/asound/{name}/pcm0p/sub0"
            sound.mkdir(parents=True, exist_ok=True)
            (sound / "status").write_text("closed\n")
        (self.root / "proc/sys/kernel/random/boot_id").write_text(
            f"{os.urandom(16).hex()}\n"
        )
        (self.root / "pids/bt_daemon").write_text("4242\n")
        for name in ("bt_answering_machine", "bt_av_media"):
            process = subprocess.Popen(
                ["/bin/sleep", "600"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.children[process.pid] = process
            proc = self.root / f"proc/{process.pid}"
            proc.mkdir()
            (proc / "exe").symlink_to(self.root / f"home/bticino/bin/{name}")
            (self.root / f"pids/{name}").write_text(f"{process.pid}\n")

    def stop(self):
        """End the agent and the stand-in services of this fake station."""
        pids = []
        for name in ("bt_answering_machine", "bt_av_media"):
            path = self.root / f"pids/{name}"
            if path.exists():
                pids += path.read_text().split()
                path.unlink()
        agent = self.dir / "agent.pid"
        if agent.exists():
            pids += agent.read_text().split()
        pids = set(pids).union(map(str, self.children))
        for pid in pids:
            try:
                os.kill(int(pid), signal.SIGKILL)
            except (OSError, ValueError):
                pass
            try:
                if child := self.children.pop(int(pid), None):
                    child.wait()
                else:
                    os.waitpid(int(pid), 0)
            except (OSError, ValueError):
                pass
            subprocess.run(["rm", "-rf", str(self.root / f"proc/{pid}")], check=False)

    def close(self):
        self.stop()
        (self.root / "fire-watchdog").write_text("")
        subprocess.run(["pkill", "-f", str(self.root)], check=False)

    def run(self, *args, script=None, check=False):
        return subprocess.run(
            [
                "/bin/bash",
                str(script or self.dir / "ram-install.bash"),
                *map(str, args),
            ],
            env=self.env,
            capture_output=True,
            text=True,
            check=check,
            timeout=120,
        )

    def place(self, bundle, settings):
        """The release as Home Assistant uploads it, then ``install``."""
        _version, files, manifest = bundle
        self.dir.mkdir(mode=0o700, exist_ok=True)
        self.dir.chmod(0o700)
        incoming = self.dir / "incoming"
        subprocess.run(["rm", "-rf", str(incoming)], check=True)
        incoming.mkdir()
        for name, data in {**files, "manifest": manifest}.items():
            (incoming / name).write_bytes(data)
        (incoming / "c3x2-agent").chmod(0o700)
        result = self.run("install", script=incoming / "ram-install.bash")
        if result.returncode == 0:
            (self.dir / "config.json.new").write_text(json.dumps(settings))
            (self.dir / "config.json.new").chmod(0o600)
        return result

    def settings(self, port, broker_port, token="t" * 40):
        """Agent settings that keep this machine's agent off the real paths."""
        return {
            "tls_psk": "a" * 64,
            "token": token,
            "maintenance_token": "m" * 40,
            "listen_host": "127.0.0.1",
            "listen_port": str(port),
            "broker_port": str(broker_port),
            "identity_file": str(self.root / "sys/class/net/wlan0/address"),
            "model_file": str(self.root / "sys/model.xml"),
            "local_am": True,
        }

    def lines(self, prefix=""):
        return [
            line
            for line in self.log.read_text().splitlines()
            if line.startswith(prefix)
        ]

    def mounts(self):
        return sorted(
            line.split()[1].removeprefix(str(self.root))
            for line in (self.root / "proc/mounts").read_text().splitlines()[1:]
        )

    def rules(self):
        return (self.root / "rules").read_text().splitlines()

    def running(self, name):
        pid = (self.root / f"pids/{name}").read_text().strip()
        return os.readlink(self.root / f"proc/{pid}/exe").removeprefix(str(self.root))

    def firmware_files(self):
        """Checksums of everything that stands for the station's flash."""
        # A covered file is still there underneath: that one counts.
        return {
            path.relative_to(self.root).as_posix(): digest(
                (
                    hidden
                    if (hidden := self.root / "covered" / path.name).exists()
                    else path
                ).read_bytes()
            )
            for top in ("home", "etc", "sys")
            for path in (self.root / top).rglob("*")
            if path.is_file()
        }

    def only_ram_written(self):
        """Nothing but our RAM directory and, in passing, the restart flag."""
        return (
            self.firmware_files() == self.flash
            and {p.name for p in (self.root / "var/volatile").iterdir()}
            <= {"c3x2-agent"}
            and [p.name for p in (self.root / "var/tmp").iterdir()] == ["flags"]
            and not list((self.root / "var/tmp/flags").iterdir())
        )

    def wait(self, condition, seconds=20):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.05)
        return False
