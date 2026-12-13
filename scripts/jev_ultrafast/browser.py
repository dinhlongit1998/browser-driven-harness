"""Observed actions over one CDP session, no per-step subprocess.

`Browser` talks CDP through Browser Harness. `drission.DrissionBrowser` swaps only the transport; the
snapshot, guards, and execution below are shared. Neither backend is imported until it is used.
"""

import hashlib
import json
import math
import sys
import time
from pathlib import Path

from .context import limit_snapshot, restore_guard_texts
from .contexts import FrameContexts, FrameGone
from .pointer import perform_drag
from .uploads import AuthorizedUploads

# Atomically read visible content and controls, preserving actual DOM node identity.
SNAPSHOT = Path(__file__).with_name("snapshot.js").read_text(encoding="utf-8").strip()
READ_STATE = SNAPSHOT + "()"
MARKER = SNAPSHOT + "(undefined,true)"


def scoped_snapshot(selector):
    if not isinstance(selector, str) or not selector.strip():
        raise ScopeError("scope_selector must be a non-empty CSS selector.")
    return SNAPSHOT + "(" + json.dumps(selector) + ")"

# Counts the page's own fetch/XHR requests in flight and marks a navigation that has started (a form submit, a
# redirect), so the waits below can tell "loading" from "still". A fetch counts until its response headers arrive.
# Installed on every new document of an observed tab and on the current one when attaching (from upstream #124).
TRACK_REQUESTS = """(() => {
  if (window.__jevInflight !== undefined) return;
  window.__jevInflight = 0;
  const done = () => { window.__jevInflight = Math.max(0, window.__jevInflight - 1); };
  const fetch = window.fetch;
  if (fetch) window.fetch = function (...args) {
    window.__jevInflight++;
    try { return fetch.apply(this, args).finally(done); } catch (error) { done(); throw error; }
  };
  const send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function (...args) {
    window.__jevInflight++;
    try { this.addEventListener('loadend', done, {once: true}); return send.apply(this, args); }
    catch (error) { done(); throw error; }
  };
  addEventListener('beforeunload', () => { window.__jevNavigating = Date.now(); });
})()"""

# Read-only wait after input, so the next decision sees the page the input produced rather than a frame of
# its transition (a decision on a moving page goes stale and costs a whole model call). Autocomplete fields
# wait for visible options. Other input waits at least 32 ms, then until the DOM has been quiet for 50 ms, no
# finite animation runs, and no request is in flight, capped at 400 ms. WAIT returns once the page has changed
# and then been quiet for 100 ms with the network idle for 200 ms; after 500 ms if nothing changes and the network
# is idle; and while requests are in flight it keeps waiting, up to 10 s.
SETTLE_AFTER_INPUT = """(action => new Promise(resolve => {
  const cache=window.__jevFast, start=performance.now();
  const field=cache?.nodes.get(action.node);
  const autocomplete=action.kind==='fill' && field?.getAttribute('role')==='combobox';
  const waiting=action.kind==='wait';
  // Poll on timers, not requestAnimationFrame: a background tab can stop producing frames entirely.
  let ticks=0, stopped=false;
  const finish=()=>{stopped=true;resolve()};
  setTimeout(finish,autocomplete ? 200 : waiting ? 10000 : 400);
  const quiet=ms=>performance.now()-(cache?.changed ?? 0)>=ms;
  let idleSince=start;
  const busy=()=>(window.__jevInflight||0)>0 ||
    (!!window.__jevNavigating && Date.now()-window.__jevNavigating<15000);
  // A pending animation (no start time) may never start in a background tab; only started, finite ones count.
  const animating=()=>document.getAnimations().some(a=>a.playState==='running' && a.startTime!==null &&
    a.effect?.getComputedTiming().endTime!==Infinity);
  const suggestions=()=>{
    const ids=(field?.getAttribute('aria-controls')||field?.getAttribute('aria-owns')||'')
      .split(/\\s+/).filter(Boolean);
    const roots=ids.length ? ids.map(id=>document.getElementById(id)).filter(Boolean) : [document];
    return roots.flatMap(root=>[...root.querySelectorAll('[role="option"]')]).some(e=>{
      const r=e.getBoundingClientRect();
      return r.width && r.height && r.bottom>0 && r.top<innerHeight &&
        e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
    });
  };
  const ready=()=>{
    if (stopped) return;
    const now=performance.now();
    if (busy()) idleSince=Infinity; else if (idleSince===Infinity) idleSince=now;
    const idle=ms=>now-idleSince>=ms;
    const settled=autocomplete ? suggestions() :
      waiting ? !animating() && (cache?.changed>start ? now-start>=100 && quiet(100) && idle(200) :
        idle(500) && now-start>=500) :
      quiet(50) && !animating() && !busy();
    if (++ticks>=2 && settled) finish();
    else {
      // Keep the first two ticks and the same quiet threshold. Don't round the
      // final few milliseconds of a DOM transition up to another full tick.
      const left=50-(now-cache?.changed);
      const delay=!waiting && !autocomplete && ticks>=2 && left>0 ? Math.min(16,Math.ceil(left)) : 16;
      setTimeout(ready,delay);
    }
  };
  setTimeout(ready,16);
}))"""


def cdp(method, **params):
    """Browser Harness CDP call, imported on first use so other backends do not need it."""
    from browser_harness.helpers import cdp as harness_cdp

    return harness_cdp(method, **params)


# Longest in-page wait (WAIT with requests in flight) plus margin, for the settle call's response.
SETTLE_TIMEOUT_S = 15
# Page.navigate answers once the server's response commits; a slow site (a Facebook permalink took over 5 s)
# outlasts the harness's 5 s default and must not abort a navigation that is still loading.
NAVIGATE_TIMEOUT_S = 30

# Chrome renders these as segmented spinners; they ignore inserted text and take an ISO value.
SEGMENTED_INPUTS = {"time", "date", "datetime-local", "month", "week"}


# Where a fill's text would land: "self" when the observed field holds focus; "editor" when focus is in an
# enabled, visible text field that was not offered in the last observation (a popup the click opened); else null.
FOCUS_TARGET = """(node => {
  const cache=window.__jevFast, e=cache?.nodes.get(node);
  let a=document.activeElement;
  while (a?.shadowRoot?.activeElement) a=a.shadowRoot.activeElement;
  if (!e?.isConnected || !a || !cache.inScope(e) || !cache.inScope(a)) return null;
  const writable=x=>!cache.blocked(x) && !x.readOnly && x.getAttribute('aria-readonly')!=='true';
  if (cache.contains(e,a)) return writable(e) ? 'self' : null;
  const text=a.isContentEditable || a.tagName==='TEXTAREA' ||
    (a.tagName==='INPUT' && ['text','search','email','url','tel','number'].includes(a.type));
  return text && writable(a) && a.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) &&
    !cache.offered?.has(cache.ids.get(a)) ? 'editor' : null;
})"""


class StalePage(ValueError):
    """A decision no longer refers to the observed page."""


class ScopeError(ValueError):
    """The requested observation region cannot be resolved."""


# Actions located on the screenshot (model.visual_action). Each carries an observed region node and a point in it.
VISUAL_KINDS = {"visual_click", "visual_type"}

# After a visual click: "field" when an enabled, unoffered text field in this document holds focus, "frame" when
# focus went into a frame this document cannot read (its text is checked by pixels only), else null. Focus on an
# offered field means the click did not reach a new editor, so text must not go there.
VISUAL_FOCUS = """(() => {
  const cache=window.__jevFast;
  let a=document.activeElement;
  while (a?.shadowRoot?.activeElement) a=a.shadowRoot.activeElement;
  if (!a || a===document.body) return null;
  if (['IFRAME','FRAME'].includes(a.tagName)) return 'frame';
  const text=a.isContentEditable || a.tagName==='TEXTAREA' || (a.tagName==='INPUT' &&
    ['text','search','email','url','tel','number'].includes(a.type));
  return text && !a.matches(':disabled') && !a.readOnly && !cache?.offered?.has(cache.ids.get(a)) ? 'field' : null;
})()"""

# Viewport origin in document coordinates (screenshot clips use them), viewport size, and device pixel ratio.
VIEWPORT = "[visualViewport.pageLeft, visualViewport.pageTop, innerWidth, innerHeight, devicePixelRatio]"
# TypeSafe accepts images with each side in 280..1568 px.
MAX_IMAGE_SIDE = 1568


def capture(call, evaluate):
    """Base64 JPEG of the viewport at CSS-pixel resolution or less, longest side within MAX_IMAGE_SIDE.
    Identical pixels give identical bytes, so a recapture proves a screenshot still shows the page."""
    left, top, width, height, dpr = evaluate(VIEWPORT)
    scale = min(1, MAX_IMAGE_SIDE / max(width, height, 1)) / dpr
    clip = {"x": left, "y": top, "width": width, "height": height, "scale": scale}
    return call("Page.captureScreenshot", format="jpeg", quality=72, clip=clip)["data"]


class Browser:
    scope_selector = None
    observation_goal = ""

    def __init__(self, url, *, allowed_files=()):
        from browser_harness.admin import ensure_daemon
        self.uploads = AuthorizedUploads(allowed_files)
        self._frame_contexts = None
        self._frame_pages = {}

        ensure_daemon()
        # A separate, unfocused window. A background tab in the user's window gets no rendered frames on some
        # platforms (Linux Chrome here): its CSS animations stay pending, so an opening menu keeps opacity 0 and
        # never appears in a snapshot. Focus emulation does not change that; a window of its own does.
        self.target = cdp("Target.createTarget", url="about:blank", newWindow=True, background=True)["targetId"]
        self.tab_id = self.target  # the page target this object drives; pins a pending decision to it
        self.session = None
        try:
            self.session = cdp("Target.attachToTarget", targetId=self.target, flatten=True)["sessionId"]
            self.call("Emulation.setDeviceMetricsOverride", width=1120, height=780, deviceScaleFactor=1, mobile=False)
            # Keep rAF/menus rendering in an owned background tab, without activating the user's Chrome tab.
            self.call("Emulation.setFocusEmulationEnabled", enabled=True)
            # Start network recording at attach, before any traffic: sessions attached
            # directly get no daemon auto-enable, and undrained events buffer bounded.
            self.call("Network.enable")
            self._track_requests()
            navigation = self.call("Page.navigate", url=url, _timeout=NAVIGATE_TIMEOUT_S)
            if navigation.get("errorText"):
                raise RuntimeError(f"Could not load {url}: {navigation['errorText']}")
            self._await_load(url)
        except BaseException:
            # Ctrl-C or a failed load must not leave an orphaned window behind.
            self.close()
            raise

    def _await_load(self, url):
        """Wait for the requested document, not the placeholder about:blank's own 'complete' state."""
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                state = self.evaluate("[document.readyState, location.href]")
            except StalePage:
                state = None  # the about:blank context was replaced mid-call
            if state and state[0] == "complete" and (state[1] != "about:blank" or url == "about:blank"):
                return
            time.sleep(0.02)

    @classmethod
    def from_session(cls, session, target_id=None):
        """Wrap a tab someone else attached. close() leaves the tab alone; the caller detaches the session."""
        browser = cls.__new__(cls)
        browser.target, browser.session, browser.after_input = None, session, None
        browser.tab_id = target_id
        browser.uploads = AuthorizedUploads(())
        browser._frame_contexts = None
        browser._frame_pages = {}
        browser.call("Emulation.setFocusEmulationEnabled", enabled=True)
        browser.call("Network.enable")  # the daemon only auto-enables its own sessions
        browser._track_requests()
        return browser

    def call(self, method, _timeout=None, **params):
        """One CDP call. `_timeout` (seconds) lengthens the response wait for a call that awaits the page."""
        if _timeout:
            params["_response_timeout"] = _timeout
        return cdp(method, session_id=self.session, **params)

    def evaluate(self, expression):
        response = self.call("Runtime.evaluate", expression=expression, returnByValue=True)
        if response.get("exceptionDetails"):
            raise StalePage("Document changed during evaluation")
        return response.get("result", {}).get("value")

    def _prepare_uploads(self):
        """Make only caller-authorized basenames visible to the snapshot in this document."""
        self.evaluate("window.__jevAllowedUploadNames = "+json.dumps(self.uploads.names)+
                      "; window.__jevAllowedUploadTypes = "+json.dumps(self.uploads.types))

    def observe(self, screenshot=True):
        self._prepare_uploads()
        if getattr(self, "after_input", None):
            action, self.after_input = self.after_input, None
            call = self.call
            entry = self._frame_pages.get(action.get("frame_id")) if action.get("frame_id") else None
            if entry is not None:
                # Frame inputs settle inside the frame document whose nodes they used.
                call = self._frame_contexts.call_for(entry.ref)
            # This is read-only and happens after execution was logged, even if navigation interrupts it.
            try:
                call(
                    "Runtime.evaluate",
                    expression=SETTLE_AFTER_INPUT + "(" + json.dumps(action) + ")",
                    awaitPromise=True,
                    returnByValue=True,
                    # WAIT can hold the page promise for 10 s; the harness answers after 5 s by default.
                    _timeout=SETTLE_TIMEOUT_S,
                )
            except (RuntimeError, StalePage, TimeoutError, FrameGone):
                pass
        deadline = time.monotonic() + 15
        while True:
            try:
                return self._frames(self._operate({"operation": "observe", "session": self.session,
                                                   "screenshot": screenshot, "scope_selector": self.scope_selector,
                                                   "goal": self.observation_goal}))
            except StalePage:
                if time.monotonic() > deadline:
                    raise
                self._wait_ready()
                time.sleep(0.02)

    def _track_requests(self):
        """Count in-flight requests in this document and every later one, for the waits. Best effort."""
        try:
            self.call("Page.enable")
            self.call("Page.addScriptToEvaluateOnNewDocument", source=TRACK_REQUESTS)
            self.call("Runtime.evaluate", expression=TRACK_REQUESTS)
        except Exception:
            pass

    def expect_change(self):
        """Make the next observe() wait as after WAIT: for the page to change and go quiet. Read-only."""
        self.after_input = {"id": "wait", "kind": "wait"}

    def settle(self, page, screenshot=False, *, young_ms=2500, quiet=0.1, cap=0.5):
        """Return a page that has held still for `quiet` seconds, re-observing while it changes.

        Freshly loaded documents keep mutating for ~100 ms as their scripts initialise. A decision made on
        that state goes stale and costs a whole model call (0.3-1.2 s), so wait out the churn locally first.
        Older documents skip this entirely; their changes come from our own input, which observe() waits for.
        """
        if page.get("age", young_ms) >= young_ms:
            return page
        # Post-input waits already cover part of the quiet window. The top document's
        # observer cannot vouch for child documents. Always compare semantic markers
        # at the end: property changes such as input.value need not emit mutations.
        credit = 0 if page.get("has_frames") else page.get("quiet_ms", 0) / 1000
        deadline = time.monotonic() + cap
        while (remaining := deadline - time.monotonic()) > 0:
            delay = min(remaining, quiet - credit)
            if delay > 0:
                time.sleep(delay)
            if self.fresh(page):
                break
            page = self.observe(screenshot=screenshot)
            credit = 0
        return page

    def _wait_ready(self):
        # Transient mutations return immediately; real navigations wait out the load.
        try:
            if self.evaluate("document.readyState") == "complete":
                return
        except StalePage:
            pass
        time.sleep(0.05)

    def _frames(self, info):
        if not info.get("has_frames"):
            self._frame_pages = {}
            return info
        if self._frame_contexts is None:
            source = READ_STATE
            if self.uploads.files:
                source = "(() => { window.__jevAllowedUploadNames = "+json.dumps(self.uploads.names)+ \
                    "; window.__jevAllowedUploadTypes = "+json.dumps(self.uploads.types)+ \
                    "; return "+READ_STATE+"; })()"
            self._frame_contexts = FrameContexts.for_browser(self, source)
        entries = self._frame_contexts.observe_frames(goal=self.observation_goal)
        # An OOPIF target can still be swapping renderers when the root reports complete.
        # Retry observation only; never replay input.
        deadline = time.monotonic() + 0.4
        while self._frame_contexts.omitted_frames and time.monotonic() < deadline:
            time.sleep(0.02)
            entries = self._frame_contexts.observe_frames(goal=self.observation_goal)
        info["omitted_frames"] = self._frame_contexts.omitted_frames
        self._frame_pages = {entry.ref.frame_id: entry for entry in entries}
        info["frames"] = {}
        for entry in entries:
            frame_id, frame = entry.ref.frame_id, entry.page
            info["frames"][frame_id] = {"marker": frame["marker"], "url": frame["url"]}
            info["text"] += "\nFrame "+frame["url"]+":\n"+frame["text"]
            for local in frame["actions"]:
                if local["kind"] == "wait":
                    continue
                offered = {**local, "frame_id": frame_id, "local_id": local["id"],
                           "id": "frame_"+frame_id+"_"+local["id"],
                           "label": "Frame "+frame["url"]+": "+local["label"]}
                # Local frame rectangles cannot be drawn over the top-level screenshot.
                offered.pop("rect", None)
                info["actions"].append(offered)
            info["omitted_actions"] += frame.get("omitted_actions", 0)
            info["text_truncated"] |= frame.get("text_truncated", False)
        info["fingerprint"] = fingerprint(info)
        return info

    def fresh(self, page, action=None):
        self._prepare_uploads()
        if self.scope_selector != page.get("scope_selector"):
            return False
        if self.scope_selector is not None:
            if action is not None and action not in page["actions"]:
                return False
            current = self.evaluate(scoped_snapshot(self.scope_selector))
            if current and "scope_error" in current and action is not None:
                raise StalePage(f"scope_selector={self.scope_selector!r} {current['scope_error']}. Nothing executed.")
            if not current or "scope_error" in current or current["marker"] != page["marker"]:
                return False
            if action is not None:
                restore_guard_texts(current)
                for field in ("node", "target_node"):
                    if field in action:
                        key = str(action[field])
                        if current["guards"].get(key) != page["guards"].get(key):
                            return False
            return True
        if action is not None and "frame_id" in action:
            if not self._frame_pages:
                self.observe(screenshot=False)
            entry = self._frame_pages.get(action["frame_id"])
            if (entry is None or page.get("frames", {}).get(action["frame_id"], {}).get("marker")
                    != entry.page["marker"] or not self._frame_contexts.fresh(entry.ref)):
                return False
            local = next((a for a in entry.page["actions"] if a["id"] == action["local_id"]), None)
            if local is None:
                return False
            call = self._frame_contexts.call_for(entry.ref)
            if local["kind"] in {"click", "select", "upload", "drag", "canvas_click"}:
                ids = [local["node"]] + ([local["target_node"]] if local["kind"] == "drag" else [])
                expr = "(() => { const c=window.__jevFast; return c ? [c.pageKey()," + \
                    ",".join(f"c.guard(c.nodes.get({node}))" for node in ids) + "] : null; })()"
                result = call("Runtime.evaluate", expression=expr, returnByValue=True)
                expected = [entry.page["page_key"], *(entry.page["guards"].get(str(node)) for node in ids)]
                return result.get("result", {}).get("value") == expected
            result = call("Runtime.evaluate", expression=MARKER, returnByValue=True)
            return result.get("result", {}).get("value") == entry.page["marker"]
        if action is not None and action["kind"] in VISUAL_KINDS:
            # The point came from pixels, so it is valid only while the page means the same thing, the region is
            # the same element, and the viewport shows exactly the screenshot the model located it on.
            node = action.get("node")
            if type(node) is not int or "screenshot" not in page or not self.fresh(page):
                return False
            current = self.evaluate("(() => { const c=window.__jevFast; return c ? "
                                    f"[c.pageKey(),c.guard(c.nodes.get({node}))] : null; }})()")
            if current != [page["page_key"], page["guards"].get(str(node))]:
                return False
            return capture(self.call, self.evaluate) == page["screenshot"]
        if action is not None and action["kind"] in {"click", "select", "upload", "drag", "canvas_click"}:
            node = action["node"]
            target = action.get("target_node") if action["kind"] == "drag" else None
            if type(node) is not int or (target is not None and type(target) is not int):
                return False
            guards = [page["guards"].get(str(node))]
            ids = [node]
            if target is not None:
                ids.append(target)
                guards.append(page["guards"].get(str(target)))
            expr = "(() => { const c=window.__jevFast; return c ? [c.pageKey()," + \
                ",".join(f"c.guard(c.nodes.get({identifier}))" for identifier in ids) + "] : null; })()"
            return self.evaluate(expr) == [page["page_key"], *guards]
        if page.get("frames"):
            current = self._frames(self._operate({"operation": "observe", "session": self.session,
                                                  "screenshot": False}))
            return current["marker"] == page["marker"] and current.get("frames") == page["frames"]
        return self.evaluate(MARKER) == page["marker"]

    def act(self, action, page, text=None):
        if not self.fresh(page, action):
            raise StalePage("Page changed since this decision. Observe again.")
        if "frame_id" in action:
            entry = self._frame_pages[action["frame_id"]]
            local = next(a for a in entry.page["actions"] if a["id"] == action["local_id"])
            if local["kind"] in {"select", "upload"}:
                try:
                    if local["kind"] == "upload":
                        self._frame_contexts.check_point(entry.ref, entry.page["w"]/2, entry.page["h"]/2)
                    else:
                        self._frame_contexts.check_target(entry.ref, local["node"])
                except FrameGone as error:
                    raise StalePage("Frame target changed or is covered. Observe again.") from error
            bound = self._frame_contexts.call_for(entry.ref)
            dispatched = []

            def call(method, **params):
                """A FrameGone before the first input means nothing reached the page: a safe stale decision.
                After an input event it is an unknown outcome, which must never be retried."""
                try:
                    result = bound(method, **params)
                except FrameGone as error:
                    if not dispatched:
                        raise StalePage("Frame changed or is covered before input. Observe again.") from error
                    raise RuntimeError("Frame changed during input; outcome unknown.") from error
                if method.startswith("Input.") or method == "DOM.setFileInputFiles":
                    dispatched.append(method)
                return result

            result = browser_operation({"operation": "act", "session": entry.ref.session, "action": local,
                                        "text": text, "page": entry.page, "uploads": self.uploads,
                                        "viewport": (entry.page["w"]/2, entry.page["h"]/2), "call": call})
            self.after_input = {**local, "frame_id": action["frame_id"]}
            return {**result, "executed": action["id"]}
        result = self._operate({"operation": "act", "session": self.session, "action": action, "text": text,
                                "page": page, "uploads": self.uploads})
        # The next observe() waits for the page to settle, including after WAIT.
        self.after_input = action
        return result

    def _operate(self, request):
        return browser_operation(request)

    def close(self):
        """Release frame helpers, then close an owned tab once. A tab that is already gone is not an error:
        a close failure must never replace the error that caused the shutdown."""
        contexts, self._frame_contexts = getattr(self, "_frame_contexts", None), None
        if contexts:
            contexts.close()
        target, self.target = self.target, None
        if target:
            try:
                cdp("Target.closeTarget", targetId=target)
            except (RuntimeError, OSError, TimeoutError):
                pass  # the tab or the daemon is already gone


def fingerprint(state):
    """Meaning only: rectangles shift with layout and animation, which must not count as progress."""
    actions = [{k: v for k, v in action.items() if k != "rect"} for action in state["actions"]]
    content = {"url": state["url"], "text": state["text"], "actions": actions, "scroll": state["scroll"]}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def browser_operation(request):
    operation = request["operation"]
    session = request["session"]

    def call(method, **params):
        if "call" in request:
            return request["call"](method, **params)
        return cdp(method, session_id=session, **params)

    def evaluate(expression):
        result = call("Runtime.evaluate", expression=expression, returnByValue=True)
        if result.get("exceptionDetails"):
            if operation == "act" and request["action"]["kind"] == "select":
                raise RuntimeError("Dropdown execution was interrupted; inspect before retrying.")
            raise StalePage("Document changed during evaluation")
        return result.get("result", {}).get("value")

    def read_back(node, text, focus="self"):
        """Read-only check that a fill landed. The input already happened, so never raise or retry here."""
        expected = " ".join(text.split())
        # Text that followed focus into the field's own editor is read back from that editor.
        field = "document.activeElement" if focus == "editor" else f"window.__jevFast?.nodes.get({node})"
        for attempt in range(4):
            if attempt:
                time.sleep(0.05)
            try:
                result = call("Runtime.evaluate", returnByValue=True, expression=(
                    f"(() => {{ const e={field}; "
                    "return e ? ('value' in e ? String(e.value) : e.innerText) : null; })()"
                ))
                actual = result.get("result", {}).get("value")
            except Exception:
                return "unverified"
            if isinstance(actual, str) and " ".join(actual.split()) == expected:
                return "verified"
        return "unverified"

    def select_all():
        modifiers = 4 if sys.platform == "darwin" else 2
        call("Input.dispatchKeyEvent", type="keyDown", key="a", code="KeyA", modifiers=modifiers,
             commands=["selectAll"])
        call("Input.dispatchKeyEvent", type="keyUp", key="a", code="KeyA", modifiers=modifiers)

    if operation == "act":
        action = request["action"]
        if action["kind"] == "upload":
            return request["uploads"].upload(call, action, request["page"])
        kind = action["kind"]
        if kind == "canvas_click":
            if type(action.get("node")) is not int or type(action.get("region")) is not int:
                raise ValueError("Canvas action requires an observed node and region")
            point = evaluate("(a=>window.__jevFast?.canvasPoint(window.__jevFast.nodes.get(a.node),a.region))("
                             + json.dumps(action)+")")
            if point is None:
                raise StalePage("Canvas region changed or is covered. Observe again.")
            for event in ("mousePressed", "mouseReleased"):
                call("Input.dispatchMouseEvent", type=event, x=point["x"], y=point["y"],
                     button="left", clickCount=1)
            return {"executed": action["id"]}
        if kind in VISUAL_KINDS:
            x, y, node = action.get("x"), action.get("y"), action.get("node")
            if type(node) is not int or not all(type(v) in (int, float) and math.isfinite(v) for v in (x, y)):
                raise ValueError("Visual action requires an observed region and a finite point")
            # The point must lie inside the observed region element and a click there must land on it.
            inside = evaluate("(a => { const c=window.__jevFast; return !!c?.visualPoint(c.nodes.get(a.node),a.x,a.y);"
                              " })(" + json.dumps({"node": node, "x": x, "y": y}) + ")")
            if not inside:
                raise StalePage("Visual target left its observed region or is covered. Observe again.")
            for event in ("mousePressed", "mouseReleased"):
                call("Input.dispatchMouseEvent", type=event, x=x, y=y, button="left", clickCount=1)
            if kind == "visual_click":
                return {"executed": action["id"]}
            focus = None
            for attempt in range(3):  # focus can move into a frame a moment after the click
                if attempt:
                    time.sleep(0.05)
                try:
                    focus = evaluate(VISUAL_FOCUS)
                except StalePage:
                    focus = None
                if focus:
                    break
            if focus is None:
                # Nothing new and editable took focus: report it instead of typing wherever focus is.
                return {"executed": action["id"], "typed": "missed"}
            select_all()
            call("Input.insertText", text=request["text"])
            # A cross-origin frame's field is unreadable here; only a field in this document can be read back.
            typed = read_back(None, request["text"], "editor") if focus == "field" else "unverified"
            return {"executed": action["id"], "typed": typed}
        if kind == "drag":
            perform_drag(call, evaluate, action)
            return {"executed": action["id"]}
        if kind == "scroll":
            x, y = request.get("viewport", (550, 650))
            if "node" in action:
                if type(action["node"]) is not int:
                    raise ValueError("Invalid observed scroll node")
                # The snapshot's own resolver: nearest scroller under the point is this node, not a form field.
                point = evaluate("(node => { const c=window.__jevFast;"
                                 " return c ? c.wheelPoint(c.nodes.get(node)) : null; })("
                                 + str(action["node"]) + ")")
                if point is None:
                    raise StalePage("Scroll container changed. Observe again.")
                x, y = point["x"], point["y"]
            call("Input.dispatchMouseEvent", type="mouseWheel", x=x, y=y, deltaX=0, deltaY=action["delta"])
        elif kind != "wait":
            if type(action["node"]) is not int:
                raise ValueError("Invalid observed node")
            # Code-owned node IDs refer to actual observed elements, never model-generated selectors.
            target = evaluate("""(action => {
              const cache=window.__jevFast, e=cache?.nodes.get(action.node);
              if (!e?.isConnected || cache.blocked(e)) return null;
              // A styled-away checkbox or radio is clicked through its visible label (see snapshot.js).
              const shown=e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
              const box=shown ? e : action.kind==='click' && cache.proxy(e);
              if (!box) return null;
              if (action.kind==='fill' && (e.readOnly || e.getAttribute('aria-readonly')==='true')) return null;
              if (box.scrollIntoViewIfNeeded) box.scrollIntoViewIfNeeded(true);
              else box.scrollIntoView({block:'center',inline:'center'});
              // The snapshot's own hit test, plus random interior points for a partly covered control.
              const target=action.kind==='click' ? cache.point(e,12) : cache.hit(e,12);
              if (!target) return null;
              if (action.kind==='select') {
                // Pin the observed option position: assigning .value picks the first match, which
                // can be a disabled or differently labelled duplicate.
                const o=e.tagName==='SELECT' && Number.isInteger(action.option_index) ?
                  e.options[action.option_index-1] : null;
                if (!o || o.value!==action.value || o.disabled || o.closest('optgroup[disabled]')) return null;
                e.selectedIndex=o.index;
                e.dispatchEvent(new Event('input',{bubbles:true,composed:true}));
                e.dispatchEvent(new Event('change',{bubbles:true}));
              }
              return {...target,itype:e.tagName==='INPUT' ? e.type : ''};
            })(""" + json.dumps(action) + ")")
            if target is None:
                if kind == "select":
                    raise RuntimeError("Dropdown execution was not confirmed; inspect before retrying.")
                raise StalePage("Target changed or is covered. Observe again.")
            if kind != "select":
                x, y = target["x"], target["y"]
                for event in ("mousePressed", "mouseReleased"):
                    call("Input.dispatchMouseEvent", type=event, x=x, y=y, button="left", clickCount=1)
                if kind == "fill" and target.get("itype") in SEGMENTED_INPUTS:
                    # Assign the observed node's value like a dropdown; the text stays a JSON argument.
                    assigned = evaluate(
                        "(request => { const e=window.__jevFast?.nodes.get(request.node);"
                        " if (!e?.isConnected) return null; e.value=request.text;"
                        " e.dispatchEvent(new Event('input',{bubbles:true}));"
                        " e.dispatchEvent(new Event('change',{bubbles:true})); return e.value; })("
                        + json.dumps({"node": action["node"], "text": request["text"]})
                        + ")"
                    )
                    if assigned != request["text"]:
                        # The control keeps only a valid ISO value; anything else leaves it empty.
                        raise RuntimeError(f"The {target['itype']} field rejected {request['text']!r}; inspect it.")
                    return {"executed": action["id"], "typed": "verified"}
                if kind == "fill":

                    def require_focus():
                        """Where the text will go: the observed field ("self"), or the field's own editor
                        ("editor"): a field the click just revealed, such as a combobox's search popup, that was
                        not offered when the page was observed. Focus on any other offered field stops the fill,
                        so a page handler cannot redirect the text into a different field (upstream #80)."""
                        try:
                            focused = evaluate(FOCUS_TARGET + "(" + str(action["node"]) + ")")
                        except StalePage:
                            focused = None
                        if focused not in {"self", "editor"}:
                            # The click already ran, so this is not a stale decision to retry.
                            raise RuntimeError("The text field lost focus before typing; inspect before retrying.")
                        return focused

                    require_focus()
                    select_all()
                    focus = require_focus()  # key handlers can redirect focus during Select All as well
                    call("Input.insertText", text=request["text"])
                    return {"executed": action["id"], "typed": read_back(action["node"], request["text"], focus)}
        return {"executed": action["id"]}

    scope = request.get("scope_selector")
    info = evaluate(READ_STATE if scope is None else scoped_snapshot(scope))
    if info is None:
        raise StalePage("Document is navigating")
    if scope is not None:
        if "scope_error" in info:
            raise ScopeError(f"scope_selector={scope!r} {info['scope_error']}.")
        info["scope_selector"] = scope
    limit_snapshot(info, request.get("goal"))
    info["fingerprint"] = fingerprint(info)
    if scope is None and request.get("screenshot", True):
        info["screenshot"] = capture(call, evaluate)
    return info
