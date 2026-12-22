"""Every SSH user names the same failure the same way."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import asyncssh
import pytest

from custom_components.bticino_c3x2 import agent_client, api, device_installer
from custom_components.bticino_c3x2.api import StationError

FAILURES = (
    (asyncssh.HostKeyNotVerifiable("changed"), "host_key_mismatch"),
    (asyncssh.PermissionDenied("denied"), "invalid_auth"),
    (asyncssh.ConnectionLost("lost"), "cannot_connect"),
    (ConnectionRefusedError(), "cannot_connect"),
    (TimeoutError(), "cannot_connect"),
)


@pytest.mark.parametrize(("error", "reason"), FAILURES)
def test_status_probe_and_installer_map_ssh_failures_alike(monkeypatch, error, reason):
    @asynccontextmanager
    async def connect(host, **options):
        raise error
        yield  # pragma: no cover

    async def options(hass, config):
        return {}

    async def job(function, *args):
        return function(*args)

    monkeypatch.setattr(api.asyncssh, "connect", connect)
    monkeypatch.setattr(api, "connection_options", options)
    monkeypatch.setattr(api, "agent_script", lambda: "")
    monkeypatch.setattr(device_installer, "connection_options", options)
    hass = SimpleNamespace(async_add_executor_job=job)
    config = {"host": "192.0.2.1", "agent_token": "t" * 32, "agent_tls_psk": "a" * 64}
    assert api.ssh_failure(error).args == (reason,)

    async def probe():
        with pytest.raises(StationError) as probed:
            await api.ssh_status(hass, config)
        with pytest.raises(StationError) as deployed:
            await device_installer._deploy(
                hass, config, "00:11:22:33:44:55", "0", {}, b"", []
            )
        return str(probed.value), str(deployed.value)

    assert asyncio.run(probe()) == (reason, reason)


def test_probe_exit_codes_have_one_table():
    # The agent's /status and the SSH probe read the same table.
    assert api.PROBE_ERRORS is agent_client.PROBE_ERRORS
    assert not hasattr(device_installer, "PROBE_ERRORS")


def test_only_the_pinned_host_key_is_accepted():
    """A host that shows another key than the stored one gets no login."""

    class Station(asyncssh.SSHServer):
        def begin_auth(self, username):
            return True

        def password_auth_supported(self):
            return True

        def validate_password(self, username, password):
            logins.append(username)
            return True

    async def job(function, *args):
        return function(*args)

    async def run():
        own = asyncssh.generate_private_key("ssh-ed25519")
        other = asyncssh.generate_private_key("ssh-ed25519")
        server = await asyncssh.create_server(
            Station,
            "127.0.0.1",
            0,
            server_host_keys=[own],
            process_factory=lambda process: process.exit(1),
        )
        config = {
            "host": "127.0.0.1",
            "port": server.sockets[0].getsockname()[1],
            "username": "root",
            "password": "test",
        }
        hass = SimpleNamespace(async_add_executor_job=job)
        try:
            pinned = other.export_public_key().decode()
            with pytest.raises(StationError, match="host_key_mismatch"):
                await api.ssh_status(hass, config | {"host_key": pinned})
            assert logins == []
            # The stored key itself: the login goes through to the probe.
            pinned = own.export_public_key().decode()
            with pytest.raises(StationError) as probe:
                await api.ssh_status(hass, config | {"host_key": pinned})
            assert str(probe.value) != "host_key_mismatch" and logins == ["root"]
        finally:
            server.close()
            await server.wait_closed()

    logins = []
    asyncio.run(run())
