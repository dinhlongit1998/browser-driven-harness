"""Benchmark verification uses independent final state and the public skill helper."""

from unittest.mock import Mock

import pytest

import bench

ARTICLE_URL = "https://en.wikipedia.org/wiki/G%C3%B6del%27s_incompleteness_theorems"
ARTICLE_TITLE = "Gödel's incompleteness theorems - Wikipedia"


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        ({"url": ARTICLE_URL, "title": ARTICLE_TITLE}, True),
        ({"url": "https://en.wikipedia.org/wiki/Main_Page", "title": ARTICLE_TITLE}, False),
        ({"url": ARTICLE_URL, "title": "Main Page - Wikipedia"}, False),
    ],
)
def test_benchmark_requires_both_final_url_and_title(info, expected):
    assert bench.verified_article(info) is expected


@pytest.fixture
def benchmark(monkeypatch):
    monkeypatch.setattr(bench, "new_tab", Mock())
    monkeypatch.setattr(bench, "current_tab", Mock(return_value={"targetId": "benchmark-tab"}))
    monkeypatch.setattr(bench, "wait_loaded", Mock())
    monkeypatch.setattr(bench, "cdp", Mock())
    monkeypatch.setattr(bench, "page_info", Mock(return_value={"url": ARTICLE_URL, "title": ARTICLE_TITLE}))
    monkeypatch.setattr(
        bench, "run_goal", Mock(return_value={"status": "done", "url": "stale-url", "title": "stale-title"})
    )
    return bench


def test_benchmark_uses_public_helper_and_independent_final_page(benchmark):
    result = benchmark.jev_run()
    benchmark.new_tab.assert_called_once_with(benchmark.URL)
    benchmark.run_goal.assert_called_once_with(benchmark.GOAL)
    benchmark.page_info.assert_called_once_with()
    assert result["ok"] is True
    assert result["url"] == ARTICLE_URL
    assert result["title"] == ARTICLE_TITLE
    benchmark.cdp.assert_called_once_with("Target.closeTarget", targetId="benchmark-tab")


def test_benchmark_does_not_trust_done_status(benchmark):
    benchmark.page_info.return_value = {"url": benchmark.URL, "title": ARTICLE_TITLE}
    assert benchmark.jev_run()["ok"] is False


@pytest.mark.parametrize("failing_step", ["wait_loaded", "run_goal", "page_info"])
@pytest.mark.parametrize("error", [RuntimeError("interrupted benchmark"), KeyboardInterrupt()])
def test_benchmark_closes_owned_tab_when_interrupted(benchmark, failing_step, error):
    getattr(benchmark, failing_step).side_effect = error
    with pytest.raises(type(error)):
        benchmark.jev_run()
    benchmark.cdp.assert_called_once_with("Target.closeTarget", targetId="benchmark-tab")


def test_benchmark_closes_only_the_tab_it_created(benchmark):
    benchmark.current_tab.side_effect = [{"targetId": "benchmark-tab"}, {"targetId": "another-tab"}]
    benchmark.jev_run()
    benchmark.current_tab.assert_called_once_with()
    benchmark.cdp.assert_called_once_with("Target.closeTarget", targetId="benchmark-tab")
