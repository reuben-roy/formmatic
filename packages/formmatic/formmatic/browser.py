"""The browser formmatic fills forms in: Chrome (or Edge/Brave/Chromium) reachable over CDP.

By default (`cdp = "auto"`), formmatic attaches to your everyday browser if you enabled remote debugging at
`chrome://inspect/#remote-debugging` (Chrome 144+ writes `DevToolsActivePort` into its user-data dir) — it does not
start a separate browser by default; if none is found it says so and stops. Discovery scans the standard user-data
directories, so a browser your agent launched with a custom profile temp dir is reached by naming its endpoint
explicitly instead.

You can also set `cdp` to:
  - a browser name ("chrome", "chrome-beta", "chrome-canary", "chromium", "edge", "brave") to require that browser
  - "managed" to always use formmatic's own Chrome on port 9333
  - a user-data directory or `DevToolsActivePort` file path
  - an explicit `ws://...` or `http://...` CDP endpoint
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

from .config import MANAGED_CDP, Config

CANDIDATES = {
    "darwin": [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    ],
    "linux": [
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
    ],
    "win32": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ],
}

INSPECT_URLS = {
    "edge": "edge://inspect/#remote-debugging",
    "brave": "brave://inspect/#remote-debugging",
}


def user_data_dirs(platform: str | None = None) -> dict[str, Path]:
    plat = platform or sys.platform
    home = Path.home()
    if plat == "darwin":
        support = home / "Library/Application Support"
        return {
            "chrome": support / "Google/Chrome",
            "chrome-beta": support / "Google/Chrome Beta",
            "chrome-canary": support / "Google/Chrome Canary",
            "chromium": support / "Chromium",
            "edge": support / "Microsoft Edge",
            "brave": support / "BraveSoftware/Brave-Browser",
        }
    if plat == "win32":
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        return {
            "chrome": local / "Google/Chrome/User Data",
            "chrome-beta": local / "Google/Chrome Beta/User Data",
            "chrome-canary": local / "Google/Chrome SxS/User Data",
            "chromium": local / "Chromium/User Data",
            "edge": local / "Microsoft/Edge/User Data",
            "brave": local / "BraveSoftware/Brave-Browser/User Data",
        }
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return {
        "chrome": cfg / "google-chrome",
        "chrome-beta": cfg / "google-chrome-beta",
        "chrome-canary": cfg / "google-chrome-unstable",
        "chromium": cfg / "chromium",
        "edge": cfg / "microsoft-edge",
        "brave": cfg / "BraveSoftware/Brave-Browser",
    }


def _tcp_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def read_active_port(path: Path) -> str | None:
    """Read Chrome's DevToolsActivePort file and verify the port is actually listening."""
    port_file = path if path.name == "DevToolsActivePort" else path / "DevToolsActivePort"
    try:
        lines = [line.strip() for line in port_file.read_text().splitlines() if line.strip()]
    except OSError:
        return None
    if not lines:
        return None
    try:
        port = int(lines[0])
    except ValueError:
        return None
    if not (1 <= port <= 65535):
        return None
    ws_path = lines[1] if len(lines) > 1 else "/devtools/browser"
    if not ws_path.startswith("/"):
        return None
    # DevToolsActivePort can outlive Chrome after quit or toggling off; verify a listener exists.
    if not _tcp_open("127.0.0.1", port):
        return None
    return f"ws://127.0.0.1:{port}{ws_path}"


def find_everyday_browser(channel: str | None = None) -> tuple[str, str] | None:
    """Find a running everyday Chromium browser with remote debugging enabled."""
    dirs = user_data_dirs()
    if channel is not None:
        key = channel.lower()
        folder = dirs.get(key)
        if folder is None:
            return None
        ws = read_active_port(folder)
        return (key, ws) if ws else None
    for name, folder in dirs.items():
        ws = read_active_port(folder)
        if ws:
            return name, ws
    return None


def find_chrome(config: Config) -> str | None:
    if config.chrome:
        return config.chrome
    for candidate in CANDIDATES.get(sys.platform, CANDIDATES["linux"]):
        found = shutil.which(candidate) or (candidate if Path(candidate).exists() else None)
        if found:
            return found
    try:  # Playwright's own Chromium, if `playwright install chromium` was run
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            path = pw.chromium.executable_path
        return path if Path(path).exists() else None
    except Exception:
        return None


def _http_reachable(url: str) -> bool:
    try:
        urllib.request.urlopen(f"{url.rstrip('/')}/json/version", timeout=1)
        return True
    except OSError:
        return False


def _ws_reachable(url: str) -> bool:
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "wss" else 80)
    return _tcp_open(host, port)


def resolve(config: Config) -> tuple[str, str]:
    """Resolve `config.cdp` to `(mode, endpoint)` without launching a browser."""
    target = (config.cdp or "auto").strip()
    lower = target.lower()
    if lower == "auto":
        found = find_everyday_browser()
        if found:
            return f"everyday:{found[0]}", found[1]
        raise RuntimeError(
            "No Chromium browser with remote debugging is running. formmatic attaches to the browser of your "
            "agent/session (or your everyday Chrome with remote debugging enabled at chrome://inspect/#remote-debugging); "
            "it does not start a separate browser by default. Start that browser, or set FORMMATIC_CDP/--cdp explicitly "
            "(including 'managed' for formmatic's own Chrome)."
        )
    if lower == "managed":
        return "managed", MANAGED_CDP
    if lower in user_data_dirs():
        found = find_everyday_browser(lower)
        if found:
            return f"everyday:{found[0]}", found[1]
        inspect_url = INSPECT_URLS.get(lower, "chrome://inspect/#remote-debugging")
        raise RuntimeError(
            f"Could not attach to {lower}. Open {inspect_url} in {lower} and enable remote debugging, "
            f"or run `formmatic setup --cdp auto`."
        )
    if lower.startswith(("ws://", "wss://")):
        return "cdp", target
    if lower.startswith(("http://", "https://")):
        return "cdp", target
    candidate = Path(target).expanduser()
    if candidate.exists():
        ws = read_active_port(candidate)
        if ws:
            return "everyday:custom", ws
        raise RuntimeError(
            f"No live DevToolsActivePort found at {candidate}. Enable chrome://inspect/#remote-debugging in that browser."
        )
    raise RuntimeError(
        f"Unrecognized browser target {target!r}. Use auto, chrome, edge, brave, managed, or a ws:///http:// CDP URL."
    )


def reachable(cdp: str) -> bool:
    target = (cdp or "auto").strip()
    lower = target.lower()
    if lower == "auto":
        return bool(find_everyday_browser())
    if lower == "managed":
        return _http_reachable(MANAGED_CDP)
    if lower in user_data_dirs():
        return bool(find_everyday_browser(lower))
    if lower.startswith(("ws://", "wss://")):
        return _ws_reachable(target)
    if lower.startswith(("http://", "https://")):
        return _http_reachable(target)
    candidate = Path(target).expanduser()
    if candidate.exists():
        return bool(read_active_port(candidate))
    return False


def start(config: Config) -> str:
    """Resolve the browser endpoint, starting formmatic's managed Chrome if needed. Returns the CDP endpoint."""
    _, endpoint = resolve(config)
    if endpoint.startswith(("ws://", "wss://")):
        if not _ws_reachable(endpoint):
            raise RuntimeError(f"no browser answers at {endpoint}")
        return endpoint
    if _http_reachable(endpoint):
        return endpoint
    address = urlparse(endpoint)
    if address.hostname not in ("127.0.0.1", "localhost"):
        raise RuntimeError(
            f"no browser answers at {endpoint}, and formmatic only starts one on this machine"
        )
    chrome = find_chrome(config)
    if not chrome:
        raise RuntimeError(
            "no Chrome, Chromium or Edge found. Install one, or run: python -m playwright install chromium"
        )
    profile = config.home / "chrome"
    profile.mkdir(parents=True, exist_ok=True)
    args = [
        chrome,
        f"--remote-debugging-port={address.port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "about:blank",
    ]
    if config.headless:
        args.insert(1, "--headless=new")
    subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        env={**os.environ},
    )
    for _ in range(150):
        if _http_reachable(endpoint):
            return endpoint
        time.sleep(0.1)
    raise RuntimeError(f"Chrome did not open its debugging port at {endpoint}")


def _flagged(page) -> bool:
    try:
        return bool(page.evaluate("() => !!window.__formmatic"))
    except Exception:
        return False


def _matches(page_url: str, wanted: str) -> bool:
    return page_url == wanted or wanted.rstrip("/") == page_url.rstrip("/")


def _select_page(browser, url: str | None = None, *, navigate: bool = False):
    """Find the tab showing `url` (opening one if needed), or the most recent active tab when no URL is given."""
    pages = [p for c in browser.contexts for p in c.pages]
    shown = [
        p
        for p in pages
        if not p.url.startswith(("about:", "chrome:", "chrome-extension:", "devtools:"))
    ]
    if url:
        # Filter by URL before evaluating JS so we don't wake unrelated tabs in an everyday browser.
        matching = [p for p in reversed(shown) if _matches(p.url, url)]
        page = next((p for p in matching if _flagged(p)), None) or (
            matching[0] if matching else None
        )
        if page is None or navigate:
            page = (
                page
                or next((p for p in pages if p.url == "about:blank"), None)
                or (browser.contexts[0] if browser.contexts else browser.new_context()).new_page()
            )
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_function(
                """() => {
                    const controls = 'input,select,textarea,iframe,[role=radiogroup],' +
                      '[role=combobox],[role=listbox],[contenteditable=true]';
                    return [...document.querySelectorAll(controls)]
                      .some(e => e.getClientRects().length) ||
                      [...document.querySelectorAll('*')]
                        .some(e => e.shadowRoot?.querySelector(controls));
                }""",
                timeout=5000,
            )
    else:
        if not shown:
            raise RuntimeError("no form is open. Give the form's URL.")
        page = next((p for p in reversed(shown) if _flagged(p)), shown[-1])
    page.bring_to_front()
    return page


class BrowserPool:
    """Keeps one CDP WebSocket open across calls in a long-lived process (like `formmatic mcp`).

    Chrome's `chrome://inspect/#remote-debugging` permission prompt fires once per WebSocket connection, so
    reusing one connection means the user approves once per session instead of on every `fill_form` / `answer_fields`.
    """

    def __init__(self) -> None:
        self._pw = None
        self._browser = None
        self._endpoint: str | None = None

    def _connect(self, endpoint: str):
        if (
            self._browser is not None
            and self._endpoint == endpoint
            and self._browser.is_connected()
        ):
            return self._browser
        self._drop_browser()
        if self._pw is None:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.connect_over_cdp(endpoint)
        self._endpoint = endpoint
        return self._browser

    def _drop_browser(self) -> None:
        if self._browser is not None:
            try:
                self._browser.close()  # disconnects; the browser and its tabs stay open
            except Exception:
                pass
            self._browser = None
            self._endpoint = None

    def page(self, config: Config, url: str | None = None, *, navigate: bool = False):
        endpoint = start(config)
        reused = (
            self._browser is not None
            and self._endpoint == endpoint
            and self._browser.is_connected()
        )
        try:
            browser = self._connect(endpoint)
            return _select_page(browser, url, navigate=navigate)
        except Exception:
            if not reused:
                self._drop_browser()
                raise
            # Cached connection went stale (e.g. Chrome restarted); reconnect once.
            self._drop_browser()
            browser = self._connect(start(config))
            return _select_page(browser, url, navigate=navigate)

    def close(self) -> None:
        self._drop_browser()
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None


@contextmanager
def page_for(config: Config, url: str | None = None, *, navigate: bool = False):
    """The tab showing `url` (opened if no tab shows it), or the most recent non-blank tab when no URL is given."""
    from playwright.sync_api import sync_playwright

    endpoint = start(config)
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(endpoint)
        try:
            yield _select_page(browser, url, navigate=navigate)
        finally:
            browser.close()  # disconnects; the browser and its tabs stay open
