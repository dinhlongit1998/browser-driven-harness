# Browser Driven Harness

Drive Chrome from one natural-language goal. Each step, [TypeSafe Jev](https://docs.typesafe.ai/introduction) reads an indexed table of the visible controls and picks the next operation and its target in **one** decision request. A separate text model writes field values, and by default it is called only when a field needs text.

The project ships:

- `jev_ultrafast`, a Python library;
- `browser-driven-harness`, an agent skill for OMP;
- `jev`, a local inspector for watching and stepping through decisions.

[Browser Harness](https://github.com/browser-use/browser-harness) is the default Chrome backend. [DrissionPage](https://github.com/g1879/DrissionPage) is an optional alternative. Both run the same Jev decision loop. Gemini Decisions is an opt-in benchmark comparison, **not a runtime requirement**.

Based on [browser-use/jev-ultrafast](https://github.com/browser-use/jev-ultrafast) (MIT, © Browser Use). See [LICENSE](LICENSE).

![Architecture: entry points, shared agent loop, browser backends, and outcome verification](docs/jev-architecture.png)

## Why use it

- **One model call per step.** A single request chooses both the operation and its target. The text helper runs only for `TYPE_TEXT`. A `done_when` check can end a run without asking the model whether it is finished.
- **The model cannot run arbitrary code.** It picks from observed elements and supported operations. It never emits selectors, file paths, or JavaScript.
- **Guarded input.** Before any input, the harness checks that the page is fresh, measures target geometry, and hit-tests the target. A browser mutation whose outcome is uncertain is never retried.
- **Outcomes are verified, not claimed.** A model `DONE` is a claim. `done_when` or a captured network response is the proof.
- **Handles hard pages:** open shadow roots, frames, nested scrolling, popups, authorized uploads, drag/drop, canvas, plus an experimental screenshot fallback.

## Contents

- [Quick start](#quick-start)
- [Use the skill in OMP](#use-the-skill-in-omp)
- [Use it as a Python library](#use-it-as-a-python-library)
- [How it works](#how-it-works)
- [Privacy and network access](#privacy-and-network-access)
- [Benchmarks](#benchmarks)
- [Development](#development)

## Quick start

Requirements: Python 3.12+, `uv`, and Chrome with DevTools access. The inspector does not need DrissionPage, Node.js, or a `vendor/` directory.

```bash
git clone https://github.com/dinhlongit1998/browser-driven-harness.git
cd browser-driven-harness
uv sync --locked
[ -e .env ] || cp .env.example .env
```

Configure `.env`:

| Variable | Needed for |
| --- | --- |
| `TYPESAFE_API_KEY` | Live decisions. `TYPESAFE_MODEL` defaults to `jev-latest`. |
| `TEXT_MODEL_API_KEY` | Tasks that type. Set `TEXT_MODEL_BASE_URL` and `TEXT_MODEL` to use any OpenAI-compatible endpoint. [.env.example](.env.example) shows Google AI Studio as one option. |
| `JEV_GEMINI_API_KEY` | Only the Gemini Decisions comparison. Leave it unset otherwise. |

Start the inspector:

```bash
uv run --locked jev
```

Open **http://127.0.0.1:8766** and select **Reading room** or **Travel planner**, then **Start demo**. **Choose next** shows a decision before running it. **Run automatically** runs the whole loop. The fixture pages are local, but live decisions still call TypeSafe.

If Chrome does not connect, run `BH_TELEMETRY=0 uv run --locked browser-harness --doctor`. Approve Chrome's debugging prompt if one appears.

## Use the skill in OMP

OMP loads `browser-driven-harness` from `~/.omp/agent/skills/browser-driven-harness`. If that entry is a link to this checkout, OMP reads the linked skill files, but it does not automatically use `vendor/.venv`. For a fresh, copy-based install from the repo root:

```bash
dest="$HOME/.omp/agent/skills/browser-driven-harness"
mkdir -p "$(dirname "$dest")"
mkdir "$dest" && cp -r SKILL.md scripts references evals "$dest/"
```

The command does not touch an existing install or link. The copied skill runs without a repo checkout, `vendor/`, or the project virtual environment. [SKILL.md](SKILL.md) covers agent instructions, tab handling, and supported operations.

To run the same helper directly from the repo root:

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
| `jev_run(goal, …)` | Run on the selected tab, or pass `url=` for an owned window. Returns status, actions, and model-call counts. `done_when(page)` stops the run once a result is independently verified. |
| `jev_choose(goal, …)` / `jev_act()` | Choose without input, then use the pinned decision at most once. A stale tab, document, or target is rejected before input. |
| `jev_cancel()` | Discard the pending decision without input. |
| `jev_snapshot(diff=False, …)` | Read elements and visible text without model calls, screenshots, or input. `diff=True` compares with the previous snapshot in the same process; a changed tab, document, or scope returns a full snapshot. |
| `jev_domain_skills(url=None)` | Browser Harness only: list the domain playbooks installed in its workspace, without navigating. |

### Options

- **Pin a tab:** pass `tab_id=` and `expected_url=`.
- **Dense pages:** pass `scope_selector=` to restrict a helper to one rendered subtree. Scope filters context; it is not a privacy boundary. Scoped runs do not offer document scrolling, frame traversal, popup switching, or the screen fallback.
- **Text prefetch for forms:** `JEV_TEXT_PREFETCH=1` runs the text helper alongside the decision request. It can guess a single empty field on the first observation, or the empty field predicted at the previous step. Only an exact match of target and helper input can use the result. It is off by default because even an unused guess sends field context to the text service and can cost a request.

### Domain playbooks

[`domain-skills/`](domain-skills/) holds site-specific playbooks for the Browser Harness workspace. For example, the [China market playbook](domain-skills/x/china-market.md) supports Vietnamese research on Chinese monetization models. It covers public X, Xiaohongshu, Douyin, V2EX, and Zhihu sources, separates reported sales from profit, and produces a ranked report and a local profile shortlist. Install it as that file describes.

### Use DrissionPage instead

Use `jev_drission` instead of `jev_helpers` and install [its separate requirements](scripts/requirements-drission.txt). This example runs without Browser Harness:

```bash
uv run --no-project --with-requirements scripts/requirements-drission.txt python - <<'PY'
import sys
sys.path.insert(0, "scripts")
from jev_drission import jev_run

print(jev_run("Open the article about Gödel's incompleteness theorems.",
              url="https://en.wikipedia.org/wiki/Main_Page"))
PY
```

DrissionPage is pinned to `4.1.1.4` because [the transport adapter](scripts/jev_ultrafast/drission_transport.py) relies on its internals. It connects to Chrome on port 9222 by default; pass `address=` for an explicit CDP endpoint. All tabs, frames, and listeners in a process share one browser WebSocket. Check the [DrissionPage release terms](https://pypi.org/project/DrissionPage/4.1.1.4/): commercial use requires the copyright holder's authorization. Its source is not bundled here.

## Use it as a Python library

`Agent` uses Browser Harness. Run your script with `uv run --locked --env-file .env python your_script.py`:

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

Without an independent check, `DONE` is only the model's claim. Use `done_when` for any condition you can read from the observed page, or verify the result directly after input. If the outcome depends on a network response, arm `ResponseCapture` (Browser Harness) or `tab.listen` (DrissionPage) **before** the action, then check the completed business response. [SKILL.md](SKILL.md#verify-the-outcome) covers both listeners and their limits.

[examples/run.py](examples/run.py) accepts any URL and goal. [examples/flights.py](examples/flights.py) is a historical measurement with a fixed September 2026 departure, not a current quick-start task.

## How it works

1. **Observe.** Read visible text, values, states, and supported controls. Element IDs stay stable for as long as their nodes survive in the current document. The inspector and `jev_snapshot(diff=True)` can show what changed, but the model always receives the current state.
2. **Choose.** Ask TypeSafe for the operation and operation-specific targets in one call, and use only the selected operation's target. The model never supplies selectors, arbitrary file paths, or executable JavaScript. `TYPESAFE_MAX_REQUEST_BYTES` limits the JSON request (screenshot assets excluded) and defaults to 65,536 bytes. If the context is trimmed to fit, model `DONE` is not offered.
3. **Act.** Check freshness, target geometry, and hit-testing before input. `TYPE_TEXT` uses the configured text helper. A browser mutation is not retried when its outcome is uncertain.

### Supported

- Native controls, open shadow roots, and same- and cross-origin frames.
- Vertical nested scrolling and opener-related popups. Owned windows may share the Chrome profile, but unrelated user tabs are never offered as popup targets.
- Uploads from an explicit `allowed_files` list. The model selects an observed file index, never a path.
- Declared drag/drop targets and bounded canvas clicks.
- Dense pages: when the action list or request exceeds its budget, Jev keeps the observed control groups that match the goal. IDs still refer to observed nodes. A matching label is not proof of success, and an omitted control may still need a narrower scope.

### Experimental screen fallback

If the DOM route cannot make progress and a canvas, frame, or plugin region is visible, Jev may send a viewport JPEG to TypeSafe for a Box decision. Input happens only if the box center hits the observed region and the screenshot still matches. `VISUAL_TYPE` can also send the image to the text helper. Reading text back from the screen is not DOM proof, and animation can make the screenshot stale. Set `JEV_VISUAL_FALLBACK=0` to keep screenshots out of model requests.

### Not supported

Closed shadow roots outside visual regions, arbitrary keyboard widgets, directory uploads, rotated or skewed iframe owners, and drags between documents. On heavy pages the snapshot or request budget may leave out controls. Use a verified scope or manual control rather than repeating a blocked run.

For search forms, reading the field back proves the text was typed, not that the query was applied. When the caller knows the required result, use `done_when` to check the actual receipt or applied-filter summary.

## Privacy and network access

- **Browser Harness CLI:** the pinned upstream release has opt-out telemetry that can include script input, stdout, and action summaries. Set `BH_TELEMETRY=0` **before launching that CLI**, as the examples do. The editable Browser Harness copy in the local development setup has the sender removed. That patch is local only: a fresh upstream checkout or `uv sync` does not include it.
- **Live model data:** TypeSafe receives the goal, the page context it is offered, and relevant action history. When asked to generate a value, the text service receives the selected field's context. The visual fallback can also send screenshots. These model requests are not telemetry; choose a data policy that suits the page and the provider.
- **Local files:** `.env`, `artifacts/`, and `vendor/` are excluded from Git. Inspector state is served only on loopback. Exported traces and recordings stay local unless you share them; treat them as sensitive, because they can contain page content and typed values.
- **Other network traffic:** Chrome still loads the pages you visit, and the inspector can fetch its Inter font. Browser Use Cloud and the Fetch service are separate from the local CDP path. Copying the source does not make Jev or Chrome work offline.

## Benchmarks

Each of these reports records its own revision and measurement boundaries: the [historical performance runs](docs/performance.md), the [window-rendering comparison](docs/window-fix-measurement.json), and the [snapshot-context benchmark](docs/snapshot-context-benchmark.md). None of them guarantees performance for the current checkout. The [offline](docs/capability-benchmark-offline.json) and [live](docs/capability-benchmark-live.json) capability reports include their source hashes and independent proof fields.

The [browser-operation improvement results](docs/browser-operation-improvements.md) compare form completion, dense pages, and the visual fallback against `33fb131`, and list what did not improve. [A Vietnamese article](docs/jev-browser-agent-speed.vi.md) explains where the model calls go and how verified stops remove some of them.

### Run them yourself

For a repeatable run, start a **separate** headless Chrome profile (Linux example; pick an unused port):

```bash
google-chrome --headless --remote-debugging-port=9223 --user-data-dir="$(mktemp -d)" about:blank
```

In another terminal, point a dedicated Browser Harness daemon at that instance. The default mode checks browser mechanics and reads the final DOM independently. It makes no model calls, so it does not measure agent accuracy.

```bash
export BU_NAME=jev-bench-$$ BU_CDP_URL=http://127.0.0.1:9223
uv run --locked python tools/challenge_capabilities.py \
  --cases semantic-canvas,open-shadow --output artifacts/capabilities-offline.json
```

Add `--live` to run the normal Jev agent on the fixtures. For the opt-in comparison, set `TYPESAFE_API_KEY`, `JEV_GEMINI_API_KEY`, and (for `open-shadow`) `TEXT_MODEL_API_KEY` in `.env`:

```bash
uv run --locked python tools/challenge_capabilities.py --compare-gemini --repeats 2 \
  --cases semantic-canvas,open-shadow --output artifacts/decision-comparison.json
```

The comparison makes live API calls. It alternates which provider goes first, gives both the same browser executor and text helper, and scores each result by reading the DOM back independently. It reports pass counts, median decision latency, median time for passing runs, and HTTP POST attempts including retries. Both providers run **DOM-only**: the [Gemini Decisions API](https://aistudio.google.com/docs/decisions-api) comparison does not test Jev's image Box fallback. Failed cases are included in the report and make the command exit nonzero.

The capability report also gives cumulative per-case times for observation, settling, guarded input, request construction, and HTTP POSTs, alongside setup and independent verification. These timings overlap, so do not add them up to get wall time.

Model-free measurements against the same isolated Chrome:

- **Observation:** `uv run --locked python tools/benchmark_snapshot.py --measure-settle --output artifacts/snapshot.json`
- **Action latency:** `uv run --locked python tools/benchmark_actions.py --output artifacts/actions.json` measures freshness checks, observation, and guarded clicks and fills (each timed through the next observation) on small and dense pages. Every input is checked against the actual page outside the timer.

Use `--live --verified-stop` to measure workflows that have a known completion condition. After each action, the agent uses the fixture's outcome check as `done_when`, and the runner reads the outcome again at the end. Report these runs separately from autonomous `--live` decisions. Both modes turn off speculative text so that model calls are counted accurately.

## Development

| Area | Entry point |
| --- | --- |
| Decision loop and model clients | [`agent.py`](scripts/jev_ultrafast/agent.py), [`model.py`](scripts/jev_ultrafast/model.py), [`context.py`](scripts/jev_ultrafast/context.py) |
| Browser snapshots and guarded input | [`snapshot.js`](scripts/jev_ultrafast/snapshot.js), [`browser.py`](scripts/jev_ultrafast/browser.py) |
| Library, skill, and inspector | [`SKILL.md`](SKILL.md), [`scripts/jev_helpers.py`](scripts/jev_helpers.py), [`demo.py`](scripts/jev_ultrafast/demo.py) |
| Verification and measurements | [`tests/`](tests/), [`tools/`](tools/), [`docs/`](docs/) |

The [CI workflow](.github/workflows/ci.yml) checks lint, offline tests, JavaScript syntax, packaging, and standalone skill imports. To run the same checks locally:

```bash
uv run --locked ruff check .
uv run --locked pytest
node --check scripts/jev_ultrafast/static/app.js
node --check scripts/jev_ultrafast/snapshot.js
uv build
```

`tools/check_guards.py` and `tools/check_snapshot_context.py` exercise real local browser controls without model calls. The Python test suite never calls paid APIs.

### Edit the local backend sources

The six editable sources below are a local developer setup. A normal `uv sync` does not download them. Keep each upstream license intact, and use these versions to match the tested setup:

| Source | Local directory |
| --- | --- |
| [Browser Harness `v0.1.13`](https://github.com/browser-use/browser-harness/tree/v0.1.13) | `vendor/browser-harness` |
| [cdp-use `1.4.5`](https://pypi.org/project/cdp-use/1.4.5/#files) | `vendor/cdp-use` |
| [fetch-use `0.4.0`](https://pypi.org/project/fetch-use/0.4.0/#files) | `vendor/fetch-use` |
| [DrissionPage `4.1.1.4`](https://pypi.org/project/DrissionPage/4.1.1.4/#files) | `vendor/DrissionPage` |
| [DrissionGet `1.2.1`](https://pypi.org/project/DrissionGet/1.2.1/#files) | `vendor/DrissionGet` |
| [DrissionRecord `2.0.2`](https://pypi.org/project/DrissionRecord/2.0.2/#files) | `vendor/DrissionRecord` |

Clone the Browser Harness tag and unpack the other source releases into the listed paths. Third-party libraries such as `httpx`, `websockets`, `Pillow`, and `lxml` are still installed as packages. Once all six directories exist, set up the separate environment:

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

The first wheel install provides the dependencies that the Drission build scripts import. After installing the editables, use `--no-sync` so `uv` does not replace them with the locked packages. Unset `UV_PROJECT_ENVIRONMENT` to return to the normal environment. Neither the skill requirements nor the published lockfile depend on `vendor/`.
