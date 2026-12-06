---
name: browser-driven-harness
description: "Drive a web page from one natural-language goal using TypeSafe Jev inside Browser Harness or DrissionPage. Choose operations and observed targets in one request per step. Supports open shadow roots, frames, nested vertical scrolling, opener-related popup tabs, explicitly authorized file uploads, declared DOM drag/drop, bounded positional canvas clicks, and an experimental screenshot fallback for clicks and typing inside canvases, frames, and plugins. Use manual browser control after BLOCKED or for closed shadow roots, unsupported widgets, and heavy pages that exceed context limits."
---

# browser-driven-harness

Runs the [jev-ultrafast](https://github.com/browser-use/jev-ultrafast) decision loop on a `browser-harness` tab.
Each step is one TypeSafe request that returns both the operation (`CLICK`, `TYPE_TEXT`, `SELECT`, `SCROLL_*`,
`SWITCH_TAB`, `UPLOAD`, `DRAG`, `CANVAS_CLICK`, `VISUAL_CLICK`, `VISUAL_TYPE`, `WAIT`, `DONE`, `BLOCKED`) and its
observed target.
The win is autonomy and less model input per step, not raw wall time on tiny tasks (see
[references/benchmark.md](references/benchmark.md)).

## When not to use

If a plain HTTP request can read the answer (a public page, an API, docs), use `curl` or a fetch tool and leave the
browser alone. Use Jev when the task needs clicks, typing, navigation, a logged-in session, or JS rendering.

## Requirements

The skill folder is self-contained: `scripts/jev_helpers.py`, the `scripts/jev_ultrafast/` package, and
`scripts/requirements.txt`. Nothing depends on a repo checkout or a project venv.

- Run the `browser-harness` CLI with `BH_TELEMETRY=0` set **before launching it**. The upstream
  pinned CLI otherwise enables telemetry. `uv run --with-requirements <skill base dir>/scripts/requirements.txt`
  installs `browser-harness` and `httpx` on demand.
- Put `TYPESAFE_API_KEY` and `TEXT_MODEL_*` in a `.env` in the working directory (or its parents, or the skill
  folder), or export them. The helpers load `.env` themselves and read only `TYPESAFE_*`, `TEXT_MODEL*`, and
  `JEV_*`; variables already exported win. The names are in `.env.example`.
- Attach a harness tab first (`new_tab()` / `switch_tab()`). Jev drives that tab and never touches Chrome's
  visible tab.

## Usage

`<skill base dir>` is the "Base directory for this skill" shown when the skill loads. Use that absolute path so
the command works wherever the skill is installed.

```bash
BH_TELEMETRY=0 uv run --with-requirements <skill base dir>/scripts/requirements.txt browser-harness <<'PY'
import sys; sys.path.insert(0, "<skill base dir>/scripts")
from jev_helpers import jev_run
new_tab("https://en.wikipedia.org/wiki/Main_Page")
print(jev_run("Open the article about Godel's incompleteness theorems."))
PY
```

Three levels, from coarse to fine:

- `jev_run(goal, max_steps=20, done_when=None, *, tab_id=None, expected_url=None, scope_selector=None)` runs the full loop on the
  current tab (or the tab whose target ID is `tab_id`) until `done` or `blocked`; `expected_url` refuses a tab
  showing another URL. Pass `url=` to use a dedicated window instead (not combinable with `tab_id`/`expected_url`).
  Returns `{status, reason, done_by, url, title, steps, model_calls, text_calls, text_prefetches, elapsed_ms,
  history, unverified_text, visual_verified_text, visual_readbacks}`. Pass `done_when=lambda page: ...` (the page
  has `url`, `title`, `text`, `actions`) when your code can recognise the outcome. A true predicate ends the run
  without another model call (`done_by="code"`); a model `DONE` with a supplied predicate that has not passed
  returns `blocked`. Without a predicate, model `DONE` still needs independent readback. `max_steps` caps
  executed actions and model calls (twice that).
- `jev_choose(goal, *, tab_id=None, expected_url=None, scope_selector=None)` does one observation and one TypeSafe decision and
  executes nothing. Read `operation`, `choice`, `label` (what would be operated) and `confidence` before deciding
  what to do. The decision is pinned to the observed tab ID and URL.
- `jev_act()` executes the pending `jev_choose` decision once, on the pinned tab, even if the harness or Chrome
  switched tabs in between; if that tab now shows another URL it raises `StalePage` before any input. The
  decision is consumed before any input, so a second call raises instead of clicking again; call `jev_choose`
  again for a new decision. `TYPE_TEXT` still calls the small text model, so nothing is typed from a guess. It
  returns `typed: "verified"` when the field's content matched the text after typing, `"visual_verified"` when
  only an image readback confirmed it, `"unverified"` when it did not (see "Long text and rich editors"), or
  `"missed"` when a screen target focused no editor and nothing was typed; `blocked` says when not to continue.
  If the browser errors after input may have reached the page, it raises "outcome unknown"; inspect the page
  before choosing again, because the decision is already consumed.
- `jev_cancel()` discards a pending decision without acting. Both backends provide it. Unlike a pending
  decision in older helpers, `jev_choose()` already releases its browser session before returning.
  Starting another choice or run also invalidates the previous decision.

Pass `allowed_files=["/absolute/path/report.pdf"]` to `jev_run` or `jev_choose` to authorize an upload.
No allowlist means no upload operations. The model chooses an observed file-input/authorized-file index,
never a path; names are filtered against the input's `accept` attribute and checked again before input.
Hidden file inputs do not require opening a native file picker. Verify the selected file and application
acknowledgement yourself, not just the returned `executed` status.

For a dense page, pass `scope_selector="#review-panel"` to `jev_run` or `jev_choose` on either backend.
Use a selector confirmed on the page; it must match exactly one rendered element in the top document.
Bring the region into view before starting. Jev observes text and controls in that subtree (including open
shadow roots) and scopes nested scrolling to it. Invalid, missing, ambiguous, or hidden regions raise
`ScopeError`; an invalidated pending action refuses input. There is no fallback to the full page.
Document scrolling, iframe traversal, screenshot fallback, and popup switching are not offered in scoped
mode. Omit the selector for flows that need those. This is a context filter, not a privacy boundary.

### Manual snapshot diff

For manual control in OMP, call `jev_snapshot(tab_id=tab_id)` from `jev_helpers` (or `jev_drission`).
After an action, call `jev_snapshot(tab_id=tab_id, diff=True)` in the **same Python process**. Each call
reads one fresh snapshot, with no screenshot, model request, or input. `scope_selector` and `expected_url`
work as with `jev_choose`.

`kind="full"` returns the current text and element table keyed by index. `kind="diff"` returns `added` and
`changed` element records, `removed` indices, and changed metadata. `text_patch`, when present, replaces
`delete` lines starting at zero-based `start_line` with `lines`. Empty change lists mean no element changes.
Switching tab, URL, document (including frames), or scope returns a new full snapshot. Explicitly call
without `diff` to refresh the baseline. This is for inspection only; it does not create an executable
decision or relax any pre-input guard.

Visible controls with a missing or duplicate name get a short label hint when there is useful DOM metadata:
the nearby card or row heading, an SVG icon identifier, or a control identifier such as `data-testid`.
Hints help choose an existing action; they do not change its ID or bypass freshness and hit-testing.

Frames keep separate observed node identities and freshness guards; input checks the iframe owner chain.
Open shadow roots are traversed explicitly. Scroll targets distinguish the document from nested scroll areas.
Popup switching is explicit and restricted to the current root's opener descendants. The one-step skill
retains only code-owned tab identities across released sessions; it never switches unrelated user tabs.
Drag actions need a declared draggable source and a DOM-observed drop zone, and send one native gesture.
Named canvases without semantic buttons offer nine fixed positional regions; these are not recognized
visual objects. Only use that fallback for a goal specifying a canvas position, never guess an object.

**Screen fallback (experimental).** Visible canvases, iframes, embeds, and objects are observed as visual regions.
When the DOM offers no control but such a region is visible, or a DOM-only decision is `BLOCKED` while one is
visible, Jev attaches a viewport screenshot and offers `VISUAL_CLICK`/`VISUAL_TYPE` with a Box target. A Box runs
only when TypeSafe finds the target present and unambiguous (≥ 0.8), its centre is inside an observed region, the
page and screenshot are unchanged before input, and a click there lands on that region. Text typed where the DOM
cannot read it is accepted only after an image readback ≥ 0.9 (`visual_verified`, not DOM proof); otherwise the
run blocks before submitting. This sends the screenshot to TypeSafe and, for `VISUAL_TYPE`, to the text model: set
`JEV_VISUAL_FALLBACK=0` when page pixels must not leave the machine. Pages without visual regions never send one.

Frame CDP uses the daemon's existing browser connection (opening no new connections on Browser Harness);
DrissionPage uses at most one process-shared connection for out-of-process frames. Frame element rectangles
are not overlaid on a top-level screenshot.

When the goal lacks a value a field needs (a phone number, a date), the run stops with `status: "blocked"` and
`reason` naming the field. Ask the user for the value and run again rather than inventing one.

Write the goal as an outcome, not a script: "Find one-way flights from Zurich to London on 20 Sept, one adult,
economy", not "click the From box, type Zurich". Jev picks the steps; scripted steps defeat the point and break
when the page changes.

## Login walls and sensitive steps

- A login wall: stop and ask the user. Only continue on its own where Chrome is already signed in.
- Stop for passwords, MFA, consent screens, and ambiguous account choices. Jev never reads or types password
  fields; do not work around that with raw CDP.
- Posting, paying, or deleting is the user's call: confirm the exact content and audience first, and check the
  result afterwards.

## Long text and rich editors

`TYPE_TEXT` reports `typed`. `"unverified"` (also listed in `jev_run`'s `unverified_text`) means the field did not
contain the text afterwards, which happens with rich editors such as Facebook's composer. It is a read, not a
retry, so it is safe to check. Never assume the text landed on `executed` alone.

1. Read the field yourself (`js(...)`) to see what it actually holds.
2. Focus it and insert the text with `cdp("Input.insertText", text=...)`, then read it back again.
3. Click the submit control with a full `mousePressed` then `mouseReleased`; a press alone does nothing.

## Domain skills

Before a site-specific Browser Harness task, call `jev_domain_skills(url)` from `jev_helpers` (or omit `url`
to inspect the attached tab) and read the returned playbooks. It lists sorted installed `*.md` files under
the active `AGENT_WORKSPACE/domain-skills/`, without navigating or calling a model. An explicit URL needs
no browser connection. It handles X/Twitter, Facebook, YouTube aliases, GitHub, Hacker News, Gmail,
Google Sheets, Google Flights, and Feishu tenants.
Discovery is not permission to post, send, pay, or delete.

This repo ships `domain-skills/facebook/` (bulk-scraping a Group's posts) and `domain-skills/youtube/`
(a video's transcript from the `get_transcript` response). Copy a folder into the active workspace to use it.

Base harness discovery is optional: set `BH_DOMAIN_SKILLS=1`; `goto_url(url)` returns up to 10 filenames
using first-hostname-label matching. It does not run for `new_tab()` or `jev_run()`. If overriding
`BH_AGENT_WORKSPACE`, install playbooks there too. For unsupported domains or the DrissionPage backend,
read the site's folder directly and pass relevant constraints into the goal.
- After you finish something by hand because Jev could not (a rich editor, a widget), write the working steps to
  that folder for next time. Keep them out of Jev's policy; it stays free of site-specific plans.

## Alternative backend: DrissionPage

`scripts/jev_drission.py` runs the same loop on [DrissionPage](https://github.com/g1879/DrissionPage) with no
browser-harness. It has the same `jev_run` / `jev_choose` / `jev_act` / `jev_cancel`; only the transport differs.

```bash
uv run --with-requirements <skill base dir>/scripts/requirements-drission.txt python - <<'PY'
import sys; sys.path.insert(0, "<skill base dir>/scripts")
from jev_drission import jev_run
print(jev_run("Open the article about Godel's incompleteness theorems.",
              url="https://en.wikipedia.org/wiki/Main_Page"))
PY
```

- DrissionPage connects to Chrome on a debugging port (`port=9222` by default) and starts Chrome there if nothing
  is listening. With `url=` the run owns a background tab and closes it; without it, the tab with `tab_id=` (or
  else the most recently active tab) is driven and left open. A Chrome that is already listening is attached to as
  it is, headless or not.
- Chrome's UI-enabled debugging (`chrome://inspect/#remote-debugging`) answers no HTTP discovery and asks to approve
  every new browser WebSocket. The backend then attaches over the browser WebSocket (path read from the local
  profile's `DevToolsActivePort`, or pass `address="ws://…/devtools/browser/<id>"`), and every tab, listener, and
  out-of-process frame shares that one socket, so Chrome asks at most once per Python process. Run related steps
  in one process. An occupied port is never replaced; do not work around permission errors by launching another
  browser.
- Outcome checks use DrissionPage's own listener. Start `tab.listen.start("<url fragment>", method="POST")`
  immediately **before** the action, then call `jev_ultrafast.drission.wait_for_response(tab, match)`.
  The helper refuses an inactive listener, skips failed requests, and returns only a packet accepted by `match`.
  Match the exact endpoint, method, status, and business receipt; stop `tab.listen` in `finally`. A missing
  match is not proof of failure: inspect the page before considering another action. `ResponseCapture` below
  is for Browser Harness only.
- **License:** DrissionPage allows personal, learning, and non-profit use; commercial use needs its author's
  authorization. It is an optional dependency and is not bundled. Read its LICENSE before using this backend for
  commercial work; the default harness path does not involve it.

### Manual DrissionPage code after `BLOCKED`

The Jev backend never uses DrissionPage locators; it acts on observed node IDs over CDP. These notes apply only
when you write DrissionPage code yourself, where no guard checks the target for you. Each one is checked by
`tools/check_drission_gotchas.py` against the installed version.

- `tab.ele('.name')` and `tab.ele('#name')` match the **whole** `class` or `id` string. An element with
  `class="a b"` is not found by `.a`; use `@class:a` (contains) or `css:.a` (real CSS).
- To tell a missing element from a locator that does not match, ask the page and DrissionPage in the same session:
  `tab.run_js('return document.querySelectorAll("…").length')` against `len(tab.eles(…))`.
- An element object does not survive `tab.get(...)`; reading it afterwards raises `ElementLostError`. Read the
  text or link into plain Python values first.
- `tab.wait.eles_loaded(...)` returns `False` on timeout and, by default, does not raise. Act on the returned value.
- `tab.get(url)` returns `False` for a failed navigation. In a loop over many pages, check it, isolate each item
  in `try/except`, and record finished items so one failure does not discard the rest.
- For an API you cannot confirm from the docs, read the installed source before using it
  (`python -c "import DrissionPage; print(DrissionPage.__file__)"`); this checkout also keeps one in `vendor/`.

## Optional session recording with browser-capture

**Off by default.** Start [`browser-capture`](https://github.com/duwqijlk/browser-capture) only if the user explicitly asks to record browser traffic or export a HAR for the current task. A request to browse, automate, debug, or verify an outcome is not permission to start a recording. Do not install or start it automatically, and do not carry permission into later requests. The task-scoped `ResponseCapture` below remains separate; prefer DOM readback when it proves the outcome.

For an explicitly requested recording on a site the user is authorized to test:

1. Use Node.js 22+ and a trusted local checkout of `browser-capture`. Reuse the user's current Chrome via its existing loopback CDP endpoint; do not launch a separate profile or restart Chrome. This recorder is browser-wide, not tab-scoped, so a tab-only request must use the task-scoped listener instead. If the current browser's endpoint is unavailable, report the limitation rather than switching browsers. Use a private local output directory.
2. Set `CLI` to the checkout's absolute `bin/capture.cjs` path, `WS` to that Chrome's browser WebSocket URL, `PORT` to its debugging port, and `OUT` to the private output directory. Before the authorized action, start passive CDP recording without navigating:

   ```bash
   node "$CLI" start -p chrome --window "$PORT" --ws-url "$WS" --mode cdp-only --out "$OUT"
   node "$CLI" status -p chrome --window "$PORT"
   ```

3. Run the authorized Jev flow in that Chrome instance. Do not navigate borrowed tabs without authorization. Stop and flush the recorder even if Jev fails; leave the user's browser and tabs open. Use the exact run directory reported by the CLI, not the latest run by timestamp.

   ```bash
   node "$CLI" stop -p chrome --window "$PORT"
   ```

4. Export only if HAR was requested: `node "$CLI" export-har --run-dir "$RUN_DIR" --out "$OUT/capture.har"`. Verify the local artifact contains the expected event before reporting success. Raw captures and HAR can include cookies, authorization headers, storage, and request/response bodies. Keep them local; report the path and redacted findings, never send raw captures to a model or upload them.

This integration is passive recording only: no page hooks, response overrides, or anti-debug changes.

## Verify the outcome

A `DONE` choice is a claim, not proof. Arm a Browser Harness capture **before** the authorized action;
responses from requests that started earlier must not count as its result:

```python
import base64
import json
from urllib.parse import urlsplit
from browser_harness.helpers import js
from jev_helpers import _tab_browser, _detach, jev_act
from jev_ultrafast.listener import ResponseCapture, wait_for_response

# First use jev_choose() to select the authorized action.
b = _tab_browser()
try:
    with ResponseCapture(b.call, b.session) as capture:
        jev_act()
        hit = wait_for_response(
            capture,
            lambda info: (
                info["method"] == "POST"
                and urlsplit(info["url"]).netloc == "shop.example"
                and urlsplit(info["url"]).path == "/api/checkout"
                and info["status"] == 200
                and not info["loadingFailed"]
            ),
            timeout=10,
        )
    if hit is None or hit["body"] is None:
        raise RuntimeError("No completed checkout response with a readable body")
    body = base64.b64decode(hit["body"]) if hit["base64Encoded"] else hit["body"]
    receipt = json.loads(body)
    if receipt.get("success") is not True or not receipt.get("orderId"):
        raise RuntimeError("Checkout response did not confirm an order")
    readback = js("document.querySelector('[data-order-id]')?.getAttribute('data-order-id')")
    if readback != str(receipt["orderId"]):
        raise RuntimeError("Business-state readback does not match the receipt")
finally:
    _detach(b)
```

Replace the exact host, endpoint, receipt schema, and readback with the site's business contract.
HTTP 200 alone is not success. Capture requires an explicit session and a CDP monotonic timestamp;
it excludes requests started before arming and waits for `loadingFinished` before reading the body.
`loadingFailed` and `errorText` identify failed transfers. `bodyError` explains body retrieval failures;
`base64Encoded` preserves CDP's body representation.

The daemon's event queue is **global, bounded to 500 events, and destructively drained**. Capture also
retains at most 500 in-flight requests and 500 completed responses. Only one capture may be active per
Python process; serialize all consumers of the same daemon, including other processes,
`drain_events()`, and `wait_for_network_idle()`. Overflow or delayed consumption can lose evidence.
A missing response is not proof of failure or permission to repeat a consequential action.

## When to fall back to manual CDP

- `jev_choose` / `jev_run` returns `BLOCKED`. No supported operation can make progress.
- It raises `max_tokens_exceeded`. Heavy pages do not fit (Gmail renders ~130 controls).
- The task needs closed shadow roots, rotated/skewed frame owners, cross-document dragging, directory
  uploads, JS-only undeclared drop zones, arbitrary keyboard widgets, or a screen target the fallback could not
  locate unambiguously inside a visual region.

For those mechanics, read the matching file in browser-harness's
[interaction-skills](https://github.com/browser-use/browser-harness/tree/main/interaction-skills): `uploads.md`,
`drag-and-drop.md`, `iframes.md`, `cross-origin-iframes.md`, `shadow-dom.md`, `dropdowns.md`, `dialogs.md`,
`tabs.md`, `scrolling.md`.

Cancel a pending choice with `jev_cancel()` before switching to manual control.
For controlled inputs, use the harness's `fill_input(...)` and independently read the retained value.
For uploads, use `upload_file(...)` and verify both the selected file and the application's acknowledgement.
Coordinate clicks can traverse frames; use an observed frame target for out-of-process frame inspection.
Do not invent selectors, frame walkers, or unsupported Jev operations.

## Gotchas

- Reuse the default Browser Harness daemon (omit `BU_NAME`) for sequential work in personal Chrome.
  Serialize operations that use the shared current tab; pass `tab_id` when supported. A named daemon
  can trigger another Chrome debugging approval and does not isolate the profile. For benchmarks,
  use a separate headless Chrome profile and a dedicated daemon with an explicit CDP endpoint.
- Don't activate Chrome to work around slow background rendering. For manual focus-gated interactions,
  temporarily enable `Emulation.setFocusEmulationEnabled` on the owned CDP session and disable it in
  `finally`. If background input still won't work, report the limitation instead of foregrounding.
- Close task-created tabs when done unless the user needs them or closing could discard unsaved work.
  Leave borrowed tabs open.
- Jev attaches its own CDP session to the harness tab and detaches when the call returns. Do not reuse a
  `Browser` from an earlier call.
- To reproduce the benchmark: `uv run --with-requirements <skill base dir>/scripts/requirements.txt --env-file .env python <skill base dir>/scripts/bench.py`. It makes paid
  API calls.

For a known, repeatable workflow, use Browser Harness directly. For example, after identifying a feed,
scroll and collect unique post IDs in code; stop at the requested count or report what the page actually loaded.
Use Jev for unfamiliar controls or to discover the next step, not for every iteration of a known loop.

On a model timeout explicitly reported before input, re-observe and continue manually if needed. If input may
have been delivered, verify the actual page or request outcome before retrying. Never infer that a submit,
post, or payment failed just because its confirmation timed out.

To run the `browser-ai-driven` local fixtures on the default Browser Harness backend, use
`uv run --with-requirements <skill base dir>/scripts/requirements.txt python <skill base dir>/scripts/bench_fixtures.py <browser-ai-driven checkout>`.
Use `--tasks iframe` for a single smoke run. The runner checks actual page state, prints one JSON record per
case, and exits nonzero if a case fails. It calls the configured model APIs.
Add `--mode direct` for a model-free CDP smoke benchmark of the same local fixtures. The default `--mode jev`
measures the agent and model APIs together; direct mode uses fixture-specific inputs, not agent decisions.
For DrissionPage, use `requirements-drission.txt` with `--mode direct --backend drission --cdp-ws "$WS"`.
Set `WS` to the browser WebSocket URL of a separate headless Chrome profile. The runner also verifies response
matching, listener isolation between tabs, borrowed/owned tab cleanup, and one shared browser WebSocket.
Use `--tasks duplicate_controls,icon_controls` to check selection among repeated labels and icon-only
buttons. Direct mode exercises the actual snapshot and guarded action; Jev mode lets the model choose.
Both modes check which order or panel the page actually opened.
Compare a dense page with and without scoping using `--tasks dense_page,dense_page_scoped --mode jev`.
The benchmark checks the reviewed order in the page and reports first-decision JSON bytes, whether the
target was offered, and model calls. Decision bytes exclude image assets. Over budget, the host prioritizes
observed control groups by how well their labels match the goal; a verified scope can still reduce the request.
The runner exits nonzero for an unsuccessful case, including `BLOCKED` even when the page changed.
Use `--mode direct --tasks snapshot_diff --reps 10` to compare full and differential JSON output after
the same toolbar change. Timings include the manual snapshot call and JSON serialization, not the click.
