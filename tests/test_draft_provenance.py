"""Only real drafts go out through mail_send_draft."""
import pytest

import test_drafts_and_folders as drafts
from icloud_mcp.mail import MailError

draft_env = drafts.env


def test_received_mail_moved_into_drafts_is_not_a_draft(draft_env):
    svc, imap, sent = draft_env
    uid = imap.add("Drafts", drafts.draft_bytes(), (b"\\Seen",))
    with pytest.raises(MailError, match="not a saved draft"):
        svc.send_draft(uid, uidvalidity=7)
    with pytest.raises(MailError, match="not a saved draft"):
        svc.update_draft(uid, uidvalidity=7, subject="Mine now")
    assert not sent
