"""Async proxy orchestration, independent of the command-line interface."""

import asyncio
import hashlib
import time
from dataclasses import dataclass
from http import HTTPStatus
from typing import TextIO

from .cache import ResponseCache
from .exceptions import InvalidRequestError
from .http import parse_request
from .logger import get_logger
from .policy import ProxyAuth
from .records import record
from .tunnel import IO_TIMEOUT, close_writer, relay_connect, send, tunnel_data

logger = get_logger()


@dataclass
class ProxyOptions:
    auth: ProxyAuth | None = None
    cache: ResponseCache | None = None
    dump: TextIO | None = None
    audit: TextIO | None = None


async def _reply(writer, status):
    reason = HTTPStatus(status).phrase
    headers = ''
    body = (reason + '\n').encode('ascii')
    if status == 407:
        headers = 'Proxy-Authenticate: Basic realm="pROXY", charset="UTF-8"\r\n'
    length = f'Content-Length: {len(body)}\r\n'
    response = f'HTTP/1.1 {status} {reason}\r\nConnection: close\r\n{headers}{length}\r\n'
    try:
        await send(writer, response.encode('ascii') + body)
    except (OSError, TimeoutError):
        logger.debug('Could not send proxy error response', exc_info=True)


def _record(stream, kind, **fields):
    if stream is not None:
        try:
            record(stream, kind, **fields)
        except (OSError, ValueError):
            logger.warning('Could not write %s journal', kind)
            logger.debug('Journal error details', exc_info=True)


async def handle_client(client_reader, client_writer, options=None):
    """Process one HTTP request or CONNECT tunnel and close owned streams."""
    options = options if options is not None else ProxyOptions()
    request = None
    remote_writer = None
    started = False
    status = None
    phase = 'request'
    upload = download = 0
    cache_hit = False
    capture = None
    cache = options.cache

    def count_upload(data):
        nonlocal upload
        upload += len(data)

    def count_download(data):
        nonlocal started, capture, download
        started = True
        download += len(data)
        if capture is not None:
            if len(capture) + len(data) <= cache.max_response_size:
                capture.extend(data)
            else:
                capture = None

    try:
        header = await asyncio.wait_for(client_reader.readuntil(b'\r\n\r\n'), IO_TIMEOUT)
        request = parse_request(header)
        if options.auth is not None:
            if not options.auth.accepts(request.authorization):
                status = 407
                return
            _record(options.audit, 'proxy_auth', username=options.auth.username)

        outbound = b'' if request.method == 'CONNECT' else request.to_origin()
        phase = 'upstream'
        key = None
        if cache is not None:
            if request.cacheable:
                key = hashlib.sha256(outbound).digest()
                cached = cache.get(key)
                if cached is not None:
                    cache_hit = True
                    count_download(cached)
                    await send(client_writer, cached)
                    return
                capture = bytearray()
                generation = cache.generation
                origin_start = time.monotonic()
            elif request.method not in {'GET', 'HEAD', 'OPTIONS', 'TRACE', 'CONNECT'}:
                cache.clear()
        remote_reader, remote_writer = await asyncio.wait_for(
            asyncio.open_connection(request.host, request.port), IO_TIMEOUT,
        )
        if request.method == 'CONNECT':
            started = True
            await send(client_writer, b'HTTP/1.1 200 Connection Established\r\n\r\n')
            await relay_connect(client_reader, client_writer, remote_reader, remote_writer,
                                count_upload, count_download)
        else:
            count_upload(outbound)
            await send(remote_writer, outbound)
            phase = 'request'
            await tunnel_data(client_reader, remote_writer, count_upload, remaining=request.length)
            phase = 'upstream'
            await tunnel_data(remote_reader, client_writer, count_download)
            if not started:
                status = 502
            if key is not None and capture is not None:
                cache.store(key, bytes(capture), generation, time.monotonic() - origin_start)
    except InvalidRequestError as exc:
        status = exc.status
    except asyncio.LimitOverrunError:
        status = 431
    except asyncio.IncompleteReadError as exc:
        if exc.partial or remote_writer is not None:
            status = 400
    except asyncio.CancelledError:
        status = 503
        raise
    except TimeoutError:
        status = 408 if phase == 'request' else 504
    except OSError:
        status = 400 if phase == 'request' else 502
        logger.debug('Proxy socket error', exc_info=True)
    except Exception:
        status = 500
        logger.warning('Unexpected error while processing a proxy connection')
        logger.debug('Proxy error details', exc_info=True)
    finally:
        try:
            if status is not None and not started and status != 503:
                await _reply(client_writer, status)
        finally:
            if request is not None or status is not None:
                _record(options.dump, 'traffic', host=request.host if request else None,
                        port=request.port if request else None, upload=upload, download=download,
                        cache_hit=cache_hit, outcome=str(status) if status else 'relayed')
            if (cache is not None and request is not None
                    and request.method not in {'GET', 'HEAD', 'OPTIONS', 'TRACE', 'CONNECT'}
                    and remote_writer is not None):
                cache.clear()
            if remote_writer is not None:
                await asyncio.gather(close_writer(remote_writer), close_writer(client_writer))
            else:
                await close_writer(client_writer)


async def start_proxy(host: str, port: int, options=None):
    options = options if options is not None else ProxyOptions()

    async def on_client(reader, writer):
        await handle_client(reader, writer, options)

    server = await asyncio.start_server(on_client, host, port)
    logger.info('Proxy listening on %s:%d', host, port)
    async with server:
        await server.serve_forever()
