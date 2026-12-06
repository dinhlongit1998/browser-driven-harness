"""Offline regressions for observed identities, bounded context and semantic diffs."""

from copy import deepcopy
from unittest.mock import Mock

import httpx
import pytest

from jev_ultrafast import model


def action(node, kind="click", **extra):
    return {"id": f"e{node}_{kind}", "node": node, "kind": kind,
            "role": "button", "label": f"Control {node}", "value": "", **extra}


def page(actions=None, **extra):
    return {"url": "https://fixture.test/", "title": "Fixture", "text": "",
            "actions": actions or [action(10), action(40)], "page_key": [100, "url"], **extra}


def build(p=None, goal="Inspect controls", history=None, budget=65536):
    from jev_ultrafast.context import build_request
    p = p or page()
    elements, targets, controls = model.action_space(p["actions"])
    return build_request(p, goal, history or [], elements, targets, controls, max_bytes=budget)[0]


def size(body):
    return len(httpx.Request("POST", "https://fixture.test", json=body).content)


def test_surviving_indices_do_not_change_when_another_node_is_inserted():
    original = [action(10), action(40)]
    before = {e["label"]: e["index"] for e in model.action_space(original)[0]}
    after = {e["label"]: e["index"] for e in model.action_space([action(70), *original])[0]}
    assert before == {k: after[k] for k in before} == {"Control 10": "10", "Control 40": "40"}


def test_sparse_select_options_use_observed_option_indices():
    actions = [action(40, "select", label="Category → Design", option_index=3, value="design"),
               action(40, "select", label="Category → Coastal", option_index=7, value="coastal")]
    elements, targets, _ = model.action_space(actions)
    assert [o["index"] for o in elements[0]["options"]] == ["40:3", "40:7"]
    assert targets["SELECT"]["40:7"]["value"] == "coastal"


def test_compact_heads_reference_full_current_elements_without_repeating_labels():
    body = build()
    assert body["state"]["elements"][0]["label"] == "Control 10"
    assert "Control 10" not in str(body["questions"]["click_target"]["criteria"])
    assert set(body["questions"]["click_target"]["criteria"]) == {"10", "40"}
    assert "DONE" in body["questions"]["operation"]["criteria"]


def test_unicode_budget_counts_actual_wire_bytes_and_trims_text_before_elements():
    p = page(text="城市🏙" * 4000)
    unchanged = deepcopy(p)
    body = build(p, budget=6000)
    assert size(body) <= 6000
    assert len(body["state"]["elements"]) == 2
    assert body["state"]["context"]["omitted_text_chars"] > 0
    assert "DONE" not in body["questions"]["operation"]["criteria"]
    assert p == unchanged


def test_budget_drops_complete_select_groups_and_keeps_target_sets_consistent():
    actions = [action(10)] + [action(40, "select", label="Category → " + "x" * 1000,
                                   option_index=i, value=str(i)) for i in range(1, 9)]
    body = build(page(actions), budget=6000)
    assert size(body) <= 6000
    assert [e["index"] for e in body["state"]["elements"]] == ["10"]
    assert "select_target" not in body["questions"]
    assert "SELECT" not in body["questions"]["operation"]["criteria"]
    assert body["state"]["context"]["omitted_elements"] == 1


def test_oldest_history_is_trimmed_before_elements_and_reported():
    history = [{"action": str(i) + "x" * 2000, "kind": "click"} for i in range(12)]
    # Room for the fixed request and one 2 KB history entry, not two.
    body = build(history=history, budget=7000)
    assert size(body) <= 7000
    assert len(body["state"]["elements"]) == 2
    assert body["state"]["context"]["omitted_history"] >= 10
    assert body["state"]["recent_actions"][-1]["action"].startswith("11")


@pytest.mark.parametrize("extra", [{"omitted_actions": 1}, {"text_truncated": True}])
def test_snapshot_omissions_also_remove_done(extra):
    body = build(page(**extra))
    assert body["state"]["context"]["incomplete"] is True
    assert "DONE" not in body["questions"]["operation"]["criteria"]


def test_impossible_budget_never_calls_transport(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "offline")
    monkeypatch.setenv("TYPESAFE_MAX_REQUEST_BYTES", "100")
    post = Mock()
    monkeypatch.setattr(model, "post_json", post)
    with pytest.raises(ValueError, match="budget"):
        model.choose(page(), "x" * 10000, [])
    post.assert_not_called()


def test_model_cannot_select_target_omitted_by_budget(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "offline")
    monkeypatch.setenv("TYPESAFE_MAX_REQUEST_BYTES", "6000")

    def post(_url, _key, body):
        return {"model": "offline", "answers": {
            "operation": {"choice": "CLICK", "confidence": 1, "probabilities": {
                key: int(key == "CLICK") for key in body["questions"]["operation"]["criteria"]}},
            "click_target": {"choice": "40", "confidence": 1, "probabilities": {"10": 0, "40": 1}},
        }}

    monkeypatch.setattr(model, "post_json", post)
    p = page([action(10), action(40, label="x" * 10000)])
    with pytest.raises(ValueError, match="no action executed"):
        model.choose(p, "Inspect controls", [])


def test_semantic_diff_reports_state_changes_but_not_geometry():
    from jev_ultrafast.observation import element_diff
    before = page([action(10), action(40)])
    after = page([action(10, rect={"x": 100}), action(40, checked="true"), action(70)])
    diff = element_diff(before, after)
    assert diff == {"reset": False, "added": ["70"], "changed": ["40"], "removed": []}
    assert element_diff(after, page([action(10)]))["removed"] == ["40", "70"]


def test_navigation_resets_diff_even_when_node_numbers_are_reused():
    from jev_ultrafast.observation import element_diff
    assert element_diff(page(), page(page_key=[200, "url"])) == {
        "reset": True, "added": ["10", "40"], "changed": [], "removed": []}


def test_snapshot_diff_is_exported_after_an_agent_observation():
    from jev_ultrafast.agent import Agent
    before = page([action(10)])
    after = page([action(10, checked="true"), action(70)])
    browser = Mock(observe=Mock(side_effect=[before, after]))
    agent = Agent.attach(browser, "Inspect controls")
    agent._observe()
    assert agent.snapshot()["element_diff"] == {
        "reset": False, "added": ["70"], "changed": ["10"], "removed": []}


def test_no_history_is_silently_lost_before_the_budget_requires_it():
    history = [{"action": str(i), "kind": "click"} for i in range(12)]
    body = build(history=history)
    assert len(body["state"]["recent_actions"]) == 12
    assert body["state"]["context"]["omitted_history"] == 0
    assert "DONE" in body["questions"]["operation"]["criteria"]


def test_model_done_is_rejected_when_observation_was_truncated(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "offline")

    def post(_url, _key, body):
        probabilities = {i: 0 for i in body["questions"]["operation"]["criteria"]}
        probabilities["DONE"] = 1
        return {"model": "offline", "answers": {
            "operation": {"choice": "DONE", "confidence": 1, "probabilities": probabilities}}}

    monkeypatch.setattr(model, "post_json", post)
    with pytest.raises(ValueError, match="no action executed"):
        model.choose(page(omitted_actions=1), "Inspect controls", [])


def test_equal_local_node_ids_in_different_frames_cannot_alias_targets():
    actions = [action(1, label="Root"), action(1, frame_id="frame-a", label="First frame"),
               action(1, frame_id="frame-b", label="Second frame")]
    body = build(page(actions))
    assert {e["index"]: e["label"] for e in body["state"]["elements"]} == {
        "1": "Root", "frame-a.1": "First frame", "frame-b.1": "Second frame",
    }
    assert set(body["questions"]["click_target"]["criteria"]) == {"1", "frame-a.1", "frame-b.1"}


def test_unobserved_frame_context_prevents_model_completion():
    body = build(page(omitted_frames=1))
    assert body["state"]["context"]["incomplete"] is True
    assert "DONE" not in body["questions"]["operation"]["criteria"]


def test_budget_omits_canvas_region_group_without_leaving_executable_orphan_targets():
    actions = [action(10)] + [action(40, "canvas_click", region=i, label="Board → "+"x"*1000)
                              for i in range(9)]
    body = build(page(actions), budget=6000)
    assert size(body) <= 6000
    assert [e["index"] for e in body["state"]["elements"]] == ["10"]
    assert "canvas_click_target" not in body["questions"]
    assert "CANVAS_CLICK" not in body["questions"]["operation"]["criteria"]
    assert "DONE" not in body["questions"]["operation"]["criteria"]


@pytest.mark.parametrize("position", [0, 40, 79])
def test_budget_offers_exact_goal_target_among_similarly_numbered_controls(position):
    target = action(730, label="Reopen invoice #81")
    controls = [action(i, label=f"Reopen invoice #{8100 + i} · " + "詳" * 400) for i in range(79)]
    controls.insert(position, target)
    body = build(page(controls, omitted_actions=12), goal="Please reopen invoice #81.", budget=65536)
    clicks = body["questions"]["click_target"]["criteria"]
    context = body["state"]["context"]
    assert size(body) <= 65536 and 0 < len(clicks) < len(controls)
    assert any(e["index"] == "730" and e["label"] == target["label"] for e in body["state"]["elements"])
    assert "730" in clicks and "DONE" not in body["questions"]["operation"]["criteria"]
    observed = len(controls) + 12  # controls in this snapshot plus the actions it already omitted
    assert context["observed_count"] == observed
    assert context["offered_count"] == len(clicks) and context["omitted_count"] == observed - len(clicks)


def test_oversized_goal_matching_group_does_not_hide_smaller_actions():
    actions = [action(9, "select", label="Violet → " + "x" * 8000, option_index=1),
               action(13, label="Violet preview")]
    body = build(page(actions), goal="Inspect Violet", budget=6000)
    assert set(body["questions"]["click_target"]["criteria"]) == {"13"}
    assert "select_target" not in body["questions"] and body["state"]["context"]["incomplete"]
