"""Parse and normalize the supported subset of HTTP/1.x proxy requests."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .exceptions import InvalidRequestError
from .policy import normalize_host

_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_DECIMAL = re.compile(r'[0-9]{1,19}\Z')
_HOP_HEADERS = {
    'connection', 'proxy-connection', 'keep-alive', 'proxy-authorization',
    'proxy-authenticate', 'te', 'trailer', 'upgrade', 'host', 'content-length',
}


def _authority(value, default_port):
    parsed = urlsplit('//' + value)
    if (parsed.netloc != value or not parsed.hostname or '@' in value
            or value.endswith(':') or '#' in value or '?' in value):
        raise ValueError('Invalid authority')
    host = normalize_host(parsed.hostname)
    prefix = '[' + parsed.hostname + ']' if value.startswith('[') else parsed.hostname
    if value.lower() != prefix.lower() and not value.lower().startswith(prefix.lower() + ':'):
        raise ValueError('Invalid authority')
    port = parsed.port if parsed.port is not None else default_port
    if not 1 <= port <= 65535:
        raise ValueError('Invalid port')
    return host, port


@dataclass
class Request:
    method: str
    host: str
    port: int
    path: str
    headers: dict[str, list[str]]
    length: int

    @property
    def authorization(self):
        return self.headers.get('proxy-authorization', [''])[0]

    @property
    def cacheable(self):
        return self.method == 'GET' and not self.length and not any(
            header in {'authorization', 'cookie', 'cookie2', 'range', 'cache-control', 'pragma'}
            or header.startswith('if-') for header in self.headers
        )

    def to_origin(self):
        """Build origin-form headers without proxy-only fields."""
        host = f'[{self.host}]' if ':' in self.host else self.host
        authority = f'{host}:{self.port}' if self.port != 80 else host
        drop = _HOP_HEADERS | {
            token.strip().lower()
            for key in ('connection', 'proxy-connection')
            for value in self.headers.get(key, [])
            for token in value.split(',')
        }
        lines = [f'{self.method} {self.path} HTTP/1.1', f'Host: {authority}', 'Connection: close']
        lines.extend(f'{key}: {value}' for key, values in self.headers.items()
                     if key not in drop for value in values)
        if 'content-length' in self.headers:
            lines.append(f'Content-Length: {self.length}')
        return ('\r\n'.join(lines) + '\r\n\r\n').encode('latin-1')


def parse_fields(fields):
    headers = {}
    for field in fields:
        name, sep, value = field.partition(':')
        if not sep or not _TOKEN.fullmatch(name) or any(
            (ord(c) < 32 and c != '\t') or ord(c) == 127 for c in value
        ):
            raise ValueError('Invalid HTTP field')
        headers.setdefault(name.lower(), []).append(value.strip(' \t'))
    return headers


def parse_request(data: bytes) -> Request:
    """Validate the request target and require unambiguous body framing."""
    try:
        line, *fields = data[:-4].decode('latin-1').split('\r\n')
        method, target, version = line.split(' ')
        if (not _TOKEN.fullmatch(method) or version not in ('HTTP/1.0', 'HTTP/1.1')
                or not target or any(not 33 <= ord(c) <= 126 for c in target)
                or '#' in target or '\\' in target):
            raise ValueError
        headers = parse_fields(fields)
        if any(len(headers.get(key, [])) > 1 for key in ('host', 'content-length', 'proxy-authorization')):
            raise ValueError
        if 'transfer-encoding' in headers or 'upgrade' in headers:
            raise InvalidRequestError(501)
        if 'expect' in headers:
            raise InvalidRequestError(417)
        size = headers.get('content-length', ['0'])[0]
        if not _DECIMAL.fullmatch(size):
            raise ValueError
        length = int(size)
        if method == 'CONNECT':
            if length:
                raise ValueError
            host, port = _authority(target, 443)
            path = ''
        elif target.startswith('/') and not target.startswith('//'):
            host, port = _authority(headers.get('host', [''])[0], 80)
            path = target
        else:
            url = urlsplit(target)
            if url.scheme != 'http':
                raise ValueError
            host, port = _authority(url.netloc, 80)
            path = url.path or '/'
            if '?' in target:
                path += '?' + url.query
    except ValueError:
        raise InvalidRequestError() from None
    return Request(method, host, port, path, headers, length)
