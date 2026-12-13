"""Attached-tab lifecycle and installed domain playbooks, without Chrome or model calls."""

from unittest.mock import Mock

import pytest

import jev_drission
import jev_helpers
from jev_ultrafast import skill as skill_module


@pytest.fixture
def helpers(monkeypatch, tmp_path):
    monkeypatch.setattr(jev_helpers, "AGENT_WORKSPACE", tmp_path)
    for name in ("cdp", "current_tab", "page_info"):
        monkeypatch.setattr(jev_helpers, name, Mock(side_effect=AssertionError(f"unexpected {name} call")))
    for name in ("choose", "field_text"):
        monkeypatch.setattr(skill_module, name, Mock(side_effect=AssertionError("unexpected model call")))
    return jev_helpers


@pytest.mark.parametrize(
    ("url", "domain"),
    [
        ("https://x.com/home", "x"),
        ("https://www.twitter.com/home", "x"),
        ("https://www.xiaohongshu.com/explore/123", "xiaohongshu"),
        ("https://www.douyin.com/video/123", "douyin"),
        ("https://v2ex.com/t/123", "v2ex"),
        ("https://www.zhihu.com/question/123", "zhihu"),
        ("https://zhuanlan.zhihu.com/p/123", "zhihu"),
        ("https://www.youtube.com/watch?v=123", "youtube"),
        ("https://m.youtube.com/watch?v=123", "youtube"),
        ("https://youtu.be/123", "youtube"),
        ("https://github.com/example/repository", "github"),
        ("https://mail.google.com/mail/u/0/", "gmail"),
        ("https://docs.google.com/spreadsheets/d/123/edit", "google-sheets"),
        ("https://feishu.cn/docx/123", "feishu"),
        ("https://tenant.feishu.cn/docx/123", "feishu"),
        ("https://TENANT.FEISHU.CN/docx/123", "feishu"),
    ],
)
def test_domain_skills_lists_installed_playbooks_without_browser_or_model_calls(helpers, tmp_path, url, domain):
    directory = tmp_path / "domain-skills" / domain
    directory.mkdir(parents=True)
    for name in ("z.md", "a.md", "not-a-playbook.txt"):
        (directory / name).write_text("instructions")
    assert helpers.jev_domain_skills(url) == [str(directory / "a.md"), str(directory / "z.md")]
    helpers.cdp.assert_not_called()
    helpers.current_tab.assert_not_called()
    helpers.page_info.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org",
        "https://docs.google.com/document/d/123/edit",
        "https://docs.google.com/spreadsheets-unrelated/123",
        "https://notfeishu.cn",
        "https://feishu.cn.example.org/docx/123",
        "https://github.com.example.org",
        "https://zhuanlan.zhihu.com.example.org/p/123",
        "about:blank",
    ],
)
def test_unrecognized_domain_has_no_playbooks(helpers, url):
    assert helpers.jev_domain_skills(url) == []


def test_domain_skills_uses_attached_url_only_when_url_is_omitted(helpers, monkeypatch, tmp_path):
    directory = tmp_path / "domain-skills" / "gmail"
    directory.mkdir(parents=True)
    playbook = directory / "compose.md"
    playbook.write_text("instructions")
    monkeypatch.setattr(helpers, "page_info", Mock(return_value={"url": "https://mail.google.com/mail/u/0/"}))
    assert helpers.jev_domain_skills() == [str(playbook)]
    helpers.page_info.assert_called_once_with()
    helpers.cdp.assert_not_called()


def test_missing_installed_playbooks_returns_empty_list(helpers):
    assert helpers.jev_domain_skills("https://github.com/example/repository") == []


@pytest.mark.parametrize("error", [RuntimeError("setup failed"), KeyboardInterrupt()])
def test_tab_browser_detaches_if_session_initialization_fails(helpers, monkeypatch, error):
    cdp = Mock(return_value={"sessionId": "session-1"})
    monkeypatch.setattr(helpers, "cdp", cdp)
    monkeypatch.setattr(helpers, "current_tab", Mock(return_value={"targetId": "tab-1"}))
    monkeypatch.setattr(helpers.Browser, "from_session", Mock(side_effect=error))
    with pytest.raises(type(error)):
        helpers._tab_browser()
    assert cdp.call_args_list == [
        (("Target.attachToTarget",), {"targetId": "tab-1", "flatten": True}),
        (("Target.detachFromTarget",), {"sessionId": "session-1"}),
    ]


def test_detach_consumes_session_even_when_daemon_detach_fails(helpers, monkeypatch):
    browser = Mock(session="session-1")
    monkeypatch.setattr(helpers, "cdp", Mock(side_effect=RuntimeError("connection interrupted")))
    with pytest.raises(RuntimeError, match="connection interrupted"):
        helpers._detach(browser)
    assert browser.session is None
    helpers._detach(browser)
    helpers.cdp.assert_called_once_with("Target.detachFromTarget", sessionId="session-1")


@pytest.mark.parametrize("module", [jev_helpers, jev_drission])
def test_cancel_helper_delegates_to_shared_skill(monkeypatch, module):
    skill = Mock()
    monkeypatch.setattr(module, "_skill", skill)
    module.jev_cancel()
    skill.cancel.assert_called_once_with()
    skill.open_browser.assert_not_called()
