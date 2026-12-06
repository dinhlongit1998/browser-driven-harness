"""Offline contracts for the screenshot fallback and pinned decisions. Browser and models are mocked."""

import time
from unittest.mock import Mock

import pytest

from jev_ultrafast import agent as loop
from jev_ultrafast import model
from jev_ultrafast import skill as skill_module
from jev_ultrafast.browser import StalePage, browser_operation, fingerprint
from jev_ultrafast.context import request_bytes
from jev_ultrafast.skill import Skill

CANVAS = {"node": 7, "kind": "canvas", "label": "Size picker", "rect": {"x": 100, "y": 100, "w": 200, "h": 100}}


def screen_page(**extra):
    state = {"url": "https://shop.test/", "title": "Shop", "text": "", "w": 1000, "h": 800,
             "scroll": {"y": 0}, "actions": [{"id": "wait", "kind": "wait", "label": "Wait"}],
             "visual_regions": [CANVAS], "page_key": [1.0, "https://shop.test/"], "screenshot": "c2NyZWVu", **extra}
    state["fingerprint"] = fingerprint(state)
    return state


def answer(ids, selected):
    return {"choice": selected, "confidence": 1.0, "probabilities": {i: float(i == selected) for i in ids}}


def typesafe(operation, box, available=0.95):
    calls = []

    def post(_url, _key, body, headers=None):
        calls.append((body, headers))
        return {"model": "test", "answers": {
            "operation": answer(body["questions"]["operation"]["criteria"], operation),
            operation.lower() + "_available": {"noul": available},
            operation.lower() + "_target": {"box": box, "confidence": 0.9},
        }}

    return post, calls


def test_screen_target_maps_to_its_observed_region_and_sends_the_image(monkeypatch):
    post, calls = typesafe("VISUAL_CLICK", {"left": 0.15, "top": 0.15, "right": 0.25, "bottom": 0.2})
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    d = model.choose(screen_page(), "Choose size M", [], visual=True)
    assert d["choice"] == "visual_click"
    assert (d["action"]["node"], d["action"]["x"], d["action"]["y"]) == (7, 200.0, 140.0)
    body, headers = calls[0]
    assert headers == model.IMAGE_HEADERS
    assert body["assets"][body["state"]["screenshot"]]["data_base64"] == "c2NyZWVu"
    # The image never counts toward, or crowds text out of, the request byte budget.
    assert request_bytes(body) == request_bytes({k: v for k, v in body.items() if k != "assets"})


@pytest.mark.parametrize("box, available", [
    ({"left": 0.5, "top": 0.5, "right": 0.6, "bottom": 0.6}, 0.95),  # centre outside every observed region
    ({"left": 0.15, "top": 0.15, "right": 0.25, "bottom": 0.2}, 0.5),  # target not clearly present
])
def test_screen_target_outside_regions_or_uncertain_executes_nothing(monkeypatch, box, available):
    post, _ = typesafe("VISUAL_CLICK", box, available)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    d = model.choose(screen_page(), "Choose size M", [], visual=True)
    assert d["choice"] == "BLOCKED" and d["action"] is None and d["reason"]


def test_malformed_box_is_rejected(monkeypatch):
    post, _ = typesafe("VISUAL_CLICK", {"left": 0.3, "top": 0.1, "right": 0.2, "bottom": 0.2})
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    with pytest.raises(ValueError, match="Invalid TypeSafe box"):
        model.choose(screen_page(), "Choose size M", [], visual=True)


def test_screen_fallback_can_be_disabled(monkeypatch):
    monkeypatch.setenv("JEV_VISUAL_FALLBACK", "0")
    assert not model.screen_needed(screen_page()) and not model.can_see(screen_page())


def test_visual_point_off_its_region_is_stale_before_any_input():
    calls = []

    def call(method, **params):
        calls.append(method)
        return {"result": {"value": False}}  # cache.visualPoint: covered or moved

    action = {"id": "visual_click", "kind": "visual_click", "node": 7, "x": 200.0, "y": 140.0}
    with pytest.raises(StalePage):
        browser_operation({"operation": "act", "session": "s", "action": action, "call": call})
    assert not [m for m in calls if m.startswith("Input.")]


def runner(page, decision):
    a = loop.Agent.__new__(loop.Agent)
    a.screenshots, a.pending_text, a.tabs = False, None, None
    browser = Mock(fresh=Mock(return_value=True), observe=Mock(return_value=page),
                   settle=Mock(side_effect=lambda p, **_: p))
    a.state = {"browser": browser, "page": page, "decision": decision, "goal": "Choose size M", "history": [],
               "decisions": [], "status": "predicted", "started_at": time.perf_counter(), "record": False,
               "text_calls": [], "reason": None}
    return a


def test_dom_blocked_with_visible_regions_decides_again_on_the_screenshot():
    page = screen_page()
    page["actions"].insert(0, {"id": "e1", "kind": "click", "label": "Help", "role": "link", "node": 1})
    a = runner(page, {"choice": "BLOCKED", "confidence": 1.0})
    a.command("act", {"fingerprint": page["fingerprint"]})
    assert a.visual and a.state["status"] == "ready" and a.terminal_vote is None
    a.state["browser"].observe.assert_called_with(screenshot=True)
    a.state["browser"].act.assert_not_called()


@pytest.mark.parametrize("shown, status, typed", [(True, "ready", "visual_verified"), (False, "blocked", "unverified")])
def test_screen_text_continues_only_after_an_exact_visual_readback(monkeypatch, shown, status, typed):
    action = {"id": "visual_type", "kind": "visual_type", "node": 7, "x": 200.0, "y": 140.0, "role": "textbox",
              "rect": {"x": 150, "y": 120, "w": 100, "h": 40}, "label": "Screen text field"}
    page = screen_page()
    a = runner(page, {"choice": "visual_type", "action": action, "operation": "VISUAL_TYPE", "target": None,
                      "confidence": 1.0, "probabilities": {"visual_type": 1.0}, "latency_ms": 1, "usage": {}})
    a.visual = True
    a.state["browser"].act.return_value = {"executed": "visual_type", "typed": "unverified"}
    helper = Mock(return_value=("M", {"model": "test", "latency_ms": 1}))
    monkeypatch.setattr(loop, "field_text", helper)
    monkeypatch.setattr(loop, "verify_screen_text", Mock(return_value=shown))
    a.command("act", {"fingerprint": page["fingerprint"]})
    assert helper.call_args.args[1] == page["screenshot"]  # the helper sees the field it must fill
    assert a.state["status"] == status and a.state["history"][-1]["typed"] == typed


PAGE = {"url": "u", "title": "t",
        "actions": [{"id": "e1", "kind": "click", "label": "Go", "role": "button", "value": "", "node": 1}]}
DECISION = {"choice": "e1", "operation": "CLICK", "target": "1", "confidence": 1.0,
            "operation_probabilities": {"CLICK": 1.0}, "latency_ms": 1}


@pytest.fixture
def pinned(monkeypatch):
    browser = Mock(observe=Mock(return_value=PAGE), settle=Mock(side_effect=lambda p: p), tab_id="T1",
                   evaluate=Mock(return_value="https://a.test/"))
    monkeypatch.setattr(skill_module, "choose", Mock(return_value=dict(DECISION)))
    s = Skill(Mock(return_value=browser), Mock())
    s.browser = browser
    return s


def test_act_reattaches_to_the_observed_tab_not_the_current_one(pinned):
    pinned.choose("Press Go")
    pinned.act()
    assert pinned.open_browser.call_args.kwargs["tab_id"] == "T1"
    pinned.browser.act.assert_called_once()


def test_act_refuses_the_pinned_tab_after_it_navigated(pinned):
    pinned.choose("Press Go")
    pinned.browser.evaluate.return_value = "https://b.test/"
    with pytest.raises(StalePage):
        pinned.act()
    pinned.browser.act.assert_not_called()
    assert pinned.release.call_count == 2


def test_run_rejects_a_new_tab_combined_with_a_pinned_one(pinned):
    with pytest.raises(ValueError, match="tab_id"):
        pinned.run("Press Go", url="https://a.test/", tab_id="T1")
    pinned.open_browser.assert_not_called()
