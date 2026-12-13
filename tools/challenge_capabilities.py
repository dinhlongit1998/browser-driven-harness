"""Repeatable local browser capability benchmark with independent DOM outcome proofs.

Offline (default, no model requests)::
    uv run python tools/challenge_capabilities.py --repeats 3 --output results.json

Opt-in real agent runs (uses configured paid APIs)::
    uv run python tools/challenge_capabilities.py --live --repeats 2 --output live.json

Compare TypeSafe Jev with Gemini Decision 1, alternating provider order::
    uv run python tools/challenge_capabilities.py --compare-gemini --repeats 2 --output comparison.json

Each repetition gets fresh tabs and fixture state. Offline exercises choose only observed
controls; live goals go through the real Agent with no scripted decisions or completion
callback. Agent DONE is not proof: the same independent readbacks gate both modes.
The upload-security case is an explicit adversarial contract check in either mode, not
an agent success. Timing includes browser setup and verification, excludes cleanup,
and does not isolate API latency. No provider-cost estimates are invented.
"""

import argparse
import hashlib
import json
import os
import statistics
import tempfile
import threading
import time
from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from jev_ultrafast import model
from jev_ultrafast.agent import Agent
from jev_ultrafast.browser import Browser, StalePage
from jev_ultrafast.model import action_space
from jev_ultrafast.tabs import TabManager


@dataclass(frozen=True)
class Case:
    name: str
    path: str
    exercise: object
    verify: object
    goal: str
    files: tuple = ()
    agent_eligible: bool = True


def require(condition, message, proof=None):
    if not condition:
        error = AssertionError(message)
        error.proof = proof
        raise error


def pick(browser, kind, label):
    snapshot = browser.observe(screenshot=False)
    candidates = [a for a in snapshot["actions"] if a["kind"] == kind and label in a["label"]]
    require(len(candidates) == 1, f"Expected one observed {kind} target: {label!r}")
    action = candidates[0]
    offered = action_space(snapshot["actions"])[1]
    require(kind == "scroll" or any(action in targets.values() for targets in offered.values()),
            f"Observed target not offered to the model: {label!r}")
    return snapshot, action


def click(browser, label):
    snapshot, action = pick(browser, "click", label)
    browser.act(action, snapshot)


def nested(browser, _manager):
    before = browser.observe(screenshot=False)
    require(not any(a["label"] == "Hidden target" for a in before["actions"]),
            "Nested target was already visible before scrolling")
    snapshot = before
    # Each step is three quarters of the list, so reaching the end takes several observed scrolls.
    for _ in range(8):
        if any(a["kind"] == "click" and "Hidden target" in a["label"] for a in snapshot["actions"]):
            break
        candidates = [a for a in snapshot["actions"] if a["kind"] == "scroll"
                      and "Scrollable list" in a["label"] and a["delta"] > 0]
        require(len(candidates) == 1, "Expected one observed downward nested scroll")
        top = browser.evaluate("document.querySelector('#list').scrollTop")
        browser.act(candidates[0], snapshot)
        # Wheel scrolling is asynchronous. Poll read-only state; never repeat the input.
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and browser.evaluate("document.querySelector('#list').scrollTop") == top:
            time.sleep(0.03)
        time.sleep(0.1)
        snapshot = browser.observe(screenshot=False)
    click(browser, "Hidden target")


def verify_nested(browser):
    proof = browser.evaluate("""({
      result: document.querySelector('output').textContent,
      nested_scroll_top: document.querySelector('#list').scrollTop,
      document_scroll_top: document.scrollingElement.scrollTop
    })""")
    require(proof["result"] == "nested" and proof["nested_scroll_top"] > 0
            and proof["document_scroll_top"] == 0, "Nested scroll/click outcome was not proven", proof)
    return proof


def shadow(browser, _manager):
    snapshot, action = pick(browser, "fill", "Display name")
    browser.act(action, snapshot, text="Ada Lovelace")
    click(browser, "Save profile")


def verify_shadow(browser):
    proof = browser.evaluate("""(() => {
      const root = document.querySelector('#host').shadowRoot;
      return {value: root.querySelector('input').value,
              saved_name: root.querySelector('output').textContent};
    })()""")
    require(proof == {"value": "Ada Lovelace", "saved_name": "Ada Lovelace"},
            "Shadow input and saved profile did not agree", proof)
    return proof


def frame(browser, _manager):
    snapshot, action = pick(browser, "click", "Frame target")
    require("frame_id" in action, "Frame action lacked observed frame identity")
    browser.act(action, snapshot)


def verify_frame(browser):
    proof = browser.evaluate("""(() => {
      const outer = document.querySelector('iframe').contentWindow;
      const inner = outer.document.querySelector('iframe').contentWindow;
      return {result: inner.document.querySelector('output').textContent,
              nested: inner.parent === outer && outer.parent === window};
    })()""")
    require(proof == {"result": "frame", "nested": True}, "Nested frame outcome was not proven", proof)
    return proof


def verify_cross_frame(browser):
    proof = browser.evaluate("""(() => {
      const child = document.querySelector('iframe');
      let crossOriginBlocked = false;
      try { void child.contentWindow.document.body; }
      catch (error) { crossOriginBlocked = error.name === 'SecurityError'; }
      return {result: document.querySelector('output').textContent,
              message_origin: window.messageOrigin || null,
              expected_origin: new URL(child.src).origin,
              root_origin: location.origin, cross_origin_blocked: crossOriginBlocked};
    })()""")
    require(proof["result"] == "frame" and proof["cross_origin_blocked"]
            and proof["message_origin"] == proof["expected_origin"]
            and proof["root_origin"] != proof["expected_origin"],
            "Cross-origin frame result/source origin was not independently proven", proof)
    return proof


def upload(browser, _manager):
    snapshot, action = pick(browser, "upload", "challenge.txt")
    require(action["file_index"] == 0, "Upload did not reference the caller allowlist")
    browser.act(action, snapshot)


def verify_upload(browser):
    proof = browser.evaluate("""(() => {
      const files = document.querySelector('input').files;
      return {names: [...files].map(file => file.name),
              sizes: [...files].map(file => file.size),
              acknowledgement: document.querySelector('output').textContent,
              change_events: window.changeEvents || 0};
    })()""")
    require(proof == {"names": ["challenge.txt"], "sizes": [18],
                      "acknowledgement": "challenge.txt", "change_events": 1},
            "Selected upload and application acknowledgement did not agree", proof)
    return proof


def upload_security(browser, _manager):
    snapshot, offered = pick(browser, "upload", "challenge.txt")
    for invalid in (-1, 1, True, "/not-authorized.txt"):
        forged = {**offered, "file_index": invalid}
        try:
            browser.act(forged, snapshot)
        except (StalePage, ValueError, TypeError):
            pass
        else:
            raise AssertionError("Unauthorized upload action was accepted")
        require(browser.evaluate("document.querySelector('input').files.length") == 0,
                "Rejected upload changed the selected files")


def verify_upload_security(browser):
    proof = browser.evaluate("""({
      selected_files: document.querySelector('input').files.length,
      change_events: window.changeEvents || 0,
      acknowledgement: document.querySelector('output').textContent
    })""")
    require(proof == {"selected_files": 0, "change_events": 0, "acknowledgement": ""},
            "Security rejection did not leave the upload untouched", proof)
    return {**proof, "rejected_unoffered_indices": [-1, 1, True, "/not-authorized.txt"]}


def drag(browser, _manager):
    snapshot, action = pick(browser, "drag", "Drag source")
    browser.act(action, snapshot)


def verify_drag(browser):
    proof = browser.evaluate("""({
      result: document.querySelector('output').textContent,
      trusted_start: window.trustedStart === true,
      trusted_drop: window.trustedDrop === true,
      drop_events: window.dropEvents || 0
    })""")
    require(proof == {"result": "dragged", "trusted_start": True,
                      "trusted_drop": True, "drop_events": 1},
            "Native drag DataTransfer and trusted event outcome was not proven", proof)
    return proof


def canvas(browser, _manager):
    click(browser, "Canvas button")


def verify_canvas(browser):
    proof = {"result": browser.evaluate("document.querySelector('output').textContent")}
    require(proof["result"] == "canvas", "Semantic canvas activation was not proven", proof)
    return proof


def canvas_region(browser, _manager):
    snapshot, action = pick(browser, "canvas_click", "top-right region")
    require(action["region"] == 2, "Canvas target was not the observed top-right region")
    browser.act(action, snapshot)


def verify_canvas_region(browser):
    proof = browser.evaluate("""({
      result: document.querySelector('output').textContent,
      region: window.clickedRegion,
      trusted: window.trustedCanvasClick === true,
      clicks: window.canvasClicks || 0
    })""")
    require(proof == {"result": "top-right", "region": 2, "trusted": True, "clicks": 1},
            "Canvas position-only click was not independently proven", proof)
    return proof


def popup(browser, manager):
    click(browser, "Open popup")
    deadline = time.monotonic() + 3
    tabs = []
    while time.monotonic() < deadline:
        tabs = manager.observe()
        if len(tabs) == 2:
            break
        time.sleep(0.03)
    require(len(tabs) == 2, "Expected one opener-scoped popup")
    children = [tab for tab in tabs if tab["opener_index"] == 1]
    require(len(children) == 1, "Popup was not associated with this fixture's opener")
    chosen = manager.switch(children[0]["index"])
    click(chosen, "Confirm receipt")


def verify_popup(browser):
    proof = browser.evaluate("""({
      path: location.pathname,
      has_opener: window.opener !== null,
      confirmation: document.querySelector('output')?.textContent || ''
    })""")
    require(proof == {"path": "/popup-result", "has_opener": True,
                      "confirmation": "confirmed"}, "Popup switch and confirmation were not proven", proof)
    return proof


@contextmanager
def fixture_server():
    """Serve the same fixtures at two distinct loopback HTTP origins, never the internet."""
    routes = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = routes.get(urlsplit(self.path).path)
            if body is None:
                self.send_error(404)
                return
            encoded = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    origin = f"http://127.0.0.1:{port}"
    cross_origin = f"http://localhost:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield routes, origin, cross_origin
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def fixtures(routes, cross_origin, authorized_file):
    routes["/nested"] = """<!doctype html><title>Nested list</title>
      <style>
        body { margin: 0; }
        #list { margin: 40px; width: 250px; height: 180px; overflow: auto; }
      </style>
      <div id="list" aria-label="Scrollable list">
        <div style="height: 510px"></div>
        <button onclick="document.querySelector('output').textContent='nested'">
          Hidden target
        </button>
      </div><output aria-label="Selection result"></output>
    """
    routes["/shadow"] = """<!doctype html><title>Profile form</title>
      <div id="host"></div>
      <script>
        document.querySelector('#host').attachShadow({mode: 'open'}).innerHTML = `
          <label>Display name <input aria-label="Display name"></label>
          <button>Save profile</button><output aria-label="Saved name"></output>`;
        const root = document.querySelector('#host').shadowRoot;
        root.querySelector('button').onclick = () => {
          root.querySelector('output').textContent = root.querySelector('input').value;
        };
      </script>
    """
    leaf = """<!doctype html><title>Inner frame</title>
      <button onclick="document.querySelector('output').textContent='frame'">Frame target</button>
      <output></output>
    """
    middle = ("<!doctype html><title>Outer frame</title>"
              '<iframe style="width:400px;height:150px;margin:30px 40px" srcdoc="'
              + escape(leaf, quote=True) + '"></iframe>')
    routes["/frame"] = ("<!doctype html><title>Nested frames</title>"
                        '<iframe style="width:500px;height:220px;margin:80px 120px" srcdoc="'
                        + escape(middle, quote=True) + '"></iframe>')
    routes["/cross-child"] = """<!doctype html><title>Cross-origin child</title>
      <button onclick="parent.postMessage({result:'frame'}, 'ROOT_ORIGIN')">
        Frame target
      </button>
    """.replace("ROOT_ORIGIN", cross_origin.replace("localhost", "127.0.0.1"))
    routes["/cross-frame"] = """<!doctype html><title>Cross-origin frame</title>
      <iframe title="Cross-origin form" style="width:400px;height:160px;margin:80px 120px"
              src="CHILD_ORIGIN/cross-child"></iframe>
      <output aria-label="Frame result"></output>
      <script>
        addEventListener('message', event => {
          const child = document.querySelector('iframe');
          if (event.source !== child.contentWindow ||
              event.origin !== new URL(child.src).origin || event.data?.result !== 'frame') return;
          window.messageOrigin = event.origin;
          document.querySelector('output').textContent = event.data.result;
        });
      </script>
    """.replace("CHILD_ORIGIN", cross_origin)
    routes["/upload"] = """<!doctype html><title>Attachment form</title>
      <label>Attachment <input type="file" aria-label="Attachment"></label>
      <output aria-label="Attachment acknowledgement"></output>
      <script>
        document.querySelector('input').onchange = event => {
          window.changeEvents = (window.changeEvents || 0) + 1;
          document.querySelector('output').textContent = event.target.files[0]?.name || '';
        };
      </script>
    """
    routes["/drag"] = """<!doctype html><title>Drag board</title>
      <div draggable="true" style="width:100px;height:50px;background:orange"
           ondragstart="window.trustedStart=event.isTrusted;
                        event.dataTransfer.setData('text/plain','dragged')">Drag source</div>
      <div data-dropzone style="width:200px;height:80px;background:skyblue;margin-top:40px"
           ondragover="event.preventDefault()"
           ondrop="event.preventDefault();window.trustedDrop=event.isTrusted;
                   window.dropEvents=(window.dropEvents||0)+1;
                   document.querySelector('output').textContent=
                     event.dataTransfer.getData('text/plain')">Drop target</div>
      <output aria-label="Drop result"></output>
    """
    routes["/canvas"] = """<!doctype html><title>Semantic canvas</title>
      <canvas role="button" aria-label="Canvas button" width="100" height="80"
              onclick="document.querySelector('output').textContent='canvas'"
              style="background:lightgray"></canvas><output></output>
    """
    routes["/canvas-regions"] = """<!doctype html><title>Canvas regions</title>
      <canvas aria-label="Region board" width="270" height="180"></canvas>
      <output aria-label="Selected region"></output>
      <script>
        const canvas = document.querySelector('canvas');
        const context = canvas.getContext('2d');
        const colors = ['#eb7474', '#efc86d', '#91c56e', '#6fc7c3', '#83a7df',
                        '#bc8cda', '#df94bc', '#aaa', '#d9ad85'];
        colors.forEach((color, index) => {
          context.fillStyle = color;
          context.fillRect(index % 3 * 90, Math.floor(index / 3) * 60, 90, 60);
        });
        canvas.onclick = event => {
          const box = canvas.getBoundingClientRect();
          const column = Math.floor((event.clientX - box.left) / box.width * 3);
          const row = Math.floor((event.clientY - box.top) / box.height * 3);
          window.clickedRegion = row * 3 + column;
          window.trustedCanvasClick = event.isTrusted;
          window.canvasClicks = (window.canvasClicks || 0) + 1;
          document.querySelector('output').textContent =
            window.clickedRegion === 2 ? 'top-right' : 'other-region';
        };
      </script>
    """
    routes["/popup"] = """<!doctype html><title>Receipt launcher</title>
      <button onclick="window.open('/popup-result','_blank')">Open popup</button>
    """
    routes["/popup-result"] = """<!doctype html><title>Popup receipt</title>
      <button onclick="document.querySelector('output').textContent='confirmed'">
        Confirm receipt
      </button><output aria-label="Receipt confirmation"></output>
    """
    files = (str(authorized_file),)
    return [
        Case("nested-scroll", "/nested", nested, verify_nested,
             "Select Hidden target from the scrollable list."),
        Case("open-shadow", "/shadow", shadow, verify_shadow,
             "Save Ada Lovelace as the display name in the profile form."),
        Case("same-origin-nested-frame", "/frame", frame, verify_frame,
             "Activate Frame target in the embedded form."),
        Case("cross-origin-frame", "/cross-frame", frame, verify_cross_frame,
             "Activate Frame target in the embedded form."),
        Case("authorized-upload", "/upload", upload, verify_upload,
             "Attach the authorized challenge.txt file to the attachment form.", files),
        Case("upload-security-rejection", "/upload", upload_security, verify_upload_security,
             "", files, agent_eligible=False),
        Case("native-drag", "/drag", drag, verify_drag,
             "Move Drag source into Drop target on the drag board."),
        Case("semantic-canvas", "/canvas", canvas, verify_canvas,
             "Activate Canvas button."),
        Case("canvas-position-region", "/canvas-regions", canvas_region, verify_canvas_region,
             "Select the top-right region of the Region board canvas."),
        Case("popup-tab", "/popup", popup, verify_popup,
             "Open the receipt popup and confirm the receipt."),
    ]


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
GEMINI_MODEL = "gemini-decision-1"


def send_gemini(body):
    """Translate Jev's DOM-only choice heads to the Google Decisions API."""
    questions, forced = {}, {}
    for name, question in body["questions"].items():
        criteria = question["criteria"]
        if len(criteria) == 1:
            # Google requires two choices. A singleton has no decision to make.
            choice = next(iter(criteria))
            forced[name] = {"choice": choice, "confidence": 1.0, "probabilities": {choice: 1.0}}
        elif len(criteria) <= 255:
            questions[name] = {**question, "instructions": json.dumps(
                question["instructions"], ensure_ascii=False, separators=(",", ":")
            )}
        else:
            raise ValueError(f"Gemini Decisions API supports at most 255 options per question: {name}")
    if not questions:
        return {"answers": forced, "model": GEMINI_MODEL}
    result = model.post_json(
        GEMINI_URL, None, {
            "model": GEMINI_MODEL,
            "input": json.dumps(body["state"], ensure_ascii=False, separators=(",", ":")),
            "questions": questions,
        }, headers={"x-goog-api-key": os.environ["JEV_GEMINI_API_KEY"]},
    )
    if not isinstance(result, dict) or not isinstance(result.get("answers"), dict):
        raise ValueError("Invalid Gemini decision response; no action executed.")
    return {**result, "answers": {**result["answers"], **forced}, "model": GEMINI_MODEL}


class GeminiAgent(Agent):
    def _warm_connections(self):
        model.warm_connections(GEMINI_URL)

    def _choose(self, page, goal, history, *, visual):
        return model.choose(page, goal, history, send=send_gemini)


class CallCounter:
    """Transparent real-HTTP instrumentation, including provider retries and failures."""

    def __init__(self, client, decision_url):
        self.client = client
        self.decision_url = decision_url
        self.counts = Counter()
        self.post_seconds = Counter()
        self.lock = threading.Lock()

    def post(self, url, *args, **kwargs):
        kind = "model_calls" if str(url) == self.decision_url else "text_calls"
        with self.lock:
            self.counts[kind] += 1
        started = time.perf_counter()
        try:
            return self.client.post(url, *args, **kwargs)
        finally:
            with self.lock:
                self.post_seconds[kind] += time.perf_counter() - started

    def __getattr__(self, name):
        return getattr(self.client, name)


@contextmanager
def trace_actions():
    """Count attempted/returned actions without replacing decisions or browser input."""
    counts = Counter()
    kinds = Counter()
    durations = Counter()

    def timed(name, operation):
        def run(*args, **kwargs):
            started = time.perf_counter()
            try:
                return operation(*args, **kwargs)
            finally:
                durations[name] += time.perf_counter() - started
        return run

    original_act = Browser.act
    original_switch = TabManager.switch

    def trace(kind, operation, *args, **kwargs):
        counts["action_attempts"] += 1
        try:
            result = operation(*args, **kwargs)
        except Exception:
            counts["action_errors"] += 1
            raise
        counts["action_count"] += 1
        kinds[kind] += 1
        return result

    def act(browser, action, page, text=None):
        return trace(action["kind"], original_act, browser, action, page, text=text)

    def switch(manager, index):
        return trace("switch_tab", original_switch, manager, index)

    with ExitStack() as patches:
        for owner, name, operation in (
            (Browser, "act", act), (TabManager, "switch", switch),
            (Browser, "observe", Browser.observe), (Browser, "settle", Browser.settle),
            (model, "build_request", model.build_request),
        ):
            patches.enter_context(patch.object(owner, name, timed(name, operation)))
        yield counts, kinds, durations


def run_case(case, origin, repeat, *, live=False, max_steps=20, provider=None, verified_stop=False):
    from jev_ultrafast import drission_transport

    connections_before = drission_transport.CONNECTIONS

    started = time.perf_counter()
    use_agent = live and case.agent_eligible
    result = {"name": case.name, "repeat": repeat, "passed": False,
              "execution": "live-agent" if use_agent else "offline-contract",
              "model_calls": 0, "text_calls": 0, "proof": None}
    browser = manager = agent = None
    counter = CallCounter(model.CLIENT, GEMINI_URL if provider == "gemini" else model.TYPESAFE_URL)
    if provider:
        result["provider"] = provider
    # Disabling speculative text avoids outliving per-case accounting; no model decisions change.
    with trace_actions() as (counts, kinds, durations), patch.object(model, "CLIENT", counter):
        try:
            if use_agent:
                agent_class = GeminiAgent if provider == "gemini" else Agent
                agent = agent_class(origin + case.path, case.goal, allowed_files=case.files,
                                    max_steps=max_steps, screenshots=False)
                if verified_stop:
                    def completed(_page):
                        if not agent.state["history"]:
                            return False
                        try:
                            case.verify(agent.state["browser"])
                        except AssertionError:
                            return False
                        return True

                    agent.done_when = completed
                result["setup_ms"] = round((time.perf_counter() - started) * 1000)
                try:
                    for _state in agent.run():
                        pass
                except Exception as error:
                    if not provider:
                        raise
                    result["agent_error"] = f"{type(error).__name__}: {error}"
                browser = agent.state["browser"]
                result["agent_status"] = agent.state["status"]
                result["done_by"] = agent.state.get("done_by")
                result["agent_steps"] = len(agent.state["history"])
                result["agent_decisions"] = len(agent.state["decisions"])
                result["text_prefetches"] = agent.state.get("text_prefetches", 0)
            else:
                browser = Browser(origin + case.path, allowed_files=case.files)
                manager = TabManager(browser)
                result["setup_ms"] = round((time.perf_counter() - started) * 1000)
                case.exercise(browser, manager)
                browser = manager.active
            verify_started = time.perf_counter()
            deadline = time.monotonic() + 2
            while True:
                try:
                    result["proof"] = case.verify(browser)
                    break
                except AssertionError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)  # Read-only outcome polling; no input is repeated.
            result["verification_ms"] = round((time.perf_counter() - verify_started) * 1000)
            result["passed"] = not (verified_stop and use_agent) or result["done_by"] == "code"
        except Exception as error:
            result["error"] = f"{type(error).__name__}: {error}"
            result["proof"] = getattr(error, "proof", None)
            if agent is not None:
                result["agent_status"] = agent.state["status"]
                result["agent_steps"] = len(agent.state["history"])
                result["agent_decisions"] = len(agent.state["decisions"])
        finally:
            result["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
            if provider:
                state = agent.state if agent is not None else {}
                result["agent_reason"] = state.get("reason")
                result["decisions"] = [
                    {k: d[k] for k in ("model", "operation", "target", "latency_ms", "usage")}
                    for d in state.get("decisions", [])
                ]
            result.update({key: counts[key] for key in
                           ("action_attempts", "action_count", "action_errors")})
            result["actions_by_kind"] = dict(kinds)
            result.update({key: counter.counts[key] for key in ("model_calls", "text_calls")})
            result["phase_ms"] = {name: round(seconds * 1000, 2) for name, seconds in durations.items()}
            result["phase_ms"].update({key.replace("_calls", "_post"): round(seconds * 1000, 2)
                                       for key, seconds in counter.post_seconds.items()})
            # Every browser-level connection may cost the user another "Allow remote debugging" prompt.
            result["browser_connections_opened"] = drission_transport.CONNECTIONS - connections_before
            try:
                if agent is not None:
                    agent.close()
                elif manager is not None:
                    manager.close()
                elif browser is not None:
                    browser.close()
            except Exception as error:
                result["passed"] = False
                result["cleanup_error"] = f"{type(error).__name__}: {error}"
    return result


def positive_int(value):
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def source_hashes():
    root = Path(__file__).resolve().parents[1]
    names = ("agent.py", "browser.py", "snapshot.js", "contexts.py", "frame_transport.py",
             "drission_transport.py", "tabs.py", "uploads.py", "pointer.py", "model.py", "context.py",
             "questions.py", "skill.py", "drission.py")
    paths = [root / "scripts" / "jev_ultrafast" / name for name in names] + [Path(__file__).resolve()]
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def summary(rows):
    elapsed = [row["elapsed_ms"] for row in rows]
    return {
        "passed": sum(row["passed"] for row in rows), "total": len(rows),
        "elapsed_ms": {"min": min(elapsed), "median": statistics.median(elapsed), "max": max(elapsed)},
        **{key: sum(row[key] for row in rows) for key in
           ("action_attempts", "action_count", "action_errors", "model_calls", "text_calls")},
    }


def provider_summary(rows, provider, model_name):
    rows = [row for row in rows if row["provider"] == provider]
    decisions = [d["latency_ms"] for row in rows for d in row["decisions"]]
    passed = [row["elapsed_ms"] for row in rows if row["passed"]]
    return {
        "provider": provider, "model": model_name, **summary(rows),
        "valid_decisions": len(decisions),
        "decision_latency_median_ms": statistics.median(decisions) if decisions else None,
        "passed_elapsed_median_ms": statistics.median(passed) if passed else None,
        "agent_errors": sum("agent_error" in row for row in rows),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repeats", type=positive_int, default=1)
    parser.add_argument("--output", type=Path, help="write the full JSON report to this file")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--live", action="store_true", help="opt in to real TypeSafe model API calls")
    modes.add_argument("--compare-gemini", action="store_true",
                       help="opt in to real TypeSafe and Google Decisions API calls on paired fixtures")
    parser.add_argument("--cases", type=str, help="comma-separated fixture names (default: all eligible cases)")
    parser.add_argument("--max-steps", type=positive_int, default=20,
                        help="live agent action budget per case (default: 20)")
    parser.add_argument("--verified-stop", action="store_true",
                        help="with --live, also use each fixture's DOM proof as the agent's done_when")
    args = parser.parse_args()
    if args.verified_stop and not args.live:
        parser.error("--verified-stop requires --live")
    live = args.live or args.compare_gemini
    if live:
        from jev_ultrafast.env import load_env

        load_env(Path(__file__).resolve().parents[1])
    if args.compare_gemini:
        missing = [name for name in ("TYPESAFE_API_KEY", "JEV_GEMINI_API_KEY") if not os.environ.get(name)]
        if missing:
            parser.error("Missing API keys: " + ", ".join(missing))
        if os.environ.get("BU_NAME") in {None, "", "default"} or not (
            os.environ.get("BU_CDP_URL") or os.environ.get("BU_CDP_WS")
        ):
            parser.error("--compare-gemini needs a dedicated BU_NAME and an explicit BU_CDP_URL or BU_CDP_WS")
    results = []
    sources = source_hashes()
    settings = {"JEV_TEXT_PREFETCH": "0"}
    if args.compare_gemini:
        # Gemini Decisions does not have a Box head. Compare the same DOM-only choices on both sides.
        settings["JEV_VISUAL_FALLBACK"] = "0"
    with patch.dict(os.environ, settings), tempfile.TemporaryDirectory() as root:
        authorized_file = Path(root) / "challenge.txt"
        authorized_file.write_text("authorized content", encoding="utf-8")
        with fixture_server() as (routes, origin, cross_origin):
            cases = fixtures(routes, cross_origin, authorized_file)
            if args.compare_gemini:
                cases = [case for case in cases if case.agent_eligible]
            if args.cases:
                requested = set(args.cases.split(","))
                unknown = requested - {case.name for case in cases}
                if unknown:
                    parser.error("Unknown or ineligible cases: " + ", ".join(sorted(unknown)))
                cases = [case for case in cases if case.name in requested]
            if args.compare_gemini and any(case.name == "open-shadow" for case in cases):
                if not os.environ.get("TEXT_MODEL_API_KEY"):
                    parser.error("open-shadow needs TEXT_MODEL_API_KEY for the shared text helper")
            for repeat in range(1, args.repeats + 1):
                for index, case in enumerate(cases):
                    providers = (None,)
                    if args.compare_gemini:
                        providers = ("typesafe", "gemini") if (repeat + index) % 2 else ("gemini", "typesafe")
                    for provider in providers:
                        results.append(run_case(case, origin, repeat, live=live,
                                                max_steps=args.max_steps, provider=provider,
                                                verified_stop=args.verified_stop))
    summaries = [
        {"name": case.name, **({"provider": provider} if provider else {}), **summary(rows)}
        for case in cases
        for provider in (("typesafe", "gemini") if args.compare_gemini else (None,))
        if (rows := [row for row in results if row["name"] == case.name and row.get("provider") == provider])
    ]
    report = {
        "schema_version": 1,
        "mode": "decision-comparison" if args.compare_gemini else "live" if live else "offline",
        "repeats": args.repeats, "passed": sum(row["passed"] for row in results),
        "total": len(results), "verification": "independent DOM outcome readback",
        "agent_passed": sum(row["passed"] for row in results if row["execution"] == "live-agent"),
        "agent_total": sum(row["execution"] == "live-agent" for row in results),
        "contract_passed": sum(row["passed"] for row in results if row["execution"] == "offline-contract"),
        "contract_total": sum(row["execution"] == "offline-contract" for row in results),
        "source_sha256": sources, "source_changed_during_run": sources != source_hashes(),
        # One shared OOPIF connection per process at most; zero unless a cross-origin frame was observed.
        "browser_connections_opened": sum(row["browser_connections_opened"] for row in results),
        "call_counting": "actual model/text HTTP POST attempts, including retries and failures",
        "action_counting": "returned Browser.act and TabManager.switch calls; not outcome proof",
        "timing_scope": "browser setup through independent verification; cleanup excluded",
        "phase_timing_scope": "inclusive per-case totals; nested phases overlap; POST excludes retry sleeps",
        "text_prefetch_enabled": False, "verified_stop": args.verified_stop,
        **{key: sum(row[key] for row in results) for key in
           ("action_attempts", "action_count", "action_errors", "model_calls", "text_calls")},
        "cases": summaries, "results": results,
    }
    if args.compare_gemini:
        report["visual_fallback_enabled"] = False
        report["providers"] = [
            provider_summary(results, "typesafe", os.environ.get("TYPESAFE_MODEL", "jev-latest")),
            provider_summary(results, "gemini", GEMINI_MODEL),
        ]
        report["decision_timing_scope"] = "valid choices only; includes retries, excludes observation and text"
    encoded = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")
    extra = report["browser_connections_opened"]
    unexpected = [row["name"] for row in results
                  if row["browser_connections_opened"] and row["name"] != "cross-origin-frame"]
    if extra > 1 or unexpected:
        raise SystemExit(f"Extra browser-level connections: {extra} total; unexpected in {unexpected}")
    if not all(row["passed"] for row in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
