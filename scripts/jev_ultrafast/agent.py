"""The complete agent loop. Typed choices, observable state, bounded execution."""

import base64
import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .browser import Browser, StalePage
from .context import request_bytes
from .model import (
    MissingValue,
    action_space,
    can_see,
    choose,
    field_context,
    field_text,
    screen_needed,
    selected_action,
    verify_screen_text,
    warm_connections,
)
from .observation import element_diff
from .questions import MAX_STEPS
from .tabs import TabManager, UnsupportedTabs

# JEV_TEXT_PREFETCH=1 generates text for one likely field while TypeSafe chooses (see _prefetch_text).
PREFETCH = ThreadPoolExecutor(max_workers=2, thread_name_prefix="jev-text")
# An observation this recent needs no freshness read before choosing; act() still checks before input.
RECENT_OBSERVATION_S = 0.05
# A DONE below this operation confidence is accepted only when chosen twice in a row.
DONE_MIN_CONFIDENCE = 0.7


def initial_state(browser, goal, page, *, record=False):
    return dict(
        browser=browser,
        goal=goal,
        page=page,
        decision=None,
        history=[],
        status="ready",
        plan=[goal],
        plan_index=0,
        decisions=[],
        text_calls=[],
        text_prefetches=0,
        visual_readbacks=0,
        elapsed_ms=0,
        started_at=None,
        record=record,
        reason=None,
        element_diff=element_diff(None, page),
    )


def summarize(agent):
    """The compact result a skill returns: outcome, page, and cost of the run."""
    s = agent.snapshot()
    return {
        "status": s["status"],
        "reason": s["reason"],
        "url": s["page"]["url"],
        "title": s["page"]["title"],
        "steps": len(s["history"]),
        "done_by": s.get("done_by"),
        "model_calls": len(s["decisions"]),
        "decision_request_bytes": sum(request_bytes(d["request"]) for d in s["decisions"] if "request" in d),
        "text_calls": len(s["text_calls"]),
        "text_prefetches": s.get("text_prefetches", 0),
        "elapsed_ms": s["elapsed_ms"],
        "history": [h["action"] for h in s["history"]],
        # A DONE choice is not proof: name every field whose text could not be read back.
        "unverified_text": [h["action"] for h in s["history"] if h.get("typed") == "unverified"],
        # Screen text checked only by a probabilistic image readback, never by the DOM.
        "visual_verified_text": [h["action"] for h in s["history"] if h.get("typed") == "visual_verified"],
        "visual_readbacks": s.get("visual_readbacks", 0),
    }


STALLED = "No progress after three actions; inspect the page before continuing."


def stalled(history):
    """The last three actions show no proven progress.

    Only an explicit page_changed=True counts. An unobserved outcome (None, after a failed post-action
    observation) must not reset the check, or a stuck run spends its whole model-call budget.
    """
    recent = history[-3:]
    return len(recent) == 3 and all(h.get("page_changed") is not True and h["kind"] != "wait" for h in recent)


def likely_text_node(decision, page):
    """The node the type_text_target head would fill. It only picks what to prefetch; it never executes."""
    answer = (decision.get("raw_answers") or {}).get("type_text_target")
    targets = action_space(page["actions"])[1].get("TYPE_TEXT", {})
    choice = answer.get("choice") if isinstance(answer, dict) else None
    action = targets.get(choice) if isinstance(choice, str) else None
    return (action.get("frame_id"), action["node"]) if action else None


def text_key(action, page, context, image=None):
    """Identity of one helper result: the element, its document, and the entire helper input.

    The context alone names a field by label, so a same-labelled different field or a new document would match.
    A screen field's helper also sees the screenshot, which is part of its input.
    """
    page_key = page.get("page_key")
    document = page_key[0] if page_key else None
    pixels = hashlib.sha256(image.encode()).hexdigest() if image else None
    return action.get("frame_id"), action["node"], document, json.dumps(context, sort_keys=True), pixels


def screen_document(page):
    # Focus may change during typing; the document, scroll, viewport and child documents
    # must still be the ones in which a viewport-relative field was observed.
    return (page["url"], page["page_key"][:6], page["w"], page["h"],
            {fid: (f["url"], f["marker"][0]) for fid, f in page.get("frames", {}).items()})


def screen_route(page):
    """The DOM evidence for escalating a decision; do not retain image bytes as permission."""
    if not can_see(page) or not page.get("page_key"):
        return None
    tab = next((t["index"] for t in page.get("tabs", ()) if t["active"]), None)
    return tab, screen_document(page), page["fingerprint"], page["visual_regions"]


def decision_page(browser, page, capture_page, blocked_route=None):
    """Recheck eligibility on the actual observation that carries the pixels."""
    automatic = screen_needed(page)
    if not automatic and blocked_route is None:
        return page, False
    route = screen_route(page)
    if route is None or (not automatic and route != blocked_route):
        return page, False
    current = capture_page()
    visual = bool(current.get("screenshot")) and route == screen_route(current)
    if visual and not browser.fresh(current):
        # The DOM and JPEG are separate browser reads. Do not send pixels across a navigation during capture.
        raise StalePage("Page changed while capturing the screen. Choose again.")
    return current, visual


def visual_input_image(browser, page, action):
    """Never send a pending screen to the text helper after its pixels or permission changed."""
    if not can_see(page) or not browser.fresh(page, action):
        raise StalePage("Screen field changed or visual fallback is disabled. Choose again.")
    return page["screenshot"]


def read_screen_text(browser, before, after, action, text):
    """None means no request: the image cannot establish what happened in the original field."""
    if not can_see(after) or not after.get("screenshot") or not after.get("page_key"):
        return None
    region = next((r for r in before["visual_regions"] if r["node"] == action["node"]), None)
    if region is None or region not in after["visual_regions"] or screen_document(before) != screen_document(after):
        return None
    if region["kind"] in {"frame", "iframe"} and (before.get("omitted_frames") or after.get("omitted_frames")):
        return None
    try:
        if not browser.fresh(after, action):
            return None
    except Exception:
        return None
    try:
        return verify_screen_text(after["screenshot"], action, text)
    except Exception:
        return False


UNCERTAIN_SCREEN_TEXT = "Screen text readback uncertain; inspect the field before submitting."


class Agent:
    max_steps = MAX_STEPS
    done_when = None
    done_min_confidence = DONE_MIN_CONFIDENCE
    terminal_vote = None
    # A DOM-only BLOCKED authorizes escalation only while this exact tab/document/route survives.
    _blocked_screen = None

    def __init__(self, url, goals, *, record_dir=None, screenshots=False, max_steps=MAX_STEPS,
                 done_when=None, allowed_files=()):
        """`done_when(page)` lets code own completion: when it returns true the run ends as done, with no model
        call. Use it for an outcome the caller can check itself; the model's DONE is never evidence."""
        task = goals.strip() if isinstance(goals, str) else "\n".join(goals).strip()
        if not task:
            raise ValueError("Supply a task")
        self.pending_text = None
        self.max_steps = max_steps
        self.done_when = done_when
        self._warm_connections()  # overlaps TLS setup with page load
        self.browser = Browser(url, allowed_files=allowed_files)
        self.browser.observation_goal = task
        self.tabs = None
        self.record_dir = Path(record_dir) if record_dir else None
        self.screenshots = screenshots or bool(record_dir)
        try:
            self.tabs = TabManager(self.browser)
            page = self._with_tabs(self.browser.observe(screenshot=self.screenshots))
        except BaseException:  # including Ctrl-C: never leave the owned tab open
            self.close()
            raise
        self.state = initial_state(self.browser, task, page, record=bool(self.record_dir))
        if self.record_dir:
            self.record_dir.mkdir(parents=True, exist_ok=True)
            (self.record_dir / "000000.jpg").write_bytes(base64.b64decode(page["screenshot"]))

    @classmethod
    def attach(cls, browser, goal, *, screenshots=False, max_steps=MAX_STEPS, done_when=None,
               allowed_files=()):
        """Drive an already-attached tab. The caller owns the browser session and detaches it."""
        task = goal.strip()
        if not task:
            raise ValueError("Supply a task")
        agent = cls.__new__(cls)
        agent._warm_connections()
        agent.pending_text = None
        agent.max_steps = max_steps
        agent.done_when = done_when
        agent.browser = browser
        browser.observation_goal = task
        from .uploads import AuthorizedUploads
        browser.uploads = AuthorizedUploads(allowed_files)
        agent.tabs = None
        if getattr(browser, "scope_selector", None) is None:
            try:
                agent.tabs = TabManager(browser)
            except (UnsupportedTabs, TypeError):
                pass
        agent.record_dir = None
        agent.screenshots = screenshots
        agent.state = initial_state(browser, task, agent._with_tabs(browser.observe(screenshot=screenshots)))
        return agent

    def _warm_connections(self):
        warm_connections()

    def _choose(self, page, goal, history, *, visual):
        return choose(page, goal, history, visual=visual)

    def _with_tabs(self, page):
        return self.tabs.observe_page(page) if self.tabs else page

    def _observe(self, *, screenshot=False):
        previous = self.state["page"]
        current = self._with_tabs(self.state["browser"].observe(screenshot=self.screenshots or screenshot))
        if self._blocked_screen is not None and self._blocked_screen != screen_route(current):
            self._blocked_screen = None
        self.state["element_diff"] = element_diff(previous, current)
        self.state["page"] = current
        self.observed_at = time.perf_counter()
        return self.state["page"]

    def _prefetch_text(self, page):
        """Opt-in (JEV_TEXT_PREFETCH=1): start the text helper while TypeSafe chooses, for one field.

        Prefer the previous prediction. On the first step only, consider a single unambiguous empty field.
        The helper gets the exact input _act would send, and only an identical input can consume the result, so
        a prefetched value is the value TYPE_TEXT would have generated. An unused result is dropped at the next
        decision. This costs at most one extra helper call per decision, so it stays off by default: a helper on
        a small rate limit (free tiers allow a few requests per minute) would spend its quota on guesses.
        """
        self.prefetched = {}
        state = self.state
        if not (os.environ.get("TEXT_MODEL_API_KEY") and os.environ.get("JEV_TEXT_PREFETCH") == "1"):
            return
        fields = (a for a in page["actions"] if a["kind"] == "fill" and not a.get("value"))
        if state["decisions"]:
            node = state["decisions"][-1].get("text_node")
            action = next((a for a in fields if (a.get("frame_id"), a["node"]) == node), None)
        else:
            action = next(fields, None)
            if next(fields, None) is not None or page.get("omitted_actions") or page.get("omitted_frames"):
                return
        if action is None:
            return
        context = field_context(state["goal"], action, page, state["history"])
        key = text_key(action, page, context)
        if self.pending_text and self.pending_text[0] == key:
            return
        self.prefetched[key] = PREFETCH.submit(field_text, context)
        state["text_prefetches"] = state.get("text_prefetches", 0) + 1

    def snapshot(self):
        return {
            **{k: v for k, v in self.state.items() if k != "browser"},
            "elements": action_space(self.state["page"]["actions"])[0],
        }

    def command(self, name, body=None):
        if name == "tick":
            self._tick()
        elif name == "predict":
            self._predict()
        elif name == "act":
            self._act(body or {})
        else:
            raise ValueError("Unknown command")
        return self.snapshot()

    def _tick(self):
        state = self.state
        try:
            self._predict()
            if state["status"] == "done":
                return  # done_when accepted the page; nothing to execute
            self._act({"fingerprint": state["page"]["fingerprint"]})
        except StalePage:
            state["decision"] = None
            if state["status"] in {"done", "blocked"}:
                return  # A stopped run stays stopped; never recover it into a new decision.
            # Decide before recovering: a failed recovery observation must not revive a stalled run.
            if stalled(state["history"]):
                state["status"], state["reason"] = "blocked", STALLED
                return
            state["status"] = "ready"
            self._observe()
            state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)

    def _predict(self):
        state = self.state
        if state["status"] in {"done", "blocked"}:
            raise ValueError("This run has stopped. Start a fresh demo.")
        if not state["browser"]:
            raise ValueError("Start a demo first")
        if state["started_at"] is None:
            state["started_at"] = time.perf_counter()
        recent = time.perf_counter() - getattr(self, "observed_at", float("-inf")) < RECENT_OBSERVATION_S
        if not recent and not state["browser"].fresh(state["page"]):
            self._observe()
        previous = state["page"]
        state["page"] = state["browser"].settle(previous, screenshot=self.screenshots)
        if state["page"] is not previous:
            state["page"] = self._with_tabs(state["page"])
            state["element_diff"] = element_diff(previous, state["page"])
        state["decision"] = None
        if self.done_when and self.done_when(state["page"]):
            state["status"], state["done_by"] = "done", "code"
            state["plan_index"] = 1
            state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
            return
        if len(state["decisions"]) >= self.max_steps * 2:
            raise ValueError("Reached the demo's model-call budget")
        page, visual = decision_page(state["browser"], state["page"], lambda: self._observe(screenshot=True),
                                     self._blocked_screen)
        if not visual:
            self._blocked_screen = None
            if not self.screenshots:
                page.pop("screenshot", None)
        self._prefetch_text(page)
        state["decision"] = self._choose(page, state["goal"], state["history"], visual=visual)
        state["decisions"].append(
            {
                **state["decision"],
                "text_node": likely_text_node(state["decision"], page)
                if os.environ.get("JEV_TEXT_PREFETCH") == "1" else None,
                "fingerprint": state["page"]["fingerprint"],
                "elapsed_ms": round((time.perf_counter() - state["started_at"]) * 1000),
            }
        )
        state["status"] = "predicted"

    def _act(self, body):
        state = self.state
        decision, page = state["decision"], state["page"]
        if not decision or body.get("fingerprint") != page["fingerprint"]:
            raise ValueError("Observe and choose before acting")
        # Consume once, before any mutation or model call. A retry cannot double-click.
        state["decision"] = None
        selected = decision["choice"]
        if selected in {"DONE", "BLOCKED"}:
            if not state["browser"].fresh(page):
                state["status"] = "ready"
                raise StalePage("Page changed since the decision. Choose again.")
            if selected == "BLOCKED" and not decision.get("visual") and (route := screen_route(page)) is not None:
                self._blocked_screen = route
                self.terminal_vote = None
                state["status"] = "ready"
                return
            vote, self.terminal_vote = self.terminal_vote, selected
            if selected == "DONE" and decision["confidence"] < self.done_min_confidence and vote != "DONE":
                state["status"] = "ready"  # A doubtful DONE must be chosen again before it ends the run.
                return
            if selected == "BLOCKED" and vote != "BLOCKED":
                # A first BLOCKED is often a half-loaded page or a menu still opening: let the page change
                # (WAIT's settle: up to 1.5 s, 0.5 s if nothing moves), then decide again.
                state["browser"].expect_change()
                self._observe()
                state["status"] = "ready"
                return
            if selected == "DONE" and self.done_when is not None:
                state["status"] = "blocked"
                state["reason"] = "Model reported DONE, but done_when did not verify the outcome."
                state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
                return
            state["status"] = "done" if selected == "DONE" else "blocked"
            state["done_by"] = "model"
            state["plan_index"] = int(selected == "DONE")
            if selected == "BLOCKED" and decision.get("reason"):
                state["reason"] = decision["reason"]
            state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
            return
        action = selected_action(decision, page)
        if len(state["history"]) >= self.max_steps:
            state["status"] = "blocked"
            raise ValueError(f"Stopped at the {self.max_steps}-action demo budget")
        text, helper = None, None
        if action["kind"] in {"fill", "visual_type"}:
            if action["kind"] == "visual_type":
                image = visual_input_image(state["browser"], page, action)
            elif not state["browser"].fresh(page):
                raise StalePage("Page changed before text generation. Choose again.")
            else:
                image = None
            context = field_context(state["goal"], action, page, state["history"])
            key = text_key(action, page, context, image)
            prefetched = getattr(self, "prefetched", {}).pop(key, None)
            if self.pending_text and self.pending_text[0] == key:
                _, text, helper = self.pending_text
            else:
                try:
                    if prefetched:
                        text, helper = prefetched.result()
                        helper = {**helper, "prefetched": True}
                    else:
                        text, helper = field_text(context) if image is None else field_text(context, image)
                except MissingValue as missing:
                    # The goal lacks this value. Stop cleanly and say which field needs it.
                    state["status"] = "blocked"
                    state["reason"] = str(missing)
                    state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
                    return
                self.pending_text = (key, text, helper)
                state["text_calls"].append({**helper, "field": action["label"], "value": text})

        def record(**extra):
            state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
            state["history"].append(
                {
                    "step": len(state["history"]) + 1,
                    "action": action["label"],
                    "kind": action["kind"],
                    "choice": selected,
                    "probability": decision["probabilities"][selected],
                    "confidence": decision["confidence"],
                    "latency_ms": decision["latency_ms"],
                    "text": text,
                    "text_helper": helper["model"] if helper else None,
                    "text_latency_ms": helper["latency_ms"] if helper else 0,
                    "operation": decision["operation"],
                    "target": decision["target"],
                    "page_changed": None,
                    "url": page["url"],
                    "usage": decision["usage"],
                    "executed_ms": round((time.perf_counter() - state["started_at"]) * 1000),
                    "elapsed_ms": state["elapsed_ms"],
                    **extra,
                }
            )

        if action["kind"] == "switch_tab":
            try:
                state["browser"] = self.tabs.switch(action["index"])
                state["browser"].uploads = self.tabs.root.uploads
                state["browser"].observation_goal = state["goal"]
            except StalePage:
                raise
            except Exception:
                state["status"] = "blocked"
                state["reason"] = "Tab switch outcome unknown; inspect tabs before continuing."
                raise
            self._blocked_screen = None
            self.terminal_vote = None
            record()
            self._observe()
            state["history"][-1].update(page_changed=True, url=state["page"]["url"])
            state["status"] = "ready"
            return
        if action["kind"] in {"visual_type", "visual_click"} and not can_see(page):
            raise StalePage("Visual fallback is disabled. Choose again.")
        # Browser.act checks freshness immediately before input, including after text generation.
        try:
            result = state["browser"].act(action, page, text=text)
        except StalePage:
            raise  # Rejected before any input; a fresh decision is safe.
        except Exception:
            # The input may already have reached the page. Log it and stop: never choose again blindly.
            self.pending_text = None
            record(outcome="unknown")
            state["status"] = "blocked"
            state["reason"] = f"{action['label']}: outcome unknown after a browser error; inspect the page first."
            raise
        self.pending_text = None
        self.terminal_vote = None
        # Record execution before observing. A stale post-action observation must not erase the action.
        typed = (result or {}).get("typed")
        record(typed=typed)
        if typed == "missed":
            state["status"] = "blocked"
            state["reason"] = "Screen target did not focus an editable field; no text entered."
            return
        needs_readback = action["kind"] == "visual_type" and typed == "unverified"
        # Observing a pixel-only action's effect does not authorize another decision image.
        track_pixels = can_see(page) and (decision.get("visual") or action["kind"] in {"visual_type", "visual_click"})
        try:
            self._observe(screenshot=bool(track_pixels))
        except Exception:
            # The action stays logged with page_changed=None, which still counts toward the no-progress stop.
            state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
            if needs_readback:
                state["status"], state["reason"] = "blocked", UNCERTAIN_SCREEN_TEXT
                return
            if stalled(state["history"]):
                state["status"], state["reason"] = "blocked", STALLED
            raise
        state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
        state["history"][-1].update(
            page_changed=(state["page"]["fingerprint"] != page["fingerprint"]
                          or bool(track_pixels and state["page"].get("screenshot") != page.get("screenshot"))),
            url=state["page"]["url"],
            elapsed_ms=state["elapsed_ms"],
        )
        shown = read_screen_text(state["browser"], page, state["page"], action, text) if needs_readback else None
        if not self.screenshots:
            state["page"].pop("screenshot", None)
        if needs_readback:
            if shown is not None:
                state["visual_readbacks"] = state.get("visual_readbacks", 0) + 1
            if not shown:
                state["status"] = "blocked"
                state["reason"] = UNCERTAIN_SCREEN_TEXT
                return
            state["history"][-1]["typed"] = "visual_verified"
        if state["record"]:
            (self.record_dir / f"{state['elapsed_ms']:06d}.jpg").write_bytes(
                base64.b64decode(state["page"]["screenshot"])
            )
        if stalled(state["history"]):
            state["status"], state["reason"] = "blocked", STALLED
        else:
            state["status"] = "ready"

    def run(self):
        while self.state["status"] not in {"done", "blocked"}:
            yield self.command("tick")

    def close(self):
        if self.tabs:
            self.tabs.close()
        else:
            self.browser.close()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
