"""Bounded in-memory cache for complete, explicitly public HTTP responses."""

import time
from collections import OrderedDict
from email.utils import parsedate_to_datetime

from .http import parse_fields


class ResponseCache:
    max_response_size = 256 * 1024

    def __init__(self, capacity=32):
        self.capacity = capacity
        self.entries = OrderedDict()
        self.generation = 0

    def clear(self):
        self.entries.clear()
        self.generation += 1

    def get(self, key):
        entry = self.entries.get(key)
        if entry is None:
            return None
        stored, age, lifetime, headers, body = entry
        age += time.monotonic() - stored
        if age >= lifetime:
            del self.entries[key]
            return None
        self.entries.move_to_end(key)
        return headers + f'\r\nAge: {int(age)}\r\n\r\n'.encode('ascii') + body

    def store(self, key, response, generation, elapsed):
        if generation != self.generation or len(response) > self.max_response_size:
            return
        head, separator, body = response.partition(b'\r\n\r\n')
        status, *fields = head.decode('latin-1').split('\r\n')
        if not separator or not status.startswith(('HTTP/1.1 200 ', 'HTTP/1.0 200 ')):
            return
        try:
            headers = parse_fields(fields)
            if headers.keys() & {'set-cookie', 'set-cookie2', 'vary', 'transfer-encoding',
                                 'content-range', 'upgrade', 'pragma', 'trailer', 'proxy-connection'}:
                return
            if self._single(headers, 'connection', 'close').lower() not in {'close', 'keep-alive'}:
                return
            if headers.get('content-length') != [str(len(body))]:
                return
            directives = {}
            for value in headers.get('cache-control', []):
                for item in value.split(','):
                    name, _, argument = item.strip().lower().partition('=')
                    if name in directives or name not in {'public', 'max-age', 's-maxage', 'immutable'}:
                        return
                    directives[name] = argument
            if directives.get('public') != '':
                return
            lifetime = self._seconds(directives.get('s-maxage', directives.get('max-age', '')))
            age = self._seconds(self._single(headers, 'age', '0')) + elapsed
            date = self._single(headers, 'date', '')
            if date:
                origin_date = parsedate_to_datetime(date)
                if origin_date.tzinfo is None:
                    return
                age = max(age, time.time() - origin_date.timestamp())
        except (ValueError, OverflowError, OSError):
            return
        if age >= lifetime:
            return
        clean_head = '\r\n'.join([status, *(field for field in fields
                                             if field.partition(':')[0].lower() != 'age')])
        self.entries[key] = (time.monotonic(), age, lifetime, clean_head.encode('latin-1'), body)
        self.entries.move_to_end(key)
        while len(self.entries) > self.capacity:
            self.entries.popitem(last=False)

    @staticmethod
    def _single(headers, name, default):
        value, = headers.get(name, [default])
        return value

    @staticmethod
    def _seconds(value):
        if not value.isascii() or not value.isdecimal() or len(value) > 10:
            raise ValueError('Invalid cache lifetime or age')
        return int(value)
