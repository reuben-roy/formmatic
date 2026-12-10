"""Tests for everyday-Chrome attach (DevToolsActivePort), stale-port handling, and persistent MCP CDP pooling.

bench/.venv/bin/python packages/formmatic/tests/test_browser_attach.py
"""

from __future__ import annotations

import functools
import http.server
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for pkg in ("packages/formmatic", "packages/fill-tools", "packages/form-memory"):
    sys.path.insert(0, str(REPO / pkg))

from formmatic import browser, cli
from formmatic.config import MANAGED_CDP, Config


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_read_active_port_live_and_stale() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        profile = Path(tmp)
        port_file = profile / "DevToolsActivePort"

        # Stale port (nothing listening) must be ignored.
        closed_port = free_port()
        port_file.write_text(f"{closed_port}\n/devtools/browser/stale-id\n")
        assert browser.read_active_port(profile) is None

        # Malformed files must be ignored.
        port_file.write_text("not-a-port\n/devtools/browser/bad\n")
        assert browser.read_active_port(profile) is None
        port_file.write_text(f"{closed_port}\nrelative-path\n")
        assert browser.read_active_port(profile) is None

        # Live listener returns ws:// URL.
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        try:
            live_port = srv.getsockname()[1]
            port_file.write_text(f"{live_port}\n/devtools/browser/live-123\n")
            assert (
                browser.read_active_port(profile)
                == f"ws://127.0.0.1:{live_port}/devtools/browser/live-123"
            )
            assert (
                browser.read_active_port(port_file)
                == f"ws://127.0.0.1:{live_port}/devtools/browser/live-123"
            )
            assert (
                browser.reachable(
                    f"ws://127.0.0.1:{live_port}/devtools/browser/live-123"
                )
                is True
            )
        finally:
            srv.close()

        assert (
            browser.reachable(f"ws://127.0.0.1:{live_port}/devtools/browser/live-123")
            is False
        )


def test_resolve_modes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        profile = Path(tmp)
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        live_port = srv.getsockname()[1]
        try:
            (profile / "DevToolsActivePort").write_text(
                f"{live_port}\n/devtools/browser/abc\n"
            )
            fake_dirs = {"chrome": profile, "edge": Path(tmp) / "missing-edge"}
            with mock.patch.object(browser, "user_data_dirs", return_value=fake_dirs):
                mode, endpoint = browser.resolve(Config(cdp="auto"))
                assert mode == "everyday:chrome"
                assert endpoint == f"ws://127.0.0.1:{live_port}/devtools/browser/abc"

                mode, endpoint = browser.resolve(Config(cdp="chrome"))
                assert mode == "everyday:chrome"
                assert endpoint == f"ws://127.0.0.1:{live_port}/devtools/browser/abc"

                mode, endpoint = browser.resolve(Config(cdp="managed"))
                assert (mode, endpoint) == ("managed", MANAGED_CDP)

                try:
                    browser.resolve(Config(cdp="edge"))
                    raise AssertionError("expected RuntimeError for missing edge")
                except RuntimeError as err:
                    assert "edge://inspect/#remote-debugging" in str(err)

                mode, endpoint = browser.resolve(Config(cdp=str(profile)))
                assert mode == "everyday:custom"
                assert endpoint == f"ws://127.0.0.1:{live_port}/devtools/browser/abc"
        finally:
            srv.close()

        # After listener stops, auto must NOT fall back to a managed browser: formmatic attaches to the
        # agent's/everyday browser and says so when none is running with remote debugging.
        with mock.patch.object(
            browser, "user_data_dirs", return_value={"chrome": profile}
        ):
            try:
                browser.resolve(Config(cdp="auto"))
                raise AssertionError(
                    "expected RuntimeError for auto with no everyday browser"
                )
            except RuntimeError as err:
                assert "does not start a separate browser" in str(err)
            try:
                browser.resolve(Config(cdp="chrome"))
                raise AssertionError("expected RuntimeError for stale chrome")
            except RuntimeError as err:
                assert "chrome://inspect/#remote-debugging" in str(err)


class CountingProxy:
    """TCP proxy that counts how many WebSocket upgrades hit Chrome's browser socket."""

    def __init__(self, target_port: int) -> None:
        self.target_port = target_port
        self.ws_upgrades = 0
        self.http_404s = 0
        self._stop = threading.Event()
        self._sock = socket.socket()
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        try:
            client.settimeout(2.0)
            first = client.recv(65536)
            if not first:
                return
            # Emulate Chrome 144+ native remote-debugging mode: /json/* returns 404!
            if first.startswith(b"GET /json"):
                self.http_404s += 1
                client.sendall(
                    b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
                return
            if b"Upgrade: websocket" in first or b"upgrade: websocket" in first:
                self.ws_upgrades += 1
            upstream = socket.create_connection(
                ("127.0.0.1", self.target_port), timeout=2.0
            )
            upstream.sendall(first)
            client.setblocking(False)
            upstream.setblocking(False)
            sockets = [client, upstream]
            while not self._stop.is_set():
                readable, _, _ = select.select(sockets, [], [], 0.2)
                for s in readable:
                    data = s.recv(65536)
                    if not data:
                        return
                    (upstream if s is client else client).sendall(data)
        except OSError:
            pass
        finally:
            try:
                client.close()
            except OSError:
                pass

    def close(self) -> None:
        self._stop.set()
        self._sock.close()


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


def test_mcp_reuses_single_websocket_over_devtools_active_port() -> None:
    """End-to-end: attach via DevToolsActivePort (with /json/* returning 404) and verify MCP uses 1 WebSocket."""
    chrome = browser.find_chrome(Config())
    assert chrome, "Chrome/Chromium required for e2e test"

    site = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Quiet, directory=str(HERE / "fixtures"))
    )
    threading.Thread(target=site.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{site.server_address[1]}"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        chrome_profile = root / "chrome-profile"
        chrome_profile.mkdir()
        home = root / "formmatic-home"
        home.mkdir()
        (home / "record.json").write_text(
            json.dumps(
                {
                    "demographics": {
                        "given_name": "Corina",
                        "family_name": "Rutherford",
                        "date_of_birth": "1994-12-18",
                    },
                    "contact": {
                        "phone": "555-397-6963",
                        "address": {
                            "line": ["436 McClure Junction"],
                            "city": "Brockton",
                            "state": "MA",
                            "postal_code": "02302",
                        },
                    },
                    "facts": [
                        {
                            "id": "P0001",
                            "fact_key": "contact.email",
                            "status": "known",
                            "value": "corina@example.test",
                        },
                        {
                            "id": "P0002",
                            "fact_key": "emergency_contact",
                            "status": "known",
                            "value": {
                                "name": "Jordan Rutherford",
                                "phone": "555-384-9845",
                                "relationship": "Friend",
                            },
                        },
                    ],
                }
            )
        )

        proc = subprocess.Popen(
            [
                chrome,
                "--headless=new",
                "--remote-debugging-port=0",
                "--remote-debugging-address=127.0.0.1",
                f"--user-data-dir={chrome_profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        proxy = None
        try:
            active_port_file = chrome_profile / "DevToolsActivePort"
            deadline = time.time() + 15
            while time.time() < deadline and not active_port_file.exists():
                time.sleep(0.1)
            assert active_port_file.exists(), "Chrome did not write DevToolsActivePort"
            lines = [
                line.strip()
                for line in active_port_file.read_text().splitlines()
                if line.strip()
            ]
            real_port, ws_path = int(lines[0]), lines[1]

            proxy = CountingProxy(real_port)
            # Point a fake everyday profile's DevToolsActivePort at our counting proxy (where /json/* is 404).
            everyday_profile = root / "everyday-chrome"
            everyday_profile.mkdir()
            (everyday_profile / "DevToolsActivePort").write_text(
                f"{proxy.port}\n{ws_path}\n"
            )

            env = {
                **os.environ,
                "FORMMATIC_HOME": str(home),
                "FORMMATIC_CDP": str(everyday_profile),
                "PYTHONPATH": ":".join(
                    str(REPO / p)
                    for p in (
                        "packages/formmatic",
                        "packages/fill-tools",
                        "packages/form-memory",
                    )
                ),
            }

            messages = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18"},
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "fill_form",
                        "arguments": {"url": f"{base}/job_application/"},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "answer_fields",
                        "arguments": {
                            "answers": [
                                {
                                    "id": "q1",
                                    "decision": "needs_user_input",
                                    "reason": "not in record",
                                },
                            ]
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "fill_form",
                        "arguments": {"url": f"{base}/rental_application/"},
                    },
                },
            ]
            done = subprocess.run(
                [sys.executable, "-m", "formmatic", "mcp"],
                input="\n".join(map(json.dumps, messages)) + "\n",
                capture_output=True,
                text=True,
                env=env,
                timeout=120,
            )
            assert done.returncode == 0, done.stdout + done.stderr
            replies = {r["id"]: r for r in map(json.loads, done.stdout.splitlines())}
            for rid in (2, 3, 4):
                assert not replies[rid]["result"]["isError"], replies[rid]
            assert proxy.http_404s == 0, (
                f"should never call /json/* in DevToolsActivePort mode, got {proxy.http_404s}"
            )
            assert proxy.ws_upgrades == 1, (
                f"expected 1 WebSocket upgrade across 3 tool calls, got {proxy.ws_upgrades}"
            )
            print(
                f"e2e ok: 3 MCP tool calls over DevToolsActivePort used {proxy.ws_upgrades} WebSocket upgrade (0 /json/* calls)"
            )
        finally:
            if proxy is not None:
                proxy.close()
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            site.shutdown()


def test_doctor_ok_gating() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / "memory.db"
        cfg = Config(memory_db=str(db), record=str(root / "record.json"), cdp="auto")
        with (
            mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(root)}),
            mock.patch.object(cli, "load", return_value=cfg),
            mock.patch.object(browser, "find_everyday_browser", return_value=None),
            mock.patch.object(browser, "resolve", side_effect=RuntimeError("no browser")),
            mock.patch.object(browser, "reachable", return_value=False),
            mock.patch.object(browser, "find_chrome", return_value="/usr/bin/chrome"),
        ):
            db.write_text("")
            rep = cli.doctor()
            assert rep["memory_db_exists"] is True and rep["browser_running"] is False
            assert rep["ok"] is False, rep
        with (
            mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(root)}),
            mock.patch.object(cli, "load", return_value=cfg),
            mock.patch.object(browser, "find_everyday_browser", return_value=("chrome", "ws://127.0.0.1:1/x")),
            mock.patch.object(browser, "resolve", return_value=("everyday:chrome", "ws://127.0.0.1:1/x")),
            mock.patch.object(browser, "reachable", return_value=True),
            mock.patch.object(browser, "find_chrome", return_value="/usr/bin/chrome"),
        ):
            rep = cli.doctor()
            assert rep["ok"] is True, rep


if __name__ == "__main__":
    test_read_active_port_live_and_stale()
    test_resolve_modes()
    test_doctor_ok_gating()
    test_mcp_reuses_single_websocket_over_devtools_active_port()
    print("browser attach tests ok")
