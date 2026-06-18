import asyncio

from .logger import get_logger
from .tunnel import tunnel_data

logger = get_logger()


async def handle_client(client_reader: asyncio.StreamReader,client_writer: asyncio.StreamWriter):
    client_peer = client_writer.get_extra_info("peername")

    try:
        header_data = await client_reader.readuntil(b"\r\n\r\n")

    except Exception as e:
        logger.error(f"Ошибка чтения заголовков от {client_peer}: {e}")

        client_writer.close()

        try:
            await client_writer.wait_closed()
        except Exception:
            pass

        return

    header_text = header_data.decode("utf-8",errors="ignore")

    lines = header_text.split("\r\n")

    if not lines or not lines[0]:
        client_writer.close()

        try:
            await client_writer.wait_closed()
        except Exception:
            pass

        return

    try:
        method, url, protocol = lines[0].split()

    except ValueError:
        logger.warning(f"Некорректный запрос от {client_peer}: {lines[0]}")

        client_writer.close()

        try:
            await client_writer.wait_closed()
        except Exception:
            pass

        return

    logger.info(f"{client_peer}: {method} {url}")

    if method.upper() == "CONNECT":

        try:
            host, port_str = url.split(":")
            port = int(port_str)

        except ValueError:
            host = url
            port = 443

        try:
            remote_reader, remote_writer = (
                await asyncio.open_connection(host,port))

            client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")

            await client_writer.drain()

            await asyncio.gather(
                tunnel_data(client_reader,remote_writer),
                tunnel_data(remote_reader,client_writer)
            )

        except Exception as e:

            logger.error(f"Ошибка соединения с {host}:{port}: {e}")

            if not client_writer.is_closing():
                client_writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")

                await client_writer.drain()

            client_writer.close()

            try:
                await client_writer.wait_closed()
            except Exception:
                pass

    else:

        clean_url = url

        if clean_url.startswith("http://"):
            clean_url = clean_url[7:]

        path_parts = clean_url.split("/",1)

        host_port = path_parts[0]

        if ":" in host_port:
            host, port_str = host_port.split(":")
            port = int(port_str)

        else:
            host = host_port
            port = 80

        try:

            remote_reader, remote_writer = (
                await asyncio.open_connection(host,port))

            remote_writer.write(header_data)

            await remote_writer.drain()

            await asyncio.gather(tunnel_data(client_reader,remote_writer),
                tunnel_data(remote_reader,client_writer))

        except Exception as e:

            logger.error(f"Ошибка соединения с {host}:{port}: {e}")

            if not client_writer.is_closing():

                client_writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")

                await client_writer.drain()

            client_writer.close()

            try:
                await client_writer.wait_closed()
            except Exception:
                pass


async def start_proxy(host: str,port: int):
    server = await asyncio.start_server(handle_client,host,port)

    logger.info(f"Прокси-сервер запущен на {host}:{port}")

    async with server:
        await server.serve_forever()