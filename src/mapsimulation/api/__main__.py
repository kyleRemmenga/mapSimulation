"""Run the API: ``python -m mapsimulation.api [--root worlds] [--host 127.0.0.1] [--port 8000]``.

The server has no user accounts. It listens on this machine only by default and answers only
requests addressed to localhost. To serve other machines, pass ``--host`` plus ``--allow-host``
for the names clients use, and set an access token (``MAPSIM_TOKEN`` or ``--token``): without
one, anyone who can reach the port can read, change and delete every project.
"""

import argparse
import ipaddress
import os
import sys
from pathlib import Path

import uvicorn

from mapsimulation.api.app import DEFAULT_HOSTS, create_app


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="mapSimulation API server")
    parser.add_argument("--root", type=Path, default=Path("worlds"), help="folder for projects")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--allow-host", action="append", default=[], help="a Host name clients may use (repeatable)"
    )
    parser.add_argument("--token", default=os.environ.get("MAPSIM_TOKEN"), help="access token")
    args = parser.parse_args()

    allowed = [*DEFAULT_HOSTS, *args.allow_host]
    if not is_loopback(args.host):
        if not args.token:
            print(
                f"WARNING: listening on {args.host} with NO access token: anyone who can reach "
                "this port can read, change and delete all projects. Set MAPSIM_TOKEN.",
                file=sys.stderr,
            )
        if not args.allow_host:
            print(
                "NOTE: only localhost names are accepted; add --allow-host <name> for the "
                "name(s) other machines will use.",
                file=sys.stderr,
            )
    app = create_app(args.root, token=args.token or None, allowed_hosts=tuple(allowed))
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
