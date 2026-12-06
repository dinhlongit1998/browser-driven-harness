"""Exercise Gemini's typed decisions through the real validator without network access."""

import json

import httpx
import pytest

from jev_ultrafast import model
from tools.challenge_capabilities import GEMINI_MODEL, GEMINI_URL, CallCounter, send_gemini


def answer(choice, ids):
    return {"choice": choice, "confidence": 1.0, "probabilities": {i: float(i == choice) for i in ids}}


@pytest.mark.parametrize("target", ["2", "3"])
def test_only_an_observed_target_for_the_selected_operation_can_execute(monkeypatch, target):
    page = {"url": "http://fixture.test", "title": "Catalog", "text": "Find a book", "actions": [
        {"id": "e1", "kind": "click", "label": "Back", "role": "button", "node": 1},
        {"id": "e2", "kind": "click", "label": "Find", "role": "button", "node": 2},
        {"id": "e3", "kind": "fill", "label": "Search", "role": "textbox", "node": 3},
    ]}
    monkeypatch.setenv("JEV_GEMINI_API_KEY", "local-test-key")

    def reply(request):
        assert str(request.url) == GEMINI_URL
        assert request.headers["x-goog-api-key"] == "local-test-key"
        assert "authorization" not in request.headers
        payload = json.loads(request.content)
        assert payload["model"] == GEMINI_MODEL
        assert json.loads(payload["input"])["page"]["text"] == page["text"]
        operation = payload["questions"]["operation"]
        assert json.loads(operation["instructions"])["goal"] == "Click Find"
        click = payload["questions"]["click_target"]
        assert set(click["criteria"]) == {"1", "2"}
        assert "type_text_target" not in payload["questions"]  # one field, no decision to make
        return httpx.Response(200, json={"answers": {
            "operation": answer("CLICK", operation["criteria"]),
            "click_target": answer(target, {"1", target}),
        }, "usage": {"total_output_tokens": 0}})

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        counter = CallCounter(client, GEMINI_URL)
        monkeypatch.setattr(model, "CLIENT", counter)
        if target == "2":
            decision = model.choose(page, "Click Find", [], send=send_gemini)
            assert model.selected_action(decision, page)["label"] == "Find"
            assert decision["usage"] == {"total_output_tokens": 0}
        else:
            with pytest.raises(ValueError, match="no action executed"):
                model.choose(page, "Click Find", [], send=send_gemini)
        assert counter.counts == {"model_calls": 1}


def test_forced_terminal_decision_makes_no_api_call(monkeypatch):
    monkeypatch.delenv("JEV_GEMINI_API_KEY", raising=False)
    page = {"url": "http://fixture.test", "title": "Catalog", "text": "", "actions": [], "omitted_actions": 1}
    decision = model.choose(page, "Click Find", [], send=send_gemini)
    assert decision["choice"] == "BLOCKED"  # Incomplete context forbids DONE.
