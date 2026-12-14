"""Forward streams with bounded idle waits and explicit socket ownership."""

import asyncio

from .config import BUFFER_SIZE

IO_TIMEOUT = 30


async def send(writer, data):
    writer.write(data)
    await asyncio.wait_for(writer.drain(), IO_TIMEOUT)


async def close_writer(writer):
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), 2)
    except (OSError, TimeoutError):
        transport = writer.transport
        transport.abort()


async def tunnel_data(reader, writer, observe, remaining=None, half_close=False):
    """Relay until EOF or until the exact requested byte count was sent."""
    while remaining is None or remaining > 0:
        size = BUFFER_SIZE if remaining is None else min(remaining, BUFFER_SIZE)
        data = await asyncio.wait_for(reader.read(size), IO_TIMEOUT)
        if not data:
            if remaining is not None:
                raise asyncio.IncompleteReadError(data, remaining)
            if half_close and writer.can_write_eof():
                writer.write_eof()
            return
        observe(data)
        await send(writer, data)
        if remaining is not None:
            remaining -= len(data)


async def relay_connect(client_reader, client_writer, remote_reader, remote_writer, upload, download):
    """Relay CONNECT in both directions; stop the peer task on failure."""
    tasks = (
        asyncio.create_task(tunnel_data(client_reader, remote_writer, upload, half_close=True)),
        asyncio.create_task(tunnel_data(remote_reader, client_writer, download, half_close=True)),
    )
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
