"""Explicit live smoke: local fixtures + paid model APIs. Not run by pytest."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from jev_ultrafast import Agent
from jev_ultrafast.env import load_env

GOALS = (
    "Use the destination search and filters to find Design stays in Lisbon with Free cancellation, "
    "then open Casa Flora."
)
RECEIPT = "Your filters: Design · Free cancellation enabled · Destination Lisbon"


def travel_receipt(page):
    return page["url"].endswith("#casa-flora") and RECEIPT in page["text"].splitlines()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-actions", type=int, default=15)
    parser.add_argument("--goal", default=GOALS)
    args = parser.parse_args()
    load_env(Path(__file__).resolve().parents[1])
    output = Path("artifacts/dynamic/fixture") / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output.mkdir(parents=True, exist_ok=True)
    print(f"Trace: {output}", flush=True)
    known_goal = args.goal == GOALS
    with Agent("http://127.0.0.1:8766/fixture.html?scenario=travel", args.goal,
               max_steps=args.max_actions, done_when=travel_receipt if known_goal else None) as agent:
        try:
            for state in agent.run():
                history = state["history"]
                print(
                    state["elapsed_ms"], "ms", len(history), "actions",
                    history[-1]["action"] if history else "", flush=True,
                )
                (output / "state.json").write_text(json.dumps(state, indent=2))
        finally:
            state = agent.snapshot()
            try:
                state["verification_text"] = agent.browser.evaluate("document.body.innerText")
                if known_goal:
                    state["live_receipt"] = agent.browser.evaluate("""({
                        place: document.querySelector('.detail h1')?.innerText,
                        filters: document.querySelector('.detail .fixture-note')?.innerText,
                        fragment: location.hash
                    })""")
            finally:
                (output / "state.json").write_text(json.dumps(state, indent=2))
        assert state["status"] == "done"
        if known_goal:
            assert state["done_by"] == "code"
            assert state["live_receipt"] == {"place": "Casa Flora", "filters": RECEIPT, "fragment": "#casa-flora"}
        result = {
            "ms": state["elapsed_ms"],
            "verified": known_goal,
            "decisions": len(state["decisions"]),
            "actions": len(state["history"]),
        }
        print(json.dumps(result, indent=2))
        (output / "summary.json").write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
