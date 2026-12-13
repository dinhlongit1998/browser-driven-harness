"""Jev fast-path helpers for a browser-harness session.

The skill is self-contained: this file, the `jev_ultrafast` package next to it, and
`requirements.txt` are everything it needs. Load it inside a `browser-harness` heredoc:

    BH_TELEMETRY=0 uv run --with-requirements <skill base dir>/scripts/requirements.txt browser-harness <<'PY'
    import sys; sys.path.insert(0, "<skill base dir>/scripts")
    from jev_helpers import jev_run
    new_tab("https://en.wikipedia.org/wiki/Main_Page")
    print(jev_run("Open the article about Godel's incompleteness theorems."))
    PY

Three levels of use:
- jev_run(goal)          full loop on the current harness tab (or own tab via url=)
- jev_choose(goal)       observe + one TypeSafe decision, nothing executed
- jev_act()              execute the decision returned by jev_choose
- jev_cancel()           discard a pending decision without acting
"""

import sys
from pathlib import Path
from urllib.parse import urlsplit

# Self-contained: make the bundled jev_ultrafast package importable without installing it.
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from browser_harness.helpers import AGENT_WORKSPACE, cdp, current_tab, page_info  # noqa: E402

from jev_ultrafast.browser import Browser  # noqa: E402
from jev_ultrafast.env import load_env  # noqa: E402
from jev_ultrafast.skill import Skill  # noqa: E402

load_env(HERE.parent)  # Jev's own variables only; anything already exported wins


def jev_domain_skills(url=None):
    """List installed playbooks for a URL (or attached tab); never navigate or call a model."""
    parsed = urlsplit(url if url is not None else page_info()["url"])
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if host in {"x.com", "twitter.com"}:
        domain = "x"
    elif host in {"xiaohongshu.com", "douyin.com", "v2ex.com", "zhihu.com", "zhuanlan.zhihu.com"}:
        domain = host.split(".")[-2]
    elif host in {"facebook.com", "m.facebook.com", "web.facebook.com"}:
        domain = "facebook"
    elif host in {"youtube.com", "m.youtube.com", "youtu.be"}:
        domain = "youtube"
    elif host == "github.com":
        domain = "github"
    elif host in {"news.ycombinator.com", "hn.algolia.com"}:
        domain = "hackernews"
    elif host == "mail.google.com":
        domain = "gmail"
    elif host == "docs.google.com" and parsed.path.startswith("/spreadsheets/"):
        domain = "google-sheets"
    elif host == "gemini.google.com":
        domain = "gemini"
    elif host == "flow.google.com" or (
        host == "labs.google" and "/tools/flow/" in parsed.path.rstrip("/") + "/"
    ):
        domain = "google-flow"
    elif host in {"google.com", "flights.google.com"} and (
        host == "flights.google.com"
        or parsed.path.rstrip("/") == "/travel/flights"
        or parsed.path.startswith("/travel/flights/")
    ):
        domain = "google"
    elif host == "feishu.cn" or host.endswith(".feishu.cn"):
        domain = "feishu"
    else:
        return []
    return [str(path) for path in sorted((AGENT_WORKSPACE / "domain-skills" / domain).glob("*.md"))]


def _tab_browser(tab_id=None):
    """A jev Browser bound to tab_id, or to the harness's attached tab, instead of a new one."""
    target = tab_id if tab_id is not None else current_tab()["targetId"]
    try:
        session = cdp("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
    except RuntimeError:
        if tab_id is None:
            raise
        raise ValueError(f"Tab is no longer available: {tab_id}") from None
    try:
        return Browser.from_session(session, target)
    except BaseException:
        cdp("Target.detachFromTarget", sessionId=session)
        raise


def _open(url=None, tab_id=None):
    return Browser(url) if url is not None else _tab_browser(tab_id)


def _detach(browser):
    if browser:
        browser.close()  # release child-frame connections before detaching the root session
    if browser and browser.session:
        session, browser.session = browser.session, None
        cdp("Target.detachFromTarget", sessionId=session)


def _release(browser):
    # A tab we created is closed; the harness's own tab is only detached from, never closed.
    browser.close() if browser.target else _detach(browser)


_skill = Skill(_open, _release)


def jev_snapshot(*, diff=False, tab_id=None, expected_url=None, scope_selector=None):
    """Read a full manual observation or changes since this process's previous observation."""
    return _skill.snapshot(diff=diff, tab_id=tab_id, expected_url=expected_url, scope_selector=scope_selector)


def jev_run(goal, url=None, max_steps=20, done_when=None, allowed_files=(), *, tab_id=None, expected_url=None,
            scope_selector=None):
    """Run the Jev loop; allowed_files is a caller-owned list of local upload paths.
    With url=, use a dedicated window; without, drive the current harness tab, or the tab whose target ID is
    tab_id. expected_url= refuses a tab showing another URL. done_when(page) verifies completion in caller
    code without a model call."""
    return _skill.run(goal, url, max_steps, done_when, allowed_files=allowed_files, tab_id=tab_id,
                      expected_url=expected_url, scope_selector=scope_selector)


def jev_choose(goal, allowed_files=(), *, tab_id=None, expected_url=None, scope_selector=None):
    """Observe the current tab (or tab_id) and return Jev's choice without executing it.
    The choice is pinned to the observed tab and URL: jev_act() acts there even if the harness switches tabs.
    Pair with jev_act() to execute, or jev_cancel() before driving the tab manually.
    The CDP session is released before returning; jev_act() attaches its own."""
    return _skill.choose(goal, allowed_files=allowed_files, tab_id=tab_id, expected_url=expected_url,
                         scope_selector=scope_selector)


def jev_act():
    """Execute the pending jev_choose decision on the current tab, at most once.
    The decision is consumed before any input, so calling jev_act() again cannot repeat a click.
    Raises StalePage if the page changed since jev_choose."""
    return _skill.act()


def jev_cancel():
    """Discard the pending decision without acting. Its observation session is already released."""
    return _skill.cancel()
