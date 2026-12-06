"""The skill's operations, independent of the browser backend.

A backend supplies `open_browser(url, *, tab_id=None, **target)` returning a `Browser`, and `release(browser)` to
close a tab it opened or detach from one it borrowed. `jev_helpers.py` (Browser Harness) and `jev_drission.py`
(DrissionPage) each build one `Skill`.

A pending decision is pinned to the tab it observed: its target ID and URL. `act()` reattaches to that tab, never to
whichever tab is current by then, and refuses it before any input if it shows another URL.
"""

from copy import deepcopy

from . import agent as loop
from .browser import StalePage
from .model import (
    MissingValue,
    can_see,
    choose,
    field_context,
    field_text,
    selected_action,
)
from .observation import document_id, manual_diff, manual_observation
from .tabs import TabManager, UnsupportedTabs
from .uploads import AuthorizedUploads


class Skill:
    def __init__(self, open_browser, release):
        self.open_browser = open_browser
        self.release = release
        self.pending = None
        self.tab_state = None
        self.snapshot_baseline = None

    def cancel(self):
        """Discard a pending decision without input. choose() already released its browser session."""
        self.pending = None

    def _attach(self, tab_id=None, expected_url=None, **target):
        """Borrow tab_id (or the backend's current tab); refuse it, before any input, if it shows another URL."""
        root = self.open_browser(None, tab_id=tab_id, **target)
        if expected_url is None:
            return root
        try:
            url = root.evaluate("location.href")
        except BaseException:
            self.release(root)
            raise
        if url != expected_url:
            self.release(root)
            raise StalePage(f"Tab shows {url!r}, not the expected {expected_url!r}. Nothing executed.")
        return root

    def snapshot(self, *, diff=False, tab_id=None, expected_url=None, scope_selector=None, **target):
        """Read one tab without model calls or input. Compare only against the previous manual observation."""
        previous, self.snapshot_baseline = self.snapshot_baseline, None
        browser = self._attach(tab_id, expected_url, **target)
        try:
            browser.scope_selector = scope_selector
            page = browser.observe(screenshot=False)
            tab = browser.tab_id
        finally:
            self.release(browser)
        url = page["url"]
        if expected_url is not None and url != expected_url:
            raise StalePage(f"Tab shows {url!r}, not the expected {expected_url!r}.")
        document = document_id(page)
        frames = {frame: info["marker"][0] for frame, info in page.get("frames", {}).items()}
        region = page["marker"][-1] if scope_selector is not None else None
        key = (target, tab, url, document, scope_selector, region, frames)
        state = manual_observation(page)
        comparable = tab is not None and document is not None
        is_diff = diff and comparable and previous is not None and previous[0] == key
        payload = manual_diff(previous[1], state) if is_diff else state
        if comparable:
            self.snapshot_baseline = (key, state)
        return {"kind": "diff" if is_diff else "full", "tab_id": tab, "url": url,
                "scope_selector": scope_selector, **deepcopy(payload)}

    def run(self, goal, url=None, max_steps=20, done_when=None, *, allowed_files=(), tab_id=None,
            expected_url=None, scope_selector=None, **target):
        """Run the full loop until done or blocked. `url` opens (and later closes) a dedicated tab; otherwise
        `tab_id` borrows that tab instead of the current one, and `expected_url` refuses a tab showing another URL.
        `max_steps` caps executed actions; model calls are capped at twice that. `done_when(page)` ends the
        run as done when it returns true, with no model call."""
        if url is not None and (tab_id is not None or expected_url is not None):
            raise ValueError("url= opens a new tab; it cannot be combined with tab_id= or expected_url=")
        self.cancel()
        self.tab_state = None
        loop.warm_connections()  # overlap TLS setup with the page load
        if url is not None:
            browser = self.open_browser(url, **target)
        else:
            browser = self._attach(tab_id, expected_url, **target)
        agent = None
        try:
            browser.scope_selector = scope_selector
            agent = loop.Agent.attach(browser, goal, max_steps=max_steps, done_when=done_when,
                                      allowed_files=allowed_files)
            for _ in agent.run():
                pass
            return loop.summarize(agent)
        finally:
            managed_owned = agent is not None and agent.tabs and agent.tabs.owned
            if agent is not None and agent.tabs:
                agent.tabs.close()
            if not managed_owned:
                self.release(browser)

    def _tabs(self, browser, observation=None):
        try:
            manager = TabManager(browser)
        except (TypeError, UnsupportedTabs):
            return None, browser
        try:
            if observation and observation["root_id"] == manager.root_id:
                manager.restore_observation(observation)
                browser = manager.switch(observation["active_index"])
            return manager, browser
        except BaseException:
            manager.close()
            raise

    def choose(self, goal, *, allowed_files=(), tab_id=None, expected_url=None, scope_selector=None, **target):
        """Observe the selected related tab and choose; release all helper sessions afterwards.
        The pending decision is pinned to the observed tab ID and URL."""
        self.cancel()
        root = self._attach(tab_id, expected_url, **target)
        manager = None
        try:
            pinned = {"tab_id": getattr(root, "tab_id", None), "expected_url": root.evaluate("location.href")}
            root.uploads = AuthorizedUploads(allowed_files)
            root.scope_selector = scope_selector
            manager, browser = self._tabs(root, self.tab_state) if scope_selector is None else (None, root)
            browser.observation_goal = goal

            def observe(screenshot):
                page = browser.observe(screenshot=screenshot)
                page = page if screenshot else browser.settle(page)
                return manager.observe_page(page) if manager else page

            page = observe(False)
            page, visual = loop.decision_page(browser, page, lambda: observe(True))
            decision = choose(page, goal, [], visual=visual)
            if decision["choice"] == "BLOCKED" and not visual and (route := loop.screen_route(page)) is not None:
                page, visual = loop.decision_page(browser, page, lambda: observe(True), route)
                decision = choose(page, goal, [], visual=visual)
            if not visual:
                page.pop("screenshot", None)
            self.tab_state = manager.export_observation() if manager else None
            action = None if decision["choice"] in {"DONE", "BLOCKED"} else selected_action(decision, page)
        finally:
            if manager:
                manager.close()
            self.release(root)
        result = {
            "url": page["url"],
            "title": page["title"],
            "elements": len(page["actions"]),
            "operation": decision["operation"],
            "choice": decision["choice"],
            # What act() would operate, for inspection before any input.
            "label": action["label"] if action else None,
            "target": decision["target"],
            "visual": visual,
            "confidence": decision["confidence"],
            "operation_probabilities": decision["operation_probabilities"],
            "latency_ms": decision["latency_ms"],
        }
        if decision.get("reason"):
            result["reason"] = decision["reason"]
        self.pending = dict(page=page, decision=decision, goal=goal, target={**target, **pinned},
                            uploads=root.uploads, tabs=self.tab_state)
        return result

    def act(self):
        """Execute the pending decision at most once, on the tab it was chosen on. It is consumed before any input,
        so a second call cannot repeat a click. TYPE_TEXT still goes through the small text model; nothing is
        typed by guess."""
        if self.pending is None:
            raise ValueError("No pending decision. Call jev_choose(goal) first.")
        pending, self.pending = self.pending, None
        page, decision, goal = pending["page"], pending["decision"], pending["goal"]
        choice = decision["choice"]
        if choice in {"DONE", "BLOCKED"}:
            return {"executed": choice}
        action = selected_action(decision, page)
        text = None
        if action["kind"] == "fill":
            context = field_context(goal, action, page, [])
            try:
                text, _ = field_text(context)
            except MissingValue as missing:
                return {"executed": None, "blocked": str(missing)}
        root = self._attach(**pending["target"])
        manager = None
        try:
            root.uploads = pending["uploads"]
            root.scope_selector = page.get("scope_selector")
            manager, browser = self._tabs(root, pending["tabs"]) if root.scope_selector is None else (None, root)
            browser.observation_goal = goal
            if action["kind"] == "visual_type":
                image = loop.visual_input_image(browser, page, action)
                try:
                    text, _ = field_text(field_context(goal, action, page, []), image)
                except MissingValue as missing:
                    return {"executed": None, "blocked": str(missing)}
            if action["kind"] in {"visual_type", "visual_click"} and not can_see(page):
                raise StalePage("Visual fallback is disabled. Choose again.")
            try:
                if action["kind"] == "switch_tab":
                    if manager is None:
                        raise StalePage("Observed tab manager is unavailable")
                    manager.switch(action["index"])
                    self.tab_state = manager.export_observation()
                    result = {"executed": action["id"]}
                else:
                    result = browser.act(action, page, text=text)
            except StalePage:
                raise  # Rejected before any input, so choosing again is safe.
            except Exception as error:
                # Input may already have reached the page and the decision is consumed: never blindly act again.
                raise RuntimeError(
                    f"{action['label']}: outcome unknown after a browser error; inspect the page before continuing."
                ) from error
            typed, blocked = (result or {}).get("typed"), None
            if typed == "missed":
                blocked = "Screen target did not focus an editable field; no text entered."
            elif action["kind"] == "visual_type" and typed == "unverified":
                # The DOM cannot read this field; only an exact on-screen match counts, and never as DOM proof.
                try:
                    after = browser.observe(screenshot=can_see(page))
                    shown = loop.read_screen_text(browser, page, after, action, text)
                except Exception:
                    shown = False
                if shown:
                    typed = "visual_verified"
                else:
                    blocked = loop.UNCERTAIN_SCREEN_TEXT
        finally:
            if manager:
                manager.close()
            self.release(root)
        outcome = {"executed": action["id"], "label": action["label"], "text": text, "typed": typed}
        if blocked:
            outcome["blocked"] = blocked
        return outcome
