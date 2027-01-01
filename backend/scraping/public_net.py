"""The way to the internet for pages of sites that the owner added, and to nowhere else.

A page can name any address: this computer, the router, a machine of the home network, also
through a redirect, a frame, or a name of its own that leads there. So each connection is opened
here, to the address that was checked. The browser gets a proxy that knows only this way.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import struct
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

logger = logging.getLogger(__name__)

CONNECT_WITHIN_S = 15.0
_CHUNK = 65_536


async def _lookup(host: str) -> list[str]:
    """Its IPv4 addresses. One of IPv6 can be public and still belong to a machine at home."""
    found = await asyncio.get_running_loop().getaddrinfo(
        host, None, family=socket.AF_INET, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(entry[4][0]) for entry in found))


async def public_address(host: str) -> str:
    """An address of this host on the internet. Raises ``OSError`` when it has none, or also one
    on this computer or a private network: a name that leads there is no employer's."""
    try:
        addresses = [ipaddress.IPv4Address(text) for text in await _lookup(host)]
    except (UnicodeError, ValueError) as exc:
        raise OSError(f"{host} is no host name") from exc
    if not addresses or not all(at.is_global and not at.is_multicast for at in addresses):
        raise OSError(f"{host} is not on the internet")
    return str(addresses[0])


async def _open(address: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection(address, port)


async def _connect(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    async with asyncio.timeout(CONNECT_WITHIN_S):
        return await _open(await public_address(host), port)


async def _pass_on(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with suppress(OSError):
        while data := await reader.read(_CHUNK):
            writer.write(data)
            await writer.drain()
    writer.close()


async def _asked_for(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> tuple[str, int]:
    """The host and the port that a SOCKS5 client asks for (RFC 1928)."""
    _version, methods = await reader.readexactly(2)
    await reader.readexactly(methods)
    writer.write(b"\x05\x00")  # no password
    _version, command, _, kind = await reader.readexactly(4)
    if kind == 3:
        host = (await reader.readexactly((await reader.readexactly(1))[0])).decode("ascii")
    else:
        host = str(ipaddress.ip_address(await reader.readexactly(16 if kind == 4 else 4)))
    (port,) = struct.unpack("!H", await reader.readexactly(2))
    if command != 1:
        raise OSError("only connections are passed on")
    return host, port


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    there: asyncio.StreamWriter | None = None
    try:
        try:
            host, port = await _asked_for(reader, writer)
            answers, there = await _connect(host, port)
        except (OSError, TimeoutError, UnicodeError) as exc:
            logger.info("Not connected: %s", exc)
            writer.write(b"\x05\x04\x00\x01" + bytes(6))  # host unreachable
            await writer.drain()
            return
        writer.write(b"\x05\x00\x00\x01" + bytes(6))
        await asyncio.gather(_pass_on(reader, there), _pass_on(answers, writer))
    except (OSError, asyncio.IncompleteReadError):
        pass  # the browser went away
    finally:
        for end in (writer, there):
            if end is not None:
                end.close()


@asynccontextmanager
async def proxy() -> AsyncIterator[str]:
    """The address of a proxy for one browser, as long as it is needed."""
    server = await asyncio.start_server(_serve, "127.0.0.1", 0)
    try:
        yield f"socks5://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()
