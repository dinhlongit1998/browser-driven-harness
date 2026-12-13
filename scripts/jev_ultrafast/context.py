"""Compact, bounded decision requests. Budgets measure UTF-8 JSON bodies, excluding image assets."""

import json
import os
import re
import uuid
from collections import Counter

from .questions import NEXT_ACTION, TARGET, TARGET_VISUAL

DEFAULT_MAX_BYTES = 64 * 1024
LABELS = {
    "CLICK": "Click an observed element.",
    "TYPE_TEXT": "Enter or replace text in an editable field; a text LLM supplies the value from the goal.",
    "SELECT": "Select an observed dropdown option.",
    "SCROLL_DOWN": "Scroll an observed page or scroll area down to reveal more controls.",
    "SCROLL_UP": "Scroll an observed page or scroll area up.",
    "SWITCH_TAB": "Switch to an observed related popup/tab; unrelated user tabs are not offered.",
    "DRAG": "Drag an observed draggable element to an observed drop zone.",
    "UPLOAD": "Upload only a file explicitly authorized by the caller to an observed file input.",
    "CANVAS_CLICK": "Click a named canvas grid region only when the goal identifies that position. "
                    "Regions are not recognized visual objects; otherwise choose BLOCKED.",
}

# Screen operations, offered only with a screenshot; their target is a Box inside an observed visual region.
VISUAL_LABELS = {
    "VISUAL_CLICK": "Click a control visible in `screenshot` inside one of state.visual_regions (a canvas, "
                    "embedded frame, or plugin) that state.elements does not offer.",
    "VISUAL_TYPE": "Enter text into a field visible in `screenshot` inside one of state.visual_regions that "
                   "state.elements does not offer; a text LLM supplies the value from the goal.",
}
VISUAL_TARGETS = {
    "VISUAL_CLICK": "the single control in `screenshot` to click next to advance the goal",
    "VISUAL_TYPE": "the single text field in `screenshot` to type into next to advance the goal",
}


def request_bytes(body):
    """Matches httpx's JSON serialization, without image assets; this is not a token estimate.
    TypeSafe bounds image size itself, and the budget bounds the text the model reads."""
    text = {k: v for k, v in body.items() if k != "assets"}
    return len(json.dumps(text, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def add_screenshot(body, screenshot, goal, regions):
    """Attach the viewport screenshot plus an availability and a Box head for each screen operation."""
    ref = "screenshot-" + uuid.uuid4().hex
    body["assets"] = {ref: {"type": "image", "format": "jpg", "data_base64": screenshot}}
    body["state"]["screenshot"] = ref
    # Viewport CSS pixels of the elements the DOM cannot describe; a screen target must fall inside one.
    body["state"]["visual_regions"] = [{k: r[k] for k in ("kind", "label", "rect")} for r in regions]
    for operation, find in VISUAL_TARGETS.items():
        body["questions"][operation.lower() + "_available"] = {
            "type": "noul",
            "instructions": {"goal": goal, "target": find, "question": "Is this next target actually visible and "
                             "unambiguous in screenshot, inside one of state.visual_regions? For a text field, it "
                             "must NOT be a password or login field."},
        }
        body["questions"][operation.lower() + "_target"] = {
            "type": "box",
            "instructions": {"goal": goal, "find": find, "rules": TARGET_VISUAL},
        }


_WORDS = re.compile(r"[^\W_]+")


def _prioritize(groups, goal, labels):
    """Stable retrieval, not action selection. Match whole words, favoring rare goal terms;
    exact label phrases break ties. Site names, operations and model indices are not keywords."""
    words = _WORDS.findall(goal.casefold())
    terms, phrase = set(words), " " + " ".join(words) + " "
    frequency = Counter()
    records = []
    for group in groups:
        matches, exact = set(), 0
        for label in labels(group):
            tokens = _WORDS.findall(label.casefold())
            matches.update(terms.intersection(tokens))
            if tokens and " " + " ".join(tokens) + " " in phrase:
                exact = max(exact, len(tokens))
        frequency.update(matches)
        records.append((group, matches, exact))
    records.sort(key=lambda r: (sum(1 / frequency[t] for t in sorted(r[1])), r[2]), reverse=True)
    return [r[0] for r in records]


def restore_guard_texts(page):
    """Expand snapshot.js's final guard slot to the same text used by live target checks."""
    texts = page.pop("guardTexts", None)
    if texts:
        for guard in page["guards"].values():
            if guard is not None:
                guard[-1] = texts[guard[-1]]


def limit_snapshot(page, goal):
    """Restore guards and up to 250 actions in whole-node groups from this document's atomic read."""
    restore_guard_texts(page)
    rows = page.pop("dense_rows", None)
    if rows is None:
        return
    semantics = page["marker"][8]  # snapshot.js: semantic rows; covered actions have no selectable row.
    groups = {}
    for row in rows:
        groups.setdefault(semantics[row[0]]["node"], []).append(row)
    ranked = groups.values()
    if goal and len(rows) > 250:
        ranked = _prioritize(ranked, goal, lambda g: (semantics[i]["label"] for i, _, _ in g))
    kept = []
    for group in ranked:
        if len(group) <= 250 - len(kept):
            for i, action_id, rect in group:
                action = {**semantics[i], "id": action_id}
                if rect is not None:
                    action["rect"] = rect
                kept.append(action)
            if len(kept) == 250:
                break
    page["omitted_actions"] += len(rows) - len(kept)
    page["actions"][:0] = kept  # Followed by scroll and wait, as on smaller pages.


def build_request(page, goal, history, elements, targets, controls, *, max_bytes=None, screenshot=None):
    """Return a bounded body and the exact target groups it offers, without changing the observation.
    A `screenshot` (base64 JPEG of the viewport) adds the screen operations and their Box heads."""
    if max_bytes is None:
        try:
            max_bytes = int(os.environ.get("TYPESAFE_MAX_REQUEST_BYTES", DEFAULT_MAX_BYTES))
        except ValueError:
            raise ValueError("TYPESAFE_MAX_REQUEST_BYTES must be a positive byte budget; no action executed.") from None
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("Request byte budget must be a positive integer; no action executed.")
    text = page["text"]
    recent = [
        {k: h.get(k) for k in ("action", "kind", "text", "page_changed")} | (
            {"typed": h["typed"]} if h.get("typed") else {}
        ) for h in history
    ]

    target_count = sum(map(len, targets.values()))
    observed_count = target_count + page.get("omitted_actions", 0)

    def assemble(kept, kept_text, kept_recent):
        indices = {e["index"] for e in kept}
        offered = {op: {i: a for i, a in group.items() if i.split(":")[0] in indices}
                   for op, group in targets.items()}
        offered = {op: group for op, group in offered.items() if group}
        context = {
            "max_request_bytes": max_bytes,
            "omitted_elements": len(elements) - len(kept),
            "omitted_text_chars": len(text) - len(kept_text),
            "omitted_history": len(history) - len(kept_recent),
            "snapshot_omitted_actions": page.get("omitted_actions", 0),
            "snapshot_text_truncated": bool(page.get("text_truncated", False)),
            "snapshot_omitted_frames": page.get("omitted_frames", 0),
        }
        # Dropping old history also removes evidence the model might otherwise use for completion.
        context["incomplete"] = any(context[k] for k in context if k != "max_request_bytes")
        offered_count = sum(map(len, offered.values()))
        context.update(observed_count=observed_count, offered_count=offered_count,
                       omitted_count=observed_count - offered_count)
        operations = {op: LABELS[op] for op in offered}
        if screenshot is not None:
            operations.update(VISUAL_LABELS)
        operations.update({key: value["label"] for key, value in controls.items()})
        operations["BLOCKED"] = "No supported operation can progress."
        if not context["incomplete"]:
            operations["DONE"] = "Every requirement is visibly satisfied."
        questions = {"operation": {"type": "choice", "criteria": operations,
                                   "instructions": {"goal": goal, "rules": NEXT_ACTION}}}
        for op, group in offered.items():
            questions[op.lower() + "_target"] = {
                "type": "choice",
                "criteria": {i: f"[{i}] in state.elements" for i in group},
                "instructions": {"goal": goal, "operation": op, "rules": [NEXT_ACTION, TARGET]},
            }
        body = {
            "model": os.environ.get("TYPESAFE_MODEL", "jev-latest"),
            "state": {"page": {"url": page["url"], "title": page["title"], "text": kept_text},
                      "elements": kept, "recent_actions": kept_recent, "context": context},
            "questions": questions,
        }
        if "scope_selector" in page:
            body["state"]["page"]["scope_selector"] = page["scope_selector"]
        if screenshot is not None:
            add_screenshot(body, screenshot, goal, page.get("visual_regions") or [])
        return body, offered

    kept, kept_text, kept_recent = elements, text, recent
    body, offered = assemble(kept, kept_text, kept_recent)
    if request_bytes(body) <= max_bytes:
        return body, offered

    # Prefer the longest text prefix that fits; if even empty text cannot fit, drop it entirely.
    kept_text = ""
    empty_body, _ = assemble(kept, "", kept_recent)
    if request_bytes(empty_body) <= max_bytes:
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            candidate, _ = assemble(kept, text[:mid], kept_recent)
            if request_bytes(candidate) <= max_bytes:
                low = mid
            else:
                high = mid - 1
        return assemble(kept, text[:low], kept_recent)

    # Preserve the newest history before dropping element groups.
    while kept_recent:
        kept_recent = kept_recent[1:]
        body, offered = assemble(kept, kept_text, kept_recent)
        if request_bytes(body) <= max_bytes:
            return body, offered
    body, offered = assemble([], "", [])
    if request_bytes(body) > max_bytes:
        raise ValueError(f"Goal and fixed request exceed the {max_bytes}-byte budget; no action executed.")
    # Whole target groups only. Prefer observed labels/options that distinguish the goal;
    # never derive an executable choice from the goal itself.
    def labels(element):
        yield element["label"]
        for option in element.get("options", ()):
            yield option["label"]

    ranked = _prioritize(elements, goal, labels)
    # A native dropdown can exceed the entire budget on its own. It must not hide
    # every smaller group behind it when it happens to have the strongest label match.
    start = 0
    while start < len(ranked) and request_bytes(assemble([ranked[start]], "", [])[0]) > max_bytes:
        start += 1
    low, high = 0, len(ranked) - start
    while low < high:
        mid = (low + high + 1) // 2
        candidate, _ = assemble(ranked[start:start + mid], "", [])
        if request_bytes(candidate) <= max_bytes:
            low = mid
        else:
            high = mid - 1
    return assemble(ranked[start:start + low], "", [])
