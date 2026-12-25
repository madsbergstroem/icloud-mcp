"""Flagged and Urgent reminders, pinned and Groceries lists, smart lists, templates and image attachments:
what the server sends to the Mac, what it refuses before the Mac is asked, and how the results come back.
All of it lives in the private ReminderKit bridge on the Mac (helper 0.9.8); EventKit exposes none of it,
which the CHANGELOG entry for 0.9.0 already said of attachments and flags in so many words."""
import asyncio
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from icloud_mcp.config import Settings
from icloud_mcp.server import create_server


@pytest.fixture
def s(tmp_path, monkeypatch):
    for k, v in dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="<redacted>", DATA_DIR=str(tmp_path),
                     MCP_PUBLIC_URL="https://mcp.example.com", MCP_OWNER_PASSWORD="<redacted>" * 16, BRIDGE_TOKEN="<redacted>" * 40,
                     ENABLE_REMINDERS="true").items():
        monkeypatch.setenv(k, v)
    return Settings.from_env()


def run(s, tool, args, answer=None):
    seen = []

    async def go():
        mcp, _ = create_server(s)
        mcp._icloud_bridge.call = lambda op, a=None: seen.append((op, a)) or (answer(op, a) if callable(answer) else answer)
        r = await mcp.call_tool(tool, args)
        return json.loads(r.content[0].text)
    return asyncio.run(go()), seen


def test_flagged_and_urgent_cross_the_bridge(s):
    out, seen = run(s, "reminders_update_flagged", {"id": "R1", "flagged": True}, {"id": "R1", "flagged": True})
    assert seen == [("reminder_set_flagged", {"id": "R1", "flagged": True})]
    assert out == {"reminder": {"id": "R1", "flagged": True}}
    out, seen = run(s, "reminders_update_urgent", {"id": "R1", "urgent": False}, {"id": "R1", "urgent": False})
    assert seen == [("reminder_set_urgent", {"id": "R1", "urgent": False})]
    assert out["reminder"]["urgent"] is False


def test_pin_and_groceries_cross_the_bridge(s):
    out, seen = run(s, "reminders_update_list_pinned", {"list_id": "L1", "pinned": True}, {"id": "L1", "pinned": True})
    assert seen == [("reminder_list_set_pinned", {"list_id": "L1", "pinned": True})]
    assert out["list"]["pinned"] is True
    out, seen = run(s, "reminders_update_list_groceries", {"list_name": "Shopping", "groceries": True, "locale": "en_GB"},
                    {"id": "L1", "groceries": True, "grocery_locale": "en_GB"})
    assert seen == [("reminder_list_set_groceries", {"list": "Shopping", "groceries": True, "locale": "en_GB"})]
    assert out["list"]["groceries"] is True


def test_smart_lists_list_create_delete(s):
    out, seen = run(s, "reminders_list_smart_lists", {}, {"smart_lists": [{"id": "S1", "name": "Bills"}]})
    assert seen == [("reminder_smart_lists", {})]
    assert out["smart_lists"][0]["name"] == "Bills" and "notice" in out
    out, seen = run(s, "reminders_create_smart_list", {"name": "Bills", "tags": "bills,home", "flagged": True},
                    {"id": "S1", "name": "Bills"})
    assert seen == [("reminder_smart_list_create", {"name": "Bills", "match": "all", "tags": "bills,home", "flagged": True})]
    assert out == {"created": {"id": "S1", "name": "Bills"}}
    def smart(op, args):
        return {"smart_lists": [{"id": "S1", "name": "Bills"}]} if op == "reminder_smart_lists" else {"deleted": True, "id": "S1"}
    out, seen = run(s, "reminders_delete_smart_list", {"id": "S1"}, smart)
    assert seen == [("reminder_smart_lists", {})]                       # the first call only previews
    assert out["deleted"] is False and out["smart_list"] == {"id": "S1", "name": "Bills"} and out["confirm_token"]
    token = out["confirm_token"]
    with pytest.raises(ToolError, match="confirm_token"):
        run(s, "reminders_delete_smart_list", {"id": "S1", "confirm_token": "bogus"}, smart)
    out, seen = run(s, "reminders_delete_smart_list", {"id": "S1", "confirm_token": token}, smart)
    assert seen == [("reminder_smart_lists", {}), ("reminder_smart_list_delete", {"id": "S1"})]
    assert out["deleted"]["deleted"] is True
    with pytest.raises(ToolError, match="smart list not found"):
        run(s, "reminders_delete_smart_list", {"id": "S9"}, smart)


def test_smart_list_refuses_no_filter_and_bad_values(s):
    with pytest.raises(ToolError, match="at least one filter"):
        run(s, "reminders_create_smart_list", {"name": "Empty"}, {"id": "S1"})
    with pytest.raises(ToolError, match="'all' or 'any'"):
        run(s, "reminders_create_smart_list", {"name": "X", "tags": "a", "match": "some"}, {"id": "S1"})
    with pytest.raises(ToolError, match="high, medium, low, none"):
        run(s, "reminders_create_smart_list", {"name": "X", "priorities": "urgent-ish"}, {"id": "S1"})


def test_templates_list_create_apply_delete(s):
    out, seen = run(s, "reminders_list_templates", {}, {"templates": [{"id": "T1", "name": "Packing", "reminder_count": 4}]})
    assert seen == [("reminder_templates", {})]
    assert out["templates"][0]["reminder_count"] == 4 and "notice" in out
    out, seen = run(s, "reminders_create_template", {"name": "Packing", "list_name": "Trips"}, {"id": "T1", "name": "Packing"})
    assert seen == [("reminder_template_create", {"name": "Packing", "list": "Trips"})]
    assert out["created"]["id"] == "T1"
    out, seen = run(s, "reminders_create_list_from_template", {"id": "T1", "name": "Lisbon"}, {"id": "L9", "template_id": "T1"})
    assert seen == [("reminder_template_apply", {"id": "T1", "name": "Lisbon"})]
    assert out["created"]["id"] == "L9"
    def tmpl(op, args):
        return {"templates": [{"id": "T1", "name": "Packing", "reminder_count": 4}]} if op == "reminder_templates" else {"deleted": True, "id": "T1"}
    out, seen = run(s, "reminders_delete_template", {"id": "T1"}, tmpl)
    assert seen == [("reminder_templates", {})]                          # the first call only previews
    assert out["deleted"] is False and out["template"] == {"id": "T1", "name": "Packing", "reminder_count": 4} and out["confirm_token"]
    token = out["confirm_token"]
    with pytest.raises(ToolError, match="confirm_token"):
        run(s, "reminders_delete_template", {"id": "T1", "confirm_token": "bogus"}, tmpl)
    out, seen = run(s, "reminders_delete_template", {"id": "T1", "confirm_token": token}, tmpl)
    assert seen == [("reminder_templates", {}), ("reminder_template_delete", {"id": "T1"})]
    assert out["deleted"]["deleted"] is True


def test_delete_reminder_previews_then_deletes(s):
    def ans(op, args):
        if args.get("preview"):
            return {"id": "R1", "title": "Milk", "list": "Groceries", "completed": False}
        return {"deleted": "R1", "title": "Milk"}
    out, seen = run(s, "reminders_delete_reminder", {"id": "R1"}, ans)
    assert seen == [("reminder_delete", {"id": "R1", "preview": True})]
    assert out["deleted"] is False and out["reminder"]["title"] == "Milk" and out["reminder"]["list"] == "Groceries" and out["confirm_token"]
    token = out["confirm_token"]
    with pytest.raises(ToolError, match="confirm_token"):
        run(s, "reminders_delete_reminder", {"id": "R1", "confirm_token": "bogus"}, ans)
    out, seen = run(s, "reminders_delete_reminder", {"id": "R1", "confirm_token": token}, ans)
    assert seen == [("reminder_delete", {"id": "R1", "preview": True}), ("reminder_delete", {"id": "R1", "expected": "Milk"})]
    assert out["deleted"]["title"] == "Milk"


def test_attachments_list_and_add_image(s):
    out, seen = run(s, "reminders_list_attachments", {"id": "R1"},
                    {"id": "R1", "attachments": [{"filename": "receipt.png", "type": "public.png", "kind": "image"}]})
    assert seen == [("reminder_attachments", {"id": "R1"})]
    assert out["attachments"][0]["kind"] == "image" and "notice" in out
    out, seen = run(s, "reminders_create_image_attachment", {"id": "R1", "image_base64": "aGVsbG8=", "filename": "receipt.png"},
                    {"id": "R1", "filename": "receipt.png", "width": 10, "height": 10, "bytes": 5})
    assert seen == [("reminder_attachment_add_image", {"id": "R1", "filename": "receipt.png", "image_base64": "aGVsbG8="})]
    assert out["attached"]["width"] == 10
    out, seen = run(s, "reminders_create_file_attachment", {"id": "R1", "file_base64": "aGVsbG8=", "filename": "report.pdf"},
                    {"id": "R1", "filename": "report.pdf", "bytes": 5})
    assert seen == [("reminder_attachment_add_file", {"id": "R1", "filename": "report.pdf", "file_base64": "aGVsbG8="})]
    assert out["attached"]["filename"] == "report.pdf"


def test_the_new_ops_are_in_both_ops_tables():
    import icloud_mcp.bridge as bridge_mod
    for op in ("reminder_set_flagged", "reminder_set_urgent", "reminder_list_set_pinned", "reminder_list_set_groceries",
               "reminder_smart_lists", "reminder_smart_list_create", "reminder_smart_list_delete", "reminder_templates",
               "reminder_template_create", "reminder_template_apply", "reminder_template_delete", "reminder_attachments",
               "reminder_attachment_add_image", "reminder_attachment_add_file"):
        assert op in bridge_mod.OPS
        assert bridge_mod.OP_MIN_HELPER[op] == "0.9.8"
