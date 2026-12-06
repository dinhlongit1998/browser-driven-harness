"""Independent local Chrome checks for snapshot/context changes. No model API calls."""

import json
from unittest.mock import patch
from urllib.parse import quote

from jev_ultrafast import model
from jev_ultrafast.browser import Browser, StalePage
from jev_ultrafast.context import request_bytes
from jev_ultrafast.observation import element_diff

HTML = """<!doctype html><title>Snapshot checks</title>
<style>button,input,select{margin:10px}</style>
<button id="a" onclick="window.hits=(window.hits||[]).concat('a')">Alpha</button>
<button id="b" onclick="window.hits=(window.hits||[]).concat('b')">Beta</button>
<input id="field" aria-label="Name"><select id="category" aria-label="Category">
<option value="all">All</option><option value="design">Design</option>
<option value="coastal">Coastal</option></select>"""


def indices(page):
    return {e["label"]: e["index"] for e in model.action_space(page["actions"])[0]}


def main():
    passed = []
    browser = Browser("data:text/html," + quote(HTML))
    try:
        first = browser.observe(screenshot=False)
        original = indices(first)
        browser.evaluate("document.body.insertAdjacentHTML('afterbegin','<button>Inserted</button>')")
        inserted = browser.observe(screenshot=False)
        assert all(indices(inserted)[k] == i for k, i in original.items())
        passed.append("insertion preserves surviving model element indices")
        browser.evaluate("document.querySelector('#a').hidden=true")
        hidden = browser.observe(screenshot=False)
        assert indices(hidden)["Beta"] == original["Beta"] and "Alpha" not in indices(hidden)
        browser.evaluate("document.querySelector('#a').hidden=false;document.body.append(document.querySelector('#b'))")
        reordered = browser.observe(screenshot=False)
        assert all(indices(reordered)[k] == i for k, i in original.items())
        passed.append("hide/reveal/reorder preserve node identities")

        # Validate model request heads against the live DOM, not membership in their own input list.
        def transport(_url, _key, body):
            elements = {e["index"]: e for e in body["state"]["elements"]}
            dom = browser.evaluate("[...window.__jevFast.nodes].map(([id,e])=>"
                                   "({id:String(id),connected:e.isConnected,name:e.id,tag:e.tagName}))")
            nodes = {e["id"]: e for e in dom if e["connected"]}
            for name, head in body["questions"].items():
                if name == "operation":
                    continue
                op = name.removesuffix("_target").upper()
                for index in head["criteria"]:
                    node = index.split(":")[0]
                    assert node in nodes and node in elements
                    assert op in elements[node]["operations"]
                    if op == "SELECT":
                        assert index in {o["index"] for o in elements[node]["options"]}
                        assert nodes[node]["tag"] == "SELECT"
            beta = next(i for i, e in nodes.items() if e["name"] == "b")
            assert beta == original["Beta"]
            return {"model": "offline", "answers": {
                "operation": {"choice": "CLICK", "confidence": 1, "probabilities": {
                    i: int(i == "CLICK") for i in body["questions"]["operation"]["criteria"]}},
                "click_target": {"choice": beta, "confidence": 1, "probabilities": {
                    i: int(i == beta) for i in body["questions"]["click_target"]["criteria"]}},
            }}

        with patch.dict("os.environ", {"TYPESAFE_API_KEY": "offline"}), patch.object(model, "post_json", transport):
            decision = model.choose(reordered, "Click Beta", [])
        assert request_bytes(decision["request"]) <= 65536
        selected = next(a for a in reordered["actions"] if a["id"] == decision["choice"])
        browser.act(selected, reordered)
        assert browser.evaluate("window.hits") == ["b"]
        passed.append("serialized operation heads resolve to live observed DOM; selected Beta clicked exactly once")

        before = browser.observe(screenshot=False)
        beta = next(a for a in before["actions"] if a["label"] == "Beta")
        browser.evaluate("document.querySelector('#b').outerHTML=document.querySelector('#b').outerHTML")
        replaced = browser.observe(screenshot=False)
        assert indices(replaced)["Beta"] != original["Beta"]
        try:
            browser.act(beta, before)
        except StalePage:
            pass
        else:
            raise AssertionError("Old node must be rejected before input")
        assert browser.evaluate("window.hits") == ["b"]
        passed.append("replacement gets a new identity; old target rejected without another click")

        _, targets, _ = model.action_space(replaced["actions"])
        coastal = next((i, a) for i, a in targets["SELECT"].items() if a["value"] == "coastal")
        browser.evaluate("document.querySelector('#category').value='design'")
        changed = browser.observe(screenshot=False)
        new_targets = model.action_space(changed["actions"])[1]["SELECT"]
        assert new_targets[coastal[0]]["value"] == "coastal"
        browser.act(new_targets[coastal[0]], changed)
        assert browser.evaluate("document.querySelector('#category').value") == "coastal"
        passed.append("observed native option identity survives selection changes and selects the correct value")

        page = browser.observe(screenshot=False)
        browser.evaluate("document.querySelector('#field').value='Ada'")
        changed = browser.observe(screenshot=False)
        assert original["Name"] in element_diff(page, changed)["changed"]
        browser.call("Page.navigate", url="data:text/html,<title>New document</title><button>Next</button>")
        navigated = browser.observe(screenshot=False)
        assert element_diff(changed, navigated)["reset"]
        assert not browser.fresh(changed)
        passed.append("field values appear in semantic diffs; navigation resets diff and rejects old document")

        browser.evaluate("document.body.innerHTML='<p>'+ 'Visible text '.repeat(1000)+'</p>'")
        truncated = browser.observe(screenshot=False)
        assert truncated["text_truncated"] and len(truncated["text"]) == 6000
        browser.evaluate("document.body.innerHTML='<p>'+'x'.repeat(6000)+'</p>'")
        assert browser.observe(screenshot=False)["text_truncated"] is False
        passed.append("visible-text truncation is explicit; exact 6000-character text is complete")

        browser.evaluate("document.querySelector('p').textContent='a'+'🚀'.repeat(4000)")
        unicode_page = browser.observe(screenshot=False)
        unicode_page["text"].encode("utf-8")
        assert unicode_page["text_truncated"]
        passed.append("text cutoff preserves whole emoji and remains encodable as UTF-8")

        browser.evaluate("""document.body.innerHTML=
          '<style>body{display:grid;grid-template-columns:repeat(20,50px)}'
          +'button,input{height:18px;margin:0;width:40px}</style>'
          +'<button>x</button>'.repeat(249)+'<input aria-label=Boundary>'""")
        boundary = browser.observe(screenshot=False)
        assert boundary["omitted_actions"] == 2
        assert not any(a.get("label", "").endswith("Boundary") for a in boundary["actions"])
        passed.append("snapshot action cap never splits an element's fill/click group")
    finally:
        browser.close()
    result = {"passed": passed, "checks": len(passed), "model_calls": 0, "text_calls": 0}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
