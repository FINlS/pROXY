import asyncio
import base64
import io
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from proxy.cache import ResponseCache
from proxy.policy import ProxyAuth
from proxy.server import ProxyOptions, handle_client, start_proxy
from proxy.tunnel import close_writer


GET = b'GET http://example.test/ HTTP/1.1\r\n\r\n'
CONNECT = b'CONNECT example.test:443 HTTP/1.1\r\n\r\n'
PUBLIC = b'HTTP/1.1 200 OK\r\nCache-Control: public, max-age=20\r\nContent-Length: 2\r\n\r\nok'


def reader(header=GET, *chunks):
    stream = AsyncMock(spec=asyncio.StreamReader)
    stream.readuntil.return_value = header
    stream.read.side_effect = [*chunks, b'']
    return stream


def writer():
    stream = Mock(spec=asyncio.StreamWriter)
    stream.drain = AsyncMock()
    stream.wait_closed = AsyncMock()
    stream.can_write_eof.return_value = True
    return stream


def written(stream):
    return b''.join(call.args[0] for call in stream.write.call_args_list)


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_forwards_origin_form_and_exact_body(self):
        client_read = reader(
            b'POST http://example.test:8080/path?q=1 HTTP/1.1\r\nContent-Length: 3\r\n'
            b'Proxy-Authorization: Basic secret\r\n\r\n', b'abc', b'not part of request',
        )
        client, remote = writer(), writer()
        with patch('proxy.server.asyncio.open_connection', return_value=(reader(GET, PUBLIC), remote)) as connect:
            await handle_client(client_read, client)
        connect.assert_awaited_once_with('example.test', 8080)
        client_read.read.assert_awaited_once_with(3)
        self.assertIn(b'POST /path?q=1 HTTP/1.1\r\nHost: example.test:8080', written(remote))
        self.assertNotIn(b'secret', written(remote))
        self.assertTrue(written(remote).endswith(b'\r\n\r\nabc'))
        self.assertEqual(written(client), PUBLIC)
        client.close.assert_called_once()
        remote.close.assert_called_once()

    async def test_auth_denies_then_audits_without_forwarding_proxy_credentials(self):
        audit, dump = io.StringIO(), io.StringIO()
        options = ProxyOptions(auth=ProxyAuth('test:fake-password'), dump=dump, audit=audit)
        denied, accepted, remote = writer(), writer(), writer()
        token = base64.b64encode(b'test:fake-password')
        authenticated = GET[:-2] + b'Proxy-Authorization: Basic ' + token + b'\r\n\r\n'
        with patch('proxy.server.asyncio.open_connection', return_value=(reader(GET, PUBLIC), remote)) as connect:
            await handle_client(reader(), denied, options)
            connect.assert_not_awaited()
            await handle_client(reader(authenticated), accepted, options)
            connect.assert_awaited_once_with('example.test', 80)
        self.assertIn(b'407 Proxy Authentication Required', written(denied))
        self.assertIn(b'Proxy-Authenticate: Basic', written(denied))
        self.assertNotIn(token, written(remote))
        auth = json.loads(audit.getvalue())
        self.assertEqual(set(auth), {'kind', 'username', 'time'})
        self.assertEqual(auth['username'], 'test')
        rejected, relayed = map(json.loads, dump.getvalue().splitlines())
        self.assertEqual(rejected['outcome'], '407')
        self.assertEqual(relayed['upload'], len(written(remote)))
        self.assertEqual(relayed['download'], len(PUBLIC))

    async def test_cache_hit_and_private_request_bypass(self):
        dump = io.StringIO()
        options = ProxyOptions(cache=ResponseCache(), dump=dump)
        first, second, private = writer(), writer(), writer()
        upstream = [(reader(GET, PUBLIC), writer()), (reader(GET, PUBLIC), writer())]
        with patch('proxy.server.asyncio.open_connection', side_effect=upstream) as connect:
            await handle_client(reader(), first, options)
            await handle_client(reader(), second, options)
            await handle_client(reader(GET[:-2] + b'Cookie: session=test\r\n\r\n'), private, options)
        self.assertEqual(connect.await_count, 2)
        self.assertIn(b'Age:', written(second))
        self.assertEqual([json.loads(line)['cache_hit'] for line in dump.getvalue().splitlines()],
                         [False, True, False])

    async def test_connect_relays_two_opaque_streams_and_half_closes(self):
        client, remote = writer(), writer()
        with patch('proxy.server.asyncio.open_connection', return_value=(reader(GET, b'from-site'), remote)) as connect:
            await handle_client(reader(CONNECT, b'from-client'), client)
        connect.assert_awaited_once_with('example.test', 443)
        self.assertEqual(written(remote), b'from-client')
        self.assertEqual(written(client), b'HTTP/1.1 200 Connection Established\r\n\r\nfrom-site')
        client.write_eof.assert_called_once()
        remote.write_eof.assert_called_once()

    async def test_connect_error_after_handshake_is_not_injected_into_tunnel(self):
        upstream = reader()
        upstream.read.side_effect = OSError('connection reset')
        client, remote = writer(), writer()
        with patch('proxy.server.asyncio.open_connection', return_value=(upstream, remote)):
            await handle_client(reader(CONNECT), client)
        self.assertEqual(written(client), b'HTTP/1.1 200 Connection Established\r\n\r\n')
        remote.close.assert_called_once()

    async def test_invalid_header_and_read_errors(self):
        cases = [
            (None, b'400 Bad Request'),
            (asyncio.LimitOverrunError('header too long', 40), b'431 Request Header Fields Too Large'),
            (asyncio.IncompleteReadError(b'GET ', None), b'400 Bad Request'),
            (TimeoutError(), b'408 Request Timeout'),
            (asyncio.IncompleteReadError(b'', None), b''),
        ]
        with patch('proxy.server.asyncio.open_connection') as connect:
            for exc, expected in cases:
                with self.subTest(expected=expected):
                    request, client = reader(b'invalid\r\n\r\n'), writer()
                    request.readuntil.side_effect = exc
                    await handle_client(request, client)
                    if expected:
                        self.assertIn(expected, written(client))
                    else:
                        self.assertEqual(written(client), b'')
                    client.close.assert_called_once()
            connect.assert_not_awaited()

    async def test_gateway_error_and_truncated_upload(self):
        for error, expected in [(OSError(), b'502 Bad Gateway'), (TimeoutError(), b'504 Gateway Timeout')]:
            with self.subTest(expected=expected), patch('proxy.server.asyncio.open_connection', side_effect=error):
                client = writer()
                await handle_client(reader(CONNECT), client)
                self.assertIn(expected, written(client))
        client, remote = writer(), writer()
        post = b'POST / HTTP/1.1\r\nHost: example.test\r\nContent-Length: 4\r\n\r\n'
        with patch('proxy.server.asyncio.open_connection', return_value=(reader(), remote)):
            await handle_client(reader(post, b'x'), client, ProxyOptions(cache=ResponseCache()))
        self.assertIn(b'400 Bad Request', written(client))
        remote.close.assert_called_once()

    async def test_socket_close_error_aborts_transport(self):
        stream = writer()
        stream.transport = Mock()
        stream.wait_closed.side_effect = OSError('socket closed')
        await close_writer(stream)
        stream.transport.abort.assert_called_once()

    async def test_start_proxy_binds_and_uses_shared_options(self):
        options = ProxyOptions()
        network = AsyncMock()
        with patch('proxy.server.asyncio.start_server', return_value=network) as bind, \
                patch('proxy.server.handle_client') as handle:
            await start_proxy('127.0.0.1', 666, options)
            callback, host, port = bind.await_args.args
            self.assertEqual((host, port), ('127.0.0.1', 666))
            await callback('reader', 'writer')
        network.serve_forever.assert_awaited_once()
        handle.assert_awaited_once_with('reader', 'writer', options)
