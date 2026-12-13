"""Offline action latency on a dedicated Chrome. No APIs, screenshots, or unverified inputs."""

import argparse
import hashlib
import json
import statistics
import time
from pathlib import Path
from urllib.parse import quote

from jev_ultrafast import browser


class TimedBrowser(browser.Browser):
    def call(self, method, **params):
        if method != "Runtime.evaluate" or not params.get("awaitPromise"):
            return super().call(method, **params)
        start = time.perf_counter()
        result = super().call(method, **params)
        self.wait_ms = (time.perf_counter() - start) * 1000
        return result


def measure(count, repeats):
    html = '''<!doctype html><title>Actions</title>
    <style>main{display:grid;grid-template-columns:repeat(20,52px)}button{height:28px}</style>
    <input aria-label="Name" oninput="edited.textContent=this.value"><output id="edited"></output>
    <output id="result">0</output>
    <main onclick="result.textContent=event.target===this.firstChild ? Number(result.textContent)+1 : -1">'''
    html += ''.join(f'<button>Go {i}</button>' for i in range(count)) + '</main>'
    tab = TimedBrowser('data:text/html,' + quote(html))
    samples = []
    try:
        page = tab.observe(screenshot=False)
        for i in range(repeats + 1):  # Discard one warm-up cycle, including its inputs.
            row = {}
            start = time.perf_counter()
            if not tab.fresh(page):
                raise AssertionError('Unchanged page rejected')
            row['fresh_ms'] = (time.perf_counter() - start) * 1000
            start = time.perf_counter()
            page = tab.observe(screenshot=False)
            row['observe_ms'] = (time.perf_counter() - start) * 1000
            for kind, label in [('click', 'Go 0'), ('fill', 'Name')]:
                action = next(a for a in page['actions'] if a['kind'] == kind and a['label'] == label)
                text = f'Entry {i}' if kind == 'fill' else None
                tab.wait_ms = None
                start = time.perf_counter()
                result = tab.act(action, page, text=text)
                page = tab.observe(screenshot=False)
                row[kind + '_ms'] = (time.perf_counter() - start) * 1000
                row[kind + '_wait_ms'] = tab.wait_ms
                actual = tab.evaluate("[result.textContent,edited.textContent,document.querySelector('input').value]")
                if actual[0] != str(i + 1) or tab.wait_ms is None:
                    raise AssertionError((kind, actual))
                if text and (actual[1:] != [text, text] or result.get('typed') != 'verified'):
                    raise AssertionError((kind, actual, result))
            if i:
                samples.append(row)
        return {'median_ms': {k: statistics.median(r[k] for r in samples) for k in samples[0]}, 'samples': samples}
    finally:
        tab.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repeats', type=int, default=10)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats must be positive')
    source = Path(browser.__file__).parent
    hashes = {name: hashlib.sha256((source / name).read_bytes()).hexdigest()
              for name in ('browser.py', 'snapshot.js', 'context.py')}
    report = {'source_sha256': hashes, 'repeats': args.repeats, 'model_calls': 0,
              'fixtures': {str(n): measure(n, args.repeats) for n in (12, 300)}}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({n: f['median_ms'] for n, f in report['fixtures'].items()}))


if __name__ == '__main__':
    main()
