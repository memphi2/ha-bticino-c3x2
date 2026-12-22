"""Exercise the actual panel listener without starting a compositor."""

import array
import fcntl
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory


def check(command, message, expected):
    with TemporaryDirectory() as directory:
        path = Path(directory, "open.sock")
        with subprocess.Popen(
            [*command, "--listen-guarded", directory], stdin=subprocess.PIPE
        ) as process:
            try:
                deadline = time.monotonic() + 5
                while not path.is_socket():
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("Listener did not start")
                    time.sleep(0.01)
                if message in (b"po", b"px"):
                    process.stdin.write(message)
                    process.stdin.flush()
                elif message is None:
                    process.stdin.close()
                else:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
                        sender.sendto(message, str(path))
                if process.wait(timeout=5) != expected or path.exists():
                    raise RuntimeError("Incorrect listener result or leftover socket")
            finally:
                if process.poll() is None:
                    process.kill()


def check_standby(command):
    with TemporaryDirectory() as directory:
        marker = Path(directory, "active")
        launch = [*command, "--live", str(marker)]
        for occupied in (False, True):
            with marker.open("a") as lock:
                if occupied:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    marker.unlink()
                result = subprocess.run(launch, timeout=5, check=False)
                if result.returncode != 9:
                    raise RuntimeError("Started without exclusive standby protection")


def check_attach(command):
    """The replacement channel passes fresh pipes and waits for window exit."""
    with (
        TemporaryDirectory() as directory,
        socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener,
    ):
        listener.bind(str(Path(directory, "window.sock")))
        listener.listen()
        listener.settimeout(4)
        with subprocess.Popen(
            [*command, "--attach", directory],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as process:
            try:
                connection, _ = listener.accept()
                with connection:
                    fds = array.array("i")
                    _, control, _, _ = connection.recvmsg(
                        1, socket.CMSG_SPACE(2 * fds.itemsize)
                    )
                    fds.frombytes(control[0][2])
                    incoming, outgoing = fds
                    with (
                        os.fdopen(incoming, "rb") as reader,
                        os.fdopen(outgoing, "wb") as writer,
                    ):
                        process.stdin.write(b"snapshot\n")
                        process.stdin.flush()
                        if reader.readline() != b"snapshot\n":
                            raise RuntimeError("Missing new snapshot")
                        writer.write(b"READY\n")
                    connection.send(bytes([16]))
                if process.wait(timeout=4) != 16 or process.stdout.read() != b"READY\n":
                    raise RuntimeError("Incorrect reconnect result")
            finally:
                if process.poll() is None:
                    process.kill()


if __name__ == "__main__":
    manifest = (
        Path(__file__).resolve().parents[1]
        / "custom_components/bticino_c3x2/manifest.json"
    )
    version = json.loads(manifest.read_text())["version"]
    identity = subprocess.check_output(
        [*sys.argv[1:], "--version"], text=True, timeout=5
    )
    if identity.strip() != f"BTicino-C3X2-Panel/{version}":
        raise RuntimeError("Panel version differs from the integration")
    check_standby(sys.argv[1:])
    check_attach(sys.argv[1:])
    for message in (
        b"al",
        b"sh",
        b"alx",
        b"ope",
        b"open\x00",
        b"close",
        b"po",
        b"px",
        None,
    ):
        check(sys.argv[1:], message, 9 if message in (b"sh", b"al", b"po") else 2)
