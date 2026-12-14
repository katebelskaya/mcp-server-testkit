"""Paths and small helpers shared by the test modules."""

from __future__ import annotations

import shlex
import socket
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GOOD_SERVER = ROOT / "examples" / "good_server" / "server.py"
FLAWED_SERVER = ROOT / "examples" / "flawed_server" / "server.py"
DEMO_CONFIG = ROOT / "examples" / "mcp-testkit.toml"
ACTION_SCRIPT = ROOT / "action" / "run.sh"


def server_command(path: Path) -> list[str]:
    return [sys.executable, str(path)]


def server_command_line(path: Path) -> str:
    return shlex.join(server_command(path))


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def wait_for_port(port: int, timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(f"nothing listening on 127.0.0.1:{port} after {timeout_s} s")
