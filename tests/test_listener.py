"""Offline tests for listener event processing. No browser or model calls."""

from types import SimpleNamespace

import pytest

from jev_ultrafast import listener
from jev_ultrafast.listener import ResponseCapture, collect, wait_for_response

SID = "session-1"


def ev(method, params, session_id=SID):
    return {"method": method, "params": params, "session_id": session_id}


def test_collect_matches_responses_to_their_methods():
    requests = {}
    events = [
        ev("Network.requestWillBeSent", {"requestId": "r1", "request": {"method": "POST"}}),
        ev("Network.requestWillBeSent", {"requestId": "r2", "request": {"method": "GET"}}),
        ev(
            "Network.responseReceived",
            {"requestId": "r1",
             "response": {"url": "https://x/checkout", "status": 200, "mimeType": "application/json"}},
        ),
        ev("Network.loadingFinished", {"requestId": "r1"}),
        ev(
            "Network.responseReceived",
            {"requestId": "r2",
             "response": {"url": "https://x/logo.png", "status": 200, "mimeType": "image/png"}},
        ),
        ev("Network.loadingFinished", {"requestId": "r2"}),
    ]
    out = collect(events, SID, requests)
    assert out[0]["method"] == "POST" and out[0]["url"].endswith("/checkout")
    assert out[1]["method"] == "GET"


def test_collect_ignores_other_sessions():
    requests = {}
    events = exchange("other", session_id="other") + exchange("ours")
    out = collect(events, SID, requests)
    assert [info["requestId"] for info in out] == ["ours"]
    assert requests == {}


def test_collect_ignores_non_response_events():
    events = [
        ev("Page.loadEventFired", {}),
        ev("Network.requestWillBeSent", {"requestId": "r1", "request": {"method": "GET"}}),
    ]
    assert collect(events, SID, {}) == []


def exchange(request_id="r1", timestamp=101, session_id=SID):
    return [
        ev(
            "Network.requestWillBeSent",
            {"requestId": request_id, "timestamp": timestamp, "request": {"method": "POST"}},
            session_id,
        ),
        ev(
            "Network.responseReceived",
            {
                "requestId": request_id,
                "response": {"url": "https://x/checkout", "status": 200, "mimeType": "application/json"},
            },
            session_id,
        ),
        ev("Network.loadingFinished", {"requestId": request_id}, session_id),
    ]


class FakeNetwork:
    def __init__(self):
        self.calls = []
        self.events = []
        self.batches = []
        self.metrics = [{"name": "Timestamp", "value": 100}]
        self.body = {"body": '{"ok":true}', "base64Encoded": False}
        self.fail_on = None
        self.drain_error = False
        self.now = 0

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == self.fail_on:
            raise RuntimeError("CDP unavailable")
        if method == "Performance.getMetrics":
            return {"metrics": self.metrics}
        if method == "Network.getResponseBody":
            return self.body
        return {}

    def drain(self):
        if self.drain_error:
            raise RuntimeError("drain unavailable")
        if self.events:
            events, self.events = self.events, []
            return events
        return self.batches.pop(0) if self.batches else []

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def network(monkeypatch):
    fake = FakeNetwork()
    monkeypatch.setattr(listener, "drain_events", fake.drain)
    monkeypatch.setattr(listener, "time", SimpleNamespace(monotonic=lambda: fake.now, sleep=fake.sleep))
    return fake


def successful_checkout(info):
    return (
        info["url"] == "https://x/checkout"
        and info["method"] == "POST"
        and info["status"] == 200
        and not info["loadingFailed"]
    )


def test_collect_retains_request_until_completion():
    requests = {}
    events = exchange()
    assert collect(events[:2], SID, requests, after=100) == []
    assert "r1" in requests
    out = collect(events[2:], SID, requests, after=100)
    assert out[0]["method"] == "POST"
    assert out[0]["loadingFailed"] is False
    assert requests == {}


@pytest.mark.parametrize("timestamp", [99, 100, None, True, float("nan"), float("inf")])
def test_collect_excludes_requests_not_strictly_after_arm(timestamp):
    requests = {}
    assert collect(exchange(timestamp=timestamp), SID, requests, after=100) == []
    assert requests == {}


def test_collect_rejects_response_without_post_arm_request():
    assert collect(exchange()[1:], SID, {}, after=100) == []


def test_collect_redirect_must_belong_to_post_arm_request():
    redirect = exchange("redirected")
    redirect[0]["params"]["redirectResponse"] = {"url": "https://x/before-arm"}
    assert collect(redirect, SID, {}, after=100) == []

    requests = {}
    assert collect(exchange("redirected")[:1], SID, requests, after=100) == []
    redirect[0]["params"]["timestamp"] = 102
    redirect[0]["params"]["request"]["method"] = "GET"
    out = collect(redirect, SID, requests, after=100)
    assert out[0]["method"] == "GET"


def test_collect_bounds_in_flight_retention():
    requests = {}
    events = [exchange(str(index))[0] for index in range(501)]
    assert collect(events, SID, requests, after=100) == []
    assert len(requests) == 500
    assert "0" not in requests
    assert "500" in requests


def test_capture_drains_stale_events_and_uses_cdp_timestamp(network):
    network.events = exchange("stale", timestamp=99)
    with ResponseCapture(network.call, SID) as capture:
        assert network.events == []
        assert network.calls == [
            ("Network.enable", {}),
            ("Performance.enable", {"timeDomain": "timeTicks"}),
            ("Performance.getMetrics", {}),
        ]
        network.events = (
            exchange("late-old", timestamp=99)
            + exchange("other-session", session_id="other")
            + exchange("new")
        )
        hit = wait_for_response(capture, successful_checkout, timeout=0)
        assert hit["requestId"] == "new"
        assert network.calls[-1] == ("Network.getResponseBody", {"requestId": "new"})


def test_wait_fetches_body_only_after_loading_finished(network):
    events = exchange()
    with ResponseCapture(network.call, SID) as capture:
        network.events = events[:2]
        assert wait_for_response(capture, successful_checkout, timeout=0) is None
        assert all(method != "Network.getResponseBody" for method, _ in network.calls)
        network.events = events[2:]
        hit = wait_for_response(capture, successful_checkout, timeout=0)
        assert hit["body"] == '{"ok":true}'
        assert hit["base64Encoded"] is False


@pytest.mark.parametrize(
    "body",
    [
        {"body": '{"ok":true}', "base64Encoded": False},
        {"body": "AAEC/w==", "base64Encoded": True},
    ],
)
def test_wait_preserves_body_encoding_explicitly(network, body):
    network.body = body
    with ResponseCapture(network.call, SID) as capture:
        network.events = exchange()
        hit = wait_for_response(capture, successful_checkout, timeout=0)
        assert hit["body"] == body["body"]
        assert hit["base64Encoded"] is body["base64Encoded"]


def test_wait_reports_loading_failure_without_fetching_body(network):
    with ResponseCapture(network.call, SID) as capture:
        network.events = exchange()[:2] + [
            ev("Network.loadingFailed", {"requestId": "r1", "errorText": "net::ERR_CONNECTION_RESET"})
        ]
        hit = wait_for_response(capture, lambda info: info["method"] == "POST", timeout=0)
        assert hit["loadingFailed"] is True
        assert hit["errorText"] == "net::ERR_CONNECTION_RESET"
        assert hit["body"] is None
        assert hit["base64Encoded"] is None
        assert all(method != "Network.getResponseBody" for method, _ in network.calls)
        assert capture._requests == {}


def test_collect_discards_failure_before_response():
    requests = {}
    events = exchange()[:1] + [ev("Network.loadingFailed", {"requestId": "r1", "errorText": "blocked"})]
    assert collect(events, SID, requests, after=100) == []
    assert requests == {}


def test_wait_reports_unavailable_body(network):
    with ResponseCapture(network.call, SID) as capture:
        network.events = exchange()
        network.fail_on = "Network.getResponseBody"
        hit = wait_for_response(capture, successful_checkout, timeout=0)
        assert hit["loadingFailed"] is False
        assert hit["body"] is None
        assert hit["base64Encoded"] is None
        assert hit["bodyError"] == "CDP unavailable"


def test_wait_polls_until_completion_and_times_out_without_body(network):
    with ResponseCapture(network.call, SID) as capture:
        events = exchange()
        network.batches = [events[:2], events[2:]]
        assert wait_for_response(capture, successful_checkout, timeout=1)["requestId"] == "r1"
        assert network.now == 0.05
        calls = len(network.calls)
        assert wait_for_response(capture, successful_checkout, timeout=0.1) is None
        assert len(network.calls) == calls
        assert network.now == pytest.approx(0.15)


def test_wait_keeps_remaining_completed_responses_for_next_wait(network):
    with ResponseCapture(network.call, SID) as capture:
        network.events = exchange("first") + exchange("second")
        assert wait_for_response(capture, successful_checkout, timeout=0)["requestId"] == "first"
        assert wait_for_response(capture, successful_checkout, timeout=0)["requestId"] == "second"


def test_capture_bounds_completed_response_retention(network):
    with ResponseCapture(network.call, SID) as capture:
        network.events = [event for index in range(501) for event in exchange(str(index))]
        hit = wait_for_response(capture, successful_checkout, timeout=0)
        assert hit["requestId"] == "1"
        assert len(capture._ready) == 499


def test_capture_rejects_overlap_and_releases_on_close(network):
    with ResponseCapture(network.call, SID):
        with pytest.raises(RuntimeError, match="already active"):
            with ResponseCapture(network.call, "other"):
                pytest.fail("overlapping capture was allowed")
    with ResponseCapture(network.call, "other"):
        pass


@pytest.mark.parametrize("session_id", [None, "", 0])
def test_capture_requires_explicit_session(network, session_id):
    with pytest.raises(ValueError, match="explicit session_id"):
        ResponseCapture(network.call, session_id)


@pytest.mark.parametrize("method", ["Network.enable", "Performance.enable", "Performance.getMetrics"])
def test_capture_releases_guard_when_arming_fails(network, method):
    capture = ResponseCapture(network.call, SID)
    network.fail_on = method
    with pytest.raises(RuntimeError, match="CDP unavailable"):
        with capture:
            pytest.fail("arming should have failed")
    network.fail_on = None
    with pytest.raises(RuntimeError, match="not closed"):
        wait_for_response(capture, successful_checkout, timeout=0)
    with ResponseCapture(network.call, SID):
        pass


@pytest.mark.parametrize("metrics", [[], [{"name": "Timestamp", "value": float("nan")}], [{"name": "Timestamp"}]])
def test_capture_releases_guard_when_clock_is_unavailable(network, metrics):
    network.metrics = metrics
    with pytest.raises(RuntimeError, match="monotonic Timestamp"):
        with ResponseCapture(network.call, SID):
            pytest.fail("missing clock should have failed")
    network.metrics = [{"name": "Timestamp", "value": 100}]
    with ResponseCapture(network.call, SID):
        pass


def test_capture_releases_guard_when_baseline_drain_fails(network):
    network.drain_error = True
    with pytest.raises(RuntimeError, match="drain unavailable"):
        with ResponseCapture(network.call, SID):
            pytest.fail("baseline drain should have failed")
    network.drain_error = False
    with ResponseCapture(network.call, SID):
        pass


def test_capture_releases_guard_when_action_raises(network):
    with pytest.raises(ValueError, match="action failed"):
        with ResponseCapture(network.call, SID):
            raise ValueError("action failed")
    with ResponseCapture(network.call, SID):
        pass


@pytest.mark.parametrize("failure", ["matcher", "drain", "timeout"])
def test_wait_releases_guard_on_error_even_if_caught_inside_context(network, failure):
    with ResponseCapture(network.call, SID) as capture:
        network.events = exchange()
        network.drain_error = failure == "drain"

        def match(info):
            if failure == "matcher":
                raise RuntimeError("matcher failed")
            return successful_checkout(info)

        with pytest.raises((RuntimeError, TypeError)):
            wait_for_response(capture, match, timeout=None if failure == "timeout" else 0)
        network.drain_error = False
        with ResponseCapture(network.call, SID):
            pass


def test_capture_cannot_wait_before_arm_or_after_close_or_reenter(network):
    capture = ResponseCapture(network.call, SID)
    with pytest.raises(RuntimeError, match="must be armed"):
        wait_for_response(capture, successful_checkout, timeout=0)
    with capture:
        with pytest.raises(RuntimeError, match="re-entered"):
            capture.__enter__()
        capture.close()
        capture.close()
        with pytest.raises(RuntimeError, match="not closed"):
            wait_for_response(capture, successful_checkout, timeout=0)
        with ResponseCapture(network.call, SID):
            pass
    with pytest.raises(RuntimeError, match="re-entered"):
        capture.__enter__()


def test_wait_rejects_capture_closed_by_matcher(network):
    with ResponseCapture(network.call, SID) as capture:
        network.events = exchange()

        def match(info):
            capture.close()
            return True

        with pytest.raises(RuntimeError, match="not closed"):
            wait_for_response(capture, match, timeout=0)
        assert all(method != "Network.getResponseBody" for method, _ in network.calls)
