"""The station agent against a broker double: API token, bus frames, events, reconnect."""

import contextlib
import fcntl
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path

import agent_tls
import pytest

AGENT = Path(__file__).resolve().parents[1] / "native_agent"
TOKEN = "t" * 40
MAINTENANCE = "m" * 40
IDENTITY = "00:11:22:33:44:55"
ACK = {
    "method": "mqttlcm.rawFrame",
    "sender": "mqttlcm",
    "result": {"replyFrame": "*#*1##"},
}


BASE_HOSTS = "127.0.0.1\tlocalhost.localdomain\tlocalhost\n127.0.0.1\texample-host\n"
CHECKED = "127.0.0.1\tipv4.icanhazip.com\n"


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Broker:
    """Just enough MQTT 3.1.1 to stand in for the station's loopback broker."""

    def __init__(self, port=None):
        self.port = port or free_port()
        self.log = []  # ("sub" | "unsub" | "pub", topic, payload)
        self.reply = ACK  # answer to raw frames; None keeps silent
        self.call_state = (
            0  # the answering machine's answer to *#8**35##; None keeps silent
        )
        # Station services: method -> answer to a request, None keeps silent.
        self.services = {}
        self.lock = threading.Lock()
        self.clients = {}  # socket -> subscribed topics
        self.server = socket.create_server(("127.0.0.1", self.port))
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        # Wake the accepting thread, otherwise the port stays taken.
        with contextlib.suppress(OSError):
            self.server.shutdown(socket.SHUT_RDWR)
        self.server.close()
        with self.lock:
            for client in list(self.clients):
                client.close()
            self.clients.clear()

    def _accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            with self.lock:
                self.clients[client] = set()
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    @staticmethod
    def _packet(kind, body=b""):
        head, rest = bytes([kind]), len(body)
        while True:
            digit, rest = rest % 128, rest // 128
            head += bytes([digit | (0x80 if rest else 0)])
            if not rest:
                return head + body

    def publish(self, topic, obj, *, retained=False):
        payload = obj if isinstance(obj, bytes) else json.dumps(obj, indent=1).encode()
        name = topic.encode()
        packet = self._packet(
            0x31 if retained else 0x30, len(name).to_bytes(2, "big") + name + payload
        )
        with self.lock:
            for client, topics in self.clients.items():
                if topic in topics:
                    client.sendall(packet)

    def _serve(self, client):
        data = b""
        try:
            while True:
                chunk = client.recv(4096)
                if not chunk:
                    return
                data += chunk
                while len(data) >= 2:
                    at, size, shift = 1, 0, 0
                    while True:
                        if at >= len(data):
                            size = None
                            break
                        size |= (data[at] & 0x7F) << shift
                        shift += 7
                        at += 1
                        if not data[at - 1] & 0x80:
                            break
                    if size is None or len(data) < at + size:
                        break
                    kind, body, data = (
                        data[0] >> 4,
                        data[at : at + size],
                        data[at + size :],
                    )
                    self._handle(client, kind, body)
        except OSError:
            return
        finally:
            with self.lock:
                self.clients.pop(client, None)
            client.close()

    def _handle(self, client, kind, body):
        if kind == 1:
            client.sendall(self._packet(0x20, b"\x00\x00"))
        elif kind in (8, 10):
            size = int.from_bytes(body[2:4], "big")
            topic = body[4 : 4 + size].decode()
            with self.lock:
                topics = self.clients.get(client)
                if topics is None:
                    return  # The test disconnected the broker during this packet.
                (topics.add if kind == 8 else topics.discard)(topic)
            self.log.append(("sub" if kind == 8 else "unsub", topic, None))
            client.sendall(
                self._packet(
                    0x90 if kind == 8 else 0xB0,
                    body[:2] + (b"\x00" if kind == 8 else b""),
                )
            )
        elif kind == 3:
            size = int.from_bytes(body[:2], "big")
            topic, payload = body[2 : 2 + size].decode(), body[2 + size :]
            self.log.append(("pub", topic, payload))
            self.publish(topic, payload)  # subscribers see it, the sender included
            if topic == "mqttlcm.rawFrame" and self.reply is not None:
                request = json.loads(payload)
                if (
                    request.get("rawFrame") == "*#8**35##"
                    and self.call_state is not None
                ):
                    # Reported to the requester and the monitor before the ACK.
                    self.publish(
                        "mqttlcm",
                        {
                            "sender": "mqttlcm",
                            "method": "mqttlcm.onRawFrame",
                            "params": {"rawFrame": f"*#8**35*{self.call_state}*0*0##"},
                        },
                    )
                self.publish(f"mqttlcm.rawFrame.{request['id']}", self.reply)
            elif topic in self.services:
                request = json.loads(payload)
                answer = self.services[topic](request)
                if answer is not None:
                    self.publish(f"{topic}.{request['id']}", answer)
        elif kind == 12:
            client.sendall(self._packet(0xD0))

    def frames(self, queries=False):
        """The frames sent to the bus; the call-state query only if asked."""
        sent = [
            json.loads(p)["rawFrame"]
            for k, t, p in self.log
            if k == "pub" and t == "mqttlcm.rawFrame"
        ]
        return [f for f in sent if queries or f != "*#8**35##"]


def make(*arguments):
    """Build in the shared build directory, one test process at a time.

    Parallel test processes would otherwise write the same files at once, and
    one of them could read an agent that another is still writing.
    """
    lock = AGENT / "build/.make-lock"
    lock.parent.mkdir(exist_ok=True)
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        subprocess.run(
            ["make", "-s", "-C", str(AGENT), *arguments], check=True, timeout=120
        )


def host_binary():
    if not shutil.which("cc"):
        pytest.skip("no C compiler")
    make("host", "BUILD=build")
    return AGENT / "build/host/c3x2-agent"


def test_call_owner_and_dispatch_in_c(tmp_path):
    """The C cases of the call owner, the dispatcher and the call recipient."""
    if not shutil.which("cc"):
        pytest.skip("no C compiler")
    subprocess.run(
        ["make", "-s", "-C", str(AGENT), "call-test-host", f"BUILD={tmp_path}"],
        check=True,
        timeout=120,
    )
    subprocess.run([tmp_path / "host/c3x2-call-dispatch-test"], check=True, timeout=60)


def test_code_replacement_in_c(tmp_path):
    """The AM adapter's one code change: only the exact original is replaced."""
    if not shutil.which("cc"):
        pytest.skip("no C compiler")
    if not os.environ.get("GST_SDK_CFLAGS") and (
        subprocess.run(["pkg-config", "--exists", "glib-2.0"], check=False).returncode
    ):
        pytest.skip("set GST_SDK_CFLAGS or install the GLib headers")
    subprocess.run(
        ["make", "-s", "-C", str(AGENT), "code-patch-test-host", f"BUILD={tmp_path}"],
        check=True,
        timeout=120,
    )
    result = subprocess.run(
        [tmp_path / "host/c3x2-code-patch-test"],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "exact anchor, mismatch and refusal PASS" in result.stdout


SCRIPTS = {
    "panel": 'parts+=panel,\npanel_write() { [[ "$1" != 13 ]] && echo "$1" > "$OUT/level"; }\n',
    "status": '[[ -z "${FAIL-}" ]] || exit 21\n'
    'printf \'{"parts":"%s%s","path":"%s"}\\n\' "$parts" "${1-}" "$PATH"\n',
    "recordings": 'case "$1" in\n'
    "list) printf '7 avi 13 5 %064d\\n' 0 ;;\n"
    'read) printf "clip %s %s %s" "$2" "$3" "${4:0:4}"; head -c 200000 /dev/zero ;;\n'
    "esac\n",
}


class Agent:
    def sound_files(self, sound="closed"):
        """The playback states the agent reads for its idle check."""
        root = self.tmp / "root"
        for name in ("tas", "scs"):
            (root / f"proc/asound/{name}/pcm0p/sub0").mkdir(parents=True, exist_ok=True)
            (root / f"proc/asound/{name}/pcm0p/sub0/status").write_text(sound + "\n")

    def __init__(self, command, tmp_path, broker_port, start=True):
        self.port = free_port()
        self.tmp = tmp_path
        (tmp_path / "address").write_text(IDENTITY + "\n")
        (tmp_path / "model.xml").write_text(
            "<a>\n  <ver_webserver>1.2.1</ver_webserver>\n</a>\n"
        )
        self.scripts = tmp_path / "scripts"
        self.scripts.mkdir()
        for name, text in SCRIPTS.items():
            (self.scripts / f"{name}.bash").write_text(
                text.replace("$OUT", str(tmp_path))
            )
        self.base = tmp_path / "base"
        self.base.mkdir()
        self.netcheck_port = free_port()
        self.settings = {
            "tls_psk": agent_tls.KEY,
            "token": TOKEN,
            "maintenance_token": MAINTENANCE,
            "listen_host": "127.0.0.1",
            "listen_port": str(self.port),
            "broker_port": str(broker_port),
            "identity_file": str(tmp_path / "address"),
            "model_file": str(tmp_path / "model.xml"),
            "script_dir": str(self.scripts),
            "shell": "/bin/bash",
            "base_dir": str(self.base),
            "state_root": str(tmp_path / "root"),
            "netcheck_port": str(self.netcheck_port),
        }
        self.hosts = tmp_path / "root/var/tmp/hosts"
        self.hosts.parent.mkdir(parents=True, exist_ok=True)
        self.hosts.write_text(BASE_HOSTS)
        self.hosts.chmod(0o664)
        self.sound_files()
        self.config = self.base / "config.json"
        self.config.write_text(json.dumps(self.settings))
        self.process = None
        if start:
            self.process = subprocess.Popen([*command, "--config", str(self.config)])
            self.wait(lambda: self.request("GET", "/api/v1/health")[0] == 200)

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(10)

    @staticmethod
    def wait(condition, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                if condition():
                    return
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(0.05)
        raise AssertionError("condition not reached")

    def raw(self, method, path, body=None, token=TOKEN, maintenance=False):
        connection = agent_tls.connection("127.0.0.1", self.port, timeout=15)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if maintenance:
            headers["X-Maintenance-Token"] = (
                MAINTENANCE if maintenance is True else maintenance
            )
        if isinstance(body, (dict, list)):
            body = json.dumps(body)
        try:
            connection.request(method, path, body=body, headers=headers)
            reply = connection.getresponse()
            return reply.status, reply.read()
        finally:
            connection.close()

    def request(self, *args, **kwargs):
        status, data = self.raw(*args, **kwargs)
        return status, json.loads(data)

    def broker_up(self):
        return self.request("GET", "/api/v1/health")[1]["broker"]


@pytest.fixture
def agent_command():
    return [str(host_binary())]


@pytest.fixture
def station(agent_command, tmp_path):
    command = agent_command
    broker = Broker()
    agent = Agent(command, tmp_path, broker.port)
    try:
        agent.wait(agent.broker_up)
        agent.wait(lambda: ("sub", "MONITOR", None) in broker.log)
        yield agent, broker
    finally:
        agent.stop()
        broker.close()


def test_state_needs_the_token(station):
    agent, broker = station
    version = (AGENT / "VERSION").read_text().strip()
    assert agent.request("GET", "/api/v1/health", token=None) == (
        200,
        {"agent": "c3x2", "version": version, "broker": True},
    )
    for token in (None, "wrong", TOKEN[:-1], TOKEN + "x", MAINTENANCE):
        for method, path in (
            ("GET", "/api/v1/state"),
            ("GET", "/api/v1/capabilities"),
            ("GET", "/api/v1/events"),
            ("GET", "/api/v1/recordings"),
            ("POST", "/api/v1/status"),
            ("POST", "/api/v1/panel"),
            ("GET", "/api/v1/dnd"),
            ("POST", "/api/v1/dnd"),
            ("GET", "/api/v1/answering"),
            ("POST", "/api/v1/answering"),
            ("GET", "/api/v1/maintenance/entrance-recipient"),
        ):
            assert agent.request(method, path, token=token, maintenance=True) == (
                401,
                {"error": "unauthorized"},
            )
        status, _ = agent.request(
            "POST", "/api/v1/bus/frames", {"frame": "*8*19*4##"}, token=token
        )
        assert status == 401
    assert not broker.frames()
    status, state = agent.request("GET", "/api/v1/state")
    assert status == 200
    assert state["identity"] == IDENTITY and state["firmware"] == "1.2.1"
    assert state["model"] == "C3X2" and state["broker"] is True
    status, capabilities = agent.request("GET", "/api/v1/capabilities")
    assert status == 200 and capabilities == {
        "api": 1,
        "local_rtc_configured": False,
        "local_rtc_backend": None,
        "features": ["internet_check_v1", "wifi_power_save_v1"],
    }
    assert "original_am_rtc_v1" not in capabilities["features"]
    assert agent.request("GET", "/api/v1/nothing")[0] == 404
    assert agent.request("GET", "/other")[0] == 404


def test_frame_is_sent_once_and_its_reply_returned(station):
    agent, broker = station
    assert agent.request("POST", "/api/v1/bus/frames", {"frame": "*8*19*4##"}) == (
        200,
        {"confirmed": True, "reply": "*#*1##"},
    )
    broker.reply = {**ACK, "result": {"replyFrame": "*#*0##"}}
    assert agent.request("POST", "/api/v1/bus/frames", {"frame": "*8*21*4#2##"}) == (
        200,
        {"confirmed": False, "reply": "*#*0##"},
    )
    assert broker.frames() == ["*8*19*4##", "*8*21*4#2##"]
    # The frames for an actuator and an intercom.
    broker.reply = ACK
    equipment = [
        "*8*20*235##",
        "*8*22*17##",
        "*#8**#101#0#7*1##",
        "*8*1#6#2#11*11##",
        "*8*1#7#2#11*15##",
        "*8*1#14#2#11*4##",
        "*8*3#6#2*411##",
    ]
    for frame in equipment:
        assert agent.request("POST", "/api/v1/bus/frames", {"frame": frame})[0] == 200
    assert broker.frames()[2:] == equipment
    for frame in (
        "*8*1#5#4#11*20##",
        "*8*1#14#2#11*5##",
        "*8*3#1#4*411##",
        "*#8**#101#0#7*0##",
    ):
        assert agent.request("POST", "/api/v1/bus/frames", {"frame": frame}) == (
            403,
            {"error": "maintenance_token_required"},
        )
    # The talk key of the panel, down and up, is a call frame: only
    # maintenance sends it.
    for key in ("*8*84##", "*8*85##"):
        assert agent.request("POST", "/api/v1/bus/frames", {"frame": key}) == (
            403,
            {"error": "maintenance_token_required"},
        )
        assert (
            agent.request(
                "POST", "/api/v1/bus/frames", {"frame": key}, maintenance=True
            )[0]
            == 200
        )
    assert broker.frames()[9:] == ["*8*84##", "*8*85##"]
    # The reply topic is subscribed before the frame leaves.
    order = [(k, t[:16]) for k, t, _ in broker.log if t.startswith("mqttlcm.rawFrame")]
    assert order[:3] == [("sub", "mqttlcm.rawFrame")] * 2 + [
        ("pub", "mqttlcm.rawFrame")
    ]
    # A reply from anybody but the bridge is not a confirmation.
    broker.reply = {**ACK, "sender": "other"}
    assert agent.request("POST", "/api/v1/bus/frames", {"frame": "*8*19*4##"}) == (
        200,
        {"confirmed": False, "reply": ""},
    )


@pytest.mark.parametrize(
    "frame",
    [
        "*7*73#0#0*##",
        "*8*19*##",
        "*8*19*4#x##",
        "*#8**#33*1*2##",
        "*8*83##",
        "*8*86##",
        "*8*840##",
        # Call and view frames: the agent refuses to send them.
        "*8*2#1#4*11##",
        "*8*100#1#4*20##",
        "*8*84##",
        "*8*85##",
        "*8*3#1#4*411##",
        "*8*4#11*20##",
        "*8*3#5#4*411##",
        "*8*2#5#4*11##",
    ],
)
def test_other_frames_need_the_maintenance_token(station, frame):
    agent, broker = station
    assert agent.request("POST", "/api/v1/bus/frames", {"frame": frame})[0] in (
        400,
        403,
    )
    assert agent.request(
        "POST", "/api/v1/bus/frames", {"frame": frame}, maintenance="x" * 40
    )[0] in (400, 403)
    assert not broker.frames()
    if "x" not in frame:
        assert agent.request(
            "POST", "/api/v1/bus/frames", {"frame": frame}, maintenance=True
        ) == (200, {"confirmed": True, "reply": "*#*1##"})
        assert broker.frames() == [frame]


@pytest.mark.parametrize(
    "raw",
    [
        '{"frame": "*8*19*4#"}',
        '{"frame": "8*19*4##"}',
        '{"frame": "*8*19*4##; reboot"}',
        '{"frame": "*8*19*4##", "frame": "*8*21*4##"}',
        '{"frame": 5}',
        '{"frame": "*8*19*4##"',
        "",
        '{"frame": "*' + "1" * 300 + '##"}',
    ],
)
def test_invalid_frames_never_reach_the_bus(station, raw):
    agent, broker = station
    assert agent.request("POST", "/api/v1/bus/frames", raw, maintenance=True) == (
        400,
        {"error": "invalid_frame"},
    )
    assert not broker.frames()


def test_only_one_frame_can_await_a_station_reply(station):
    agent, broker = station
    broker.reply = None
    path = "/api/v1/bus/frames"
    frame = "*8*19*4##"
    connection = agent_tls.connection("127.0.0.1", agent.port, timeout=5)
    try:
        connection.request(
            "POST",
            path,
            json.dumps({"frame": frame}),
            {"Authorization": f"Bearer {TOKEN}"},
        )
        agent.wait(lambda: broker.frames() == [frame])
        connection.close()
        assert agent.request("POST", path, {"frame": frame})[0] == 503
        assert broker.frames() == [frame]
        topic = next(
            t
            for k, t, _ in broker.log
            if k == "sub" and t.startswith("mqttlcm.rawFrame.")
        )
        broker.publish(topic, ACK)
        agent.wait(lambda: ("unsub", topic, None) in broker.log)
        broker.reply = ACK
        assert agent.request("POST", path, {"frame": frame})[0] == 200
        assert broker.frames() == [frame, frame]
    finally:
        connection.close()


def test_reader_leaves_before_suback_discards_unsent_frame(station, monkeypatch):
    agent, broker = station
    pending = []
    handle = broker._handle

    def delay_suback(client, kind, body):
        if kind == 8 and body[4:].startswith(b"mqttlcm.rawFrame."):
            pending.append((client, body))
            return
        handle(client, kind, body)

    monkeypatch.setattr(broker, "_handle", delay_suback)
    connection = agent_tls.connection("127.0.0.1", agent.port, timeout=5)
    try:
        connection.request(
            "POST",
            "/api/v1/bus/frames",
            json.dumps({"frame": "*8*21*4##"}),
            {"Authorization": f"Bearer {TOKEN}"},
        )
        agent.wait(lambda: bool(pending))
    finally:
        connection.close()
    client, body = pending[0]
    topic = body[4:-1].decode()
    agent.wait(lambda: ("unsub", topic, None) in broker.log)
    client.sendall(broker._packet(0x90, body[:2] + bytes([0])))
    monkeypatch.setattr(broker, "_handle", handle)
    assert agent.request("POST", "/api/v1/bus/frames", {"frame": "*8*19*4##"})[0] == 200
    assert broker.frames() == ["*8*19*4##"]


def test_unanswered_frame_times_out(station):
    agent, broker = station
    broker.reply = None
    started = time.monotonic()
    assert agent.request("POST", "/api/v1/bus/frames", {"frame": "*8*19*4##"}) == (
        504,
        {"error": "no_reply"},
    )
    assert 7 < time.monotonic() - started < 11
    assert broker.frames() == ["*8*19*4##"]


def read_events(agent, count, last=None, ready=None):
    connection = agent_tls.connection("127.0.0.1", agent.port, timeout=10)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if last is not None:
        headers["Last-Event-ID"] = str(last)
    connection.request("GET", "/api/v1/events", headers=headers)
    reply = connection.getresponse()
    assert (
        reply.status == 200 and reply.getheader("Content-Type") == "text/event-stream"
    )
    events, current = [], {}
    while len(events) < count:
        line = reply.readline().decode().rstrip("\n")
        if line.startswith(":"):
            continue
        if not line:
            if "id" in current:
                events.append(
                    (int(current["id"]), current["event"], json.loads(current["data"]))
                )
            elif current and ready is not None:
                ready.append((current["event"], json.loads(current["data"])))
            current = {}
            continue
        key, _, value = line.partition(": ")
        current[key] = value
    connection.close()
    return events


def test_events_stream_and_replay(station):
    agent, broker = station
    frame = {
        "sender": "mqttlcm",
        "method": "mqttlcm.onRawFrame",
        "params": {"rawFrame": "*8*1#1#4#21*11##"},
    }
    collected, ready = [], []
    reader = threading.Thread(
        target=lambda: collected.extend(read_events(agent, 3, ready=ready))
    )
    reader.start()
    time.sleep(0.5)
    # Ignored: foreign sender, another method, a frame with foreign characters.
    broker.publish("mqttlcm", {**frame, "sender": "other"})
    broker.publish("mqttlcm", {**frame, "method": "mqttlcm.rawFrame"})
    broker.publish("mqttlcm", {**frame, "params": {"rawFrame": "*8*1\n##"}})
    broker.publish("mqttlcm", b"not json")
    broker.publish("mqttlcm", frame)
    broker.publish(
        "MONITOR", {"method": "webrtc.onBufferTrigger", "params": [{"a": "b c"}]}
    )
    # Another controller signals and asks the bridge: only its request is
    # reported, as foreign; the agent relays no signalling.
    broker.publish("webrtc.setRemoteIce", {"id": "x", "params": {"candidate": "c"}})
    broker.publish("mqttlcm.rawFrame", {"id": "abc", "rawFrame": "*8*4#11*20##"})
    reader.join(10)
    epoch = ready[0][1]["epoch"]
    assert len(epoch) == 32 and int(epoch, 16)
    assert ready == [("ready", {"broker": True, "last": 0, "epoch": epoch})]
    assert collected == [
        (1, "frame", {"frame": "*8*1#1#4#21*11##"}),
        (2, "monitor", {"method": "webrtc.onBufferTrigger", "params": [{"a": "b c"}]}),
        (3, "request", {"own": False, "frame": "*8*4#11*20##"}),
    ]
    # A reader that was away asks for what it missed.
    assert read_events(agent, 2, last=1) == collected[1:]
    assert agent.request("GET", "/api/v1/state")[1]["last_event"] == 3


def test_no_signalling_or_call_scoped_frames_are_taken(station):
    """The call service negotiates and accepts a ring; HA sends neither."""
    agent, broker = station
    broker.publish(
        "mqttlcm",
        {
            "sender": "mqttlcm",
            "method": "mqttlcm.onRawFrame",
            "params": {"rawFrame": "*8*1#1#4#21*11##"},
        },
    )
    ready = []
    (first,) = read_events(agent, 1, last=0, ready=ready)
    base = f"/api/v1/calls/{ready[0][1]['epoch']}-{first[0]}"
    for path, body in (
        ("/api/v1/webrtc/remote-sdp", {"sdp": {"type": "answer", "sdp": "v=0"}}),
        ("/api/v1/webrtc/remote-ice", {"candidate": "c"}),
        (base + "/webrtc/remote-sdp", {"sdp": "v=0"}),
        (base + "/webrtc/remote-ice", {"candidate": "c"}),
        (base + "/bus/frames", {"frame": "*8*2#1#4*11##"}),
    ):
        assert agent.request("POST", path, body) == (404, {"error": "not_found"})
    assert broker.frames() == []
    assert not any(action == "pub" and "webrtc" in t for action, t, _ in broker.log)
    assert "station_address" not in agent.request("GET", "/api/v1/state")[1]
    assert (
        "webrtc_signalling"
        not in agent.request("GET", "/api/v1/capabilities")[1]["features"]
    )


def test_broker_loss_fails_requests_and_reconnects(station):
    agent, broker = station
    broker.reply = None
    result, links = [], []
    waiting = threading.Thread(
        target=lambda: result.append(
            agent.request("POST", "/api/v1/bus/frames", {"frame": "*8*19*4##"})
        )
    )
    watching = threading.Thread(target=lambda: read_events(agent, 2, ready=links))
    watching.start()
    waiting.start()
    agent.wait(lambda: broker.frames() == ["*8*19*4##"])
    broker.close()
    waiting.join(10)
    assert result == [(504, {"error": "no_reply"})]
    agent.wait(lambda: not agent.broker_up())
    assert agent.request("POST", "/api/v1/bus/frames", {"frame": "*8*19*4##"}) == (
        503,
        {"error": "bus_unavailable"},
    )
    again = Broker(broker.port)
    try:
        agent.wait(agent.broker_up)
        agent.wait(lambda: ("sub", "MONITOR", None) in again.log)
        assert agent.request("POST", "/api/v1/bus/frames", {"frame": "*8*21*4##"}) == (
            200,
            {"confirmed": True, "reply": "*#*1##"},
        )
        # The frame lost with the old connection is not repeated.
        assert again.frames() == ["*8*21*4##"]
        again.publish(
            "mqttlcm",
            {
                "sender": "mqttlcm",
                "method": "mqttlcm.onRawFrame",
                "params": {"rawFrame": "*8*1#1#4#21*11##"},
            },
        )
        watching.join(10)
        assert links[1:] == [("link", {"broker": False}), ("link", {"broker": True})]
    finally:
        again.close()


def test_status_runs_only_the_bundled_probe(station):
    agent, _ = station
    assert agent.request("POST", "/api/v1/status", {}) == (
        200,
        {"parts": "panel,", "path": "/usr/bin:/bin"},
    )
    status, reply = agent.request(
        "POST",
        "/api/v1/status",
        {"mailbox": True, "display": False, "video": True},
    )
    assert status == 200
    assert reply["parts"] == "panel,mailbox,video,"
    assert (
        agent.request("POST", "/api/v1/status", {"flash_health": True})[1]["parts"]
        == "panel,flash_health,"
    )
    # A part the agent does not know, such as events, is ignored.
    assert agent.request("POST", "/api/v1/status", {"events": True})[1]["parts"] == (
        "panel,"
    )
    # The probe gets the parts as its only argument and no module list.
    probe = (agent.scripts / "status.bash").read_text()
    (agent.scripts / "status.bash").write_text(
        'printf \'{"first":"%s","more":"%s"}\\n\' "${1-}" "${2-}"\n'
    )
    assert agent.request(
        "POST", "/api/v1/status", {"video": True, "inventory": "a" * 64}
    ) == (200, {"first": "video,", "more": ""})
    (agent.scripts / "status.bash").write_text(probe)
    assert agent.request("POST", "/api/v1/status", "{")[0] == 400
    # The probe refuses the device: its exit status is passed on, not its output.
    (agent.scripts / "panel.bash").write_text("FAIL=1\n")
    assert agent.request("POST", "/api/v1/status", {}) == (
        502,
        {"error": "probe_failed", "exit": 21},
    )
    (agent.scripts / "status.bash").write_text("echo not json\n")
    assert agent.request("POST", "/api/v1/status", {}) == (
        502,
        {"error": "invalid_output"},
    )
    (agent.scripts / "status.bash").write_text("sleep 30\n")
    started = time.monotonic()
    assert agent.request("POST", "/api/v1/status", {}) == (
        504,
        {"error": "script_timeout"},
    )
    # Stopped before the 30 s script ended; not a speed check.
    assert time.monotonic() - started < 25
    (agent.scripts / "panel.bash").unlink()
    assert agent.request("POST", "/api/v1/status", {}) == (
        500,
        {"error": "script_unavailable"},
    )
    # The agent stayed responsive throughout.
    assert agent.request("GET", "/api/v1/health")[0] == 200


def test_recordings_are_listed_and_streamed(station):
    agent, _ = station
    token = "0" * 64
    assert agent.request("GET", "/api/v1/recordings") == (
        200,
        {"output": f"7 avi 13 5 {token}\n"},
    )
    status, data = agent.raw("GET", f"/api/v1/recordings/7-avi-{token}/video")
    assert status == 200 and data == b"clip 7 avi 0000" + bytes(200000)
    for path in (
        f"/api/v1/recordings/7-avi-{token}",
        f"/api/v1/recordings/7-exe-{token}/video",
        f"/api/v1/recordings/7-avi-{token[:-1]}/video",
        f"/api/v1/recordings/7-avi-{token}/videos",
        f"/api/v1/recordings/..-avi-{token}/video",
        "/api/v1/recordings/live/still",
    ):
        assert agent.request("GET", path) == (404, {"error": "not_found"})
    (agent.scripts / "recordings.bash").write_text("exit 4\n")
    assert agent.request("GET", f"/api/v1/recordings/7-avi-{token}/video") == (
        502,
        {"error": "probe_failed", "exit": 4},
    )


def test_do_not_disturb_is_read_and_announced(station):
    agent, broker = station
    panel = {
        "dnd_mode": 0,
        "dnd_duration": 1,
        "dnd_end_time_duration": 1800000000000,
        "dnd_start_time": "00:00",
        "dnd_end_time": "00:00",
        "dnd_days": "1010100",
    }
    asked = []

    def get_dnd(request):
        asked.append(request)
        return {
            "id": request["id"],
            "jsonrpc": "2.0",
            "method": "vde.getDnd",
            "result": panel,
        }

    broker.services["vde.getDnd"] = get_dnd
    assert agent.request("GET", "/api/v1/dnd") == (
        200,
        {"mode": 0, "duration": 1, "until": 1800000000000},
    )
    assert asked[0].keys() == {"id", "jsonrpc", "method"}
    assert asked[0]["method"] == "vde.getDnd" and asked[0]["jsonrpc"] == "2.0"

    def announced(count):
        """The announcements; they come on another connection than the reply."""
        deadline = time.monotonic() + 5
        while True:
            seen = [
                json.loads(p)
                for k, t, p in list(broker.log)
                if k == "pub" and t == "MONITOR"
            ]
            if len(seen) >= count or time.monotonic() > deadline:
                return seen
            time.sleep(0.01)

    # Always silent keeps the panel's days and end.
    assert agent.request("POST", "/api/v1/dnd", {"mode": 3, "duration": 2}) == (
        200,
        {"mode": 3, "duration": 2, "until": 1800000000000},
    )
    assert announced(1) == [
        {
            "jsonrpc": "2.0",
            "method": "vde.onDnd",
            "params": {
                "dnd_days": "1010100",
                "dnd_duration": 2,
                "dnd_enabled": True,
                "dnd_end_time": "",
                "dnd_end_time_duration": 1800000000000,
                "dnd_mode": 3,
                "dnd_start_time": "",
            },
            "sender": "c3x2-agent",
        }
    ]
    # A silence for a while ends its hours after now.
    before = int(time.time() * 1000)
    status, reply = agent.request("POST", "/api/v1/dnd", {"mode": 1, "duration": 3})
    after = int(time.time() * 1000)
    assert status == 200 and reply["mode"] == 1 and reply["duration"] == 3
    assert before + 3 * 3600000 <= reply["until"] <= after + 3 * 3600000
    assert announced(2)[-1]["params"]["dnd_end_time_duration"] == reply["until"]
    # Only the modes HA sets and 1 to 12 hours are announced.
    for body in (
        {"mode": 2, "duration": 1},
        {"mode": 4, "duration": 1},
        {"mode": "0", "duration": 1},
        {"mode": 0, "duration": 0},
        {"mode": 0, "duration": 13},
        {"mode": 0, "duration": 1.5},
        {"mode": 0},
    ):
        assert agent.request("POST", "/api/v1/dnd", body) == (
            400,
            {"error": "invalid_request"},
        )
    # A panel setting it cannot read is not changed.
    panel["dnd_days"] = "01"
    assert agent.request("POST", "/api/v1/dnd", {"mode": 0, "duration": 1}) == (
        502,
        {"error": "invalid_reply"},
    )
    assert len(announced(2)) == 2
    # A silent panel leaves the request unanswered.
    broker.services["vde.getDnd"] = lambda request: None
    assert agent.request("GET", "/api/v1/dnd") == (504, {"error": "no_reply"})
    assert agent.request("GET", "/api/v1/health")[0] == 200


def test_answering_machine_is_switched(station):
    agent, broker = station
    asked = []

    def set_voicemail(request):
        asked.append(request)
        return {
            "jsonrpc": "2.0",
            "id": request["id"],
            "result": request["params"]["enabled"],
            "sender": "bt_answering_machine",
        }

    broker.services["gateway.setVoiceMail"] = set_voicemail
    assert agent.request("POST", "/api/v1/answering", {"enabled": 1}) == (
        200,
        {"ok": True},
    )
    assert asked[0]["method"] == "gateway.setVoiceMail"
    assert asked[0]["params"] == {"enabled": True}
    assert asked[0]["sender"] == "c3x2-agent"
    # The answering machine's refusal is passed on.
    assert agent.request("POST", "/api/v1/answering", {"enabled": 0}) == (
        502,
        {"error": "rejected"},
    )
    assert asked[1]["params"] == {"enabled": False}
    for body in ({"enabled": 2}, {"enabled": True}, {"enabled": "1"}, {}):
        assert agent.request("POST", "/api/v1/answering", body) == (
            400,
            {"error": "invalid_request"},
        )
    assert len(asked) == 2


def test_modules_are_read_from_the_answering_machine(station):
    agent, broker = station
    modules = [{"id": "m", "type": "BNEU", "pvtAddr": "20", "name": "Gate"}]
    replies = [modules, [], {"modules": modules}, "x", None]
    asked = []

    def get_modules(request):
        asked.append(request)
        reply = replies[len(asked) - 1]
        if reply is None:
            return {"jsonrpc": "2.0", "id": request["id"], "error": {"code": -1}}
        return {"jsonrpc": "2.0", "id": request["id"], "result": reply}

    broker.services["vde.getModules"] = get_modules
    assert agent.request("GET", "/api/v1/modules") == (200, {"modules": modules})
    assert asked[0]["method"] == "vde.getModules" and "params" not in asked[0]
    assert agent.request("GET", "/api/v1/modules") == (200, {"modules": []})
    # Anything but a list, or an error, is no module list.
    for _ in replies[2:]:
        assert agent.request("GET", "/api/v1/modules") == (
            502,
            {"error": "invalid_reply"},
        )
    # No answering machine: no answer.
    broker.services["vde.getModules"] = lambda request: None
    assert agent.request("GET", "/api/v1/modules") == (504, {"error": "no_reply"})


def test_answering_machine_state_is_read(station):
    agent, broker = station
    replies = [
        {"voiceMail": True, "welcomeMessage": False},
        {"voiceMail": "1", "welcomeMessage": False},
        {"welcomeMessage": True},
        True,
    ]
    asked = []

    def aswm_status(request):
        asked.append(request)
        return {
            "jsonrpc": "2.0",
            "id": request["id"],
            "result": replies[len(asked) - 1],
            "sender": "bt_answering_machine",
        }

    broker.services["vde.getAswmStatus"] = aswm_status
    assert agent.request("GET", "/api/v1/answering") == (
        200,
        {"enabled": True, "greeting": False},
    )
    assert asked[0]["method"] == "vde.getAswmStatus"
    assert asked[0]["sender"] == "c3x2-agent"
    assert "params" not in asked[0]
    # Anything but two literal flags is not a state.
    for _ in replies[1:]:
        assert agent.request("GET", "/api/v1/answering") == (
            502,
            {"error": "invalid_reply"},
        )


def test_panel_photo_idle_and_display_reply(station):
    agent, broker = station
    assert agent.request("POST", "/api/v1/panel", {"level": 40}) == (200, {"ok": True})
    assert (agent.tmp / "level").read_text() == "40\n"
    assert agent.request("POST", "/api/v1/panel", {"level": 13})[0] == 502
    for level in (0, 101, "40", -1, 1.5, None):
        assert agent.request("POST", "/api/v1/panel", {"level": level})[0] == 400
    assert (agent.tmp / "level").read_text() == "40\n"
    # The answering machine's call state, asked on the bus as *#8**35##.
    assert agent.request("GET", "/api/v1/video/idle") == (200, {"ok": True})
    assert broker.frames(queries=True)[-1] == "*#8**35##"
    # Its answer to our question is no change of state: it is no event, so
    # it ends no session, ring or call; a report of its own is one.
    last = agent.request("GET", "/api/v1/state")[1]["last_event"]
    assert agent.request("GET", "/api/v1/video/idle") == (200, {"ok": True})
    for frame in ("*#8**35*0*0*0##", "*1*1*11##"):
        broker.publish(
            "mqttlcm",
            {
                "sender": "mqttlcm",
                "method": "mqttlcm.onRawFrame",
                "params": {"rawFrame": frame},
            },
        )
    # The frame after the report marks the end: the answer itself came
    # before the report and would stand between it and the request.
    assert [
        (kind, data.get("frame")) for _, kind, data in read_events(agent, 3, last)
    ] == [
        ("request", "*#8**35##"),
        ("frame", "*#8**35*0*0*0##"),
        ("frame", "*1*1*11##"),
    ]
    busy = (409, {"error": "station_busy"})
    unknown = (502, {"error": "state_unknown"})
    broker.call_state = 1
    assert agent.request("GET", "/api/v1/video/idle") == busy
    # No state before the ACK, a refused request, no answer at all.
    broker.call_state = None
    assert agent.request("GET", "/api/v1/video/idle") == unknown
    broker.call_state = 0
    broker.reply = {**ACK, "result": {"replyFrame": "*#*0##"}}
    assert agent.request("GET", "/api/v1/video/idle") == unknown
    broker.reply = None
    assert agent.request("GET", "/api/v1/video/idle") == unknown
    broker.reply = ACK
    assert agent.request("GET", "/api/v1/video/idle") == (200, {"ok": True})
    # An open sound path and a missing one, without asking the bus.
    asked = len(broker.frames(queries=True))
    agent.sound_files("state: RUNNING")
    assert agent.request("GET", "/api/v1/video/idle") == busy
    agent.sound_files()
    (agent.tmp / "root/proc/asound/scs/pcm0p/sub0/status").unlink()
    assert agent.request("GET", "/api/v1/video/idle") == busy
    assert len(broker.frames(queries=True)) == asked
    # The ring photo and the recorder's file, read by the agent itself.
    tmp = agent.tmp / "root/var/tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    photo = tmp / "aswm.jpg"
    assert agent.request("GET", "/api/v1/ring-photo") == (200, {"output": "absent\n"})
    photo.write_bytes(b"\xff\xd8jpeg\xff\xd9")
    info = photo.stat()
    stamp = (
        f"{info.st_dev}:{info.st_ino}:{info.st_size}:"
        f"{info.st_mtime_ns // 10**9}.{info.st_mtime_ns % 10**9:09d}"
    )
    assert agent.request("GET", "/api/v1/ring-photo") == (200, {"output": stamp + "\n"})
    assert re.fullmatch(r"[0-9]+:[0-9]+:[0-9]+:[0-9 .:+-]{19,48}", stamp)
    assert agent.raw("POST", "/api/v1/ring-photo/read", {"after": "absent"}) == (
        200,
        b"\xff\xd8jpeg\xff\xd9",
    )
    # The photo it already has is not sent again.
    assert agent.request("POST", "/api/v1/ring-photo/read", {"after": stamp})[0] == 502
    # A link or a directory in its place is no photo.
    photo.unlink()
    photo.symlink_to(agent.tmp / "root/var/tmp")
    assert agent.request("GET", "/api/v1/ring-photo") == (200, {"output": "absent\n"})
    assert (
        agent.request("POST", "/api/v1/ring-photo/read", {"after": "absent"})[0] == 502
    )
    photo.unlink()
    os.mkfifo(photo)
    assert (
        agent.request("POST", "/api/v1/ring-photo/read", {"after": "absent"})[0] == 502
    )
    photo.unlink()
    photo.write_bytes(b"")
    assert (
        agent.request("POST", "/api/v1/ring-photo/read", {"after": "absent"})[0] == 502
    )
    for after in ("$(id)", "-n", "a;b", ""):
        assert (
            agent.request("POST", "/api/v1/ring-photo/read", {"after": after})[0] == 400
        )
    # The agent serves no panel status page.
    for route in ("pending", "reply"):
        assert (
            agent.request("POST", f"/api/v1/display/home-status/{route}", {})[0] == 404
        )


@pytest.mark.parametrize(
    "config",
    [
        {"token": TOKEN, "tls_psk": None},
        {"token": TOKEN, "tls_psk": "a" * 63},
        {"token": TOKEN, "tls_psk": "x" * 64},
        {"token": agent_tls.KEY},
        {"token": TOKEN, "maintenance_token": agent_tls.KEY},
        {"token": "short"},
        {"token": TOKEN, "listen_port": "0"},
        {"token": TOKEN, "broker_port": "70000"},
        {"token": TOKEN, "maintenance_token": TOKEN},
        {"token": TOKEN, "maintenance_token": "short"},
        {},
    ],
)
def test_config_is_checked_before_start(tmp_path, config):
    command = [str(host_binary())]
    path = tmp_path / "agent.json"
    path.write_text(json.dumps({"tls_psk": agent_tls.KEY, **config}))
    assert (
        subprocess.run([*command, "--check-config", str(path)], check=False).returncode
        == 2
    )
    path.write_text(json.dumps({"token": TOKEN, "tls_psk": agent_tls.KEY}))
    assert (
        subprocess.run([*command, "--check-config", str(path)], check=False).returncode
        == 0
    )


def test_ring_preview_reads_fresh_jpeg_through_native_http(station, tmp_path):
    import asyncio
    from io import BytesIO
    from random import Random

    import aiohttp
    from PIL import Image

    from custom_components.bticino_c3x2.agent_client import AgentClient
    from custom_components.bticino_c3x2.ring_preview import RingPreview

    agent, _ = station
    photo = agent.tmp / "root/var/tmp/aswm.jpg"
    photo.parent.mkdir(parents=True, exist_ok=True)
    photo.write_bytes(b"previous call")
    pixels = Random(20).randbytes(720 * 576)
    with BytesIO() as data:
        Image.frombytes("L", (720, 576), pixels).save(data, format="JPEG")
        jpeg = data.getvalue()
    assert len(jpeg) > 65536

    async def run():
        preview = RingPreview()
        async with aiohttp.ClientSession() as session:
            client = AgentClient(
                session,
                "127.0.0.1",
                TOKEN,
                tls=agent_tls.tls_context(agent_tls.KEY),
                port=agent.port,
            )

            async def frame(value):
                await preview.event(client, "frame", {"frame": value})

            await frame("*8*1#1#4#21*11##")
            assert preview.baseline and preview.baseline != "absent"
            await frame("*8*9#1#4*20##")
            fresh = photo.with_name("fresh.jpg")
            fresh.write_bytes(jpeg)
            fresh.replace(photo)
            await preview.event(client, "monitor", {"method": "webrtc.onScreenshot"})
            assert preview.current() == jpeg
            with Image.open(BytesIO(preview.current())) as result:
                result.load()
                assert result.size == (720, 576)
            await frame("*8*3#1#4*411##")
            assert preview.current() is None

            # The next call sees the previous JPEG as its baseline. Even a
            # screenshot notification cannot make that old image current.
            await frame("*8*1#1#4#21*11##")
            await frame("*8*9#1#4*20##")
            await preview.event(client, "monitor", {"method": "webrtc.onScreenshot"})
            assert preview.current() is None

    asyncio.run(run())


def test_stored_entrance_recipient(station):
    agent, broker = station
    path = "/api/v1/maintenance/entrance-recipient"
    assert agent.request("GET", path, maintenance=True) == (200, {"recipient": "app"})
    assert agent.request("POST", path, {"recipient": "ha"})[0] == 403
    assert (
        agent.request("POST", path, {"recipient": "both"}, maintenance=True)[0] == 400
    )
    assert agent.request("POST", path, {"recipient": "ha"}, maintenance=True) == (
        200,
        {"recipient": "ha"},
    )
    marker = agent.base / "ha-entrance-calls"
    modified = marker.stat().st_mtime_ns
    assert agent.request("POST", path, {"recipient": "ha"}, maintenance=True)[0] == 200
    assert marker.stat().st_mtime_ns == modified
    command = agent.process.args
    agent.stop()
    agent.process = subprocess.Popen(command)
    agent.wait(agent.broker_up)
    assert agent.request("GET", path, maintenance=True) == (200, {"recipient": "ha"})
    assert agent.request("POST", path, {"recipient": "app"}, maintenance=True)[0] == 200
    assert not marker.exists()
    marker.symlink_to(agent.config)
    assert agent.request("GET", path, maintenance=True)[0] == 500
    assert agent.request("POST", path, {"recipient": "app"}, maintenance=True)[0] == 500
    assert marker.is_symlink()
    assert not any(action == "pub" for action, *_ in broker.log)


def reachability(agent):
    """What the station's own request gets on the loopback port."""
    with socket.create_connection(("127.0.0.1", agent.netcheck_port), 5) as link:
        link.sendall(b"HEAD / HTTP/1.1\r\nHost: ipv4.icanhazip.com\r\n\r\n")
        link.settimeout(5)
        return link.recv(200)


def test_reboot_needs_its_confirmation_and_the_maintenance_token(station):
    agent, _ = station
    path = "/api/v1/maintenance/reboot"
    confirm = {"confirm": "reboot"}
    # Without the station's program nothing is promised.
    status, body = agent.request("POST", path, confirm, maintenance=True)
    assert (status, body["error"]) == (500, "reboot_failed")
    done = agent.base / "rebooted"
    program = agent.hosts.parents[2] / "sbin" / "reboot"
    program.parent.mkdir()
    program.write_text(f'#!/bin/sh\necho "$#" > {done}\n')
    program.chmod(0o755)
    assert agent.request("POST", path, confirm)[0] == 403
    for invalid in ({}, {"confirm": "yes"}, {"confirm": True}):
        assert agent.request("POST", path, invalid, maintenance=True)[0] == 400
    assert agent.request("GET", path, maintenance=True)[0] == 400
    assert not done.exists()

    assert agent.request("POST", path, confirm, maintenance=True) == (
        200,
        {"rebooting": True},
    )
    # The answer leaves first; the program runs on its own a moment later.
    assert agent.request("GET", "/api/v1/health")[0] == 200
    agent.wait(done.exists)
    assert done.read_text() == "0\n"


def test_wifi_power_save_setting_is_kept_in_ram_and_survives_an_agent_restart(station):
    agent, _ = station
    path = "/api/v1/maintenance/wifi"
    assert (
        "wifi_power_save_v1"
        in (agent.request("GET", "/api/v1/capabilities")[1]["features"])
    )
    # Outside the station the kernel is neither read nor written.
    default = (200, {"power_save_setting": True})
    assert agent.request("GET", path, maintenance=True) == default
    assert agent.request("POST", path, {"power_save": False})[0] == 403
    for invalid in ({"power_save": "off"}, {"power_save": 0}, {}):
        status, body = agent.request("POST", path, invalid, maintenance=True)
        assert (status, body["error"]) == (400, "invalid_power_save")
    assert agent.request("GET", path, maintenance=True) == default

    off = (200, {"power_save_setting": False})
    assert agent.request("POST", path, {"power_save": False}, maintenance=True) == off
    assert (agent.base / "wifi-power-save-off").exists()
    command = agent.process.args
    agent.stop()
    agent.process = subprocess.Popen(command)
    agent.wait(agent.broker_up)
    assert agent.request("GET", path, maintenance=True) == off

    assert (
        agent.request("POST", path, {"power_save": True}, maintenance=True) == default
    )
    assert not (agent.base / "wifi-power-save-off").exists()


def test_internet_check_is_answered_locally_only_while_enabled(station):
    agent, broker = station
    path = "/api/v1/maintenance/internet-check"
    features = agent.request("GET", "/api/v1/capabilities")[1]["features"]
    assert "internet_check_v1" in features
    assert agent.request("GET", path, maintenance=True) == (200, {"enabled": False})
    with pytest.raises(OSError):
        reachability(agent)
    assert agent.request("POST", path, {"enabled": True})[0] == 403
    for invalid in ({"enabled": "yes"}, {"enabled": 1}, {}):
        assert agent.request("POST", path, invalid, maintenance=True)[0] == 400
    assert agent.hosts.read_text() == BASE_HOSTS

    on = agent.request("POST", path, {"enabled": True}, maintenance=True)
    assert on == (200, {"enabled": True})
    assert agent.hosts.read_text() == BASE_HOSTS + CHECKED
    assert agent.hosts.stat().st_mode & 0o777 == 0o664
    assert reachability(agent).startswith(b"HTTP/1.1 200 OK\r\n")
    # Asked for again, nothing is written twice; a silent client holds nothing up.
    assert agent.request("POST", path, {"enabled": True}, maintenance=True)[0] == 200
    assert agent.hosts.read_text() == BASE_HOSTS + CHECKED
    with socket.create_connection(("127.0.0.1", agent.netcheck_port), 5):
        assert agent.request("GET", "/api/v1/health")[0] == 200

    # A restarted agent takes the name away while it is down and puts it back.
    command = agent.process.args
    agent.stop()
    assert agent.hosts.read_text() == BASE_HOSTS
    assert (agent.base / "internet-check").exists()
    agent.process = subprocess.Popen(command)
    agent.wait(agent.broker_up)
    assert agent.request("GET", path, maintenance=True) == (200, {"enabled": True})
    assert agent.hosts.read_text() == BASE_HOSTS + CHECKED

    off = agent.request("POST", path, {"enabled": False}, maintenance=True)
    assert off == (200, {"enabled": False})
    assert agent.hosts.read_text() == BASE_HOSTS
    assert not (agent.base / "internet-check").exists()
    with pytest.raises(OSError):
        reachability(agent)
    assert not any(action == "pub" for action, *_ in broker.log)


def test_internet_check_refuses_what_it_cannot_do_completely(station):
    agent, _ = station
    path = "/api/v1/maintenance/internet-check"
    # The port is taken: the name is not pointed at somebody else's answer.
    with socket.create_server(("127.0.0.1", agent.netcheck_port)):
        failed = agent.request("POST", path, {"enabled": True}, maintenance=True)
        assert failed == (500, {"error": "internet_check_failed"})
        assert agent.hosts.read_text() == BASE_HOSTS
    # No usable hosts file: no answer is left listening either.
    agent.hosts.unlink()
    agent.hosts.symlink_to(agent.config)
    assert agent.request("POST", path, {"enabled": True}, maintenance=True)[0] == 500
    assert not (agent.base / "internet-check").exists()
    with pytest.raises(OSError):
        reachability(agent)
    assert agent.request("GET", path, maintenance=True) == (200, {"enabled": False})


def test_stream_settings_are_stored_validated_and_removed(station):
    agent, broker = station
    path = "/api/v1/stream-settings"
    stored = agent.base / "stream-settings"
    # Only HA's POST is answered; it returns what is stored.
    assert agent.request("GET", path)[0] == 404
    assert agent.request("POST", path, {}) == (200, {})
    wanted = {"width": 960, "height": 576, "fps": 25, "bitrate": 3000000}
    assert agent.request("POST", path, wanted) == (200, wanted)
    assert stored.stat().st_mode & 0o777 == 0o600
    # The same request again writes nothing.
    modified = stored.stat().st_mtime_ns
    assert agent.request("POST", path, wanted) == (200, wanted)
    assert stored.stat().st_mtime_ns == modified
    # Each value stands alone; null and a missing member keep the station's.
    assert agent.request("POST", path, {"fps": 30, "width": None}) == (200, {"fps": 30})
    for rejected in (
        {"width": 961},
        {"width": 94},
        {"width": 1922},
        {"height": 62},
        {"height": 1082},
        {"fps": 0},
        {"fps": 31},
        {"bitrate": 99999},
        {"bitrate": 30720001},
        {"fps": "25"},
        {"fps": 25.5},
    ):
        assert agent.request("POST", path, rejected)[0] == 400, rejected
    assert json.loads(stored.read_text()) == {"fps": 30}
    assert agent.request("POST", path, {}) == (200, {})
    assert not stored.exists()
    assert agent.request("POST", path, {}) == (200, {})
    assert not any(action == "pub" for action, *_ in broker.log)


def test_control_observations_do_not_relay_service_payloads(station):
    agent, broker = station

    def echo(frame):
        broker.publish(
            "mqttlcm",
            {
                "sender": "mqttlcm",
                "method": "mqttlcm.onRawFrame",
                "params": {"rawFrame": frame},
            },
        )

    request = {"params": {"status": "on", "id": "hall", "other": "private"}}
    broker.publish("light.setStatus", request, retained=True)
    broker.publish("light.setStatus", {"params": {"status": "off", "id": "hall"}})
    broker.publish("lock.setStatus", {"params": {"status": "test", "id": None}})
    broker.publish("light.setStatus", request)
    echo("*8*21*11##")
    broker.publish(
        "mqttlcm.rawFrame",
        {
            "id": "test",
            "method": "mqttlcm.rawFrame",
            "jsonrpc": "2.0",
            "rawFrame": "*8*19*20##",
        },
    )
    echo("*8*19*20##")
    broker.publish("lock.setStatus", {"params": {"id": "gate", "status": "test"}})
    echo("*8*19*20##")
    agent.wait(lambda: agent.request("GET", "/api/v1/state")[1]["last_event"] >= 6)
    events = read_events(agent, 6, last=0)
    times = [data.pop("at_ms") for _, _, data in events]
    assert times == sorted(times)
    assert [event[1:] for event in events] == [
        ("service", {"method": "light.setStatus", "module": "hall"}),
        ("frame", {"frame": "*8*21*11##"}),
        ("request", {"frame": "*8*19*20##", "own": False, "panel_form": True}),
        ("frame", {"frame": "*8*19*20##"}),
        ("service", {"method": "lock.setStatus", "module": "gate"}),
        ("frame", {"frame": "*8*19*20##"}),
    ]


def test_agent_refuses_cleartext_and_wrong_psk(station):
    agent, broker = station
    for connection in (
        http.client.HTTPConnection("127.0.0.1", agent.port, timeout=3),
        http.client.HTTPSConnection(
            "127.0.0.1", agent.port, context=agent_tls.tls_context("b" * 64), timeout=3
        ),
    ):
        try:
            with pytest.raises(
                (ConnectionError, http.client.RemoteDisconnected, ssl.SSLError)
            ):
                connection.request("GET", "/api/v1/health")
                connection.getresponse()
        finally:
            connection.close()
    assert agent.broker_up()
    assert not broker.frames()


@pytest.mark.parametrize("extra", [b"Transfer-Encoding: chunked", b"Content-Length: 0"])
def test_keepalive_rejects_ambiguous_request_boundaries(station, extra):
    agent, broker = station
    connection = agent_tls.connection("127.0.0.1", agent.port)
    try:
        connection.putrequest("GET", "/api/v1/health")
        connection.putheader("Content-Length", "0")
        connection.putheader(*extra.split(b": ", 1))
        connection.endheaders()
        response = connection.getresponse()
        assert response.status == 400
        assert response.will_close
    finally:
        connection.close()
    assert not broker.frames()
