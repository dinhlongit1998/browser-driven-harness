# Browser-operation improvements: measured results

Baseline: commit `33fb131`. After: that commit plus the working-tree changes in this revision.
Every run used an isolated headless Chrome and TypeSafe Jev as the decision provider. Raw records are in
[`evidence/browser-operation-improvements/`](evidence/browser-operation-improvements/). Success is always read back
from the page, never from a model's `DONE`.

## What changed

| Area | Change |
| --- | --- |
| Form completion | The snapshot labels native form owners and submit controls, and reports edit and submit events the page actually raised (`edited; no submit observed since edit`). Nothing submits automatically. |
| Dense pages | Over the 250-action or request-byte cutoff, whole observed control groups are ranked by whole-word overlap with the goal. IDs stay the observed IDs; the goal never enters page JavaScript. Any omission still withholds `DONE`. |
| Visual fallback | A screenshot goes into a request only when that request's snapshot has eligible visual regions. Before: once escalated, every later request carried the image. |
| Observation cost | `observe` memoizes per-scope text within one read and hit-tests the centre point first. The full pre-input guard, geometry and hit-test are unchanged. |

## Results

| Check | Baseline | After | Evidence |
| --- | --- | --- | --- |
| Travel hotel goal, model decides `DONE`, DOM-verified | 0/5 (false `DONE`, filter never submitted) | 11/11: 10 label/position variants submitted exactly once, plus an auto-apply form with 0 submits | `travel.jsonl` |
| Original fixtures, Jev, Browser Harness | 7/9 | 9/9 | `harness-jev.jsonl` |
| Original fixtures, Jev, DrissionPage | 7/9 | 9/9 | `drission-jev.jsonl` |
| Dense page, unscoped, Harness | blocked, 13 calls, 14.1 s, 488,696 B | done, 1 call, 781 ms, 37,721 B | `harness-jev.jsonl` |
| Dense page, unscoped, Drission | blocked, 3 calls, 3.2 s, 111,450 B | done, 1 call, 1,122 ms, 37,721 B | `drission-jev.jsonl` |
| Visual transition | image sent after regions disappeared | request 1 with image and one region, request 2 without; ends `Confirmation received` | `visual.log` |
| Capability, offline | 10/10 | 30/30 (3 repeats) | `capability-benchmark-offline.json` |
| Capability, live agent | 9/9, 30 decision POST | 27/27, 95 model calls, 3 text calls | `capability-benchmark-live.json` |
| Guards / snapshot context | 46 / 9 checks | 46 / 12 checks | `guards.log`, `context.log` |
| `observe`, 300-control page, median | 63.8 ms | 55.5 ms (-13%) | `settle-ab.json` |

## Limits

- **No end-to-end speed gain is shown.** Live capability median per case went 1,683 ms to 1,837 ms. The runs differ in size (9 versus 27 cases), so this is not a regression claim either. A model POST takes about 1.09 s of that median.
- The `settle` polling change was measured and **reverted**: `settle` stayed at about 126 ms because the 100 ms quiet window dominates, and sparser polling detects changes later. On young documents `settle` still takes a median of 339 ms per case, which is the largest remaining non-model cost.
- Cross-origin direct typing is still flaky: `iframe_cross` passed 9/10 on Browser Harness and 8/10 on DrissionPage, each failure being the guard `The text field lost focus before typing`. The guard refuses rather than typing into the wrong field. The earlier 2/10 and 4/10 came from a fixed-coordinate runner; `scripts/bench_fixtures.py` now waits for observed frame controls and uses the guarded action, so the two figures are not a like-for-like runtime comparison.
- Travel variants are my own fixtures built for this change, one run per variant, so they bound the behavior rather than estimate a population rate.
- Timings from different runners are not comparable with each other.
