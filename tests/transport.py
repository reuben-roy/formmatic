"""Time the real CLI and a live stdio MCP process on the same disposable Chromium tab."""

import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from selectors import EVENT_READ, DefaultSelector

from measure import Data, fixture, tokens
from playwright.sync_api import sync_playwright

COMMAND = [sys.executable, "-m", "formmatic"]


def rpc(server: subprocess.Popen[str], request: Data) -> Data:
    assert server.stdin and server.stdout
    server.stdin.write(json.dumps({"jsonrpc": "2.0", **request}) + "\n")
    server.stdin.flush()
    if "id" not in request:
        return {}
    with DefaultSelector() as selector:
        selector.register(server.stdout, EVENT_READ)
        if not selector.select(timeout=10):
            raise TimeoutError("MCP response")
    return json.loads(server.stdout.readline())["result"]


def run(home: Path) -> Data:
    site = home / "form.html"
    site.write_text("""
        <form onsubmit="event.preventDefault();window.sent=true">
        <label>First name<input name="first"></label>
        <label>Last name<input name="last"></label>
        <label>Email<input name="email"></label>
        <label>City<input name="city"></label>
        <button type="submit">Submit</button></form>
    """)
    (home / "record.json").write_text(json.dumps(fixture(0)))
    with sync_playwright() as pw:
        profile = home / "chrome"
        context = pw.chromium.launch_persistent_context(
            profile, headless=True, args=["--remote-debugging-port=0"]
        )
        port = (profile / "DevToolsActivePort").read_text().splitlines()[0]
        page = context.pages[0]
        url = site.as_uri()
        page.goto(url)
        env = {
            k: v for k, v in os.environ.items() if not k.startswith(("FORMMATIC_", "FORM_MEMORY_"))
        }
        env.update(FORMMATIC_HOME=str(home), FORMMATIC_CDP=f"http://127.0.0.1:{port}")
        times: dict[str, list[float]] = {"cli": [], "mcp": [], "mcp_restart": []}
        with subprocess.Popen(
            [*COMMAND, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env
        ) as server:
            rpc(
                server,
                {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            )
            rpc(server, {"method": "notifications/initialized"})
            seq = 1
            result: Data = {}
            reply: Data = {}
            for run_id in range(8):
                for arm in list(times)[:: 1 if run_id % 2 else -1]:
                    page.reload()
                    start = time.perf_counter()
                    if arm == "cli":
                        result = json.loads(
                            subprocess.check_output([*COMMAND, "fill", url], env=env, timeout=15)
                        )
                    else:
                        seq += 1
                        reply = rpc(
                            server,
                            {
                                "id": seq,
                                "method": "tools/call",
                                "params": {
                                    "name": "fill_form",
                                    "arguments": {"url": url, "restart": arm == "mcp_restart"},
                                },
                            },
                        )
                        result = reply["structuredContent"]
                    elapsed = 1000 * (time.perf_counter() - start)
                    assert result["filled"]["record"] == 4 and not result["errors"]
                    assert page.evaluate(
                        "Array.from(document.querySelectorAll('input'),x=>x.value)"
                    ) == ["Robin", "Lane", "robin@example.test", "Oakland"]
                    assert not page.evaluate("window.sent")
                    if run_id:
                        times[arm].append(round(elapsed, 2))
            assert server.stdin
            server.stdin.close()
            server.wait(timeout=10)
        context.close()
    return {
        "median_ms": {k: statistics.median(v) for k, v in times.items()},
        "samples_ms": times,
        "done_tokens": tokens(result),
        "mcp_result_tokens": tokens(reply),
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(run(Path(folder)), indent=2))
