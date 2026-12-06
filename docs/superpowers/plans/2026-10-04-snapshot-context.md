# Snapshot/context implementation plan

> Execute inline in the existing checkout. The user approved the written design and requested before/after measurements. Do not commit or push.

**Goal:** Stable observed target indices, bounded compact TypeSafe requests, semantic inspector diffs, and reproducible offline evidence.

**Architecture:** Keep DOM identities and execution guards in snapshot.js. Extract request construction/budgeting into context.py and semantic diffs into observation.py. model.py consumes the bounded request's target sets; Agent exposes full observed elements and diffs without changing mutation execution.

**Stack:** Python/httpx/pytest, JavaScript, local Chrome via Browser Harness.

- [x] Add failing tests in tests/test_context.py: sparse surviving node indices, observed select option identity, UTF-8 request ceilings, metadata, forbidden DONE, impossible budgets and semantic diff resets. Run `uv run pytest tests/test_context.py` and confirm missing behavior fails.
- [x] Change model.action_space to index by observed node with a node→element lookup; preserve operation-specific groups and observed option indices. Update existing assertions for sparse indices.
- [x] Add context.build_request with compact target references, exact httpx-compatible JSON byte measurement and deterministic whole-element truncation. Integrate into model.choose; preserve operation/target validation and one-request contract.
- [x] Add snapshot text-truncation metadata and stable action IDs. Keep the 250-action cap at element boundaries. Add local-browser checks for insert/remove/hide/replace/navigation and option selection identity.
- [x] Add observation.element_diff and integrate once per observation. Update inspector overlays to use node identities, show added/changed/removed elements and explicit context omissions. Full current elements stay available to the model.
- [x] Run focused and full offline tests, ruff, both node syntax checks, uv build and local guard checks. Request independent code review and address substantive findings.
- [x] Run the unchanged tools/benchmark_snapshot.py for 30 samples per fixture into docs/snapshot-context-after.json. Compare against preserved before samples; separately strengthen correctness checks without rewriting the original baseline. Document latency, byte size, target stability, limitations and model-call counts in docs/snapshot-context-benchmark.md and README.md.

The transport benchmark intercepts model.post_json before network access. Benchmark bytes include instructions and target heads. It does not measure live model latency, task success or billed costs. Existing working files and baseline evidence remain in place.
