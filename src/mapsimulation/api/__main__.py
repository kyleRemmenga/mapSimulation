"""Run the API: ``python -m mapsimulation.api [--root worlds] [--host 127.0.0.1] [--port 8000]``."""

import argparse
from pathlib import Path

import uvicorn

from mapsimulation.api.app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="mapSimulation API server")
    parser.add_argument("--root", type=Path, default=Path("worlds"), help="folder for projects")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run(create_app(args.root), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
