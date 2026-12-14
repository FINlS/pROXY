import base64
import unittest
from unittest.mock import patch

from proxy.cache import ResponseCache
from proxy.exceptions import InvalidRequestError
from proxy.http import parse_fields, parse_request
from proxy.policy import ProxyAuth, normalize_host


def request(line, *fields):
    return parse_request(('\r\n'.join((line, *fields)) + '\r\n\r\n').encode('latin-1'))


def response(*fields, status='HTTP/1.1 200 OK', body=b'hello'):
    return ('\r\n'.join((status, *fields)) + '\r\n\r\n').encode('latin-1') + body


class TestResponseCache(unittest.TestCase):
    public_fields = ('Cache-Control: public, max-age=60', 'Content-Length: 5')

    def setUp(self):
        self.cache = ResponseCache(capacity=2)
        # Replace the module reference rather than patching the shared time module.
        clock_patch = patch('proxy.cache.time')
        self.clock = clock_patch.start()
        self.addCleanup(clock_patch.stop)
        self.clock.monotonic.return_value = 100.0
        self.clock.time.return_value = 784111777.0

    def store(self, key, raw=None, elapsed=0):
        self.cache.store(key, response(*self.public_fields) if raw is None else raw,
                         self.cache.generation, elapsed)

    def test_age_accumulates_and_entry_expires_at_shared_lifetime(self):
        raw = response('Cache-Control: PUBLIC, max-age=60',
                       'Cache-Control: s-maxage=10, immutable',
                       'Content-Length: 5', 'aGe: 2', 'Connection: Keep-Alive',
                       status='HTTP/1.0 200 OK')
        self.store('key', raw, elapsed=1)
        self.clock.monotonic.return_value = 106.5
        self.assertEqual(self.cache.get('key'),
                         response('Cache-Control: PUBLIC, max-age=60',
                                  'Cache-Control: s-maxage=10, immutable',
                                  'Content-Length: 5', 'Connection: Keep-Alive', 'Age: 9',
                                  status='HTTP/1.0 200 OK'))
        self.clock.monotonic.return_value = 107.0
        self.assertIsNone(self.cache.get('key'))
        self.assertNotIn('key', self.cache.entries)

    def test_date_can_raise_initial_age_but_not_lower_it(self):
        date = 'Date: Sun, 06 Nov 1994 08:49:37 GMT'
        self.clock.time.return_value += 20
        for origin_age, expected_age in ((5, 20), (25, 26)):
            with self.subTest(origin_age=origin_age):
                self.store('key', response(*self.public_fields, date, f'Age: {origin_age}'), elapsed=1)
                self.assertIn(f'\r\nAge: {expected_age}\r\n\r\n'.encode('ascii'),
                              self.cache.get('key'))

    def test_lru_reads_and_replacements_refresh_recency(self):
        self.store('a')
        self.store('b')
        self.assertIsNotNone(self.cache.get('a'))
        self.store('c')
        self.assertIsNone(self.cache.get('b'))
        self.store('a', response(*self.public_fields, body=b'world'))
        self.store('d')
        self.assertIsNone(self.cache.get('c'))
        self.assertTrue(self.cache.get('a').endswith(b'\r\n\r\nworld'))
        self.assertIsNotNone(self.cache.get('d'))

    def test_clear_discards_entries_and_rejects_old_generation(self):
        self.store('key')
        old_generation = self.cache.generation
        self.cache.clear()
        self.assertIsNone(self.cache.get('key'))
        self.cache.store('key', response(*self.public_fields), old_generation, 0)
        self.assertIsNone(self.cache.get('key'))
        self.store('key')
        self.assertIsNotNone(self.cache.get('key'))

    def test_rejects_excluded_or_malformed_response_fields(self):
        for fields in (
            ('Set-Cookie: id=1',), ('Set-Cookie2: id=1',), ('Vary: Accept',),
            ('Transfer-Encoding: chunked',), ('Content-Range: bytes 0-4/5',),
            ('Upgrade: websocket',), ('Pragma: no-cache',), ('Trailer: Digest',),
            ('Proxy-Connection: close',), ('Connection: upgrade',),
            ('Connection: close', 'Connection: keep-alive'), ('Content-Length: 5',),
            ('Age: 1', 'Age: 2'), ('Age: invalid',), ('Age: 60',),
            ('Date: invalid',), ('Date: Sun, 06 Nov 1994 08:49:37',),
            ('Malformed header',),
        ):
            with self.subTest(fields=fields):
                self.store('key', response(*self.public_fields, *fields))
                self.assertIsNone(self.cache.get('key'))

    def test_requires_explicit_public_freshness(self):
        for control in (
            None, 'max-age=60', 'public', 'public=yes, max-age=60',
            'public, max-age=0', 'public, max-age=1, max-age=2',
            'public, max-age=60, private', 'public, max-age=60, no-store',
            'public, max-age=60, no-cache', 'public, max-age="60"',
            'public, max-age=\xb2', 'public, max-age=12345678901',
        ):
            with self.subTest(control=control):
                fields = () if control is None else (f'Cache-Control: {control}',)
                self.store('key', response('Content-Length: 5', *fields))
                self.assertIsNone(self.cache.get('key'))

    def test_rejects_non_success_incomplete_and_oversized_responses(self):
        large = b'x' * (self.cache.max_response_size + 1)
        for label, raw in (
            ('status', response(*self.public_fields, status='HTTP/1.1 404 Not Found')),
            ('no header separator', b'HTTP/1.1 200 OK\r\nContent-Length: 5'),
            ('no content length', response(self.public_fields[0])),
            ('truncated body', response(*self.public_fields, body=b'hell')),
            ('extra body bytes', response(*self.public_fields, body=b'hello!')),
            ('oversized', response(self.public_fields[0], f'Content-Length: {len(large)}', body=large)),
        ):
            with self.subTest(label=label):
                self.store('key', raw)
                self.assertIsNone(self.cache.get('key'))


class TestHTTP(unittest.TestCase):
    def test_parse_fields_preserves_repeated_values_in_order(self):
        self.assertEqual(parse_fields(['X-Note:\t first \t', 'x-note: second:part', 'Empty:']),
                         {'x-note': ['first', 'second:part'], 'empty': ['']})

    def test_parse_supported_request_targets(self):
        for line, fields, expected in (
            ('GET /a?b=c HTTP/1.0', ('Host: EXAMPLE.test.',), ('example.test', 80, '/a?b=c')),
            ('GET http://example.test:8080? HTTP/1.1', (), ('example.test', 8080, '/?')),
            ('GET http://example.test HTTP/1.1', (), ('example.test', 80, '/')),
            ('CONNECT example.test HTTP/1.1', (), ('example.test', 443, '')),
            ('CONNECT [2001:0db8::1]:8443 HTTP/1.1', (), ('2001:db8::1', 8443, '')),
        ):
            with self.subTest(line=line):
                parsed = request(line, *fields)
                self.assertEqual((parsed.host, parsed.port, parsed.path), expected)
                self.assertEqual(parsed.length, 0)

    def test_forward_only_origin_headers_and_normalize_framing(self):
        parsed = request(
            'POST http://[2001:0db8::1]:8080/upload?part=1 HTTP/1.1',
            'Host: other.test', 'Connection: keep-alive, X-Hop', 'X-Hop: private',
            'Keep-Alive: timeout=5', 'Proxy-Connection: X-Proxy', 'X-Proxy: private',
            'Proxy-Authorization: Basic cHJveHk6cHc=', 'TE: trailers',
            'Authorization: Bearer origin', 'X-Note: one', 'X-Note: two',
            'Content-Length: 003',
        )
        self.assertEqual(parsed.authorization, 'Basic cHJveHk6cHc=')
        self.assertEqual(parsed.length, 3)
        self.assertEqual(parsed.to_origin(),
                         b'POST /upload?part=1 HTTP/1.1\r\nHost: [2001:db8::1]:8080\r\n'
                         b'Connection: close\r\nauthorization: Bearer origin\r\n'
                         b'x-note: one\r\nx-note: two\r\nContent-Length: 3\r\n\r\n')
        parsed = request('GET / HTTP/1.1', 'Host: EXAMPLE.test:80')
        self.assertEqual(parsed.authorization, '')
        self.assertEqual(parsed.to_origin(),
                         b'GET / HTTP/1.1\r\nHost: example.test\r\nConnection: close\r\n\r\n')

    def test_cacheability_excludes_personalized_conditional_and_body_requests(self):
        self.assertTrue(request('GET / HTTP/1.1', 'Host: example.test',
                                'Proxy-Authorization: Basic cHJveHk6cHc=',
                                'Content-Length: 0').cacheable)
        self.assertFalse(request('HEAD / HTTP/1.1', 'Host: example.test').cacheable)
        for field in (
            'Authorization: Basic dTpw', 'Cookie: a=b', 'Cookie2: $Version=1',
            'Range: bytes=0-1', 'Cache-Control: no-cache', 'Pragma: no-cache',
            'If-None-Match: "abc"', 'If-Modified-Since: Sun, 06 Nov 1994 08:49:37 GMT',
            'Content-Length: 1',
        ):
            with self.subTest(field=field):
                self.assertFalse(request('GET / HTTP/1.1', 'Host: example.test', field).cacheable)

    def test_rejects_invalid_request_lines_or_authorities(self):
        for line, fields in (
            ('GET  / HTTP/1.1', ()), ('G@T / HTTP/1.1', ()), ('GET / HTTP/2', ()),
            ('GET /#fragment HTTP/1.1', ()), ('GET /back\\slash HTTP/1.1', ()),
            ('GET /caf\xe9 HTTP/1.1', ()), ('GET //example.test/ HTTP/1.1', ()),
            ('GET https://example.test/ HTTP/1.1', ()), ('GET / HTTP/1.1', ()),
            ('GET / HTTP/1.1', ('Host: example.test:',)),
            ('GET / HTTP/1.1', ('Host: example.test/path',)),
            ('GET / HTTP/1.1', ('Host: user@example.test',)),
            ('GET / HTTP/1.1', ('Host: [::1]suffix',)),
            ('GET / HTTP/1.1', ('Host: example.test:0',)),
            ('GET / HTTP/1.1', ('Host: example.test:65536',)),
            ('CONNECT example.test HTTP/1.1', ('Content-Length: 1',)),
        ):
            with self.subTest(line=line, fields=fields):
                with self.assertRaises(InvalidRequestError) as error:
                    request(line, *fields)
                self.assertEqual(error.exception.status, 400)

    def test_rejects_invalid_fields_and_unsupported_framing(self):
        for fields, status in (
            (('Host: other.test',), 400),
            (('Content-Length: 0', 'Content-Length: 0'), 400),
            (('Proxy-Authorization: Basic dTpw', 'Proxy-Authorization: Basic dTpw'), 400),
            (('Content-Length: +1',), 400), (('Content-Length: 1, 2',), 400),
            (('Content-Length: 12345678901234567890',), 400),
            (('Bad Name: value',), 400), (('X-Bad: \x7f',), 400), (('Missing colon',), 400),
            (('Transfer-Encoding: chunked',), 501), (('Upgrade: websocket',), 501),
            (('Expect: 100-continue',), 417),
        ):
            with self.subTest(fields=fields):
                with self.assertRaises(InvalidRequestError) as error:
                    request('GET / HTTP/1.1', 'Host: example.test', *fields)
                self.assertEqual(error.exception.status, status)


class TestPolicy(unittest.TestCase):
    def test_normalize_host(self):
        for value, expected in (
            ('EXAMPLE.Test.', 'example.test'), ('b\xfccher.example', 'xn--bcher-kva.example'),
            ('192.0.2.1', '192.0.2.1'), ('2001:0DB8:0::1', '2001:db8::1'),
        ):
            with self.subTest(value=value):
                self.assertEqual(normalize_host(value), expected)

    def test_rejects_invalid_hosts(self):
        for value in ('', 'example..test', '-bad.test', 'bad-.test', 'bad_name.test',
                      'example.test:80', 'fe80::1%eth0', '\ud800.test', 'x' * 64,
                      '.'.join(['x' * 63] * 4)):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'Invalid host name'):
                normalize_host(value)

    def test_basic_auth_accepts_matching_utf8_credentials(self):
        credentials = 'user:p\xe4ss:word'
        auth = ProxyAuth(credentials)
        token = base64.b64encode(credentials.encode('utf-8')).decode('ascii')
        self.assertEqual(auth.username, 'user')
        self.assertTrue(auth.accepts(f'  bAsIc\t{token}  '))
        for header in ('', f'Bearer {token}', f'Basic {token} extra', 'Basic %%%',
                       'Basic \xe9', 'Basic dXNlcjp3cm9uZw=='):
            with self.subTest(header=header):
                self.assertFalse(auth.accepts(header))

    def test_rejects_invalid_credential_configuration(self):
        for credentials in ('user', ':password', 'user:', 'user:p\nass'):
            with self.subTest(credentials=credentials), self.assertRaises(ValueError):
                ProxyAuth(credentials)
