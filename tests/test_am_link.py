"""Private AM transport with real credential checks and an inherited test link.

Only socket creation/connect is substituted in the compiled fixture, because
this sandbox disallows Unix listeners. Production has no test-FD option.
SO_PEERCRED, marker validation, JSON scope and packet relay are real code.
"""

import json
import os
import socket
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OWNER = {"owner_id": "a" * 32, "epoch": "b" * 32, "generation": 9}
INSTANCE = "c" * 32


@pytest.fixture(scope="module")
def link_binary(tmp_path_factory):
    temporary = tmp_path_factory.mktemp("am-link-build")
    source = temporary / "test_link.c"
    source.write_text(
        r"""
#define _GNU_SOURCE
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

static int fixture_socket(int domain, int type, int protocol)
{
    assert(domain == AF_UNIX && (type & SOCK_SEQPACKET) == SOCK_SEQPACKET && protocol == 0);
    return dup(atoi(getenv("TEST_AM_FD")));
}
static int fixture_connect(int fd, const struct sockaddr *address, socklen_t size)
{
    const struct sockaddr_un *local = (const struct sockaddr_un *)address;
    const char *expected = getenv("TEST_AM_ADDRESS");
    assert(fd >= 0 && size > 1 && local->sun_family == AF_UNIX && !local->sun_path[0]);
    assert(strcmp(local->sun_path + 1, expected) == 0);
    return 0;
}
#define socket fixture_socket
#define connect fixture_connect
"""
        + f'#include "{ROOT / "native_agent/call/am_link.c"}"\n'
    )
    binary = temporary / "test-am-link"
    subprocess.run(
        [
            "cc",
            "-std=c11",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic",
            "-o",
            str(binary),
            str(source),
            str(ROOT / "native_agent/src/json.c"),
            str(ROOT / "native_agent/src/private_files.c"),
        ],
        check=True,
    )
    return binary


def send(sock, data):
    sock.send(json.dumps(data).encode())


def receive(sock):
    return json.loads(sock.recv(98305))


@pytest.fixture
def link(link_binary, tmp_path):
    tmp_path.chmod(0o700)
    marker = tmp_path / "local-am-ready"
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
    parent, child = socket.socketpair(type=socket.SOCK_SEQPACKET)
    remote, transport = socket.socketpair(type=socket.SOCK_SEQPACKET)
    info = tmp_path.stat()
    env = {
        **os.environ,
        "TEST_AM_FD": str(transport.fileno()),
        "TEST_AM_ADDRESS": f"bticino-c3x2-am-{info.st_dev:x}-{info.st_ino:x}-agent",
    }
    process = subprocess.Popen(
        [str(link_binary)],
        stdin=child,
        pass_fds=(transport.fileno(),),
        env=env,
    )
    child.close()
    transport.close()
    parent.settimeout(3)
    remote.settimeout(3)
    init = {
        **OWNER,
        "command": "init",
        "backend": "original_am",
        "role": "offerer",
        "mode": "view",
        "entrance": "20",
        "base_dir": str(tmp_path),
        "module_id": "",
        "call_id": "",
        "native_capture_id": "",
        "what77_request_id": 0,
    }
    try:
        yield parent, remote, process, marker, init
    finally:
        parent.close()
        remote.close()
        if process.poll() is None:
            process.terminate()
        process.wait(3)


def opened():
    return {
        **OWNER,
        "event": "opened",
        "instance": INSTANCE,
        "backend": "original_am",
        "role": "offerer",
    }


def handshake(link):
    parent, remote, _, _, init = link
    send(parent, init)
    send(remote, {"event": "hello", "backend": "original_am", "instance": INSTANCE})
    assert receive(remote) == init
    message = opened()
    send(remote, message)
    assert receive(parent) == message


def test_private_transport_relays_original_operations_and_bound_events(link):
    parent, remote, process, _, _ = link
    handshake(link)
    for operation, event, fields in (
        ("offer", "answer", {"sdp": "v=0\r\n"}),
        ("ice", "ice", {"candidate": "candidate:host", "mline": 0}),
        ("accept", "accepted", {}),
        ("close", "ended", {}),
    ):
        request = {**OWNER, "command": operation, **fields}
        send(parent, request)
        assert receive(remote) == request
        response = {**OWNER, "instance": INSTANCE, "event": event, **fields}
        send(remote, response)
        assert receive(parent) == response
    assert process.wait(3) == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner_id", "d" * 32),
        ("epoch", "d" * 32),
        ("generation", 10),
        ("instance", "d" * 32),
        ("role", "answerer"),
        ("backend", "foreign"),
    ],
)
def test_handshake_rejects_foreign_context(link, field, value):
    parent, remote, process, _, init = link
    send(parent, init)
    send(remote, {"event": "hello", "backend": "original_am", "instance": INSTANCE})
    receive(remote)
    send(remote, {**opened(), field: value})
    result = receive(parent)
    assert result == {
        **OWNER,
        "event": "failed",
        "error": "call_service_handshake_failed",
    }
    assert process.wait(3) == 1


def test_marker_rotation_during_handshake_cannot_bind_old_am(link):
    parent, remote, process, marker, init = link
    send(parent, init)
    send(remote, {"event": "hello", "backend": "original_am", "instance": INSTANCE})
    receive(remote)
    data = json.loads(marker.read_text())
    marker.write_text(json.dumps({**data, "instance": "f" * 32}))
    send(remote, opened())
    assert receive(parent)["error"] == "call_service_handshake_failed"
    assert process.wait(3) == 1


def test_marker_pid_must_match_actual_socket_peer(link):
    parent, _, process, marker, init = link
    data = json.loads(marker.read_text())
    marker.write_text(json.dumps({**data, "pid": process.pid}))
    send(parent, init)
    assert receive(parent) == {
        **OWNER,
        "event": "failed",
        "error": "call_service_unavailable",
    }
    assert process.wait(3) == 1


@pytest.mark.parametrize("direction", ["command", "event"])
def test_late_foreign_owner_cannot_cross_authenticated_transport(link, direction):
    parent, remote, process, _, _ = link
    handshake(link)
    if direction == "command":
        send(parent, {**OWNER, "generation": 10, "command": "close"})
    else:
        send(
            remote,
            {**OWNER, "generation": 10, "instance": INSTANCE, "event": "accepted"},
        )
    assert receive(parent) == {
        **OWNER,
        "event": "failed",
        "error": "call_service_disconnected",
    }
    assert process.wait(3) == 1
