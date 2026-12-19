"""Regression tests for the listener-owned backend startup protocol."""

import json
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

from main import bind_backend_socket, parse_requested_port


@pytest.mark.parametrize("value", ["0", "65536", "+1", "01", " 8765", "８７６５"])
def test_explicit_port_validation_is_canonical(value: str):
    with pytest.raises(ValueError):
        parse_requested_port(value)


@pytest.mark.parametrize(
    ("value", "expected"), [("1", 1), ("8765", 8765), ("65535", 65535)]
)
def test_explicit_port_validation_accepts_only_valid_ports(value: str, expected: int):
    assert parse_requested_port(value) == expected


def test_run_backend_announces_an_owned_listening_socket(tmp_path, unused_tcp_port):
    # Observe the real listener passed to the real Uvicorn server. A private
    # stdin control asks that same server to shut down after the HTTP probe.
    child_code = """
import json
import os
import secrets
import socket
import sys
import threading
import uvicorn

os.environ['STINGRAY_BACKEND_SESSION_SECRET'] = secrets.token_urlsafe(48)
from main import run_backend
observed = []
def observe(frame, event, result):
    if event != 'call' or frame.f_code is not uvicorn.Server.run.__code__:
        return
    server = frame.f_locals['self']
    listeners = frame.f_locals['sockets']
    listener = listeners[0]
    observed.append(listener)
    port = listener.getsockname()[1]
    try:
        listening = bool(listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN))
    except OSError:
        listening = None  # not available on all macOS AF_INET sockets
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as competing:
        try:
            competing.bind(('127.0.0.1', port))
            exclusive = False
        except OSError:
            exclusive = True
    print('OBSERVED:' + json.dumps({'listeners': len(listeners), 'port': port,
          'listening': listening, 'exclusive': exclusive,
          'configured_port': server.config.port, 'workers': server.config.workers}), flush=True)
    def control():
        if sys.stdin.readline().strip() == 'stop':
            server.should_exit = True
    threading.Thread(target=control, daemon=True).start()

previous = sys.getprofile()
try:
    sys.setprofile(observe)
    run_backend(sys.argv[1])
finally:
    sys.setprofile(previous)
    print('CLOSED:' + json.dumps([listener.fileno() for listener in observed]), flush=True)
"""
    backend = Path(__file__).resolve().parents[1]
    output = tmp_path / "backend-output.log"
    errors = tmp_path / "backend-errors.log"
    with output.open("w") as stdout, errors.open("w") as stderr:
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", child_code, str(unused_tcp_port)],
            cwd=backend, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, text=True,
        )
        try:
            deadline = time.monotonic() + 60
            expected_line = f"BACKEND_PORT:{unused_tcp_port}"
            observation = None
            healthy = False
            while time.monotonic() < deadline:
                assert child.poll() is None, "Real backend exited before readiness"
                lines = output.read_text().splitlines()
                if expected_line in lines:
                    observations = [line for line in lines if line.startswith("OBSERVED:")]
                    if observations:
                        observation = json.loads(observations[0].removeprefix("OBSERVED:"))
                        try:
                            with urllib.request.urlopen(f"http://127.0.0.1:{unused_tcp_port}/health", timeout=1) as response:
                                healthy = json.load(response)["status"] == "healthy"
                        except OSError:
                            pass
                        if healthy:
                            break
                time.sleep(0.1)
            assert healthy and observation is not None
            assert observation == {
                "listeners": 1, "port": unused_tcp_port,
                "listening": observation["listening"], "exclusive": True,
                "configured_port": unused_tcp_port, "workers": 1,
            }
            assert observation["listening"] in (True, None)
            with pytest.raises(OSError), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as competing:
                competing.bind(("127.0.0.1", unused_tcp_port))
            assert child.stdin is not None
            child.stdin.write("stop\n")
            child.stdin.flush()
            assert child.wait(timeout=30) == 0
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
    assert output.read_text().splitlines().count(f"BACKEND_PORT:{unused_tcp_port}") == 1
    assert "CLOSED:[-1]" in output.read_text().splitlines()


def test_bind_backend_socket_closes_failed_candidates(unused_tcp_port):
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", unused_tcp_port))
    blocker.listen()
    attempted = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is socket.socket.close.__code__:
            attempted.append(frame.f_locals["self"])

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        with pytest.raises(RuntimeError):
            bind_backend_socket(requested_port=str(unused_tcp_port))
    finally:
        sys.setprofile(previous)
        blocker.close()
    assert len(attempted) == 1
    assert attempted[0].fileno() == -1
