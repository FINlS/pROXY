import argparse
import asyncio
import ipaddress
import json
import logging
import os
import sys
from contextlib import ExitStack

from proxy.cache import ResponseCache
from proxy.config import HOST, PORT
from proxy.policy import ProxyAuth
from proxy.records import TrafficSummary, open_journal
from proxy.server import ProxyOptions, start_proxy


def _port(value):
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError('expected an integer port') from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError('port must be between 1 and 65535')
    return port


def _batch(paths):
    if paths.count('-') > 1:
        raise ValueError('standard input (-) can only be specified once')
    summary = TrafficSummary()
    for path in paths:
        if path == '-':
            summary.add(sys.stdin, '<stdin>')
        else:
            with open(path, encoding='utf-8') as stream:
                summary.add(stream, path)
    print(json.dumps(summary.result(), sort_keys=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description='HTTP/HTTPS proxy and offline traffic summary')
    parser.add_argument('--host', type=ipaddress.ip_address, help=f'listen IP (default: {HOST})')
    parser.add_argument('--port', type=_port, help=f'listen port (default: {PORT})')
    parser.add_argument('--debug', action='store_true', help='show tracebacks for diagnostics')
    parser.add_argument('--cache', action='store_true', help='cache explicitly public HTTP responses')
    parser.add_argument('--dump', metavar='FILE', help='append traffic metadata as JSON Lines')
    parser.add_argument('--auth', action='store_true', help='require Basic auth from PROXY_CREDENTIALS')
    parser.add_argument('--audit', metavar='FILE', help='log successful proxy logins; requires --auth')
    parser.add_argument('--batch', nargs='+', metavar='FILE', help='summarize dumps locally; - reads stdin')
    args = parser.parse_args(argv)
    if args.batch and any((args.host, args.port, args.cache, args.dump, args.auth, args.audit)):
        parser.error('--batch cannot be combined with server options')
    if args.audit and not args.auth:
        parser.error('--audit requires --auth')

    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO)
    try:
        if args.batch:
            _batch(args.batch)
        else:
            auth = None
            if args.auth:
                try:
                    auth = ProxyAuth(os.environ.get('PROXY_CREDENTIALS', ''))
                except ValueError:
                    raise ValueError('Set PROXY_CREDENTIALS to user:password for --auth') from None
            with ExitStack() as stack:
                dump = stack.enter_context(open_journal(args.dump)) if args.dump else None
                audit = stack.enter_context(open_journal(args.audit)) if args.audit else None
                if dump and audit and os.path.sameopenfile(dump.fileno(), audit.fileno()):
                    raise ValueError('--dump and --audit require separate files')
                options = ProxyOptions(auth, ResponseCache() if args.cache else None, dump, audit)
                asyncio.run(start_proxy(str(args.host or HOST), args.port or PORT, options))
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RecursionError) as exc:
        if args.debug:
            raise
        print(f'Error: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
