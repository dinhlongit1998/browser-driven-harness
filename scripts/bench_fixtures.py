"""Run browser-ai-driven's local fixtures against Jev's Browser Harness backend."""

import argparse
import json
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from functools import partial
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from unittest.mock import patch

CONTROL_TASKS = {
    "duplicate_controls": ("Open the editor for order #1024.", "Edit · in Order #1024", "Editing order #1024"),
    "icon_controls": ("Open the receipt using the receipt icon.", "button · icon:receipt", "Receipt opened"),
}
DENSE_GOAL = "Review order #1024 using its review button. Do not review any other order."
DENSE_OUTCOME = "Reviewed order #1024"
DENSE_SCOPE = "#review-panel"
DENSE_TASKS = ("dense_page", "dense_page_scoped")


@contextmanager
def measure_dense_decision(metrics):
    """Record the actual first decision body, not a separate pre-run observation."""
    from jev_ultrafast import model
    from jev_ultrafast.context import request_bytes

    post = model.post_json

    def measured(url, key, body, **kwargs):
        if not metrics and "operation" in body.get("questions", {}):
            state = body["state"]
            clicks = body["questions"].get("click_target", {}).get("criteria", {})
            metrics.update(initial_decision_bytes=request_bytes(body), review_target_offered=any(
                e["label"] == "Review order #1024" and e["index"] in clicks for e in state["elements"]
            ))
            metrics.update({k: state["context"][k] for k in (
                "observed_count", "offered_count", "omitted_count", "snapshot_omitted_actions",
            )})
        return post(url, key, body, **kwargs)

    with patch.object(model, "post_json", measured):
        yield


def direct(page, name):
    def click(target, offset=None):
        left, top, width, height = page.evaluate(
            f"(() => {{const e = {target}; e.scrollIntoView({{block:'center'}});"
            "const r=e.getBoundingClientRect(); return [r.x,r.y,r.width,r.height]})()"
        )
        dx, dy = offset if offset is not None else (width / 2, height / 2)
        x, y = left + dx, top + dy
        for kind in ("mousePressed", "mouseReleased"):
            page.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)

    def css(selector, offset=None):
        click(f"document.querySelector({json.dumps(selector)})", offset)

    def key(value, code):
        for kind in ("rawKeyDown", "keyUp"):
            page.call("Input.dispatchKeyEvent", type=kind, key=value, code=value, windowsVirtualKeyCode=code)

    def text(value):
        page.call("Input.insertText", text=value)

    if name == "hotel":
        css("#destination")
        text("Lisbon")
        css("#search button")
        page.evaluate("document.querySelector('#category').focus()")
        key("ArrowDown", 40)
        css("#free")
        css('[data-place="Casa Flora"]')
    elif name in ("iframe", "iframe_cross"):
        # Renderer attachment can lag root navigation. Wait only for observation, never replay input.
        for kind, label in (("fill", "Email address"), ("click", "Subscribe")):
            deadline = time.monotonic() + 2
            while True:
                observed = page.observe(screenshot=False)
                matches = [a for a in observed["actions"]
                           if a["kind"] == kind and a.get("frame_id") and label in a["label"]]
                if len(matches) == 1:
                    break
                if matches or time.monotonic() >= deadline:
                    raise RuntimeError(f"Expected exactly one observed frame control: {label}")
                time.sleep(0.03)
            page.act(matches[0], observed, text="test@example.com" if kind == "fill" else None)
    elif name == "shadow":
        root = "document.querySelector('promo-box').shadowRoot"
        click(f"{root}.getElementById('code')")
        text("SAVE20")
        click(f"{root}.getElementById('apply')")
    elif name == "canvas":
        css("#picker", (425, 70))
        css("#picker", (260, 160))
    elif name in CONTROL_TASKS:
        from jev_ultrafast.model import action_space

        snapshot = page.observe(screenshot=False)
        elements, targets, _ = action_space(snapshot["actions"])
        label = CONTROL_TASKS[name][1]
        matches = [element["index"] for element in elements if element["label"] == label]
        if len(matches) != 1 or not any(element["label"] == "Help" for element in elements):
            raise RuntimeError(f"Expected a unique hinted {label!r} and an unchanged Help label")
        page.act(targets["CLICK"][matches[0]], snapshot)
    elif name == "dense_page_scoped":
        snapshot = page.observe(screenshot=False)
        controls = [action for action in snapshot["actions"] if action["kind"] == "click"]
        if [action["label"] for action in controls] != ["Review order #1024"]:
            raise RuntimeError("Scoped snapshot did not isolate the priority review button")
        page.act(controls[0], snapshot)


def snapshot_diff_case(page, snapshot, **kwargs):
    def measure(diff=False):
        start = time.perf_counter()
        result = snapshot(tab_id=page.tab_id, diff=diff, **kwargs)
        packed = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
        return result, len(packed), round((time.perf_counter()-start)*1000, 2)

    before, _, _ = measure()
    state = page.observe(screenshot=False)
    toggle = next(a for a in state["actions"] if a["kind"] == "click" and a["label"] == "Review tools")
    page.act(toggle, state)
    delta, diff_bytes, diff_ms = measure(diff=True)
    full, full_bytes, full_ms = measure()
    patch = delta.get("text_patch", {})
    if patch:
        lines = before["text"].split("\n")
        start = patch["start_line"]
        lines[start:start + patch["delete"]] = patch["lines"]
    else:
        lines = before["text"].split("\n")
    valid = (delta["kind"] == "diff" and any(e["label"] == "Save review" for e in delta["added"])
             and any(e["label"] == "Review tools" and e["expanded"] == "true" for e in delta["changed"])
             and "\n".join(lines) == full["text"])
    if not valid:
        raise RuntimeError("Manual diff did not report the added button, expanded control, and changed text")
    return {"status": "verified", "model_calls": 0, "full_bytes": full_bytes, "diff_bytes": diff_bytes,
            "full_ms": full_ms, "diff_ms": diff_ms}


DIRECT_TASKS = ("hotel", "iframe", "iframe_cross", "shadow", "canvas", *CONTROL_TASKS)
DEFAULT_TASKS = DIRECT_TASKS
DIRECT_TASKS += ("dense_page_scoped", "snapshot_diff")


def drission_lifecycle(chromium, origin):
    from jev_ultrafast.drission import DrissionBrowser, wait_for_response

    def targets():
        return {item["targetId"] for item in chromium._run_cdp("Target.getTargets")["targetInfos"]}

    baseline = targets()
    with_owned = DrissionBrowser.open(chromium, origin + "/shadow.html")
    owned_id = with_owned.tab_id
    try:
        with_other = DrissionBrowser.open(chromium, origin + "/iframe.html")
        other_id = with_other.tab_id
        try:
            tab = with_owned.tab
            borrowed = DrissionBrowser.from_tab(tab)
            borrowed.close()
            kept_borrowed = {owned_id, other_id} <= targets()
            other_tab = with_other.tab
            tab.listen.start("/iframe_form.html")
            try:
                other_tab.listen.start("/iframe_form.html")
                try:
                    with_owned.evaluate('void fetch("/iframe_form.html?probe=noise")')
                    with_owned.evaluate('void fetch("/iframe_form.html?probe=receipt")')
                    receipt_url = origin + "/iframe_form.html?probe=receipt"

                    def match(hit):
                        return hit["url"] == receipt_url and hit["method"] == "GET" and hit["status"] == 200

                    matched = wait_for_response(tab, match, timeout=3) is not None
                    isolated = wait_for_response(other_tab, match, timeout=0.15) is None
                finally:
                    other_tab.listen.stop()
            finally:
                tab.listen.stop()
            with_owned.close()
            kept_other = other_id in targets() and owned_id not in targets()
        finally:
            with_other.close()
    finally:
        with_owned.close()
    return {
        "distinct_tabs": owned_id != other_id,
        "borrowed_tab_kept": kept_borrowed,
        "matching_response": matched,
        "listener_isolated": isolated,
        "other_tab_kept": kept_other,
        "targets_restored": targets() == baseline,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Path to the browser-ai-driven checkout")
    parser.add_argument("--tasks", default=",".join(DEFAULT_TASKS))
    parser.add_argument("--mode", choices=("jev", "direct"), default="jev")
    parser.add_argument("--backend", choices=("harness", "drission"), default="harness")
    parser.add_argument("--cdp-ws", help="DrissionPage: explicit WebSocket URL of an isolated Chrome")
    parser.add_argument("--reps", type=int, default=1)
    parser.add_argument("--max-steps", type=int, default=12)
    args = parser.parse_args()

    sys.path.append(str(args.source.resolve() / "scripts"))
    # Import by file path: this skill also ships a script named bench.py.
    from importlib.util import module_from_spec, spec_from_file_location

    spec = spec_from_file_location("source_bench", args.source / "scripts" / "bench.py")
    fixtures = module_from_spec(spec)
    spec.loader.exec_module(fixtures)
    tasks = dict(fixtures.TASKS)
    for name, (goal, _, outcome) in CONTROL_TASKS.items():
        tasks[name] = {
            "url": "{origin}/control-hints.html",
            "goal": goal,
            "check": lambda page, expected=outcome: fixtures.result_text(page) == expected,
        }
    for name in DENSE_TASKS:
        tasks[name] = {
            "url": "{origin}/dense-page.html",
            "goal": DENSE_GOAL,
            "check": lambda page: fixtures.result_text(page) == DENSE_OUTCOME,
        }
    tasks["snapshot_diff"] = {
        "url": "{origin}/dense-page.html",
        "check": lambda page: page.evaluate("!document.querySelector('#save-review').hidden"),
    }

    class FixtureHandler(fixtures.FixtureHandler):
        def do_GET(self):
            if self.path in ("/control-hints.html", "/dense-page.html"):
                return SimpleHTTPRequestHandler.do_GET(self)
            return super().do_GET()

    names = args.tasks.split(",")
    if set(names) - tasks.keys():
        parser.error("unknown task; choose from " + ", ".join(tasks))
    if args.mode == "direct" and set(names) - set(DIRECT_TASKS):
        parser.error("direct mode supports local fixtures only")
    if args.mode != "direct" and "snapshot_diff" in names:
        parser.error("snapshot_diff requires --mode direct")
    if args.reps < 1 or args.max_steps < 1:
        parser.error("--reps and --max-steps must be positive")
    if args.backend == "drission":
        if not args.cdp_ws or not args.cdp_ws.startswith(("ws://", "wss://")):
            parser.error("--backend drission requires --cdp-ws pointing to an isolated Chrome")
        from jev_drission import DrissionBrowser, connect, jev_run, jev_snapshot
        from jev_ultrafast import drission_transport

        before = drission_transport.CONNECTIONS
        chromium = connect(address=args.cdp_ws)

        def open_page(url):
            return DrissionBrowser.open(chromium, url)

        kwargs = {"address": args.cdp_ws}
    else:
        if args.cdp_ws:
            parser.error("for Harness configure BU_CDP_WS instead of --cdp-ws")
        from jev_helpers import Browser as open_page
        from jev_helpers import jev_run, jev_snapshot

        kwargs = {}

    handler = partial(FixtureHandler, directory=str(Path(__file__).resolve().with_name("bench_fixtures")))
    with fixtures.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        passed = True
        try:
            for rep in range(1, args.reps + 1):
                for name in names:
                    task = tasks[name]
                    page = open_page(task["url"].format(origin=origin))
                    scope = DENSE_SCOPE if name == "dense_page_scoped" else None
                    page.scope_selector = scope
                    started = time.perf_counter()
                    try:
                        metrics = {}
                        try:
                            if name == "snapshot_diff":
                                result = snapshot_diff_case(page, jev_snapshot, **kwargs)
                            elif args.mode == "direct":
                                direct(page, name)
                                result = {"status": "executed", "model_calls": 0, "text_calls": 0,
                                          "elapsed_ms": round((time.perf_counter() - started) * 1000)}
                            else:
                                with measure_dense_decision(metrics) if name in DENSE_TASKS else nullcontext():
                                    run = jev_run(
                                        task["goal"], tab_id=page.target, max_steps=args.max_steps,
                                        scope_selector=scope,
                                        done_when=(lambda observed: DENSE_OUTCOME in observed["text"])
                                        if name in DENSE_TASKS else None,
                                        **kwargs,
                                    )
                                result = {key: run[key] for key in (
                                    "status", "reason", "elapsed_ms", "steps", "model_calls", "text_calls",
                                    "decision_request_bytes",
                                )}
                        except RuntimeError as error:
                            result = {"status": "error", "reason": str(error),
                                      "elapsed_ms": round((time.perf_counter() - started) * 1000)}
                        deadline = time.monotonic() + 1
                        ok = bool(task["check"](page))
                        while not ok and time.monotonic() < deadline:
                            time.sleep(0.1)
                            ok = bool(task["check"](page))
                    finally:
                        page.close()
                    ok = ok and (result["status"] == "done" if args.mode == "jev"
                                 else result["status"] in {"verified", "executed"})
                    passed &= ok
                    print(json.dumps(dict(backend=args.backend, mode=args.mode, task=name, rep=rep, ok=ok,
                                          **metrics, **result)),
                          flush=True)
            if args.backend == "drission" and args.mode == "direct":
                checks = drission_lifecycle(chromium, origin)
                connections = drission_transport.CONNECTIONS - before
                ok = all(checks.values()) and connections == 1
                passed &= ok
                print(json.dumps(dict(backend=args.backend, mode=args.mode, task="lifecycle", ok=ok,
                                      browser_connections=connections, **checks)), flush=True)
        finally:
            server.shutdown()
            thread.join()
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
