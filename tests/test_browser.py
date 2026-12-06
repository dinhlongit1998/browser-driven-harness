"""Offline browser-layer contracts: no Chrome, no model calls."""

from unittest.mock import Mock

import pytest

from jev_ultrafast import browser, frame_transport
from jev_ultrafast.contexts import FrameContexts


def page_with(rect):
    return {"url": "u", "text": "t", "scroll": {"y": 0},
            "actions": [{"id": "e1_click", "kind": "click", "node": 1, "label": "Go", "rect": rect}]}


def test_layout_movement_alone_is_not_page_progress():
    assert browser.fingerprint(page_with({"x": 0, "y": 0, "w": 9, "h": 9})) == \
        browser.fingerprint(page_with({"x": 40, "y": 7, "w": 9, "h": 9}))
    moved_meaning = page_with({"x": 0, "y": 0, "w": 9, "h": 9})
    moved_meaning["actions"][0]["label"] = "Delete"
    assert browser.fingerprint(moved_meaning) != browser.fingerprint(page_with({"x": 0, "y": 0, "w": 9, "h": 9}))


def remote_tab(method, **params):
    if method == "Page.createIsolatedWorld":
        raise RuntimeError("remote renderer")  # the tab session cannot reach an OOPIF
    return {}


def test_harness_out_of_process_frames_reuse_the_daemon_connection(monkeypatch):
    """Each browser-level connection can trigger Chrome's Allow prompt; the harness needs no new one."""
    sent = []

    def cdp(method, session_id=None, **params):
        sent.append((method, session_id))
        if method == "Target.getTargets":
            return {"targetInfos": [{"targetId": "remote", "type": "iframe"}]}
        if method == "Target.attachToTarget":
            return {"sessionId": "child"}
        return {"executionContextId": 3}

    monkeypatch.setattr(browser, "cdp", cdp)
    harness_tab = Mock(spec=[])  # no DrissionPage `tab` attribute
    contexts = FrameContexts(remote_tab, "tab-session", "snapshot",
                             remote=lambda: frame_transport.route_for(harness_tab))
    assert contexts._world("tab-session", "remote") == (3, "child")
    contexts.close()
    assert ("Page.createIsolatedWorld", "child") in sent and ("Target.detachFromTarget", None) in sent


def test_unenumerated_remote_frame_is_never_attached(monkeypatch):
    attach = Mock()
    route = Mock(send=Mock(return_value={"targetInfos": []}), attach=attach)
    contexts = FrameContexts(remote_tab, "tab-session", "snapshot", remote=lambda: route)
    with pytest.raises(Exception, match="not available"):
        contexts._world("tab-session", "unknown-frame")
    attach.assert_not_called()


def test_drission_out_of_process_frames_use_the_shared_browser_socket():
    """Frames send flattened child-session commands over the backend's existing socket; none opens its own."""
    sent = []

    def send(message, timeout=None):
        sent.append((message["method"], message.get("sessionId")))
        if message["method"] == "Target.getTargets":
            return {"result": {"targetInfos": [{"targetId": "remote", "type": "iframe"}]}}
        if message["method"] == "Target.attachToTarget":
            return {"result": {"sessionId": "child"}}
        return {"result": {"executionContextId": 3}}

    drission = Mock()
    drission.tab.browser._driver.connection._send = send
    for _ in range(3):  # three observations, decisions, or tabs in one process
        contexts = FrameContexts(remote_tab, "tab-session", "snapshot",
                                 remote=lambda: frame_transport.route_for(drission))
        assert contexts._world("tab-session", "remote") == (3, "child")
        contexts.close()
    assert sent.count(("Page.createIsolatedWorld", "child")) == 3
    assert sent.count(("Target.detachFromTarget", None)) == 3


def test_shared_socket_route_reports_cdp_errors():
    connection = Mock(_send=Mock(return_value={"error": {"message": "No target"}, "type": "call_method_error"}))
    with pytest.raises(RuntimeError, match="No target"):
        frame_transport.SharedSocketRoute(connection).send("child", "Runtime.evaluate", expression="1")


def test_close_survives_an_already_closed_tab(monkeypatch):
    b = browser.Browser.__new__(browser.Browser)
    b.target, b._frame_contexts = "gone", None
    monkeypatch.setattr(browser, "cdp", Mock(side_effect=RuntimeError("No target with given id found")))
    b.close()
    b.close()
    assert browser.cdp.call_count == 1


@pytest.mark.parametrize("error", [RuntimeError("net::ERR_NAME_NOT_RESOLVED"), KeyboardInterrupt()])
def test_a_failed_start_closes_the_new_window(monkeypatch, error):
    import browser_harness.admin

    calls = []

    def cdp(method, **params):
        calls.append(method)
        if method == "Target.createTarget":
            return {"targetId": "t"}
        if method == "Target.attachToTarget":
            return {"sessionId": "s"}
        if method == "Page.navigate":
            if isinstance(error, KeyboardInterrupt):
                raise error
            return {"errorText": str(error)}
        return {}

    monkeypatch.setattr(browser_harness.admin, "ensure_daemon", lambda: None)
    monkeypatch.setattr(browser, "cdp", cdp)
    with pytest.raises(type(error)):
        browser.Browser("http://unreachable.invalid/")
    assert calls[-1] == "Target.closeTarget"


def test_load_wait_ignores_the_placeholder_and_a_replaced_context(monkeypatch):
    b = browser.Browser.__new__(browser.Browser)
    states = iter([browser.StalePage("context replaced"), ["complete", "about:blank"],
                   ["loading", "https://x.test/"], ["complete", "https://x.test/"]])

    def evaluate(_expression):
        state = next(states)
        if isinstance(state, Exception):
            raise state
        return state

    b.evaluate = evaluate
    monkeypatch.setattr(browser.time, "sleep", lambda _s: None)
    b._await_load("https://x.test/")
    assert next(states, None) is None  # returned only on the requested document's own complete state
