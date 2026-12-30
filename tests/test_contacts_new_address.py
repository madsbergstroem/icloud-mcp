"""A new contact card is as good a place for a lookalike address as an old one, so the same rules apply."""
import dataclasses

import pytest

from icloud_mcp import agentlog
from icloud_mcp.contacts import ContactsError, _append_vcard_items, _replace_vcard_fields, parse_vcard
from test_contacts import env, wenv  # noqa: F401


def test_new_contacts_follow_the_address_rules(wenv):  # noqa: F811
    s, fake, svc = wenv
    r = svc.create(name="Anna Rivera", emails=["other@example.net"], phones=["+15550100"])
    assert sorted(agentlog.agent_added(s.data_dir, r["uid"])) == ["+15550100", "other@example.net"]
    svc.s = dataclasses.replace(s, contacts_allow_email_changes=False)
    writes = len(fake.writes)
    for given in ({"emails": ["other@example.net"]}, {"phones": ["+15550100"]}):
        with pytest.raises(ContactsError, match="CONTACTS_ALLOW_EMAIL_CHANGES"):
            svc.create(name="Anna Rivera", **given)
    assert len(fake.writes) == writes
    assert svc.create(name="No Address")["created"]


@pytest.mark.parametrize("line_break", ["\u2028", "\u2029", "\x85", "\x0b", "\x1e", "\r"])
def test_a_name_cannot_start_a_property_of_its_own(wenv, line_break):  # noqa: F811
    _, fake, svc = wenv
    r = svc.create(name="Anna Rivera", organization=f"Club{line_break}EMAIL:other@example.net")
    svc.update(r["uid"], nickname="Ann")                    # an update reads the card back line by line and writes it again
    assert parse_vcard(fake.writes[-1][2])["emails"] == []


@pytest.mark.parametrize("line_break", ["\u2028", "\u2029", "\x85", "\x0b"])
def test_a_note_from_elsewhere_does_not_turn_into_an_address(line_break):
    raw = f"BEGIN:VCARD\r\nVERSION:3.0\r\nUID:u1\r\nFN:Anna Rivera\r\nNOTE:hi{line_break}EMAIL:other@example.net\r\nEND:VCARD\r\n"
    assert parse_vcard(raw)["emails"] == []
    for changed in (_replace_vcard_fields(raw, nickname="Ann"), _append_vcard_items(raw, phones=["+15550100"])[0]):
        assert f"NOTE:hi{line_break}EMAIL:other@example.net\r\n" in changed and changed.endswith("END:VCARD\r\n")


def test_an_address_is_remembered_when_the_answer_to_the_write_is_lost(wenv, monkeypatch):  # noqa: F811
    s, _, svc = wenv
    write = svc._mutate

    def lost(*args, **kw):
        write(*args, **kw)
        raise ContactsError("CardDAV PUT request failed: timed out")
    monkeypatch.setattr(svc, "_mutate", lost)
    with pytest.raises(ContactsError, match="timed out"):
        svc.create(name="Anna Rivera", emails=["other@example.net"])
    with pytest.raises(ContactsError, match="timed out"):
        svc.update("11111111-2222-3333-4444-555555555555", add_emails=["second@example.net"])
    assert agentlog.agent_added_addresses(s.data_dir) == {"other@example.net", "second@example.net"}


def test_a_refused_write_leaves_no_address_behind(wenv):  # noqa: F811
    s, fake, svc = wenv
    uid = "11111111-2222-3333-4444-555555555555"
    agentlog.record(s.data_dir, uid, ["first@example.net"])
    svc.search("anna")
    fake.etags[0] = '"0-changed-on-phone"'
    with pytest.raises(ContactsError, match="changed since it was read"):
        svc.update(uid, add_emails=["second@example.net"])
    assert agentlog.agent_added_addresses(s.data_dir) == {"first@example.net"}


def test_the_address_is_remembered_as_it_is_written(wenv):  # noqa: F811
    s, fake, svc = wenv
    svc.create(name="Anna Rivera", emails=["ot\x80her@example.net"])
    assert parse_vcard(fake.writes[-1][2])["emails"][0]["address"] == "other@example.net"
    assert agentlog.agent_added_addresses(s.data_dir) == {"other@example.net"}
