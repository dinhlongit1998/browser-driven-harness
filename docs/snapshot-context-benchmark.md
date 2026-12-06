# Snapshot/context phase 1: before and after

Measured locally on 2026-10-04 with the unchanged
[`tools/benchmark_snapshot.py`](../tools/benchmark_snapshot.py): 30 warm samples per fixture, Chrome
viewport 1280×800, screenshots off, identical browser version and fixtures. Baseline source is
`83b38a7`; the after arm uses uncommitted source identified by hashes. Zero paid model calls and zero
text-helper calls. The local transport stub returns WAIT and validates against the offered operations;
it does not evaluate a model's policy.

Raw samples: [before](snapshot-context-before.json), [after](snapshot-context-after.json).
[Supplemental provenance](snapshot-context-provenance.json) includes baseline and after implementation
hashes, including the new context builder and the unchanged benchmark harness. The original baseline
JSON is preserved. Hashes in both original measurement files match the supplementary manifest.

## Complete request size

Bytes are the complete compact UTF-8 JSON body, including page URL/text, elements, instructions and
all operation-specific target heads. They match httpx's request encoding; these are not token counts.

| Fixture | Before bytes | After bytes | Reduction | After context omitted |
| --- | ---: | ---: | ---: | --- |
| 12 buttons | 6,381 | 6,027 | 5.5% | None |
| 80 buttons | 22,905 | 19,763 | 13.7% | None |
| 300 buttons | 70,018 | 59,707 | 14.7% | Snapshot already omits 50 actions in both arms |
| 80 buttons, 400-character labels | 118,905 | 65,313 | 45.1% | Budget omits 35 elements and 229 text characters |

The last row combines compact target references with deliberate truncation; it is not lossless
compression. Its original snapshot still has 80 observed elements, but the model receives only 45.
The dense and long-label after arms do not offer DONE because context is incomplete.
All after requests fit the default 65,536-byte ceiling.

These fixtures use data URLs, which repeat encoded HTML in the request's page URL. In particular,
long labels enlarge that URL as well as the element data. This makes the dense/long-label requests
stress cases, not representative request sizes for normal HTTP websites. An oversized fixed URL or
goal can exceed even the minimum request; the builder then fails before transport rather than
silently dropping it.

## Local latency

Times in milliseconds; these are repeated observations of one browser, not independent task runs.
The benchmark's unchanged p95 estimator is sorted_samples[floor((n−1)×0.95)], selecting sample 28 of
30. It is not nearest-rank p95. Do not interpret a few milliseconds here as an agent speedup.

| Fixture | Snapshot median before → after | Snapshot p95 before → after | Request construction median before → after | Construction p95 before → after |
| --- | ---: | ---: | ---: | ---: |
| 12 buttons | 2.825 → 2.601 | 11.418 → 9.960 | 0.419 → 0.465 | 0.661 → 0.794 |
| 80 buttons | 7.883 → 8.190 | 10.218 → 9.714 | 0.531 → 0.630 | 0.570 → 0.818 |
| 300 buttons | 38.844 → 39.707 | 41.837 → 43.276 | 0.821 → 1.059 | 0.868 → 1.081 |
| Long labels | 11.952 → 12.293 | 16.092 → 16.995 | 0.542 → 2.578 | 0.592 → 2.646 |

Snapshot latency did not improve consistently. Request construction adds exact serialization and,
for the long-label stress case, bounded searches for a fitting context. Construction timings include
the offline transport stub and choice validation, but exclude the separately measured final byte
serialization. Initial navigation, browser startup, model/network latency, screenshots, and agent
diff/inspector rendering are outside these timings. Runs were sequential before/after, not alternating,
so machine load and warm-state variation remain confounders.

## Target stability and independent correctness

| Fixture | Stable surviving model indices before | After |
| --- | ---: | ---: |
| 12 buttons | 0/12 | 12/12 |
| 80 buttons | 0/80 | 80/80 |
| 300 buttons | 0/249 | 249/249 |
| Long labels | 0/80 | 80/80 |

The insertion test compares all surviving observed elements, before request-budget filtering. In the
dense case the 250-action cap removes the last original button after insertion. The benchmark's
`observed_targets_only` flag is membership by construction, not independent correctness evidence.

Separate live local-browser checks:

- `uv run python tools/check_guards.py`: 40 existing guards passed, including stale nodes, overlays,
  text read-back, focus changes, native select execution and navigation.
- `uv run python tools/check_snapshot_context.py`: 9 new checks passed. These independently read live
  DOM IDs, verify serialized operation heads, click the intended Beta node exactly once, reject an old
  replaced node without another click, select the intended dropdown value, reset diffs on navigation,
  detect text truncation, preserve complete emoji at the text cutoff and preserve whole elements at the
  snapshot action cap.

Neither suite uses a paid model. Unit tests also cover Unicode byte ceilings, rejected omitted targets,
forbidden DONE with incomplete context, impossible budgets before transport, sparse option mappings,
full history while it fits, and exported semantic diffs.

The actual inspector JavaScript was also evaluated in local Chrome with a supplied offline state:
overlay indices, selected target, diff counts and context omission notices agreed with that state.
Final repository checks passed: 135 offline tests, ruff, both JavaScript syntax checks and uv build.

## What is established

Current-document model indices survive unrelated insertions, hiding and reordering. The request body
is smaller on these fixtures, bounded in bytes, and explicit about omitted information. Mutation
guards and once-only execution continue to pass their independent checks. No live TypeSafe call was
made to validate the new compact criterion wording, so model policy quality, end-to-end task time,
token usage, billed cost and success rate remain unmeasured for this change.
