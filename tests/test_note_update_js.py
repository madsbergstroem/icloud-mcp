"""ops/note_update.js run by Apple's JavaScript engine against a fake Notes: no Notes access, so no privacy prompt. macOS only."""
import json
import pathlib
import shutil
import subprocess

import pytest

OPS = pathlib.Path(__file__).parent.parent / "mac-helper" / "ops"
pytestmark = pytest.mark.skipif(not shutil.which("osascript"), reason="JXA needs macOS")

HARNESS = r"""
function fakeNote(o) {
  var n = { _id: o.id || "x-coredata://N/ICNote/p1", _name: o.name || "Shopping", _body: o.body || "<h1>Shopping</h1><div>milk</div>",
            _plain: o.plain !== undefined ? o.plain : "Shopping\nmilk", _locked: !!o.locked, _att: o.att || 0, _folder: o.folder || "Notes",
            _drop: o.dropAtt ? "always" : (o.dropAttOnce ? "once" : null), _dropped: false };
  var note = { id: function () { return n._id; }, name: function () { return n._name; }, plaintext: function () { return n._plain; },
               body: function () { return n._body; }, passwordProtected: function () { return n._locked; },
               attachments: function () { return new Array(n._att); }, container: function () { return { name: function () { return n._folder; } }; } };
  Object.defineProperty(note, "body", { get: function () { return function () { return n._body; }; },
    set: function (v) { if (n._drop && !(n._drop === "once" && n._dropped)) { n._dropped = true; v = v.replace(/<object\b[^>]*>[\s\S]*?<\/object>/g, ""); }
                        n._body = v; n._plain = v.replace(/<\/div><div>|<\/h1>/g, "\n").replace(/<[^>]+>/g, "").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&"); } });
  return { note: note, state: n };
}
function runCase(c) {
  var f = fakeNote(c.note || {});
  var app = { notes: { byId: function () { return f.note; } }, folders: function () { return []; } };
  var saved = [];
  var env = { home: "/tmp/h", stamp: "20260924T060000", write: function (dir, path, text) { saved.push([path, text]); return c.backupFails ? false : true; } };
  var args = c.args;
  if (args.expected_hash === "CURRENT") args.expected_hash = contentHash(f.state._plain);
  if (args.expected_hash === "CURRENT_MD") args.expected_hash = contentHash(f.state._body);
  if (args.expected_hash === "CURRENT_MD_CK") {
    var part = (args.checklist_current || []).map(function (p) { return (p.todo || "") + ":" + (p.done ? "1" : "0"); }).join(",");
    args.expected_hash = contentHash(f.state._body + "\u0001" + part);
  }
  try { var r = update(app, args, env); return { ok: true, result: r, body: f.state._body, saved: saved }; }
  catch (e) { return { ok: false, error: String(e.message || e), body: f.state._body, saved: saved }; }
}
function run(argv) { return JSON.stringify(JSON.parse(argv[0]).map(runCase)); }
"""


def run_cases(cases):
    src = (OPS / "note_update.js").read_text().replace("function run(argv)", "function realRun(argv)") + HARNESS
    p = subprocess.run(["osascript", "-l", "JavaScript", "-e", src, json.dumps(cases)], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def test_append_keeps_the_old_text_escapes_the_new_and_backs_up_first():
    (r,) = run_cases([{"args": {"id": "i", "title": "shopping", "expected_hash": "CURRENT", "text": "eggs <b>&\nbread", "mode": "append"}}])
    assert r["ok"], r
    assert r["body"] == "<h1>Shopping</h1><div>milk</div><div>eggs &lt;b&gt;&amp;</div><div>bread</div>"
    assert r["saved"][0][0].startswith("/tmp/h/Library/Application Support/icloud-mac-helper/note-backups/")
    assert r["saved"][0][1] == "<h1>Shopping</h1><div>milk</div>" and r["result"]["backup"] == r["saved"][0][0]


def test_replace_keeps_the_title_heading():
    (r,) = run_cases([{"args": {"id": "i", "title": "Shopping", "expected_hash": "CURRENT", "text": "cheese", "mode": "replace"}}])
    assert r["ok"] and r["body"] == "<h1>Shopping</h1><div>cheese</div>"


@pytest.mark.parametrize("case, message", [
    ({"args": {"id": "i", "title": "Other", "expected_hash": "CURRENT", "text": "x", "mode": "append"}}, "title does not match"),
    ({"args": {"id": "i", "title": "Shopping", "expected_hash": "deadbeef", "text": "x", "mode": "append"}}, "changed since it was read"),
    ({"note": {"locked": True}, "args": {"id": "i", "title": "Shopping", "expected_hash": "CURRENT", "text": "x", "mode": "append"}}, "locked"),
    ({"note": {"att": 2}, "args": {"id": "i", "title": "Shopping", "expected_hash": "CURRENT", "text": "x", "mode": "append"}}, "attachment"),
    ({"note": {"folder": "Recently Deleted"}, "args": {"id": "i", "title": "Shopping", "expected_hash": "CURRENT", "text": "x", "mode": "replace"}}, "Recently Deleted"),
    ({"args": {"id": "i", "title": "Shopping", "expected_hash": "CURRENT", "text": "x", "mode": "prepend"}}, "mode must be"),
    ({"note": {"body": "<h1>Shopping</h1><table><tr><td>1</td></tr></table>"}, "args": {"id": "i", "title": "Shopping", "expected_hash": "CURRENT", "text": "x", "mode": "append"}}, "table"),
    ({"backupFails": True, "args": {"id": "i", "title": "Shopping", "expected_hash": "CURRENT", "text": "x", "mode": "append"}}, "backup"),
])
def test_every_refusal_changes_nothing(case, message):
    (r,) = run_cases([case])
    assert not r["ok"] and message in r["error"] and "Nothing was changed" in r["error"]
    assert r["body"] == (case.get("note") or {}).get("body", "<h1>Shopping</h1><div>milk</div>")


def test_note_read_and_note_update_compute_the_same_hash():
    def hash_in(file):
        src = (OPS / file).read_text().replace("function run(argv)", "function realRun(argv)")
        src += '\nfunction run(argv) { return contentHash("Shopping\\nmilk ü 🥚"); }'
        return subprocess.run(["osascript", "-l", "JavaScript", "-e", src, "[]"], capture_output=True, text=True, timeout=30).stdout.strip()
    a, b = hash_in("note_read.js"), hash_in("note_update.js")
    assert a == b and len(a) == 8


def _fnv1a(text):
    h = 0x811C9DC5
    for ch in text:
        h ^= ord(ch)
        h = (h + ((h << 1) + (h << 4) + (h << 7) + (h << 8) + (h << 24))) & 0xFFFFFFFF
    return "%08x" % h


CK_NOTE = {"body": "<h1>Shopping</h1><ul><li>milk</li><li>eggs</li></ul>", "plain": "Shopping\nmilk\neggs"}
# What the helper hands the script after asking its notes bridge: the note's checklist items.
CK_CURRENT = [{"text": "milk", "checklist": True, "done": False, "todo": "t1"},
              {"text": "eggs", "checklist": True, "done": True, "todo": "t2"}]


def _ck_case(text, mode="replace", fmt="markdown", current=CK_CURRENT, note=None, expected="CURRENT_MD_CK"):
    args = {"id": "i", "title": "Shopping", "expected_hash": expected, "text": text, "mode": mode, "format": fmt}
    if current is not None:
        args["checklist_current"] = current
    return {"note": note if note is not None else CK_NOTE, "args": args}


def test_ticking_one_item_rewrites_nothing_and_hands_the_toggle_to_the_helper():
    (r,) = run_cases([_ck_case("- [x] milk\n- [x] eggs")])
    assert r["ok"], r
    assert r["body"] == CK_NOTE["body"]                                       # nothing was rewritten
    assert r["result"]["bridge_set"] == [{"todo": "t1", "done": True}]
    # The hash a read would now give: the unchanged HTML plus the new checklist state.
    assert r["result"]["content_hash"] == _fnv1a(CK_NOTE["body"] + "\u0001" + "t1:1,t2:1")


def test_a_text_change_rewrites_and_hands_the_items_to_the_helper():
    (r,) = run_cases([_ck_case("- [ ] milk\n- [ ] bread")])
    assert r["ok"], r
    assert "<li>bread</li>" in r["body"] and "eggs" not in r["body"]
    assert r["result"]["bridge_apply"] == [{"text": "milk", "done": False}, {"text": "bread", "done": False}]
    assert r["result"]["checklist_old"] == [{"text": "milk", "done": False}, {"text": "eggs", "done": True}]
    assert "content_hash" not in r["result"]                                  # the helper refreshes it after the apply


def test_appending_to_a_checklist_note_keeps_the_old_items_and_adds_the_new():
    (r,) = run_cases([_ck_case("- [ ] butter", mode="append")])
    assert r["ok"], r
    assert r["result"]["bridge_apply"] == [{"text": "milk", "done": False}, {"text": "eggs", "done": True}, {"text": "butter", "done": False}]


def test_plain_text_never_touches_a_checklist_note():
    (r,) = run_cases([_ck_case("milk\neggs", fmt="plain", expected="CURRENT")])
    assert not r["ok"] and "contains a checklist" in r["error"] and r["body"] == CK_NOTE["body"]


def test_a_checklist_can_be_added_to_a_note_that_had_none():
    case = _ck_case("- [ ] milk\n- [x] eggs", current=[], note={"body": "<h1>Shopping</h1><div>soon</div>", "plain": "Shopping\nsoon"},
                    expected="CURRENT_MD")
    (r,) = run_cases([case])
    assert r["ok"], r
    assert r["result"]["bridge_apply"] == [{"text": "milk", "done": False}, {"text": "eggs", "done": True}]


def test_checklist_lines_without_a_bridge_are_refused():
    case = _ck_case("- [ ] milk", current=None, note={"body": "<h1>Shopping</h1><div>soon</div>", "plain": "Shopping\nsoon"},
                    expected="CURRENT_MD")
    (r,) = run_cases([case])
    assert not r["ok"] and "notes bridge" in r["error"]


def test_if_notes_cannot_answer_the_safety_checks_nothing_is_changed():
    src = (OPS / "note_update.js").read_text().replace("function run(argv)", "function realRun(argv)") + HARNESS.replace(
        "attachments: function () { return new Array(n._att); }", "attachments: function () { throw new Error('-1728'); }")
    p = subprocess.run(["osascript", "-l", "JavaScript", "-e", src, json.dumps([{"args": {"id": "i", "title": "Shopping",
                        "expected_hash": "CURRENT", "text": "x", "mode": "append"}}])], capture_output=True, text=True, timeout=30)
    (r,) = json.loads(p.stdout)
    assert not r["ok"] and "could not check the note for attachments" in r["error"] and r["body"] == "<h1>Shopping</h1><div>milk</div>"


# ------------------------------------------------------------------ attachments: carried over, never dropped
ATT_BLOCK = '<div><object type="application/x-apple-msg-attachment" data="photo.jpg"></object></div>'
ATT_NOTE = {"body": "<h1>Shopping</h1><div>milk</div>" + ATT_BLOCK + "<div>eggs</div>", "plain": "Shopping\nmilk\neggs", "att": 1}


def _att_case(text, mode="append", fmt=None, note=None, expected="CURRENT", **kw):
    args = {"id": "i", "title": "Shopping", "expected_hash": expected, "text": text, "mode": mode}
    if fmt:
        args["format"] = fmt
    args.update(kw)
    return {"note": note if note is not None else ATT_NOTE, "args": args}


def test_append_keeps_the_attachment_block_byte_for_byte():
    (r,) = run_cases([_att_case("bread")])
    assert r["ok"], r
    assert r["body"] == ATT_NOTE["body"] + "<div>bread</div>"
    assert r["result"]["attachments_preserved"] == 1


def test_markdown_replace_puts_the_block_where_the_attachment_line_stands():
    (r,) = run_cases([_att_case("milk\n\n[attachment]\n\neggs", mode="replace", fmt="markdown", expected="CURRENT_MD")])
    assert r["ok"], r
    assert r["body"] == "<h1>Shopping</h1><div>milk</div>" + ATT_BLOCK + "<div>eggs</div>"


def test_markdown_replace_without_an_attachment_line_keeps_it_at_the_end():
    (r,) = run_cases([_att_case("just text", mode="replace", fmt="markdown", expected="CURRENT_MD")])
    assert r["ok"], r
    assert r["body"] == "<h1>Shopping</h1><div>just text</div>" + ATT_BLOCK


def test_plain_replace_keeps_the_attachment_at_the_end():
    (r,) = run_cases([_att_case("just text", mode="replace")])
    assert r["ok"], r
    assert r["body"] == "<h1>Shopping</h1><div>just text</div>" + ATT_BLOCK


def test_more_attachment_lines_than_attachments_is_refused():
    (r,) = run_cases([_att_case("[attachment]\n\n[attachment]", mode="replace", fmt="markdown", expected="CURRENT_MD")])
    assert not r["ok"] and "more '[attachment]' lines" in r["error"] and r["body"] == ATT_NOTE["body"]


def test_an_attachment_line_in_an_append_is_refused():
    (r,) = run_cases([_att_case("[attachment]", mode="append", fmt="markdown", expected="CURRENT_MD")])
    assert not r["ok"] and "keeps the note's attachments where they are" in r["error"] and r["body"] == ATT_NOTE["body"]


def test_an_attachment_inside_other_content_is_refused():
    note = {"body": '<h1>Shopping</h1><div>look <object type="application/x-apple-msg-attachment" data="photo.jpg"></object> here</div>',
            "plain": "Shopping\nlook here", "att": 1}
    (r,) = run_cases([_att_case("bread", note=note)])
    assert not r["ok"] and "inside other content" in r["error"] and r["body"] == note["body"]


def test_a_count_the_bridge_disagrees_with_is_refused():
    (r,) = run_cases([_att_case("bread", attachments_expected=2)])
    assert not r["ok"] and "could be found in its text" in r["error"] and r["body"] == ATT_NOTE["body"]


def test_when_notes_drops_the_attachment_the_old_body_is_put_back():
    note = dict(ATT_NOTE, dropAttOnce=True)
    (r,) = run_cases([_att_case("bread", note=note)])
    assert not r["ok"] and "old text was put back" in r["error"] and r["body"] == ATT_NOTE["body"]


def test_when_even_the_restore_loses_it_the_error_says_so():
    note = dict(ATT_NOTE, dropAtt=True)
    (r,) = run_cases([_att_case("bread", note=note)])
    assert not r["ok"] and "may have lost an attachment" in r["error"]


SECTION_BODY = ("<h1>Doc</h1>\n<div>intro</div>\n<h2>Alpha</h2>\n<div>a1</div>\n<div>a2</div>\n"
                "<h2>Beta</h2>\n<div>b1</div>")


def _section_args(**kw):
    args = {"id": "i", "title": "Doc", "expected_hash": "CURRENT_MD", "text": "fresh",
            "mode": "section", "format": "markdown", "heading": "Alpha"}
    args.update(kw)
    return args


def test_a_section_replace_rewrites_only_that_section_byte_for_byte():
    note = {"name": "Doc", "body": SECTION_BODY, "plain": "Doc\nintro\nAlpha\na1\na2\nBeta\nb1"}
    (r,) = run_cases([{"note": note, "args": _section_args()}])
    assert r["ok"], r
    assert r["body"] == ("<h1>Doc</h1>\n<div>intro</div>\n<h2>Alpha</h2>\n<div>fresh</div>"
                          "<h2>Beta</h2>\n<div>b1</div>")
    # Everything before the section and from the next heading on is the original, untouched.
    assert r["body"].startswith("<h1>Doc</h1>\n<div>intro</div>\n<h2>Alpha</h2>\n")
    assert r["body"].endswith("<h2>Beta</h2>\n<div>b1</div>")
    assert r["result"]["heading"] == "Alpha" and r["result"]["mode"] == "section"


def test_a_section_insert_keeps_the_old_body_and_adds_at_the_sections_end():
    note = {"name": "Doc", "body": SECTION_BODY, "plain": "Doc\nintro\nAlpha\na1\na2\nBeta\nb1"}
    (r,) = run_cases([{"note": note, "args": _section_args(section_action="insert")}])
    assert r["ok"], r
    assert r["body"] == ("<h1>Doc</h1>\n<div>intro</div>\n<h2>Alpha</h2>\n<div>a1</div>\n<div>a2</div>\n"
                          "<div>fresh</div><h2>Beta</h2>\n<div>b1</div>")


def test_a_section_edit_can_empty_a_section_and_miss_no_other():
    note = {"name": "Doc", "body": SECTION_BODY, "plain": "Doc\nintro\nAlpha\na1\na2\nBeta\nb1"}
    (r,) = run_cases([{"note": note, "args": _section_args(text="", heading="Beta")}])
    assert r["ok"], r
    assert r["body"] == "<h1>Doc</h1>\n<div>intro</div>\n<h2>Alpha</h2>\n<div>a1</div>\n<div>a2</div>\n<h2>Beta</h2>\n"


@pytest.mark.parametrize("args, message", [
    (_section_args(heading="Gamma"), "no section headed"),
    (_section_args(format="plain"), "markdown"),
    (_section_args(section_action="move"), "section_action"),
    (_section_args(heading="Doc"), "no section headed"),
])
def test_section_refusals_change_nothing(args, message):
    note = {"name": "Doc", "body": SECTION_BODY, "plain": "Doc\nintro\nAlpha\na1\na2\nBeta\nb1"}
    if args.get("format") == "plain":
        args["expected_hash"] = "CURRENT"
    (r,) = run_cases([{"note": note, "args": args}])
    assert not r["ok"] and message in r["error"] and r["body"] == SECTION_BODY


def test_a_section_replace_hands_the_bridge_the_whole_checklist_in_order():
    body = ("<h1>Doc</h1>\n<h2>Alpha</h2>\n<ul><li>one</li><li>two</li></ul>\n"
            "<h2>Beta</h2>\n<ul><li>three</li></ul>")
    ck = [{"text": "one", "checklist": True, "done": False, "todo": "t1"},
          {"text": "two", "checklist": True, "done": True, "todo": "t2"},
          {"text": "three", "checklist": True, "done": False, "todo": "t3"}]
    args = _section_args(text="- [ ] fresh item", expected_hash="CURRENT_MD_CK", checklist_current=ck)
    (r,) = run_cases([{"note": {"name": "Doc", "body": body, "plain": "Doc\nAlpha\none\ntwo\nBeta\nthree"}, "args": args}])
    assert r["ok"], r
    assert r["result"]["bridge_apply"] == [{"text": "fresh item", "done": False}, {"text": "three", "done": False}]
    assert r["result"]["checklist_old"] == [{"text": "one", "done": False}, {"text": "two", "done": True}, {"text": "three", "done": False}]


def test_a_section_keeps_its_attachment_where_the_attachment_line_stands():
    block = '<div><object type="image/png"></object><br></div>'
    body = "<h1>Doc</h1>\n<h2>Alpha</h2>\n<div>a1</div>\n" + block + "\n<h2>Beta</h2>\n<div>b1</div>"
    note = {"name": "Doc", "body": body, "plain": "Doc\nAlpha\na1\nBeta\nb1", "att": 1}
    (r,) = run_cases([{"note": note, "args": _section_args(text="fresh\n\n[attachment]")}])
    assert r["ok"], r
    assert block in r["body"] and r["body"].index(block) > r["body"].index("fresh")
    assert r["body"].endswith("<h2>Beta</h2>\n<div>b1</div>")
    (r2,) = run_cases([{"note": note, "args": _section_args(text="fresh")}])
    assert not r2["ok"] and "attachment" in r2["error"] and r2["body"] == body
