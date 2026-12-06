"""The backend-independent skill operations. Offline; the browser and models are mocked."""

from unittest.mock import Mock

import pytest

from jev_ultrafast import skill as skill_module
from jev_ultrafast.browser import StalePage
from jev_ultrafast.skill import Skill

PAGE = {
    "url": "u",
    "title": "t",
    "actions": [{"id": "e1", "kind": "click", "label": "Go", "role": "button", "value": "", "node": 1}],
}
DECISION = {
    "choice": "e1",
    "operation": "CLICK",
    "target": "1",
    "confidence": 1.0,
    "operation_probabilities": {"CLICK": 1.0},
    "latency_ms": 1,
}


@pytest.fixture
def skill(monkeypatch):
    browser = Mock(observe=Mock(return_value=PAGE), settle=Mock(side_effect=lambda p: p))
    monkeypatch.setattr(skill_module, "choose", Mock(return_value=dict(DECISION)))
    s = Skill(Mock(return_value=browser), Mock())
    s.browser = browser
    return s


@pytest.mark.parametrize("change", ["tab", "url", "document", "scope", "scope_node", "frame"])
def test_manual_snapshot_resets_across_boundaries(skill, change):
    page = {**PAGE, "text": "Go", "page_key": [1], "marker": [1, 7], "frames": {"f": {"marker": [2]}}}
    skill.browser.observe.return_value = page
    skill.browser.tab_id = "tab-1"
    kwargs = {"scope_selector": "#panel"} if change in {"scope", "scope_node"} else {}
    assert skill.snapshot(diff=True, **kwargs)["kind"] == "full"
    assert skill.snapshot(diff=True, **kwargs)["kind"] == "diff"
    if change == "tab":
        skill.browser.tab_id = "tab-2"
    elif change == "scope":
        kwargs["scope_selector"] = "#other"
    else:
        page.update({
            "url": {"url": "same-document-navigation"},
            "document": {"page_key": [3]},
            "scope_node": {"marker": [1, 8]},
            "frame": {"frames": {"f": {"marker": [4]}}},
        }[change])
    assert skill.snapshot(diff=True, **kwargs)["kind"] == "full"


def test_manual_snapshot_reports_removed_control_and_text(skill, monkeypatch):
    page = {**PAGE, "text": "Before\nGo\nAfter", "page_key": [1]}
    skill.browser.observe.return_value = page
    skill.browser.tab_id = "tab-1"
    model = Mock(side_effect=AssertionError("Manual snapshots must not ask TypeSafe"))
    monkeypatch.setattr(skill_module, "choose", model)
    first = skill.snapshot()
    assert "1" in first["elements"]
    first["elements"].clear()  # Caller mutation cannot corrupt the next delta.
    skill.browser.observe.return_value = {**page, "text": "Before\nAfter", "actions": []}
    delta = skill.snapshot(diff=True)
    assert delta["removed"] == ["1"]
    assert delta["text_patch"] == {"start_line": 1, "delete": 1, "lines": []}
    assert skill.browser.observe.call_count == skill.release.call_count == 2
    skill.browser.act.assert_not_called()


def test_act_executes_a_decision_at_most_once(skill):
    skill.choose("Press Go")
    assert skill.act()["executed"] == "e1"
    with pytest.raises(ValueError, match="jev_choose"):
        skill.act()
    assert skill.browser.act.call_count == 1


def test_sessions_are_released_even_when_the_page_went_stale(skill):
    skill.choose("Press Go")
    skill.browser.act.side_effect = StalePage("changed")
    with pytest.raises(StalePage):
        skill.act()
    # one attach for choose, one for act; both released
    assert skill.open_browser.call_count == 2
    assert skill.release.call_count == 2
    with pytest.raises(ValueError, match="jev_choose"):
        skill.act()  # a stale decision is not kept for a retry


def test_choose_releases_its_session_when_the_model_fails(skill, monkeypatch):
    monkeypatch.setattr(skill_module, "choose", Mock(side_effect=RuntimeError("Model unavailable")))
    with pytest.raises(RuntimeError):
        skill.choose("Press Go")
    skill.release.assert_called_once()


@pytest.mark.parametrize("choice", ["DONE", "BLOCKED"])
def test_done_and_blocked_execute_nothing(skill, monkeypatch, choice):
    monkeypatch.setattr(skill_module, "choose", Mock(return_value={**DECISION, "choice": choice}))
    skill.choose("Press Go")
    assert skill.act() == {"executed": choice}
    skill.browser.act.assert_not_called()
    assert skill.open_browser.call_count == 1  # act() did not reattach


def test_missing_text_value_blocks_without_typing(skill, monkeypatch):
    fill = {"id": "e2", "kind": "fill", "label": "Phone", "role": "textbox", "value": "", "node": 2}
    page = {**PAGE, "text": "", "actions": [fill]}
    skill.browser.observe.return_value = page
    monkeypatch.setattr(skill_module, "choose", Mock(return_value={**DECISION, "choice": "e2"}))
    monkeypatch.setattr(skill_module, "field_text", Mock(side_effect=skill_module.MissingValue("no phone")))
    skill.choose("Sign up")
    assert skill.act() == {"executed": None, "blocked": "no phone"}
    skill.browser.act.assert_not_called()




def test_run_releases_when_the_loop_fails(skill, monkeypatch):
    monkeypatch.setattr(skill_module.loop.Agent, "attach", Mock(side_effect=StalePage("gone")))
    with pytest.raises(StalePage):
        skill.run("goal")
    skill.release.assert_called_once_with(skill.browser)


def test_browser_error_after_possible_input_reports_unknown_outcome_once(skill):
    skill.choose("Press Go")
    skill.browser.act.side_effect = TimeoutError("CDP")
    with pytest.raises(RuntimeError, match="outcome unknown"):
        skill.act()
    skill.release.assert_called()
    with pytest.raises(ValueError, match="jev_choose"):
        skill.act()
    assert skill.browser.act.call_count == 1


def test_act_reports_whether_typed_text_was_read_back(skill, monkeypatch):
    fill = {"id": "e2", "kind": "fill", "label": "Post", "role": "textbox", "value": "", "node": 2}
    skill.browser.observe.return_value = {**PAGE, "text": "", "actions": [fill]}
    monkeypatch.setattr(skill_module, "choose", Mock(return_value={**DECISION, "choice": "e2"}))
    monkeypatch.setattr(skill_module, "field_text", Mock(return_value=("hello", {})))
    skill.browser.act.return_value = {"executed": "e2", "typed": "unverified"}
    skill.choose("Write a post")
    assert skill.act()["typed"] == "unverified"


def test_cancel_discards_decision_without_reattaching_or_acting(skill):
    skill.choose("Press Go")
    skill.release.assert_called_once_with(skill.browser)  # choose does not retain a session
    skill.cancel()
    skill.cancel()
    assert skill.pending is None
    skill.browser.act.assert_not_called()
    assert skill.open_browser.call_count == 1
    assert skill.release.call_count == 1
    with pytest.raises(ValueError, match="jev_choose"):
        skill.act()


@pytest.mark.parametrize("error", [RuntimeError("model failure"), KeyboardInterrupt()])
def test_failed_replacement_choose_cannot_leave_an_old_decision(skill, monkeypatch, error):
    skill.choose("Press Go")
    monkeypatch.setattr(skill_module, "choose", Mock(side_effect=error))
    with pytest.raises(type(error)):
        skill.choose("A different goal")
    assert skill.pending is None
    assert skill.release.call_count == 2
    skill.browser.act.assert_not_called()
    with pytest.raises(ValueError, match="jev_choose"):
        skill.act()


def test_malformed_choose_result_does_not_leave_a_pending_decision(skill, monkeypatch):
    monkeypatch.setattr(skill_module, "choose", Mock(return_value={"choice": "e1"}))
    with pytest.raises(KeyError):
        skill.choose("Press Go")
    assert skill.pending is None
    skill.release.assert_called_once_with(skill.browser)


def test_replacement_choose_attach_failure_clears_old_decision(skill):
    skill.choose("Press Go")
    skill.open_browser.side_effect = RuntimeError("cannot attach")
    with pytest.raises(RuntimeError, match="cannot attach"):
        skill.choose("A different goal")
    assert skill.pending is None
    assert skill.release.call_count == 1
    skill.browser.act.assert_not_called()


def test_run_discards_old_decision_even_if_initial_observation_fails(skill):
    skill.choose("Press Go")
    skill.browser.observe.side_effect = RuntimeError("navigation interrupted")
    with pytest.raises(RuntimeError, match="navigation interrupted"):
        skill.run("A different goal")
    assert skill.pending is None
    assert skill.release.call_count == 2
    skill.browser.act.assert_not_called()
    with pytest.raises(ValueError, match="jev_choose"):
        skill.act()


def test_interrupted_action_is_released_and_cannot_be_replayed(skill):
    skill.choose("Press Go")
    skill.browser.act.side_effect = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        skill.act()
    assert skill.pending is None
    assert skill.release.call_count == 2
    skill.browser.act.assert_called_once()
    with pytest.raises(ValueError, match="jev_choose"):
        skill.act()


def test_interrupted_text_generation_cannot_be_replayed(skill, monkeypatch):
    fill = {"id": "e2", "kind": "fill", "label": "Post", "role": "textbox", "value": "", "node": 2}
    skill.browser.observe.return_value = {**PAGE, "text": "", "actions": [fill]}
    monkeypatch.setattr(skill_module, "choose", Mock(return_value={**DECISION, "choice": "e2"}))
    monkeypatch.setattr(skill_module, "field_text", Mock(side_effect=KeyboardInterrupt()))
    skill.choose("Write a post")
    with pytest.raises(KeyboardInterrupt):
        skill.act()
    assert skill.pending is None
    assert skill.open_browser.call_count == 1  # text generation happens before reattaching
    skill.release.assert_called_once_with(skill.browser)
    skill.browser.act.assert_not_called()
    with pytest.raises(ValueError, match="jev_choose"):
        skill.act()
