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
from importlib import import_module
from pathlib import Path
from unittest import mock

import pytest
from playwright.sync_api import sync_playwright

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
                browser.reachable(f"ws://127.0.0.1:{live_port}/devtools/browser/live-123") is True
            )
        finally:
            srv.close()

        assert browser.reachable(f"ws://127.0.0.1:{live_port}/devtools/browser/live-123") is False


def test_resolve_modes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        profile = Path(tmp)
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        live_port = srv.getsockname()[1]
        try:
            (profile / "DevToolsActivePort").write_text(f"{live_port}\n/devtools/browser/abc\n")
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
        with mock.patch.object(browser, "user_data_dirs", return_value={"chrome": profile}):
            try:
                browser.resolve(Config(cdp="auto"))
                raise AssertionError("expected RuntimeError for auto with no everyday browser")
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
            upstream = socket.create_connection(("127.0.0.1", self.target_port), timeout=2.0)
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
                line.strip() for line in active_port_file.read_text().splitlines() if line.strip()
            ]
            real_port, ws_path = int(lines[0]), lines[1]

            proxy = CountingProxy(real_port)
            # Point a fake everyday profile's DevToolsActivePort at our counting proxy (where /json/* is 404).
            everyday_profile = root / "everyday-chrome"
            everyday_profile.mkdir()
            (everyday_profile / "DevToolsActivePort").write_text(f"{proxy.port}\n{ws_path}\n")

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
            mock.patch.object(
                browser, "find_everyday_browser", return_value=("chrome", "ws://127.0.0.1:1/x")
            ),
            mock.patch.object(
                browser, "resolve", return_value=("everyday:chrome", "ws://127.0.0.1:1/x")
            ),
            mock.patch.object(browser, "reachable", return_value=True),
            mock.patch.object(browser, "find_chrome", return_value="/usr/bin/chrome"),
        ):
            rep = cli.doctor()
            assert rep["ok"] is True, rep


def test_scoped_filling(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    record = tmp_path / "record.json"
    record.write_text(
        json.dumps(
            {
                "demographics": {"given_name": "Robin", "family_name": "Lane"},
                "facts": [
                    {"id": "P1", "fact_key": "pet.breed", "value": "Beagle"},
                    {"id": "P2", "fact_key": "other.detail", "value": "Unrelated"},
                ],
            }
        )
    )
    config = Config(record=str(record))
    with mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}), sync_playwright() as pw:
        ctx = pw.chromium.launch()
        page = ctx.new_page()
        page.set_content("""
            <fieldset><legend>Guardian</legend>
              <label>First name<input id="other"></label>
            </fieldset>
            <label>Prénom<input id="self" autocomplete="given-name"></label>
            <label>Apellido<input id="surname"></label>
            <label>Last name<input id="conflict" autocomplete="given-name"></label>
            <label>Pet breed<input id="pet"></label>
            <label>Credit limit<input type="number" id="amount"></label>
            <label>First name<input value="Existing" id="prefill"></label>
        """)
        flow = session.Session(config, page)
        reply = flow.read()
        assert page.input_value("#other") == "", "guardian legend leaked applicant identity"
        assert page.input_value("#self") == "Robin"
        assert page.input_value("#surname") == "Lane"
        assert page.input_value("#conflict") == ""
        assert page.input_value("#prefill") == "Existing"
        assert "Beagle" in reply["record"] and "Unrelated" not in reply["record"]
        other = ctx.new_page()
        other.set_content("<label>City<input></label>")
        assert session.Session(config, other).path != flow.path
        questions = {q["question"]: q["id"] for q in reply["questions"]}
        page.fill("#pet", "Edited")
        flow.answer(
            [
                {"id": questions["Pet breed"], "value": "Beagle", "evidence": ["P1"]},
                {"id": questions["Credit limit"], "value": 1900, "evidence": ["P1"]},
            ]
        )
        assert page.input_value("#amount") == ""
        assert page.input_value("#pet") == "Edited"
        ctx.close()


def test_compact_revision_and_edits(tmp_path: Path) -> None:
    mcp = import_module("formmatic.mcp")
    record = tmp_path / "record.json"
    fact = {"id": "P1", "fact_key": "pet.breed", "value": "Beagle"}
    record.write_text(json.dumps({"facts": [fact]}))
    config = Config(record=str(record), memory_db=str(tmp_path / "memory.db"))
    with (
        mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}),
        mock.patch.object(mcp, "load", return_value=config),
        sync_playwright() as pw,
    ):
        ctx = pw.chromium.launch()
        page = ctx.new_page()
        page.set_content("<label>Pet breed<input></label>")
        pool = mock.Mock()
        pool.page.return_value = page
        request = mcp.call("fill_form", {"compact": True}, pool)
        assert set(request) == {"questions", "status", "revision", "record"}
        batch = {
            "compact": True,
            "revision": request["revision"],
            "answers": [
                {"id": request["questions"][0]["id"], "value": "Beagle", "evidence": ["P1"]}
            ],
        }
        record.write_text(json.dumps({"facts": [{**fact, "status": "expired"}]}))
        try:
            mcp.call("answer_fields", batch, pool)
        except ValueError as exc:
            assert "Stale revision" in str(exc)
        else:
            raise AssertionError("Expired evidence did not invalidate the plan")
        assert page.input_value("input") == ""
        record.write_text(json.dumps({"facts": [fact]}))
        reply = mcp.call("answer_fields", batch, pool)
        assert page.input_value("input") == "Beagle"
        assert "answers" not in reply and reply["filled"]["agent"] == 1
        assert not reply["errors"] and not reply["needs_review"] and not reply["unconfirmed"]
        ctx.close()


def test_batch_rechecks_changed_subject(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    record = tmp_path / "record.json"
    record.write_text(json.dumps({"demographics": {"given_name": "Robin", "family_name": "Lane"}}))
    with mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}), sync_playwright() as pw:
        ctx = pw.chromium.launch()
        page = ctx.new_page()
        page.set_content("""
            <form>
              <label>First name<input id="first"></label>
              <fieldset><legend>Applicant</legend>
                <label>Last name<input id="last"></label>
              </fieldset>
            </form>
            <script>
              document.addEventListener("input", () => {
                document.querySelector("legend").textContent = "Guardian";
              });
            </script>
        """)
        flow = session.Session(Config(record=str(record)), page)
        reply = flow.read()
        assert page.input_value("#first") == "Robin" and page.input_value("#last") == ""
        assert "Guardian" in reply["questions"][0]["question"]
        assert flow.path.stat().st_mode & 0o777 == 0o600
        ctx.close()


def test_compact_cli_round_trip(tmp_path: Path) -> None:
    site = tmp_path / "pet.html"
    site.write_text('<label>Pet breed<input></label><button type="submit">Submit</button>')
    facts = [
        {"id": "P1", "fact_key": "pet.breed", "value": {"breed": "Beagle", "pin": "0000"}},
        {"id": "P2", "fact_key": "pet.breed", "value": "Poodle", "valid_until": "2000-01-01"},
    ]
    (tmp_path / "record.json").write_text(json.dumps({"facts": facts}))
    with sync_playwright() as pw:
        profile = tmp_path / "chrome"
        ctx = pw.chromium.launch_persistent_context(profile, args=["--remote-debugging-port=0"])
        port = (profile / "DevToolsActivePort").read_text().splitlines()[0]
        env = {
            k: v for k, v in os.environ.items() if not k.startswith(("FORMMATIC_", "FORM_MEMORY_"))
        }
        env.update(FORMMATIC_HOME=str(tmp_path), FORMMATIC_CDP=f"http://127.0.0.1:{port}")
        command = [sys.executable, "-m", "formmatic"]
        opened = subprocess.check_output(
            [*command, "fill", site.as_uri(), "--compact"], env=env, timeout=15
        )
        request = json.loads(opened)
        assert "Poodle" not in request["record"] and "[expired]" in request["record"]
        assert "0000" not in request["record"]
        header, rows = json.loads(request["record"].splitlines()[0].split(" ", 2)[2])
        assert header == ["id", "breed"]
        ref, value = rows
        answer = {"id": request["questions"][0]["id"], "value": value, "evidence": [ref]}
        batch = json.dumps({"revision": request["revision"], "answers": [answer]})
        reply = subprocess.check_output(
            [*command, "answer", "-", "--compact"], env=env, input=batch, text=True, timeout=15
        )
        assert json.loads(reply)["status"] == "done"
        assert ctx.pages[0].input_value("input") == "Beagle"
        ctx.close()


def test_typed_record_fields(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    record = tmp_path / "record.json"
    record.write_text(
        json.dumps(
            {
                "demographics": {"given_name": "Robin", "family_name": "Lane"},
                "facts": [
                    {"id": "A", "fact_key": "insurance.member_id", "value": "A-3"},
                    {"id": "B", "fact_key": "education.graduation_year", "value": 2004},
                    {"id": "C", "fact_key": "vehicle", "value": {"make": "Example"}},
                    {
                        "id": "D",
                        "fact_key": "social.employer",
                        "value": "Old",
                        "valid_until": "2000-01-01",
                    },
                ],
            }
        )
    )
    with mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}), sync_playwright() as pw:
        ctx = pw.chromium.launch()
        page = ctx.new_page()
        page.set_content("""
            <label>Applicant full name<input></label>
            <label>Graduation year<input type="number"></label>
            <label>Vehicle make<input></label>
            <label>Current employer<input></label>
            <fieldset><legend>Insurance</legend><label>Member ID<input></label></fieldset>
            <fieldset><legend>Guardian</legend><label>Full name<input></label></fieldset>
        """)
        session.Session(Config(record=str(record)), page).read()
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
            "Robin Lane",
            "2004",
            "Example",
            "",
            "A-3",
            "",
        ]
        ctx.close()


if __name__ == "__main__":
    test_read_active_port_live_and_stale()
    test_resolve_modes()
    test_doctor_ok_gating()
    test_mcp_reuses_single_websocket_over_devtools_active_port()
    print("browser attach tests ok")


def test_structured_filling(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    record = tmp_path / "record.json"
    facts = [
        ("vitals.height", {"value": 170.18, "unit": "cm"}),
        ("vitals.weight", {"value": 62, "unit": "kg"}),
        ("vitals.blood_pressure", {"systolic": 120, "diastolic": 75, "unit": "mm[Hg]"}),
        ("emergency_contact", {"name": "Taylor Ray", "phone": "555-0104"}),
        ("care_team.pharmacy", {"name": "Local Shop", "phone": "555-0134"}),
    ]
    data = {
        "demographics": {
            "given_name": "Robin",
            "family_name": "Lane",
            "date_of_birth": "1996-02-29",
        },
        "contact": {"phone": "555-0101", "address": {"city": "Albany"}},
        "facts": [
            {
                "id": f"P{i}",
                "status": "known",
                "fact_key": key,
                "value": val,
                "auto_fill": key == "emergency_contact",
            }
            for i, (key, val) in enumerate(facts)
        ],
    }
    record.write_text(json.dumps(data))
    with mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}), sync_playwright() as pw:
        ctx = pw.chromium.launch()
        page = ctx.new_page()
        page.set_content("""
          <label>Home city<input id="city"></label>
          <fieldset><legend>Date of birth</legend>
            <label>Month<select><option value="">Choose</option>
              <option>February</option></select></label>
            <label>Day<select><option value="">Choose</option>
              <option>29</option></select></label>
            <label>Year<select><option value="">Choose</option>
              <option>1996</option></select></label>
          </fieldset>
          <label>Height in centimeters<input type="number"></label>
          <label>Weight in pounds<input type="number"></label>
          <label>Systolic BP<input type="number"></label>
          <label>Diastolic BP<input type="number"></label>
          <label>Emergency contact name<input></label>
          <label>Emergency contact phone<input type="tel"></label>
          <label>Pharmacy phone<input></label>
          <fieldset><legend>Guardian</legend>
            <label>Home city<input></label><label>Emergency contact name<input></label>
          </fieldset>
          <label>Date of birth (MM/DD/YYYY)<input></label>
          <label>Weight at admission (kg)<input></label>
          <label>Mobile number for reminders<input type="tel"></label>
          <button type="submit">Submit</button>
        """)
        flow = session.Session(Config(record=str(record)), page)
        flow.read()
        assert page.input_value("#city") == "Albany", "scoped home address was missed"
        values = page.locator("input,select").evaluate_all("xs => xs.map(x => x.value)")
        assert values == [
            "Albany",
            "February",
            "29",
            "1996",
            "170.18",
            "137",
            "120",
            "75",
            "Taylor Ray",
            "555-0104",
            "555-0134",
            "",
            "",
            "02/29/1996",
            "",
            "555-0101",
        ]
        assert not flow.state["errors"]
        ctx.close()


def test_partial_controls_and_units(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    record = tmp_path / "record.json"
    facts = [
        ("vitals.height", {"value": 170.18, "unit": "cm"}),
        ("vitals.weight", {"value": 85, "unit": "lb"}),
        ("vitals.blood_pressure", {"systolic": 120, "diastolic": 75, "unit": "mmHg"}),
        ("emergency_contact", {"name": "Taylor Ray", "phone": "555-0104"}),
    ]
    record.write_text(
        json.dumps(
            {
                "demographics": {"date_of_birth": "1996-02-29"},
                "facts": [
                    {"id": f"P{i}", "status": "known", "fact_key": key, "value": val}
                    for i, (key, val) in enumerate(facts)
                ],
            }
        )
    )
    with mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}), sync_playwright() as pw:
        ctx = pw.chromium.launch()
        page = ctx.new_page()
        page.set_content("""
          <fieldset><legend>Date of birth</legend>
            <label>Month<select><option value="">Choose</option><option>February</option>
            </select></label>
            <label>Day<select><option value="">Choose</option><option>28</option></select></label>
            <label>Year<select><option value="">Choose</option><option>1996</option>
            </select></label>
          </fieldset>
          <fieldset>
            <label>Height (feet)<input value="6"></label>
            <label>Height (inches)<input></label>
          </fieldset>
          <label>Height in inches<input></label>
          <label>Weight (kg)<input></label>
          <label>Emergency contact name<input></label>
          <label>Emergency contact phone<input></label>
        """)
        flow = session.Session(Config(record=str(record)), page)
        reply = flow.read()
        questions = {q["question"]: q["id"] for q in reply["questions"]}
        flow.answer(
            [
                {
                    "id": questions["Emergency contact name"],
                    "value": "555-0104",
                    "evidence": ["P3"],
                },
                {"id": questions["Weight (kg)"], "value": "85", "evidence": ["P1"]},
            ]
        )
        assert page.locator("input,select").evaluate_all("xs => xs.map(x => x.value)") == [
            "",
            "",
            "",
            "6",
            "",
            "67",
            "",
            "",
            "",
        ]
        ctx.close()


def test_list_evidence_and_status(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    record = tmp_path / "record.json"
    entries = [
        ("medication.active", {"name": "Sample A", "request_status": "active"}),
        ("medication.active", {"name": "Sample B", "request_status": "active"}),
        ("medication.past", {"name": "Stopped", "request_status": "stopped"}),
        ("allergy.food", {"substance": "Peanut", "clinical_status": "active"}),
        ("allergy.environment", {"substance": "Pollen", "clinical_status": "active"}),
        ("social.smoking_status", {"value": "Ex-smoker (finding)"}),
    ]
    facts = [
        {"id": f"F{i}", "fact_key": key, "value": value, "status": "known"}
        for i, (key, value) in enumerate(entries)
    ]
    record.write_text(json.dumps({"facts": facts}))
    with mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}), sync_playwright() as pw:
        browser_instance = pw.chromium.launch()
        html = """
          <label>Current medications<textarea></textarea></label>
          <label>Known allergies<textarea></textarea></label>
          <label>Smoking status<select><option value="">Select</option>
            <option>Never</option><option>Former</option><option>Current</option></select></label>
          <label>Medication dosage<textarea></textarea></label>
          <fieldset><legend>Guardian</legend><label>Allergies<textarea></textarea></label></fieldset>
        """
        page = browser_instance.new_page()
        page.set_content(html)
        flow = session.Session(Config(record=str(record)), page)
        flow.read()
        assert page.locator("textarea,select").evaluate_all("xs => xs.map(x => x.value)") == [
            "Sample A, Sample B",
            "Peanut, Pollen",
            "Former",
            "",
            "",
        ]
        assert flow.state["answers"][0]["evidence_fact_ids"] == ["F0", "F1"]
        facts[1]["valid_until"] = "2000-01-01"
        facts[4]["value"] = {"substance": "Unspecified (finding)", "clinical_status": "active"}
        facts[5]["status"] = "conflicted"
        record.write_text(json.dumps({"facts": facts}))
        page = browser_instance.new_page()
        page.set_content(html)
        flow = session.Session(Config(record=str(record)), page)
        flow.read()
        assert (
            page.locator("textarea,select").evaluate_all("xs => xs.map(x => x.value)") == [""] * 5
        )
        browser_instance.close()


def test_dynamic_controls(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    record = tmp_path / "record.json"
    record.write_text(
        json.dumps(
            {
                "demographics": {"given_name": "Robin", "family_name": "Lane"},
                "contact": {"email": "robin@example.test", "address": {"city": "Oakland"}},
            }
        )
    )
    with (
        mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}),
        sync_playwright() as pw,
        pw.chromium.launch() as instance,
    ):
        page = instance.new_page()
        page.set_default_timeout(2000)

        def read(html: str):
            page.goto("about:blank")
            page.set_content(html)
            return session.Session(Config(record=str(record)), page).read()

        read(
            '<fieldset><legend>Guar\u200bdian</legend><input aria-label="First name"></fieldset>'
            '<input aria-label="Applicant\u2019s first name">'
            '<input aria-label="E\u2011mail">'
            '<input aria-label="Pre\u0301nom"><input aria-label="Last\u200b name">'
        )
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
            "",
            "Robin",
            "robin@example.test",
            "Robin",
            "Lane",
        ], "invisible guardian must stay empty"
        report = read(
            """<input aria-label="First name" oninput="setTimeout(()=>
            document.body.insertAdjacentHTML('beforeend',
            '<input aria-label=Email required>'),250)">"""
        )
        assert report["status"] == "done" and page.locator("input").count() == 2
        assert page.locator("input").last.input_value() == "robin@example.test"
        page.goto("about:blank")
        page.set_content('<input aria-label="First name">')
        page.evaluate("""() => document.querySelector('input').addEventListener('input',
          () => setTimeout(()=>document.body.insertAdjacentHTML('beforeend',
            '<input aria-label=Email>'),250),{once:true})""")
        session.Session(Config(record=str(record)), page).read()
        assert page.locator("input").last.input_value() == "robin@example.test"
        report = read('<input aria-label="First name" oninput="this.remove()">')
        assert report["status"] == "incomplete" and report["unconfirmed"] == ["First name"]
        assert report["filled"]["record"] == 0 and not report["answers"]
        report = read("""<label>Identification<input required type=file hidden></label>""")
        assert report["status"] == "incomplete" and report["blocked"] == ["Identification"]
        report = read("""<button type=button role=combobox aria-controls=cities
            aria-label=City>Select</button><div role=listbox id=cities>
            <div role=option onclick="this.setAttribute('aria-selected','true')">
            Oakland</div></div>""")
        assert report["status"] == "done" and report["filled"]["record"] == 1
        report = read(
            """<input type=file required aria-label="Resume">
            <button type=button onclick="window.advanced=true">Continue</button>"""
        )
        assert (
            report["status"] == "incomplete"
            and report["blocked"]
            and not page.evaluate("window.advanced")
        )
        report = read("""<div role=listbox>
            <div role=option onclick="window.wrong=true">Oakland</div></div>
        <input role=combobox aria-controls=mine aria-label=City>
        <div role=listbox id=mine>
            <div role=option onclick="
            window.right=true;this.setAttribute('aria-selected','true')">Oakland</div></div>""")
        assert report["status"] == "done" and page.evaluate("window.right && !window.wrong")
        report = read("""<input role=combobox aria-controls=mine aria-label=City>
        <div role=listbox id=mine><div role=option>Oakland</div></div>""")
        assert report["status"] == "incomplete"
        report = read("""<div contenteditable=true role=textbox aria-label="First name"></div>
        <div role=listbox aria-label=City>
            <div role=option onclick="this.setAttribute('aria-selected','true')">
            Oakland</div></div>""")
        assert report["status"] == "done" and page.locator("[role=textbox]").inner_text() == "Robin"
        assert page.locator("[role=option]").get_attribute("aria-selected") == "true"
        started = time.monotonic()
        report = read(
            """<input aria-label="First name">
            <button type=button onclick="
            document.querySelector('input').outerHTML='<input aria-label=Email>';
            this.disabled=true">Next</button>"""
        )
        assert report["status"] == "done" and report["steps"] == 1
        assert page.locator("input").input_value() == "robin@example.test"
        assert time.monotonic() - started < 1.45
        with mock.patch.object(session, "inspect_form", wraps=session.inspect_form) as scan:
            read("<input type=email aria-label=Email>" * 25)
            assert scan.call_count <= 3
            assert page.locator("input").evaluate_all(
                "xs=>xs.every(x=>x.value==='robin@example.test')"
            )
        with mock.patch.object(session, "inspect_form", wraps=session.inspect_form) as scan:
            read("<input type=email maxlength=80 aria-label=Email>" * 10)
            assert scan.call_count <= 3
            assert page.locator("input").evaluate_all(
                "xs=>xs.every(x=>x.value==='robin@example.test')"
            )
        read("""<input type=email aria-label=Email oninput="
            document.querySelector('legend').textContent='Guardian'">
        <fieldset><legend>Applicant</legend><input aria-label="First name"></fieldset>""")
        assert page.locator("input").last.input_value() == ""


def test_mapping_and_history(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    config = Config(record=str(tmp_path / "record.json"))
    rules = tmp_path / "rules.json"
    rules.write_text(
        json.dumps(
            [
                {
                    "key": "travel.meal",
                    "labels": ["Food choice"],
                    "section": "Trip",
                    "options": {"vegan": "Plant based"},
                    "exclude": ["Guest"],
                }
            ]
        )
    )
    facts = [
        ("travel.meal", "vegan"),
        ("social.github_url", "https://example.test/robin"),
        (
            "work.history",
            [{"employer": "ABC", "title": "Engineer"}, {"employer": "XYZ", "title": "Writer"}],
        ),
        ("education.history", [{"school": "Example College", "degree": "BSc"}]),
    ]
    data = {"facts": [{"id": f"P{i}", "fact_key": k, "value": v} for i, (k, v) in enumerate(facts)]}
    Path(config.record).write_text(json.dumps(data))
    with (
        mock.patch.dict(
            os.environ, {"FORMMATIC_HOME": str(tmp_path), "FORMMATIC_MAPPINGS": str(rules)}
        ),
        sync_playwright() as pw,
        pw.chromium.launch() as instance,
    ):
        page = instance.new_page()
        page.set_default_timeout(1800)
        page.set_content("""
        <fieldset><legend>Trip</legend><select aria-label="Food choice">
          <option value="">Choose</option><option>Plant based</option></select></fieldset>
        <input type=url aria-label="GitHub URL">
        <fieldset><legend>Employment history</legend>
        <div><div><label>Company<input></label><label>Job title<input></label></div></div>
        <button type=button onclick="const box=this.previousElementSibling;
        const copy=box.firstElementChild.cloneNode(true);
        copy.querySelectorAll('input').forEach(e=>e.value='');box.append(copy)">Add job</button>
        </fieldset>
        <fieldset><legend>Education history</legend>
        <div><div><label>School<input></label><label>Degree<input></label></div></div>
        <button type=button>Add school</button></fieldset>
        <fieldset><legend>Guardian</legend><input aria-label="GitHub profile">
        <input aria-label="Food choice"></fieldset>
        """)
        flow = session.Session(config, page)
        reply = flow.read()
        assert page.locator("select,input").evaluate_all("xs=>xs.map(x=>x.value)") == [
            "Plant based",
            "https://example.test/robin",
            "ABC",
            "Engineer",
            "XYZ",
            "Writer",
            "Example College",
            "BSc",
            "",
            "",
        ]
        assert len(reply["questions"]) == 2 and not flow.state["errors"]
        assert flow.state["by"]["record"] == 4
        page.goto("about:blank")
        page.set_content('<input aria-label="GitHub URL"><input aria-label="Food choice">')
        data["facts"][1]["valid_until"] = "2001-01-01"
        Path(config.record).write_text(json.dumps(data))
        assert len(session.Session(config, page).read()["questions"]) == 2
        rules.write_text('[{"key":"bank.account","labels":["Food choice"]}]')
        with pytest.raises(ValueError, match="Invalid mapping"):
            session.Session(config, page)


def test_authorized_attachment(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    documents = import_module("formmatic.documents")
    path = tmp_path / "example.pdf"
    path.write_bytes(b"%PDF-1.4\nsynthetic\n%%EOF")
    origin = "https://form.example.test"
    with (
        mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}),
        sync_playwright() as pw,
        pw.chromium.launch() as instance,
    ):
        page = instance.new_page()
        html = '<input id=cv aria-label="Resume" type=file required accept=".pdf">'
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=html))
        page.goto(origin)
        flow = session.Session(Config(record=str(tmp_path / "r.json")), page)
        report = flow.read()
        key = report["uploads"][0]["id"]
        assert report["blocked"] == ["Resume"]
        with pytest.raises(ValueError, match="origin"):
            documents.attach(page, flow.path.name, key, path, "https://wrong.example.test")
        path.write_bytes(b"not a document")
        with pytest.raises(ValueError, match="header"):
            documents.attach(page, flow.path.name, key, path, origin)
        path.write_bytes(b"%PDF-1.4\nsynthetic\n%%EOF")
        page.evaluate("cv.replaceWith(cv.cloneNode())")
        with pytest.raises(ValueError, match="Stale"):
            documents.attach(page, flow.path.name, key, path, origin)
        key = flow.read()["uploads"][0]["id"]
        assert documents.attach(page, flow.path.name, key, path, origin)["status"] == "attached"
        assert flow.read()["status"] == "done"
        with pytest.raises(ValueError, match="occupied"):
            documents.attach(page, flow.path.name, key, path, origin)
        assert str(path) not in flow.path.read_text()
        page.reload()
        flow = session.Session(flow.config, page)
        key = flow.read()["uploads"][0]["id"]
        page.evaluate("""() => {
            cv.onchange=()=>setTimeout(()=>{
                const fresh=cv.cloneNode();
                fresh.value="";
                cv.replaceWith(fresh);
            },200);
        }""")
        with pytest.raises(ValueError, match="retain"):
            documents.attach(page, flow.path.name, key, path, origin)


def test_exact_line_evidence(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    record = tmp_path / "example.json"
    record.write_text(
        json.dumps({"facts": [{"fact_key": "pet.breed", "id": "P1", "value": "Beagle"}]})
    )
    with (
        mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}),
        sync_playwright() as pw,
        pw.chromium.launch() as instance,
    ):
        for suffix in [" amended", ""]:
            page = instance.new_page()
            page.set_content("<label>Pet breed<input></label>")
            flow = session.Session(Config(record=str(record)), page, compact=True)
            query = flow.read()
            batch = [{"id": "q1", "value": "Beagle", "evidence": query["record"] + suffix}]
            flow.answer(batch, revision=query["revision"])
            assert page.locator("input").input_value() == ("" if suffix else "Beagle")
            if not suffix:
                assert flow.state["answers"][0]["evidence_fact_ids"] == ["P1"]


def test_attach_cli(tmp_path: Path) -> None:
    with sync_playwright() as pw:
        profile = tmp_path / "chrome"
        ctx = pw.chromium.launch_persistent_context(profile, args=["--remote-debugging-port=0"])
        page = ctx.pages[0]
        origin = "https://attachments.example.test"
        page.route(
            "**/*",
            lambda route: route.fulfill(
                content_type="text/html",
                body="""
            <form onsubmit="window.sent=true;return false">
            <label>Cover letter<input type=file accept="application/pdf" required></label>
            <button>Submit</button></form>""",
            ),
        )
        page.goto(origin)
        port = (profile / "DevToolsActivePort").read_text().splitlines()[0]
        env = {
            k: v for k, v in os.environ.items() if not k.startswith(("FORMMATIC_", "FORM_MEMORY_"))
        }
        env.update(FORMMATIC_HOME=str(tmp_path), FORMMATIC_CDP=f"http://127.0.0.1:{port}")
        command = [sys.executable, "-m", "formmatic"]
        report = json.loads(
            subprocess.check_output([*command, "fill", "--compact"], env=env, timeout=15)
        )
        assert report["blocked"] == ["Cover letter"]
        path = tmp_path / "cover.pdf"
        path.write_bytes(b"%PDF-1.4\nsynthetic\n%%EOF")
        attach = [*command, "attach", report["uploads"][0]["id"], str(path), "--origin", origin]
        denied = subprocess.run(attach, env=env, capture_output=True, timeout=15, check=False)
        assert denied.returncode != 0 and page.locator("input").evaluate("e=>e.files.length") == 0
        reply = json.loads(subprocess.check_output([*attach, "--yes"], env=env, timeout=15))
        assert reply["status"] == "attached" and not page.evaluate("window.sent")
        assert page.locator("input").evaluate("e=>e.files[0].name") == "cover.pdf"
        ctx.close()


def test_distinct_people(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    record = tmp_path / "record.json"
    record.write_text(
        json.dumps(
            {
                "demographics": {"given_name": "Robin", "family_name": "Lane"},
                "contact": {"email": "robin@example.test"},
                "facts": [
                    {"id": "W", "fact_key": "work.title", "value": "Analyst", "status": "known"}
                ],
            }
        )
    )
    config = Config(record=str(record))
    with (
        mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}),
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
    ):
        page = browser.new_page()
        controls = (
            "<label>First name<input></label><label>Last name<input></label>"
            "<label>Email<input type=email></label>"
        )
        for role in (
            "Second driver",
            "Additional traveler",
            "Gift recipient",
            "Roommate",
            "Witness",
            "Referee",
            "Attendee B",
            "Unfamiliar role",
            "Guardian",
            "Other person",
        ):
            page.goto("about:blank")
            page.set_content(
                f"<form><fieldset><legend>Applicant</legend>{controls}</fieldset>"
                f"<fieldset><legend>{role}</legend>{controls}</fieldset></form>"
            )
            flow = session.Session(config, page, compact=True)
            reply = flow.read()
            assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
                "Robin",
                "Lane",
                "robin@example.test",
                "",
                "",
                "",
            ], "a separate person's fields must stay blank"
            assert reply["status"] == "needs_answers"
            assert "robin@example.test" not in reply["record"]
            result = flow.answer(
                [
                    {"id": q["id"], "value": "Robin", "evidence": ["demographics.given_name"]}
                    for q in reply["questions"]
                ],
                revision=reply["revision"],
            )
            assert len(result["needs_review"]) == 3
            assert (
                page.locator("fieldset")
                .last.locator("input")
                .evaluate_all("xs=>xs.every(x=>!x.value)")
            )
        page.goto("about:blank")
        page.set_content(
            "<section><h2>Witness</h2><label>Current position<input></label></section>"
        )
        flow = session.Session(config, page)
        reply = flow.read()
        assert reply["status"] == "needs_answers"
        flow.answer([{"id": "q1", "value": "Analyst", "evidence": ["W"]}])
        assert not page.locator("input").input_value()


def test_phone_channels_and_wrong_citation(tmp_path: Path) -> None:
    session = import_module("formmatic.session")
    record = tmp_path / "r.json"
    config = Config(record=str(record))
    data = {"contact": {"phone": "5550102"}, "demographics": {"family_name": "Lane"}}
    record.write_text(json.dumps(data))
    with (
        mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}),
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
    ):
        page = browser.new_page()
        controls = '<input aria-label="Home phone number"><input aria-label="Cell phone number">'
        page.set_content(controls + '<input aria-label="First name">')
        flow = session.Session(config, page)
        reply = flow.read()
        assert not any(page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)")), (
            "phone types must stay separate"
        )
        flow.answer(
            [
                {"id": "q1", "value": "5550102", "evidence": ["contact.phone"]},
                {"id": "q3", "value": "Lane", "evidence": ["demographics.family_name"]},
            ],
            revision=reply["revision"],
        )
        assert not any(page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)"))
        page.goto("about:blank")
        data["contact"].update(home_phone="5550111", mobile_phone="5550122")
        record.write_text(json.dumps(data))
        page.set_content(controls)
        session.Session(config, page).read()
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
            "5550111",
            "5550122",
        ]


def test_local_matching(tmp_path: Path) -> None:
    local = import_module("formmatic.local")
    session = import_module("formmatic.session")
    record = tmp_path / "record.json"
    config = Config(record=str(record))
    record.write_text(
        json.dumps(
            {
                "facts": [
                    {
                        "id": "A1",
                        "fact_key": "travel.destination",
                        "value": "Glasgow",
                        "status": "known",
                    },
                    {
                        "id": "A2",
                        "fact_key": "gym.activity",
                        "value": "Volleyball",
                        "status": "expired",
                    },
                    {
                        "id": "A3",
                        "fact_key": "travel.meal",
                        "value": "Vegetarian",
                        "auto_fill": False,
                    },
                    {"id": "A4", "fact_key": "event.activity", "value": "Jazz", "status": "known"},
                    {"id": "A5", "fact_key": "library.branch", "value": "East", "status": "known"},
                    {
                        "id": "A6",
                        "fact_key": "housing.current_landlord_name",
                        "value": "Landlord Ltd",
                        "status": "known",
                    },
                ]
            }
        )
    )
    with (
        mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}),
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
    ):
        page = browser.new_page()

        def read():
            page.goto("about:blank")
            page.set_content("""<form><input aria-label="Please enter your destination">
            <input aria-label="Activity"><input aria-label="Meal">
            <input aria-label="Current landlord name">
            <section role=group aria-label="Witness"><input aria-label="Branch"></section>
            <button type=submit onclick="window.sent=true">Submit</button></form>""")
            return local.local_fill(session.Session(config, page), "demo:1b")

        with mock.patch.object(local, "_request") as request:
            ok = {"model_info": {"test": True}}
            yes = {
                "done": True,
                "message": {"content": "[true]"},
                "prompt_eval_count": 30,
                "eval_count": 2,
            }
            request.side_effect = [ok, yes]
            reply = read()
            assert request.call_count == 2
            assert "record" not in reply and "Glasgow" not in json.dumps(reply)
            assert json.loads(request.call_args.args[1]["messages"][1]["content"]) == [
                ["Please enter your destination", "travel.destination"]
            ]
            assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
                "Glasgow",
                "",
                "",
                "",
                "",
            ]
            assert not page.evaluate("window.sent")
            for answers in [
                [{**ok, "remote_host": "example.test"}],
                [ok, {**yes, "message": {"content": "[1]"}}],
                [OSError("offline")],
            ]:
                request.side_effect = answers
                result = read()
                assert "error" in result["local"] and "record" not in result
                assert not any(page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)"))
            request.side_effect = [ok, {**yes, "message": {"content": "[false]"}}]
            assert read()["status"] == "needs_answers"
            assert not any(page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)"))


def test_local_qualifiers(tmp_path: Path) -> None:
    local = import_module("formmatic.local")
    session = import_module("formmatic.session")
    record = tmp_path / "record.json"
    config = Config(record=str(record))
    keys = [
        "travel.airport",
        "event.food",
        "event.track",
        "profile.instrument",
        "work.subject",
        "preferences.language",
    ]
    record.write_text(
        json.dumps(
            {
                "facts": [
                    {"id": str(i), "fact_key": key, "value": "Example", "status": "known"}
                    for i, key in enumerate(keys)
                ]
            }
        )
    )
    with (
        mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}),
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
    ):
        page = browser.new_page()
        labels = [
            "Departure airport",
            "Arrival airport",
            "Food allergies",
            "Track record",
            "Second instrument",
            "Subject of study",
            "Language of book",
        ]
        page.set_content("".join(f'<input aria-label="{label}">' for label in labels))
        with (
            mock.patch.object(
                local, "_classify", side_effect=AssertionError("Rejected labels reached the model")
            ),
            mock.patch.object(local, "_check"),
        ):
            local.local_fill(session.Session(config, page), "test")
        assert not any(page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)")), (
            "unsupported qualifiers must stay empty"
        )


def test_local_typed_date(tmp_path: Path) -> None:
    local = import_module("formmatic.local")
    session = import_module("formmatic.session")
    record = tmp_path / "record.json"
    config = Config(record=str(record))
    record.write_text(
        json.dumps(
            {
                "facts": [
                    {
                        "id": "T1",
                        "fact_key": "travel.departure",
                        "value": "2027-03-14",
                        "status": "known",
                    },
                    {
                        "id": "T2",
                        "fact_key": "travel.arrival",
                        "value": "Morning",
                        "status": "known",
                    },
                ]
            }
        )
    )
    with (
        mock.patch.dict(os.environ, {"FORMMATIC_HOME": str(tmp_path)}),
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
    ):
        page = browser.new_page()
        page.set_content("""<input type=date aria-label="Departure date">
        <input type=date aria-label="Arrival date">
        <input type=date aria-label="Alternate departure date">
        <input type=text aria-label="Departure date">""")
        with (
            mock.patch.object(local, "_check"),
            mock.patch.object(local, "_classify", return_value=[True]),
        ):
            local.local_fill(session.Session(config, page), "test")
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
            "2027-03-14",
            "",
            "",
            "",
        ], "a typed date needs a matching value"


def test_cited_job_fields_in_one_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    session = import_module("formmatic.session")
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    facts = [
        ("work.company", "Example Labs"),
        ("work.years_experience", "7"),
        ("social.website", "https://artist.example.test"),
    ]
    record.write_text(
        json.dumps(
            {
                "contact": {"phone": "4155550108"},
                "facts": [
                    {"id": f"F{i}", "fact_key": k, "value": v} for i, (k, v) in enumerate(facts)
                ],
            }
        )
    )
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        page.set_content("""
        <input type=tel aria-label="Phone">
        <input aria-label="Current company" autocomplete=organization>
        <input type=number aria-label="Years of experience">
        <input type=url aria-label="Personal website">
        <input aria-label="Referral code">
        <input aria-label="Years of experience in accounting">
        <fieldset><legend>Guardian</legend><input aria-label="Current company"></fieldset>
        """)
        with mock.patch.object(session, "apply_batch", wraps=session.apply_batch) as batch:
            flow = session.Session(Config(record=str(record)), page)
            reply = flow.read()
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
            "4155550108",
            "Example Labs",
            "7",
            "https://artist.example.test",
            "",
            "",
            "",
        ]
        assert len(reply["questions"]) == 3
        assert [a["evidence_fact_ids"] for a in flow.state["answers"]] == [
            ["contact.phone"],
            ["F0"],
            ["F1"],
            ["F2"],
        ]
        assert batch.call_count == 1 and len(batch.call_args.args[1]) == 4


def test_heading_starts_next_subject(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    session = import_module("formmatic.session")
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    record.write_text(
        json.dumps(
            {
                "contact": {"phone": "4155550108"},
                "facts": [
                    {
                        "id": "E",
                        "fact_key": "emergency_contact",
                        "status": "known",
                        "auto_fill": True,
                        "value": {"phone": "5105550166"},
                    }
                ],
            }
        )
    )
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        page.set_content("""
        <label>Phone<input type=tel autocomplete=tel></label>
        <h2>Emergency contact</h2><label>Phone<input type=tel></label>
        <div role=heading>Guardian</div><label>Phone<input type=tel></label>
        """)
        session.Session(Config(record=str(record)), page).read()
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
            "4155550108",
            "5105550166",
            "",
        ]


def test_select_only_combobox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    session = import_module("formmatic.session")
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    record.write_text(json.dumps({"contact": {"address": {"state": "Oregon"}}}))
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        page.set_content("""
        <input aria-label=State id=region readonly role=combobox aria-controls=states
          aria-expanded=false onclick="states.hidden=false;this.ariaExpanded='true'">
        <div role=listbox hidden id=states>
          <div role=option>Ohio</div>
          <div role=option onclick="region.value=this.textContent;states.hidden=true;
            region.ariaExpanded='false'">Oregon</div>
        </div>
        <input readonly aria-label=State>
        <input readonly aria-readonly=true role=combobox aria-label=State aria-controls=states>
        """)
        reply = session.Session(Config(record=str(record)), page).read()
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == ["Oregon", "", ""]
        assert reply["status"] == "done" and reply["filled"]["record"] == 1


def test_rules_only_never_requests_inference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = import_module("formmatic.local")
    session = import_module("formmatic.session")
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    record.write_text(
        json.dumps(
            {
                "facts": [
                    {
                        "id": "A",
                        "fact_key": "travel.destination",
                        "value": "Coral Bay",
                        "status": "known",
                    },
                    {"id": "B", "fact_key": "travel.meal", "value": "Rice", "auto_fill": False},
                    {
                        "id": "C",
                        "fact_key": "work.annual_income",
                        "value": "10000",
                        "status": "known",
                    },
                ]
            }
        )
    )
    with (
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
        mock.patch.object(local, "_request", side_effect=AssertionError("model request")),
    ):
        page = browser.new_page()
        page.set_content("""
        <input aria-label="Destination"><input aria-label="Previous destination">
        <input aria-label="Meal"><input aria-label="Monthly income">
        <fieldset><legend>Guest</legend><input aria-label="Destination"></fieldset>
        """)
        result = local.local_fill(session.Session(Config(record=str(record)), page), "rules-only")
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
            "Coral Bay",
            "",
            "",
            "",
            "",
        ]
        assert result["local"]["calls"] == 0 and "record" not in result


def test_optional_field_model_needs_independent_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = import_module("formmatic.session")
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    record.write_text(json.dumps({"contact": {"email": "alex@example.test"}}))
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        for category, score, expected in [
            ("Email", 8, "alex@example.test"),
            ("Email", 1, ""),
            ("CC Name", 8, ""),
        ]:
            model = tmp_path / f"{category}-{score}.json"
            model.write_text(
                json.dumps({"classes": [category, "Other"], "weights": {}, "intercept": [score, 0]})
            )
            monkeypatch.setenv("FORMMATIC_FIELD_MODEL", str(model))
            page.goto("about:blank")
            page.set_content("""
            <input id=email required autocomplete=email>
            <input name=email>
            <input name=guardian_email autocomplete=email>
            <input name=email autocomplete=email class="guardian-contact">
            <fieldset><legend>Guardian</legend><input name=email autocomplete=email></fieldset>
            <input aria-label="Question" class="do-not-send" value="private-existing">
            """)
            reply = session.Session(Config(record=str(record)), page, compact=True).read()
            assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
                expected,
                "",
                "",
                "",
                "",
                "private-existing",
            ]
            assert "do-not-send" not in json.dumps(reply)
            if category.startswith("CC"):
                assert reply["status"] == "incomplete"


def test_job_resolution_respects_conflicts_and_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = import_module("formmatic.session")
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    record.write_text(
        json.dumps(
            {
                "work": {"company": "Old Co"},
                "social": {"employer": "New Co", "website": "javascript:alert(1)"},
                "facts": [
                    {
                        "id": "Y",
                        "fact_key": "work.years_experience",
                        "value": "12",
                        "auto_fill": False,
                    }
                ],
            }
        )
    )
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        page.set_content("""
        <input aria-label="Current company">
        <input aria-label="Personal website">
        <input aria-label="Years of experience">
        """)
        reply = session.Session(Config(record=str(record)), page).read()
        assert len(reply["questions"]) == 3
        assert not any(page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)"))


def test_inert_metadata_does_not_delay_static_forms() -> None:
    inspect = import_module("fill_tools.inspect_form").inspect_form
    observe = import_module("fill_tools.apply_form").needs_observation
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        page.set_content("""
        <script type="application/ld+json">{"name":"Example"}</script>
        <input aria-label=Email>
        """)
        assert not observe(page, inspect(page))
        page.evaluate("""() => document.querySelector('input').addEventListener(
            'input', () => setTimeout(() => document.body.append('ready'), 250))""")
        assert observe(page, inspect(page))


def test_batch_rechecks_a_formatted_phone_before_continuing() -> None:
    inspect = import_module("fill_tools.inspect_form").inspect_form
    apply = import_module("fill_tools.apply_form").apply_batch
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        page.set_content("""
        <input aria-label="Phone" type=tel><input aria-label="Email" type=email>
        <script>
        const phone = document.querySelector("input");
        phone.addEventListener("input", () => phone.value = "(415) 555-0136");
        phone.addEventListener("change", () => window.confirmed = true);
        </script>
        """)
        phone, email = inspect(page).fields
        assert apply(page, [(phone, "4155550136"), (email, "alex@example.test")]) == [True]
        assert page.evaluate("window.confirmed")
        assert page.locator("input").last.input_value() == ""
        page.locator("input").first.evaluate("el => el.value = ''")
        phone = inspect(page).fields[0]
        assert apply(page, [(phone, "4155550135"), (email, "alex@example.test")]) == [False]


def test_specific_experience_is_not_a_career_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = import_module("formmatic.session")
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    fact = {"id": "Y", "fact_key": "work.years_experience", "value": "7"}
    record.write_text(json.dumps({"facts": [fact]}))
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        page.set_content("""
        <fieldset><legend>Accounting</legend>
          <input aria-label="Years of experience" type=number>
        </fieldset>
        <input aria-label="Total years of experience"><small>Python only</small>
        """)
        session.Session(Config(record=str(record)), page).read()
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == ["", ""]


@pytest.mark.parametrize("model", ["rules-only", "demo:1b"])
def test_local_exact_before_inference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    local = import_module("formmatic.local")
    session = import_module("formmatic.session")
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    keys = [
        "travel.airline",
        "travel.destination",
        "volunteer.availability",
        "volunteer.interests",
        "library.branch",
    ]
    values = ["Air Example", "Lyon", "Tuesdays", "Baking", "West"]
    record.write_text(
        json.dumps(
            {
                "facts": [
                    {"id": str(i), "fact_key": k, "value": v, "status": "known"}
                    for i, (k, v) in enumerate(zip(keys, values, strict=True))
                ]
            }
        )
    )
    with (
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
        mock.patch.object(
            local, "_request", side_effect=AssertionError("exact fields require no inference")
        ),
    ):
        page = browser.new_page()
        page.set_content("""
        <input aria-label="Airline"><input aria-label="Destination">
        <input aria-label="Availability"><input aria-label="Volunteer interests">
        <input aria-label="Preferred branch"><input aria-label="Signature">
        """)
        report = local.local_fill(session.Session(Config(record=str(record)), page), model)
        assert report["local"]["calls"] == 0
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [*values, ""]


def test_local_question_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local = import_module("formmatic.local")
    session = import_module("formmatic.session")
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    questions = {
        "Where are you travelling to?": "travel.destination",
        "Which carrier are you flying with?": "travel.airline",
        "What food option would you like?": "event.meal",
        "What breed is your pet?": "pet.breed",
        "Which library branch do you prefer?": "library.branch",
        "What sort of volunteering interests you?": "volunteer.interests",
        "What is your preferred gym activity?": "gym.activity",
        "Which format would you prefer?": "library.format",
    }
    blocked = [
        "Where are you travelling from?",
        "Which carrier handles your insurance?",
        "What food allergies do you have?",
        "What breed is their pet?",
        "Which library branch did you previously use?",
        "Which branch code do you prefer?",
        "What is your monthly income?",
        "What is your password?",
        "What is your hobby?",
        "What is your meal budget?",
        "Which course do you prefer?",
    ]
    keys = [
        *questions.values(),
        "work.annual_income",
        "profile.hobby",
        "gym.course",
        "event.course",
        "vehicle.color",
    ]
    facts = [
        {
            "id": str(i),
            "fact_key": k,
            "value": f"Value{i}",
            "status": "known",
            "auto_fill": k != "profile.hobby",
        }
        for i, k in enumerate(keys)
    ]
    record.write_text(json.dumps({"facts": facts}))
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        page.set_content(
            "".join(f'<input aria-label="{label}">' for label in [*questions, *blocked])
            + '<input aria-label="Vehicle color">'
            + "<fieldset><legend>Guest</legend>"
            + '<input aria-label="What is your destination?"></fieldset>'
        )
        with mock.patch.object(local, "_request") as request:
            request.side_effect = [
                {"model_info": {"test": True}},
                {
                    "done": True,
                    "message": {"content": json.dumps([True] * len(questions))},
                    "prompt_eval_count": 40,
                    "eval_count": 9,
                },
            ]
            reply = local.local_fill(session.Session(Config(record=str(record)), page), "demo:1b")
            assert reply["local"]["calls"] == 1
            assert json.loads(request.call_args.args[1]["messages"][1]["content"]) == [
                [label, key] for label, key in questions.items()
            ]
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
            *[f"Value{i}" for i in range(len(questions))],
            *([""] * len(blocked)),
            facts[-1]["value"],
            "",
        ]


@pytest.mark.parametrize("apostrophe", ["'", "\u2019"])
def test_local_possessive_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, apostrophe: str
) -> None:
    local = import_module("formmatic.local")
    session = import_module("formmatic.session")
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    facts = {"pet.breed": "Beagle", "vehicle.color": "Blue", "volunteer.interests": "Gardening"}
    record.write_text(
        json.dumps(
            {
                "facts": [
                    {"id": str(i), "fact_key": key, "value": value, "status": "known"}
                    for i, (key, value) in enumerate(facts.items())
                ]
            }
        )
    )
    pet = f"What is your pet{apostrophe}s breed?"
    car = f"Your vehicle{apostrophe}s color"
    blocked = [
        f"What is their pet{apostrophe}s breed?",
        f"What is your guest{apostrophe}s pet{apostrophe}s breed?",
        f"What is your volunteer{apostrophe}s interests?",
        f"What is your pet{apostrophe}s previous breed?",
        f"What is your pet{apostrophe}s registration code?",
        f"What is your pet{apostrophe}s age?",
        f"What is your pets{apostrophe} breed?",
    ]
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        page.set_content(
            "".join(f'<input aria-label="{label}">' for label in [pet, car, *blocked])
            + f'<fieldset><legend>Guardian</legend><input aria-label="{pet}"></fieldset>'
        )
        with mock.patch.object(local, "_request") as request:
            request.side_effect = [
                {"model_info": {"test": True}},
                {
                    "done": True,
                    "message": {"content": "[true,true]"},
                    "prompt_eval_count": 35,
                    "eval_count": 5,
                },
            ]
            result = local.local_fill(session.Session(Config(record=str(record)), page), "demo:1b")
            assert result["local"]["calls"] == 1
            assert json.loads(request.call_args.args[1]["messages"][1]["content"]) == [
                ["What is your pet's breed?", "pet.breed"],
                ["Your vehicle's color", "vehicle.color"],
            ]
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
            "Beagle",
            "Blue",
            *([""] * (len(blocked) + 1)),
        ]
