"""One browser WebSocket for everything DrissionPage does in this process.

Chrome's UI-enabled remote debugging (chrome://inspect/#remote-debugging) asks the user to approve every new
browser WebSocket. Native DrissionPage opens one for discovery, one per tab, and one per network listener, so a
second tab already fails with an unapproved socket. `install()` replaces only its socket factories: every logical
driver shares one connection per browser endpoint and receives the flattened CDP events of its own `sessionId`.
Closing a logical driver detaches its session and never closes the shared socket.

This adapts DrissionPage 4.1.1.4 internals (`Driver`, `BrowserDriver`, `Chromium._new_tab`, the listener's
`Driver`); requirements-drission.txt pins that version. Out-of-process frames use the same socket (frame_transport).
"""

import json
from threading import Lock
from urllib.parse import urlsplit

CONNECTIONS = 0  # Browser WebSockets this process opened, for verification: one per endpoint.
_connections = {}
_connection_lock = Lock()
_installed = False


def _classes():
    from DrissionPage._base.driver import BrowserDriver, Driver
    from websocket import WebSocketException

    class Connection(Driver):
        """The one real socket. Results are matched by id; events go to the driver owning their sessionId."""

        def __init__(self, address):
            global CONNECTIONS
            self.clients = set()
            self.clients_lock = Lock()
            super().__init__("jev-shared-transport", address)
            CONNECTIONS += 1

        def _recv_loop(self):
            while self.is_running:
                try:
                    message = json.loads(self._ws.recv())
                except (WebSocketException, OSError, ValueError):
                    self._stop()
                    return
                if "method" not in message:
                    queue = self.method_results.get(message.get("id"))
                    if queue is not None:
                        queue.put(message)
                    continue
                session = message.get("sessionId")
                with self.clients_lock:
                    clients = tuple(self.clients)
                for client in clients:
                    if client.is_running and client.session_id == session:
                        if message["method"].startswith("Page.javascriptDialog"):
                            client.alert_flag = message["method"].endswith("Opening")
                        handler = client.immediate_event_handlers.get(message["method"])
                        if handler:
                            client._handle_immediate_event(handler, message["params"])
                        else:
                            client.event_queue.put(message)

        def _stop(self):
            super()._stop()
            with self.clients_lock:
                clients = tuple(self.clients)
            for client in clients:
                client._stop()

    class SharedDriver(Driver):
        """A logical DrissionPage driver: its own session and event queue on the shared socket."""

        def start(self):
            key = urlsplit(self.address).netloc
            with _connection_lock:
                connection = _connections.get(key)
                if connection is None or not connection.is_running:
                    connection = _connections[key] = Connection(self.address)
                self.connection = connection
                self.is_running = True
                with connection.clients_lock:
                    connection.clients.add(self)
            self._handle_event_th.start()
            if "/devtools/page/" in self.address:
                # HTTP-discovered tabs name a page endpoint; attach to it over the shared browser socket instead.
                result = connection.run("Target.attachToTarget", targetId=self.id, flatten=True)
                if "sessionId" not in result:
                    self._stop()
                    raise RuntimeError(f"Cannot attach target {self.id}: {result}")
                self.session_id = result["sessionId"]
            return True

        def run(self, _method, sessionId=None, **kwargs):
            # The listener attaches again after start(); a page driver already holds that target's session.
            if _method == "Target.attachToTarget" and self.session_id and kwargs.get("targetId") == self.id:
                return {"sessionId": self.session_id}
            return super().run(_method, sessionId=sessionId, **kwargs)

        def _send(self, message, timeout=None):
            if not self.is_running or not self.connection.is_running:
                return {"error": {"message": "connection disconnected"}, "type": "connection_error"}
            return self.connection._send(message, timeout)

        def _stop(self):
            if not self.is_running:
                return False
            self.is_running = False
            with self.connection.clients_lock:
                self.connection.clients.discard(self)
            session, self.session_id = self.session_id, None
            if session and self.connection.is_running:
                self.connection._send({"method": "Target.detachFromTarget", "params": {"sessionId": session}},
                                      timeout=0)
            self.event_handlers.clear()
            self.immediate_event_handlers.clear()
            if hasattr(self.owner, "_on_disconnect"):
                self.owner._on_disconnect()
            return True

        def stop(self):
            # Never join the event thread from a callback, and never close the shared socket here.
            self._stop()
            return True

    class SharedBrowserDriver(SharedDriver):
        BROWSERS = {}
        get = staticmethod(BrowserDriver.get)

        def __new__(cls, _id, address, owner):
            existing = cls.BROWSERS.get(_id)
            if existing is not None and existing.is_running:
                return existing
            return object.__new__(cls)

        def __init__(self, _id, address, owner):
            if getattr(self, "_created", False):
                return
            self._created = True
            self.BROWSERS[_id] = self
            super().__init__(_id, address, owner)

    return SharedDriver, SharedBrowserDriver


def _new_tab(browser, mix=True, url=None, new_window=False, background=False, new_context=False):
    """Create the tab by the exact targetId Chrome returns. UI-enabled debugging can look like incognito to
    DrissionPage, whose fallback opens the tab with window.open and may then pick the wrong tab."""
    from DrissionPage._pages.chromium_tab import ChromiumTab
    from DrissionPage._pages.mix_tab import MixTab

    params = {"url": url or "about:blank", "newWindow": new_window, "background": background}
    if new_context:
        params["browserContextId"] = browser._run_cdp("Target.createBrowserContext")["browserContextId"]
    target = browser._run_cdp("Target.createTarget", **params)["targetId"]
    tab = (MixTab if mix else ChromiumTab)(browser, target)
    browser._newest_tab_id = target
    return tab


def install():
    """Route DrissionPage's browser, tab, and listener drivers through one shared socket. Idempotent."""
    global _installed
    if _installed:
        return
    from DrissionPage._base import chromium
    from DrissionPage._units import listener

    shared_driver, shared_browser_driver = _classes()
    chromium.Driver = shared_driver
    chromium.BrowserDriver = shared_browser_driver
    chromium.Chromium._new_tab = _new_tab
    listener.Driver = shared_driver
    _installed = True


def connection_for(chromium):
    """The shared socket behind a `Chromium`, for routing out-of-process frame sessions."""
    connection = getattr(chromium._driver, "connection", None)
    if connection is None:
        raise RuntimeError("DrissionPage transport is not shared; connect through jev_ultrafast.drission.connect")
    return connection
