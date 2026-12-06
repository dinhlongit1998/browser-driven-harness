"""Routes CDP commands to out-of-process frame (OOPIF) sessions.

Every new browser-level connection can make Chrome show its "Allow remote debugging" prompt again, so frames
never open a connection of their own:

- Browser Harness: OOPIF targets are attached at browser level through the daemon's existing connection, and
  their flattened sessions are addressed through it.
- DrissionPage: the same, over the process's one shared browser socket (drission_transport).

Same-process frames never use this module; they run on the tab's own session.
"""


class HarnessRoute:
    """OOPIF sessions over the Browser Harness daemon's single browser connection."""

    def send(self, session, method, **params):
        from .browser import cdp

        timeout = params.pop("_timeout", None)
        if timeout:
            params["_response_timeout"] = timeout
        return cdp(method, session_id=session, **params)

    def attach(self, target_id):
        # Target.* runs at browser level, which can attach any enumerated iframe target.
        return self.send(None, "Target.attachToTarget", targetId=target_id, flatten=True)["sessionId"]

    def detach(self, session):
        try:
            self.send(None, "Target.detachFromTarget", sessionId=session)
        except (RuntimeError, TimeoutError, OSError):
            pass  # the target may already be gone


class SharedSocketRoute(HarnessRoute):
    """OOPIF sessions over DrissionPage's shared browser socket."""

    def __init__(self, connection):
        self.connection = connection

    def send(self, session, method, **params):
        timeout = params.pop("_timeout", params.pop("_response_timeout", 5))
        message = {"method": method, "params": params}
        if session is not None:
            message["sessionId"] = session
        reply = self.connection._send(message, timeout=timeout)
        if "error" in reply:
            if reply.get("type") == "timeout":
                raise TimeoutError(f"Frame CDP {method} timed out")
            raise RuntimeError(f"Frame CDP {method}: {reply['error']}")
        return reply.get("result", {})


def route_for(browser):
    tab = getattr(browser, "tab", None)
    if tab is None:
        return HarnessRoute()
    from .drission_transport import connection_for

    return SharedSocketRoute(connection_for(tab.browser))
