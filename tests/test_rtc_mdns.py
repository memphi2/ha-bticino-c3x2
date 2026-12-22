"""Feed a DNS-SD reply to aioice without opening a socket."""

import asyncio
import struct

import dns.rdata
import dns.rdatatype as types
from aioice.mdns import MDNS_RDCLASS, MDnsProtocol

from custom_components.bticino_c3x2 import door_rtc


def test_first_mdns_reply_needs_no_loop_imports(monkeypatch):
    # Other tests may already have populated dnspython's record cache.
    monkeypatch.setattr(dns.rdata, "_rdata_classes", {})
    original = dns.rdata.import_module
    imports = []

    def track(name):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            imports.append(name)
        return original(name)

    monkeypatch.setattr(dns.rdata, "import_module", track)

    def record(kind, payload, cls=MDNS_RDCLASS):
        return (
            b"\x04test\x05local\0"
            + struct.pack("!HHIH", kind, cls, 120, len(payload))
            + payload
        )

    packet = (
        struct.pack("!6H", 0, 0x8400, 0, 1, 0, 4)
        + record(types.PTR, b"\x04unit\x05local\0", 1)
        + record(types.TXT, b"\x03a=b")
        + record(types.SRV, struct.pack("!HHH", 0, 0, 80) + b"\x04test\x05local\0")
        + record(types.A, bytes((192, 0, 2, 1)))
        + record(types.AAAA, bytes(16))
    )

    async def receive():
        MDnsProtocol().datagram_received(packet, ("192.0.2.1", 5353))
        assert {"dns.rdtypes.IN.PTR", "dns.rdtypes.ANY.TXT"} <= set(imports)
        dns.rdata._rdata_classes.clear()
        imports.clear()
        await asyncio.to_thread(door_rtc._prepare_mdns)
        MDnsProtocol().datagram_received(packet, ("192.0.2.1", 5353))
        assert not imports, imports

    asyncio.run(receive())
