#!/usr/bin/env python3
"""icloud-mac-helper: lets the icloud-mcp server use Reminders and Notes on this Mac.

It connects OUT to the server's private HTTPS port and asks for work. It opens no listening port. It performs only the fixed
operations in OPS. Reminders operations run bin/reminders-eventkit (EventKit, built from eventkit/ by install.sh); Notes operations
run a static script in ops/. Either way the arguments travel as ONE JSON argv entry, never as code.
The server is identified by a pinned certificate fingerprint and authenticated with a bearer token.

Portions of the ops/ scripts are adapted from MrGo2/icloud-mcp (MIT), see THIRD_PARTY_NOTICES.md.
Only the Python standard library is used, so it runs on the python3 that ships with the macOS command line tools.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import datetime
import hashlib
import hmac
import http.client
import io
import json
import os
import platform
import plistlib
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

VERSION = "0.9.11"
HERE = os.path.dirname(os.path.abspath(__file__))
OPS_DIR = os.path.join(HERE, "ops")
DEFAULT_CONFIG = os.path.expanduser("~/.config/icloud-mac-helper/config.json")
OSASCRIPT, LAUNCHCTL = "/usr/bin/osascript", "/bin/launchctl"    # Apple's own binaries by absolute path, never resolved through PATH
MAX_OUTPUT = 12 * 1024 * 1024       # largest script result accepted (drive_get_file hands over files of up to 7 MB, base64-encoded)
MAX_RESPONSE = 4 * 1024 * 1024      # largest server response accepted (a drive_write job carries up to 500,000 characters, UTF-8)

# The fixed operations, identical to the server's table (tests keep them in sync): name -> {argument: (type, required, max)}.
OPS = {
    # Reminders
    "reminder_lists": {},
    "reminders_list": {"list": ("str", False, 200), "list_id": ("str", False, 200), "query": ("str", False, 200), "refresh": ("bool", False, 0),
                       "limit": ("int", False, 200), "completed": ("str", False, 4), "completed_since": ("iso", False, 40),
                       "completed_before": ("iso", False, 40)},
    "reminder_create": {"title": ("str", True, 500), "list": ("str", False, 200), "list_id": ("str", False, 200), "notes": ("str", False, 20000), "due": ("iso", False, 40),
                        "priority": ("int", False, 9), "repeat": ("str", False, 300), "alerts_before": ("str", False, 200),
                        "alerts_at": ("str", False, 600), "url": ("str", False, 2000), "tags": ("str", False, 500),
                        "location_latitude": ("str", False, 20), "location_longitude": ("str", False, 20),
                        "location_title": ("str", False, 200), "location_radius_meters": ("int", False, 100000),
                        "location_proximity": ("str", False, 6),
                        "section": ("str", False, 200), "section_id": ("str", False, 200)},
    "reminder_sections": {"list": ("str", False, 200), "list_id": ("str", False, 200)},
    "reminder_section_create": {"name": ("str", True, 200), "list": ("str", False, 200), "list_id": ("str", False, 200)},
    "reminder_section_set": {"id": ("str", True, 500), "section": ("str", False, 200), "section_id": ("str", False, 200),
                             "clear_section": ("bool", False, 0)},
    "reminder_subtasks": {"id": ("str", True, 500)},
    "reminder_set_flagged": {"id": ("str", True, 500), "flagged": ("bool", True, 0)},
    "reminder_set_urgent": {"id": ("str", True, 500), "urgent": ("bool", True, 0)},
    "reminder_list_set_pinned": {"list": ("str", False, 200), "list_id": ("str", False, 200), "pinned": ("bool", True, 0)},
    "reminder_list_set_groceries": {"list": ("str", False, 200), "list_id": ("str", False, 200), "groceries": ("bool", True, 0),
                                    "locale": ("str", False, 40)},
    "reminder_smart_lists": {},
    "reminder_smart_list_create": {"name": ("str", True, 200), "match": ("str", False, 3), "tags": ("str", False, 500),
                                   "priorities": ("str", False, 100), "flagged": ("bool", False, 0)},
    "reminder_smart_list_delete": {"id": ("str", True, 500)},
    "reminder_templates": {},
    "reminder_template_create": {"name": ("str", True, 200), "list": ("str", False, 200), "list_id": ("str", False, 200),
                                 "include_completed": ("bool", False, 0)},
    "reminder_template_apply": {"id": ("str", True, 500), "name": ("str", False, 200)},
    "reminder_template_delete": {"id": ("str", True, 500)},
    "reminder_attachments": {"id": ("str", True, 500)},
    "reminder_attachment_add_image": {"id": ("str", True, 500), "filename": ("str", False, 200),
                                      "image_base64": ("str", True, 7000000)},
    "reminder_attachment_add_file": {"id": ("str", True, 500), "filename": ("str", True, 200),
                                     "file_base64": ("str", True, 7000000)},
    "reminder_subtask_create": {"id": ("str", True, 500), "title": ("str", True, 500), "notes": ("str", False, 20000),
                                "due": ("iso", False, 40), "priority": ("int", False, 9)},
    "reminder_update": {"id": ("str", True, 500), "title": ("str", False, 500), "notes": ("str", False, 20000), "due": ("iso", False, 40),
                        "clear_due": ("bool", False, 0), "priority": ("int", False, 9), "repeat": ("str", False, 300),
                        "clear_repeat": ("bool", False, 0), "alerts_before": ("str", False, 200), "alerts_at": ("str", False, 600),
                        "url": ("str", False, 2000), "tags": ("str", False, 500),
                        "location_latitude": ("str", False, 20), "location_longitude": ("str", False, 20),
                        "location_title": ("str", False, 200), "location_radius_meters": ("int", False, 100000),
                        "location_proximity": ("str", False, 6), "clear_location": ("bool", False, 0)},
    "reminder_complete": {"id": ("str", True, 500), "completed": ("bool", False, 0)},
    "reminder_delete": {"id": ("str", True, 500), "preview": ("bool", False, 0), "expected": ("str", False, 500)},
    "reminder_move": {"id": ("str", True, 500), "list": ("str", False, 200), "list_id": ("str", False, 200)},
    "reminder_list_create": {"name": ("str", True, 200), "account": ("str", False, 200)},
    "reminder_list_update": {"list_id": ("str", True, 200), "name": ("str", True, 200)},
    "reminder_list_delete": {"list_id": ("str", True, 200), "name": ("str", True, 200), "delete_reminders": ("bool", False, 0),
                             "preview": ("bool", False, 0), "expected": ("int", False, 10000000)},
    # Notes
    "note_folders": {},
    "notes_list": {"folder": ("str", False, 200), "query": ("str", False, 200), "search_body": ("bool", False, 0), "limit": ("int", False, 100)},
    "note_read": {"id": ("str", True, 500), "max_chars": ("int", False, 100000), "format": ("str", False, 8)},
    "note_create": {"title": ("str", True, 500), "body": ("str", False, 100000), "folder": ("str", False, 200), "format": ("str", False, 8)},
    "note_delete": {"id": ("str", True, 500), "title": ("str", True, 500)},
    "note_folder_create": {"name": ("str", True, 200), "account": ("str", False, 200), "parent_id": ("str", False, 500)},
    "note_move": {"id": ("str", True, 500), "title": ("str", True, 500), "folder_id": ("str", False, 500), "folder": ("str", False, 200)},
    "note_update": {"id": ("str", True, 500), "title": ("str", True, 500), "expected_hash": ("str", True, 8), "text": ("str", True, 100000),
                    "mode": ("str", True, 7), "format": ("str", False, 8), "heading": ("str", False, 200), "section_action": ("str", False, 7)},
    "note_checklist_restore": {"id": ("str", True, 500), "title": ("str", True, 500)},
    # Notes attachments: answered by the notes bridge itself (bin/notes-bridge), never by a script; see NOTES_BRIDGE_OPS.
    "note_attachments": {"id": ("str", True, 500)},
    "note_attachment_data": {"id": ("str", True, 500), "attachment_id": ("str", True, 100), "max_bytes": ("int", False, 7340032)},
    "note_attachment_add": {"id": ("str", True, 500), "uti": ("str", True, 200), "filename": ("str", True, 500), "content_base64": ("str", True, 10000000)},
    # Notes pin, tags and smart folders: answered by the notes bridge itself (bin/notes-bridge), never by a script; see NOTES_BRIDGE_OPS.
    "note_meta": {"id": ("str", True, 500)},
    "note_set_pinned": {"id": ("str", True, 500), "pinned": ("bool", True, 0)},
    "note_tag_add": {"id": ("str", True, 500), "tag": ("str", True, 100)},
    "note_tag_remove": {"id": ("str", True, 500), "tag": ("str", True, 100)},
    "note_tags": {},
    "notes_by_tag": {"tag": ("str", True, 100), "limit": ("int", False, 100)},
    "note_smart_folders": {},
    "note_smart_folder_create": {"name": ("str", True, 200), "tags": ("str", True, 500)},
    # iCloud Drive (paths are relative to the Drive; see ops/drive.py)
    "drive_list": {"path": ("str", False, 1000), "include_hidden": ("bool", False, 0), "limit": ("int", False, 1000)},
    "drive_search": {"query": ("str", True, 200), "path": ("str", False, 1000), "limit": ("int", False, 200)},
    "drive_search_content": {"query": ("str", True, 200), "path": ("str", False, 1000), "limit": ("int", False, 100),
                             "download": ("bool", False, 0)},
    "drive_info": {"path": ("str", True, 1000)},
    "drive_read": {"path": ("str", True, 1000), "max_chars": ("int", False, 200000), "offset": ("int", False, 50000000)},
    "drive_get_file": {"path": ("str", True, 1000), "max_bytes": ("int", False, 7340032)},
    "drive_write": {"path": ("str", True, 1000), "content": ("str", False, 500000), "overwrite": ("bool", False, 0)},
    "drive_mkdir": {"path": ("str", True, 1000)},
    "drive_move": {"path": ("str", True, 1000), "to": ("str", True, 1000)},
    "drive_trash": {"path": ("str", True, 1000)},
    # Apple Maps (bin/maps-cli, MapKit; addresses, names or "lat,lon" given by the agent, never the Mac's own location)
    "maps_travel_time": {"origin": ("str", True, 500), "destination": ("str", True, 500), "mode": ("str", False, 10),
                         "depart_at": ("iso", False, 40), "arrive_at": ("iso", False, 40), "alternatives": ("bool", False, 0)},
    "maps_search": {"query": ("str", True, 200), "near": ("str", False, 500), "limit": ("int", False, 20)},
    # Photos (bin/photos-cli, PhotoKit; search, albums, metadata and image data from the owner's own library, plus write
    # operations the server only ever sends when its Photos write tools are registered: ENABLE_PHOTOS_WRITE, off by default)
    "photos_search": {"after": ("iso", False, 40), "before": ("iso", False, 40), "person": ("str", False, 200),
                      "place": ("str", False, 200), "keyword": ("str", False, 200), "album_id": ("str", False, 500),
                      "media_type": ("str", False, 10), "favorites_only": ("bool", False, 0), "limit": ("int", False, 200)},
    "photos_albums": {},
    "photos_metadata": {"id": ("str", True, 500)},
    "photos_data": {"id": ("str", True, 500), "size": ("str", False, 10), "max_bytes": ("int", False, 7340032)},
    "photos_status": {},
    "photos_set_favorite": {"id": ("str", True, 500), "favorite": ("bool", True, 0)},
    "photos_create_album": {"title": ("str", True, 200)},
    "photos_album_add": {"album_id": ("str", True, 500), "id": ("str", True, 500)},
    "photos_album_remove": {"album_id": ("str", True, 500), "id": ("str", True, 500)},
    "photos_trash": {"id": ("str", True, 500)},
    # iMessage (ops/imessage.py; the owner's own ~/Library/Messages/chat.db, read-only)
    "imessage_chats": {"limit": ("int", False, 1000), "since": ("iso", False, 40), "include_archived": ("bool", False, 0),
                       "exclude": ("str", False, 4000)},
    "imessage_read": {"chat_id": ("str", True, 300), "limit": ("int", False, 500), "before_id": ("int", False, 9007199254740991),
                      "since": ("iso", False, 40), "exclude": ("str", False, 4000)},
    "imessage_search": {"query": ("str", True, 200), "chat_id": ("str", False, 300), "limit": ("int", False, 200),
                        "since": ("iso", False, 40), "before": ("iso", False, 40), "exclude": ("str", False, 4000)},
    "imessage_send": {"chat_id": ("str", False, 300), "handle": ("str", False, 300), "text": ("str", True, 10000)},
    # Shortcuts (only names on BOTH the server's SHORTCUTS_ALLOW and the Mac's own shortcuts-allow.txt run; see ops/shortcut.py)
    "shortcut_run": {"name": ("str", True, 200), "input": ("str", False, 20000)},
    # Apple Health (ops/health.py; exports the owner's iPhone writes to the Shortcuts app's iCloud folder, kept in a private store here)
    "health_summary": {"start": ("iso", True, 40), "end": ("iso", False, 40)},
    "health_day": {"date": ("iso", True, 40), "metric": ("str", True, 40)},
    "health_workouts": {"start": ("iso", False, 40), "end": ("iso", False, 40), "activity": ("str", False, 80),
                        "limit": ("int", False, 500)},
    "health_status": {},
    "health_refresh": {},
}
# Reminders: one EventKit binary, one process per operation (measured ~21 ms fixed cost, 20-40 ms per operation end to end, against
# 0.5-22 s for the JXA scripts, which scan a whole list per request). There is deliberately NO fallback to the JXA Reminders scripts:
# they use "x-apple-reminder://" ids and a position cache, so a silent fallback would reject ids handed out by EventKit and hide a broken
# install behind 20-second requests. The JXA Reminders scripts stay in ops/ only as reference for what EventKit cannot do (tags,
# attachments); sections and subtasks are done by the EventKit program itself through the private ReminderKit bridge. Nothing here runs them.
EVENTKIT_BIN = os.path.join(HERE, "bin", "reminders-eventkit")
# Notes checklists: a small program built by install.sh like the Reminders one. It is not an operation of its
# own: run_op() runs it around the Notes operations (see _note_read/_note_create/_note_update below), because
# checklist state is part of a note operation and the JXA scripts are static — they never start a program.
NOTES_BIN = os.path.join(HERE, "bin", "notes-bridge")
# Operations the notes bridge answers on its own, with no JXA script: attachment listing and fetching live in Notes'
# private data model, like checklist state, and the scripting interface cannot return an attachment's bytes at all.
NOTES_BRIDGE_OPS = frozenset({"note_attachments", "note_attachment_data", "note_attachment_add", "note_meta", "note_set_pinned",
                              "note_tag_add", "note_tag_remove", "note_tags", "notes_by_tag", "note_smart_folders", "note_smart_folder_create"})
# Apple Maps: travel times and place search through MapKit, a small program built by install.sh like the Reminders one.
MAPS_BIN = os.path.join(HERE, "bin", "maps-cli")
MAPS_OPS = frozenset({"maps_travel_time", "maps_search"})
# Photos: read-only search, albums, metadata and image data through PhotoKit, a small program built by install.sh like the Maps one.
PHOTOS_BIN = os.path.join(HERE, "bin", "photos-cli")
PHOTOS_OPS = frozenset({"photos_search", "photos_albums", "photos_metadata", "photos_data", "photos_status",
                        "photos_set_favorite", "photos_create_album", "photos_album_add", "photos_album_remove",
                        "photos_trash"})
PHOTOS_GRANT = 'Photos access for "iCloud Mac Helper (Photos)" (System Settings > Privacy & Security > Photos)'
# iMessage: the owner's own Messages history, read by a fixed script with Apple's Python, like iCloud Drive.
IMESSAGE_SCRIPT = os.path.join(OPS_DIR, "imessage.py")
IMESSAGE_OPS = frozenset({"imessage_chats", "imessage_read", "imessage_search", "imessage_send"})
# iCloud Drive: plain file operations, run by Apple's own Python (the one running this helper) from a fixed script with one JSON argument.
DRIVE_SCRIPT = os.path.join(OPS_DIR, "drive.py")
DRIVE_OPS = frozenset(op for op in OPS if op.startswith("drive_"))
# Shortcuts: one fixed script, run by the same Apple Python, which checks the Mac's own allowlist before `shortcuts run`.
SHORTCUT_SCRIPT = os.path.join(OPS_DIR, "shortcut.py")
SHORTCUT_OPS = frozenset({"shortcut_run"})
# Apple Health: one fixed script, run by the same Apple Python; the refresh command it may run is set on the Mac only.
HEALTH_SCRIPT = os.path.join(OPS_DIR, "health.py")
HEALTH_OPS = frozenset(op for op in OPS if op.startswith("health_"))
EVENTKIT_OPS = frozenset({"reminder_lists", "reminders_list", "reminder_create", "reminder_update", "reminder_complete", "reminder_delete", "reminder_move",
                          "reminder_list_create", "reminder_list_update", "reminder_list_delete",
                          "reminder_sections", "reminder_section_create", "reminder_section_set", "reminder_subtasks", "reminder_subtask_create",
                          "reminder_set_flagged", "reminder_set_urgent", "reminder_list_set_pinned", "reminder_list_set_groceries",
                          "reminder_smart_lists", "reminder_smart_list_create", "reminder_smart_list_delete", "reminder_templates",
                          "reminder_template_create", "reminder_template_apply", "reminder_template_delete", "reminder_attachments",
                          "reminder_attachment_add_image", "reminder_attachment_add_file"})
REMINDERS_GRANT = 'Full Access to Reminders for "iCloud Mac Helper (Reminders)" (System Settings > Privacy & Security > Reminders)'
OP_FILES = {
    "note_folders": "note_folders.js", "notes_list": "notes_list.js", "note_read": "note_read.js", "note_create": "note_create.js",
    "note_delete": "note_delete.js", "note_folder_create": "note_folder_create.js", "note_move": "note_move.js", "note_update": "note_update.js",
    "note_checklist_restore": "note_checklist_restore.js",
}

_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?\Z")


def _iso_ok(value):
    """A well-formed ISO 8601 date or date-time that is also a REAL date and time (identical to the server's check)."""
    m = _ISO.match(value)
    if not m:
        return False
    try:
        datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return False
    if m.group(4) is not None and not (int(m.group(4)) <= 23 and int(m.group(5)) <= 59 and (m.group(6) is None or int(m.group(6)) <= 59)):
        return False
    off = m.group(7)
    return not (off and off != "Z" and (int(off[1:3]) > 23 or int(off[-2:]) > 59))


class HelperError(Exception):
    pass


def validate_args(op, args):
    spec = OPS.get(op)
    if spec is None:
        raise HelperError("unknown operation %r" % (op,))
    args = {} if args is None else args
    if not isinstance(args, dict):
        raise HelperError("arguments must be an object")
    clean = {}
    for key, value in args.items():
        if key not in spec:
            raise HelperError("operation %s does not take %r" % (op, key))
        kind, _required, limit = spec[key]
        if value is None:
            clean[key] = None
        elif kind == "str":
            if not isinstance(value, str) or len(value) > limit:
                raise HelperError("%s must be text of at most %d characters" % (key, limit))
            clean[key] = value
        elif kind == "int":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
                raise HelperError("%s must be a whole number between 0 and %d" % (key, limit))
            clean[key] = value
        elif kind == "bool":
            if not isinstance(value, bool):
                raise HelperError("%s must be true or false" % key)
            clean[key] = value
        elif kind == "iso":
            if not isinstance(value, str) or len(value) > 40 or not _iso_ok(value):
                raise HelperError("%s must be an ISO 8601 date or date-time" % key)
            clean[key] = value
        else:
            raise HelperError("unsupported argument type %s" % kind)
    missing = [k for k, (_t, required, _m) in spec.items() if required and clean.get(k) is None]
    if missing:
        raise HelperError("operation %s needs: %s" % (op, ", ".join(missing)))
    return clean


def _friendly(stderr):
    text = stderr.strip()
    if "-1743" in text or "Not authorized" in text:
        return ("macOS has not allowed this helper to control the app. Open System Settings > Privacy & Security > Automation and "
                "enable it for the helper (python3 / osascript), then try again.")
    if "-1728" in text or "-1719" in text:
        return "the requested list, folder or item was not found"
    # Our own scripts raise readable errors ("several lists are named ...", "invalid due date"): show that text without osascript's wrapping.
    last = text.splitlines()[-1] if text else ""
    m = re.search(r"execution error: (?:Error: )?(.+?)(?: \(-?\d+\))?\s*$", last)
    return (m.group(1) if m else text)[:300] or "the script failed"


def explain(e):
    """Turn a low-level network error into something a person can act on."""
    if isinstance(e, OSError) and getattr(e, "errno", None) in (65, 113):        # EHOSTUNREACH on macOS / Linux
        return ("%s. On macOS this usually means the local network is blocked for this program (macOS does that to third-party Python). "
                "Use Apple's own /usr/bin/python3 (install it with: xcode-select --install), or allow it in System Settings > Privacy & "
                "Security > Local Network. Also check the server address and that this Mac is on the home network or VPN." % e)
    return str(e)


def build_command(op, args):
    """The exact command line: a fixed program (the EventKit binary, or osascript with a static script file) plus ONE JSON argument.
    No -e, no generated source."""
    payload = json.dumps(args, separators=(",", ":"))
    if op in EVENTKIT_OPS:
        return [EVENTKIT_BIN, op, payload]
    if op in MAPS_OPS:
        return [MAPS_BIN, op, payload]
    if op in PHOTOS_OPS:
        return [PHOTOS_BIN, op, payload]
    if op in DRIVE_OPS:
        return [sys.executable, "-I", DRIVE_SCRIPT, op, payload]
    if op in IMESSAGE_OPS:
        return [sys.executable, "-I", IMESSAGE_SCRIPT, op, payload]
    if op in SHORTCUT_OPS:
        return [sys.executable, "-I", SHORTCUT_SCRIPT, op, payload]
    if op in HEALTH_OPS:
        return [sys.executable, "-I", HEALTH_SCRIPT, op, payload]
    return [OSASCRIPT, "-l", "JavaScript", os.path.join(OPS_DIR, OP_FILES[op]), payload]


_NOTES_LIST_SECONDS = 30.0      # Notes listing through JXA is the slow path (0.5 to 22 s); a repeat within this time is served from here
_NOTES_WRITES = frozenset({"note_create", "note_delete", "note_move", "note_update", "note_folder_create", "note_checklist_restore", "note_attachment_add",
                           "note_set_pinned", "note_tag_add", "note_tag_remove", "note_smart_folder_create"})
_NOTES_CACHE = {}


def run_op(op, args, timeout=60, extra=None):
    """run_one(), with notes_list results kept for _NOTES_LIST_SECONDS and dropped by any Notes write.
    The three note operations that can meet a checklist go through the _note_* wrappers below, which
    run the notes bridge around the JXA script (checklist state is not in a note's body, and the
    scripts themselves are static: they never start a program)."""
    if op in _NOTES_WRITES:
        _NOTES_CACHE.clear()
    if extra is None and op in NOTES_BRIDGE_OPS:
        return _bridge_op(op, args, timeout)
    if extra is None and op == "note_read":
        return _note_read(args, timeout)
    if extra is None and op == "note_create":
        return _note_create(args, timeout)
    if extra is None and op == "note_update":
        return _note_update(args, timeout)
    if op == "notes_list" and extra is None:
        key = json.dumps(args, sort_keys=True, default=str)
        hit = _NOTES_CACHE.get(key)
        if hit is not None and time.monotonic() - hit[0] < _NOTES_LIST_SECONDS:
            return hit[1]
        out = run_one(op, args, timeout)
        if out[0]:
            _NOTES_CACHE[key] = (time.monotonic(), out)
        return out
    return run_one(op, args, timeout, extra)


def _run_notes_bridge(op, args, timeout=60):
    """Run the notes bridge program (bin/notes-bridge) once. Returns (ok, result, error); a missing
    program is an error starting with "missing", so callers can tell 'not installed' (an install from
    before checklists: keep the old behaviour) from 'installed but failed' (fail closed)."""
    try:
        proc = subprocess.run([NOTES_BIN, op, json.dumps(args)], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=min(timeout, 30))
    except (FileNotFoundError, PermissionError):
        return False, None, "missing: the Notes program (bin/notes-bridge) is not installed; run install.sh on this Mac"
    except subprocess.TimeoutExpired:
        return False, None, "the Notes program did not finish in time"
    if proc.returncode != 0:
        return False, None, proc.stderr.decode("utf-8", "replace").strip() or "the Notes program failed"
    try:
        return True, json.loads(proc.stdout.decode("utf-8")), None
    except ValueError:
        return False, None, "the Notes program returned something unreadable"


def _bridge_checklist(note_id, timeout):
    """The note's checklist items through the bridge: (items, error). items is None when the bridge
    is not installed; an installed bridge that cannot answer is an error, never a guess."""
    ok, result, error = _run_notes_bridge("note_paragraphs", {"id": note_id}, timeout)
    if not ok:
        if error.startswith("missing"):
            return None, None
        return None, error
    if not result.get("has_checklist"):
        return [], None
    return [p for p in result.get("paragraphs", []) if p.get("checklist")], None


def _bridge_op(op, args, timeout):
    """An operation the notes bridge answers on its own (note_attachments and friends): the arguments are validated
    here, exactly like every other operation, and the bridge program is the whole implementation."""
    try:
        clean = validate_args(op, args)
    except HelperError as e:
        return False, None, str(e)
    return _run_notes_bridge(op, clean, timeout)


def _bridge_attachments(note_id, timeout):
    """The note's attachments through the bridge: (entries, error). entries is None when the bridge
    is not installed (an install from before attachments: callers fall back to the old behaviour);
    an installed bridge that cannot answer is an error, never a guess."""
    ok, result, error = _run_notes_bridge("note_attachments", {"id": note_id}, timeout)
    if not ok:
        if error.startswith("missing"):
            return None, None
        return None, error
    return result.get("attachments", []), None


def _bridge_meta(note_id, timeout):
    """The note's pin state and tags through the bridge: the meta dict, or None when the bridge is
    not installed or cannot answer. Meta is additive on a read (pin and tags are not in a note's
    body), so a read never fails over it; the write operations answer through the bridge itself."""
    ok, result, _error = _run_notes_bridge("note_meta", {"id": note_id}, timeout)
    return result if ok and isinstance(result, dict) else None


def _note_read(args, timeout):
    """A Markdown read gets the note's checklist items from the bridge, handed to the script as an
    extra argument (the script merges them into the Markdown and covers them in its hash). Without
    a bridge the read is exactly what it was before checklists. Every read also carries the note's
    pin state and tags from the bridge when it can answer (is_pinned, tags), because neither is in
    the note's body and the scripting interface cannot see them at all."""
    if (args.get("format") or "plain") != "markdown":
        ok, result, error = run_one("note_read", args, timeout)
    else:
        items, _ = _bridge_checklist(args.get("id", ""), timeout)
        ok, result, error = run_one("note_read", args, timeout, {"checklist": items} if items else None)
    if ok and isinstance(result, dict) and not result.get("locked"):
        meta = _bridge_meta(args.get("id", ""), timeout)
        if meta is not None:
            result["is_pinned"] = bool(meta.get("is_pinned"))
            result["tags"] = [t.get("display", "") for t in meta.get("tags", []) if isinstance(t, dict)]
    return ok, result, error


def _note_create(args, timeout):
    """The create script reports the checklist items of a Markdown body in its result; the bridge
    turns those paragraphs into real checklist items. If that cannot be done the note is removed
    again, so a create never leaves a fake checklist behind."""
    ok, result, error = run_one("note_create", args, timeout)
    if not ok or not isinstance(result, dict):
        return ok, result, error
    items = result.pop("checklist_items", None)
    if not items:
        return ok, result, error
    bok, _, berr = _run_notes_bridge("note_checklist_apply", {"id": result["id"], "items": items}, timeout)
    if bok:
        return True, result, None
    run_one("note_delete", {"id": result["id"], "title": result["title"]}, timeout)
    if berr.startswith("missing"):
        return False, None, "checklists need the Mac helper's notes bridge, which was not found. Update the Mac helper. Nothing was created."
    return False, None, "the note's checklists could not be made (%s), so the note was removed again. Nothing was created." % berr


def _brief(error):
    """An underlying error for use inside a longer message: the server keeps 500 characters of the whole, some errors quote note
    text, and their "Nothing was changed" is about their own step."""
    text = " ".join(str(error or "unknown").replace("Nothing was changed.", "").split())
    return text if len(text) <= 100 else text[:100] + "..."


def _undo_note(args, old_items, reason, timeout):
    """Put the note back from the backup its update took, then its old checklist items. Returns the failure to report, which
    starts with the state the note is in now."""
    ok, _, error = run_one("note_checklist_restore", {"id": args["id"], "title": args["title"]}, timeout)
    if not ok:
        return False, None, ("The note HAS changed and its old text could not be put back: check it in Notes. The old text is in "
                             "~/Library/Application Support/icloud-mac-helper/note-backups. Why it was to be undone: %s. "
                             "Why that failed: %s" % (_brief(reason), _brief(error)))
    if old_items:
        ok, _, error = _run_notes_bridge("note_checklist_apply", {"id": args["id"], "items": old_items}, timeout)
        if not ok:
            return False, None, ("The note's text was put back, but its checklist items could not be. Read the note again before "
                                 "editing it. Why it was undone: %s. Why the items failed: %s" % (_brief(reason), _brief(error)))
    return False, None, "%s, so the change was undone. Nothing was changed." % reason


def _note_update(args, timeout):
    """The update script decides; the bridge work comes back in its result and is carried out here:
    bridge_set flips items on an otherwise untouched note, bridge_apply puts a rewrite's items
    back. A failed apply restores the backup the script took (note_checklist_restore) and puts the
    old items back, so the change is reported as not made. Attachments are checked the same way:
    the bridge's list from before the rewrite is handed to the script (which carries every
    attachment's HTML block over and counts them again after writing) and is compared with the
    list from after it; an attachment the rewrite lost undoes the change exactly like a checklist
    that could not be put back."""
    items, error = _bridge_checklist(args.get("id", ""), timeout)
    if error is not None:
        return False, None, "could not check the note for checklists (%s). Nothing was changed." % error
    atts, aerror = _bridge_attachments(args.get("id", ""), timeout)
    if aerror is not None:
        return False, None, "could not check the note for attachments (%s). Nothing was changed." % aerror
    extra = {}
    if items is not None:
        extra["checklist_current"] = items
    if atts is not None:
        # The attachments the script must account for in the note's text: the ones in document
        # order (gallery photos sit under their gallery, not in the text themselves), tables aside
        # (a table is carried by its Markdown, as before).
        extra["attachments_expected"] = len([e for e in atts if not e.get("is_table") and "parent" not in e])
    ok, result, err = run_one("note_update", args, timeout, extra or None)
    if not ok or not isinstance(result, dict):
        return ok, result, err
    att_ids = {e["id"] for e in atts if not e.get("is_table")} if atts else set()
    old_items = result.get("checklist_old", [])

    def attachments_kept():
        """None when every attachment from before the rewrite is still there afterwards, else a
        failure tuple: the change is undone from the backup, with the old checklist items put
        back, and reported as not made."""
        if not att_ids:
            return None

        def undo(reason):
            return _undo_note(args, old_items, reason, timeout)

        after, aerr2 = _bridge_attachments(args["id"], timeout)
        if aerr2 is not None or after is None:
            return undo("the note's attachments could not be checked after the rewrite (%s)"
                        % (aerr2 or "the notes bridge was not found"))
        missing = att_ids - {e["id"] for e in after if not e.get("is_table")}
        if not missing:
            return None
        return undo("the rewrite would have lost %d attachment(s)" % len(missing))

    if "bridge_set" in result:
        toggles = result.pop("bridge_set")
        if toggles:
            sok, _, serr = _run_notes_bridge("note_checklist_set", {"id": args["id"], "items": toggles}, timeout)
            if not sok:
                return False, None, "the checklist could not be updated (%s). Nothing was changed." % serr
        return True, result, None          # nothing was rewritten, so no attachment can be lost
    if "bridge_apply" in result:
        apply_items = result.pop("bridge_apply")
        result.pop("checklist_old", None)
        # Survival is checked BEFORE the new checklist states are applied: when an attachment
        # was lost, the undo then only has to put the body back — the checklist was never touched.
        lost = attachments_kept()
        if lost is not None:
            return lost
        aok, _, aerr = _run_notes_bridge("note_checklist_apply", {"id": args["id"], "items": apply_items}, timeout)
        if not aok:
            return _undo_note(args, old_items, "the note's checklists could not be put back after the rewrite (%s)" % _brief(aerr), timeout)
        # The hash covers the checklist state the bridge just wrote (new todo ids included), so
        # refresh it with a read; without one, the result simply carries no hash to trust.
        rok, rres, _ = _note_read({"id": args["id"], "format": "markdown"}, timeout)
        if rok and isinstance(rres, dict) and rres.get("content_hash"):
            result["content_hash"] = rres["content_hash"]
        else:
            result.pop("content_hash", None)
        return True, result, None
    lost = attachments_kept()
    if lost is not None:
        return lost
    return ok, result, err


def run_one(op, args, timeout=60, extra=None):
    """Run one operation. Returns (ok, result, error). The child is killed if it exceeds the timeout.
    `extra` is added AFTER validation and only by the helper itself; it is the one sanctioned way to add anything post-validation."""
    if op not in OPS or (op not in OP_FILES and op not in EVENTKIT_OPS and op not in DRIVE_OPS and op not in SHORTCUT_OPS
                         and op not in MAPS_OPS and op not in PHOTOS_OPS and op not in IMESSAGE_OPS and op not in HEALTH_OPS):
        return False, None, "unknown operation"
    try:
        clean = validate_args(op, args)
    except HelperError as e:
        return False, None, str(e)
    if op in DRIVE_OPS or op in SHORTCUT_OPS or op in IMESSAGE_OPS or op in HEALTH_OPS:        # how long the script may take within the job
        clean = dict(clean, budget=max(1, timeout - 10))
    if extra:
        clean = dict(clean, **extra)
    try:
        proc = subprocess.run(build_command(op, clean), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, None, "the script did not finish within %ds and was stopped" % timeout
    except (FileNotFoundError, PermissionError):
        if op in EVENTKIT_OPS:
            return False, None, "the Reminders program (bin/reminders-eventkit) is missing or not executable; run install.sh again on this Mac"
        if op in MAPS_OPS:
            return False, None, "the Maps program (bin/maps-cli) is missing or not executable; run install.sh again on this Mac"
        if op in PHOTOS_OPS:
            return False, None, "the Photos program (bin/photos-cli) is missing or not executable; run install.sh again on this Mac"
        return False, None, "osascript was not found (this helper only runs on macOS)"
    if proc.returncode != 0:
        return False, None, _friendly(proc.stderr.decode("utf-8", "replace"))
    if len(proc.stdout) > MAX_OUTPUT:
        return False, None, "the result was too large"
    try:
        return True, json.loads(proc.stdout.decode("utf-8")), ""
    except ValueError:
        return False, None, "the script returned something that is not JSON"


# ---------------------------------------------------------------------------
# Talking to the server (TLS with a pinned certificate fingerprint + bearer token)
# ---------------------------------------------------------------------------
def load_config(path=None):
    path = path or os.environ.get("ICLOUD_MAC_HELPER_CONFIG") or DEFAULT_CONFIG
    try:
        with open(path) as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        raise HelperError("cannot read the config file %s (%s). Run install.sh first." % (path, e))
    for key in ("server", "token", "fingerprint"):
        if not cfg.get(key):
            raise HelperError("the config file is missing %r" % key)
    try:
        if os.stat(path).st_mode & 0o077:
            print("warning: %s is readable by other users; run: chmod 600 %s" % (path, path), file=sys.stderr)
    except OSError:
        pass
    return cfg


def _norm_fp(value):
    return re.sub(r"[^0-9a-f]", "", value.lower().replace("sha256:", ""))


def _connect(cfg, timeout):
    parts = urlsplit(cfg["server"])
    if parts.scheme != "https" or not parts.hostname:
        raise HelperError("the server address must start with https://")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE                                   # identity is checked by fingerprint below, not by a CA
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=timeout, context=ctx)
    conn.connect()
    seen = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
    if not hmac.compare_digest(seen, _norm_fp(cfg["fingerprint"])):
        conn.close()
        raise HelperError("the server's certificate does not match the pinned fingerprint. Nothing was sent. If you reinstalled the "
                          "server, copy its new fingerprint into the config.")
    return conn


class Link(object):
    """One pinned HTTPS connection to the server, kept open across polls and results: one TLS handshake per session instead
    of two per job. http.client's own silent reconnect is switched off (auto_open = 0), because it would skip the certificate
    pinning in _connect(); every new connection goes through _connect(). A reused connection that turns out to be dead is
    replaced once; a fresh one that fails is a real failure."""

    def __init__(self):
        self.conn, self.key = None, None

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001
                pass
        self.conn = None

    def request(self, cfg, method, path, payload=None, timeout=40):
        key = (cfg["server"], _norm_fp(cfg["fingerprint"]), cfg["token"])
        body = None if payload is None else json.dumps(payload).encode()
        headers = {"Authorization": "Bearer " + cfg["token"], "Content-Type": "application/json", "User-Agent": "icloud-mac-helper/" + VERSION}
        for attempt in (0, 1):
            fresh = self.conn is None or self.key != key
            if fresh:
                self.close()
                self.conn = _connect(cfg, timeout)
                self.conn.auto_open = 0
                self.key = key
            try:
                self.conn.timeout = timeout
                if self.conn.sock is not None:
                    self.conn.sock.settimeout(timeout)
                self.conn.request(method, path, body=body, headers=headers)
                resp = self.conn.getresponse()
                raw = resp.read(MAX_RESPONSE + 1)
                if resp.will_close:
                    self.close()
            except (OSError, ssl.SSLError, http.client.HTTPException):
                self.close()
                if fresh or attempt:
                    raise
                continue                                               # the kept connection had died: once more, freshly
            if len(raw) > MAX_RESPONSE:
                self.close()
                raise HelperError("the server response was too large")
            try:
                data = json.loads(raw.decode("utf-8")) if raw else None
            except ValueError:
                data = None
            return resp.status, data
        raise HelperError("could not reach the server")               # pragma: no cover


_LINK = Link()


def request(cfg, method, path, payload=None, timeout=40):
    return _LINK.request(cfg, method, path, payload, timeout)


def handle_one(cfg, runner=run_op, wait=25):
    """One poll cycle. Returns 'idle', 'done' or 'refused'."""
    meta = {"wait": wait, "host": socket.gethostname(), "version": VERSION, "os": "macOS " + platform.mac_ver()[0]}
    status, job = request(cfg, "POST", "/bridge/poll", meta, timeout=wait + 15)
    if status == 204:
        return "idle"
    if status in (401, 429):
        return "refused"
    if status != 200 or not isinstance(job, dict) or "id" not in job:
        raise HelperError("unexpected answer from the server (HTTP %s)" % status)
    ok, result, error = runner(str(job.get("op", "")), job.get("args") or {}, max(1, min(int(job.get("seconds", 60)), 120)))
    request(cfg, "POST", "/bridge/result", {"job": job["id"], "ok": ok, "result": result, "error": error})
    return "done"


_CFG = {"key": None, "cfg": None}


def current_config(path=None):
    """load_config(), re-read only when the file changed (checked by modification time and size on every poll)."""
    where = path or os.environ.get("ICLOUD_MAC_HELPER_CONFIG") or DEFAULT_CONFIG
    try:
        st = os.stat(where)
        key = (where, st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    if key is None or key != _CFG["key"] or _CFG["cfg"] is None:
        _CFG["cfg"], _CFG["key"] = load_config(path), key
    return _CFG["cfg"]


NOTE_BACKUPS = os.path.expanduser("~/Library/Application Support/icloud-mac-helper/note-backups")
NOTE_BACKUP_DAYS = 30
_PRUNED = {"at": 0.0}


def prune_note_backups(folder=NOTE_BACKUPS, days=NOTE_BACKUP_DAYS, trash=None, now=None):
    """Move note backups older than `days` to the macOS Trash (never a permanent delete; they stay recoverable there).
    Returns how many were moved. Runs at most once a day from the main loop; a failure is reported and skipped."""
    now = time.time() if now is None else now
    old = []
    try:
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if name.endswith(".html") and os.path.isfile(path) and now - os.path.getmtime(path) > days * 86400:
                old.append(path)
    except OSError:
        return 0
    if not old:
        return 0
    trash = trash or (lambda paths: subprocess.run(["/usr/bin/trash"] + paths, capture_output=True, timeout=60).returncode == 0)
    moved = 0
    for i in range(0, len(old), 50):
        batch = old[i:i + 50]
        if trash(batch):
            moved += len(batch)
    return moved


def run_forever(cfg_path=None):
    backoff = 2
    while True:
        if time.time() - _PRUNED["at"] > 86400:
            _PRUNED["at"] = time.time()
            try:
                n = prune_note_backups()
                if n:
                    print("moved %d note backup(s) older than %d days to the Trash" % (n, NOTE_BACKUP_DAYS), file=sys.stderr, flush=True)
            except Exception as e:  # noqa: BLE001 - housekeeping never stops the helper
                print("note backup clean-up skipped: %s" % e, file=sys.stderr, flush=True)
        try:
            cfg = current_config(cfg_path)
            outcome = handle_one(cfg, runner=run_op)
            backoff = 2
            if outcome == "refused":
                print("the server refused the token; retrying in 60s", file=sys.stderr, flush=True)
                time.sleep(60)
        except (HelperError, OSError, ssl.SSLError, http.client.HTTPException) as e:
            print("cannot reach the server: %s (retrying in %ds)" % (explain(e), backoff), file=sys.stderr, flush=True)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)


# ---------------------------------------------------------------------------
# Self-test: prints ONE JSON document with pass/fail, counts and timings. No secrets and no reminder or note content.
# ---------------------------------------------------------------------------
HOSTILE = [
    'plain', 'quote " and \\ backslash', "single ' quote", "line1\nline2\ttab", "unicode: café 日本語 \U0001F642",
    '"); do shell script "touch {marker}"; ("', "'); $.system('touch {marker}'); ('", "${1+1} `date` $(date)", "\\u0022; throw 1; \\u0022",
]


def selftest(cfg_path=None):
    report = {"helper_version": VERSION, "python": sys.version.split()[0], "macos": platform.mac_ver()[0], "checks": {}}
    checks = report["checks"]
    osa = os.path.exists(OSASCRIPT)
    checks["platform"] = {"ok": platform.system() == "Darwin" and bool(osa), "osascript": bool(osa)}
    if not checks["platform"]["ok"]:
        print(json.dumps(report, indent=2))
        return 1

    marker = os.path.join(tempfile.gettempdir(), "icloud-helper-injection-marker-%d" % os.getpid())
    payload = [s.replace("{marker}", marker) for s in HOSTILE]
    try:
        proc = subprocess.run([OSASCRIPT, "-l", "JavaScript", os.path.join(OPS_DIR, "selftest_echo.js"), json.dumps(payload)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        echoed = json.loads(proc.stdout.decode("utf-8")) if proc.returncode == 0 else None
    except (subprocess.TimeoutExpired, ValueError):
        echoed = None
    checks["argument_passing"] = {"ok": echoed == payload and not os.path.exists(marker), "round_trip_exact": echoed == payload,
                                  "injection_marker_created": os.path.exists(marker), "cases": len(payload)}
    if os.path.exists(marker):
        os.unlink(marker)

    # Reminders goes through EventKit, which needs its OWN grant (Full Access to Reminders for the helper's binary), separate from the
    # Automation grant osascript uses for Notes. The binary reports every state other than "granted" as an error naming that grant.
    checks["platform"]["reminders_binary"] = os.access(EVENTKIT_BIN, os.X_OK)
    checks["platform"]["notes_binary"] = os.access(NOTES_BIN, os.X_OK)
    checks["platform"]["maps_binary"] = os.access(MAPS_BIN, os.X_OK)
    checks["platform"]["photos_binary"] = os.access(PHOTOS_BIN, os.X_OK)

    # Photos is optional: it only matters if the server has ENABLE_PHOTOS on, so a refusal here is reported but does not fail the
    # self-test. The status operation never asks for access (an install must not prompt for a permission the owner may never
    # enable); the album count is read only when access was already granted. Only a count is reported, never a title or a name.
    t0 = time.time()
    checks["photos_access"] = {"ok": True, "available": False, "seconds": 0.0}
    if checks["platform"]["photos_binary"]:
        ok, result, error = run_op("photos_status", {}, timeout=30)
        if ok and result.get("authorization") in ("authorized", "limited"):
            ok, result, error = run_op("photos_albums", {}, timeout=60)
            checks["photos_access"]["available"] = ok
            if ok:
                checks["photos_access"]["albums"] = len(result["albums"])
            else:
                checks["photos_access"]["note"] = "Photos access is granted but reading the library failed (%s)." % error
        elif ok:
            checks["photos_access"]["note"] = "Photos access is %s. Only needed if you enable Photos on the server; it needs %s." % (result.get("authorization"), PHOTOS_GRANT)
        else:
            checks["photos_access"]["note"] = "Photos status could not be read (%s)." % error
    else:
        checks["photos_access"]["note"] = "the Photos program is not installed"
    checks["photos_access"]["seconds"] = round(time.time() - t0, 2)
    t0 = time.time()
    ok, result, error = run_op("reminder_lists", {}, timeout=60)
    checks["reminders_access"] = {"ok": ok, "seconds": round(time.time() - t0, 2)}
    if ok:
        checks["reminders_access"]["lists"] = len(result)
    else:
        checks["reminders_access"].update(error=error, status=_access_status(error), needs=REMINDERS_GRANT)

    # Reading reminders: one live read of the active reminders in every list. Only counts and timings, never names or content.
    t0 = time.time()
    ok, result, error = run_op("reminders_list", {"limit": 200}, timeout=60) if checks["reminders_access"]["ok"] else (False, None, "skipped: no Reminders access")
    checks["reminders_read"] = {"ok": ok, "seconds": round(time.time() - t0, 2)}
    if ok:
        checks["reminders_read"]["active"] = len(result["reminders"])
    else:
        checks["reminders_read"]["error"] = error

    # Notes is optional: it only matters if the server has ENABLE_NOTES on, so a refusal here is reported but does not fail the self-test.
    t0 = time.time()
    ok, result, error = run_op("note_folders", {}, timeout=60)
    checks["notes_access"] = {"ok": True, "available": ok, "seconds": round(time.time() - t0, 2)}
    if ok:
        checks["notes_access"]["folders"] = len(result)
    else:
        checks["notes_access"]["note"] = "Notes is not available yet (%s). Only needed if you enable Reminders AND Notes on the server." % error

    try:
        cfg = load_config(cfg_path)
        t0 = time.time()
        status, data = request(cfg, "GET", "/bridge/ping", timeout=15)
        checks["server"] = {"ok": status == 200, "http_status": status, "seconds": round(time.time() - t0, 2)}
        if status == 401:
            checks["server"]["error"] = "the server rejected the token"
    except (HelperError, OSError, ssl.SSLError, http.client.HTTPException) as e:
        checks["server"] = {"ok": False, "error": explain(e)}
    report["overall"] = "pass" if all(c["ok"] for c in checks.values()) else "fail"
    print(json.dumps(report, indent=2))
    return 0 if report["overall"] == "pass" else 1


def _access_status(error):
    """Which Reminders permission state an EventKit failure reports (the binary's wording), for the self-test report."""
    for phrase, status in (("not yet asked", "notDetermined"), ("denied", "denied"), ("device policy", "restricted"), ("write-only", "writeOnly")):
        if phrase in (error or ""):
            return status
    return "unknown"


def selftest_write():
    """Round-trips a temporary reminder and a temporary note through the real operations, then removes them. Touches your data, so it is
    opt-in. It also proves that a reminder id in the old JXA form ("x-apple-reminder://...") still resolves."""
    stamp = "icloud-mac-helper selftest %d" % int(time.time())
    steps = []
    rid = nid = None

    def step(name, ok, detail=None):
        steps.append({"step": name, "ok": bool(ok), **({"detail": detail} if detail else {})})
        return ok

    try:
        ok, r, e = run_op("reminder_create", {"title": stamp, "notes": "temporary, safe to delete", "due": "2099-01-01"}, 120)
        if step("reminder_create", ok, None if ok else e):
            rid = r["id"]
            ok, r2, e = run_op("reminders_list", {"list_id": r["list_id"], "query": stamp}, 120)
            step("reminders_list finds it", ok and any(x["id"] == rid for x in r2["reminders"]), None if ok else e)
            ok, r2, e = run_op("reminder_update", {"id": rid, "title": stamp + " (edited)", "priority": 1}, 120)
            step("reminder_update", ok, None if ok else e)
            ok, r2, e = run_op("reminder_update", {"id": "x-apple-reminder://" + rid, "notes": "edited through an old-style id"}, 120)
            step("reminder_update with an old-style id", ok and r2["id"] == rid, None if ok else e)
            ok, r2, e = run_op("reminder_complete", {"id": rid}, 120)
            step("reminder_complete", ok, None if ok else e)
    finally:
        if rid:
            ok, r2, e = run_op("reminder_delete", {"id": rid}, 120)
            step("reminder_delete (cleanup)", ok, None if ok else e)

    # 0.9.0: a reminder with a URL, tags and a location alarm, read back and updated, then removed
    rid = None
    try:
        ok, r, e = run_op("reminder_create", {"title": stamp + " url", "notes": "temporary, safe to delete",
                                              "url": "https://example.com/pay", "tags": "selftest,vgz",
                                              "location_latitude": "52.0907", "location_longitude": "5.1214",
                                              "location_title": "Utrecht", "location_radius_meters": 100,
                                              "location_proximity": "arrive"}, 120)
        if step("reminder_create with url, tags and location",
                 ok and r.get("url") == "https://example.com/pay" and "#selftest" in r.get("notes", "")
                 and any("location" in a for a in r.get("alerts", [])), None if ok else e):
            rid = r["id"]
            ok, r2, e = run_op("reminder_update", {"id": rid, "url": "https://example.com/paid", "tags": "done"}, 120)
            step("reminder_update changes url and adds a tag",
                 ok and r2.get("url") == "https://example.com/paid" and "#done" in r2.get("notes", ""), None if ok else e)
            ok, r2, e = run_op("reminder_update", {"id": rid, "clear_location": True}, 120)
            step("reminder_update clears the location alarm",
                 ok and not any("location" in a for a in r2.get("alerts", [])), None if ok else e)
    finally:
        if rid:
            ok, r2, e = run_op("reminder_delete", {"id": rid}, 120)
            step("reminder_delete (url/location cleanup)", ok, None if ok else e)

    # 0.9.7: a section in a scratch list, a reminder moved into it, and a subtask created, read back and completed
    lid2 = None
    try:
        ok, lst, e = run_op("reminder_list_create", {"name": stamp + " sections list"}, 120)
        if step("reminder_list_create (sections)", ok, None if ok else e):
            lid2 = lst["id"]
            ok, sec, e = run_op("reminder_section_create", {"name": "Selftest Section", "list_id": lid2}, 120)
            if step("reminder_section_create", ok and sec.get("name") == "Selftest Section", None if ok else e):
                ok, r, e = run_op("reminder_create", {"title": stamp + " sectioned", "list_id": lid2, "section_id": sec["id"]}, 120)
                step("reminder_create into a section", ok and r.get("section_id") == sec["id"], None if ok else e)
                if ok:
                    rid2 = r["id"]
                    ok, secs, e = run_op("reminder_sections", {"list_id": lid2}, 120)
                    step("reminder_sections shows the reminder in the section",
                         ok and any(x["id"] == sec["id"] and rid2 in x.get("reminder_ids", []) for x in secs["sections"]),
                         None if ok else e)
                    ok, sub, e = run_op("reminder_subtask_create", {"id": rid2, "title": stamp + " subtask"}, 120)
                    if step("reminder_subtask_create", ok and sub.get("parent_id") == rid2, None if ok else e):
                        ok, subs, e = run_op("reminder_subtasks", {"id": rid2}, 120)
                        step("reminder_subtasks reads it back",
                             ok and any(x["id"] == sub["id"] and not x["completed"] for x in subs["subtasks"]), None if ok else e)
                        ok, done, e = run_op("reminder_complete", {"id": sub["id"]}, 120)
                        step("reminder_complete completes the subtask", ok and done.get("completed") is True, None if ok else e)
                    ok, r2, e = run_op("reminder_section_set", {"id": rid2, "clear_section": True}, 120)
                    step("reminder_section_set clear_section", ok and "section_id" not in r2, None if ok else e)
    finally:
        if lid2:
            ok, r2, e = run_op("reminder_list_delete", {"list_id": lid2, "name": stamp + " sections list", "delete_reminders": True}, 120)
            step("reminder_list_delete (sections cleanup)", ok, None if ok else e)

    # 0.9.8: flagged and Urgent states, a pinned Groceries list, a smart list, a template, an image attachment and
    # file attachments, all in scratch lists that are deleted afterwards
    lid3 = smart_id = template_id = applied_id = None
    try:
        ok, lst, e = run_op("reminder_list_create", {"name": stamp + " extras list"}, 120)
        if step("reminder_list_create (extras)", ok, None if ok else e):
            lid3 = lst["id"]
            ok, r, e = run_op("reminder_create", {"title": stamp + " extras", "list_id": lid3}, 120)
            if step("reminder_create (extras)", ok, None if ok else e):
                rid3 = r["id"]
                ok, r2, e = run_op("reminder_set_flagged", {"id": rid3, "flagged": True}, 120)
                step("reminder_set_flagged", ok and r2.get("flagged") is True, None if ok else e)
                ok, r2, e = run_op("reminder_set_urgent", {"id": rid3, "urgent": True}, 120)
                step("reminder_set_urgent", ok and r2.get("urgent") is True, None if ok else e)
                ok, r2, e = run_op("reminder_set_flagged", {"id": rid3, "flagged": False}, 120)
                step("reminder_set_flagged clears", ok and r2.get("flagged") is False, None if ok else e)
                png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")
                ok, r2, e = run_op("reminder_attachment_add_image", {"id": rid3, "filename": "selftest.png", "image_base64": png}, 120)
                if step("reminder_attachment_add_image", ok and r2.get("width") == 1 and r2.get("height") == 1, None if ok else e):
                    ok, r2, e = run_op("reminder_attachments", {"id": rid3}, 120)
                    step("reminder_attachments reads it back",
                         ok and any(a.get("filename") == "selftest.png" for a in r2.get("attachments", [])), None if ok else e)
                pdf = ("JVBERi0xLjQKMSAwIG9iajw8L1R5cGUvQ2F0YWxvZy9QYWdlcyAyIDAgUj4+ZW5kb2JqCjIgMCBvYmo8PC9UeXBlL1BhZ2VzL0tpZHNbMyAwIFJdL0NvdW50IDE+PmVuZG9iagozIDAgb2JqPDwvVHlwZS9QYWdlL1BhcmVudCAyIDAgUi9NZWRpYUJveFswIDAgMjAwIDIwMF0+PmVuZG9iagp0cmFpbGVyPDwvUm9vdCAxIDAgUj4+CiUlRU9GCg==")
                ok, r2, e = run_op("reminder_attachment_add_file", {"id": rid3, "filename": "selftest.pdf", "file_base64": pdf}, 120)
                if step("reminder_attachment_add_file (pdf)", ok and r2.get("filename") == "selftest.pdf", None if ok else e):
                    ok, r2, e = run_op("reminder_attachments", {"id": rid3}, 120)
                    step("reminder_attachments reads the pdf back as a file",
                         ok and any(a.get("filename") == "selftest.pdf" and a.get("kind") == "file" for a in r2.get("attachments", [])), None if ok else e)
                txt = "YSBzZWxmdGVzdCBmaWxlIGF0dGFjaG1lbnQsIHBsYWluIHRleHQK"
                ok, r2, e = run_op("reminder_attachment_add_file", {"id": rid3, "filename": "selftest.txt", "file_base64": txt}, 120)
                if step("reminder_attachment_add_file (txt)", ok and r2.get("filename") == "selftest.txt", None if ok else e):
                    ok, r2, e = run_op("reminder_attachments", {"id": rid3}, 120)
                    step("reminder_attachments reads the txt back as a file",
                         ok and any(a.get("filename") == "selftest.txt" and a.get("kind") == "file" for a in r2.get("attachments", [])), None if ok else e)
            ok, r2, e = run_op("reminder_list_set_pinned", {"list_id": lid3, "pinned": True}, 120)
            if step("reminder_list_set_pinned", ok and r2.get("pinned") is True, None if ok else e):
                ok, lists, e = run_op("reminder_lists", {}, 120)
                step("reminder_lists shows the pin",
                     ok and any(x["id"] == lid3 and x.get("pinned") is True for x in lists), None if ok else e)
            ok, r2, e = run_op("reminder_list_set_groceries", {"list_id": lid3, "groceries": True, "locale": "en_GB"}, 120)
            if step("reminder_list_set_groceries", ok and r2.get("groceries") is True, None if ok else e):
                ok, lists, e = run_op("reminder_lists", {}, 120)
                step("reminder_lists shows groceries",
                     ok and any(x["id"] == lid3 and x.get("groceries") is True for x in lists), None if ok else e)
            ok, tpl, e = run_op("reminder_template_create", {"name": stamp + " template", "list_id": lid3}, 120)
            if step("reminder_template_create", ok and tpl.get("name") == stamp + " template", None if ok else e):
                template_id = tpl["id"]
                ok, tpls, e = run_op("reminder_templates", {}, 120)
                step("reminder_templates reads it back",
                     ok and any(x["id"] == template_id for x in tpls.get("templates", [])), None if ok else e)
                ok, applied, e = run_op("reminder_template_apply", {"id": template_id, "name": stamp + " applied list"}, 120)
                if step("reminder_template_apply", ok and bool(applied.get("id")), None if ok else e):
                    applied_id = applied["id"]
    finally:
        if applied_id:
            ok, r2, e = run_op("reminder_list_delete", {"list_id": applied_id, "name": stamp + " applied list", "delete_reminders": True}, 120)
            step("reminder_list_delete (applied template cleanup)", ok, None if ok else e)
        if template_id:
            ok, r2, e = run_op("reminder_template_delete", {"id": template_id}, 120)
            step("reminder_template_delete (cleanup)", ok, None if ok else e)
        if lid3:
            ok, r2, e = run_op("reminder_list_delete", {"list_id": lid3, "name": stamp + " extras list", "delete_reminders": True}, 120)
            step("reminder_list_delete (extras cleanup)", ok, None if ok else e)
    try:
        ok, smart, e = run_op("reminder_smart_list_create", {"name": stamp + " smart", "tags": "selftest", "match": "all"}, 120)
        if step("reminder_smart_list_create", ok and smart.get("name") == stamp + " smart", None if ok else e):
            smart_id = smart["id"]
            ok, smarts, e = run_op("reminder_smart_lists", {}, 120)
            step("reminder_smart_lists reads it back",
                 ok and any(x.get("name") == stamp + " smart" for x in smarts.get("smart_lists", [])), None if ok else e)
    finally:
        if smart_id:
            ok, r2, e = run_op("reminder_smart_list_delete", {"id": smart_id}, 120)
            step("reminder_smart_list_delete (cleanup)", ok, None if ok else e)

    # 0.5.0: a scratch list holding a repeating reminder with two alerts, completed and listed as done, then list renamed and deleted
    lid = None
    try:
        ok, lst, e = run_op("reminder_list_create", {"name": stamp + " list"}, 120)
        if step("reminder_list_create", ok, None if ok else e):
            lid = lst["id"]
            ok, r, e = run_op("reminder_create", {"title": stamp + " weekly", "list_id": lid, "due": "2099-01-05T09:00:00",
                                                  "repeat": "FREQ=WEEKLY;BYDAY=MO;COUNT=4", "alerts_before": "1440,30"}, 120)
            step("reminder_create with repeat and alerts",
                 ok and r.get("repeat", "").startswith("FREQ=WEEKLY") and len(r.get("alerts", [])) >= 2, None if ok else e)
            if ok:
                ok, r2, e = run_op("reminder_update", {"id": r["id"], "clear_repeat": True, "alerts_before": "", "alerts_at": ""}, 120)
                step("reminder_update clears repeat and alerts", ok and "repeat" not in r2, None if ok else e)
                ok, r2, e = run_op("reminder_complete", {"id": r["id"]}, 120)
                ok, r2, e = run_op("reminders_list", {"list_id": lid, "completed": "only"}, 120)
                step("reminders_list completed=only finds it", ok and any(x["id"] == r["id"] and x.get("completed_at") for x in r2["reminders"]),
                     None if ok else e)
            ok, r2, e = run_op("reminder_list_update", {"list_id": lid, "name": stamp + " list renamed"}, 120)
            step("reminder_list_update", ok, None if ok else e)
            ok, r2, e = run_op("reminder_list_delete", {"list_id": lid, "name": stamp + " list renamed", "preview": True}, 120)
            step("reminder_list_delete preview counts the completed reminder", ok and r2.get("reminders") == 1, None if ok else e)
            ok, r2, e = run_op("reminder_list_delete", {"list_id": lid, "name": stamp + " list renamed"}, 120)
            step("reminder_list_delete refuses a list that holds reminders", not ok and "holds" in (e or ""), e if ok else None)
            ok, r2, e = run_op("reminder_list_delete", {"list_id": lid, "name": stamp + " list renamed", "delete_reminders": True, "expected": 2}, 120)
            step("reminder_list_delete refuses when the count differs from the confirmed one", not ok and "holds" in (e or ""), e if ok else None)
    finally:
        if lid:
            name = stamp + " list renamed"
            ok, r2, e = run_op("reminder_list_delete", {"list_id": lid, "name": name, "delete_reminders": True}, 120)
            if not ok:
                ok, r2, e = run_op("reminder_list_delete", {"list_id": lid, "name": stamp + " list", "delete_reminders": True}, 120)
            step("reminder_list_delete (cleanup)", ok, None if ok else e)

    try:
        ok, r, e = run_op("note_create", {"title": stamp, "body": "temporary, safe to delete <b>& \"quotes\"</b>"}, timeout=60)
        if step("note_create", ok, None if ok else e):
            nid = r["id"]
            ok, r, e = run_op("note_read", {"id": nid}, timeout=60)
            step("note_read round trip", ok and stamp in json.dumps(r), None if ok else e)
    finally:
        if nid:
            try:
                proc = subprocess.run([OSASCRIPT, "-l", "JavaScript", os.path.join(OPS_DIR, "selftest_note_delete.js"), json.dumps({"id": nid})],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
                step("note delete (cleanup)", proc.returncode == 0, None if proc.returncode == 0 else proc.stderr.decode("utf-8", "replace")[:200])
            except subprocess.TimeoutExpired:
                step("note delete (cleanup)", False, "timed out; delete the note called '%s' by hand" % stamp)

    # 0.9.3: a Markdown checklist round trip through the notes bridge: create with mixed states, read them
    # back, tick one item (a bridge-only change), read again, then remove the note.
    nid = None
    try:
        ok, r, e = run_op("note_create", {"title": stamp + " checklist", "format": "markdown",
                                          "body": "- [ ] first task\n- [x] second task"}, timeout=60)
        if step("note_create with a checklist", ok, None if ok else e):
            nid = r["id"]
            ok, r, e = run_op("note_read", {"id": nid, "format": "markdown"}, timeout=60)
            if step("note_read shows the checklist states",
                    ok and "- [ ] first task" in r.get("text", "") and "- [x] second task" in r.get("text", "")
                    and r.get("has_checklist") is True, None if ok else e):
                ok, r2, e = run_op("note_update", {"id": nid, "title": stamp + " checklist", "mode": "replace", "format": "markdown",
                                                   "expected_hash": r["content_hash"],
                                                   "text": "- [x] first task\n- [x] second task"}, timeout=60)
                if step("note_update ticks one item", ok, None if ok else e):
                    ok, r, e = run_op("note_read", {"id": nid, "format": "markdown"}, timeout=60)
                    step("note_read shows the ticked item",
                         ok and "- [x] first task" in r.get("text", "") and "- [x] second task" in r.get("text", ""),
                         None if ok else e)
    finally:
        if nid:
            try:
                proc = subprocess.run([OSASCRIPT, "-l", "JavaScript", os.path.join(OPS_DIR, "selftest_note_delete.js"), json.dumps({"id": nid})],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
                step("note delete (checklist cleanup)", proc.returncode == 0, None if proc.returncode == 0 else proc.stderr.decode("utf-8", "replace")[:200])
            except subprocess.TimeoutExpired:
                step("note delete (checklist cleanup)", False, "timed out; delete the note called '%s checklist' by hand" % stamp)
    # 0.9.4: a note with a photo and a PDF: the attachments are listed and fetched through the
    # notes bridge, the body is rewritten, and both must survive and still fetch byte for byte.
    nid = None
    try:
        png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        pdf_bytes = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
                     b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 100 100]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")
        pdf_b64 = base64.b64encode(pdf_bytes).decode()
        ok, r, e = run_op("note_create", {"title": stamp + " attachments", "body": "before the rewrite"}, timeout=60)
        if step("note_create (attachments)", ok, None if ok else e):
            nid = r["id"]
            ok1, _, e1 = run_op("note_attachment_add", {"id": nid, "uti": "public.png", "filename": "pixel.png", "content_base64": png_b64}, timeout=60)
            ok2, _, e2 = run_op("note_attachment_add", {"id": nid, "uti": "com.adobe.pdf", "filename": "doc.pdf", "content_base64": pdf_b64}, timeout=60)
            if step("note_attachment_add adds a photo and a PDF", ok1 and ok2, None if (ok1 and ok2) else (e1 or e2)):
                ok, r, e = run_op("note_attachments", {"id": nid}, timeout=60)
                ids = {a.get("kind"): a.get("id") for a in r.get("attachments", [])} if ok else {}
                if step("note_attachments lists the photo and the PDF", ok and sorted(ids) == ["image", "pdf"], None if ok else e):
                    ok, r2, e = run_op("note_attachment_data", {"id": nid, "attachment_id": ids["image"]}, timeout=60)
                    step("note_attachment_data returns the photo byte for byte",
                         ok and base64.b64decode(r2["attachment"]["content_base64"]) == base64.b64decode(png_b64), None if ok else e)
                    ok, r2, e = run_op("note_read", {"id": nid}, timeout=60)
                    if step("note_read (attachments)", ok, None if ok else e):
                        ok, r3, e = run_op("note_update", {"id": nid, "title": stamp + " attachments", "mode": "replace",
                                                           "expected_hash": r2["content_hash"], "text": "after the rewrite"}, timeout=60)
                        if step("note_update rewrites a note that has attachments", ok, None if ok else e):
                            ok, r4, e = run_op("note_attachments", {"id": nid}, timeout=60)
                            kept = ok and {a.get("id") for a in r4.get("attachments", [])} == set(ids.values())
                            if step("both attachments survive the rewrite", kept, None if ok else e):
                                ok, r5, e = run_op("note_attachment_data", {"id": nid, "attachment_id": ids["pdf"]}, timeout=60)
                                step("the PDF still fetches byte for byte after the rewrite",
                                     ok and base64.b64decode(r5["attachment"]["content_base64"]) == pdf_bytes, None if ok else e)
    finally:
        if nid:
            try:
                proc = subprocess.run([OSASCRIPT, "-l", "JavaScript", os.path.join(OPS_DIR, "selftest_note_delete.js"), json.dumps({"id": nid})],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
                step("note delete (attachments cleanup)", proc.returncode == 0, None if proc.returncode == 0 else proc.stderr.decode("utf-8", "replace")[:200])
            except subprocess.TimeoutExpired:
                step("note delete (attachments cleanup)", False, "timed out; delete the note called '%s attachments' by hand" % stamp)

    # 0.9.6: pin, tags and a section edit on one note: pin it, tag it, find it by its tag, rewrite
    # one section (the other section must come back unchanged), untag and unpin, then remove it.
    nid = None
    try:
        ok, r, e = run_op("note_create", {"title": stamp + " sections", "format": "markdown",
                                          "body": "## Alpha\n\nalpha body\n\n## Beta\n\nbeta body"}, timeout=60)
        if step("note_create (sections)", ok, None if ok else e):
            nid = r["id"]
            ok, r, e = run_op("note_set_pinned", {"id": nid, "pinned": True}, timeout=60)
            if step("note_set_pinned pins the note", ok and r.get("is_pinned") is True, None if ok else e):
                ok, r, e = run_op("note_read", {"id": nid, "format": "markdown"}, timeout=60)
                step("note_read shows the pin", ok and r.get("is_pinned") is True, None if ok else e)
            ok, r, e = run_op("note_tag_add", {"id": nid, "tag": "SelftestTag"}, timeout=60)
            if step("note_tag_add tags the note", ok and any(t.get("standardized") == "SELFTESTTAG" for t in r.get("tags", [])), None if ok else e):
                ok, r, e = run_op("notes_by_tag", {"tag": "SelftestTag"}, timeout=60)
                step("notes_by_tag finds the note", ok and any(n.get("id") == nid for n in r.get("notes", [])), None if ok else e)
                ok, r, e = run_op("note_read", {"id": nid, "format": "markdown"}, timeout=60)
                if step("note_read (sections)", ok, None if ok else e):
                    ok, r2, e = run_op("note_update", {"id": nid, "title": stamp + " sections", "mode": "section", "format": "markdown",
                                                       "expected_hash": r["content_hash"], "heading": "Alpha", "section_action": "replace",
                                                       "text": "alpha rewritten"}, timeout=60)
                    if step("note_update rewrites one section", ok, None if ok else e):
                        ok, r, e = run_op("note_read", {"id": nid, "format": "markdown"}, timeout=60)
                        step("the other section is unchanged", ok and "alpha rewritten" in r.get("text", "")
                             and "beta body" in r.get("text", "") and "alpha body" not in r.get("text", ""), None if ok else e)
                ok, r, e = run_op("note_tag_remove", {"id": nid, "tag": "SelftestTag"}, timeout=60)
                step("note_tag_remove untags the note", ok and r.get("tags") == [], None if ok else e)
            ok, r, e = run_op("note_set_pinned", {"id": nid, "pinned": False}, timeout=60)
            step("note_set_pinned unpins the note", ok and r.get("is_pinned") is False, None if ok else e)
    finally:
        if nid:
            try:
                proc = subprocess.run([OSASCRIPT, "-l", "JavaScript", os.path.join(OPS_DIR, "selftest_note_delete.js"), json.dumps({"id": nid})],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
                step("note delete (sections cleanup)", proc.returncode == 0, None if proc.returncode == 0 else proc.stderr.decode("utf-8", "replace")[:200])
            except subprocess.TimeoutExpired:
                step("note delete (sections cleanup)", False, "timed out; delete the note called '%s sections' by hand" % stamp)

    overall = "pass" if all(s["ok"] for s in steps) else "fail"
    print(json.dumps({"helper_version": VERSION, "steps": steps, "overall": overall}, indent=2))
    return 0 if overall == "pass" else 1


# ---------------------------------------------------------------------------
# Running the self-tests the way the LaunchAgent runs
#
# macOS attributes a privacy grant to the RESPONSIBLE process. Started from Terminal, the EventKit binary and osascript are judged as
# Terminal: the prompt names Terminal and the grant does nothing for the LaunchAgent. Started by launchd, the EventKit binary is judged as
# itself (verified on macOS 27), so the prompt names "iCloud Mac Helper (Reminders)" and the grant is the one the agent uses. So a
# self-test started anywhere but launchd re-runs itself as a one-shot launchd job and prints that job's report.
# ---------------------------------------------------------------------------
AGENT_LABEL = "local.icloud-mac-helper"              # the LaunchAgent install.sh creates
PROBE_LABEL = AGENT_LABEL + ".selftest"               # the one-shot job the self-tests run in
IN_LAUNCHD = "ICLOUD_MAC_HELPER_IN_LAUNCHD"


def _agent_python():
    """The interpreter the LaunchAgent uses, so the self-test is judged exactly as the agent is (install.sh passes it before the agent exists)."""
    if os.environ.get("ICLOUD_MAC_HELPER_PYTHON"):
        return os.environ["ICLOUD_MAC_HELPER_PYTHON"]
    try:
        with open(os.path.expanduser("~/Library/LaunchAgents/%s.plist" % AGENT_LABEL), "rb") as f:
            return plistlib.load(f)["ProgramArguments"][0]
    except (OSError, ValueError, KeyError, IndexError, TypeError, plistlib.InvalidFileException):
        return "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable


def run_in_launchd(helper_args, timeout=300):
    """Run this helper once as a launchd job in the login session; returns (exit code, the job's stdout)."""
    uid = os.getuid()
    work = tempfile.mkdtemp(prefix="icloud-mac-helper-selftest-")
    out, err = os.path.join(work, "result.json"), os.path.join(work, "stderr.log")
    plist = os.path.join(work, PROBE_LABEL + ".plist")
    with open(plist, "wb") as f:
        plistlib.dump({"Label": PROBE_LABEL, "ProgramArguments": [_agent_python(), os.path.abspath(__file__)] + list(helper_args) + ["--agent-out", out],
                       "EnvironmentVariables": {IN_LAUNCHD: "1"}, "RunAtLoad": True, "StandardErrorPath": err}, f)
    target = "gui/%d/%s" % (uid, PROBE_LABEL)
    subprocess.run([LAUNCHCTL, "bootout", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        boot = subprocess.run([LAUNCHCTL, "bootstrap", "gui/%d" % uid, plist], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if boot.returncode != 0:
            raise HelperError("could not start the self-test through launchd: %s" % (boot.stderr.decode("utf-8", "replace").strip() or boot.returncode))
        deadline = time.time() + timeout
        while not os.path.exists(out):
            state = subprocess.run([LAUNCHCTL, "print", target], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
            if re.search(r"last exit code = -?\d", state) and not os.path.exists(out):     # it ran and exited without a report
                try:
                    with open(err, errors="replace") as f:
                        detail = f.read().strip()[-300:]
                except OSError:
                    detail = ""
                raise HelperError("the self-test stopped without a report: %s" % (detail or "no output"))
            if time.time() > deadline:
                raise HelperError("the self-test did not finish within %ds" % timeout)
            time.sleep(0.25)
        with open(out) as f:
            res = json.load(f)
        return res["exit"], res["stdout"]
    finally:
        subprocess.run([LAUNCHCTL, "bootout", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(work, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="icloud-mac-helper")
    ap.add_argument("--config", help="path to the config file")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--run", action="store_true", help="run until stopped (what the LaunchAgent does)")
    g.add_argument("--selftest", action="store_true", help="check this Mac and the connection, print a JSON report")
    g.add_argument("--selftest-write", action="store_true", help="also create, edit and delete a temporary reminder and note (touches your data)")
    g.add_argument("--selftest-imessage-send", metavar="HANDLE",
                   help="send one iMessage 'icloud-mac-helper self-test' to HANDLE (your own address), so macOS asks once for "
                        "permission to control Messages")
    ap.add_argument("--version", action="store_true")
    ap.add_argument("--agent-out", help=argparse.SUPPRESS)          # internal: where a launchd-run self-test leaves its report
    a = ap.parse_args()
    if a.version:
        print(VERSION)
        return 0
    if a.selftest_imessage_send:
        if platform.system() == "Darwin" and os.environ.get(IN_LAUNCHD) != "1":
            try:
                code, text = run_in_launchd(["--selftest-imessage-send", a.selftest_imessage_send])
            except HelperError as e:
                print(json.dumps({"helper_version": VERSION, "overall": "fail", "error": str(e)}, indent=2))
                return 1
            sys.stdout.write(text)
            return code
        ok, r, e = run_op("imessage_send", {"handle": a.selftest_imessage_send, "text": "icloud-mac-helper self-test"}, 60)
        report = json.dumps({"helper_version": VERSION, "imessage_send": r if ok else {"error": e}, "overall": "pass" if ok else "fail"}, indent=2)
        if a.agent_out:
            with open(a.agent_out + ".tmp", "w") as f:
                json.dump({"exit": 0 if ok else 1, "stdout": report + "\n"}, f)
            os.replace(a.agent_out + ".tmp", a.agent_out)
        else:
            print(report)
        return 0 if ok else 1
    if a.selftest or a.selftest_write:
        if platform.system() == "Darwin" and os.environ.get(IN_LAUNCHD) != "1":
            # The job gets launchd's environment, not this one: pass the config path as resolved HERE.
            config = a.config or os.environ.get("ICLOUD_MAC_HELPER_CONFIG") or DEFAULT_CONFIG
            args = ["--selftest" if a.selftest else "--selftest-write", "--config", config]
            try:
                code, text = run_in_launchd(args)
            except HelperError as e:
                print(json.dumps({"helper_version": VERSION, "overall": "fail", "error": str(e)}, indent=2))
                return 1
            sys.stdout.write(text)
            return code
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf) if a.agent_out else contextlib.nullcontext():
            code = selftest(a.config) if a.selftest else selftest_write()
        if a.agent_out:
            with open(a.agent_out + ".tmp", "w") as f:
                json.dump({"exit": code, "stdout": buf.getvalue()}, f)
            os.replace(a.agent_out + ".tmp", a.agent_out)
        return code
    if a.run:
        run_forever(a.config)
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
