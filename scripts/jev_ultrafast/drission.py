"""DrissionPage backend: the same loop over a DrissionPage tab instead of Browser Harness.

Only the transport changes. DrissionPage carries each CDP call (`tab.run_cdp`), and the snapshot, guards,
hit-testing, and execution stay in `browser.py`. DrissionPage connects to Chrome over its debugging port and
launches Chrome on that port when nothing is listening. All of its tabs, listeners, and out-of-process frames
share one browser WebSocket (drission_transport), so Chrome's "Allow remote debugging" prompt appears at most
once per process.

DrissionPage is a separate package with its own license (personal, learning, and non-profit use; commercial
use needs the author's authorization). It is an optional dependency and is imported only here.
"""

import json
import socket
import time
import urllib.request
from pathlib import Path

from .browser import NAVIGATE_TIMEOUT_S, Browser, StalePage, browser_operation
from .uploads import AuthorizedUploads

# DrissionPage errors raised when the page navigates away or detaches during a call.
STALE_ERRORS = {"ContextLostError", "PageDisconnectedError"}


def running_user_agent(address, timeout=1):
    """The user agent of a Chrome already listening on `address`, or None."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://{address}/json/version", timeout=timeout) as response:
            return json.load(response).get("User-Agent", "")
    except (OSError, ValueError):
        return None


def occupied(address, timeout=1):
    host, _, port = address.rpartition(":")
    with socket.socket() as probe:
        probe.settimeout(timeout)
        return probe.connect_ex((host, int(port))) == 0


# Chrome writes "<port>\n/devtools/browser/<id>" here while remote debugging is on, including the UI-enabled mode.
ACTIVE_PORT_FILES = [Path.home() / ".config" / name / "DevToolsActivePort"
                     for name in ("google-chrome", "google-chrome-beta", "google-chrome-unstable", "chromium")]


def browser_websocket(address):
    """The browser WebSocket URL for a port without HTTP discovery: the exact path from a local Chrome profile's
    DevToolsActivePort when its port matches, else Chrome's generic `/devtools/browser`."""
    host, _, port = address.rpartition(":")
    if host in {"127.0.0.1", "localhost"}:
        for path in ACTIVE_PORT_FILES:
            try:
                lines = path.read_text().split()
            except OSError:
                continue
            if len(lines) == 2 and lines[0] == port and lines[1].startswith("/devtools/browser/"):
                return f"ws://{address}{lines[1]}"
    return f"ws://{address}/devtools/browser"


def connect(port=9222, address=None):
    """A DrissionPage `Chromium` on `port` (or `address` such as '127.0.0.1:9222' or a browser websocket URL).

    Attach to an existing browser without relaunching it, even if DrissionPage's launch settings differ.
    A busy port without HTTP discovery is tried over its browser WebSocket. Only a free port can launch Chrome.
    """
    from DrissionPage import Chromium, ChromiumOptions

    from .drission_transport import install

    install()

    def existing_options(endpoint):
        options = ChromiumOptions().set_address(endpoint).existing_only().new_env(False)
        # 4.1.1.4 can call Chromium.quit on a headless mismatch even with existing_only.
        # Suppress that launch-time check; no user-agent override is sent to Chrome.
        options._ua_set = True
        return options

    address = address or f"127.0.0.1:{port}"
    if address.startswith(("ws://", "wss://")):
        return Chromium(existing_options(address))
    agent = running_user_agent(address)
    if agent is not None:
        return Chromium(existing_options(address).headless("headless" in agent.lower()))
    if occupied(address):
        websocket = browser_websocket(address)
        try:
            return Chromium(existing_options(websocket))
        except Exception as error:
            raise RuntimeError(
                f"Port {address} is in use but answers no HTTP discovery, and {websocket} failed ({error}). "
                "It will not be replaced. Pass address='ws://host:port/devtools/browser/<id>' and approve Chrome's "
                "remote-debugging prompt if it appears."
            ) from error
    return Chromium(address)


class DrissionBrowser(Browser):
    """A `Browser` whose CDP calls go through a DrissionPage tab.

    `DrissionBrowser.open(browser, url)` owns a new background tab and closes it on `close()`.
    `DrissionBrowser.from_tab(tab)` wraps a tab the caller keeps; `close()` leaves it alone.
    """

    def __init__(self, tab, *, owned=False, metrics=False):
        self.tab = tab
        self.tab_id = tab.tab_id  # the page target this object drives; pins a pending decision to it
        self.target = tab.tab_id if owned else None
        self.session = tab.tab_id  # a label only; DrissionPage owns the real CDP session
        self.after_input = None
        self.uploads = AuthorizedUploads(())
        self._frame_contexts = None
        self._frame_pages = {}
        if metrics:
            self.call("Emulation.setDeviceMetricsOverride", width=1120, height=780, deviceScaleFactor=1, mobile=False)
        # Keep rAF/menus rendering in a background tab without activating the user's Chrome tab.
        self.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self._track_requests()
        self.owned = owned
        self._released = False

    @classmethod
    def open(cls, browser, url):
        """Load `url` in a new background tab that this object owns."""
        # A window of its own renders frames; see Browser.__init__.
        # DrissionPage's websocket-only new_tab path uses window.open and rejects
        # about:blank. CDP creates the owned target without that JS workaround.
        target = browser._run_cdp("Target.createTarget", url="about:blank",
                                  newWindow=True, background=True)["targetId"]
        # Attaching in the same instant as creation can lose the race with Chrome's target registry.
        # Polling the registry is read-only; the target itself is created exactly once.
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            infos = browser._run_cdp("Target.getTargets")["targetInfos"]
            if any(info["targetId"] == target and info["type"] == "page" for info in infos):
                break
            time.sleep(0.02)
        try:
            tab = browser.get_tab(target)
            page = cls(tab, owned=True, metrics=True)
            page.call("Page.navigate", url=url, _timeout=NAVIGATE_TIMEOUT_S)
            page._wait_ready()
            return page
        except BaseException:
            try:
                browser._run_cdp("Target.closeTarget", targetId=target)
            except Exception:
                pass  # the connection may be gone too; the error that caused the shutdown is what matters
            raise

    @classmethod
    def from_tab(cls, tab):
        return cls(tab)

    def call(self, method, _timeout=None, **params):
        if _timeout:
            params["_timeout"] = _timeout  # DrissionPage's per-call response timeout
        try:
            return self.tab.run_cdp(method, **params)
        except Exception as error:
            if type(error).__name__ in STALE_ERRORS:
                # The document went away mid-call, the same condition Browser reports as a stale page.
                raise StalePage("Document changed during the call") from error
            raise

    def _operate(self, request):
        return browser_operation({**request, "call": self.call})

    def _wait_ready(self, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.evaluate("document.readyState") == "complete":
                    return
            except StalePage:
                pass
            time.sleep(0.02)

    def close(self):
        """Release frame helper sessions and close only an owned tab.

        Borrowed tabs and DrissionPage's own CDP sessions remain open. Focus
        emulation is restored because that shared session outlives this wrapper.
        """
        if self._released:
            return
        self._released = True
        try:
            if self._frame_contexts is not None:
                self._frame_contexts.close()
        finally:
            self._frame_contexts = None
            self._frame_pages.clear()
            if self.target:
                try:
                    self.tab.close()
                finally:
                    self.target = None
            elif not self.owned:
                try:
                    self.call("Emulation.setFocusEmulationEnabled", enabled=False)
                except Exception:
                    pass  # the tab may already be gone


def wait_for_response(tab, match, timeout=15):
    """Return the first completed packet matching a caller's predicate, or None.

    Start tab.listen with a narrow URL/method filter immediately before input.
    A missing receipt is not proof that the action failed.
    """
    listener = tab.listen
    if not listener.listening:
        raise RuntimeError("Start tab.listen before the action; cannot verify past requests.")
    deadline = time.monotonic() + timeout
    while listener.listening:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        packet = next(listener.steps(count=1, timeout=remaining), None)
        if packet is None:
            return None
        if packet.is_failed:
            continue
        response = packet.response
        hit = {
            "url": packet.url,
            "status": response.status,
            "method": packet.method,
            "mimeType": response.headers.get("content-type", ""),
            "body": response.body,
        }
        if match(hit):
            return hit
    return None
