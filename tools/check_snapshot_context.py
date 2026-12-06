"""Independent local Chrome checks for snapshot/context changes. No model API calls."""

import json
from unittest.mock import patch
from urllib.parse import quote

from jev_ultrafast import model
from jev_ultrafast.browser import Browser, StalePage
from jev_ultrafast.context import build_request, request_bytes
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


def check_forms(browser, passed):
    # Identical kinds of controls, but different owners and application behavior.
    # The batch submitter is outside its form; sibling order cannot establish ownership.
    browser.evaluate("""document.body.innerHTML=`
      <form id=batch><label>Aisle<input id=aisle></label></form>
      <form id=live><label>Shade<input id=shade></label><button>Keep preference</button></form>
      <button form=batch>Refresh choices</button>
      <output id=receipt>All aisles</output><output id=matches>All shades</output>`;
      {
        const byId=id=>document.getElementById(id);
        window.saved=0;
        byId('batch').onsubmit=e=>{e.preventDefault(); byId('receipt').textContent='Aisle: '+byId('aisle').value};
        byId('shade').oninput=e=>byId('matches').textContent='Showing '+e.target.value;
        byId('live').onsubmit=e=>{e.preventDefault(); window.saved++};
      }""")

    def target(page, kind, name):
        return next(a for a in page["actions"] if a["kind"] == kind and a["label"].split(" · ")[0] == name)

    first = browser.observe(screenshot=False)
    browser.act(target(first, "fill", "Aisle"), first, text="North")
    edited = browser.observe(screenshot=False)
    refresh = target(edited, "click", "Refresh choices")
    other = target(edited, "click", "Keep preference")
    assert "Aisle" in refresh["label"] and "no submit observed since edit" in refresh["label"]
    assert "Shade" in other["label"] and "Aisle" not in other["label"] and "edited" not in other["label"]
    assert browser.evaluate("document.querySelector('#receipt').innerText") == "All aisles"
    browser.act(refresh, edited)
    submitted = browser.observe(screenshot=False)
    assert "submit event observed" in target(submitted, "click", "Refresh choices")["label"]
    assert browser.evaluate("document.querySelector('#receipt').innerText") == "Aisle: North"
    # Rebinding the same button to a different owner must invalidate an otherwise identical target.
    browser.evaluate("document.querySelector('button[form]').setAttribute('form','live')")
    assert not browser.fresh(submitted, target(submitted, "click", "Refresh choices"))
    passed.append("external submitter identifies its edited form, records submission, and rejects changed ownership")

    live = browser.observe(screenshot=False)
    browser.act(target(live, "fill", "Shade"), live, text="Violet")
    applied = browser.observe(screenshot=False)
    assert "Showing Violet" in applied["text"]
    assert "no submit observed since edit" in target(applied, "click", "Keep preference")["label"]
    assert browser.evaluate("window.saved") == 0
    passed.append("live results expose an applied edit without requiring or inventing a submit")


def check_dense(browser, passed):
    # Similar labels and whole-word numeric decoys. The desired node survives each move.
    browser.evaluate("""document.body.innerHTML=`<style>
      #grid{display:grid;grid-template-columns:repeat(20,44px)}
      #grid button{width:44px;height:20px;margin:0}</style><div id=grid></div>`;
      window.reviewed=[];
      const grid=document.querySelector('#grid');
      for (let i=0;i<300;i++) {
        const b=document.createElement('button');
        b.dataset.order=i===299 ? '1024' : String(10240+i);
        b.ariaLabel='Review order #'+b.dataset.order+(i===299 ? '' : ' · '+'長'.repeat(300));
        b.textContent=String(i); grid.append(b);
      }
      grid.onclick=e=>window.reviewed.push(e.target.dataset.order)""")
    goal = browser.observation_goal = "Review order #1024."
    ids = set()
    for position in (0, 150, 299):
        browser.evaluate("(() => {const grid=document.querySelector('#grid'), "
                         "target=grid.querySelector('[data-order=\"1024\"]'); target.remove(); "
                         f"grid.insertBefore(target,grid.children[{position}] || null);}})()")
        observed = browser.observe(screenshot=False)
        assert observed["omitted_actions"] == 50
        body, offered = build_request(observed, goal, [], *model.action_space(observed["actions"]),
                                      max_bytes=65536)
        index, = [e["index"] for e in body["state"]["elements"] if e["label"] == "Review order #1024"]
        ids.add(index)
        assert request_bytes(body) <= 65536 and body["state"]["context"]["offered_count"] < 250
        assert index in body["questions"]["click_target"]["criteria"]
        assert "DONE" not in body["questions"]["operation"]["criteria"]
        browser.act(offered["CLICK"][index], observed)
    assert len(ids) == 1 and browser.evaluate("window.reviewed") == ["1024"] * 3
    passed.append("dense goal target at start/middle/end survives both caps with one observed ID, no decoy input")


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
        check_forms(browser, passed)
        check_dense(browser, passed)
    finally:
        browser.close()
    result = {"passed": passed, "checks": len(passed), "model_calls": 0, "text_calls": 0}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
