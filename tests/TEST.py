import unittest
from unittest.mock import patch, MagicMock, AsyncMock
import asyncio

from proxy.config import BUFFER_SIZE
from proxy.exceptions import ProxyError, InvalidRequestError
from proxy.tunnel import tunnel_data
from proxy.server import start_proxy, handle_client


class TestConfigAndExceptions(unittest.TestCase):
    def test_buffer(self):
        self.assertEqual(BUFFER_SIZE, 1500)

    def test_exception(self):
        with self.assertRaises(ProxyError):
            raise ProxyError()
        with self.assertRaises(InvalidRequestError):
            raise InvalidRequestError()


class TestProxyServer(unittest.IsolatedAsyncioTestCase):

    @patch('asyncio.start_server', new_callable=AsyncMock)
    async def test_start_proxy(self, mock_start_server):
        mock_server = AsyncMock()
        mock_start_server.return_value = mock_server

        mock_server.serve_forever = AsyncMock(side_effect=asyncio.CancelledError)

        with self.assertRaises(asyncio.CancelledError):
            await start_proxy("127.0.0.1", 666)

        mock_start_server.assert_called_once_with(handle_client, "127.0.0.1", 666)

    async def test_tunnel_data_success(self):
        mock_reader = AsyncMock(spec=asyncio.StreamReader)
        mock_writer = MagicMock(spec=asyncio.StreamWriter)
        mock_writer.drain = AsyncMock()
        mock_writer.wait_closed = AsyncMock()

        mock_reader.read.side_effect = [b"hello", b""]

        await tunnel_data(mock_reader, mock_writer)

        mock_writer.write.assert_called_with(b"hello")
        mock_writer.close.assert_called_once()

    async def test_handle_client_read_error(self):
        mock_reader = AsyncMock(spec=asyncio.StreamReader)
        mock_writer = MagicMock(spec=asyncio.StreamWriter)
        mock_writer.wait_closed = AsyncMock()
        mock_reader.readuntil.side_effect = Exception("Read error")

        await handle_client(mock_reader, mock_writer)
        mock_writer.close.assert_called_once()

    async def test_handle_client_empty_request(self):
        mock_reader = AsyncMock(spec=asyncio.StreamReader)
        mock_writer = MagicMock(spec=asyncio.StreamWriter)
        mock_writer.wait_closed = AsyncMock()
        mock_reader.readuntil.return_value = b"\r\n\r\n"

        await handle_client(mock_reader, mock_writer)
        mock_writer.close.assert_called_once()

    async def test_handle_client_invalid_method(self):
        mock_reader = AsyncMock(spec=asyncio.StreamReader)
        mock_writer = MagicMock(spec=asyncio.StreamWriter)
        mock_writer.wait_closed = AsyncMock()
        mock_reader.readuntil.return_value = b"BAD_REQUEST_LINE\r\n\r\n"

        await handle_client(mock_reader, mock_writer)
        mock_writer.close.assert_called_once()

    @patch('asyncio.open_connection', new_callable=AsyncMock)
    @patch('proxy.server.tunnel_data', new_callable=AsyncMock)
    async def test_handle_client_connect_success(self, mock_tunnel, mock_open_conn):
        mock_reader = AsyncMock(spec=asyncio.StreamReader)

        mock_writer = MagicMock(spec=asyncio.StreamWriter)
        mock_writer.drain = AsyncMock()
        mock_writer.wait_closed = AsyncMock()

        mock_reader.readuntil.return_value = b"CONNECT google.com:443 HTTP/1.1\r\n\r\n"

        rem_reader = AsyncMock(spec=asyncio.StreamReader)
        rem_writer = MagicMock(spec=asyncio.StreamWriter)
        rem_writer.drain = AsyncMock()
        rem_writer.wait_closed = AsyncMock()

        mock_open_conn.return_value = (rem_reader, rem_writer)

        await handle_client(mock_reader, mock_writer)

        mock_open_conn.assert_called_with("google.com", 443)
        mock_writer.write.assert_any_call(b"HTTP/1.1 200 Connection Established\r\n\r\n")

    @patch('asyncio.open_connection', new_callable=AsyncMock)
    async def test_handle_client_connect_fail(self, mock_open_conn):
        mock_reader = AsyncMock(spec=asyncio.StreamReader)

        mock_writer = MagicMock(spec=asyncio.StreamWriter)
        mock_writer.is_closing.return_value = False
        mock_writer.drain = AsyncMock()
        mock_writer.wait_closed = AsyncMock()

        mock_reader.readuntil.return_value = b"CONNECT google.com:443 HTTP/1.1\r\n\r\n"
        mock_open_conn.side_effect = Exception("Connection refused")

        await handle_client(mock_reader, mock_writer)
        mock_writer.write.assert_any_call(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
        mock_writer.close.assert_called_once()

    @patch('asyncio.open_connection', new_callable=AsyncMock)
    @patch('proxy.server.tunnel_data', new_callable=AsyncMock)
    async def test_handle_client_http_success(self, mock_tunnel, mock_open_conn):
        mock_reader = AsyncMock(spec=asyncio.StreamReader)

        mock_writer = MagicMock(spec=asyncio.StreamWriter)
        mock_writer.drain = AsyncMock()
        mock_writer.wait_closed = AsyncMock()

        header = b"GET http://example.com HTTP/1.1\r\n\r\n"
        mock_reader.readuntil.return_value = header

        rem_reader = AsyncMock(spec=asyncio.StreamReader)
        rem_writer = MagicMock(spec=asyncio.StreamWriter)
        rem_writer.drain = AsyncMock()
        rem_writer.wait_closed = AsyncMock()

        mock_open_conn.return_value = (rem_reader, rem_writer)

        await handle_client(mock_reader, mock_writer)

        mock_open_conn.assert_called_with("example.com", 80)
        rem_writer.write.assert_called_with(header)
