"""Host validation and proxy-only authentication."""

import base64
import binascii
import hmac
import ipaddress
import re

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def normalize_host(value: str) -> str:
    """Return a canonical DNS name or IP literal, without a port."""
    if '%' not in value:
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            pass
    try:
        name = value.removesuffix('.').encode('idna').decode('ascii').lower()
    except UnicodeError:
        raise ValueError('Invalid host name') from None
    if len(name) > 253 or not all(_LABEL.fullmatch(label) for label in name.split('.')):
        raise ValueError('Invalid host name')
    return name


class ProxyAuth:
    """Validate Basic credentials for the proxy, never for origin sites."""

    def __init__(self, credentials: str):
        username, _, password = credentials.partition(':')
        if not username or not password or not credentials.isprintable():
            raise ValueError('Expected credentials in user:password format')
        self.username = username
        self._expected = credentials.encode('utf-8')

    def accepts(self, authorization: str) -> bool:
        parts = authorization.split()
        if len(parts) != 2 or parts[0].lower() != 'basic':
            return False
        try:
            decoded = base64.b64decode(parts[1], validate=True)
        except (binascii.Error, ValueError):
            return False
        return hmac.compare_digest(decoded, self._expected)
