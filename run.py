import argparse
import asyncio
import logging

from proxy.server import start_proxy


def main():
    parser = argparse.ArgumentParser(
        description="HTTP/HTTPS Proxy Server"
    )

    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="IP адрес сервера"
    )

    parser.add_argument(
        "--port",
        type=int,
        default=666,
        help="Порт сервера"
    )

    parser.add_argument(
        "--debug",
        action="store_true",
        help="Включить режим отладки"
    )

    args = parser.parse_args()

    if args.debug:
        logging.basicConfig(level=logging.DEBUG)

    asyncio.run(
        start_proxy(args.host, args.port)
    )


if __name__ == "__main__":
    main()