// notes-bridge — the checklist state of Apple Notes, which the scripting interface cannot see.
//
// Notes stores a note's text as styled paragraphs in its private data model (the NotesShared
// framework). A checklist is not in the note's body HTML at all: the Notes app renders a checklist
// as a plain <ul> there, so a scripted read cannot tell a checklist from a bulleted list, and no
// markup can create one. The state lives on each paragraph's ICTTParagraphStyle: style 103 with an
// ICTTTodo (a stable UUID and a done flag). This program reads and writes exactly that, through the
// private framework, the same way reminders-eventkit writes the Reminders URL attachment through
// ReminderKit: every private call is guarded, and anything unexpected is an error, never a guess.
//
// It links against the real Notes store (NoteStore.sqlite in the group.com.apple.notes container),
// which is why install.sh signs it with the application-groups entitlement for that group: without
// the entitlement the container does not resolve and no note is found. It opens a FRESH
// ICNoteContext rather than the shared one: the shared context never finishes setting up outside
// the Notes app (its managedObjectContext stays nil), while a fresh context connects to the store
// through the XPC store service. A note is addressed by the same id the scripting interface uses:
// that id IS the note's Core Data URI (x-coredata://<store>/ICNote/p<pk>).
//
// Usage: notes-bridge <operation> '<json arguments>'
// One JSON object on stdout; a failure is one line on stderr and exit 1. Nothing else is printed.
//
// Operations:
//   note_paragraphs    {"id"}                                   -> {"paragraphs": [...], "has_checklist": bool}
//   note_checklist_apply {"id", "items": [{"text", "done"}]}
//        Turn paragraphs into checklist items (or fix their done state, keeping the item's todo
//        UUID). Items are matched to paragraphs by their text, in order, skipping the title
//        paragraph; if any item matches no paragraph, nothing is changed.
//   note_checklist_set {"id", "items": [{"todo", "done"}]}
//        Set the done state of existing checklist items, found by their todo UUID. Nothing else
//        about the note is touched.
//   note_attachments   {"id"}                                   -> {"attachments": [...], "has_attachments": bool}
//        The note's attachments in document order (from the mergeable string's NSAttachment
//        attributes, the same place checklist state is read from). A gallery is one entry,
//        followed by its photos as entries with "parent" set to the gallery's id. An entry is
//        {"id", "name", "filename", "type", "size", "kind"} plus "is_table" for a table and
//        "parent" for a gallery photo; size is null when Notes does not know it.
//   note_attachment_data {"id", "attachment_id", "max_bytes"}
//        -> {"attachment": {..., "content_base64": "..."}}: the attachment's own bytes, from its
//        media. Tables, galleries and link attachments have no bytes of their own and are refused.
//   note_attachment_add {"id", "uti", "filename", "content_base64"} -> {"attachment": {...}}
//        Add one attachment to the note through ICNote's own addAttachmentWithUTI:data:filename:.
//   note_meta          {"id"}                                   -> {"is_pinned": bool, "tags": [{"display", "standardized"}], "has_tags": bool}
//        The note's pin state and tags. A tag is a hashtag in the note's text: Notes keeps an
//        ICHashtag per tag (display text plus a standardized form) and the note derives its tag
//        list from the hashtag attachments in its mergeable string, which is where both are read.
//   note_set_pinned    {"id", "pinned": bool}                   -> note_meta after the change
//        Set ICNote.isPinned (a stored property; there is no scripting-interface equivalent).
//   note_tag_add       {"id", "tag"}                            -> note_meta after the change
//        Add a tag: find or create the account's ICHashtag, create the ICInlineAttachment that
//        carries it (typeUTI com.apple.notes.inlinetextattachment.hashtag, tokenContentIdentifier
//        the standardized tag, altText "#<tag>") and insert its U+FFFC character, carrying an
//        ICTTAttachment with the attachment's identifier and UTI, at the end of the note's
//        mergeable string. Verified against the store afterwards: the note's own derived
//        hashtagContentIdentifiers must list the tag, or the change is reported as not made.
//   note_tag_remove    {"id", "tag"}                            -> note_meta after the change
//        Remove a tag: delete its characters from the mergeable string and delete the inline
//        attachment objects behind them. A tag the note does not have is refused.
//   note_tags          {}                                       -> {"tags": [{"display", "standardized"}]}
//        Every hashtag in the store, in display order.
//   notes_by_tag       {"tag", "limit"}                         -> {"notes": [{"id", "title", "modified"}]}
//        Notes whose derived tag list contains the tag, newest first. The tag list is derived,
//        not stored, so every note is fetched and filtered; locked and deleted notes are skipped.
//   note_smart_folders {}                                       -> {"folders": [{"id", "name", "tags", "query"}]}
//        The account's smart folders (ICFolder folderType 2) with the tags their query names.
//   note_smart_folder_create {"name", "tags": "Work,Home"}      -> {"folder": {...}}
//        Create a smart folder whose query is the one Notes itself writes for a tag folder:
//        {"entity":"note","type":{"and":[{"deleted":false},{"and":[{"tag":...}, ...]}]}} with the
//        standardized tags. A smart folder with the same name is refused.
//
// A paragraph entry is {"text": "...", "checklist": false} or, for a checklist item,
// {"text": "...", "checklist": true, "done": bool, "todo": "<uuid>"}. Paragraphs are in document
// order and include the title paragraph (index 0); a paragraph's text has no trailing newline.

import Foundation
import ObjectiveC
import Darwin
import CoreData

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(("notes-bridge: " + message + "\n").data(using: .utf8)!)
    exit(1)
}

// MARK: - Guarded private-framework calls
//
// Scalar-returning methods are always called through their IMP with a @convention(c) cast:
// NSObject.perform cannot return a scalar (it hands back a garbage pointer and the process
// crashes), which is how the probes read style/done/save results. Object-returning calls go
// through perform, which is safe for them. Every helper returns nil when the object does not
// respond, so a changed private API degrades to an error instead of a crash.

let notesShared = dlopen("/System/Library/PrivateFrameworks/NotesShared.framework/NotesShared", RTLD_NOW | RTLD_LAZY)

func privateClass(_ name: String) -> AnyClass? { objc_getClass(name) as? AnyClass }

func callObj(_ obj: NSObject, _ sel: String) -> NSObject? {
    let s = NSSelectorFromString(sel)
    guard obj.responds(to: s) else { return nil }
    return obj.perform(s)?.takeUnretainedValue() as? NSObject
}

typealias IntFn = @convention(c) (AnyObject, Selector) -> Int
typealias BoolFn = @convention(c) (AnyObject, Selector) -> Bool
typealias VoidIntFn = @convention(c) (AnyObject, Selector, Int) -> Void
typealias VoidObjFn = @convention(c) (AnyObject, Selector, AnyObject) -> Void

func intCall(_ obj: NSObject, _ name: String) -> Int? {
    let sel = NSSelectorFromString(name)
    guard obj.responds(to: sel), let m = class_getInstanceMethod(type(of: obj), sel) else { return nil }
    return unsafeBitCast(method_getImplementation(m), to: IntFn.self)(obj as AnyObject, sel)
}

func boolCall(_ obj: NSObject, _ name: String) -> Bool? {
    let sel = NSSelectorFromString(name)
    guard obj.responds(to: sel), let m = class_getInstanceMethod(type(of: obj), sel) else { return nil }
    return unsafeBitCast(method_getImplementation(m), to: BoolFn.self)(obj as AnyObject, sel)
}

func voidIntCall(_ obj: NSObject, _ name: String, _ v: Int) {
    let sel = NSSelectorFromString(name)
    guard obj.responds(to: sel), let m = class_getInstanceMethod(type(of: obj), sel) else { return }
    unsafeBitCast(method_getImplementation(m), to: VoidIntFn.self)(obj as AnyObject, sel, v)
}

func voidObjCall(_ obj: NSObject, _ name: String, _ v: NSObject) {
    let sel = NSSelectorFromString(name)
    guard obj.responds(to: sel), let m = class_getInstanceMethod(type(of: obj), sel) else { return }
    unsafeBitCast(method_getImplementation(m), to: VoidObjFn.self)(obj as AnyObject, sel, v as AnyObject)
}

func isKind(_ obj: NSObject, _ name: String) -> Bool {
    guard let c = privateClass(name) else { return false }
    let sel = NSSelectorFromString("isKindOfClass:")
    typealias KindFn = @convention(c) (AnyObject, Selector, AnyClass) -> Bool
    guard let m = class_getInstanceMethod(type(of: obj), sel) else { return false }
    return unsafeBitCast(method_getImplementation(m), to: KindFn.self)(obj as AnyObject, sel, c)
}

// MARK: - Opening the store and finding the note

var theContext: NSObject?
var theMOC: NSObject?

func openStore() {
    guard notesShared != nil else { fail("the Notes framework could not be loaded") }
    guard let ctxClass = privateClass("ICNoteContext") else { fail("the Notes framework has no ICNoteContext") }
    let initSel = NSSelectorFromString("initWithOptions:")
    typealias InitFn = @convention(c) (AnyObject, Selector, UInt) -> NSObject?
    guard let m = class_getInstanceMethod(ctxClass, initSel) else { fail("ICNoteContext has no initWithOptions:") }
    guard let uninit = (ctxClass as AnyObject).perform(NSSelectorFromString("alloc"))?.takeUnretainedValue() as? NSObject,
          let context = unsafeBitCast(method_getImplementation(m), to: InitFn.self)(uninit as AnyObject, initSel, 0)
    else { fail("a Notes context could not be created") }
    theContext = context
    // The context connects to the store asynchronously; spin the run loop until its
    // managedObjectContext appears (a second or two), like the probes did.
    for _ in 0..<40 {
        if let moc = callObj(context, "managedObjectContext") { theMOC = moc; return }
        RunLoop.current.run(mode: .default, before: Date().addingTimeInterval(0.25))
    }
    fail("the Notes data store did not open")
}

func onMOC(_ body: @escaping () -> Void) {
    guard let moc = theMOC else { fail("the Notes data store is not open") }
    let sel = NSSelectorFromString("performBlockAndWait:")
    typealias PBF = @convention(c) (AnyObject, Selector, AnyObject) -> Void
    guard let m = class_getInstanceMethod(type(of: moc), sel) else { fail("the Notes context cannot run a block") }
    let block: @convention(block) () -> Void = body
    unsafeBitCast(method_getImplementation(m), to: PBF.self)(moc as AnyObject, sel, block as AnyObject)
}

// Resolve the note inside the MOC's queue. Returns nil when the id does not resolve to a note
// (yet — the Notes app may not have committed a just-created note, so callers retry).
func findNote(_ id: String) -> NSObject? {
    guard let moc = theMOC, let psc = callObj(moc, "persistentStoreCoordinator"), let url = NSURL(string: id) else { return nil }
    guard let oid = (psc as AnyObject).perform(NSSelectorFromString("managedObjectIDForURIRepresentation:"), with: url as AnyObject)?.takeUnretainedValue() as? NSObject else { return nil }
    // existingObjectWithID:error: returns nil for a missing object; objectWithID: would hand back
    // a fault that raises when touched.
    let sel = NSSelectorFromString("existingObjectWithID:error:")
    typealias ExistingFn = @convention(c) (AnyObject, Selector, AnyObject, UnsafeMutablePointer<NSError?>) -> AnyObject?
    if let m = class_getInstanceMethod(type(of: moc), sel) {
        var err: NSError?
        guard let note = unsafeBitCast(method_getImplementation(m), to: ExistingFn.self)(moc as AnyObject, sel, oid as AnyObject, &err) as? NSObject else { return nil }
        return isKind(note, "ICNote") ? note : nil
    }
    guard let note = (moc as AnyObject).perform(NSSelectorFromString("objectWithID:"), with: oid)?.takeUnretainedValue() as? NSObject else { return nil }
    return isKind(note, "ICNote") ? note : nil
}

func openNote(_ id: String) -> NSObject {
    var found: NSObject?
    for attempt in 0..<6 {
        onMOC { found = findNote(id) }
        if let note = found {
            if boolCall(note, "isLocked") == true { fail("the note is locked") }
            return note
        }
        if attempt < 5 { Thread.sleep(forTimeInterval: 0.3) }
    }
    fail("note not found: \(id)")
}

// MARK: - Paragraphs

struct Para {
    var range: NSRange          // includes the trailing newline, except perhaps on the last paragraph
    var text: String            // without the newline
    var style: NSObject?        // the paragraph's ICTTParagraphStyle, if any
    var isChecklist: Bool
    var done: Bool?
    var todoUUID: String        // "" when the paragraph has no todo
}

// The note's paragraphs from its mergeable attributed string. The snapshot returned by
// attributedString is what the probes read: the mergeable string's own string accessor does not
// answer outside the app, the snapshot's does.
func readParagraphs(_ note: NSObject) -> (mergeable: NSObject, paras: [Para])? {
    guard let ms = callObj(note, "mergeableString"), let snap = callObj(ms, "attributedString"),
          let s = callObj(snap, "string") as? NSString else { return nil }
    let ns = s as NSString
    var ranges: [NSRange] = []
    var start = 0
    var i = 0
    while i < ns.length {
        if ns.character(at: i) == 10 { ranges.append(NSRange(location: start, length: i - start + 1)); start = i + 1 }
        i += 1
    }
    if start < ns.length { ranges.append(NSRange(location: start, length: ns.length - start)) }
    let attrSel = NSSelectorFromString("attribute:atIndex:effectiveRange:")
    typealias AttrFn = @convention(c) (AnyObject, Selector, AnyObject, Int, UnsafeMutablePointer<NSRange>) -> AnyObject?
    let attrImp: AttrFn? = class_getInstanceMethod(type(of: snap), attrSel).map { unsafeBitCast(method_getImplementation($0), to: AttrFn.self) }
    var paras: [Para] = []
    for r in ranges {
        var textLength = r.length
        if textLength > 0 && ns.character(at: r.location + textLength - 1) == 10 { textLength -= 1 }
        let text = ns.substring(with: NSRange(location: r.location, length: textLength))
        var style: NSObject?
        var isChecklist = false
        var done: Bool?
        var todoUUID = ""
        if ns.length > 0, let attrImp = attrImp {
            var eff = NSRange(location: NSNotFound, length: 0)
            let at = min(r.location, ns.length - 1)
            if let v = attrImp(snap as AnyObject, attrSel, "TTStyle" as NSString, at, &eff) as? NSObject {
                style = v
                isChecklist = boolCall(v, "isChecklist") ?? false
                if let todo = callObj(v, "todo") {
                    done = boolCall(todo, "done")
                    if let u = callObj(todo, "uuid") as? NSUUID { todoUUID = u.uuidString }
                }
            }
        }
        paras.append(Para(range: r, text: text, style: style, isChecklist: isChecklist, done: done, todoUUID: todoUUID))
    }
    return (ms, paras)
}

func paragraphJSON(_ paras: [Para]) -> [String: Any] {
    let list: [[String: Any]] = paras.map { p in
        if p.isChecklist { return ["text": p.text, "checklist": true, "done": p.done ?? false, "todo": p.todoUUID] }
        return ["text": p.text, "checklist": false]
    }
    return ["paragraphs": list, "has_checklist": paras.contains { $0.isChecklist }]
}

// MARK: - Writing checklist state

// Turn one paragraph into a checklist item with the given done state, keeping its todo UUID when
// it already is one (a re-created todo with the same UUID is what the probes verified: mutating
// the todo in place would not mark the mergeable string changed). The style is a mutable copy of
// the paragraph's current style, so its indent and other formatting survive.
func applyChecklist(_ ms: NSObject, _ para: Para, done: Bool) {
    guard let current = para.style else { fail("a paragraph has no style to convert") }
    guard let copy = (current as AnyObject).perform(NSSelectorFromString("mutableCopy"))?.takeUnretainedValue() as? NSObject
    else { fail("a paragraph style could not be copied") }
    guard let todoClass = privateClass("ICTTTodo") else { fail("the Notes framework has no ICTTTodo") }
    let uuid = para.todoUUID.isEmpty ? NSUUID() : (NSUUID(uuidString: para.todoUUID) ?? NSUUID())
    let initSel = NSSelectorFromString("initWithIdentifier:done:")
    typealias TodoInitFn = @convention(c) (AnyObject, Selector, NSUUID, Bool) -> NSObject?
    guard let tm = class_getInstanceMethod(todoClass, initSel),
          let uninit = (todoClass as AnyObject).perform(NSSelectorFromString("alloc"))?.takeUnretainedValue() as? NSObject,
          let todo = unsafeBitCast(method_getImplementation(tm), to: TodoInitFn.self)(uninit as AnyObject, initSel, uuid, done)
    else { fail("a checklist item could not be created") }
    voidIntCall(copy, "setStyle:", 103)   // 103 is the checklist paragraph style (verified against app-made checklists)
    voidObjCall(copy, "setTodo:", todo)
    // The style is applied RUN BY RUN, each time with that run's own full attribute set:
    // character formatting lives in per-run attributes (ICTTFont and friends), and applying one
    // attribute dictionary over the whole paragraph — setAttributes or addAttributes alike —
    // made the mergeable string flatten the paragraph into a single run (first the formatting
    // vanished entirely; then the whole paragraph took the first run's font). Both verified
    // live against a bold checklist item. Per-run setAttributes keeps every run exactly as it
    // was, with only its paragraph style swapped.
    typealias AttrsFn = @convention(c) (AnyObject, Selector, NSDictionary, NSRange) -> Void
    let setSel = NSSelectorFromString("setAttributes:range:")
    guard let sm = class_getInstanceMethod(type(of: ms), setSel) else { fail("the note text cannot be restyled") }
    let setFn = unsafeBitCast(method_getImplementation(sm), to: AttrsFn.self)
    var runs: [(NSDictionary, NSRange)] = []
    if let snap = callObj(ms, "attributedString") {
        let allSel = NSSelectorFromString("attributesAtIndex:effectiveRange:")
        typealias AllFn = @convention(c) (AnyObject, Selector, Int, UnsafeMutablePointer<NSRange>) -> NSDictionary?
        if let m = class_getInstanceMethod(type(of: snap), allSel) {
            let allFn = unsafeBitCast(method_getImplementation(m), to: AllFn.self)
            var i = para.range.location
            let end = para.range.location + para.range.length
            while i < end {
                var eff = NSRange(location: NSNotFound, length: 0)
                guard let d = allFn(snap as AnyObject, allSel, i, &eff), eff.location != NSNotFound, eff.length > 0 else { break }
                let r = NSIntersectionRange(eff, para.range)
                if r.length > 0 { runs.append((d, r)) }
                i = eff.location + eff.length
            }
        }
    }
    if runs.isEmpty { runs = [(["TTStyle": copy] as NSDictionary, para.range)] }
    for (attrs, range) in runs {
        let merged = NSMutableDictionary(dictionary: attrs)
        merged["TTStyle"] = copy
        setFn(ms as AnyObject, setSel, merged, range)
    }
}

func save(_ note: NSObject) {
    // saveNoteData returns a BOOL, so it goes through the IMP like every scalar (perform crashed
    // the probes here). The context save persists what saveNoteData wrote into the object.
    guard boolCall(note, "saveNoteData") == true else { fail("the note could not be saved") }
    guard let moc = theMOC else { fail("the Notes data store is not open") }
    let sel = NSSelectorFromString("save:")
    typealias SaveFn = @convention(c) (AnyObject, Selector, UnsafeMutablePointer<NSError?>) -> Bool
    guard let m = class_getInstanceMethod(type(of: moc), sel) else { fail("the Notes context cannot save") }
    var err: NSError?
    guard unsafeBitCast(method_getImplementation(m), to: SaveFn.self)(moc as AnyObject, sel, &err)
    else { fail("the note could not be saved: \(err?.localizedDescription ?? "unknown error")") }
}

// MARK: - Operations

func emit(_ value: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: value),
          let text = String(data: data, encoding: .utf8) else { fail("the result could not be encoded") }
    print(text)
}

func opParagraphs(id: String) -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        guard let read = readParagraphs(note) else { fail("the note's text could not be read") }
        result = paragraphJSON(read.paras)
    }
    return result!
}

func opApply(id: String, items: [[String: Any]]) -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        guard let read = readParagraphs(note) else { fail("the note's text could not be read") }
        // Match every item to a paragraph before changing anything: a mismatch means nothing
        // is applied. Paragraph 0 is the title, which is never a checklist item.
        var targets: [(Para, Bool)] = []
        var at = 1
        for item in items {
            guard let text = item["text"] as? String, let done = item["done"] as? Bool
            else { fail("each checklist item needs a text and a done state") }
            var found: Para?
            while at < read.paras.count {
                let para = read.paras[at]
                at += 1
                if para.text.trimmingCharacters(in: .whitespaces) == text.trimmingCharacters(in: .whitespaces) { found = para; break }
            }
            guard let para = found else { fail("the checklist item '\(text)' was not found in the note; nothing was changed") }
            targets.append((para, done))
        }
        for (para, done) in targets { applyChecklist(read.mergeable, para, done: done) }
        if !targets.isEmpty { save(note) }
        guard let after = readParagraphs(note) else { fail("the note's text could not be read back") }
        result = paragraphJSON(after.paras)
    }
    return result!
}

func opSet(id: String, items: [[String: Any]]) -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        guard let read = readParagraphs(note) else { fail("the note's text could not be read") }
        var targets: [(Para, Bool)] = []
        for item in items {
            guard let todo = item["todo"] as? String, let done = item["done"] as? Bool
            else { fail("each checklist change needs a todo id and a done state") }
            guard let para = read.paras.first(where: { $0.isChecklist && $0.todoUUID.caseInsensitiveCompare(todo) == .orderedSame })
            else { fail("checklist item \(todo) was not found; nothing was changed") }
            targets.append((para, done))
        }
        for (para, done) in targets { applyChecklist(read.mergeable, para, done: done) }
        if !targets.isEmpty { save(note) }
        guard let after = readParagraphs(note) else { fail("the note's text could not be read back") }
        result = paragraphJSON(after.paras)
    }
    return result!
}


// MARK: - Attachments
//
// An attachment lives in the note's mergeable string as a U+FFFC character carrying an
// NSAttachment attribute (an ICTTAttachment with the attachment's identifier and UTI), which is
// what fixes its place in the document. The ICAttachment object behind the identifier carries
// the type, title and media; the media carries the bytes (also as a file on disk, which is how
// the size is read without loading the data).

func attachmentKind(_ uti: String, _ att: NSObject) -> String {
    if uti == "com.apple.notes.table" || boolCall(att, "isTable") == true { return "table" }
    if uti == "com.apple.notes.gallery" { return "gallery" }
    if uti.hasPrefix("public.image") || uti == "public.jpeg" || uti == "public.png" || uti == "public.heic" || uti == "public.tiff" || uti == "com.compuserve.gif" { return "image" }
    if uti == "com.adobe.pdf" { return "pdf" }
    if uti.hasPrefix("com.apple.drawing") || uti.hasPrefix("com.apple.notes.drawing") { return "drawing" }
    if uti.hasPrefix("public.audio") || uti.hasPrefix("com.apple.coreaudio") { return "audio" }
    if uti == "public.url" || uti == "com.apple.notes.url" { return "url" }
    return "file"
}

func attachmentInfo(_ att: NSObject) -> [String: Any] {
    let identifier = (callObj(att, "identifier") as? NSString) as String? ?? ""
    let uti = (callObj(att, "typeUTI") as? NSString) as String? ?? ""
    let media = callObj(att, "media")
    let filename = media.flatMap { (callObj($0, "filename") as? NSString) as String? }
    var name = (callObj(att, "userTitle") as? NSString) as String? ?? ""
    if name.isEmpty { name = (callObj(att, "title") as? NSString) as String? ?? "" }
    if name.isEmpty { name = filename ?? "" }
    // fileSize is a scalar property: read it through KVC, which boxes it (perform would crash,
    // like every scalar). Fall back to the media file's size on disk, never to loading the data.
    var size: Any = NSNull()
    if let n = (att as AnyObject).value(forKey: "fileSize") as? NSNumber, n.intValue > 0 || media != nil { size = n.intValue }
    else if let media = media, let url = callObj(media, "mediaURL") as? NSURL, let path = url.path,
            let attrs = try? FileManager.default.attributesOfItem(atPath: path),
            let n = attrs[.size] as? NSNumber { size = n.intValue }
    let kind = attachmentKind(uti, att)
    var info: [String: Any] = ["id": identifier, "name": name, "type": uti, "kind": kind, "size": size,
                               "filename": filename ?? NSNull()]
    if kind == "table" { info["is_table"] = true }
    return info
}

// Every ICAttachment of the note by identifier, gallery photos included.
func attachmentsById(_ note: NSObject) -> [String: NSObject] {
    var out: [String: NSObject] = [:]
    for sel in ["allAttachmentsIncludingSubAttachments", "visibleTopLevelAttachments"] {
        if let set = callObj(note, sel) as? NSSet {
            for case let att as NSObject in set {
                if let ident = (callObj(att, "identifier") as? NSString) as String? { out[ident] = att }
            }
        }
    }
    return out
}

func opAttachments(id: String) -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        let byId = attachmentsById(note)
        var entries: [[String: Any]] = []
        var seen = Set<String>()
        // Document order first: the NSAttachment attributes of the note's text.
        if let ms = callObj(note, "mergeableString"), let snap = callObj(ms, "attributedString"),
           let s = callObj(snap, "string") as? NSString {
            let ns = s as NSString
            let attrSel = NSSelectorFromString("attribute:atIndex:effectiveRange:")
            typealias AttrFn = @convention(c) (AnyObject, Selector, AnyObject, Int, UnsafeMutablePointer<NSRange>) -> AnyObject?
            if let am = class_getInstanceMethod(type(of: snap), attrSel) {
                let attrFn = unsafeBitCast(method_getImplementation(am), to: AttrFn.self)
                var i = 0
                while i < ns.length {
                    var eff = NSRange(location: NSNotFound, length: 0)
                    if let holder = attrFn(snap as AnyObject, attrSel, "NSAttachment" as NSString, i, &eff) as? NSObject,
                       let ident = (callObj(holder, "attachmentIdentifier") as? NSString) as String?,
                       let att = byId[ident], !seen.contains(ident) {
                        seen.insert(ident)
                        entries.append(attachmentInfo(att))
                        // A gallery's photos are attachments of their own; list them under it.
                        if attachmentKind((callObj(att, "typeUTI") as? NSString) as String? ?? "", att) == "gallery",
                           let subs = callObj(att, "subAttachments") as? NSSet {
                            let mediaName: (NSObject) -> String = { obj in
                                guard let media = callObj(obj, "media") else { return "" }
                                return (callObj(media, "filename") as? NSString) as String? ?? ""
                            }
                            let kids = (subs.allObjects as? [NSObject] ?? []).sorted(by: { mediaName($0) < mediaName($1) })
                            for kid in kids {
                                guard let kidId = (callObj(kid, "identifier") as? NSString) as String?, !seen.contains(kidId) else { continue }
                                seen.insert(kidId)
                                var info = attachmentInfo(kid)
                                info["parent"] = ident
                                entries.append(info)
                            }
                        }
                    }
                    i = eff.location != NSNotFound && eff.length > 0 ? eff.location + eff.length : i + 1
                }
            }
        }
        // Anything the text did not account for (an attachment whose paragraph is not in the
        // string snapshot) still belongs to the note: list it after, in identifier order.
        for ident in byId.keys.sorted() where !seen.contains(ident) {
            entries.append(attachmentInfo(byId[ident]!))
        }
        result = ["attachments": entries, "has_attachments": !entries.isEmpty]
    }
    return result!
}

func findAttachment(_ note: NSObject, _ attachmentId: String) -> NSObject {
    if let att = attachmentsById(note)[attachmentId] { return att }
    fail("attachment \(attachmentId) was not found in the note")
}

func opAttachmentData(id: String, attachmentId: String, maxBytes: Int) -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        let att = findAttachment(note, attachmentId)
        var info = attachmentInfo(att)
        if info["kind"] as? String == "table" { fail("a table has no file of its own; read the note as Markdown to see it") }
        if info["kind"] as? String == "gallery" { fail("a gallery is a group of photos; fetch one of its photos by its own id") }
        var data: Data?
        if let media = callObj(att, "media") {
            if let d = callObj(media, "data") as? NSData { data = d as Data }
            else if let url = callObj(media, "mediaURL") as? NSURL, let path = url.path { data = try? Data(contentsOf: URL(fileURLWithPath: path)) }
        }
        if data == nil, let url = callObj(att, "fileURL") as? NSURL, let path = url.path { data = try? Data(contentsOf: URL(fileURLWithPath: path)) }
        guard let bytes = data else { fail("the attachment has no file data on this Mac (it may not be downloaded, or it is a link)") }
        guard bytes.count <= maxBytes else { fail("the attachment is \(bytes.count) bytes; the limit is \(maxBytes). Nothing was fetched.") }
        info["size"] = bytes.count
        info["content_base64"] = bytes.base64EncodedString()
        result = ["attachment": info]
    }
    return result!
}

func opAttachmentAdd(id: String, uti: String, filename: String, base64: String) -> [String: Any] {
    // The length is refused on the base64 string itself, before decoding: a string longer than the
    // largest allowed file can encode to never becomes bytes in memory at all.
    guard base64.count <= (7_340_032 / 3 + 2) * 4 else { fail("the file is over the limit of 7340032 bytes. Nothing was added.") }
    guard let data = Data(base64Encoded: base64) else { fail("content_base64 is not valid base64; nothing was added") }
    guard data.count <= 7_340_032 else { fail("the file is \(data.count) bytes; the limit is 7340032. Nothing was added.") }
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        // Load the note's document first (the checklist operations read the paragraphs before
        // they write): saveNoteData refuses a note whose document was never loaded.
        _ = readParagraphs(note)
        // Three object arguments: NSObject.perform stops at two, so this goes through the IMP
        // like the scalar calls (an object return is safe to take unretained here: the note
        // owns the new attachment).
        let sel = NSSelectorFromString("addAttachmentWithUTI:data:filename:")
        typealias AddFn = @convention(c) (AnyObject, Selector, AnyObject, AnyObject, AnyObject) -> AnyObject?
        guard let m = class_getInstanceMethod(type(of: note), sel),
              let att = unsafeBitCast(method_getImplementation(m), to: AddFn.self)(note as AnyObject, sel, uti as NSString, data as NSData, filename as NSString) as? NSObject
        else { fail("the attachment could not be added") }
        save(note)
        result = ["attachment": attachmentInfo(att)]
    }
    return result!
}


// MARK: - Pin, tags and smart folders
//
// Pin state is a stored ICNote property (isPinned). Tags are hashtags: an ICHashtag object per
// tag in the account (displayText as typed, standardizedContent uppercased), carried in a note's
// text by an ICInlineAttachment (the hashtag UTI above) whose character sits in the mergeable
// string as an ICTTAttachment. A note's tag list is DERIVED by Notes from those characters
// (hashtagContentIdentifiers returns the standardized forms), so reads use that derivation —
// never a stored field that could disagree with what the Notes app shows — and a write is only
// reported once the derivation shows it. Smart folders are ICFolders with folderType 2 and a
// smartFolderQueryJSON; the ones on this Mac were all written by Notes itself for single tags,
// and their JSON shape is what note_smart_folder_create writes.

let hashtagUTI = "com.apple.notes.inlinetextattachment.hashtag"

func moc() -> NSManagedObjectContext {
    guard let m = theMOC as? NSManagedObjectContext else { fail("the Notes data store is not open") }
    return m
}

func fetchObjects(_ entity: String, predicate: NSPredicate? = nil) -> [NSManagedObject] {
    let req = NSFetchRequest<NSManagedObject>(entityName: entity)
    if let predicate = predicate { req.predicate = predicate }
    return (try? moc().fetch(req)) ?? []
}

func noteTitle(_ note: NSObject) -> String { (callObj(note, "title") as? NSString) as String? ?? "" }

func noteStdTags(_ note: NSObject) -> [String] {
    ((note as AnyObject).value(forKey: "hashtagContentIdentifiers") as? [String]) ?? []
}

func tagDisplayByStd(_ note: NSObject) -> [String: String] {
    var out: [String: String] = [:]
    guard let account = (note as AnyObject).value(forKey: "account") as? NSManagedObject else { return out }
    for tag in fetchObjects("ICHashtag", predicate: NSPredicate(format: "account == %@", account)) {
        if (tag.value(forKey: "markedForDeletion") as? NSNumber)?.boolValue == true { continue }
        if let std = tag.value(forKey: "standardizedContent") as? String,
           let display = tag.value(forKey: "displayText") as? String { out[std] = display }
    }
    return out
}

func metaJSON(_ note: NSObject) -> [String: Any] {
    let display = tagDisplayByStd(note)
    let tags: [[String: Any]] = noteStdTags(note).map { ["display": display[$0] ?? $0, "standardized": $0] }
    let pinned = ((note as AnyObject).value(forKey: "isPinned") as? NSNumber)?.boolValue ?? boolCall(note, "isPinned") ?? false
    return ["is_pinned": pinned, "tags": tags, "has_tags": !tags.isEmpty]
}

func standardizeTag(_ tag: String) -> String { tag.uppercased() }

// Notes derives a note's tag list from its text, and the derivation can lag the save that
// changed the text (it is settled by the time a fresh process reads the store, but not always
// in the process that just wrote). A write is therefore verified over a short wait, refreshing
// the note each time, and only then reported as not made.
func stdTagsEventually(_ note: NSObject, want: String, present: Bool) -> Bool {
    for attempt in 0..<21 {
        if attempt > 0 {
            Thread.sleep(forTimeInterval: 0.5)
            if let obj = note as? NSManagedObject { moc().refresh(obj, mergeChanges: true) }
        }
        if noteStdTags(note).contains(want) == present { return true }
    }
    return false
}

func opMeta(id: String) -> [String: Any] {
    var result: [String: Any]?
    onMOC { result = metaJSON(openNote(id)) }
    return result!
}

func opSetPinned(id: String, pinned: Bool) -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        _ = readParagraphs(note)   // load the document first: saveNoteData refuses an unloaded note
        voidBoolSet(note, "setIsPinned:", pinned)
        save(note)
        moc().refresh(note as! NSManagedObject, mergeChanges: true)
        guard ((note as AnyObject).value(forKey: "isPinned") as? NSNumber)?.boolValue == pinned
        else { fail("the note's pin state did not change; nothing was changed") }
        result = metaJSON(note)
    }
    return result!
}

typealias VoidBoolFn = @convention(c) (AnyObject, Selector, Bool) -> Void
func voidBoolSet(_ obj: NSObject, _ name: String, _ v: Bool) {
    let sel = NSSelectorFromString(name)
    guard obj.responds(to: sel), let m = class_getInstanceMethod(type(of: obj), sel) else { fail("the note cannot be pinned or unpinned") }
    unsafeBitCast(method_getImplementation(m), to: VoidBoolFn.self)(obj as AnyObject, sel, v)
}

func opTagAdd(id: String, tag: String) -> [String: Any] {
    let std = standardizeTag(tag)
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        if noteStdTags(note).contains(std) { result = metaJSON(note); return }
        guard let account = (note as AnyObject).value(forKey: "account") as? NSManagedObject
        else { fail("the note has no account; the tag was not added") }
        // A hashtag Notes has marked for deletion (it does that to one no note uses any more)
        // does not count: a note tagged with it does not derive the tag. Only a live one is reused.
        let live = fetchObjects("ICHashtag", predicate: NSPredicate(format: "account == %@ AND standardizedContent == %@", account, std))
            .filter { ($0.value(forKey: "markedForDeletion") as? NSNumber)?.boolValue != true }
        if live.isEmpty {
            let hashtag = NSEntityDescription.insertNewObject(forEntityName: "ICHashtag", into: moc())
            hashtag.setValue(tag, forKey: "displayText")
            hashtag.setValue(std, forKey: "standardizedContent")
            hashtag.setValue(account, forKey: "account")
            hashtag.setValue(Date(), forKey: "creationDate")
        }
        let uuid = UUID().uuidString
        let inline = NSEntityDescription.insertNewObject(forEntityName: "ICInlineAttachment", into: moc())
        inline.setValue(uuid, forKey: "identifier")
        inline.setValue(hashtagUTI, forKey: "typeUTI")
        inline.setValue(std, forKey: "tokenContentIdentifier")
        inline.setValue("#" + tag, forKey: "altText")
        inline.setValue(account, forKey: "account")
        inline.setValue(note, forKey: "note")
        inline.setValue(Date(), forKey: "creationDate")
        guard let ms = callObj(note, "mergeableString"), let snap = callObj(ms, "attributedString") as? NSAttributedString
        else { fail("the note's text could not be read; the tag was not added") }
        guard let ttClass = privateClass("ICTTAttachment"),
              let raw = (ttClass as AnyObject).perform(NSSelectorFromString("alloc"))?.takeUnretainedValue() as? NSObject,
              let tt = (raw as AnyObject).perform(NSSelectorFromString("init"))?.takeUnretainedValue() as? NSObject
        else { fail("a hashtag attachment could not be created; the tag was not added") }
        voidObjCall(tt, "setAttachmentIdentifier:", uuid as NSString)
        voidObjCall(tt, "setAttachmentUTI:", hashtagUTI as NSString)
        var attrs: [NSAttributedString.Key: Any] = snap.length > 0 ? snap.attributes(at: snap.length - 1, effectiveRange: nil) : [:]
        attrs[NSAttributedString.Key(rawValue: "NSAttachment")] = tt
        let insertion = NSAttributedString(string: "\u{FFFC}", attributes: attrs)
        let insSel = NSSelectorFromString("insertAttributedString:atIndex:")
        typealias InsFn = @convention(c) (AnyObject, Selector, AnyObject, Int) -> Void
        guard let im = class_getInstanceMethod(type(of: ms), insSel)
        else { fail("the note's text cannot be changed; the tag was not added") }
        unsafeBitCast(method_getImplementation(im), to: InsFn.self)(ms as AnyObject, insSel, insertion, snap.length)
        save(note)
        guard stdTagsEventually(note, want: std, present: true)
        else { fail("Notes did not pick up the tag; read the note again before retrying") }
        result = metaJSON(note)
    }
    return result!
}

func opTagRemove(id: String, tag: String) -> [String: Any] {
    let std = standardizeTag(tag)
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        guard noteStdTags(note).contains(std) else { fail("the note does not have the tag '\(tag)'; nothing was changed") }
        guard let ms = callObj(note, "mergeableString"), let snap = callObj(ms, "attributedString") as? NSAttributedString
        else { fail("the note's text could not be read; nothing was changed") }
        // The inline attachments of this note, by the identifier the text's ICTTAttachments carry
        // (Notes may store the full identifier or a prefix of it, so a prefix match counts).
        var inlineById: [String: NSManagedObject] = [:]
        if let set = (note as AnyObject).value(forKey: "inlineAttachments") as? Set<NSManagedObject> {
            for obj in set { if let ident = obj.value(forKey: "identifier") as? String { inlineById[ident] = obj } }
        }
        // The tag's own inline attachments on this note. A body rewrite through the scripting
        // interface drops a hashtag's character from the text (HTML has no hashtag form) but
        // leaves its inline attachment behind, and Notes keeps deriving the tag from that — so
        // removal has to clear both, whichever of them is still there.
        let objects: [NSManagedObject] = inlineById.values.filter { ($0.value(forKey: "tokenContentIdentifier") as? String) == std }
        var ranges: [NSRange] = []
        snap.enumerateAttribute(NSAttributedString.Key(rawValue: "NSAttachment"), in: NSRange(location: 0, length: snap.length), options: []) { value, range, _ in
            guard let holder = value as? NSObject,
                  (callObj(holder, "attachmentUTI") as? NSString) as String? == hashtagUTI,
                  let ident = (callObj(holder, "attachmentIdentifier") as? NSString) as String?,
                  let inline = inlineById[ident] ?? inlineById.first(where: { $0.key.hasPrefix(ident) })?.value,
                  (inline.value(forKey: "tokenContentIdentifier") as? String) == std
            else { return }
            ranges.append(range)
        }
        guard !ranges.isEmpty || !objects.isEmpty else { fail("the tag '\(tag)' was listed for the note but neither its text nor its attachment was found; nothing was changed") }
        let delSel = NSSelectorFromString("deleteCharactersInRange:")
        typealias DelFn = @convention(c) (AnyObject, Selector, NSRange) -> Void
        guard let dm = class_getInstanceMethod(type(of: ms), delSel)
        else { fail("the note's text cannot be changed; nothing was changed") }
        let delFn = unsafeBitCast(method_getImplementation(dm), to: DelFn.self)
        for range in ranges.sorted(by: { $0.location > $1.location }) { delFn(ms as AnyObject, delSel, range) }
        for obj in objects { moc().delete(obj) }
        save(note)
        guard stdTagsEventually(note, want: std, present: false)
        else { fail("Notes still lists the tag after removing it; read the note again before retrying") }
        result = metaJSON(note)
    }
    return result!
}

func opTags() -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        var tags: [[String: Any]] = fetchObjects("ICHashtag").filter { ($0.value(forKey: "markedForDeletion") as? NSNumber)?.boolValue != true }.compactMap { tag in
            guard let display = tag.value(forKey: "displayText") as? String,
                  let std = tag.value(forKey: "standardizedContent") as? String else { return nil }
            return ["display": display, "standardized": std]
        }
        tags.sort { ($0["display"] as? String ?? "").localizedCaseInsensitiveCompare($1["display"] as? String ?? "") == .orderedAscending }
        result = ["tags": tags]
    }
    return result!
}

func opNotesByTag(tag: String, limit: Int) -> [String: Any] {
    let std = standardizeTag(tag)
    var result: [String: Any]?
    onMOC {
        var rows: [(String, String, Date)] = []
        for obj in fetchObjects("ICNote") {
            let note = obj as NSObject
            if ((note as AnyObject).value(forKey: "markedForDeletion") as? NSNumber)?.boolValue == true { continue }
            if let folder = callObj(note, "folder"), boolCall(folder, "isTrashFolder") == true { continue }
            guard noteStdTags(note).contains(std) else { continue }
            if boolCall(note, "isLocked") == true { continue }
            let modified = (note as AnyObject).value(forKey: "modificationDate") as? Date ?? Date.distantPast
            rows.append((((note as AnyObject).value(forKey: "objectID") as? NSManagedObjectID)?.uriRepresentation().absoluteString ?? "",
                         noteTitle(note), modified))
        }
        rows.sort { $0.2 > $1.2 }
        let notes: [[String: Any]] = rows.prefix(limit).map { ["id": $0.0, "title": $0.1] }
        result = ["notes": notes, "count": rows.count]
    }
    return result!
}

func smartFolderTags(_ folder: NSManagedObject) -> [String] {
    guard let json = folder.value(forKey: "smartFolderQueryJSON") as? String,
          let data = json.data(using: .utf8),
          let parsed = try? JSONSerialization.jsonObject(with: data) else { return [] }
    var tags: [String] = []
    func walk(_ value: Any) {
        if let dict = value as? [String: Any] {
            if let tag = dict["tag"] as? String { tags.append(tag) }
            for v in dict.values { walk(v) }
        } else if let list = value as? [Any] { for v in list { walk(v) } }
    }
    walk(parsed)
    return tags
}

func smartFolderJSON(_ folder: NSManagedObject) -> [String: Any] {
    let id = folder.objectID.uriRepresentation().absoluteString
    return ["id": id, "name": (folder.value(forKey: "title") as? String) ?? "",
            "tags": smartFolderTags(folder), "query": (folder.value(forKey: "smartFolderQueryJSON") as? String) ?? ""]
}

func opSmartFolders() -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        let folders = fetchObjects("ICFolder", predicate: NSPredicate(format: "folderType == %d", 2)).map(smartFolderJSON)
        result = ["folders": folders.sorted { ($0["name"] as? String ?? "") < ($1["name"] as? String ?? "") }]
    }
    return result!
}

func opSmartFolderCreate(name: String, tags: [String]) -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        let existing = fetchObjects("ICFolder", predicate: NSPredicate(format: "folderType == %d", 2))
        if existing.contains(where: { (($0.value(forKey: "title") as? String) ?? "").caseInsensitiveCompare(name) == .orderedSame }) {
            fail("a smart folder named '\(name)' already exists; nothing was created")
        }
        guard let account = fetchObjects("ICAccount").first else { fail("no Notes account was found; nothing was created") }
        let query: [String: Any] = ["entity": "note",
                                    "type": ["and": [["deleted": false], ["and": tags.map { ["tag": standardizeTag($0)] }]]]]
        guard let data = try? JSONSerialization.data(withJSONObject: query),
              let json = String(data: data, encoding: .utf8) else { fail("the smart folder's query could not be built; nothing was created") }
        let folder = NSEntityDescription.insertNewObject(forEntityName: "ICFolder", into: moc())
        folder.setValue(name, forKey: "title")
        folder.setValue(NSNumber(value: 2), forKey: "folderType")
        folder.setValue(UUID().uuidString, forKey: "identifier")
        folder.setValue(json, forKey: "smartFolderQueryJSON")
        folder.setValue(account, forKey: "account")
        do { try moc().save() } catch { fail("the smart folder could not be saved: \(error.localizedDescription)") }
        guard boolCall(folder as NSObject, "isSmartFolder") == true else { fail("the folder was saved but Notes does not treat it as a smart folder") }
        result = ["folder": smartFolderJSON(folder)]
    }
    return result!
}

// MARK: - Main

let args = CommandLine.arguments
guard args.count == 3 else { fail("usage: notes-bridge <operation> '<json arguments>'") }
guard let data = args[2].data(using: .utf8),
      let parsed = try? JSONSerialization.jsonObject(with: data),
      let a = parsed as? [String: Any] else { fail("the arguments are not a JSON object") }
func noteId() -> String {
    guard let id = a["id"] as? String, !id.isEmpty else { fail("a note id is required") }
    return id
}
func tagArg() -> String {
    guard let tag = a["tag"] as? String, !tag.isEmpty else { fail("a tag is required") }
    return tag
}

openStore()
switch args[1] {
case "note_paragraphs":
    emit(opParagraphs(id: noteId()))
case "note_checklist_apply":
    guard let items = a["items"] as? [[String: Any]] else { fail("items are required") }
    emit(opApply(id: noteId(), items: items))
case "note_checklist_set":
    guard let items = a["items"] as? [[String: Any]] else { fail("items are required") }
    emit(opSet(id: noteId(), items: items))
case "note_attachments":
    emit(opAttachments(id: noteId()))
case "note_attachment_data":
    guard let attId = a["attachment_id"] as? String, !attId.isEmpty else { fail("an attachment_id is required") }
    emit(opAttachmentData(id: noteId(), attachmentId: attId, maxBytes: (a["max_bytes"] as? NSNumber)?.intValue ?? 7_340_032))
case "note_attachment_add":
    guard let uti = a["uti"] as? String, !uti.isEmpty, let filename = a["filename"] as? String,
          let b64 = a["content_base64"] as? String else { fail("uti, filename and content_base64 are required") }
    emit(opAttachmentAdd(id: noteId(), uti: uti, filename: filename, base64: b64))
case "note_meta":
    emit(opMeta(id: noteId()))
case "note_set_pinned":
    guard let pinned = a["pinned"] as? Bool else { fail("a pinned state is required") }
    emit(opSetPinned(id: noteId(), pinned: pinned))
case "note_tag_add":
    emit(opTagAdd(id: noteId(), tag: tagArg()))
case "note_tag_remove":
    emit(opTagRemove(id: noteId(), tag: tagArg()))
case "note_tags":
    emit(opTags())
case "notes_by_tag":
    emit(opNotesByTag(tag: tagArg(), limit: (a["limit"] as? NSNumber)?.intValue ?? 25))
case "note_smart_folders":
    emit(opSmartFolders())
case "note_smart_folder_create":
    guard let name = a["name"] as? String, !name.isEmpty,
          let tags = (a["tags"] as? String)?.split(separator: ",").map({ $0.trimmingCharacters(in: .whitespaces) }).filter({ !$0.isEmpty }),
          !tags.isEmpty else { fail("a name and at least one tag are required") }
    emit(opSmartFolderCreate(name: name, tags: tags))
default:
    fail("unknown operation '\(args[1])'")
}
