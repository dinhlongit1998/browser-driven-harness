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


@pytest.mark.parametrize("reason", ["disabled", "no region", "scoped"])
def test_model_never_sends_recorded_pixels_without_current_permission(monkeypatch, reason):
    if reason == "disabled":
        monkeypatch.setenv("JEV_VISUAL_FALLBACK", "0")
    options = {"no region": {"visual_regions": []}, "scoped": {"scope_selector": "#p"}}
    page = screen_page(**options.get(reason, {}))
    post, calls = typesafe("DONE", None)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    decision = model.choose(page, "Inspect the page", [], visual=True)
    body, headers = calls[0]
    assert decision["choice"] == "DONE" and not decision["visual"]
    assert "assets" not in body and "screenshot" not in body["state"] and not headers
    assert "VISUAL_CLICK" not in body["questions"]["operation"]["criteria"]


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


def test_dom_blocked_with_visible_regions_decides_again_on_the_screenshot(monkeypatch):
    page = screen_page()
    page["actions"].insert(0, {"id": "e1", "kind": "click", "label": "Help", "role": "link", "node": 1})
    a = runner(page, {"choice": "BLOCKED", "confidence": 1.0})
    a.command("act", {"fingerprint": page["fingerprint"]})
    post, calls = typesafe("VISUAL_CLICK", {"left": .15, "top": .15, "right": .25, "bottom": .2})
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    assert a.command("predict")["decision"]["choice"] == "visual_click"
    assert calls[0][0]["assets"]
    a.state["browser"].act.assert_not_called()


@pytest.mark.parametrize("shown, status, typed", [(True, "ready", "visual_verified"), (False, "blocked", "unverified")])
def test_screen_text_continues_only_after_an_exact_visual_readback(monkeypatch, shown, status, typed):
    action = {"id": "visual_type", "kind": "visual_type", "node": 7, "x": 200.0, "y": 140.0, "role": "textbox",
              "rect": {"x": 150, "y": 120, "w": 100, "h": 40}, "label": "Screen text field"}
    page = screen_page()
    a = runner(page, {"choice": "visual_type", "action": action, "operation": "VISUAL_TYPE", "target": None,
                      "confidence": 1.0, "probabilities": {"visual_type": 1.0}, "latency_ms": 1, "usage": {}})
    after = screen_page(screenshot="bmV3")
    a.state["browser"].observe.return_value = after
    a.state["browser"].act.return_value = {"executed": "visual_type", "typed": "unverified"}
    helper = Mock(return_value=("M", {"model": "test", "latency_ms": 1}))
    monkeypatch.setattr(loop, "field_text", helper)
    check = Mock(return_value=shown)
    monkeypatch.setattr(loop, "verify_screen_text", check)
    a.command("act", {"fingerprint": page["fingerprint"]})
    assert helper.call_args.args[1] == page["screenshot"]  # the helper sees the field it must fill
    assert a.state["status"] == status and a.state["history"][-1]["typed"] == typed
    check.assert_called_once_with("bmV3", action, "M")
    assert a.state["history"][-1]["page_changed"] and a.state["visual_readbacks"] == 1


@pytest.mark.parametrize("surface", ["agent", "skill"])
def test_dom_blocked_does_not_carry_screen_permission_to_another_document(monkeypatch, surface):
    page = screen_page(actions=PAGE["actions"])
    # A new document at the same URL has an eligible region but never returned the DOM-only BLOCKED.
    other = screen_page(actions=PAGE["actions"], page_key=[2.0, page["url"]], screenshot="cHJpdmF0ZQ==")
    browser = Mock(observe=Mock(side_effect=lambda *, screenshot: other if screenshot else page),
                   settle=Mock(side_effect=lambda p, **_: p))
    blocked, first = typesafe("BLOCKED", None)
    done, last = typesafe("DONE", None)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", lambda *a, **kw: (done if first else blocked)(*a, **kw))
    if surface == "skill":
        decision = Skill(Mock(return_value=browser), Mock()).choose("Choose size M")
    else:
        agent = runner(page, None)
        agent.state["browser"] = browser
        agent.command("tick")
        decision = agent.command("predict")["decision"]
    assert decision["choice"] == "DONE"
    assert len(first) == len(last) == 1 and all("assets" not in body for body, _ in first + last)
    browser.act.assert_not_called()


def choose_pending(surface, page, browser):
    """Exercise both public flows; expose their common choose/act outcome without replacing either loop."""
    if surface == "skill":
        skill = Skill(Mock(return_value=browser), Mock())
        return skill.choose("Choose size M"), skill.act
    agent = runner(page, None)
    agent.state["browser"] = browser
    decision = agent.command("predict")["decision"]

    def act():
        result = agent.command("act", {"fingerprint": agent.state["page"]["fingerprint"]})
        return {"typed": result["history"][-1]["typed"], "blocked": result["reason"]}

    return decision, act


@pytest.mark.parametrize("surface", ["agent", "skill"])
@pytest.mark.parametrize("transition", ["region removed", "new document", "different tab", "DOM control", "disabled"])
def test_screenshot_observation_must_still_qualify(monkeypatch, surface, transition):
    page = screen_page(tabs=[{"index": 1, "active": True}])
    after = screen_page(**{
        "region removed": {"visual_regions": []},
        "new document": {"page_key": [2.0, page["url"]]},  # reload at the same URL
        "different tab": {"tabs": [{"index": 2, "active": True}]},
        "DOM control": {"actions": PAGE["actions"]},
        "disabled": {},
    }[transition])
    if transition != "different tab":
        after["tabs"] = page["tabs"]

    def observe(*, screenshot):
        if screenshot and transition == "disabled":
            monkeypatch.setenv("JEV_VISUAL_FALLBACK", "0")
        return after if screenshot else page

    browser = Mock(observe=Mock(side_effect=observe), settle=Mock(side_effect=lambda p, **_: p))
    post, calls = typesafe("DONE", None)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    decision, _ = choose_pending(surface, page, browser)
    assert not decision["visual"] and decision["choice"] == "DONE"
    assert len(calls) == 1 and "assets" not in calls[0][0]
    browser.act.assert_not_called()


def test_canvas_click_followed_by_dom_receipt_sends_no_second_image(monkeypatch):
    page = screen_page()
    agent = runner(page, None)
    receipt = screen_page(text="Size confirmed", visual_regions=[], screenshot="cHJpdmF0ZQ==")
    # Local screenshots stay available to an inspector even on the receipt.
    agent.screenshots = True
    browser = agent.state["browser"]
    browser.observe.side_effect = [screen_page(), receipt]
    browser.act.return_value = {"executed": "visual_click"}
    click, first = typesafe("VISUAL_CLICK", {"left": .15, "top": .15, "right": .25, "bottom": .2})
    done, last = typesafe("DONE", None)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", lambda *a, **kw: (done if first else click)(*a, **kw))
    agent.command("tick")
    assert agent.command("tick")["status"] == "done"
    browser.act.assert_called_once()
    assert first[0][0]["assets"] and "assets" not in last[0][0]
    assert agent.state["page"]["screenshot"] == "cHJpdmF0ZQ=="


@pytest.mark.parametrize("surface", ["agent", "skill"])
@pytest.mark.parametrize("transition", ["same field", "replaced region", "moved field", "navigation",
                                        "stale pixels", "disabled", "observation failed"])
def test_visual_readback_is_pinned_to_the_typed_field(monkeypatch, surface, transition):
    page = screen_page()
    after = screen_page(screenshot="dHlwZWQ=", **{
        "replaced region": {"visual_regions": [{**CANVAS, "node": CANVAS["node"] + 1}]},
        "moved field": {"visual_regions": [{**CANVAS, "rect": {**CANVAS["rect"], "x": 0}}]},
        "navigation": {"page_key": [2.0, page["url"]]},
    }.get(transition, {}))
    browser = Mock(settle=Mock(side_effect=lambda p, **_: p))

    def observe(*, screenshot):
        if not browser.act.called:
            return page
        if transition == "observation failed":
            raise StalePage("navigating")
        if transition == "disabled":
            monkeypatch.setenv("JEV_VISUAL_FALLBACK", "0")
        return after

    browser.observe.side_effect = observe

    def fresh(_page, action=None):
        return not (transition == "stale pixels" and browser.act.called and action is not None)

    browser.fresh.side_effect = fresh
    browser.act.return_value = {"typed": "unverified"}
    post, _ = typesafe("VISUAL_TYPE", {"left": .15, "top": .15, "right": .25, "bottom": .2})
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    monkeypatch.setattr(loop if surface == "agent" else skill_module, "field_text",
                        Mock(return_value=("M", {"model": "test", "latency_ms": 1})))
    readback = Mock(return_value=True)
    monkeypatch.setattr(loop, "verify_screen_text", readback)
    decision, act = choose_pending(surface, page, browser)
    assert decision["choice"] == "visual_type"
    result = act()
    browser.act.assert_called_once()
    if transition == "same field":
        assert result["typed"] == "visual_verified" and not result.get("blocked")
        assert readback.call_args.args[0] == "dHlwZWQ="
    else:
        assert result["typed"] == "unverified" and result["blocked"]
        readback.assert_not_called()


@pytest.mark.parametrize("surface", ["agent", "skill"])
@pytest.mark.parametrize("change", ["stale screen", "disable fallback"])
def test_stale_screen_never_reaches_the_pending_text_helper(monkeypatch, surface, change):
    page = screen_page()
    browser = Mock(observe=Mock(return_value=page), settle=Mock(side_effect=lambda p, **_: p))
    post, _ = typesafe("VISUAL_TYPE", {"left": .15, "top": .15, "right": .25, "bottom": .2})
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    helper = Mock()
    monkeypatch.setattr(loop if surface == "agent" else skill_module, "field_text", helper)
    _, act = choose_pending(surface, page, browser)
    if change == "stale screen":
        # No DOM marker changed: only a check against the screen action notices the new pixels.
        browser.fresh.side_effect = lambda _, action=None: action is None
    else:
        monkeypatch.setenv("JEV_VISUAL_FALLBACK", "0")
    with pytest.raises(StalePage):
        act()
    helper.assert_not_called()
    browser.act.assert_not_called()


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
