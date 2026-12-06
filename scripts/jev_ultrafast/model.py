"""Typed decision requests and an optional OpenAI-compatible text helper."""

import json
import math
import os
import re
import threading
import time

import httpx

from .context import VISUAL_LABELS, build_request
from .questions import TEXT_VALUE

CLIENT = httpx.Client(http2=True, timeout=25)
TYPESAFE_URL = "https://api.typesafe.ai/v1/systemone"
DEFAULT_TEXT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_TEXT_MODEL = "inception/mercury-2.5"
# Observed control states the model sees on elements and target criteria.
STATES = ("checked", "selected", "expanded", "pressed")
# TypeSafe accepts image assets only with this header.
IMAGE_HEADERS = {"TypeSafe-Danger-Zone-Images": "true"}
# A Box is used only when a separate question finds its target present and unambiguous at least this likely.
VISUAL_MIN_AVAILABLE = 0.8
# Visual text readback must be at least this likely to count as visual_verified.
VISUAL_MIN_READBACK = 0.9
# Observed actions that mean the DOM itself offers something to operate.
DOM_KINDS = {"click", "fill", "select", "upload", "drag", "switch_tab"}


class MissingValue(ValueError):
    """The goal does not contain a value for the selected field. Nothing is typed or guessed."""


def warm_connections(decision_url=TYPESAFE_URL):
    """Open the TLS/HTTP2 connections before the first decision needs them.

    The probe is a bodyless HEAD, so it never reaches a model; any response or error is ignored.
    """

    def probe():
        urls = [decision_url]
        if os.environ.get("TEXT_MODEL_API_KEY"):
            urls.append(os.environ.get("TEXT_MODEL_BASE_URL", DEFAULT_TEXT_BASE_URL).rstrip("/") + "/models")
        for url in urls:
            try:
                CLIENT.head(url, timeout=5)
            except httpx.HTTPError:
                pass

    threading.Thread(target=probe, daemon=True).start()


def error_detail(response):
    """The provider's message, short enough to read. Quota and rate-limit reasons sit at the end, so keep both ends."""
    try:
        error = response.json()
        error = error[0] if isinstance(error, list) else error
        text = error["error"]["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        text = response.text
    text = " ".join(str(text).split())
    return text if len(text) <= 300 else text[:100] + " ... " + text[-200:]


# Errors where the request never reached the provider, or its connection dropped before a response.
# A ReadTimeout is not retried: the provider may still be working on (and billing) that request.
RETRIED_TRANSPORT_ERRORS = (httpx.NetworkError, httpx.ConnectTimeout, httpx.WriteTimeout, httpx.PoolTimeout,
                            httpx.RemoteProtocolError)
RETRIED_STATUSES = {429, 502, 503, 504, 529}


def post_json(url, key, body, headers=None):
    auth = {"Authorization": f"Bearer {key}"} if key is not None else {}
    request_headers = {**auth, **(headers or {})}
    for attempt in range(3):
        try:
            response = CLIENT.post(url, json=body, headers=request_headers)
        except RETRIED_TRANSPORT_ERRORS as error:
            # No browser action is involved in a model call, so resending the request is safe.
            if attempt < 2:
                time.sleep(0.5 * 2**attempt)
                continue
            raise RuntimeError(f"Model connection failed ({type(error).__name__}); no action executed.") from None
        except httpx.HTTPError as error:
            raise RuntimeError(f"Model connection failed ({type(error).__name__}); no action executed.") from None
        if response.status_code in RETRIED_STATUSES and attempt < 2:
            time.sleep(0.5 * 2**attempt)
            continue
        if response.is_error:
            raise RuntimeError(
                f"Model provider returned HTTP {response.status_code}: {error_detail(response)}; no action executed."
            )
        try:
            result = response.json()
        except ValueError:
            raise RuntimeError("Model provider returned invalid JSON; no action executed.") from None
        if isinstance(result, dict) and result.get("error") is not None:
            # Some providers report failures inside a 2xx body.
            raise RuntimeError(
                f"Model provider returned HTTP {response.status_code}: {error_detail(response)}; no action executed."
            )
        return result
    raise RuntimeError("Model unavailable")


def validate_choice(answer, ids):
    try:
        probabilities = answer["probabilities"]
        if not isinstance(probabilities, dict):
            raise ValueError()
        numbers = [*probabilities.values(), answer["confidence"]]
        valid = (
            answer["choice"] in ids
            and set(probabilities) == set(ids)
            and all(type(n) in (int, float) and 0 <= n <= 1 for n in numbers)
            and abs(sum(probabilities.values()) - 1) < 0.02
            and probabilities[answer["choice"]] >= max(probabilities.values()) - 1e-6
        )
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError("Invalid decision response; no action executed.")
    return answer


def action_space(actions):
    """One index per observed element; each operation has its own valid target choices."""
    elements, indices, targets, controls = [], {}, {}, {}
    operations = {"click": "CLICK", "fill": "TYPE_TEXT", "select": "SELECT", "drag": "DRAG",
                  "upload": "UPLOAD", "canvas_click": "CANVAS_CLICK", "switch_tab": "SWITCH_TAB"}
    for action in actions:
        kind = action["kind"]
        if kind not in operations and kind != "scroll":
            controls[action["id"].upper()] = action
            continue
        local_node = "tab"+str(action["index"]) if kind == "switch_tab" else action.get("node", "document")
        node = (action.get("frame_id"), local_node)
        if node not in indices:
            index = (action["frame_id"]+"." if action.get("frame_id") else "")+str(local_node)
            element = {k: action[k] for k in ("role", "value", "scroll", *STATES) if k in action}
            if kind == "scroll":
                element["role"] = "scrollarea"
            elif kind == "switch_tab":
                element["role"] = "tab"
            element.update(index=index, label=action["label"].split(" → ")[0], operations=[])
            if kind == "select":
                element["value"] = action.get("current_value", "")
                element["options"] = []
            elements.append(element)
            indices[node] = element
        element = indices[node]
        index = element["index"]
        operation = (("SCROLL_DOWN" if action["delta"] > 0 else "SCROLL_UP")
                     if kind == "scroll" else operations[kind])
        group = targets.setdefault(operation, {})
        if operation not in element["operations"]:
            element["operations"].append(operation)
        target = index
        if kind in {"select", "drag", "upload", "canvas_click"}:
            suffix = action.get("option_index", action.get("target_node",
                                action.get("file_index", action.get("region", 0))))
            target = f"{index}:{suffix}"
            element.setdefault("options", []).append({
                "index": target, "label": action["label"].split(" → ", 1)[-1],
                "value": action.get("value", ""),
            })
        group[target] = action
    return elements, targets, controls


def visual_enabled():
    """Screen fallback is on unless JEV_VISUAL_FALLBACK=0. It sends a viewport screenshot to TypeSafe."""
    return os.environ.get("JEV_VISUAL_FALLBACK", "1") != "0"


def can_see(page):
    """The page has observed regions the DOM cannot describe, so a screenshot decision could reach them."""
    return visual_enabled() and page.get("scope_selector") is None and bool(page.get("visual_regions"))


def screen_needed(page):
    """Only pixels can make progress: visual regions are visible and the DOM offers nothing to operate."""
    return can_see(page) and not any(a["kind"] in DOM_KINDS for a in page["actions"])


def valid_probability(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1


def validate_box(answer):
    """A Box answer: four edges as fractions of the screenshot, left < right and top < bottom."""
    try:
        box = answer["box"]
        edges = [box[k] for k in ("left", "top", "right", "bottom")]
        valid = (all(valid_probability(n) for n in [*edges, answer["confidence"]])
                 and box["left"] < box["right"] and box["top"] < box["bottom"])
    except (KeyError, TypeError):
        valid = False
    if not valid:
        raise ValueError("Invalid TypeSafe box; no action executed.")
    return answer


def visual_action(operation, answer, page):
    """The executable action a Box names: its centre, in viewport CSS pixels, inside the smallest observed visual
    region that contains it. None when the centre lies outside every region: pixels elsewhere are DOM content."""
    box = validate_box(answer)["box"]
    w, h = page["w"], page["h"]
    x, y = (box["left"] + box["right"]) / 2 * w, (box["top"] + box["bottom"]) / 2 * h
    regions = [r for r in page.get("visual_regions") or []
               if r["rect"]["x"] <= x < r["rect"]["x"] + r["rect"]["w"]
               and r["rect"]["y"] <= y < r["rect"]["y"] + r["rect"]["h"]]
    if not regions:
        return None
    region = min(regions, key=lambda r: r["rect"]["w"] * r["rect"]["h"])
    kind = operation.lower()
    noun = "text field" if kind == "visual_type" else "control"
    return {
        "id": kind, "kind": kind, "node": region["node"], "x": round(x, 1), "y": round(y, 1),
        "rect": {"x": box["left"] * w, "y": box["top"] * h,
                 "w": (box["right"] - box["left"]) * w, "h": (box["bottom"] - box["top"]) * h},
        "role": "textbox" if kind == "visual_type" else None,
        "label": f"Screen {noun} at ({round(x)}, {round(y)}) in {region['label'] or region['kind']}",
    }


def choose(state, goal, history, visual=False, *, send=None):
    """One decision request: the operation and a speculative target for every eligible operation.

    The default transport is TypeSafe. An alternative `send(body)` returns the same typed choice answers.
    In visual mode the request also includes Box heads and a viewport screenshot.
    """
    # Capture for the inspector or recording is not permission to send pixels. Gate the actual request.
    visual = bool(visual and can_see(state) and state.get("screenshot"))
    elements, targets, controls = action_space(state["actions"])
    body, targets = build_request(state, goal, history, elements, targets, controls,
                                  screenshot=state["screenshot"] if visual else None)
    operations = body["questions"]["operation"]["criteria"]
    started = time.perf_counter()
    if send is None:
        key = os.environ.get("TYPESAFE_API_KEY")
        if not key:
            raise ValueError("Choosing an action needs TYPESAFE_API_KEY; set it in .env. No action executed.")
        result = post_json(TYPESAFE_URL, key, body, **({"headers": IMAGE_HEADERS} if visual else {}))
    else:
        result = send(body)
    if not isinstance(result, dict) or not isinstance(result.get("answers"), dict):
        raise ValueError("Invalid decision response; no action executed.")
    answers = result["answers"]
    operation_answer = validate_choice(answers.get("operation", {}), operations)
    operation = operation_answer["choice"]
    target = None
    target_answer = None
    action = None
    reason = None
    probabilities = {}
    if operation in targets:
        # Unused target heads cannot cause an action. Validate the head selected by the operation.
        target_answer = validate_choice(answers.get(operation.lower() + "_target", {}), targets[operation])
        target = target_answer["choice"]
        choice = targets[operation][target]["id"]
        probabilities = {a["id"]: target_answer["probabilities"][index] for index, a in targets[operation].items()}
    elif operation in VISUAL_LABELS:
        available = answers.get(operation.lower() + "_available")
        available = available.get("noul") if isinstance(available, dict) else None
        if valid_probability(available) and available >= VISUAL_MIN_AVAILABLE:
            target_answer = answers.get(operation.lower() + "_target")
            action = visual_action(operation, target_answer, state)
        # An absent, ambiguous, or out-of-region screen target executes nothing; the loop treats it as BLOCKED.
        choice = action["id"] if action else "BLOCKED"
        if action is None:
            reason = "No unambiguous screen target inside an observed visual region; no action executed."
        probabilities[choice] = operation_answer["probabilities"][operation]
    else:
        choice = controls[operation]["id"] if operation in controls else operation
        probabilities[choice] = operation_answer["probabilities"][operation]
    return {
        "choice": choice,
        "operation": operation,
        "target": target,
        # Set only for a screen operation: its action is not one of the observed page's actions.
        "action": action,
        "visual": visual,
        "reason": reason,
        "confidence": operation_answer["confidence"],
        "probabilities": probabilities,
        "operation_probabilities": operation_answer["probabilities"],
        "target_probabilities": target_answer["probabilities"] if target else {},
        "target_confidence": target_answer["confidence"] if target_answer else None,
        "raw_answers": answers,
        "model": result.get("model"),
        "usage": result.get("usage", {}),
        "latency_ms": round((time.perf_counter() - started) * 1000),
        "request": body,
    }


def selected_action(decision, page):
    """The action a decision executes: its screen action, or the observed page action it names."""
    return decision.get("action") or next(a for a in page["actions"] if a["id"] == decision["choice"])


def verify_screen_text(screenshot, action, text):
    """Probabilistic visual readback of text typed where DOM cannot read it. Never equal to DOM verification."""
    if not visual_enabled():
        return False
    key = os.environ.get("TYPESAFE_API_KEY")
    if not key:
        raise ValueError("Visual readback needs TYPESAFE_API_KEY.")
    body = {
        "model": os.environ.get("TYPESAFE_MODEL", "jev-latest"),
        "state": {"screenshot": "readback-screen", "expected": text, "field_box": action["rect"]},
        "assets": {"readback-screen": {"type": "image", "format": "jpg", "data_base64": screenshot}},
        "questions": {"matches": {"type": "noul", "instructions":
            "Does the text field at field_box visibly contain the COMPLETE exact expected string, not placeholder "
            "text or text elsewhere? Answer no if it is clipped, masked, or unreadable."}},
    }
    result = post_json(TYPESAFE_URL, key, body, headers=IMAGE_HEADERS)
    answer = (result.get("answers") or {}).get("matches") if isinstance(result, dict) else None
    probability = answer.get("noul") if isinstance(answer, dict) else None
    return valid_probability(probability) and probability >= VISUAL_MIN_READBACK


def field_context(goal, action, page, history):
    return {
        "goal": goal,
        # `format` is present only for date/time controls, which accept nothing but that ISO shape.
        "field": {k: action[k] for k in ("label", "role", "value", "format") if k in action},
        "page": {"title": page["title"], "text": page["text"][:6000]},
        "recent_actions": [{k: h.get(k) for k in ("action", "text")} for h in history[-6:]],
        # A screen field is known only by where it is on the attached screenshot.
        **({"selected_field_box": action["rect"]} if action["kind"] == "visual_type" else {}),
    }


# One markdown code fence around the whole reply, e.g. ```json\n{...}\n```.
FENCE = re.compile(r"\A\s*```[A-Za-z0-9_-]*[ \t]*\n?(.*?)\n?[ \t]*```\s*\Z", re.DOTALL)


def unfence(content):
    """The helper's JSON without a surrounding code fence; anything else is returned unchanged."""
    match = FENCE.match(content) if isinstance(content, str) else None
    return match.group(1) if match else content


def field_text(context, image=None):
    """The value to type. `image` (base64 JPEG) is the screenshot a screen field was located on."""
    if image is not None and not visual_enabled():
        raise ValueError("Visual fallback is disabled; no screenshot sent.")
    key = os.environ.get("TEXT_MODEL_API_KEY")
    if not key:
        raise ValueError("TYPE_TEXT needs TEXT_MODEL_API_KEY; no text is hardcoded or guessed by the executor.")
    base = os.environ.get("TEXT_MODEL_BASE_URL", DEFAULT_TEXT_BASE_URL).rstrip("/")
    model = os.environ.get("TEXT_MODEL", DEFAULT_TEXT_MODEL)
    if "api.deepseek.com/" in base:
        reasoning = {"thinking": {"type": "disabled"}}
    elif "generativelanguage.googleapis.com/" in base:
        lowest = "minimal" if model.startswith("gemini-3") else "none"
        reasoning = {"reasoning_effort": lowest if os.environ.get("TEXT_MODEL_REASONING") == "none" else "low"}
    else:
        reasoning = {"reasoning": {"effort": "low"}}
        if os.environ.get("TEXT_MODEL_REASONING") == "none":
            reasoning = {"reasoning": {"enabled": False}}
    started = time.perf_counter()
    result = post_json(
        base + "/chat/completions",
        key,
        {
            "model": model,
            "max_tokens": 1024,
            "response_format": {"type": "json_object"},
            **reasoning,
            "messages": [
                {"role": "system", "content": TEXT_VALUE},
                {
                    "role": "user",
                    "content": json.dumps(context) if image is None else [
                        {"type": "text", "text": json.dumps(context)},
                        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + image}},
                    ],
                },
            ],
        },
    )
    try:
        output = json.loads(unfence(result["choices"][0]["message"]["content"]))
        value = output["text"]
        if output == {"text": None}:
            # The instructions ask for null when the goal lacks the value. That is a clear stop, not a bad answer.
            label = context.get("field", {}).get("label")
            raise MissingValue(f"The goal has no value for field {label!r}; nothing typed.")
        if set(output) != {"text"} or not isinstance(value, str) or not value.strip() or len(value) > 2000:
            raise ValueError()
    except MissingValue:
        raise
    except (ValueError, KeyError, IndexError, TypeError):
        raise ValueError("Text helper returned no valid field value; nothing typed.") from None
    return value, {
        "model": model,
        "latency_ms": round((time.perf_counter() - started) * 1000),
        "usage": result.get("usage", {}),
    }
