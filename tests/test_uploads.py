"""Offline authorization boundaries; browser mechanics are exercised by the local challenge."""

from unittest.mock import Mock

import pytest

from jev_ultrafast.browser import StalePage
from jev_ultrafast.uploads import AuthorizedUploads


def observed_upload(index=0):
    action = {"id": "e1_upload_0", "kind": "upload", "node": 1, "file_index": index}
    page = {"actions": [action], "page_key": [1, "url"], "guards": {"1": ["input"]}}
    return action, page


def test_file_replacement_after_authorization_is_rejected_before_browser_input(tmp_path):
    path = tmp_path / "attachment.txt"
    path.write_text("authorized")
    uploads = AuthorizedUploads([path])
    path.rename(tmp_path / "original.txt")
    path.write_text("substituted")
    call = Mock(side_effect=AssertionError("browser must not receive a command"))
    action, page = observed_upload()
    with pytest.raises(ValueError, match="changed since authorization"):
        uploads.upload(call, action, page)
    call.assert_not_called()


@pytest.mark.parametrize("index", [-1, 1, True, "/etc/passwd"])
def test_invalid_file_choice_cannot_become_a_browser_path(tmp_path, index):
    path = tmp_path / "attachment.txt"
    path.write_text("authorized")
    uploads = AuthorizedUploads([path])
    action, page = observed_upload(index)
    call = Mock(side_effect=AssertionError("browser must not receive a command"))
    with pytest.raises(StalePage):
        uploads.upload(call, action, page)
    call.assert_not_called()


def test_unauthorized_input_cannot_receive_an_authorized_file(tmp_path):
    path = tmp_path / "attachment.txt"
    path.write_text("authorized")
    uploads = AuthorizedUploads([path])
    action, page = observed_upload()
    action = {**action, "node": 2}
    call = Mock(side_effect=AssertionError("browser must not receive a command"))
    with pytest.raises(StalePage, match="not offered"):
        uploads.upload(call, action, page)
    call.assert_not_called()


def test_multi_file_choice_cannot_smuggle_an_unauthorized_index(tmp_path):
    path = tmp_path / "attachment.txt"
    path.write_text("authorized")
    uploads = AuthorizedUploads([path])
    action = {"id": "e1_upload_all", "kind": "upload", "node": 1, "file_index": "all", "file_indices": [0, 3]}
    page = {"actions": [action], "page_key": [1, "url"], "guards": {"1": ["input"]}}
    call = Mock(side_effect=AssertionError("browser must not receive a command"))
    with pytest.raises(StalePage):
        uploads.upload(call, action, page)
    call.assert_not_called()
