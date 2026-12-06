"""Semantic element diffs for inspection; never used as a substitute for current model state."""

from .model import action_space


def changes(before, after):
    return {
        "added": [i for i in after if i not in before],
        "changed": [i for i in after if i in before and after[i] != before[i]],
        "removed": [i for i in before if i not in after],
    }


def document_id(page):
    return (page.get("page_key") or [None])[0]


def element_diff(previous, current):
    """Reset on document navigation; preserve sparse identities for state changes in one document."""
    old_document = document_id(previous) if previous else None
    reset = old_document is None or old_document != document_id(current)
    before = {e["index"]: e for e in action_space(previous["actions"])[0]} if not reset else {}
    after = {e["index"]: e for e in action_space(current["actions"])[0]}
    return {"reset": reset, **changes(before, after)}


def manual_observation(page):
    elements, _, controls = action_space(page["actions"])
    return {
        "text": page["text"],
        "elements": {e["index"]: e for e in elements},
        "controls": {key: value["label"] for key, value in controls.items()},
        "title": page["title"],
        "scroll": page.get("scroll"),
        "omitted_actions": page.get("omitted_actions", 0),
        "omitted_frames": page.get("omitted_frames", 0),
        "text_truncated": page.get("text_truncated", False),
    }


def manual_diff(before, after):
    old, new = before["elements"], after["elements"]
    delta = changes(old, new)
    for kind in ("added", "changed"):
        delta[kind] = [new[index] for index in delta[kind]]
    for key in ("controls", "title", "scroll", "omitted_actions", "omitted_frames", "text_truncated"):
        if before[key] != after[key]:
            delta[key] = after[key]
    if before["text"] != after["text"]:
        old, new = before["text"].split("\n"), after["text"].split("\n")
        start, end = 0, 0
        common = min(len(old), len(new))
        while start < common and old[start] == new[start]:
            start += 1
        while end < common - start and old[-1-end] == new[-1-end]:
            end += 1
        delta["text_patch"] = {"start_line": start, "delete": len(old) - start - end,
                               "lines": new[start:len(new)-end]}
    return delta
