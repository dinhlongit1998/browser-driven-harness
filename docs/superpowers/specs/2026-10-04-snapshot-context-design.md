# Snapshot and context improvements

Approved direction: phase 1 only, with a recorded baseline before implementation.

## Scope

Keep the natural-language goal → observed elements → one operation/target choice → execution loop.
Reuse the existing per-document DOM node identities as model element indices. Indices may be sparse;
inserting or removing another node must not renumber a surviving target. Replaced nodes receive new
identities. Navigation invalidates previous decisions through the existing document guards. Native
select choices remain observed element/option pairs. No selectors or code come from the model.

Use a compact model element representation without repeating full labels and field values in every
target head. Target heads still contain only compatible observed choices and only the selected head
is consumed. The complete current offered state remains in each request: do not send model-only diffs.

Introduce a configurable byte ceiling for the complete serialized TypeSafe request (default 64 KiB).
This is an exact byte budget, not a tokenizer claim. Trim page text and oldest history first, then
whole element groups and their associated targets, retaining deterministic document order. Report
omitted elements, text, history, and snapshot omissions in request metadata. If the fixed goal/rules
and minimum usable request cannot fit, stop before any API call or browser mutation with a clear error.
With incomplete context, do not offer model DONE. A caller's independent done_when checker may still
complete from the full observed page. Truncation must never create invalid option targets.

Provide added/changed/removed element diffs for the inspector and exported state. On document change,
reset the diff rather than comparing recycled numeric identities across documents. Geometry-only
movement is not a semantic element change. Show omitted context explicitly and map screenshot overlays
to the same model indices. Diff computation is read-only and never changes execution or retry policy.

## Validation and benchmark

Offline local Chrome fixtures cover small, medium, dense and long-label pages. Capture warm snapshot
latency median/p95, request construction median/p95, exact request bytes, model-target stability after
insertion, and observed-target correctness. No TypeSafe or text API calls: intercept transport locally.
Use the same benchmark script, viewport, fixtures and repetitions before and after. Keep raw samples,
source revision/hash, browser version and settings. Report independent browser guard checks separately.
These measurements cannot establish end-to-end agent speed, paid cost, or policy success rate.

Tests cover sparse indices, operation-specific mapping, select grouping, byte ceilings with Unicode,
truncation metadata, unavailable DONE, impossible budgets, diff reset and semantic updates. Run repository
checks: ruff, pytest, both JavaScript syntax checks, uv build, and local browser guard checks.

## Out of scope

PinchTab runtime integration, profiles, instances, iframe/shadow traversal, hover, keyboard operations,
mutation recovery, paid live benchmarks and commits/pushes.
