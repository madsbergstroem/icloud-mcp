"""The Mac helper, tested on Linux: everything except the real osascript, which is replaced by a fake runner."""
import ast
import importlib.util
import json
import pathlib
import re
import subprocess
import threading

import pytest

import icloud_mcp.bridge as bridge_mod
from icloud_mcp.bridge import BridgeError
from test_bridge import TOKEN, live, s  # noqa: F401  (fixtures)

HELPER_PATH = pathlib.Path(__file__).parent.parent / "mac-helper" / "icloud_mac_helper.py"
spec = importlib.util.spec_from_file_location("icloud_mac_helper", HELPER_PATH)
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


# ------------------------------------------------------------------ the two copies of the rules cannot drift apart
def test_helper_and_server_agree_on_the_operations():
    assert helper.OPS == bridge_mod.OPS
    # Reminders through EventKit, Notes through a script each, iCloud Drive through ops/drive.py; every operation in exactly one
    assert set(helper.OP_FILES) | helper.EVENTKIT_OPS | helper.DRIVE_OPS | helper.SHORTCUT_OPS | helper.MAPS_OPS | helper.PHOTOS_OPS | helper.IMESSAGE_OPS | helper.HEALTH_OPS | helper.NOTES_BRIDGE_OPS == set(helper.OPS)
    assert not set(helper.OP_FILES) & helper.EVENTKIT_OPS and not (set(helper.OP_FILES) | helper.EVENTKIT_OPS) & helper.DRIVE_OPS
    assert pathlib.Path(helper.DRIVE_SCRIPT).is_file() and pathlib.Path(helper.SHORTCUT_SCRIPT).is_file()
    assert pathlib.Path(helper.HEALTH_SCRIPT).is_file()
    for op, filename in helper.OP_FILES.items():
        assert (HELPER_PATH.parent / "ops" / filename).is_file(), op


def test_helper_and_server_validate_arguments_identically(monkeypatch):
    ops = {"demo": {"title": ("str", True, 10), "count": ("int", False, 50), "flag": ("bool", False, 0), "due": ("iso", False, 40)}}
    monkeypatch.setattr(bridge_mod, "OPS", ops)
    monkeypatch.setattr(helper, "OPS", ops)
    cases = [{"title": "hi"}, {"title": "hi", "count": 50, "flag": False, "due": "2026-09-21"}, {"title": "x" * 11}, {"title": 1}, {"title": "a", "count": -1},
             {"title": "a", "count": True}, {"title": "a", "flag": 1}, {"title": "a", "due": "soon"}, {"title": "a", "extra": 1}, {}, {"title": None},
             {"title": "a", "due": "2026-13-45"}, {"title": "a", "due": "2026-02-30"}, {"title": "a", "due": "2028-02-29"}, {"title": "a", "due": "2026-09-21T25:00:00"},
             {"title": "a", "due": "2026-09-21T23:59:59Z"}, {"title": "a", "due": "2026-09-21T10:00:00+25:00"}, {"title": "a", "due": "2026-09-21T10:00:00-05:30"}]
    for case in cases:
        results = []
        for fn, err in ((bridge_mod.validate_args, BridgeError), (helper.validate_args, helper.HelperError)):
            try:
                results.append(("ok", fn("demo", case)))
            except err:
                results.append(("error", None))
        assert results[0] == results[1], case


def test_helper_source_stays_valid_for_the_python_that_ships_with_macos():
    ast.parse(HELPER_PATH.read_text(), feature_version=(3, 9))


# ------------------------------------------------------------------ how a command is built: fixed program + one JSON argument
def test_the_command_is_a_static_script_file_plus_one_json_argument():
    cmd = helper.build_command("note_folders", {})
    assert cmd[:3] == ["/usr/bin/osascript", "-l", "JavaScript"] and "-e" not in cmd and len(cmd) == 5
    assert pathlib.Path(cmd[3]).parent == HELPER_PATH.parent / "ops" and cmd[4] == "{}"


def test_every_reminders_operation_runs_the_eventkit_binary_and_never_a_jxa_script():
    for op in helper.EVENTKIT_OPS:
        cmd = helper.build_command(op, {})
        assert cmd == [helper.EVENTKIT_BIN, op, "{}"], op
    assert helper.EVENTKIT_BIN == str(HELPER_PATH.parent / "bin" / "reminders-eventkit")


def test_hostile_text_only_ever_appears_inside_the_json_argument(monkeypatch):
    ops = {"demo": {"title": ("str", True, 100)}}
    monkeypatch.setattr(helper, "OPS", ops)
    monkeypatch.setattr(helper, "OP_FILES", {"demo": "note_folders.js"})
    evil = '"); do shell script "rm -rf ~"; ("'
    cmd = helper.build_command("demo", {"title": evil})
    assert len(cmd) == 5 and json.loads(cmd[4]) == {"title": evil}      # one argv element, parsed as data
    assert all(evil not in part for part in cmd[:4])
    cmd = helper.build_command("reminder_create", {"title": evil})
    assert len(cmd) == 3 and json.loads(cmd[2]) == {"title": evil} and all(evil not in part for part in cmd[:2])


def test_an_operation_name_can_never_select_an_arbitrary_file():
    for bad in ("../../etc/passwd", "reminder_lists.js", "selftest_echo", "", "REMINDER_LISTS", "reminder_lists; ls", "reminders_snapshot"):
        ok, result, error = helper.run_op(bad, {})
        assert ok is False and error == "unknown operation"


def test_operation_scripts_are_static_and_use_no_dangerous_constructs():
    for path in (HELPER_PATH.parent / "ops").glob("*.js"):
        text = path.read_text()
        assert "function run(argv)" in text, path.name
        assert not re.search(r"\$\{|doShellScript|\$\.system|\beval\(|Function\(|NSTask|do shell script", text), path.name


# ------------------------------------------------------------------ running a script (subprocess faked)
def fake_run(monkeypatch, returncode=0, stdout=b"[]", stderr=b"", exc=None, seen=None):
    def run(cmd, **kw):
        if seen is not None:
            seen.append((cmd, kw))
        if exc:
            raise exc
        return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
    monkeypatch.setattr(helper.subprocess, "run", run)


def test_a_successful_script_result_is_parsed(monkeypatch):
    seen = []
    fake_run(monkeypatch, stdout=b'[{"id":"x","name":"Home"}]', seen=seen)
    assert helper.run_op("reminder_lists", {}, timeout=7) == (True, [{"id": "x", "name": "Home"}], "")
    assert seen[0][1]["timeout"] == 7 and seen[0][1]["stdin"] == subprocess.DEVNULL          # bounded, and no terminal input


def test_failures_become_short_actionable_messages(monkeypatch):
    fake_run(monkeypatch, returncode=1, stderr=b"execution error: Not authorized to send Apple events to Notes. (-1743)")
    ok, _, error = helper.run_op("note_folders", {})
    assert not ok and "Privacy & Security > Automation" in error
    fake_run(monkeypatch, exc=subprocess.TimeoutExpired("reminders-eventkit", 5))
    assert "did not finish within" in helper.run_op("reminder_lists", {}, timeout=5)[2]
    fake_run(monkeypatch, exc=FileNotFoundError())
    assert "only runs on macOS" in helper.run_op("note_folders", {})[2]
    assert "run install.sh again" in helper.run_op("reminder_lists", {})[2]           # no silent fallback to the JXA scripts
    fake_run(monkeypatch, exc=PermissionError())
    assert "run install.sh again" in helper.run_op("reminders_list", {})[2]
    denied = b'Full Access to Reminders is not granted (currently: denied). Enable "iCloud Mac Helper (Reminders)" in System Settings.\n'
    fake_run(monkeypatch, returncode=1, stderr=denied)
    assert helper.run_op("reminder_lists", {})[2].startswith("Full Access to Reminders is not granted (currently: denied)")
    fake_run(monkeypatch, returncode=1, stderr=b"reminder not found (-1728)\n")
    assert "not found" in helper.run_op("reminder_complete", {"id": "x"})[2]
    fake_run(monkeypatch, stdout=b"not json")
    assert "not JSON" in helper.run_op("reminder_lists", {})[2]
    fake_run(monkeypatch, stdout=b"x" * (helper.MAX_OUTPUT + 1))
    assert "too large" in helper.run_op("reminder_lists", {})[2]


def test_selftest_on_a_non_mac_reports_failure_as_json(capsys, monkeypatch):
    monkeypatch.setattr(helper.platform, "system", lambda: "Linux")                  # the same result when the suite runs on a Mac
    assert helper.selftest() == 1
    report = json.loads(capsys.readouterr().out)
    assert report["checks"]["platform"]["ok"] is False


# ------------------------------------------------------------------ end to end over real TLS with certificate pinning
def test_a_tool_call_is_answered_through_the_whole_chain(live):
    bridge, cfg = live
    assert helper.handle_one(cfg, wait=0) == "idle"                              # helper announces itself
    seen = []
    def runner(op, args, seconds):
        seen.append((op, args))
        return True, [{"id": "x-apple-reminder://1", "name": "Groceries"}], ""
    worker = threading.Thread(target=lambda: seen.append(helper.handle_one(cfg, runner=runner, wait=5)))
    worker.start()
    result = bridge.call("reminder_lists")
    worker.join(5)
    assert result == [{"id": "x-apple-reminder://1", "name": "Groceries"}]
    assert seen[0] == ("reminder_lists", {}) and seen[1] == "done"
    assert bridge.status()["helper"]["version"] == helper.VERSION


def test_an_error_on_the_mac_reaches_the_caller(live):
    bridge, cfg = live
    helper.handle_one(cfg, wait=0)
    worker = threading.Thread(target=lambda: helper.handle_one(cfg, runner=lambda o, a, t: (False, None, "the requested list was not found"), wait=5))
    worker.start()
    with pytest.raises(BridgeError, match="requested list was not found"):
        bridge.call("reminder_lists")
    worker.join(5)


def test_a_wrong_fingerprint_stops_the_helper_before_anything_is_sent(live):
    bridge, cfg = live
    with pytest.raises(helper.HelperError, match="does not match the pinned fingerprint"):
        helper.handle_one({**cfg, "fingerprint": "00" * 32}, wait=0)
    assert bridge.last_seen is None                                              # the server never saw the token or a request


def test_the_fingerprint_may_be_written_with_colons_prefix_or_capitals(live):
    bridge, cfg = live
    fp = cfg["fingerprint"]
    pretty = "SHA256:" + ":".join(fp[i:i + 2] for i in range(0, 64, 2)).upper()
    assert helper.handle_one({**cfg, "fingerprint": pretty}, wait=0) == "idle"


def test_a_wrong_token_is_refused_by_the_server(live):
    bridge, cfg = live
    assert helper.handle_one({**cfg, "token": "not-the-token"}, wait=0) == "refused"
    assert bridge.last_seen is None


def test_plain_http_addresses_are_refused_by_the_helper(live):
    bridge, cfg = live
    with pytest.raises(helper.HelperError, match="https"):
        helper.handle_one({**cfg, "server": cfg["server"].replace("https://", "http://")}, wait=0)


def test_config_problems_are_reported_clearly(tmp_path):
    with pytest.raises(helper.HelperError, match="Run install.sh"):
        helper.load_config(str(tmp_path / "missing.json"))
    (tmp_path / "c.json").write_text(json.dumps({"server": "https://x"}))
    with pytest.raises(helper.HelperError, match="missing 'token'"):
        helper.load_config(str(tmp_path / "c.json"))


# ------------------------------------------------------------------ actionable network errors (the macOS Local Network block)
def test_a_no_route_to_host_error_explains_the_macos_local_network_block():
    text = helper.explain(OSError(65, "No route to host"))
    assert "Local Network" in text and "/usr/bin/python3" in text and "No route to host" in text
    assert helper.explain(helper.HelperError("plain problem")) == "plain problem"
    assert "Local Network" not in helper.explain(OSError(111, "Connection refused"))


def test_the_installer_prefers_apples_python_and_still_passes_a_syntax_check():
    script = (HELPER_PATH.parent / "install.sh").read_text()
    assert 'PY=/usr/bin/python3' in script and "xcode-select -p" in script
    assert subprocess.run(["bash", "-n", str(HELPER_PATH.parent / "install.sh")]).returncode == 0


def test_write_selftest_cleans_up_even_when_a_step_fails(monkeypatch, capsys):
    calls, seen_args = [], []

    def fake_run_op(op, args, timeout=60, extra=None):
        calls.append(op)
        seen_args.append((op, dict(args)))
        if op == "reminder_create":
            return True, {"id": "T1", "list_id": "L1", "title": args["title"], "notes": "", "due": None, "priority": 0}, ""
        if op == "reminders_list":
            return True, {"reminders": [{"id": "T1"}]}, ""
        if op == "reminder_update":
            return False, None, "boom"                                               # a failure mid-way must not skip the cleanup
        if op == "note_create":
            return True, {"id": "x-coredata://N1"}, ""
        if op == "note_read":
            raise RuntimeError("crash while reading the note")
        return True, {"id": "x", "title": "t", "completed": True}, ""

    class Done:
        returncode = 0
        stderr = b""

    deleted = []
    monkeypatch.setattr(helper, "run_op", fake_run_op)
    monkeypatch.setattr(helper.subprocess, "run", lambda cmd, **kw: deleted.append(cmd) or Done())
    with pytest.raises(RuntimeError):
        helper.selftest_write()
    assert "reminder_delete" in calls                                                # the temporary reminder was removed anyway
    assert ("reminder_update", {"id": "x-apple-reminder://T1", "notes": "edited through an old-style id"}) in seen_args   # old ids are exercised
    assert deleted and "selftest_note_delete.js" in deleted[0][-2] and "x-coredata://N1" in deleted[0][-1]   # so was the temporary note


# ------------------------------------------------------------------ Reminders through EventKit
EVENTKIT_DIR = HELPER_PATH.parent / "eventkit"


def test_the_server_cannot_smuggle_extra_arguments_and_extra_is_added_only_after_validation(monkeypatch):
    commands = []

    class Done:
        returncode, stdout, stderr = 0, b"{}", b""

    monkeypatch.setattr(helper.subprocess, "run", lambda cmd, **kw: commands.append(cmd) or Done())
    ok, _, error = helper.run_op("reminder_update", {"id": "a", "hint": {"list_id": "L", "index": 3}})
    assert ok is False and "does not take 'hint'" in error and not commands
    helper.run_op("reminder_update", {"id": "a", "title": "t"}, extra={"note": 1})
    assert json.loads(commands[-1][-1]) == {"id": "a", "title": "t", "note": 1}


def test_the_embedded_info_plist_and_the_installer_agree_on_the_bundle_id_and_usage_strings():
    import plistlib
    info = plistlib.loads((EVENTKIT_DIR / "Info.plist").read_bytes())
    assert info["NSRemindersFullAccessUsageDescription"] and info["NSRemindersUsageDescription"]   # without these macOS shows no prompt at all
    script = (HELPER_PATH.parent / "install.sh").read_text()
    assert 'EK_ID="%s"' % info["CFBundleIdentifier"] in script
    assert "-Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist" in script and '--identifier "$EK_ID"' in script
    assert info["CFBundleName"] in helper.REMINDERS_GRANT


def test_the_selftest_reads_the_permission_state_from_the_binarys_own_wording():
    swift = (EVENTKIT_DIR / "reminders-eventkit.swift").read_text()
    for phrase, status in (("not yet asked", "notDetermined"), ("denied", "denied"), ("device policy", "restricted"), ("write-only", "writeOnly")):
        assert phrase in swift, phrase                                                 # the binary still says it this way
        assert helper._access_status("Full Access to Reminders is not granted (currently: %s)" % phrase) == status
    assert swift.count('fail("Full Access to Reminders is not granted') == 2          # every refusal names the grant
    assert helper._access_status("something else") == "unknown"


def test_old_style_reminder_ids_are_accepted_by_the_binary():
    swift = (EVENTKIT_DIR / "reminders-eventkit.swift").read_text()
    assert 'let jxaIdPrefix = "x-apple-reminder://"' in swift
    assert "calendarItem(withIdentifier: bareId(id))" in swift and '"id": bareId(r.calendarItemIdentifier)' in swift


def test_a_selftest_started_outside_launchd_reruns_itself_through_launchd(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(helper.platform, "system", lambda: "Darwin")
    monkeypatch.delenv(helper.IN_LAUNCHD, raising=False)
    monkeypatch.setattr(helper, "run_in_launchd", lambda args: seen.append(args) or (1, '{"overall": "fail"}\n'))
    monkeypatch.setattr(helper.sys, "argv", ["helper", "--selftest", "--config", "/c.json"])
    assert helper.main() == 1 and seen == [["--selftest", "--config", "/c.json"]]
    assert json.loads(capsys.readouterr().out) == {"overall": "fail"}
    monkeypatch.setenv("ICLOUD_MAC_HELPER_CONFIG", "/env.json")                     # launchd will not pass this environment on
    monkeypatch.setattr(helper.sys, "argv", ["helper", "--selftest-write"])
    helper.main()
    assert seen[-1] == ["--selftest-write", "--config", "/env.json"]


def test_inside_launchd_the_selftest_runs_and_leaves_its_report_in_the_file(monkeypatch, tmp_path):
    monkeypatch.setattr(helper.platform, "system", lambda: "Darwin")
    monkeypatch.setenv(helper.IN_LAUNCHD, "1")
    monkeypatch.setattr(helper, "selftest_write", lambda: print('{"overall": "pass"}') or 0)
    out = tmp_path / "result.json"
    monkeypatch.setattr(helper.sys, "argv", ["helper", "--selftest-write", "--agent-out", str(out)])
    assert helper.main() == 0
    assert json.loads(out.read_text()) == {"exit": 0, "stdout": '{"overall": "pass"}\n'}


def test_the_launchd_job_uses_the_agents_python_and_is_always_removed(monkeypatch):
    import plistlib
    calls = []

    class R:
        returncode, stdout, stderr = 0, b"", b""

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[:2] == [helper.LAUNCHCTL, "bootstrap"]:
            job = plistlib.loads(pathlib.Path(cmd[3]).read_bytes())
            calls.append(job)
            out = job["ProgramArguments"][job["ProgramArguments"].index("--agent-out") + 1]
            pathlib.Path(out).write_text(json.dumps({"exit": 0, "stdout": "report"}))
        return R()

    monkeypatch.setattr(helper.subprocess, "run", run)
    monkeypatch.setenv("ICLOUD_MAC_HELPER_PYTHON", "/usr/bin/python3")
    assert helper.run_in_launchd(["--selftest"], timeout=5) == (0, "report")
    job = next(c for c in calls if isinstance(c, dict))
    assert job["Label"] == helper.PROBE_LABEL and "KeepAlive" not in job and job["EnvironmentVariables"] == {helper.IN_LAUNCHD: "1"}
    assert job["ProgramArguments"][:3] == ["/usr/bin/python3", str(HELPER_PATH), "--selftest"]
    assert calls[-1][:2] == [helper.LAUNCHCTL, "bootout"] and calls[-1][2].endswith("/" + helper.PROBE_LABEL)


def test_script_errors_are_shown_without_osascript_wrapping():
    text = "execution error: Error: several lists are named 'Work'; pass list_id (from reminders_list_lists) to choose one (-2700)"
    assert helper._friendly(text) == "several lists are named 'Work'; pass list_id (from reminders_list_lists) to choose one"
    assert helper._friendly("script.js: execution error: Error: invalid due date (-2700)") == "invalid due date"
    assert "not found" in helper._friendly("Error: Can't get object. (-1728)")


def test_note_backups_older_than_30_days_go_to_the_trash_and_nothing_else(tmp_path):
    import os
    now = 2_000_000_000
    for name, age_days in (("old-a.html", 31), ("old-b.html", 90), ("fresh.html", 29), ("notes.txt", 400)):
        p = tmp_path / name
        p.write_text("x")
        os.utime(p, (now - age_days * 86400, now - age_days * 86400))
    trashed = []
    moved = helper.prune_note_backups(folder=str(tmp_path), trash=lambda paths: trashed.extend(paths) or True, now=now)
    assert moved == 2 and sorted(os.path.basename(p) for p in trashed) == ["old-a.html", "old-b.html"]
    assert helper.prune_note_backups(folder=str(tmp_path / "missing"), now=now) == 0          # no folder yet: nothing to do
    assert helper.prune_note_backups(folder=str(tmp_path), trash=lambda paths: False, now=now) == 0   # a failed move is not counted


# ------------------------------------------------------------------ notes checklists: the helper runs the bridge around the scripts
class _FakeBridge:
    """Stands in for bin/notes-bridge: canned paragraphs, recorded calls, failable per operation."""

    def __init__(self, paragraphs=(), fail=(), missing=False, attachments=(), meta=None):
        self.paragraphs = list(paragraphs)
        self.fail = set(fail)
        self.missing = missing
        self.calls = []
        self.attachments = list(attachments)
        self.meta = meta

    def __call__(self, op, args, timeout=60):
        self.calls.append((op, args))
        if self.missing:
            return False, None, "missing: the Notes program (bin/notes-bridge) is not installed; run install.sh on this Mac"
        if op in self.fail:
            return False, None, "notes-bridge: boom"
        if op == "note_paragraphs":
            return True, {"paragraphs": self.paragraphs, "has_checklist": any(p.get("checklist") for p in self.paragraphs)}, None
        if op == "note_attachments":
            return True, {"attachments": list(self.attachments), "has_attachments": bool(self.attachments)}, None
        if op == "note_attachment_data":
            return True, {"attachment": {"id": args["attachment_id"], "content_base64": "AA=="}}, None
        if op == "note_meta":
            return True, self.meta or {"is_pinned": False, "tags": [], "has_tags": False}, None
        return True, {"paragraphs": self.paragraphs, "has_checklist": False}, None


def _fake_run_one(monkeypatch, results):
    """run_one replaced by a recorder: results maps an operation name to its (ok, result, error)."""
    calls = []

    def run_one(op, args, timeout=60, extra=None):
        calls.append((op, args, extra))
        return results[op]

    monkeypatch.setattr(helper, "run_one", run_one)
    return calls


CK_PARAS = [{"text": "Shopping", "checklist": False},
            {"text": "milk", "checklist": True, "done": False, "todo": "t1"},
            {"text": "eggs", "checklist": True, "done": True, "todo": "t2"}]
CK_ITEMS = [p for p in CK_PARAS if p["checklist"]]


def test_a_markdown_read_hands_the_bridge_checklist_to_the_script(monkeypatch):
    monkeypatch.setattr(helper, "_run_notes_bridge", _FakeBridge(CK_PARAS))
    calls = _fake_run_one(monkeypatch, {"note_read": (True, {"id": "n1", "text": "- [ ] milk"}, None)})
    ok, result, _ = helper.run_op("note_read", {"id": "n1", "format": "markdown"})
    assert ok and calls == [("note_read", {"id": "n1", "format": "markdown"}, {"checklist": CK_ITEMS})]


def test_a_markdown_read_without_the_bridge_is_the_old_read(monkeypatch):
    monkeypatch.setattr(helper, "_run_notes_bridge", _FakeBridge(missing=True))
    calls = _fake_run_one(monkeypatch, {"note_read": (True, {"id": "n1"}, None)})
    ok, _, _ = helper.run_op("note_read", {"id": "n1", "format": "markdown"})
    assert ok and calls[0][2] is None


def test_a_plain_read_asks_the_bridge_only_for_pin_and_tags_never_for_paragraphs(monkeypatch):
    # Since 0.9.6 a read carries the note's pin state and tags, which only the bridge can see; a
    # plain read still never asks it for paragraphs (checklist state stays a Markdown-only cost).
    bridge = _FakeBridge(CK_PARAS)
    monkeypatch.setattr(helper, "_run_notes_bridge", bridge)
    _fake_run_one(monkeypatch, {"note_read": (True, {"id": "n1"}, None)})
    helper.run_op("note_read", {"id": "n1"})
    assert bridge.calls == [("note_meta", {"id": "n1"})]


def test_a_create_applies_its_checklist_items_through_the_bridge(monkeypatch):
    bridge = _FakeBridge()
    monkeypatch.setattr(helper, "_run_notes_bridge", bridge)
    created = {"id": "n9", "title": "Shop", "folder": "Notes", "checklist_items": [{"text": "milk", "done": False}]}
    _fake_run_one(monkeypatch, {"note_create": (True, created, None)})
    ok, result, _ = helper.run_op("note_create", {"title": "Shop", "body": "- [ ] milk", "format": "markdown"})
    assert ok and "checklist_items" not in result
    assert bridge.calls == [("note_checklist_apply", {"id": "n9", "items": [{"text": "milk", "done": False}]})]


def test_a_create_whose_checklist_cannot_be_made_removes_the_note_again(monkeypatch):
    monkeypatch.setattr(helper, "_run_notes_bridge", _FakeBridge(fail={"note_checklist_apply"}))
    created = {"id": "n9", "title": "Shop", "folder": "Notes", "checklist_items": [{"text": "milk", "done": False}]}
    calls = _fake_run_one(monkeypatch, {"note_create": (True, dict(created), None), "note_delete": (True, {}, None)})
    ok, _, error = helper.run_op("note_create", {"title": "Shop", "body": "- [ ] milk", "format": "markdown"})
    assert not ok and "could not be made" in error and "Nothing was created" in error
    assert ("note_delete", {"id": "n9", "title": "Shop"}, None) in calls


def test_a_create_with_checklist_lines_and_no_bridge_removes_the_note_and_says_why(monkeypatch):
    monkeypatch.setattr(helper, "_run_notes_bridge", _FakeBridge(missing=True))
    created = {"id": "n9", "title": "Shop", "folder": "Notes", "checklist_items": [{"text": "milk", "done": False}]}
    calls = _fake_run_one(monkeypatch, {"note_create": (True, dict(created), None), "note_delete": (True, {}, None)})
    ok, _, error = helper.run_op("note_create", {"title": "Shop", "body": "- [ ] milk", "format": "markdown"})
    assert not ok and "notes bridge" in error and ("note_delete", {"id": "n9", "title": "Shop"}, None) in calls


def test_an_update_hands_the_current_checklist_to_the_script_and_carries_out_a_toggle(monkeypatch):
    bridge = _FakeBridge(CK_PARAS)
    monkeypatch.setattr(helper, "_run_notes_bridge", bridge)
    updated = {"id": "n1", "title": "Shopping", "bridge_set": [{"todo": "t1", "done": True}]}
    calls = _fake_run_one(monkeypatch, {"note_update": (True, updated, None)})
    ok, result, _ = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "- [x] milk\n- [x] eggs", "mode": "replace", "format": "markdown"})
    assert ok and "bridge_set" not in result
    assert calls[0][2] == {"checklist_current": CK_ITEMS, "attachments_expected": 0}
    assert ("note_checklist_set", {"id": "n1", "items": [{"todo": "t1", "done": True}]}) in bridge.calls


def test_an_update_refuses_when_the_bridge_cannot_answer(monkeypatch):
    monkeypatch.setattr(helper, "_run_notes_bridge", _FakeBridge(fail={"note_paragraphs"}))
    calls = _fake_run_one(monkeypatch, {"note_update": (True, {}, None)})
    ok, _, error = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "x", "mode": "append"})
    assert not ok and "could not check the note for checklists" in error and calls == []


def test_an_update_whose_apply_fails_restores_the_backup_and_the_old_items(monkeypatch):
    bridge = _FakeBridge(CK_PARAS, fail={"note_checklist_apply"})
    monkeypatch.setattr(helper, "_run_notes_bridge", bridge)
    updated = {"id": "n1", "title": "Shopping", "bridge_apply": [{"text": "bread", "done": False}],
               "checklist_old": [{"text": "milk", "done": False}, {"text": "eggs", "done": True}]}
    calls = _fake_run_one(monkeypatch, {"note_update": (True, updated, None), "note_checklist_restore": (True, {}, None)})
    ok, _, error = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "- [ ] bread", "mode": "replace", "format": "markdown"})
    assert not ok and "undone" in error
    assert ("note_checklist_restore", {"id": "n1", "title": "Shopping"}, None) in calls
    assert bridge.calls[-1] == ("note_checklist_apply", {"id": "n1", "items": [{"text": "milk", "done": False}, {"text": "eggs", "done": True}]})


ATT_ENTRIES = [{"id": "a1", "name": "photo.jpg", "type": "public.jpeg", "kind": "image", "size": 10, "filename": "photo.jpg"},
               {"id": "a2", "name": "doc.pdf", "type": "com.adobe.pdf", "kind": "pdf", "size": 20, "filename": "doc.pdf"}]


def test_the_attachment_operations_go_straight_to_the_bridge(monkeypatch):
    bridge = _FakeBridge(attachments=ATT_ENTRIES)
    monkeypatch.setattr(helper, "_run_notes_bridge", bridge)
    ok, result, _ = helper.run_op("note_attachments", {"id": "n1"})
    assert ok and result["attachments"] == ATT_ENTRIES
    ok, result, _ = helper.run_op("note_attachment_data", {"id": "n1", "attachment_id": "a1"})
    assert ok and result["attachment"]["id"] == "a1"
    assert bridge.calls == [("note_attachments", {"id": "n1"}), ("note_attachment_data", {"id": "n1", "attachment_id": "a1"})]
    ok, _, error = helper.run_op("note_attachment_data", {"id": "n1"})
    assert not ok and "needs: attachment_id" in error          # validated here, never sent to the bridge


def test_an_update_tells_the_script_how_many_attachments_to_carry_and_checks_they_survive(monkeypatch):
    bridge = _FakeBridge(attachments=ATT_ENTRIES)
    monkeypatch.setattr(helper, "_run_notes_bridge", bridge)
    updated = {"id": "n1", "title": "Shopping", "content_hash": "feed1234", "attachments_preserved": 2}
    calls = _fake_run_one(monkeypatch, {"note_update": (True, updated, None)})
    ok, result, _ = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "x", "mode": "append"})
    assert ok and result["attachments_preserved"] == 2
    assert calls[0][2]["attachments_expected"] == 2
    assert [c for c in bridge.calls if c[0] == "note_attachments"] == [("note_attachments", {"id": "n1"})] * 2   # before and after


def test_an_update_that_loses_an_attachment_is_undone(monkeypatch):
    bridge = _FakeBridge(attachments=ATT_ENTRIES)
    monkeypatch.setattr(helper, "_run_notes_bridge", bridge)
    updated = {"id": "n1", "title": "Shopping", "content_hash": "feed1234"}
    calls = _fake_run_one(monkeypatch, {"note_update": (True, updated, None), "note_checklist_restore": (True, {}, None)})

    def shrinking(op, args, timeout=60):                     # the second listing has lost the PDF
        if op == "note_attachments" and [c for c in bridge.calls if c[0] == "note_attachments"]:
            return True, {"attachments": ATT_ENTRIES[:1], "has_attachments": True}, None
        return bridge(op, args, timeout)
    monkeypatch.setattr(helper, "_run_notes_bridge", shrinking)
    ok, _, error = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "x", "mode": "append"})
    assert not ok and "lost 1 attachment" in error and "Nothing was changed" in error
    assert ("note_checklist_restore", {"id": "n1", "title": "Shopping"}, None) in calls


def test_an_update_checks_attachments_before_applying_its_checklist(monkeypatch):
    """With checklist changes in the rewrite, survival is checked before the new states are
    applied: when an attachment was lost, the only apply call is the old items going back."""
    bridge = _FakeBridge(CK_PARAS, attachments=ATT_ENTRIES)
    updated = {"id": "n1", "title": "Shopping", "bridge_apply": [{"text": "bread", "done": False}],
               "checklist_old": [{"text": "milk", "done": False}, {"text": "eggs", "done": True}]}
    calls = _fake_run_one(monkeypatch, {"note_update": (True, updated, None), "note_checklist_restore": (True, {}, None)})

    def shrinking(op, args, timeout=60):                     # the second listing has lost the PDF
        if op == "note_attachments" and [c for c in bridge.calls if c[0] == "note_attachments"]:
            return True, {"attachments": ATT_ENTRIES[:1], "has_attachments": True}, None
        return bridge(op, args, timeout)
    monkeypatch.setattr(helper, "_run_notes_bridge", shrinking)
    ok, _, error = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "- [ ] bread", "mode": "replace", "format": "markdown"})
    assert not ok and "lost 1 attachment" in error
    assert ("note_checklist_restore", {"id": "n1", "title": "Shopping"}, None) in calls
    applies = [c for c in bridge.calls if c[0] == "note_checklist_apply"]
    assert applies == [("note_checklist_apply", {"id": "n1", "items": [{"text": "milk", "done": False}, {"text": "eggs", "done": True}]})]


def test_an_update_says_so_when_the_old_checklist_cannot_be_put_back(monkeypatch):
    """The undo restores the body, but if putting the old checklist items back fails too,
    the error says the note may be inconsistent instead of claiming nothing was changed."""
    bridge = _FakeBridge(CK_PARAS, fail={"note_checklist_apply"}, attachments=ATT_ENTRIES)
    updated = {"id": "n1", "title": "Shopping", "content_hash": "feed1234",
               "checklist_old": [{"text": "milk", "done": False}]}
    calls = _fake_run_one(monkeypatch, {"note_update": (True, updated, None), "note_checklist_restore": (True, {}, None)})

    def shrinking(op, args, timeout=60):
        if op == "note_attachments" and [c for c in bridge.calls if c[0] == "note_attachments"]:
            return True, {"attachments": ATT_ENTRIES[:1], "has_attachments": True}, None
        return bridge(op, args, timeout)
    monkeypatch.setattr(helper, "_run_notes_bridge", shrinking)
    ok, _, error = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "x", "mode": "append"})
    assert not ok and "lost 1 attachment" in error
    assert "checklist items could not be" in error and "Read the note again" in error
    assert ("note_checklist_restore", {"id": "n1", "title": "Shopping"}, None) in calls


def test_an_update_refuses_when_attachments_cannot_be_checked(monkeypatch):
    monkeypatch.setattr(helper, "_run_notes_bridge", _FakeBridge(fail={"note_attachments"}))
    calls = _fake_run_one(monkeypatch, {"note_update": (True, {}, None)})
    ok, _, error = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "x", "mode": "append"})
    assert not ok and "could not check the note for attachments" in error and calls == []


def test_an_update_whose_apply_works_gets_its_hash_from_a_read(monkeypatch):
    monkeypatch.setattr(helper, "_run_notes_bridge", _FakeBridge(CK_PARAS))
    updated = {"id": "n1", "title": "Shopping", "bridge_apply": [{"text": "bread", "done": False}], "checklist_old": []}
    _fake_run_one(monkeypatch, {"note_update": (True, updated, None), "note_read": (True, {"content_hash": "feed1234"}, None)})
    ok, result, _ = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "- [ ] bread", "mode": "replace", "format": "markdown"})
    assert ok and result["content_hash"] == "feed1234" and "bridge_apply" not in result


# ------------------------------------------------------------------ notes pin, tags and smart folders: the bridge answers alone
def test_the_new_bridge_operations_are_validated_and_passed_through(monkeypatch):
    bridge = _FakeBridge()
    monkeypatch.setattr(helper, "_run_notes_bridge", bridge)
    ok, _, _ = helper.run_op("note_meta", {"id": "n1"})
    assert ok and bridge.calls[-1] == ("note_meta", {"id": "n1"})
    ok, _, _ = helper.run_op("note_set_pinned", {"id": "n1", "pinned": True})
    assert ok and bridge.calls[-1] == ("note_set_pinned", {"id": "n1", "pinned": True})
    ok, _, _ = helper.run_op("note_tag_add", {"id": "n1", "tag": "Work"})
    assert ok and bridge.calls[-1] == ("note_tag_add", {"id": "n1", "tag": "Work"})
    ok, _, _ = helper.run_op("notes_by_tag", {"tag": "Work", "limit": 5})
    assert ok and bridge.calls[-1] == ("notes_by_tag", {"tag": "Work", "limit": 5})
    ok, _, _ = helper.run_op("note_smart_folder_create", {"name": "Filed", "tags": "Work,Home"})
    assert ok and bridge.calls[-1] == ("note_smart_folder_create", {"name": "Filed", "tags": "Work,Home"})
    ok, _, error = helper.run_op("note_set_pinned", {"id": "n1", "pinned": "yes"})
    assert not ok and "true or false" in error
    ok, _, error = helper.run_op("note_tag_add", {"id": "n1"})
    assert not ok and "needs" in error


def test_a_read_carries_the_notes_pin_state_and_tags(monkeypatch):
    meta = {"is_pinned": True, "tags": [{"display": "Work", "standardized": "WORK"}], "has_tags": True}
    monkeypatch.setattr(helper, "_run_notes_bridge", _FakeBridge(meta=meta))
    _fake_run_one(monkeypatch, {"note_read": (True, {"id": "n1", "text": "hi"}, None)})
    ok, result, _ = helper.run_op("note_read", {"id": "n1"})
    assert ok and result["is_pinned"] is True and result["tags"] == ["Work"]


def test_a_read_without_a_bridge_keeps_exactly_the_old_result(monkeypatch):
    monkeypatch.setattr(helper, "_run_notes_bridge", _FakeBridge(missing=True))
    _fake_run_one(monkeypatch, {"note_read": (True, {"id": "n1", "text": "hi"}, None)})
    ok, result, _ = helper.run_op("note_read", {"id": "n1"})
    assert ok and result == {"id": "n1", "text": "hi"}


@pytest.mark.parametrize("lost_attachment", [True, False])
def test_an_update_whose_undo_fails_says_the_note_has_changed(monkeypatch, lost_attachment):
    bridge = _FakeBridge(CK_PARAS, fail={"note_checklist_apply"}, attachments=ATT_ENTRIES)
    updated = {"id": "n1", "title": "Shopping", "bridge_apply": [{"text": "bread", "done": False}],
               "checklist_old": [{"text": "milk", "done": False}]}
    _fake_run_one(monkeypatch, {"note_update": (True, updated, None), "note_checklist_restore": (False, None, "Notes is busy. Nothing was changed.")})

    def answer(op, args, timeout=60):
        if lost_attachment and op == "note_attachments" and [c for c in bridge.calls if c[0] == "note_attachments"]:
            return True, {"attachments": ATT_ENTRIES[:1], "has_attachments": True}, None
        return bridge(op, args, timeout)
    monkeypatch.setattr(helper, "_run_notes_bridge", answer)
    ok, _, error = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "- [ ] bread", "mode": "replace", "format": "markdown"})
    assert not ok and "The note HAS changed" in error and "Notes is busy" in error and "note-backups" in error
    assert "Nothing was changed" not in error


def test_an_undo_that_loses_the_old_checklist_says_so(monkeypatch):
    bridge = _FakeBridge(CK_PARAS, fail={"note_checklist_apply"})
    updated = {"id": "n1", "title": "Shopping", "bridge_apply": [{"text": "bread", "done": False}],
               "checklist_old": [{"text": "milk", "done": False}]}
    _fake_run_one(monkeypatch, {"note_update": (True, updated, None), "note_checklist_restore": (True, {}, None)})
    monkeypatch.setattr(helper, "_run_notes_bridge", bridge)
    ok, _, error = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "- [ ] bread", "mode": "replace", "format": "markdown"})
    assert not ok and "its checklist items could not be" in error and "Nothing was changed" not in error


def test_a_long_error_does_not_push_the_state_of_the_note_out(monkeypatch):
    updated = {"id": "n1", "title": "Shopping", "bridge_apply": [{"text": "bread", "done": False}]}
    _fake_run_one(monkeypatch, {"note_update": (True, updated, None), "note_checklist_restore": (False, None, "y" * 900)})
    bridge = _FakeBridge(CK_PARAS)
    monkeypatch.setattr(helper, "_run_notes_bridge", lambda op, args, timeout=60: (False, None, "x" * 900) if op == "note_checklist_apply" else bridge(op, args, timeout))
    _, _, error = helper.run_op("note_update", {"id": "n1", "title": "Shopping", "expected_hash": "abcd1234", "text": "- [ ] bread", "mode": "replace", "format": "markdown"})
    assert error.startswith("The note HAS changed") and "note-backups" in error and len(error) <= 500
