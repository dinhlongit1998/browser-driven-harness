# Browser Driven Harness

Give an agent a browser goal. [TypeSafe Jev](https://docs.typesafe.ai/introduction) reads an indexed table of visible controls and selects the next operation and target in one decision request. A separate text model generates field values only when needed by default.

The project ships a Python library (`jev_ultrafast`), the `browser-driven-harness` agent skill, and a local inspector (`jev`). [Browser Harness](https://github.com/browser-use/browser-harness) is the default Chrome backend; [DrissionPage](https://github.com/g1879/DrissionPage) is an optional alternative. Both use the same Jev decision loop. Gemini Decisions is an opt-in benchmark comparison, **not a runtime requirement**.

Based on [browser-use/jev-ultrafast](https://github.com/browser-use/jev-ultrafast) (MIT, © Browser Use). See [LICENSE](LICENSE).

![Architecture: entry points, shared agent loop, browser backends, and outcome verification](docs/jev-architecture.png)

- [Quick start](#quick-start)
- [Use the skill in OMP](#use-the-skill-in-omp)
- [Use it as a Python library](#use-it-as-a-python-library)
- [How it works](#how-it-works)
- [Privacy and network access](#privacy-and-network-access)
- [Benchmarks](#benchmarks)
- [Development](#development)

## Quick start

Requirements: Python 3.12+, `uv`, and Chrome with DevTools access. You do not need DrissionPage, Node.js, or a `vendor/` directory to run the inspector.

```bash
git clone https://github.com/dinhlongit1998/browser-driven-harness.git
cd browser-driven-harness
uv sync --locked
[ -e .env ] || cp .env.example .env
```

Set `TYPESAFE_API_KEY` in `.env` for live decisions. `TYPESAFE_MODEL` defaults to `jev-latest`. Tasks that type also need `TEXT_MODEL_API_KEY` and a compatible text model. [.env.example](.env.example) shows Google AI Studio as one option, not a requirement; `TEXT_MODEL_BASE_URL` and `TEXT_MODEL` let you use another OpenAI-compatible endpoint. Leave `JEV_GEMINI_API_KEY` unset unless you want the Gemini Decisions comparison.

```bash
uv run --locked jev
```

Open **http://127.0.0.1:8766**. For a local fixture, select **Reading room** or **Travel planner**, then **Start demo**. **Choose next** shows the decision before executing it; **Run automatically** runs the loop. The fixture is local, but live decisions still call TypeSafe. If Chrome does not connect, run `BH_TELEMETRY=0 uv run --locked browser-harness --doctor` and approve Chrome's debugging prompt if it appears.

## Use the skill in OMP

OMP can load `browser-driven-harness` from `~/.omp/agent/skills/browser-driven-harness`. If that entry links to this checkout, OMP reads the linked skill files; it does not automatically use `vendor/.venv`. For a fresh copy-based install from the repo root:

```bash
dest="$HOME/.omp/agent/skills/browser-driven-harness"
mkdir -p "$(dirname "$dest")"
mkdir "$dest" && cp -r SKILL.md scripts references evals "$dest/"
```

The command leaves an existing installation or link alone. The copied skill does not need a repo checkout, `vendor/`, or the project virtual environment. See [SKILL.md](SKILL.md) for agent instructions, tab handling, and supported operations. To run the same helper directly from the repo root:

```bash
BH_TELEMETRY=0 uv run --no-project --with-requirements scripts/requirements.txt browser-harness <<'PY'
import sys
sys.path.insert(0, "scripts")
from jev_helpers import jev_run

new_tab("https://en.wikipedia.org/wiki/Main_Page")
print(jev_run("Open the article about Gödel's incompleteness theorems."))
PY
```

| Helper | Contract |
| --- | --- |
| `jev_run(goal, …)` | Run on the selected tab or pass `url=` for an owned window. Returns status, actions, and model-call counts. `done_when(page)` can stop the run on an independently verified result. |
| `jev_choose(goal, …)` / `jev_act()` | Choose without input, then consume the pinned decision at most once. A stale tab, document, or target is rejected before input. |
| `jev_cancel()` | Discard the pending decision without input. |
| `jev_snapshot(diff=False, …)` | Read elements and visible text without model calls, screenshots, or input. `diff=True` compares to the previous snapshot in the same process; tab, document, or scope changes return a full snapshot. |
| `jev_domain_skills(url=None)` | Browser Harness only: list the domain playbooks installed in its workspace without navigation. |

Use `tab_id=` and `expected_url=` to pin an existing tab. For dense pages, pass `scope_selector=` to restrict a helper to one rendered subtree. Scope is a context filter, not a privacy boundary; scoped runs do not offer document scrolling, frame traversal, popup switching, or screen fallback.

For forms, `JEV_TEXT_PREFETCH=1` lets the text helper run alongside the decision request.
It can try a single empty field on the first observation or an empty field predicted on the previous step.
This is off by default: even an unused guess sends field context to the text service and can cost a request.
Only an exact match of target and helper input can use the result.

For Vietnamese research on Chinese monetization models, install the [China market playbook](domain-skills/x/china-market.md)
in the Browser Harness workspace as described there. It covers public X, Xiaohongshu, Douyin, V2EX and Zhihu
sources, separates reported sales from profit, and produces a ranked report and a local profile shortlist.

### Use DrissionPage instead

Use `jev_drission` instead of `jev_helpers` and install [the separate requirements](scripts/requirements-drission.txt). This example runs without Browser Harness:

```bash
uv run --no-project --with-requirements scripts/requirements-drission.txt python - <<'PY'
import sys
sys.path.insert(0, "scripts")
from jev_drission import jev_run

print(jev_run("Open the article about Gödel's incompleteness theorems.",
              url="https://en.wikipedia.org/wiki/Main_Page"))
PY
```

DrissionPage is pinned to `4.1.1.4` because [the transport adapter](scripts/jev_ultrafast/drission_transport.py) uses its internals. It connects to Chrome on port 9222 by default, or accepts `address=` for an explicit CDP endpoint. Tabs, frames, and listeners share one browser WebSocket per process. Check the [DrissionPage release terms](https://pypi.org/project/DrissionPage/4.1.1.4/): commercial use requires the copyright holder's authorization. The source is not bundled here.

## Use it as a Python library

`Agent` uses Browser Harness. In a script run with `uv run --locked --env-file .env python your_script.py`:

```python
from urllib.parse import unquote, urlsplit

from jev_ultrafast import Agent


def opened_article(page):
    url = urlsplit(page["url"])
    return (
        url.hostname == "en.wikipedia.org"
        and unquote(url.path) == "/wiki/Gödel's_incompleteness_theorems"
    )


with Agent(
    "https://en.wikipedia.org/wiki/Main_Page",
    "Open the article about Gödel's incompleteness theorems.",
    done_when=opened_article,
) as agent:
    for state in agent.run():
        print(state["elapsed_ms"], state["status"])
```

`DONE` without an independent check is a model claim, not proof. Use `done_when` for a condition you can read from the observed page, or verify directly after input. When the outcome depends on a network response, arm `ResponseCapture` (Browser Harness) or `tab.listen` (DrissionPage) **before** the action and check the completed business response. [SKILL.md](SKILL.md#verify-the-outcome) covers both listeners and their limits. [examples/run.py](examples/run.py) accepts an arbitrary URL and goal; [examples/flights.py](examples/flights.py) is a historical measurement with a fixed September 2026 departure, not a current quick-start task.

## How it works

1. **Observe.** Read visible text, values, states, and supported controls. Element IDs stay stable while their nodes survive in the current document. The inspector and `jev_snapshot(diff=True)` can show changes; the model still receives the current offered state.
2. **Choose.** Ask TypeSafe for the operation and operation-specific targets in one call. Only the selected operation's target is used. The model does not supply selectors, arbitrary file paths, or executable JavaScript. `TYPESAFE_MAX_REQUEST_BYTES` defaults to 65,536 bytes for the JSON request excluding screenshot assets. If the context is trimmed, model `DONE` is not offered.
3. **Act.** Check freshness, target geometry, and hit-testing before input. `TYPE_TEXT` uses the configured text helper. An executed browser mutation is not retried when its outcome is uncertain.

**Supported:** native controls, open shadow roots, same- and cross-origin frames, vertical nested scrolling, opener-related popups, authorized uploads, declared drag/drop targets, and bounded canvas clicks. Uploads require an explicit `allowed_files` list; the model selects an observed file index, not a path. Owned windows may share the Chrome profile, but unrelated user tabs are not offered as popup targets.

**Experimental screen fallback:** when the DOM route cannot progress and a canvas, frame, or plugin region is visible, Jev may send a viewport JPEG to TypeSafe for a Box decision. Its center must hit the observed region and the screenshot must still match before input. `VISUAL_TYPE` can also send the image to the text helper; visual readback is not DOM proof. Animation can make the screenshot stale. Set `JEV_VISUAL_FALLBACK=0` to keep browser screenshots out of model requests.

Closed shadow roots outside visual regions, arbitrary keyboard widgets, directory uploads, rotated or skewed iframe owners, and drags across documents are not supported. On heavy pages, the snapshot or request budget may omit controls; use a verified scope or manual control instead of repeating a blocked run.

On dense pages Jev prioritizes observed control groups that match the goal when the action list or request exceeds its budget. IDs still refer to the observed nodes; matching a label is not proof of success, and an omitted control may still require a narrower scope. For search forms, a field readback verifies typing, not that the query was applied. When the caller knows the required result, use `done_when` to check the actual receipt or applied-filter summary.

## Privacy and network access

- **Browser Harness CLI:** the pinned upstream release has opt-out telemetry that can include script input, stdout, and action summaries. Set `BH_TELEMETRY=0` **before launching that CLI**, as in the examples. The editable Browser Harness copy in the local development setup has the sender removed. That patch is local; a fresh upstream checkout or `uv sync` does not carry it.
- **Live model data:** TypeSafe receives the goal, offered page context, and relevant action history. The text service receives selected field context when asked to generate a value. Visual fallback can also send screenshots. These model requests are not telemetry; use a data policy appropriate to the page and provider.
- **Local files:** `.env`, `artifacts/`, and `vendor/` are excluded from Git. Inspector state is served on loopback, and exported traces and recordings stay local unless you share them. Treat traces as sensitive because they can contain page content and typed values.
- **Other network traffic:** Chrome still loads the pages you visit, and the inspector can fetch its Inter font. Browser Use Cloud and the Fetch service are separate from the local CDP path. Copying source does not make Jev or Chrome offline.

## Benchmarks

[Historical performance runs](docs/performance.md), the [window-rendering comparison](docs/window-fix-measurement.json), and the [snapshot-context benchmark](docs/snapshot-context-benchmark.md) record their own revisions and measurement boundaries. They are not performance guarantees for the current checkout. The [offline](docs/capability-benchmark-offline.json) and [live](docs/capability-benchmark-live.json) capability reports contain their source hashes and independent proof fields.

The [browser-operation improvement results](docs/browser-operation-improvements.md) compare this revision with `33fb131` on form completion, dense pages and the visual fallback, and list what did not improve.

For a repeatable run, start a **separate** headless Chrome profile (Linux example; select an unused port):

```bash
google-chrome --headless --remote-debugging-port=9223 --user-data-dir="$(mktemp -d)" about:blank
```

In another terminal, point a dedicated Browser Harness daemon at that instance. The default benchmark mode checks browser mechanics and independently reads the final DOM; it makes no model calls and does not measure agent accuracy.

```bash
export BU_NAME=jev-bench-$$ BU_CDP_URL=http://127.0.0.1:9223
uv run --locked python tools/challenge_capabilities.py \
  --cases semantic-canvas,open-shadow --output artifacts/capabilities-offline.json
```

Add `--live` to use the normal Jev agent on the fixtures. For the opt-in comparison, set `TYPESAFE_API_KEY`, `JEV_GEMINI_API_KEY`, and (for `open-shadow`) `TEXT_MODEL_API_KEY` in `.env`:

```bash
uv run --locked python tools/challenge_capabilities.py --compare-gemini --repeats 2 \
  --cases semantic-canvas,open-shadow --output artifacts/decision-comparison.json
```

The comparison makes live API calls. It alternates provider order, uses the same browser executor and text helper, and scores the result via independent DOM readback. It reports pass counts, median decision latency, median time for passing runs, and HTTP POST attempts including retries. Both providers run **DOM-only** here: the [Gemini Decisions API](https://aistudio.google.com/docs/decisions-api) comparison does not test Jev's image Box fallback. Failed cases are included in the report and cause a nonzero exit.

The capability report includes cumulative per-case times for observation, settling, guarded input, request construction and HTTP POSTs, alongside setup and independent verification. These timings overlap; do not add them to obtain wall time. To measure local observation without a model, run `uv run --locked python tools/benchmark_snapshot.py --measure-settle --output artifacts/snapshot.json` against the isolated browser above.

For browser action latency, run `uv run --locked python tools/benchmark_actions.py --output artifacts/actions.json`
with the same isolated Chrome. It measures freshness, observation, and guarded clicks and fills through the
next observation on small and dense pages. Each input is checked against the actual page outside the timer;
the benchmark makes no model calls.

Use `--live --verified-stop` to measure workflows with a known completion condition. The agent uses the
fixture's outcome check as `done_when` after actions, then the runner reads the outcome again. Report these
runs separately from autonomous `--live` decisions. Both modes disable speculative text for call accounting.

## Development

| Area | Entry point |
| --- | --- |
| Decision loop and model clients | [`agent.py`](scripts/jev_ultrafast/agent.py), [`model.py`](scripts/jev_ultrafast/model.py), [`context.py`](scripts/jev_ultrafast/context.py) |
| Browser snapshots and guarded input | [`snapshot.js`](scripts/jev_ultrafast/snapshot.js), [`browser.py`](scripts/jev_ultrafast/browser.py) |
| Library, skill, and inspector | [`SKILL.md`](SKILL.md), [`scripts/jev_helpers.py`](scripts/jev_helpers.py), [`demo.py`](scripts/jev_ultrafast/demo.py) |
| Verification and measurements | [`tests/`](tests/), [`tools/`](tools/), [`docs/`](docs/) |

The [CI workflow](.github/workflows/ci.yml) checks lint, offline tests, JavaScript syntax, packaging, and standalone skill imports. Locally:

```bash
uv run --locked ruff check .
uv run --locked pytest
node --check scripts/jev_ultrafast/static/app.js
node --check scripts/jev_ultrafast/snapshot.js
uv build
```

`tools/check_guards.py` and `tools/check_snapshot_context.py` use real local browser controls without model calls. The Python test suite does not call paid APIs.

### Edit the local backend sources

The six editable sources are a local developer setup, not dependencies downloaded by normal `uv sync`. Keep each upstream license intact. Use these versions to match the tested setup:

| Source | Local directory |
| --- | --- |
| [Browser Harness `v0.1.13`](https://github.com/browser-use/browser-harness/tree/v0.1.13) | `vendor/browser-harness` |
| [cdp-use `1.4.5`](https://pypi.org/project/cdp-use/1.4.5/#files) | `vendor/cdp-use` |
| [fetch-use `0.4.0`](https://pypi.org/project/fetch-use/0.4.0/#files) | `vendor/fetch-use` |
| [DrissionPage `4.1.1.4`](https://pypi.org/project/DrissionPage/4.1.1.4/#files) | `vendor/DrissionPage` |
| [DrissionGet `1.2.1`](https://pypi.org/project/DrissionGet/1.2.1/#files) | `vendor/DrissionGet` |
| [DrissionRecord `2.0.2`](https://pypi.org/project/DrissionRecord/2.0.2/#files) | `vendor/DrissionRecord` |

Clone the Browser Harness tag and unpack the other source releases into the listed paths. Third-party libraries such as `httpx`, `websockets`, `Pillow`, and `lxml` are still installed as packages. Set up the separate environment after all six directories exist:

```bash
export UV_PROJECT_ENVIRONMENT=vendor/.venv
uv sync --locked
uv pip install --python vendor/.venv/bin/python --only-binary drissionpage \
  -r scripts/requirements-drission.txt setuptools
uv pip install --python vendor/.venv/bin/python --no-build-isolation-package drissionpage \
  -e ./vendor/browser-harness -e ./vendor/DrissionPage
uv pip install --python vendor/.venv/bin/python \
  --no-build-isolation-package drissionget --no-build-isolation-package drissionrecord \
  -e ./vendor/cdp-use -e ./vendor/fetch-use -e ./vendor/DrissionGet -e ./vendor/DrissionRecord
uv run --no-sync jev
```

The initial wheel install provides the dependencies imported by the Drission build scripts. Use `--no-sync` after installing editables so `uv` does not replace them with the locked packages. Unset `UV_PROJECT_ENVIRONMENT` to return to the normal environment. Neither the skill requirements nor the published lockfile depend on `vendor/`.
