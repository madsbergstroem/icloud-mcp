"""Photos through the Mac helper: tools only when ENABLE_PHOTOS is on, exactly the given arguments go to the Mac, the size and
limit caps are applied on the server, and the helper runs the PhotoKit program with one JSON argument. The write tools
(favorite, albums, trash) are a second switch, ENABLE_PHOTOS_WRITE, off by default: without it nothing that changes the
library is registered at all, and trashing follows the two-call confirm-token pattern of every permanent delete here."""
import asyncio
import dataclasses
import json

import pytest

from icloud_mcp import bridge as bridge_mod
from icloud_mcp.config import Settings
from icloud_mcp.server import create_server

FOUND = {"photos": [{"id": "ABC/L0/001", "filename": "IMG_0001.HEIC", "media_type": "image", "created": "2026-09-01T12:00:00Z",
                     "width": 4032, "height": 3024, "favorite": False, "hidden": False}], "total_matched": 1, "returned": 1}


@pytest.fixture
def s(tmp_path, monkeypatch):
    for k, v in dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="pw", DATA_DIR=str(tmp_path),
                     MCP_PUBLIC_URL="https://mcp.example.com", MCP_OWNER_PASSWORD="o" * 16, BRIDGE_TOKEN="b" * 40,
                     ENABLE_PHOTOS="true").items():
        monkeypatch.setenv(k, v)
    return Settings.from_env()


def tools(settings):
    async def go():
        mcp, _ = create_server(settings)
        return {t.name for t in await mcp.list_tools()}
    return asyncio.run(go())


def test_photos_tools_exist_only_when_enabled(s):
    assert {"photos_search_photos", "photos_list_albums", "photos_get_photo", "photos_get_photo_data"} <= tools(s)
    assert not {"photos_search_photos", "photos_list_albums", "photos_get_photo", "photos_get_photo_data"} & tools(dataclasses.replace(s, enable_photos=False))
    assert s.bridge_enabled and "icloud_get_helper_status" in tools(s)                 # Photos alone starts the Mac bridge


WRITE_TOOLS = {"photos_set_favorite", "photos_create_album", "photos_add_to_album", "photos_remove_from_album",
               "photos_trash_photo"}
WRITE_OPS = {"photos_set_favorite", "photos_create_album", "photos_album_add", "photos_album_remove", "photos_trash"}


def test_the_operation_table_carries_the_write_operations_at_the_new_helper_version():
    assert {op for op in bridge_mod.OPS if op.startswith("photos_")} == \
        {"photos_search", "photos_albums", "photos_metadata", "photos_data", "photos_status"} | WRITE_OPS
    assert bridge_mod.OP_MIN_HELPER["photos_search"] == "0.9.9"
    assert all(bridge_mod.OP_MIN_HELPER[op] == "0.9.11" for op in WRITE_OPS)


def test_write_tools_are_off_by_default_and_need_the_flag(s, monkeypatch):
    monkeypatch.delenv("ENABLE_PHOTOS_WRITE", raising=False)
    assert Settings.from_env().enable_photos_write is False
    assert not WRITE_TOOLS & tools(s)                                   # the fixture never sets the flag
    on = dataclasses.replace(s, enable_photos_write=True)
    assert WRITE_TOOLS <= tools(on)
    assert not WRITE_TOOLS & tools(dataclasses.replace(on, read_only=True))     # READ_ONLY removes them like any write
    assert not WRITE_TOOLS & tools(dataclasses.replace(on, enable_photos=False))


def test_photos_write_needs_photos_on(tmp_path, monkeypatch):
    for k, v in dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="pw", DATA_DIR=str(tmp_path),
                     MCP_PUBLIC_URL="https://mcp.example.com", MCP_OWNER_PASSWORD="o" * 16, BRIDGE_TOKEN="b" * 40,
                     ENABLE_PHOTOS_WRITE="true").items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit, match="ENABLE_PHOTOS_WRITE needs ENABLE_PHOTOS"):
        Settings.from_env().validate_for_server()


def test_exactly_the_given_arguments_go_to_the_mac_and_caps_are_applied(s):
    seen = []

    async def go():
        mcp, _ = create_server(s)
        mcp._icloud_bridge.call = lambda op, a=None: seen.append((op, a)) or FOUND
        await mcp.call_tool("photos_search_photos", {"after": "2026-09-01", "place": "Utrecht", "limit": 500})
        await mcp.call_tool("photos_list_albums", {})
        await mcp.call_tool("photos_get_photo", {"photo_id": "ABC/L0/001"})
        await mcp.call_tool("photos_get_photo_data", {"photo_id": "ABC/L0/001", "size": "preview", "max_bytes": 99_000_000})
    asyncio.run(go())
    assert seen == [("photos_search", {"after": "2026-09-01", "place": "Utrecht", "limit": 200}),
                    ("photos_albums", {}),
                    ("photos_metadata", {"id": "ABC/L0/001"}),
                    ("photos_data", {"id": "ABC/L0/001", "size": "preview", "max_bytes": 7340032})]


def test_the_helper_runs_the_photos_program_with_one_json_argument():
    import importlib.util
    import pathlib
    path = pathlib.Path(__file__).resolve().parents[1] / "mac-helper" / "icloud_mac_helper.py"
    spec = importlib.util.spec_from_file_location("helper_for_photos", path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    cmd = helper.build_command("photos_search", {"keyword": "screenshot"})
    assert cmd[0].endswith("bin/photos-cli") and cmd[1] == "photos_search" and json.loads(cmd[2]) == {"keyword": "screenshot"}
    assert helper.VERSION == "0.9.11"


def test_instructions_with_photos_name_only_offered_tools(s):
    import re
    mcp, _ = create_server(s)
    offered = {t.name for t in asyncio.run(mcp.list_tools())}
    every = tools(dataclasses.replace(s, enable_reminders=True, enable_notes=True, enable_drive=True, enable_maps=True))
    named = set(re.findall(r"\b(?:" + "|".join(sorted(every, key=len, reverse=True)) + r")\b", mcp.instructions))
    assert "photos_search_photos" in mcp.instructions and named <= offered, named - offered
    assert len(mcp.instructions) <= 10500


META = {"id": "ABC/L0/001", "filename": "IMG_0001.HEIC", "media_type": "image", "created": "2026-09-01T12:00:00Z",
        "width": 4032, "height": 3024, "favorite": False, "hidden": False}


def run_write(s, tool, args, answer=None):
    seen = []

    async def go():
        mcp, _ = create_server(dataclasses.replace(s, enable_photos_write=True))
        mcp._icloud_bridge.call = lambda op, a=None: seen.append((op, a)) or (answer(op, a) if callable(answer) else answer)
        r = await mcp.call_tool(tool, args)
        return json.loads(r.content[0].text)
    return asyncio.run(go()), seen


def test_favorite_and_album_membership_cross_the_bridge(s):
    out, seen = run_write(s, "photos_set_favorite", {"photo_id": "ABC/L0/001", "favorite": True},
                          {"id": "ABC/L0/001", "favorite": True})
    assert seen == [("photos_set_favorite", {"id": "ABC/L0/001", "favorite": True})] and out["favorite"] is True
    out, seen = run_write(s, "photos_add_to_album", {"album_id": "ALB1", "photo_id": "ABC/L0/001"},
                          {"album_id": "ALB1", "id": "ABC/L0/001", "added": True, "removed": False})
    assert seen == [("photos_album_add", {"album_id": "ALB1", "id": "ABC/L0/001"})] and out["added"] is True
    out, seen = run_write(s, "photos_remove_from_album", {"album_id": "ALB1", "photo_id": "ABC/L0/001"},
                          {"album_id": "ALB1", "id": "ABC/L0/001", "added": False, "removed": True})
    assert seen == [("photos_album_remove", {"album_id": "ALB1", "id": "ABC/L0/001"})] and out["removed"] is True


def test_create_album_checks_for_a_duplicate_first(s):
    def bridge(op, a=None):
        return {"albums": [{"id": "ALB1", "title": "Trips", "kind": "album", "subtype": "Album", "count": 3}]} \
            if op == "photos_albums" else {"created": True, "id": "ALB2", "title": a["title"]}
    out, seen = run_write(s, "photos_create_album", {"title": "  Boats "}, bridge)
    assert seen == [("photos_albums", {}), ("photos_create_album", {"title": "Boats"})] and out["id"] == "ALB2"
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError, match="already an album called"):
        run_write(s, "photos_create_album", {"title": "trips"}, bridge)
    with pytest.raises(ToolError, match="1-200 characters"):
        run_write(s, "photos_create_album", {"title": "   "}, bridge)


def test_trashing_a_photo_takes_the_two_calls(s):
    def bridge(op, a=None):
        return META if op == "photos_metadata" else {"trashed": True, "id": a["id"], "filename": "IMG_0001.HEIC"}
    out, seen = run_write(s, "photos_trash_photo", {"photo_id": "ABC/L0/001"}, bridge)
    assert seen == [("photos_metadata", {"id": "ABC/L0/001"})]                       # the first call only previews
    assert out["trashed"] is False and out["photo"]["filename"] == "IMG_0001.HEIC" and out["confirm_token"]
    token = out["confirm_token"]
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError, match="confirm_token"):
        run_write(s, "photos_trash_photo", {"photo_id": "ABC/L0/001", "confirm_token": "bogus"}, bridge)
    out, seen = run_write(s, "photos_trash_photo", {"photo_id": "ABC/L0/001", "confirm_token": token}, bridge)
    assert seen == [("photos_metadata", {"id": "ABC/L0/001"}), ("photos_trash", {"id": "ABC/L0/001"})]
    assert out["trashed"] is True
    # a token minted for this photo does not trash another one, even with the same file name and date
    with pytest.raises(ToolError, match="confirm_token"):
        run_write(s, "photos_trash_photo", {"photo_id": "XYZ/L0/009", "confirm_token": token},
                  lambda op, a=None: {**META, "id": "XYZ/L0/009"} if op == "photos_metadata" else {"trashed": True})
