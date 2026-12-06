# Benchmark

Historical task: open the Gödel article starting from Wikipedia's main page. One run each, local Chrome,
`jev-1.13.0`, 2026-09-21. These are not measurements of the current integration. Run `scripts/bench.py`
to collect current results; it verifies the Jev outcome against both URL and title and closes its created tab.

| Path | Result | Wall time | Model input |
| --- | --- | --- | --- |
| Manual harness (AX tree + click_at_xy) | ok | 2,043 ms | ~2.1 MB AX data |
| `jev_run` | done | 5,365 ms | ~120 KB requests, 5 calls |

## How to read it

- Jev was **slower** in this sample (5.4 s vs 2.0 s), with about 18x less recorded model input. These two
  runs do not establish current performance or scaling.
- The manual row is a scripted mechanical floor. It excludes the LLM reasoning time a real agent adds at every
  step, so it flatters the manual path.
- One task, one run, one browser profile. This is an illustration, not a reliability or speed benchmark. The
  repo's broader measurements (repeated Flights runs, alternating comparison) are in `docs/performance.md`.
