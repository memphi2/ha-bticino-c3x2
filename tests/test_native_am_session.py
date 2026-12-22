"""Original-AM agent backend with a private controller transport fixture.

The real agent enforces HTTP, owner and ring boundaries. The fixture emits
controller observations; it does not claim to execute AM, AV or physical SCS.
"""

import fcntl
import json
import os
import socket
import subprocess
import sys

import pytest
from test_native_agent import Agent, Broker, host_binary, read_events

RING = "*8*1#1#4#21*11##"
SDP = "v=0\r\ns=local test\r\n"
ICE = "candidate:local 1 UDP 2130706431 127.0.0.1 5555 typ host"
INSTANCE = "a" * 32
CAPTURE = "b" * 32

LINK = r"""
import json
from pathlib import Path
import select
import socket

sock = socket.socket(fileno=0)
sock.setblocking(False)
base = None
scope = None
accepted = False
closing = False

def send(event, **fields):
    value = {**scope, "instance": "a" * 32, "event": event, **fields}
    if (base / "foreign-event").exists():
        value["generation"] += 1
    sock.send(json.dumps(value).encode())

def record(message):
    with (base / "am-requests.jsonl").open("a") as output:
        output.write(json.dumps(message) + "\n")

while True:
    if base and accepted and (base / "release-accept").exists():
        send("accepted")
        accepted = False
    if base and closing and (base / "release-close").exists():
        send("ended")
        break
    ready, _, _ = select.select([sock], [], [], 0.02)
    if not ready:
        continue
    packet = sock.recv(98305)
    if not packet:
        break
    message = json.loads(packet)
    operation = message["command"]
    if operation == "init":
        assert message["backend"] == "original_am"
        base = Path(message["base_dir"])
        scope = {key: message[key] for key in ("owner_id", "epoch", "generation")}
        record(message)
        send("opened", backend="original_am", role=message["role"])
        if message["mode"] == "call":
            assert message["native_capture_id"] and message["what77_request_id"]
            send("ice", candidate="candidate:local 1 UDP 2130706431 127.0.0.1 5555 typ host", mline=0)
            send("offer", sdp="v=0\r\ns=local test\r\n")
        continue
    assert all(message[key] == value for key, value in scope.items())
    record(message)
    if operation == "offer":
        if (base / "fail-offer").exists():
            send("failed", error="local_ice_unavailable")
            continue
        if (base / "extra-ice").exists():
            for candidate in (
                "candidate:v6 1 UDP 1 fe80::1 5555 typ host",
                "candidate:other 1 UDP 1 192.0.2.1 5555 typ host",
                "candidate:tcp 1 TCP 1 127.0.0.1 5555 typ host tcptype passive",
                "candidate:relay 1 UDP 1 127.0.0.1 5555 typ relay",
            ):
                send("ice", candidate=candidate, mline=0)
        send("ice", candidate="candidate:local 1 UDP 2130706431 127.0.0.1 5555 typ host", mline=0)
        send("answer", sdp=message["sdp"])
        send("ready")
    elif operation == "answer":
        if (base / "drop-answer").exists():
            break
        send("ready")
    elif operation == "accept":
        if (base / "hold-accept").exists():
            accepted = True
        else:
            send("accepted")
    elif operation == "close":
        if (base / "hold-close").exists():
            closing = True
        elif (base / "delay-exit").exists():
            import signal, time
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            send("ended")
            while not (base / "allow-exit").exists():
                time.sleep(0.01)
            break
        else:
            send("ended")
            break
    else:
        assert operation == "ice"
"""


def observed(broker, frame):
    broker.publish(
        "mqttlcm",
        {
            "sender": "mqttlcm",
            "method": "mqttlcm.onRawFrame",
            "params": {"rawFrame": frame},
        },
    )


def disconnect_broker(broker):
    # Closing a descriptor in another thread need not wake its blocking recv.
    # Explicit shutdown models a lost TCP connection immediately.
    with broker.lock:
        for client in broker.clients:
            client.shutdown(socket.SHUT_RDWR)
    broker.close()


def command(agent, owner, action, **fields):
    return agent.request(
        "POST",
        f"/api/v1/local-sessions/{owner['owner_id']}/{action}",
        {"epoch": owner["epoch"], "generation": owner["generation"], **fields},
    )


def snapshot(agent, owner):
    status, value = agent.request("GET", f"/api/v1/local-sessions/{owner['owner_id']}")
    assert status == 200
    return value


def local_events(agent, owner):
    last = agent.request("GET", "/api/v1/state")[1]["last_event"]
    events = read_events(agent, last - owner["cursor"], last=owner["cursor"])
    result = [data for _, kind, data in events if kind == "local_rtc"]
    for data in result:
        assert all(
            data[key] == owner[key] for key in ("owner_id", "epoch", "generation")
        )
    return result


def write_capture(
    agent,
    ident=CAPTURE,
    request=17,
    *,
    instance=INSTANCE,
    target_confirmed=True,
    entrance="20",
):
    marker = agent.base / "local-am-capture"
    temporary = agent.base / "capture-new"
    temporary.write_text(
        json.dumps(
            {
                "native_capture_id": ident,
                "instance": instance,
                "mode": "call",
                "kind": "incoming",
                "entrance": entrance if target_confirmed else "",
                "target_confirmed": target_confirmed,
                "pid": os.getpid(),
                "what77_request_id": request,
            }
        )
    )
    temporary.chmod(0o600)
    temporary.replace(marker)


def requests(agent):
    path = agent.base / "am-requests.jsonl"
    return (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


@pytest.fixture
def agent_command():
    return [str(host_binary())]


@pytest.fixture
def am_station(agent_command, tmp_path):
    program = agent_command
    broker = Broker()
    agent = Agent(program, tmp_path, broker.port, start=False)
    agent.command = program
    agent.base.chmod(0o700)
    agent.settings["local_am"] = True
    agent.config.write_text(json.dumps(agent.settings))
    marker = agent.base / "local-am-ready"
    marker.write_text(
        json.dumps(
            {
                "version": 1,
                "pid": os.getpid(),
                "av_pid": os.getpid(),
                "firmware": "1.2.1",
                "backend": "original_am",
                "instance": INSTANCE,
            }
        )
    )
    marker.chmod(0o600)
    (agent.base / "ha-entrance-calls").touch(mode=0o600)
    link = agent.scripts / "c3x2-am-link"
    link.write_text(f"#!{sys.executable}\n" + LINK)
    link.chmod(0o700)
    agent.process = subprocess.Popen([*program, "--config", str(agent.config)])
    try:
        agent.wait(agent.broker_up)
        agent.wait(lambda: ("sub", "MONITOR", None) in broker.log)
        yield agent, broker
    finally:
        agent.stop()
        broker.close()


def open_am(agent, call_id=None, **extra):
    body = {"backend": "original_am", "entrance": "20", **extra}
    path = "/api/v1/local-sessions"
    if call_id is not None:
        path = f"/api/v1/calls/{call_id}/local-session"
    else:
        body.setdefault("mode", "view")
    return agent.request("POST", path, body)


def ring(agent, broker, entrance="20", ring_frame=RING):
    before = agent.request("GET", "/api/v1/state")[1]["last_event"]
    observed(broker, ring_frame)
    observed(broker, f"*8*9#1#4*{entrance}##")
    agent.wait(
        lambda: agent.request("GET", "/api/v1/state")[1]["last_event"] >= before + 3
    )
    events = read_events(agent, 3, last=before)
    return next(data["call_id"] for _, kind, data in events if kind == "call")


def test_home_call_reserves_only_an_authenticated_original_am_owner(am_station):
    agent, broker = am_station
    fields = {"mode": "home", "entrance": "0", "module_id": "00:11:22:33:44:55"}
    assert open_am(agent, **fields)[0] == 503
    marker = agent.base / "local-am-ready"
    marker.write_text(json.dumps({**json.loads(marker.read_text()), "home_call": True}))
    assert (
        "original_am_home_call_v1"
        in agent.request("GET", "/api/v1/capabilities")[1]["features"]
    )
    assert open_am(agent, **{**fields, "entrance": "20"})[0] == 400
    code, owner = open_am(agent, **fields)
    assert code == 200 and owner["role"] == "offerer"
    agent.wait(lambda: requests(agent))
    assert (
        requests(agent)[0]["mode"] == "home" and requests(agent)[0]["entrance"] == "0"
    )
    assert open_am(agent, **fields)[0] == 409
    assert not broker.frames()


def test_call_capability_requires_live_am_and_av_marker(am_station):
    agent, broker = am_station
    caps = agent.request("GET", "/api/v1/capabilities")[1]
    assert caps["local_rtc_backend"] == "original_am" and caps["local_rtc_configured"]
    assert "original_am_rtc_v1" in caps["features"]
    for backend in ("prototype_peer", "", None):
        assert open_am(agent, backend=backend) == (400, {"error": "invalid_request"})
    (agent.base / "local-am-ready").unlink()
    caps = agent.request("GET", "/api/v1/capabilities")[1]
    assert caps["local_rtc_configured"] and "original_am_rtc_v1" not in caps["features"]
    assert open_am(agent) == (503, {"error": "local_rtc_unavailable"})
    assert not broker.frames() and not requests(agent)


def test_call_view_delegates_every_operation_without_bus_commands(am_station):
    agent, broker = am_station
    status, owner = open_am(agent)
    assert (
        status == 200
        and owner["role"] == "offerer"
        and owner["backend"] == "original_am"
        and owner["ha_address"] == "127.0.0.1"
    )
    assert command(agent, owner, "answer", sdp=SDP) == (409, {"error": "wrong_role"})
    assert command(agent, owner, "offer", sdp=SDP)[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ready")
    assert command(agent, owner, "ice", candidate=ICE, mline=0)[0] == 200
    assert command(agent, owner, "accept")[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "accepted")
    assert command(agent, owner, "accept")[0] == 200
    (agent.base / "hold-close").touch()
    assert command(agent, owner, "close")[0] == 200
    agent.wait(lambda: any(item["command"] == "close" for item in requests(agent)))
    assert snapshot(agent, owner)["state"] == "closing"
    assert (agent.base / "local-rtc-owner").exists()
    (agent.base / "release-close").touch()
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ended")
    assert not (agent.base / "local-rtc-owner").exists()
    assert [item["command"] for item in requests(agent)] == [
        "init",
        "offer",
        "ice",
        "accept",
        "close",
    ]
    assert not broker.frames()


def test_call_close_timeout_preserves_initial_failure(am_station):
    agent, broker = am_station
    (agent.base / "fail-offer").touch()
    (agent.base / "hold-close").touch()
    status, owner = open_am(agent)
    assert status == 200
    assert command(agent, owner, "offer", sdp=SDP)[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "failed")
    failures = [
        event["error"]
        for event in local_events(agent, owner)
        if event["event"] == "failed"
    ]
    assert failures == ["local_ice_unavailable"]
    assert not broker.frames()


def test_call_ice_ignores_other_routes_but_rejects_foreign_ha_candidate(am_station):
    agent, broker = am_station
    (agent.base / "extra-ice").touch()
    status, owner = open_am(agent)
    assert status == 200
    assert command(agent, owner, "offer", sdp=SDP)[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ready")
    candidates = [
        event["candidate"]
        for event in local_events(agent, owner)
        if event["event"] == "ice"
    ]
    assert candidates == [ICE]
    assert (
        command(
            agent,
            owner,
            "ice",
            candidate=ICE.replace("127.0.0.1", "192.0.2.1"),
            mline=0,
        )[0]
        == 400
    )
    assert not any(item["command"] == "ice" for item in requests(agent))
    assert command(agent, owner, "close")[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ended")
    assert not broker.frames()


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("*8*2#1#4*21##", 200), ("*8*2#1#2*11##", 200), ("*8*2#1#4*11##", 409)],
)
def test_only_matching_pickup_prevents_preview(am_station, answer, expected):
    agent, broker = am_station
    write_capture(agent)
    before = agent.request("GET", "/api/v1/state")[1]["last_event"]
    call_id = ring(agent, broker)
    agent.wait(
        lambda: agent.request("GET", "/api/v1/state")[1]["last_event"] >= before + 4
    )
    observed(broker, answer)
    agent.wait(
        lambda: agent.request("GET", "/api/v1/state")[1]["last_event"] >= before + 5
    )
    status, owner = open_am(agent, call_id)
    assert status == expected
    if status == 200:
        assert command(agent, owner, "close")[0] == 200
    else:
        assert owner == {"error": "no_call"}
    assert not broker.frames()


def test_incoming_waits_for_current_capture_and_answers_original_offer(am_station):
    agent, broker = am_station
    write_capture(agent, request=0, target_confirmed=False)
    call_id = ring(agent, broker)
    assert open_am(agent, call_id) == (409, {"error": "no_call"})
    write_capture(agent, request=2**32 - 1, target_confirmed=False)
    assert open_am(agent, call_id) == (409, {"error": "no_call"})
    assert not requests(agent)
    write_capture(agent, request=2**32 - 1)
    result = []

    def reserve():
        result[:] = open_am(agent, call_id)
        return result[0] == 200

    agent.wait(reserve)
    owner = result[1]
    assert owner["role"] == "answerer"
    agent.wait(lambda: snapshot(agent, owner)["state"] == "offered")
    assert command(agent, owner, "offer", sdp=SDP) == (409, {"error": "wrong_role"})
    assert command(agent, owner, "answer", sdp=SDP)[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ready")
    (agent.base / "hold-accept").touch()
    assert command(agent, owner, "accept")[0] == 200
    observed(broker, "*8*201#1*11##")
    observed(broker, "*8*2#1#4*20##")
    agent.wait(lambda: any(item["command"] == "accept" for item in requests(agent)))
    assert snapshot(agent, owner)["state"] == "accepting"
    assert not any(event["event"] == "accepted" for event in local_events(agent, owner))
    (agent.base / "release-accept").touch()
    agent.wait(lambda: snapshot(agent, owner)["state"] == "accepted")
    assert command(agent, owner, "close")[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ended")
    init = requests(agent)[0]
    assert (
        init["native_capture_id"] == CAPTURE and init["what77_request_id"] == 2**32 - 1
    )
    assert init["call_id"] == call_id
    assert [item["command"] for item in requests(agent)] == [
        "init",
        "answer",
        "accept",
        "close",
    ]
    assert not broker.frames()


def test_the_floor_bell_takes_nothing_from_an_entrance_call(am_station):
    agent, broker = am_station
    write_capture(agent)
    call_id = ring(agent, broker)
    # Pressed and released while it rings, before Home Assistant has taken
    # the call, and after.
    observed(broker, "*8*1#13#2*11##")
    observed(broker, "*8*9#13#2*11##")
    result = []

    def reserve():
        result[:] = open_am(agent, call_id)
        return result[0] == 200

    agent.wait(reserve)
    owner = result[1]
    agent.wait(lambda: snapshot(agent, owner)["state"] == "offered")
    last = agent.request("GET", "/api/v1/state")[1]["last_event"]
    observed(broker, "*8*1#13#2*11##")
    observed(broker, "*8*9#13#2*11##")
    # It is still reported.
    events = read_events(agent, 2, last=last)
    assert [(kind, data) for _, kind, data in events] == [
        ("frame", {"frame": "*8*1#13#2*11##"}),
        ("frame", {"frame": "*8*9#13#2*11##"}),
    ]
    assert snapshot(agent, owner)["state"] == "offered"
    # Any other call still takes the station.
    observed(broker, "*8*1#6#2#11*11##")
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ended")


def test_a_ring_whose_end_met_a_question_is_over(am_station):
    agent, broker = am_station
    write_capture(agent)
    broker.call_state = 1
    ring(agent, broker)
    # Asked while it rings, the answer ends nothing.
    assert agent.request("GET", "/api/v1/video/idle")[0] == 409
    assert open_am(agent)[0] == 409
    # Its end was taken for the answer to a question: the next one finds the
    # station idle, the view opens and the next ring is a new call.
    broker.call_state = 0
    status, owner = open_am(agent)
    assert status == 200
    assert command(agent, owner, "close")[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ended")
    assert ring(agent, broker)


def test_session_stays_closing_until_worker_exits(am_station):
    agent, broker = am_station
    (agent.base / "delay-exit").touch()
    status, owner = open_am(agent)
    assert status == 200
    assert command(agent, owner, "close")[0] == 200
    try:
        agent.wait(
            lambda: any(e["event"] == "ended" for e in local_events(agent, owner))
        )
        assert open_am(agent) == (409, {"error": "session_busy"})
        assert snapshot(agent, owner)["state"] == "closing"
        write_capture(agent)
        before = agent.request("GET", "/api/v1/state")[1]["last_event"]
        call_id = ring(agent, broker)
        cursor = agent.request("GET", "/api/v1/state")[1]["last_event"]
        assert cursor == before + 3
    finally:
        (agent.base / "allow-exit").touch()
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ended")
    agent.wait(lambda: agent.request("GET", "/api/v1/state")[1]["last_event"] > cursor)
    assert read_events(agent, 1, last=cursor)[0][2]["ready"] is True
    assert open_am(agent, call_id)[0] == 200


def test_call_ended_retires_incoming_generation_without_public_idle(am_station):
    agent, broker = am_station
    write_capture(agent)
    call_id = ring(agent, broker)
    status, owner = open_am(agent, call_id)
    assert status == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "offered")
    assert command(agent, owner, "answer", sdp=SDP)[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ready")
    assert command(agent, owner, "close")[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ended")
    last = agent.request("GET", "/api/v1/state")[1]["last_event"]
    prior = read_events(agent, last - owner["cursor"], last=owner["cursor"])
    assert [
        data["generation"]
        for _, kind, data in prior
        if kind == "call" and data.get("ended")
    ] == [owner["generation"]]
    write_capture(agent, ident="d" * 32, request=29)
    next_call = ring(agent, broker)
    status, successor = open_am(agent, next_call)
    assert status == 200 and next_call != call_id
    assert successor["generation"] > owner["generation"]
    assert successor["owner_id"] != owner["owner_id"]
    assert command(agent, owner, "close") == (409, {"error": "no_session"})
    agent.wait(lambda: snapshot(agent, successor)["state"] == "offered")
    assert command(agent, successor, "close")[0] == 200
    agent.wait(lambda: snapshot(agent, successor)["state"] == "ended")
    assert not broker.frames()


def test_call_transport_loss_does_not_claim_incoming_call_ended(am_station):
    agent, broker = am_station
    write_capture(agent)
    call_id = ring(agent, broker)
    status, owner = open_am(agent, call_id)
    assert status == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "offered")
    (agent.base / "drop-answer").touch()
    assert command(agent, owner, "answer", sdp=SDP)[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "failed")
    last = agent.request("GET", "/api/v1/state")[1]["last_event"]
    prior = read_events(agent, last - owner["cursor"], last=owner["cursor"])
    assert not any(kind == "call" and data.get("ended") for _, kind, data in prior)
    observed(broker, RING)
    agent.wait(lambda: agent.request("GET", "/api/v1/state")[1]["last_event"] > last)
    after = agent.request("GET", "/api/v1/state")[1]["last_event"]
    replay = read_events(agent, after - last, last=last)
    assert not any(kind == "call" for _, kind, _ in replay)
    assert not broker.frames()


@pytest.mark.parametrize(
    "conflict", ["replacement", "new_instance", "duplicate_ring", "idle"]
)
def test_capture_cannot_be_reassigned_after_observed_ring(am_station, conflict):
    agent, broker = am_station
    write_capture(agent, request=0, target_confirmed=False)
    call_id = ring(agent, broker)
    assert open_am(agent, call_id)[0] == 409
    if conflict == "replacement":
        write_capture(agent, ident="c" * 32)
    elif conflict == "new_instance":
        write_capture(agent, instance="c" * 32)
    elif conflict == "duplicate_ring":
        before = agent.request("GET", "/api/v1/state")[1]["last_event"]
        observed(broker, RING)
        agent.wait(
            lambda: agent.request("GET", "/api/v1/state")[1]["last_event"] > before
        )
        write_capture(agent)
    else:
        before = agent.request("GET", "/api/v1/state")[1]["last_event"]
        observed(broker, "*#8**35*0*0*0##")
        agent.wait(
            lambda: agent.request("GET", "/api/v1/state")[1]["last_event"] > before
        )
        write_capture(agent)
    assert open_am(agent, call_id)[0] == 409
    if conflict == "replacement":
        write_capture(agent)
        assert open_am(agent, call_id)[0] == 409
    assert not requests(agent) and not broker.frames()


@pytest.mark.parametrize(
    "target",
    [
        {"entrance": "20"},
        {"entrance": "20", "target_confirmed": "true"},
        {"entrance": "20", "target_confirmed": 1},
        {"entrance": "20", "target_confirmed": False},
        {"entrance": "", "target_confirmed": True},
        {"entrance": "21", "target_confirmed": True},
    ],
)
def test_capture_requires_explicit_consistent_native_target_confirmation(
    am_station, target
):
    agent, broker = am_station
    write_capture(agent)
    path = agent.base / "local-am-capture"
    marker = json.loads(path.read_text())
    marker.pop("target_confirmed")
    marker.update(target)
    path.write_text(json.dumps(marker))
    call_id = ring(agent, broker)
    assert open_am(agent, call_id) == (409, {"error": "no_call"})
    assert not requests(agent) and not broker.frames()


@pytest.mark.parametrize("failure", ["wrong_owner", "foreign_signalling", "disconnect"])
def test_call_owner_retires_on_identity_or_transport_loss(am_station, failure):
    agent, broker = am_station
    status, owner = open_am(agent)
    assert status == 200
    agent.wait(lambda: bool(requests(agent)))
    if failure == "wrong_owner":
        (agent.base / "foreign-event").touch()
        assert command(agent, owner, "offer", sdp=SDP)[0] == 200
    elif failure == "foreign_signalling":
        broker.publish(
            "webrtc.setRemoteSdp", {"id": "foreign", "sdp": SDP, "type": "offer"}
        )
    else:
        disconnect_broker(broker)
    agent.wait(lambda: snapshot(agent, owner)["state"] in ("ended", "failed"))
    assert not (agent.base / "local-rtc-owner").exists()
    assert not broker.frames()


@pytest.mark.parametrize("unit", ["20", "21", "20#2"])
def test_a_view_names_its_outdoor_unit(am_station, unit):
    agent, broker = am_station
    status, owner = open_am(agent, entrance=unit)
    assert status == 200 and owner["role"] == "offerer"
    agent.wait(lambda: requests(agent))
    assert (requests(agent)[0]["mode"], requests(agent)[0]["entrance"]) == (
        "view",
        unit,
    )
    assert command(agent, owner, "close")[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ended")
    assert not broker.frames()


def test_a_session_and_a_display_restart_exclude_each_other(am_station):
    agent, _broker = am_station
    lock = agent.base / "restart.lock"
    with lock.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert open_am(agent) == (409, {"error": "station_busy"})
    assert not requests(agent)
    status, owner = open_am(agent)
    assert status == 200
    with lock.open("a") as other, pytest.raises(BlockingIOError):
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert command(agent, owner, "close")[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ended")
    with lock.open("a") as free:
        fcntl.flock(free, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_what_names_no_outdoor_unit_opens_nothing(am_station):
    agent, broker = am_station
    for refused in (
        "",
        "0",
        "2",
        "11",
        "2a",
        "20#",
        "#20",
        "20##2",
        "20 ",
        "../20",
        "20/..",
        "2" * 16,
        20,
        None,
    ):
        assert open_am(agent, entrance=refused) == (400, {"error": "invalid_request"})
    code, _ = agent.request(
        "POST", "/api/v1/local-sessions", {"backend": "original_am", "mode": "view"}
    )
    assert code == 400
    assert not requests(agent) and not broker.frames()
    assert not (agent.base / "local-rtc-owner").exists()


@pytest.mark.parametrize(
    ("unit", "ring_frame"),
    # The ring's fourth field is the station's, never the calling unit.
    [("20", RING), ("21", RING), ("20#2", RING), ("21", "*8*1#1#4#22*11##")],
)
def test_a_ring_of_any_unit_is_answered_as_that_unit_only(am_station, unit, ring_frame):
    agent, broker = am_station
    write_capture(agent, entrance=unit)
    before = agent.request("GET", "/api/v1/state")[1]["last_event"]
    call_id = ring(agent, broker, unit, ring_frame)
    # ring, call, caller, then the caller's readiness once the capture is bound.
    agent.wait(
        lambda: agent.request("GET", "/api/v1/state")[1]["last_event"] >= before + 4
    )
    events = read_events(agent, 4, last=before)
    assert [data for _, kind, data in events if kind == "call"][-1] == {
        "generation": 1,
        "entrance": unit,
        "ready": True,
    }
    # The ring is this unit's: no other unit, known or not, takes it.
    for other in ("20" if unit != "20" else "21", "22", "0", ""):
        code, reply = open_am(agent, call_id, entrance=other)
        assert (code, reply) in (
            (409, {"error": "no_call"}),
            (400, {"error": "invalid_request"}),
        )
    assert not requests(agent)
    status, owner = open_am(agent, call_id, entrance=unit)
    assert status == 200 and owner["role"] == "answerer"
    agent.wait(lambda: requests(agent))
    assert (requests(agent)[0]["mode"], requests(agent)[0]["entrance"]) == (
        "call",
        unit,
    )
    assert command(agent, owner, "close")[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ended")
    assert not broker.frames()


def test_the_original_capture_and_the_bus_must_name_the_same_unit(am_station):
    agent, broker = am_station
    write_capture(agent, entrance="20")
    call_id = ring(agent, broker, "21")
    for entrance in ("20", "21"):
        assert open_am(agent, call_id, entrance=entrance) == (
            409,
            {"error": "no_call"},
        )
    assert not requests(agent) and not broker.frames()


@pytest.mark.parametrize("caller", ["11", "2a", "", "2" * 16, "20#", "0", "2"])
def test_a_caller_that_is_no_outdoor_unit_starts_no_call(am_station, caller):
    agent, broker = am_station
    write_capture(agent)
    before = agent.request("GET", "/api/v1/state")[1]["last_event"]
    observed(broker, RING)
    observed(broker, f"*8*9#1#4*{caller}##")
    agent.wait(
        lambda: agent.request("GET", "/api/v1/state")[1]["last_event"] >= before + 2
    )
    events = read_events(
        agent,
        agent.request("GET", "/api/v1/state")[1]["last_event"] - before,
        last=before,
    )
    assert not any(kind == "call" and data.get("ready") for _, kind, data in events)
    call_id = next(data["call_id"] for _, kind, data in events if kind == "call")
    assert open_am(agent, call_id) == (409, {"error": "no_call"})
    assert not requests(agent) and not broker.frames()


def test_a_ring_dispatches_one_call_generation_until_idle(am_station):
    """A repeated ring notification stays the same call; idle ends it."""
    agent, broker = am_station
    write_capture(agent)
    observed(broker, RING)
    observed(broker, RING)  # duplicate notification
    observed(broker, "*8*9#1#4*20##")
    observed(broker, "*#8**35*0*0*0##")
    agent.wait(lambda: agent.request("GET", "/api/v1/state")[1]["last_event"] >= 7)
    ready = []
    events = read_events(agent, 7, last=0, ready=ready)
    assert [kind for _, kind, _ in events] == [
        "frame",
        "call",
        "frame",
        "frame",
        "call",
        "frame",
        "call",
    ]
    assert events[1][2] == {
        "generation": 1,
        "recipient": "ha",
        "call_id": f"{ready[0][1]['epoch']}-{events[0][0]}",
        # The station address the ring named.
        "station": "11",
    }
    assert events[4][2] == {"generation": 1, "entrance": "20", "ready": True}
    assert events[6][2] == {"generation": 1, "ended": True}
    assert not broker.frames()


def test_a_ring_after_a_refused_caller_is_dispatched_with_its_unit(am_station):
    """What names no outdoor unit ends the ring; the next ring binds anew."""
    agent, broker = am_station

    def last():
        return agent.request("GET", "/api/v1/state")[1]["last_event"]

    write_capture(agent, entrance="21")
    observed(broker, RING)
    observed(broker, "*8*9#5#4*20##")
    agent.wait(lambda: last() >= 3)
    write_capture(agent, "d" * 32, entrance="21")
    observed(broker, RING)
    observed(broker, "*8*9#1#4*21##")
    agent.wait(lambda: last() >= 6)
    events = read_events(agent, last(), last=0)
    ready = [data for _, kind, data in events if kind == "call" and "ready" in data]
    assert ready == [{"generation": 1, "entrance": "21", "ready": True}]
    # A second unit's caller frame in the same ring names nothing anew.
    before = last()
    observed(broker, "*8*9#1#4*20##")
    observed(broker, "*#8**35*0*0*0##")
    agent.wait(lambda: last() >= before + 2)
    later = read_events(agent, last() - before, last=before)
    assert not [d for _, kind, d in later if kind == "call" and "ready" in d]


def test_picture_needs_current_ready_video_owner(am_station):
    agent, broker = am_station
    assert (
        "camera_picture_v1"
        in agent.request("GET", "/api/v1/capabilities")[1]["features"]
    )
    status, owner = open_am(agent)
    assert status == 200
    assert command(agent, owner, "picture") == (409, {"error": "media_busy"})
    assert command(agent, owner, "offer", sdp=SDP)[0] == 200
    agent.wait(lambda: snapshot(agent, owner)["state"] == "ready")
    assert (
        command(agent, owner, "picture", generation=owner["generation"] + 1)[0] == 409
    )
    assert command(agent, owner, "luma") == (200, {"ok": True, "luma": None})
    lease = agent.base / "local-am-owner"
    sample = agent.base / "picture-luma.json"
    for path in (lease, sample):
        path.touch(mode=0o600)
    lease.write_text(json.dumps({**owner, "native_capture_id": "b" * 32}))
    for capture, expected in (("a", None), ("b", 370000)):
        sample.write_text(
            json.dumps({"native_capture_id": capture * 32, "luma": 370000})
        )
        assert command(agent, owner, "luma") == (200, {"ok": True, "luma": expected})
    assert command(agent, owner, "luma", generation=owner["generation"] + 1)[0] == 409
    lease.unlink()
    sample.unlink()
    for invalid in (
        {"control": "brightness"},
        {"value": 20},
        {"control": "other", "value": 10},
        {"control": "contrast", "value": True},
        {"control": "brightness", "value": 21},
    ):
        assert command(agent, owner, "picture", **invalid)[0] == 400
    assert command(agent, owner, "close")[0] == 200
    assert command(agent, owner, "picture")[0] == 409
    assert not broker.frames()
