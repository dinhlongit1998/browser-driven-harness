"""Repeatable local-browser snapshot/request benchmark. Never calls model APIs."""

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from jev_ultrafast import model
from jev_ultrafast.browser import Browser


def encoded_bytes(value):
    # Match httpx's JSON request encoding, including UTF-8 and compact separators.
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def summary(samples):
    ordered = sorted(samples)
    return {"median": statistics.median(samples), "p95": ordered[int((len(ordered) - 1) * 0.95)]}


def capture_request(page):
    captured = {}

    def transport(_url, _key, body):
        captured.update(body)
        return {"model": "offline", "answers": {
            "operation": {"choice": "WAIT", "confidence": 1, "probabilities": {
                key: int(key == "WAIT") for key in body["questions"]["operation"]["criteria"]
            }},
        }}

    with patch.dict(os.environ, {"TYPESAFE_API_KEY": "offline-no-network"}), patch.object(
        model, "post_json", transport
    ):
        model.choose(page, "Inspect the available controls and wait for an update.", [])
    return captured


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--repeats", type=int, default=30)
    parser.add_argument("--measure-settle", action="store_true",
                        help="also measure the young-document quiet check on each stable fixture")
    args = parser.parse_args()
    if args.repeats < 2:
        parser.error("--repeats must be at least 2")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    paths = [Path("scripts/jev_ultrafast") / p for p in ("snapshot.js", "browser.py", "model.py", "context.py",
                                                          "agent.py")]
    result = {"revision": revision, "python": platform.python_version(), "repeats": args.repeats,
              "source_hashes": {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
              "model_calls": 0, "text_calls": 0, "fixtures": {}}
    browser = Browser("about:blank")
    try:
        result["browser"] = browser.call("Browser.getVersion")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=800,
                     deviceScaleFactor=1, mobile=False)
        for name, count, label_size in [("small", 12, 0), ("medium", 80, 0),
                                       ("dense", 300, 0), ("long_labels", 80, 400)]:
            controls = "".join(f'<button id="b{i}" aria-label="Control {i} {"x" * label_size}">'
                               f'{i}</button>' for i in range(count))
            html = ('<!doctype html><title>Snapshot fixture</title><style>body{margin:8px;display:grid;'
                    'grid-template-columns:repeat(20,60px);gap:2px}button{height:22px}</style>' + controls)
            browser.call("Page.navigate", url="data:text/html," + quote(html))
            browser.observe(screenshot=False)
            snapshots, construction, sizes, settling = [], [], [], []
            for _ in range(args.repeats):
                start = time.perf_counter()
                page = browser.observe(screenshot=False)
                snapshots.append((time.perf_counter() - start) * 1000)
                if args.measure_settle:
                    start = time.perf_counter()
                    # Exercise the same path for every warm sample, even after the document ages out.
                    browser.settle(page, young_ms=float("inf"))
                    settling.append((time.perf_counter() - start) * 1000)
                start = time.perf_counter()
                request = capture_request(page)
                construction.append((time.perf_counter() - start) * 1000)
                sizes.append(encoded_bytes(request))
            before = {e["label"]: e["index"] for e in model.action_space(page["actions"])[0]}
            browser.evaluate("document.body.insertAdjacentHTML('afterbegin','<button>Inserted</button>')")
            after_page = browser.observe(screenshot=False)
            after = {e["label"]: e["index"] for e in model.action_space(after_page["actions"])[0]}
            shared = before.keys() & after.keys()
            result["fixtures"][name] = {
                "snapshot_ms": summary(snapshots), "construction_ms": summary(construction),
                "request_bytes": summary(sizes), "observed_elements": len(before),
                "offered_elements": len(request["state"]["elements"]),
                "snapshot_omitted_actions": page.get("omitted_actions", 0),
                "context": request.get("state", {}).get("context", {}),
                "stable_targets": sum(before[k] == after[k] for k in shared),
                "surviving_targets": len(shared),
                "observed_targets_only": all(a in page["actions"] for group in
                                             model.action_space(page["actions"])[1].values() for a in group.values()),
                "samples": {"snapshot_ms": snapshots, "construction_ms": construction, "request_bytes": sizes},
            }
            if settling:
                result["fixtures"][name]["settle_ms"] = summary(settling)
                result["fixtures"][name]["samples"]["settle_ms"] = settling
    finally:
        browser.close()
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: {a: b for a, b in v.items() if a != "samples"}
                      for k, v in result["fixtures"].items()}, indent=2))


if __name__ == "__main__":
    main()
