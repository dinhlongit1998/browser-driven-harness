"""Check the DrissionPage behaviors that SKILL.md warns about for manual control.

Needs the optional DrissionPage dependency and a separate headless Chrome (not a personal profile):
    uv run --with-requirements scripts/requirements-drission.txt python tools/check_drission_gotchas.py \
        --cdp-ws ws://127.0.0.1:<port>/devtools/browser/<id>
No model calls. Re-run it after upgrading DrissionPage: the guidance depends on these exact behaviors.
"""

import argparse
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from DrissionPage.errors import ElementLostError  # noqa: E402

from jev_ultrafast.drission import connect  # noqa: E402


def page(html):
    return "data:text/html," + quote(html)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cdp-ws", required=True)
    args = parser.parse_args()
    browser = connect(address=args.cdp_ws)
    tab = browser.new_tab()
    passed = []
    try:
        tab.get(page('<div class="read-content j_readContent">body</div>'))
        assert not tab.ele(".read-content", timeout=0.3)
        assert tab.ele("@class:read-content", timeout=0.3) and tab.ele("css:.read-content", timeout=0.3)
        passed.append("'.cls' matches the whole class string; '@class:' and 'css:' match one class")

        js_count = tab.run_js('return document.querySelectorAll(".read-content").length;')
        assert js_count == 1 and len(tab.eles(".read-content", timeout=0.3)) == 0
        assert len(tab.eles("css:.read-content", timeout=0.3)) == 1
        passed.append("page-side count separates a missing element from a locator that does not match")

        assert tab.wait.eles_loaded("#missing", timeout=0.5) is False
        passed.append("wait.eles_loaded returns False on timeout instead of raising")

        held = tab.ele("css:.read-content", timeout=0.3)
        tab.get(page("<p>other page</p>"))
        try:
            held.text
        except ElementLostError:
            passed.append("an element held across navigation raises ElementLostError")
        else:
            raise AssertionError("a stale element was still readable")

        outcomes = []
        for url in (page("<b id=x>one</b>"), "http://127.0.0.1:1/", page("<b id=x>two</b>")):
            loaded = tab.get(url)
            outcomes.append((loaded, bool(tab.ele("#x", timeout=0.3))))
        assert outcomes == [(True, True), (False, False), (True, True)], outcomes
        passed.append("a failed navigation returns False and later items still load")
    finally:
        tab.close()
    print("PASS:", len(passed), "DrissionPage behavior checks; no model calls")
    for line in passed:
        print(" -", line)


if __name__ == "__main__":
    main()
