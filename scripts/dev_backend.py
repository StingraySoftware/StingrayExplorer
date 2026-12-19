"""Manage an explicitly selected source backend without affecting other projects."""

import argparse
import http.client
import json
from pathlib import Path
import sys

import psutil


ROOT = Path(__file__).resolve().parents[1]


def stop_backend(pid):
    process = psutil.Process(pid)
    backend = ROOT / "python-backend"
    pixi = ROOT / ".pixi" / "envs" / "default"
    interpreter = pixi / ("python.exe" if sys.platform == "win32" else "bin/python")
    allowed = {Path(sys.executable).resolve(), interpreter.resolve()}
    if Path(process.cwd()).resolve() != backend or Path(process.exe()).resolve() not in allowed:
        raise ValueError("PID does not identify a source backend in this checkout")
    arguments = process.cmdline()[1:]
    if len(arguments) != 1 or (backend / arguments[0]).resolve() != backend / "main.py":
        raise ValueError("PID does not identify a source backend in this checkout")
    # psutil checks PID reuse before signalling. The existing backend and
    # Electron lifecycle perform worker shutdown; do not force-kill here.
    process.terminate()
    print(f"Requested graceful shutdown of backend PID {pid}")


def check_health(port):
    if not 1 <= port <= 65535:
        raise ValueError("Supply the port announced by the backend (1-65535)")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        if response.status != 200 or json.loads(response.read(4096)) != {
            "status": "healthy", "service": "stingray-explorer-backend"
        }:
            raise ValueError("The selected port did not report Stingray Explorer health")
    finally:
        connection.close()
    print(f"Stingray Explorer backend is healthy on port {port}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    stop = commands.add_parser("stop", help="Request shutdown of an explicit source PID")
    stop.add_argument("pid", type=int)
    health = commands.add_parser("health", help="Check the explicit announced port")
    health.add_argument("port", type=int)
    arguments = parser.parse_args()
    try:
        if arguments.command == "stop":
            stop_backend(arguments.pid)
        else:
            check_health(arguments.port)
    except (ValueError, OSError, psutil.Error, http.client.HTTPException) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
