"""Jev fast-path helpers on DrissionPage. No Browser Harness needed.

Load from any Python process (run from anywhere; the skill folder is self-contained):

    uv run --with-requirements <skill base dir>/scripts/requirements-drission.txt python - <<'PY'
    import sys; sys.path.insert(0, "<skill base dir>/scripts")
    from jev_drission import jev_run
    print(jev_run("Open the article about Godel's incompleteness theorems.",
                  url="https://en.wikipedia.org/wiki/Main_Page"))
    PY

DrissionPage connects to Chrome on a debugging port (default 9222) and starts Chrome there when nothing is
listening. Without `url=` the helpers drive the tab with `tab_id=`, else the most recently active tab; the tab is
left open. A jev_choose decision is pinned to its tab and URL, so jev_act() acts there or raises StalePage.

Same operations as jev_helpers.py: jev_run, jev_choose, jev_act, jev_cancel. To confirm an outcome, start
`tab.listen.start("<url fragment>", method="POST")` before the action, then call
`jev_ultrafast.drission.wait_for_response(tab, match)` with an exact receipt predicate. Stop the listener in
`finally`; if no match arrives, inspect the page rather than repeating the action.

DrissionPage is licensed for personal, learning, and non-profit use; commercial use needs the author's
authorization. Read its LICENSE before depending on it.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from jev_ultrafast.drission import DrissionBrowser, connect  # noqa: E402
from jev_ultrafast.env import load_env  # noqa: E402
from jev_ultrafast.skill import Skill  # noqa: E402

load_env(HERE.parent)  # Jev's own variables only; anything already exported wins


def _open(url=None, port=9222, address=None, tab_id=None):
    """A dedicated window at url, the tab with tab_id, or the latest tab; address may be a browser websocket URL."""
    chromium = connect(port, address=address)
    if url is not None:
        return DrissionBrowser.open(chromium, url)
    if tab_id is None:
        return DrissionBrowser.from_tab(chromium.latest_tab)
    try:
        tab = chromium.get_tab(tab_id)
    except RuntimeError:
        raise ValueError(f"Tab is no longer available: {tab_id}") from None
    return DrissionBrowser.from_tab(tab)


_skill = Skill(_open, DrissionBrowser.close)


def jev_snapshot(*, diff=False, tab_id=None, expected_url=None, scope_selector=None, port=9222, address=None):
    """Read a full manual observation or changes since this process's previous observation."""
    return _skill.snapshot(diff=diff, tab_id=tab_id, expected_url=expected_url, scope_selector=scope_selector,
                           port=port, address=address)


def jev_run(goal, url=None, max_steps=20, port=9222, done_when=None, allowed_files=(), address=None, *,
            tab_id=None, expected_url=None, scope_selector=None):
    """Run Jev on a DrissionPage tab; allowed_files explicitly authorizes local uploads.
    With url= the run owns and closes a tab; tab_id= borrows that tab instead of the latest one, and
    expected_url= refuses a tab showing another URL. done_when(page) verifies the outcome in code."""
    return _skill.run(goal, url, max_steps, done_when, port=port, allowed_files=allowed_files, address=address,
                      tab_id=tab_id, expected_url=expected_url, scope_selector=scope_selector)


def jev_choose(goal, port=9222, allowed_files=(), address=None, *, tab_id=None, expected_url=None,
               scope_selector=None):
    """Observe a tab and return Jev's choice without executing it. The choice is pinned to the observed tab
    and URL, so jev_act() cannot land on another tab even if the latest tab changes in between."""
    return _skill.choose(goal, port=port, allowed_files=allowed_files, address=address,
                         tab_id=tab_id, expected_url=expected_url, scope_selector=scope_selector)


def jev_act():
    """Execute the pending jev_choose decision, at most once."""
    return _skill.act()


def jev_cancel():
    """Discard the pending decision without acting. Its observation session is already released."""
    return _skill.cancel()
