"""Action-scoped verification through completed network responses.

Arm a ResponseCapture on an explicit session before triggering an action. CDP's
monotonic Timestamp excludes requests started before arming, even if their
response arrives later. A DONE choice or DOM text alone is not verification.

drain_events() destructively drains the daemon's global, cross-session queue
(500 events in the current harness). Only one capture per Python process may
be active; other processes and harness helpers must not drain concurrently.
Each capture also retains at most 500 in-flight requests and completed
responses. Overflow can lose evidence, so keep action scopes short.
"""

import math
import threading
import time
from collections import deque

from browser_harness.helpers import drain_events

_capture_lock = threading.Lock()
_MAX_RETAINED = 500


def collect(events, session_id, requests, *, after=None):
    """Fold events into completed responses, retaining in-flight request state.

    `requests` is a mutable requestId -> state mapping shared across drains.
    With `after`, only requests starting strictly after that CDP monotonic
    timestamp qualify. Redirects must belong to an already qualifying request.
    Returned metadata includes loadingFailed and, on failure, errorText; bodies
    are not fetched here. At most 500 in-flight requests are retained.
    """
    out = []
    for ev in events:
        if ev.get("session_id") != session_id:
            continue
        params = ev.get("params", {})
        request_id = params.get("requestId")
        if not request_id:
            continue
        event = ev.get("method")
        if event == "Network.requestWillBeSent":
            timestamp = params.get("timestamp")
            if after is not None and (
                not isinstance(timestamp, (int, float))
                or isinstance(timestamp, bool)
                or not math.isfinite(timestamp)
                or timestamp <= after
                or ("redirectResponse" in params and request_id not in requests)
            ):
                requests.pop(request_id, None)
                continue
            requests.pop(request_id, None)
            if len(requests) >= _MAX_RETAINED:
                requests.pop(next(iter(requests)))
            requests[request_id] = {"method": params.get("request", {}).get("method")}
        elif event == "Network.responseReceived":
            request = requests.get(request_id)
            if request is None:
                continue
            response = params.get("response", {})
            request["response"] = {
                "url": response.get("url", ""),
                "status": response.get("status"),
                "mimeType": response.get("mimeType", ""),
                "method": request["method"],
                "requestId": request_id,
            }
        elif event in {"Network.loadingFinished", "Network.loadingFailed"}:
            request = requests.pop(request_id, None)
            if request is None or "response" not in request:
                continue
            info = request["response"]
            info["loadingFailed"] = event == "Network.loadingFailed"
            if info["loadingFailed"]:
                info["errorText"] = params.get("errorText", "")
            out.append(info)
    return out


class ResponseCapture:
    """Exclusive, single-use context manager armed before a browser action.

    `call` must be bound to `session_id`, for example Browser.call and
    Browser.session. The session is mandatory; unrelated sessions are ignored
    but their events are still removed from the shared daemon queue.
    """

    def __init__(self, call, session_id):
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("ResponseCapture requires an explicit session_id")
        self.call = call
        self.session_id = session_id
        self._state = "new"
        self._owns_lock = False
        self._requests = {}
        self._ready = deque(maxlen=_MAX_RETAINED)

    def __enter__(self):
        if self._state != "new":
            raise RuntimeError("ResponseCapture cannot be re-entered")
        if not _capture_lock.acquire(blocking=False):
            raise RuntimeError("Another ResponseCapture is already active in this process")
        self._owns_lock = True
        try:
            self.call("Network.enable")
            self.call("Performance.enable", timeDomain="timeTicks")
            drain_events()
            metrics = self.call("Performance.getMetrics").get("metrics", [])
            timestamp = next(
                (metric.get("value") for metric in metrics if metric.get("name") == "Timestamp"),
                None,
            )
            if (
                not isinstance(timestamp, (int, float))
                or isinstance(timestamp, bool)
                or not math.isfinite(timestamp)
            ):
                raise RuntimeError("CDP Performance.getMetrics did not provide a monotonic Timestamp")
            self._after = timestamp
            self._state = "active"
            return self
        except BaseException:
            self.close()
            raise

    def _require_open(self):
        if self._state != "active":
            raise RuntimeError("ResponseCapture must be armed and not closed")

    def close(self):
        """Discard retained events and release ownership; closing is idempotent."""
        self._state = "closed"
        self._requests.clear()
        self._ready.clear()
        if self._owns_lock:
            self._owns_lock = False
            _capture_lock.release()

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()


def wait_for_response(capture, match, timeout=15):
    """Consume completed responses until match(info), or return None on timeout.

    Use inside `with ResponseCapture(call, session_id) as capture`, after the
    action. `match` receives {url, status, mimeType, method, requestId,
    loadingFailed}, plus errorText on a failed transfer. Match the exact URL,
    method and expected status, and reject loadingFailed for success checks.

    The result adds body and base64Encoded, preserving CDP's body representation.
    Failed transfers have both set to None. If Chrome cannot supply a completed
    body, bodyError explains why and both values are None. Body reads happen
    only after loadingFinished and always use the capture's session-bound call.
    Nonmatching responses are consumed; queued responses after a match remain
    available for another wait in the same scope. A zero timeout polls once.
    """
    capture._require_open()
    try:
        deadline = time.monotonic() + timeout
        while True:
            capture._require_open()
            if not capture._ready:
                capture._ready.extend(
                    collect(
                        drain_events(),
                        capture.session_id,
                        capture._requests,
                        after=capture._after,
                    )
                )
            capture._require_open()
            while capture._ready:
                info = capture._ready.popleft()
                accepted = match(info)
                capture._require_open()
                if not accepted:
                    continue
                result = {**info, "body": None, "base64Encoded": None}
                if not info["loadingFailed"]:
                    try:
                        body = capture.call("Network.getResponseBody", requestId=info["requestId"])
                    except Exception as exc:
                        result["bodyError"] = str(exc)
                    else:
                        result["body"] = body.get("body")
                        result["base64Encoded"] = body.get("base64Encoded", False)
                    capture._require_open()
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(0.05, remaining))
    except BaseException:
        capture.close()
        raise
