import asyncio

from .config import BUFFER_SIZE


async def tunnel_data(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter
):
    try:
        while True:
            data = await reader.read(BUFFER_SIZE)

            if not data:
                break

            writer.write(data)
            await writer.drain()

    except Exception:
        pass

    finally:
        writer.close()

        try:
            await writer.wait_closed()
        except Exception:
            pass