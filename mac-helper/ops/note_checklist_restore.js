// Put a note's body back from the newest backup note_update saved of it. Arguments: id, title.
// The helper runs this only when a rewrite's checklist items could not be put back through the
// notes bridge: the backup (the note's HTML from before the rewrite) goes back, and the helper
// then re-applies the note's previous checklist items. Refuses locked notes, a title that does
// not match, and notes in Recently Deleted, like note_update.
var RECENTLY_DELETED = ["recently deleted", "onlangs verwijderd", "zuletzt gelöscht", "récemment supprimées", "eliminadas recientemente"];
function norm(s) { return String(s || "").replace(/\s+/g, " ").trim().toLowerCase(); }

function findNote(app, id) {
  var n = app.notes.byId(id);
  try { n.id(); return n; } catch (e) {}
  var folders = app.folders();
  for (var i = 0; i < folders.length; i++) {
    var c = folders[i].notes.byId(id);
    try { c.id(); return c; } catch (e2) {}
  }
  throw new Error("note not found (-1728)");
}

function restore(app, a, env) {
  var n = findNote(app, a.id);
  var title = n.name();
  if (norm(title) !== norm(a.title)) throw new Error("title does not match: this id belongs to a note titled '" + title + "'. Nothing was changed.");
  var locked;
  try { locked = n.passwordProtected() === true; } catch (e) { throw new Error("could not check whether the note is locked. Nothing was changed."); }
  if (locked) throw new Error("the note is locked, so it is never changed. Nothing was changed.");
  var folder = null;
  try { folder = n.container().name(); } catch (e2) {}
  if (folder !== null && RECENTLY_DELETED.indexOf(norm(folder)) >= 0) throw new Error("the note is in Recently Deleted. Nothing was changed.");
  var dir = env.home + "/Library/Application Support/icloud-mac-helper/note-backups";
  var prefix = String(n.id()).replace(/[^A-Za-z0-9]+/g, "_").slice(-60) + "-";
  var names = env.list(dir).filter(function (x) { return x.indexOf(prefix) === 0 && /\.html$/.test(x); }).sort();
  if (!names.length) throw new Error("no backup of the note was found. Nothing was changed.");
  var path = dir + "/" + names[names.length - 1];
  var html = env.read(path);
  if (html === null || html === undefined) throw new Error("the backup could not be read. Nothing was changed.");
  n.body = html;
  return { id: n.id(), title: n.name(), backup: path };
}

function run(argv) {
  var a = JSON.parse(argv[0]);
  ObjC.import("Foundation");
  var env = {
    home: ObjC.unwrap($.NSHomeDirectory()),
    list: function (dir) {
      var out = [];
      var entries = $.NSFileManager.defaultManager.contentsOfDirectoryAtPathError(dir, null);
      if (!entries) return out;
      for (var i = 0; i < entries.count; i++) out.push(ObjC.unwrap(entries.objectAtIndex(i)));
      return out;
    },
    read: function (path) {
      var s = $.NSString.stringWithContentsOfFileEncodingError(path, $.NSUTF8StringEncoding, null);
      return s ? ObjC.unwrap(s) : null;
    }
  };
  return JSON.stringify(restore(Application('Notes'), a, env));
}
