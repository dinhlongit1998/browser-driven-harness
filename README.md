# Jev Ultrafast ⚡ browser-harness skill ⚡ DrissionPage

> Based on [browser-use/jev-ultrafast](https://github.com/browser-use/jev-ultrafast) (MIT, © Browser Use). This repository reorganizes it as a self-contained agent skill and adds an optional DrissionPage backend. The original license is kept in [LICENSE](LICENSE).

**Give a browser agent one goal. It reads a compact element table and acts in one model call per step.**

[TypeSafe's Jev](https://docs.typesafe.ai/introduction) picks an operation and a target element from an indexed table of the page's visible controls. A small text LLM writes text only when the operation is `TYPE_TEXT`. This repo ships the loop as a Python library, a local inspector, and an agent skill (`browser-jev-harness`) that runs the loop on a [Browser Harness](https://github.com/browser-use/browser-harness) tab or, optionally, on a [DrissionPage](https://github.com/g1879/DrissionPage) tab.

[Measurements](docs/performance.md) · [Read the loop](scripts/jev_ultrafast/agent.py)

> [!IMPORTANT]
> **Benchmark, 2026-09-24: owned tabs now open in their own window.** On Linux Chrome, a background tab in the user's window rendered no frames. CSS animations stayed pending, so Google Flights' ticket-type menu kept opacity 0 and never reached the element table. The run clicked the same button until it chose `BLOCKED`. Its own unfocused window renders normally.
>
> | Task (independently verified) | Baseline `f085130` | Baseline + own window | This version |
> | --- | --- | --- | --- |
> | Google Flights, one-way ZRH → LON | **2/5** passed · 12.6 s, 15.2 s · 20–21 decisions | 2/2 passed · 10.3 s, 11.1 s · 17–20 decisions | 1/1 passed · 11.3 s · 16 decisions |
> | Wikipedia, open Gödel article | 2/2 · 4.4 s, 21.0 s | 1/1 · 5.3 s | 1/1 · 4.1 s |
> | Local hotel search + filters | 3/3 · 3.9 s, 4.1 s, 7.8 s | — | 2/2 · 3.8 s, 4.4 s (before the window change) |
>
> Small sample, one machine, TypeSafe at ~0.5 s per decision from this network. The text helper was `gemini-2.5-flash-lite` on a free tier, which took 1–17 s per call and caused the 21.0 s and 7.8 s outliers. Fifteen further runs hit its quota (HTTP 429). They are excluded here but kept with every run's timings in [docs/window-fix-measurement.json](docs/window-fix-measurement.json). The Flights failures are the reliability result. The timing differences are within noise and are **not** a speed claim.
>
> **After porting upstream PRs** #131, #113, #111, #137, #99, #124, #116, and #80, live runs used `gemini-2.5-flash` as the text helper. The final code passed Flights 1/1 (11.7 s, all 7 checks), Wikipedia 1/1 (4.5 s), and the hotel fixture 1/2. The failed hotel run skipped the offered **Find stays** button, which was a policy choice. Runs made while porting exposed three regressions, each fixed before the final runs:
>
> - The focus check rejected a combobox's own search popup.
> - The settle call exceeded the harness's 5 s IPC timeout.
> - The hit test hid Google's result rows.
>
> All runs are in the same JSON file under `upstream_ports`.

![Jev Ultrafast architecture: entry points, shared agent loop, browser backends, and independent verification](docs/jev-architecture.png)

## Contents

- [Quick start](#quick-start)
- [Use it as a skill](#use-it-as-a-skill)
- [Use it as a library](#use-it-as-a-library)
- [How it works](#how-it-works)
- [Evidence and limits](#evidence-and-limits)
- [Repository layout](#repository-layout)
- [Development](#development)

## Quick start

```bash
git clone https://github.com/dinhlongit1998/browser-driven-harness.git
cd browser-driven-harness
uv sync
cp .env.example .env
# Add TYPESAFE_API_KEY and TEXT_MODEL_API_KEY.
uv run jev
```

Open **http://127.0.0.1:8766** and click **Start demo → Run automatically**. The inspector shows numbered elements, operation probabilities, target probabilities, and executed actions. **Choose next** pauses before execution.

Chrome connects through Browser Harness, installed by `uv sync`. If it needs connecting, run
`BH_TELEMETRY=0 uv run browser-harness --doctor` and allow remote debugging in Chrome when prompted.

`TEXT_MODEL_API_KEY` is a Google AI Studio key in the example configuration, which uses `gemini-3.5-flash-lite` through Google's OpenAI-compatible endpoint with reasoning at its lowest level. If `TEXT_MODEL*` is unset, the code falls back to OpenRouter and `inception/mercury-2.5`. Any OpenAI-compatible endpoint works with the text helper: set the model, endpoint, and reasoning setting in `.env`. Credentials stay server-side and `.env` is git-ignored.

Jev does not upload its local traces as telemetry. Live decisions still send the goal, observed page
context and relevant action history to TypeSafe, and screenshots only when visual fallback uses them.
Typing sends the selected field context to the configured text provider. These are model inputs,
not telemetry. The upstream Browser Harness CLI can send usage events; set `BH_TELEMETRY=0` before
launching it, as shown in the examples.

Google retires and rate-limits Gemini models over time. `gemini-2.5-flash` returned HTTP 404 for a new key on 2026-09-25, `gemini-3.8-flash` returned HTTP 503 under load and rejects the `minimal` reasoning level that `TEXT_MODEL_REASONING=none` sends. `gemini-3.5-flash-lite` accepted both `minimal` and `low` in a one-call probe.

## Use it as a skill

This repository **is** the skill: [SKILL.md](SKILL.md) at the root, with everything it needs in `scripts/` (`jev_helpers.py`, the `jev_ultrafast/` package, `requirements.txt`). To install it, copy just the skill files into your agent's skills directory (the rest of the repo is development material):

```bash
dest=~/.claude/skills/browser-jev-harness
mkdir -p "$dest" && cp -r SKILL.md scripts references evals "$dest"/
```

Nothing depends on a repo checkout or a project venv. Jev reads only its own variables (`TYPESAFE_*`, `TEXT_MODEL*`, `JEV_*`) from a `.env` in the working directory, a parent, or the skill folder.

Run with a harness tab attached and `.env` in the working directory:

```bash
BH_TELEMETRY=0 uv run --with-requirements scripts/requirements.txt browser-harness <<'PY'
import sys; sys.path.insert(0, "scripts")
from jev_helpers import jev_run
new_tab("https://en.wikipedia.org/wiki/Main_Page")
print(jev_run("Open the article about Godel's incompleteness theorems."))
PY
```

| Helper | What it does |
| --- | --- |
| `jev_run(goal, max_steps=20, done_when=None, *, tab_id=None, expected_url=None)` | Runs the full loop on the current tab (or the tab whose target ID is `tab_id`) until `done` or `blocked`; `expected_url` refuses a tab showing another URL. `done_when(page)` lets your code end the run as done without a model call. Returns status, reason, `done_by` (`model` or `code`), URL, steps, model calls, text-helper calls and prefetches, elapsed time, history, `unverified_text` (fields whose typed text could not be read back), `visual_verified_text` (screen fields checked only by image readback), and `visual_readbacks`. |
| `jev_choose(goal, *, tab_id=None, expected_url=None)` | One observation and one TypeSafe decision. Executes nothing. Returns the chosen `label` for inspection. The decision is pinned to the observed tab ID and URL. |
| `jev_act()` | Executes the pending `jev_choose` decision once, on the tab it was chosen on, even if another tab became current; a pinned tab now showing another URL raises `StalePage` before input. The decision is consumed before input, so a second call raises instead of clicking twice. Returns `typed` for text fields: `verified` (DOM readback), `visual_verified` (image readback), `unverified`, or `missed` (a screen target focused no editor; nothing typed), plus `blocked` when it must not continue. |
| `jev_cancel()` | Discards a pending decision without acting; available on both backends. A new choice or run also invalidates the previous decision. |
| `jev_domain_skills(url=None)` | Browser Harness only: lists installed playbooks for a supported domain in its active workspace, without navigating. Pass a URL to avoid inspecting the attached tab. |

Write the goal as an outcome ("Find one-way flights from Zurich to London on 20 Sept, one adult, economy"), not as a script of clicks. If a field needs a value the goal does not contain, the run stops with `status: "blocked"` and names the field. Supply it and run again.

**On DrissionPage.** `scripts/jev_drission.py` runs the same loop with no Browser Harness. Only the transport changes: DrissionPage carries each CDP call, and the snapshot, guards, and execution are shared.

```bash
uv run --with-requirements scripts/requirements-drission.txt python - <<'PY'
import sys; sys.path.insert(0, "scripts")
from jev_drission import jev_run
print(jev_run("Open the article about Godel's incompleteness theorems.",
              url="https://en.wikipedia.org/wiki/Main_Page"))
PY
```

DrissionPage connects to Chrome on a debugging port (9222 by default) and starts Chrome there if none is running. Its built-in `tab.listen` replaces the harness network listener; start it before the action you want to verify. It has been run end to end against a local page, not benchmarked, so the numbers below are for Browser Harness only. **Licensing:** DrissionPage allows personal, learning, and non-profit use, and commercial use needs its author's authorization. It is an optional dependency, not bundled here. Read its LICENSE before commercial use.

Chrome's UI-enabled remote debugging (`chrome://inspect/#remote-debugging`) asks to approve every new browser
WebSocket. The Drission backend therefore routes its browser, tabs, network listeners, and out-of-process frames
through one shared socket per process (`jev_ultrafast/drission_transport.py`): Chrome asks at most once. A port
that is in use but answers no HTTP discovery is attached to over `ws://host:port/devtools/browser`, never
replaced; you can also pass `address="ws://host:port/devtools/browser/…"`. The transport adapts DrissionPage
internals, so the backend pins DrissionPage 4.1.1.4.

A `DONE` result is a claim, not proof. Confirm the outcome with page state you read yourself or a completed
network response. On Browser Harness, arm `jev_ultrafast.listener.ResponseCapture(call, session_id)` before
the action, then call `wait_for_response(capture, match)` inside its context. Requests started before arming
are excluded; check the exact endpoint, method, status, transfer completion, and business result.
On DrissionPage, start `tab.listen` before the action and use `jev_ultrafast.drission.wait_for_response(tab, match)`.
An inactive listener is an error; no matching receipt means the outcome still needs readback.
[SKILL.md](SKILL.md) covers the different result formats, shared queue limits, manual fallbacks, and cleanup.

## Use it as a library

```python
from jev_ultrafast import Agent

with Agent(
    "https://www.google.com/travel/flights?hl=en",
    "Find one-way flights from Zurich to London on September 20, 2026, "
    "for one adult in economy. Stop when matching flight options are visible.",
) as agent:
    for state in agent.run():
        print(state["elapsed_ms"], state["status"])
```

Run with `uv run --env-file .env python your_script.py`. The same policy runs other tasks:

```bash
uv run --env-file .env python examples/run.py \
  --url https://en.wikipedia.org/wiki/Main_Page \
  --goal 'Find and open the Wikipedia article about Gödel’s incompleteness theorems.'
```

`examples/flights.py --keep-open` performs the flight search, checks the actual route, date, and results, and saves its trace. It does not select or book a flight.

## How it works

![Jev's observe, choose, act, and verify loop](docs/jev-loop.png)

Every observation produces a new element table:

```text
[1] button    Change ticket type · Round trip
[2] combobox  Where from?        · San Francisco
[3] combobox  Where to?          · empty
[4] textbox   Departure          · empty
...
```

The operations are `CLICK`, `TYPE_TEXT`, `SELECT`, `SCROLL_UP`, `SCROLL_DOWN`, `SWITCH_TAB`, `UPLOAD`,
`DRAG`, `CANVAS_CLICK`, `VISUAL_CLICK`, `VISUAL_TYPE`, `WAIT`, `DONE`, and `BLOCKED`. Operations and their target
heads are offered only when observed targets support them. Scroll targets distinguish the document from nested
scroll areas.

**Screen fallback.** The snapshot lists visible canvases, iframes, embeds, and objects (at least 48×48 px) as
visual regions. When the page offers no DOM control but has such a region, or a DOM-only decision is `BLOCKED`
while one is visible, the run switches to visual mode: each observation adds a viewport JPEG (CSS-pixel
resolution, longest side ≤ 1568 px) and the request adds `VISUAL_CLICK`/`VISUAL_TYPE` with a Box head and a
separate presence question. A Box executes only if the presence answer is at least 0.8 and its centre lies inside
an observed region. Before input, the page meaning, the region element, and the exact screenshot bytes must be
unchanged, and a click at that point must hit-test to the region element. Text typed where the DOM cannot read it
continues only after a TypeSafe image readback of at least 0.9 (`visual_verified`, never DOM proof). Pages
without visual regions never send a screenshot. `JEV_VISUAL_FALLBACK=0` disables the mode.

```text
                      one TypeSafe request
                     ┌───────────────────────────┐
page → element table → operation                 │
                     │ click_target              │
                     │ type_text_target          │
                     │ select_target, if present │
                     └─────────────┬─────────────┘
                         use the matching target
                                   │
                    CLICK [7] ─────┤──→ browser
                TYPE_TEXT [3] ─────┘
                          ↓
                   small LLM → text → browser
```

Target questions are speculative. If the operation is `CLICK`, only `click_target` can execute: two decisions, **one network round trip**. Each target head lists only compatible elements, and native dropdown choices carry an observed element/option index.

Element indices now reuse observed DOM identities within the current document. They may be sparse:
inserting or hiding another control does not renumber surviving targets. Replacing a node gives it a new
identity, and navigation invalidates old decisions. Target heads refer to the full current element table
without repeating labels and values. The inspector shows added/changed/removed element counts and exports
their indices in `element_diff`; screenshot overlays use these same indices. Diffs are for inspection,
while every model request includes its complete currently offered element state.

`TYPESAFE_MAX_REQUEST_BYTES` defaults to **65,536 bytes** for the entire UTF-8 JSON decision request,
including instructions and target heads but excluding a visual-mode image asset. It is a byte ceiling, not a
token estimate. If needed, the builder
trims page text, oldest history, then complete element groups in document order. Request `state.context`
reports omissions, including the snapshot's existing 250-action/text limits. Incomplete context disables
model `DONE`; independent caller verification through `done_when` remains available. A fixed goal/URL and
minimum request that cannot fit stop before any model call or browser action.

**Safety rules**

- Every executed target resolves from an observed node, frame, tab, authorized file index, code-defined canvas region, or a point inside an observed visual region that hit-tests to it. Model output never becomes selectors, coordinates outside observed regions, shell commands, paths, or executable JavaScript.
- A pending `jev_choose` decision is pinned to its tab ID and URL; `jev_act` never resolves the current tab again.
- Text-helper output must parse as a small JSON object before typing.
- A browser mutation is never retried, and it is logged before its result is observed.
- There are no site-specific plans or hardcoded field values in the policy. Examples supply a goal and verify the outcome independently.

**Why it is fast**

- **One request per decision cycle.** Operation and target heads share the same observed state.
- **Screenshots only for pixels.** Jev reads structured state. A screenshot joins the request only in visual mode (see Screen fallback); the inspector opts into screenshots for display.
- **One browser call for each document snapshot.** Visible controls, names, values, and text are read atomically within that document. Upload authorization metadata is installed separately. Frame discovery, frame-owner guards, and child-document snapshots add protocol calls.
- **Validated targets.** A control is offered only if a click can land on it: its centre, a fragment of a wrapped link, or a point of a small grid must hit-test to the control itself. A control clipped by a scroll container or under a banner is not offered. Before input, clicks check the document, form values, target, and nearby context, then resolve current geometry and hit-test with the same function. A checkbox or radio styled away (clipped, transparent, off-screen) is clicked through its visible label. Typing stops if a page handler moves focus to another field. Date, time, and month inputs take ISO values, and the text helper is told the format.
- **Second votes for stopping.** A `DONE` below 0.7 confidence must be chosen twice in a row. A first `BLOCKED` waits for the page to change, then decides again, because half-loaded pages and opening menus are the usual cause. Three actions in a row without a proven page change stop the run, including when an observation failed.
- **Waits for useful state.** After typing into a combobox, wait up to 200 ms for suggestions. Other interactions wait until the DOM has been quiet for 50 ms and no finite animation runs (at least 32 ms, at most 400 ms), so a closing dialog does not produce a decision that goes stale. A script counts the page's own fetch/XHR requests in flight. After a click the settle also waits for short requests, still within 400 ms. `WAIT` returns once the page has changed, the DOM has been quiet for 100 ms, and the network has been idle for 200 ms. It returns after 500 ms if nothing changes and the network is idle. While requests are in flight it keeps waiting, up to 10 s. A page younger than 2.5 s must hold still for 100 ms (capped at 500 ms) before a decision.
- **Optional text prefetch.** With `JEV_TEXT_PREFETCH=1`, the text helper starts on the field the previous decision's `type_text_target` head predicted, in parallel with the TypeSafe request. The result is used only if the helper input is identical. It costs up to one extra helper call per decision, so it is off by default; leave it off for rate-limited free tiers.
- **Warm connections.** TLS/HTTP2 connections to TypeSafe and the text model open while the page loads.
- **Owned tabs keep rendering.** An owned tab opens in its own unfocused window, and focus emulation keeps it treated as focused. A background tab in the user's window can get no rendered frames, which leaves opening menus invisible. Chrome's visible tab is not switched.
- **Only visible text is sent.** Offscreen bodies and footers stay out of the model context.
- **Interrupted text requests are reused.** A generated value survives a stale-page retry only if the entire text-helper input is unchanged.

## Evidence and limits

[Phase 1 before/after measurements](docs/snapshot-context-benchmark.md) use four local Chrome fixtures,
30 samples each, and **zero paid model calls**. Complete request size falls 5.5–45.1%; the 45.1% stress case
also deliberately omits elements to fit the budget. All surviving observed targets retain their indices
after insertion, compared with none before. Snapshot latency does not improve consistently, and live
model policy quality and end-to-end agent speed have not been measured for the new compact heads.

In six alternating runs with identical models and settings, both versions passed **3/3**. Median task time went from **9.450 s → 7.092 s** (25% lower); median browser protocol calls went from **1,092 → 101**. That is three repeats of one task on one browser profile, not a general reliability benchmark.

The same policy opened the requested Wikipedia article in **2.798 s** and passed a local hotel search/filter task in **1.896 s**. Runs, failures, source hashes, and measurement boundaries are in [docs/performance.md](docs/performance.md). The skill's own small comparison, which shows Jev is *slower* on tiny tasks and wins on model input size, is in [references/benchmark.md](references/benchmark.md).

**Capabilities and boundaries.** Open shadow roots, same-origin and cross-origin frames, vertical nested
scroll areas, opener-related popup tabs, authorized file uploads, native DOM drag/drop, bounded canvas
position clicks, and screen clicks/typing inside observed canvases, frames, and plugins are supported. Frame
input is mapped through observed iframe owners, including axis-aligned scaling; rotated/skewed frame owners are
rejected. Closed shadow roots outside such regions, arbitrary keyboard widgets, directory uploads, and
cross-document drags are not supported. Drag endpoints require `draggable="true"` and an observed drop zone
(`ondrop`, `aria-dropeffect`, or `data-dropzone`); arbitrary JS-only drop zones are not inferred. Canvas grid
fallback offers nine labeled positions on a named canvas, not recognized visual objects. Screen operations
depend on TypeSafe's experimental image/Box support and send the viewport screenshot to TypeSafe (and, for
`VISUAL_TYPE`, to the text model); an animated region rarely stays pixel-identical, so its decisions go stale
and are re-chosen. They were exercised against real headless Chrome with code-constructed decisions, not
benchmarked with live model decisions.
Heavy pages can still lose context under the snapshot/request limits. Owned tabs share the existing
Chrome profile; only their opener-related popups are offered, never unrelated user tabs.

Pass `allowed_files=["/absolute/path/report.pdf"]` to `Agent`, `Agent.attach`, `jev_run`, or `jev_choose`
not paths; `accept` filters choices and is checked again before execution. Inputs with `multiple`
offer an explicit choice attaching every matching authorized file in one atomic step.
File inputs inside closed (display:none) dialogs are not offered. Attached file names appear as
element values so the model sees what is already selected. Verify the selected file and the
application's acknowledgement independently; selecting a file is not a completed submission.

Frame handling routes child browsing contexts through the daemon's existing connection, opening
no extra browser-level connections and avoiding Chrome's "Allow remote debugging" prompt. For
DrissionPage, tabs, network listeners, and out-of-process frames all share one browser WebSocket per
process. Frame controls appear in the inspector's element list; their local rectangles
are omitted from top-level screenshot overlays to prevent misaligned bounding boxes.

Run the local challenge with `uv run python tools/challenge_capabilities.py --repeats 3 --output results.json`.
The default exercises real browser mechanics with independent DOM readback and zero model requests;
it is not an agent-success benchmark. Add `--live` for real natural-language agent decisions and API
call accounting, including retries. Evidence: [offline](docs/capability-benchmark-offline.json) and
[live](docs/capability-benchmark-live.json), each recording source hashes and independent proofs.

### Compare Jev and Gemini Decisions

Set `TYPESAFE_API_KEY` and `JEV_GEMINI_API_KEY` in `.env`. Start an isolated Chrome
in a separate terminal (Linux example; choose an unused port):

```bash
google-chrome --headless --remote-debugging-port=9223 --user-data-dir="$(mktemp -d)" about:blank
```

```bash
BU_NAME=jev-bench-$$ BU_CDP_URL=http://127.0.0.1:9223 \
uv run python tools/challenge_capabilities.py --compare-gemini --repeats 2 \
  --cases same-origin-nested-frame,open-shadow --output artifacts/decision-comparison.json
```

This makes real API calls. `open-shadow` also needs `TEXT_MODEL_API_KEY` for the shared text helper.
Omit `--cases` for all agent-eligible fixtures. The paired runs alternate provider order and use the
same goals, observation format, browser execution, and independent DOM checks. Screenshots and
speculative text prefetch are off for both providers. Google uses `gemini-decision-1` through the
[Decisions API](https://aistudio.google.com/docs/decisions-api); it resolves single-option heads
locally rather than sending unsupported one-option questions. The report separates verified pass
rate, median decision latency, median time of passing runs, and actual decision/text POST attempts
(including retries). Raw per-decision usage is preserved where the provider reports it. Failed
cases still appear in the report and make the command exit nonzero.

## Repository layout

| Path | Job |
| --- | --- |
| [scripts/jev_ultrafast/agent.py](scripts/jev_ultrafast/agent.py) | The complete loop and text-helper handoff |
| [scripts/jev_ultrafast/snapshot.js](scripts/jev_ultrafast/snapshot.js) | Atomic DOM snapshot, indexed controls, freshness guards |
| [scripts/jev_ultrafast/browser.py](scripts/jev_ultrafast/browser.py) | Browser connection, current geometry, execution |
| [scripts/jev_ultrafast/drission.py](scripts/jev_ultrafast/drission.py) · [scripts/jev_drission.py](scripts/jev_drission.py) | DrissionPage transport, listener, and skill entry points |
| [scripts/jev_ultrafast/model.py](scripts/jev_ultrafast/model.py) | Dynamic operation/target heads and text generation |
| [scripts/jev_ultrafast/questions.py](scripts/jev_ultrafast/questions.py) | Model instructions |
| [scripts/jev_ultrafast/demo.py](scripts/jev_ultrafast/demo.py) | Local inspector |
| [SKILL.md](SKILL.md) · [scripts/jev_helpers.py](scripts/jev_helpers.py) | The agent skill and its entry points; `scripts/bench.py` is the benchmark, with [evals/](evals) and [references/](references) |
| [examples/](examples) | Runnable tasks (`run.py`, `flights.py`) |
| [tools/](tools) | Guard checks and measurement |
| [docs/](docs) | Design notes and measurements |

## Development

```bash
uv run ruff check .
uv run pytest
node --check scripts/jev_ultrafast/static/app.js
node --check scripts/jev_ultrafast/snapshot.js
uv build
uv run python tools/check_snapshot_context.py
```

CI runs lint, pytest, JavaScript syntax checks and builds on every push to `main` and on pull requests. Tests are offline and never call paid APIs. `uv run python tools/check_guards.py` and `tools/check_snapshot_context.py` check real controls in a local browser without model calls. `uv run python tools/benchmark_snapshot.py --output artifacts/snapshot-benchmark.json` measures local snapshots and intercepted request construction without paid calls. Live examples, `scripts/bench.py`, and the flight measurement and recording scripts make paid API calls. Raw traces stay ignored.

### Develop against local browser backend sources

Use the [Browser Harness `v0.1.13` checkout](https://github.com/browser-use/browser-harness/tree/v0.1.13)
at `vendor/browser-harness` and the [DrissionPage `4.1.1.4` source release](https://pypi.org/project/DrissionPage/4.1.1.4/#files)
at `vendor/DrissionPage`. Keep each upstream `LICENSE`. `vendor/` is local-only and is not shipped.
In particular, DrissionPage requires the copyright holder's authorization for commercial use.

To edit the backends' dependencies in the same environment, unpack these source releases
under `vendor/`, one directory per package:

| Source release | Local directory |
| --- | --- |
| [`cdp-use` 1.4.5](https://pypi.org/project/cdp-use/1.4.5/#files) | `vendor/cdp-use` |
| [`fetch-use` 0.4.0](https://pypi.org/project/fetch-use/0.4.0/#files) | `vendor/fetch-use` |
| [`DrissionGet` 1.2.1](https://pypi.org/project/DrissionGet/1.2.1/#files) | `vendor/DrissionGet` |
| [`DrissionRecord` 2.0.2](https://pypi.org/project/DrissionRecord/2.0.2/#files) | `vendor/DrissionRecord` |

```bash
export UV_PROJECT_ENVIRONMENT=vendor/.venv
uv sync --locked
uv pip install --python vendor/.venv/bin/python --only-binary drissionpage \
  -r scripts/requirements-drission.txt setuptools
uv pip install --python vendor/.venv/bin/python --no-build-isolation-package drissionpage \
  -e ./vendor/browser-harness -e ./vendor/DrissionPage
```

If you also unpacked the four dependencies above, install those editables after the backend
setup:

```bash
uv pip install --python vendor/.venv/bin/python \
  --no-build-isolation-package drissionget --no-build-isolation-package drissionrecord \
  -e ./vendor/cdp-use -e ./vendor/fetch-use -e ./vendor/DrissionGet -e ./vendor/DrissionRecord
```

The Drission packages' build scripts import runtime dependencies, so the first install
populates them before the editable builds. Start Jev with `uv run --no-sync jev` to preserve the
editable installs. Unset `UV_PROJECT_ENVIRONMENT` to return to the normal locked environment. The skill's
published dependency pins are unchanged.

The local Browser Harness checkout has the telemetry sender removed. The release archive and
locked environment still use the upstream package; disable its CLI telemetry with `BH_TELEMETRY=0`.

---

[Browser Use](https://github.com/browser-use/browser-use) · [Browser Harness](https://github.com/browser-use/browser-harness) · [TypeSafe speculative fan-out](https://docs.typesafe.ai/patterns/fan-out)
