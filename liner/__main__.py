from __future__ import annotations

import argparse
import logging
import os
import socket
from pathlib import Path


def main():
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "liner"
    ap = argparse.ArgumentParser(prog="liner", description="Bit-perfect network jukebox server")
    ap.add_argument("--host", default="0.0.0.0", help="address to listen on (default: all)")
    ap.add_argument("--port", type=int, default=4680)
    ap.add_argument("--data", type=Path, default=data, help=f"index and artwork (default: {data})")
    ap.add_argument("--music", type=Path, action="append", default=[], metavar="FOLDER",
                    help="add a music folder (can also be done in Settings)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    logging.getLogger("PIL").setLevel(logging.INFO)

    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((args.host, args.port))
        except OSError as e:
            ap.exit(1, f"Cannot listen on {args.host}:{args.port}: {e.strerror}. "
                       "Is Clanker's Liner Notes already running? Use --port to pick another.\n")

    from aiohttp import web

    from .server import App, lan_address
    app = App(args.data, args.port)
    for folder in args.music:
        try:
            app.scanner.add_root(str(folder))
        except ValueError as e:
            logging.info("%s: %s", folder, e)
    print(f"Clanker's Liner Notes is running.\n  This computer:  http://localhost:{args.port}\n"
          f"  On your network: http://{lan_address()}:{args.port}", flush=True)
    web.run_app(app.build(), host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
