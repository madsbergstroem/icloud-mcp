// The Reminders operations of icloud-mac-helper, through EventKit. Built on the Mac by install.sh (never shipped compiled), with
// Info.plist embedded in __TEXT,__info_plist and an ad-hoc signature carrying the same bundle id: without that usage string macOS 27
// shows no permission prompt at all and the request silently never succeeds.
//
// Contract: `reminders-eventkit <op> '<json args>'`. Exit 0 with one JSON value on stdout; nonzero exit with a plain-text message on
// stderr. Args arrive already type/length-validated by the Python helper's validate_args(); this binary still enforces the op-specific
// business rules (ambiguous list name, not found, impossible due date) the JS scripts enforced. One process per operation: measured
// fixed cost is ~21 ms under the LaunchAgent, which a long-lived process would save but a network round trip hides.
//
// IDENTIFIERS: EKReminder.calendarItemIdentifier is the JXA/AppleScript id without its "x-apple-reminder://" prefix (verified on the Mac
// for all 50 open reminders across 11 lists; list ids are identical in both). Ids are returned bare and accepted in either form, so an
// id an agent kept from the JXA era still resolves.

import EventKit
import Foundation
import CoreLocation
import ObjectiveC
import Darwin
import SQLite3
import ImageIO

// MARK: - Output helpers

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

func printJSON(_ value: Any) {
    guard JSONSerialization.isValidJSONObject(value),
          let data = try? JSONSerialization.data(withJSONObject: value, options: []) else {
        fail("internal error: the result could not be encoded as JSON")   // v1 wrote an empty body here, which surfaced as the useless "the script returned something that is not JSON"
    }
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
}

func jsonOrNull(_ s: String?) -> Any { s ?? NSNull() }   // a bare Swift nil inside [String: Any] is NOT valid JSON input and made v1 emit nothing

guard CommandLine.arguments.count >= 3 else { fail("usage: reminders-eventkit <op> '<json args>'") }
let op = CommandLine.arguments[1]
guard let argsData = CommandLine.arguments[2].data(using: .utf8),
      let args = (try? JSONSerialization.jsonObject(with: argsData)) as? [String: Any] else {
    fail("arguments must be a JSON object")
}

// MARK: - Access
//
// EventKit needs "Full Access to Reminders", which is a DIFFERENT grant from the Automation grant the JXA path uses; the installer and
// self-test both need a new check. The failure this guards against: with no grant, calendars(for:) returns [] and fetches return [] with
// no error at all, so a denied helper looks exactly like an empty Reminders. Every op therefore checks status explicitly, including
// reminder_lists, which v1 did not check at all.

// Switched on rawValue on purpose: .authorized is deprecated on macOS 14+ while .fullAccess / .writeOnly do not exist below it, so
// naming both in one switch either warns or fails to build depending on the SDK. The raw values are stable API.
func authorizationDescription(_ status: EKAuthorizationStatus) -> String {
    switch status.rawValue {
    case 0: return "not yet asked"
    case 1: return "blocked by a device policy (Screen Time or MDM)"
    case 2: return "denied"
    case 3: return "granted"
    case 4: return "write-only, which is not enough to read reminders"
    default: return "unknown (\(status.rawValue))"
    }
}

func hasFullAccess(_ status: EKAuthorizationStatus) -> Bool { status.rawValue == 3 }

let store = EKEventStore()

@discardableResult
func ensureAccess() -> EKAuthorizationStatus {
    var status = EKEventStore.authorizationStatus(for: .reminder)
    if status == .notDetermined {
        let sem = DispatchSemaphore(value: 0)
        var requestError: Error?
        guard #available(macOS 14.0, *) else { fail("this helper needs macOS 14 or newer for EventKit reminder access") }
        store.requestFullAccessToReminders { _, err in requestError = err; sem.signal() }
        _ = sem.wait(timeout: .now() + 30)                   // a prompt nobody clicks must not hang the helper forever
        status = EKEventStore.authorizationStatus(for: .reminder)
        if status == .notDetermined {
            // Two causes look identical from here: a prompt nobody answered, or NO prompt at all because the binary was built without its
            // embedded usage string (macOS 27 then never shows one and never calls back). Say both rather than guess.
            fail("Full Access to Reminders is not granted yet (not yet asked). Either the macOS prompt went unanswered, or none was shown "
                 + "because this binary lacks its embedded Reminders usage string; re-run install.sh"
                 + (requestError.map { " (\($0.localizedDescription))" } ?? "."))
        }
    }
    guard hasFullAccess(status) else {
        fail("Full Access to Reminders is not granted (currently: \(authorizationDescription(status))). Enable \"iCloud Mac Helper "
             + "(Reminders)\" in System Settings > Privacy & Security > Reminders, then try again.")
    }
    return status
}

// MARK: - Due dates
//
// THE OFFSET DECISION, written down because this is the bit that goes wrong quietly.
//
// EventKit stores a reminder's due date as DateComponents, not as an instant. The JXA path stores an absolute Date, which Reminders then
// DISPLAYS in whatever zone the Mac is in. So the only way to keep behaviour identical across the cutover is a two-step:
//   1. resolve the input to one absolute instant, honouring an explicit offset (or Z) when the string carries one, and treating a bare
//      local date-time as local, exactly as `new Date("...")` does in the JS scripts;
//   2. express that instant as wall-clock components in the Mac's CURRENT zone, and pin comps.timeZone to that zone.
//
// Why local components and not the source offset's components: Reminders shows a due date at the pinned wall time, so pinning
// 2026-03-01T09:00+05:00 as 09:00 in a +05:00 zone would display 05:00 in Amsterdam, while the JXA path displays 05:00 too but stores the
// same instant. Converting to local components keeps BOTH the displayed time and the instant identical to today's behaviour.
// Why pinned rather than floating (comps.timeZone = nil): a floating due date follows the device across zones, which JXA's absolute Date
// does not. Pinning matches current behaviour. A bare date is pinned too, for the same reason, even though floating would arguably be
// nicer for "sometime on the 3rd" - that would be a behaviour change and belongs in its own decision, not in a port.
//
// Rules preserved from parseDue() in reminder_create.js / reminder_update.js: a bare date means 09:00 local; an impossible calendar date
// (2026-02-30) is refused rather than rolled over; hour > 23 or minute > 59 is refused. Seconds and fractional seconds are accepted and
// ignored down to the second, which validate_args()'s _ISO regex already permits and v1's prefix-match silently dropped along with the
// whole offset.

let localZone = TimeZone.current
let localCalendar: Calendar = {
    var c = Calendar(identifier: .gregorian)
    c.timeZone = TimeZone.current
    return c
}()

let dueBare = try! NSRegularExpression(pattern: "^(\\d{4})-(\\d{2})-(\\d{2})$")
let dueFull = try! NSRegularExpression(
    pattern: "^(\\d{4})-(\\d{2})-(\\d{2})[T ](\\d{2}):(\\d{2})(?::(\\d{2})(?:\\.\\d+)?)?(Z|[+-]\\d{2}:?\\d{2})?$")

func intAt(_ s: NSString, _ m: NSTextCheckingResult, _ i: Int) -> Int? {
    let r = m.range(at: i)
    return r.location == NSNotFound ? nil : Int(s.substring(with: r))
}

func realCalendarDate(_ y: Int, _ mo: Int, _ d: Int) -> Bool {
    var probe = DateComponents(); probe.year = y; probe.month = mo; probe.day = d; probe.hour = 12
    guard let date = localCalendar.date(from: probe) else { return false }
    let back = localCalendar.dateComponents([.year, .month, .day], from: date)
    return back.year == y && back.month == mo && back.day == d     // refuse a roll-over the way the JS probe does
}

func zoneFor(offset: String) -> TimeZone? {
    if offset == "Z" { return TimeZone(secondsFromGMT: 0) }
    let sign = offset.hasPrefix("-") ? -1 : 1
    let digits = offset.dropFirst().replacingOccurrences(of: ":", with: "")
    guard digits.count == 4, let hh = Int(digits.prefix(2)), let mm = Int(digits.suffix(2)), hh <= 23, mm <= 59 else { return nil }
    return TimeZone(secondsFromGMT: sign * (hh * 3600 + mm * 60))
}

/// Resolves an input string to the absolute instant it names.
func dueInstant(_ s: String) -> Date {
    let ns = s as NSString
    let range = NSRange(location: 0, length: ns.length)

    if let m = dueBare.firstMatch(in: s, range: range) {
        guard let y = intAt(ns, m, 1), let mo = intAt(ns, m, 2), let d = intAt(ns, m, 3), realCalendarDate(y, mo, d) else { fail("invalid due date") }
        var c = DateComponents(); c.year = y; c.month = mo; c.day = d; c.hour = 9; c.minute = 0; c.second = 0
        c.timeZone = localZone
        guard let date = localCalendar.date(from: c) else { fail("invalid due date") }
        return date
    }

    guard let m = dueFull.firstMatch(in: s, range: range),
          let y = intAt(ns, m, 1), let mo = intAt(ns, m, 2), let d = intAt(ns, m, 3),
          let h = intAt(ns, m, 4), let mi = intAt(ns, m, 5) else { fail("invalid due date") }
    let sec = intAt(ns, m, 6) ?? 0
    guard h <= 23, mi <= 59, sec <= 59, realCalendarDate(y, mo, d) else { fail("invalid due date") }

    var c = DateComponents(); c.year = y; c.month = mo; c.day = d; c.hour = h; c.minute = mi; c.second = sec

    let offsetRange = m.range(at: 7)
    if offsetRange.location != NSNotFound {
        guard let zone = zoneFor(offset: ns.substring(with: offsetRange)) else { fail("invalid due date") }
        var srcCalendar = Calendar(identifier: .gregorian)
        srcCalendar.timeZone = zone
        c.timeZone = zone
        guard let date = srcCalendar.date(from: c) else { fail("invalid due date") }
        return date                                          // an explicit offset names one instant, wherever this Mac happens to be
    }

    c.timeZone = localZone
    guard let date = localCalendar.date(from: c) else { fail("invalid due date") }
    return date                                              // no offset means local time, matching `new Date("2026-03-01T09:00")`
}

/// The components actually stored on the reminder: local wall clock, pinned to this Mac's zone.
func dueComponents(_ s: String) -> DateComponents {
    var comps = localCalendar.dateComponents([.year, .month, .day, .hour, .minute, .second], from: dueInstant(s))
    comps.timeZone = localZone
    return comps
}

/// The inverse, for output. Honours a pinned zone if the reminder carries one (it may have been written on another device).
func dueISO(_ comps: DateComponents?) -> String? {
    guard let comps = comps else { return nil }
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = comps.timeZone ?? localZone
    guard let date = cal.date(from: comps) else { return nil }
    let f = ISO8601DateFormatter()
    f.timeZone = TimeZone(secondsFromGMT: 0)                 // always UTC "Z", matching Date.toISOString() in the JS scripts. The Python
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]   // cache sorts these strings lexicographically, so one fixed shape matters.
    return f.string(from: date)
}

// MARK: - URL, location and tags
//
// What the Reminders app shows that EventKit also exposes, and what it does not: a location reminder is an alarm with
// a structured location and a proximity (arrive/leave); tags are #hashtags in the notes, which the app indexes (there
// is no tags field anywhere). EKCalendarItem.url is a real field but the Mac app never shows it (confirmed Apple
// limitation, 2026-12-08: BRO3886/rem issue #26, go-eventkit): the app's URL field is a REMURLAttachment on the
// underlying REMReminder in the private ReminderKit framework, written by the bridge below. EKCalendarItem.url is still
// set as well: iOS does show it, and it is the fallback when the bridge cannot run. Flags, assigning a
// reminder to a person and image attachments have no EventKit API at all: EKReminder has no flagged,
// assignee or attachment property, and EKCalendarItem.attendees is read-only. Those are not implemented here.
// Sections and subtasks have no EventKit API either, but ReminderKit does expose them: see the bridge below.

/// A URL for the reminder (EKCalendarItem.url, plus the REMURLAttachment the Mac app shows — see the bridge below).
/// Only http(s), with a host, at most 2000 characters; anything else is refused rather than stored half-understood.
func parseURL(_ s: String) -> URL {
    guard s.count <= 2000, let url = URL(string: s), let scheme = url.scheme?.lowercased(),
          (scheme == "http" || scheme == "https"), let host = url.host, !host.isEmpty else {
        fail("url must be an http(s) address")
    }
    return url
}

// MARK: - ReminderKit URL bridge (private API)
//
// Port of go-eventkit's ReminderKit bridge (reminders/bridge_darwin.m): load the private framework at runtime, pull
// the REMReminder out of the EKReminder via backingObject._remObject, and write the attachment through a REMSaveRequest.
// Every step is guarded by respondsToSelector/isKindOfClass checks, so it silently no-ops (false/nil) if Apple changes
// the private API in a future macOS release; callers always fall back to EKCalendarItem.url. The write must happen
// AFTER the EventKit save, on a freshly re-fetched reminder, so the REMReminder exists.

/// True when the private ReminderKit framework loads on this macOS. Checked once per process (one process per op).
let reminderKitLoaded: Bool = {
    let h1 = dlopen("/System/Library/PrivateFrameworks/ReminderKit.framework/ReminderKit", RTLD_NOW | RTLD_LAZY)
    let h2 = dlopen("/System/Library/PrivateFrameworks/ReminderKitInternal.framework/ReminderKitInternal", RTLD_NOW | RTLD_LAZY)
    return h1 != nil && h2 != nil
}()

/// Walk a class and its superclasses for an ivar by name (the private layout puts _remObject on a superclass).
func findIvar(_ cls: AnyClass, _ name: String) -> Ivar? {
    var c: AnyClass? = cls
    while let k = c {
        if let v = class_getInstanceVariable(k, name) { return v }
        c = class_getSuperclass(k)
    }
    return nil
}

/// The REMReminder behind an EKReminder, via backingObject._remObject. nil when the private layout changed.
func remReminder(from r: EKReminder) -> NSObject? {
    let sel = NSSelectorFromString("backingObject")
    guard r.responds(to: sel),
          let bo = r.perform(sel)?.takeUnretainedValue() as? NSObject,
          let ivar = findIvar(type(of: bo), "_remObject"),
          let remObj = object_getIvar(bo, ivar) as? NSObject,
          let remClass = objc_getClass("REMReminder") as? AnyClass,
          remObj.isKind(of: remClass) else { return nil }
    return remObj
}

/// The REMStore behind a REMReminder: ivar _store first, then the -store method.
func remStore(from remReminder: NSObject) -> NSObject? {
    guard let storeClass = objc_getClass("REMStore") as? AnyClass else { return nil }
    if let ivar = findIvar(type(of: remReminder), "_store"),
       let s = object_getIvar(remReminder, ivar) as? NSObject, s.isKind(of: storeClass) { return s }
    let sel = NSSelectorFromString("store")
    if remReminder.responds(to: sel),
       let s = remReminder.perform(sel)?.takeUnretainedValue() as? NSObject, s.isKind(of: storeClass) { return s }
    return nil
}

/// The URL the Reminders app shows, read from the REMURLAttachment. nil when there is none or the bridge is unavailable.
func readURLAttachment(from r: EKReminder) -> String? {
    guard reminderKitLoaded, let rem = remReminder(from: r) else { return nil }
    let ctxSel = NSSelectorFromString("attachmentContext")
    guard rem.responds(to: ctxSel),
          let ctx = rem.perform(ctxSel)?.takeUnretainedValue() as? NSObject else { return nil }
    let attsSel = NSSelectorFromString("urlAttachments")
    guard ctx.responds(to: attsSel),
          let atts = ctx.perform(attsSel)?.takeUnretainedValue() as? NSArray,
          atts.count > 0,
          let first = atts.firstObject as? NSObject else { return nil }
    let urlSel = NSSelectorFromString("url")
    guard first.responds(to: urlSel),
          let u = first.perform(urlSel)?.takeUnretainedValue() else { return nil }
    if let nsurl = u as? NSURL { return nsurl.absoluteString }
    if let s = u as? String { return s }
    return nil
}

/// Write (or clear, when url is nil/empty) the URL attachment the Reminders app shows. Best-effort: false when the
/// private API is unavailable or any step fails; the caller keeps EKCalendarItem.url as the fallback.
func writeURLAttachment(_ ekReminder: EKReminder, _ url: String?) -> Bool {
    guard reminderKitLoaded,
          let rem = remReminder(from: ekReminder),
          let store = remStore(from: rem),
          let saveReqClass = objc_getClass("REMSaveRequest") as? AnyClass,
          let uninit = class_createInstance(saveReqClass, 0) as? NSObject else { return false }
    let initSel = NSSelectorFromString("initWithStore:")
    guard uninit.responds(to: initSel),
          let saveReq = uninit.perform(initSel, with: store)?.takeUnretainedValue() as? NSObject else { return false }
    let updateSel = NSSelectorFromString("updateReminder:")
    guard saveReq.responds(to: updateSel),
          let changeItem = saveReq.perform(updateSel, with: rem)?.takeUnretainedValue() as? NSObject else { return false }
    let ctxSel = NSSelectorFromString("attachmentContext")
    guard changeItem.responds(to: ctxSel),
          let attachCtx = changeItem.perform(ctxSel)?.takeUnretainedValue() as? NSObject else { return false }
    if let url = url, !url.isEmpty {
        let setSel = NSSelectorFromString("setURLAttachmentWithURL:")
        guard attachCtx.responds(to: setSel), let u = NSURL(string: url) else { return false }
        _ = attachCtx.perform(setSel, with: u)
    } else {
        let removeSel = NSSelectorFromString("removeURLAttachments")
        guard attachCtx.responds(to: removeSel) else { return false }
        _ = attachCtx.perform(removeSel)
    }
    let saveSel = NSSelectorFromString("saveSynchronouslyWithError:")
    guard saveReq.responds(to: saveSel),
          let method = class_getInstanceMethod(type(of: saveReq), saveSel) else { return false }
    // saveSynchronouslyWithError: returns BOOL with an NSError** out-param, which perform(_:) cannot express:
    // call its implementation directly.
    typealias SaveSyncFn = @convention(c) (AnyObject, Selector, UnsafeMutablePointer<NSError?>) -> Bool
    let fn = unsafeBitCast(method_getImplementation(method), to: SaveSyncFn.self)
    var err: NSError?
    return fn(saveReq, saveSel, &err)
}

func parseLatitude(_ s: String) -> Double {
    guard let v = Double(s), v >= -90, v <= 90 else { fail("location_latitude must be a number from -90 to 90") }
    return v
}

func parseLongitude(_ s: String) -> Double {
    guard let v = Double(s), v >= -180, v <= 180 else { fail("location_longitude must be a number from -180 to 180") }
    return v
}

/// A location alarm: fires on arriving at (or leaving) a place. nil when no location argument was given at all; fails
/// when only some of them were given, so a half-described place is never stored. Radius 0 means the system default.
func makeLocationAlarm(lat: String?, lon: String?, title: String?, radius: Int?, proximity: String?) -> EKAlarm? {
    guard lat != nil || lon != nil || title != nil || radius != nil || proximity != nil else { return nil }
    guard let latS = lat, let lonS = lon else { fail("location needs both location_latitude and location_longitude") }
    if let radius = radius, radius < 0 || radius > 100000 { fail("location_radius_meters must be 0 to 100000") }
    let prox: EKAlarmProximity
    switch (proximity ?? "arrive").lowercased() {
    case "arrive": prox = .enter
    case "leave": prox = .leave
    default: fail("location_proximity must be 'arrive' or 'leave'")
    }
    let place = EKStructuredLocation(title: title ?? "")
    place.geoLocation = CLLocation(latitude: parseLatitude(latS), longitude: parseLongitude(lonS))
    place.radius = min(Double(radius ?? 0), 100000)
    let alarm = EKAlarm()
    alarm.structuredLocation = place
    alarm.proximity = prox
    return alarm
}

func existingLocationAlarm(_ r: EKReminder) -> EKAlarm? {
    (r.alarms ?? []).first { $0.structuredLocation != nil }
}

/// What a location alarm reads back as, for the alerts list.
func locationJSON(_ alarm: EKAlarm) -> [String: Any]? {
    guard let place = alarm.structuredLocation, let geo = place.geoLocation else { return nil }
    return ["title": place.title ?? "", "latitude": geo.coordinate.latitude, "longitude": geo.coordinate.longitude,
            "radius": place.radius, "proximity": alarm.proximity == .leave ? "leave" : "arrive"]
}

/// A `tags` argument ("finance,vgz") appends any missing #tag to the notes, so the app indexes it. It never removes
/// tags: edit the notes to do that. Tags are single words without spaces, # or commas.
func applyTags(_ notes: String?, _ tagsArg: String) -> String {
    let tags = tagsArg.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }
    for t in tags {
        guard !t.isEmpty, t.rangeOfCharacter(from: .whitespaces) == nil, !t.contains("#"), !t.contains(",") else {
            fail("tags must be comma-separated words without spaces, # or commas")
        }
    }
    var out = notes ?? ""
    let have = Set(out.split { $0 == " " || $0 == "\t" || $0 == "\n" }.map { $0.lowercased() })
    for t in tags where !have.contains("#" + t.lowercased()) {
        out += (out.isEmpty ? "" : " ") + "#" + t
    }
    return out
}

// MARK: - ReminderKit sections and subtasks bridge (private API)
//
// Sections within a list and subtasks under a reminder are Reminders.app features EventKit never exposes:
// EKReminder has no parent/child relation and EKCalendar knows nothing of sections. Both do exist in the private
// ReminderKit framework (the same one the URL bridge above uses), through REMSaveRequest, exactly as the app
// itself writes them, so changes sync like the app's own:
//   - a section is created with addListSectionWithDisplayName:toListSectionContextChangeItem: on a save request
//     for the list, with the section ordering (unsavedSectionIDsOrdering) updated in the same save, as the app does;
//   - a reminder's section is one REMMembership (member = the reminder's UUID, group = the section's UUID; no
//     group takes it out of every section) inside a REMMemberships, set as the section context's
//     unsavedMembershipsOfRemindersInSections for one save;
//   - a subtask is created with addReminderWithTitle:toReminderSubtaskContextChangeItem: on a save request for the
//     parent reminder, and read back through the parent's subtaskContext (fetchRemindersWithError:). A subtask is
//     an ordinary EKReminder once saved, so completing, editing or deleting it uses the normal operations.
// Every private call is guarded by respondsToSelector/isKindOfClass checks, like the URL bridge. Where no fallback
// exists (creating a section, a subtask, a membership) the operation fails with a clear message instead of
// half-applying; the one read with no ReminderKit route at all (saved section memberships: the change item's
// memberships are a write-only delta and no fetch returns them) degrades to "no section known", never to an error.
//
// Reading saved memberships: they live on the list's own record in Reminders' store as a small JSON document
// ({"memberships":[{"memberID":…,"groupID":…}]}), written there by ReminderKit itself when a membership is saved
// above. readSectionMemberships() opens that store read-only and parses the JSON. If the store cannot be opened
// (this binary has no Full Disk Access, the store moved, the schema changed), it returns nil and callers simply
// report no sections for the reminders, the way an older helper would.

/// Call a private method of the form (id, NSError**) -> id. nil (with the error in `error`) when unavailable or failed.
func remCallWithError(_ obj: NSObject, _ selectorName: String, _ arg: AnyObject?, _ error: inout NSError?) -> AnyObject? {
    let sel = NSSelectorFromString(selectorName)
    guard obj.responds(to: sel), let method = class_getInstanceMethod(type(of: obj), sel) else { return nil }
    typealias Fn = @convention(c) (AnyObject, Selector, AnyObject?, UnsafeMutablePointer<NSError?>) -> AnyObject?
    let fn = unsafeBitCast(method_getImplementation(method), to: Fn.self)
    return fn(obj, sel, arg, &error)
}

/// Call a private method of the form (NSError**) -> id.
func remCallWithError0(_ obj: NSObject, _ selectorName: String, _ error: inout NSError?) -> AnyObject? {
    let sel = NSSelectorFromString(selectorName)
    guard obj.responds(to: sel), let method = class_getInstanceMethod(type(of: obj), sel) else { return nil }
    typealias Fn = @convention(c) (AnyObject, Selector, UnsafeMutablePointer<NSError?>) -> AnyObject?
    let fn = unsafeBitCast(method_getImplementation(method), to: Fn.self)
    return fn(obj, sel, &error)
}

/// A standalone REMStore (the URL bridge takes the store from a reminder; section reads for an empty list have no
/// reminder to take one from). nil when ReminderKit is unavailable.
func makeREMStore() -> NSObject? {
    guard reminderKitLoaded, let cls = objc_getClass("REMStore") as? AnyClass,
          let uninit = (cls as AnyObject).perform(NSSelectorFromString("alloc"))?.takeUnretainedValue() as? NSObject else { return nil }
    return uninit.perform(NSSelectorFromString("init"))?.takeUnretainedValue() as? NSObject
}

/// A REMSaveRequest on a store, as in the URL bridge.
func makeREMSaveRequest(_ remStoreObj: NSObject) -> NSObject? {
    guard let cls = objc_getClass("REMSaveRequest") as? AnyClass,
          let uninit = class_createInstance(cls, 0) as? NSObject else { return nil }
    return uninit.perform(NSSelectorFromString("initWithStore:"), with: remStoreObj)?.takeUnretainedValue() as? NSObject
}

/// saveSynchronouslyWithError: on a REMSaveRequest. False with the error in `error` when unavailable or failed.
func remSave(_ saveReq: NSObject, _ error: inout NSError?) -> Bool {
    let sel = NSSelectorFromString("saveSynchronouslyWithError:")
    guard saveReq.responds(to: sel), let method = class_getInstanceMethod(type(of: saveReq), sel) else { return false }
    typealias Fn = @convention(c) (AnyObject, Selector, UnsafeMutablePointer<NSError?>) -> Bool
    let fn = unsafeBitCast(method_getImplementation(method), to: Fn.self)
    return fn(saveReq, sel, &error)
}

/// The UUID string of a ReminderKit object's objectID (for a reminder or a list this is the EventKit id, bare).
func remUUIDString(_ obj: NSObject) -> String? {
    guard let oid = obj.perform(NSSelectorFromString("objectID"))?.takeUnretainedValue() as? NSObject,
          let uuid = oid.perform(NSSelectorFromString("uuid"))?.takeUnretainedValue() as? NSUUID else { return nil }
    return uuid.uuidString
}

/// A REMObjectID for an entity ("REMCDList", "REMCDReminder", "REMCDListSection") and a UUID string.
func remObjectID(entity: String, uuid: String) -> NSObject? {
    guard let cls = objc_getClass("REMObjectID") as? AnyClass,
          let url = NSURL(string: "x-apple-reminderkit://\(entity)/\(uuid)") else { return nil }
    return (cls as AnyObject).perform(NSSelectorFromString("objectIDWithURL:"), with: url)?.takeUnretainedValue() as? NSObject
}

/// The REMList for an EventKit list id, through a standalone store.
func fetchREMList(_ remStoreObj: NSObject, listUUID: String) -> NSObject? {
    guard let oid = remObjectID(entity: "REMCDList", uuid: listUUID) else { return nil }
    var err: NSError?
    return remCallWithError(remStoreObj, "fetchListWithObjectID:error:", oid as AnyObject, &err) as? NSObject
}

/// The sections of a list: [{id, name}] in the order ReminderKit returns them (creation order). nil when the
/// bridge is unavailable; an empty array when the list simply has no sections.
func fetchREMSections(_ remStoreObj: NSObject, listUUID: String) -> [[String: Any]]? {
    guard let oid = remObjectID(entity: "REMCDList", uuid: listUUID) else { return nil }
    var err: NSError?
    guard let sections = remCallWithError(remStoreObj, "fetchListSectionsWithListObjectID:error:", oid as AnyObject, &err) as? NSArray else { return nil }
    var out: [[String: Any]] = []
    for case let s as NSObject in sections {
        guard let id = remUUIDString(s), let name = s.perform(NSSelectorFromString("displayName"))?.takeUnretainedValue() as? String else { continue }
        out.append(["id": id, "name": name])
    }
    return out
}

/// The saved section memberships of one list, from Reminders' own store (see the note above): reminder id ->
/// section id. nil when the store cannot be read; reminders absent from the map are in no section, and a
/// membership with no group is the app's own "moved out of every section" record, also no section.
func readSectionMemberships(listUUID: String) -> [String: String]? {
    let dir = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Group Containers/group.com.apple.reminders/Container_v1/Stores")
    guard let files = try? FileManager.default.contentsOfDirectory(atPath: dir.path) else { return nil }
    let hexID = listUUID.replacingOccurrences(of: "-", with: "").uppercased()
    let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
    for name in files where name.hasPrefix("Data-") && name.hasSuffix(".sqlite") {
        var db: OpaquePointer?
        guard sqlite3_open_v2(dir.appendingPathComponent(name).path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK, let db = db else { continue }
        var stmt: OpaquePointer?
        let sql = "SELECT ZMEMBERSHIPSOFREMINDERSINSECTIONSASDATA FROM ZREMCDBASELIST WHERE hex(ZIDENTIFIER) = ?"
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK, let stmt = stmt else { sqlite3_close(db); continue }
        sqlite3_bind_text(stmt, 1, hexID, -1, transient)
        var found: [String: String]? = nil
        if sqlite3_step(stmt) == SQLITE_ROW {
            if let blob = sqlite3_column_blob(stmt, 0) {
                let data = Data(bytes: blob, count: Int(sqlite3_column_bytes(stmt, 0)))
                if let doc = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
                   let entries = doc["memberships"] as? [[String: Any]] {
                    var map: [String: String] = [:]
                    for e in entries {
                        guard let member = e["memberID"] as? String, (e["isObsolete"] as? Bool) != true else { continue }
                        if let group = e["groupID"] as? String { map[member] = group }
                    }
                    found = map
                }
            } else {
                found = [:]                      // the list exists in this store and has no memberships at all
            }
        }
        sqlite3_finalize(stmt)
        sqlite3_close(db)
        if let found = found { return found }
    }
    return nil
}

/// The sections of a list plus each section's reminder ids, for the section operations. Fails when the private
/// bridge cannot run: there is no EventKit fallback for sections at all.
func sectionsForList(_ list: EKCalendar) -> (sections: [[String: Any]], membershipsAvailable: Bool) {
    guard let remStoreObj = makeREMStore(), let sections = fetchREMSections(remStoreObj, listUUID: list.calendarIdentifier) else {
        fail("sections are not available: the private ReminderKit bridge could not run on this Mac (the list itself is fine; sections are a Reminders.app feature EventKit does not expose)")
    }
    let memberships = readSectionMemberships(listUUID: list.calendarIdentifier)
    var out = sections
    for i in out.indices {
        let sid = out[i]["id"] as? String
        out[i]["reminder_ids"] = memberships.map { m in m.filter { $0.value == sid }.map { $0.key }.sorted() } ?? []
    }
    return (out, memberships != nil)
}

/// Section names and memberships for one list, for annotating a reminder list view. nil when the bridge or the
/// store read is unavailable: the list view then simply shows no sections, and never fails over them.
func softSectionInfo(listUUID: String) -> (names: [String: String], memberships: [String: String])? {
    guard let remStoreObj = makeREMStore(), let sections = fetchREMSections(remStoreObj, listUUID: listUUID),
          let memberships = readSectionMemberships(listUUID: listUUID) else { return nil }
    var names: [String: String] = [:]
    for s in sections { if let id = s["id"] as? String, let n = s["name"] as? String { names[id] = n } }
    return (names, memberships)
}

/// Resolve a section of a list by id or by exact name (names can repeat: an ambiguous name fails, like list names).
func findSection(_ sections: [[String: Any]], id: String?, name: String?) -> [String: Any] {
    if let id = id {
        guard let s = sections.first(where: { ($0["id"] as? String) == bareId(id) }) else { fail("section not found (-1728)") }
        return s
    }
    if let name = name {
        let hits = sections.filter { ($0["name"] as? String) == name }
        if hits.isEmpty { fail("section not found (-1728): \(name)") }
        if hits.count > 1 { fail("several sections are named '\(name)'; pass section_id (from reminders_list_sections) to choose one") }
        return hits[0]
    }
    fail("section_id or section is required")
}

/// Put one reminder into a section (or, with sectionUUID nil, out of every section) through a REMSaveRequest.
/// False when the bridge cannot run or the save fails; the caller decides how to report it.
func writeSectionMembership(remStoreObj: NSObject, remList: NSObject, reminderUUID: String, sectionUUID: String?) -> Bool {
    guard let saveReq = makeREMSaveRequest(remStoreObj),
          let listChange = saveReq.perform(NSSelectorFromString("updateList:"), with: remList)?.takeUnretainedValue() as? NSObject,
          let context = listChange.perform(NSSelectorFromString("sectionsContextChangeItem"))?.takeUnretainedValue() as? NSObject,
          let membershipCls = objc_getClass("REMMembership") as? AnyClass,
          let membershipsCls = objc_getClass("REMMemberships") as? AnyClass,
          let memberUUID = NSUUID(uuidString: reminderUUID) else { return false }
    let groupUUID = sectionUUID.flatMap { NSUUID(uuidString: $0) }
    if sectionUUID != nil && groupUUID == nil { return false }
    let allocSel = NSSelectorFromString("alloc")
    guard let uninit = (membershipCls as AnyObject).perform(allocSel)?.takeUnretainedValue() as? NSObject else { return false }
    let initSel = NSSelectorFromString("initWithMemberIdentifier:groupIdentifier:isObsolete:modifiedOn:")
    guard let method = class_getInstanceMethod(membershipCls, initSel) else { return false }
    typealias InitFn = @convention(c) (AnyObject, Selector, NSUUID?, NSUUID?, Bool, NSDate) -> AnyObject?
    let initFn = unsafeBitCast(method_getImplementation(method), to: InitFn.self)
    guard let membership = initFn(uninit, initSel, memberUUID, groupUUID, false, NSDate()) else { return false }
    guard let msUninit = (membershipsCls as AnyObject).perform(allocSel)?.takeUnretainedValue() as? NSObject,
          let memberships = msUninit.perform(NSSelectorFromString("initWithMemberships:"), with: [membership])?.takeUnretainedValue() as? NSObject else { return false }
    let setSel = NSSelectorFromString("setUnsavedMembershipsOfRemindersInSections:")
    guard context.responds(to: setSel) else { return false }
    _ = context.perform(setSel, with: memberships)
    var err: NSError?
    return remSave(saveReq, &err)
}

// MARK: - Extras: flagged, urgent, pinned and groceries lists, smart lists, templates, image and file attachments
//
// Everything in this section is a Reminders.app feature EventKit does not expose (the same negative control as
// sections: steipete's remindctl documents that public EventKit cannot do any of it). Writes go through the
// private ReminderKit bridge above, in the guarded style of the URL and section code: every private selector is
// checked with responds(to:) / a null class check first, and an unavailable bridge fails the call with a clear
// message instead of half-applying it. Reads of state ReminderKit has no fetch for (a reminder's flagged and
// urgent state, a list's pinned/groceries state, the smart lists and templates themselves, a reminder's saved
// attachments) come from Reminders' own store database, opened read-only exactly like the section memberships
// above; a store that cannot be opened degrades those reads to "not available", never to invented values.
// The routes were cross-checked against RemCTL (viticci, MIT), which reaches the same ReminderKit change-item
// contexts (flaggedContext, urgentAlarmContext, groceryContextChangeItem, attachmentContext) and reads the same
// store columns (ZFLAGGED, ZISURGENTSTATEENABLEDFORCURRENTUSER, ZISPINNEDBYCURRENTUSER,
// ZSHOULDCATEGORIZEGROCERYITEMS, ZSMARTLISTTYPE, ZREMCDTEMPLATE, and for a reminder's attachments
// ZREMCDOBJECT — the root table of every ReminderKit object, where the live attachment rows sit.
// ZREMCDSAVEDATTACHMENT is a different table: the copies templates hold. A read pointed there can
// never see a live attachment, which is exactly what the first version of the attachment read did).

/// Call a private void method of the form (BOOL) -> Void.
func remSetBool(_ obj: NSObject, _ selectorName: String, _ value: Bool) -> Bool {
    let sel = NSSelectorFromString(selectorName)
    guard obj.responds(to: sel), let method = class_getInstanceMethod(type(of: obj), sel) else { return false }
    typealias Fn = @convention(c) (AnyObject, Selector, Bool) -> Void
    unsafeBitCast(method_getImplementation(method), to: Fn.self)(obj, sel, value)
    return true
}

/// Call a private void method of the form (NSInteger) -> Void.
func remSetInt(_ obj: NSObject, _ selectorName: String, _ value: Int) -> Bool {
    let sel = NSSelectorFromString(selectorName)
    guard obj.responds(to: sel), let method = class_getInstanceMethod(type(of: obj), sel) else { return false }
    typealias Fn = @convention(c) (AnyObject, Selector, Int) -> Void
    unsafeBitCast(method_getImplementation(method), to: Fn.self)(obj, sel, value)
    return true
}

/// Call a private method of the form () -> BOOL. nil when the method is unavailable.
func remGetBool(_ obj: NSObject, _ selectorName: String) -> Bool? {
    let sel = NSSelectorFromString(selectorName)
    guard obj.responds(to: sel), let method = class_getInstanceMethod(type(of: obj), sel) else { return nil }
    typealias Fn = @convention(c) (AnyObject, Selector) -> Bool
    return unsafeBitCast(method_getImplementation(method), to: Fn.self)(obj, sel)
}

/// Call a private method of the form (id, id) -> id.
func remCall2(_ obj: NSObject, _ selectorName: String, _ a: AnyObject?, _ b: AnyObject?) -> AnyObject? {
    let sel = NSSelectorFromString(selectorName)
    guard obj.responds(to: sel), let method = class_getInstanceMethod(type(of: obj), sel) else { return nil }
    typealias Fn = @convention(c) (AnyObject, Selector, AnyObject?, AnyObject?) -> AnyObject?
    return unsafeBitCast(method_getImplementation(method), to: Fn.self)(obj, sel, a, b)
}

/// Call a private method of the form (id, id, id) -> id.
func remCall3(_ obj: NSObject, _ selectorName: String, _ a: AnyObject?, _ b: AnyObject?, _ c: AnyObject?) -> AnyObject? {
    let sel = NSSelectorFromString(selectorName)
    guard obj.responds(to: sel), let method = class_getInstanceMethod(type(of: obj), sel) else { return nil }
    typealias Fn = @convention(c) (AnyObject, Selector, AnyObject?, AnyObject?, AnyObject?) -> AnyObject?
    return unsafeBitCast(method_getImplementation(method), to: Fn.self)(obj, sel, a, b, c)
}

// MARK: Store reads

func storeDBURLs() -> [URL] {
    let dir = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Group Containers/group.com.apple.reminders/Container_v1/Stores")
    guard let files = try? FileManager.default.contentsOfDirectory(atPath: dir.path) else { return [] }
    return files.filter { $0.hasPrefix("Data-") && $0.hasSuffix(".sqlite") }.sorted().map { dir.appendingPathComponent($0) }
}

/// Run a query against each Reminders store in turn, merging the rows of every store that can run it
/// (reminders live in one store per account, and a state map built from only the first store would miss
/// most of them). nil when no store could run the query at all (an older or moved store), never a guess.
func storeQueryAll(_ sqlFor: (OpaquePointer) -> String?, _ bind: (OpaquePointer) -> Void, _ row: (OpaquePointer) -> [String: Any]?) -> [[String: Any]]? {
    var all: [[String: Any]]? = nil
    for url in storeDBURLs() {
        var db: OpaquePointer?
        guard sqlite3_open_v2(url.path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK, let db = db else { continue }
        guard let sql = sqlFor(db) else { sqlite3_close(db); continue }
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK, let stmt = stmt else { sqlite3_close(db); continue }
        bind(stmt)
        if all == nil { all = [] }
        while sqlite3_step(stmt) == SQLITE_ROW { if let r = row(stmt) { all?.append(r) } }
        sqlite3_finalize(stmt)
        sqlite3_close(db)
    }
    return all
}

/// Run a query against each Reminders store in turn and return the first store's NON-EMPTY result (a
/// per-id lookup: the row lives in exactly one store). An empty array when every store ran the query and
/// none held the row; nil when no store could run it at all.
func storeQuery(_ sqlFor: (OpaquePointer) -> String?, _ bind: (OpaquePointer) -> Void, _ row: (OpaquePointer) -> [String: Any]?) -> [[String: Any]]? {
    var ran = false
    for url in storeDBURLs() {
        var db: OpaquePointer?
        guard sqlite3_open_v2(url.path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK, let db = db else { continue }
        guard let sql = sqlFor(db) else { sqlite3_close(db); continue }
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK, let stmt = stmt else { sqlite3_close(db); continue }
        ran = true
        bind(stmt)
        var rows: [[String: Any]] = []
        while sqlite3_step(stmt) == SQLITE_ROW { if let r = row(stmt) { rows.append(r) } }
        sqlite3_finalize(stmt)
        sqlite3_close(db)
        if !rows.isEmpty { return rows }
    }
    return ran ? [] : nil
}

func tableColumns(_ db: OpaquePointer, _ table: String) -> Set<String> {
    var stmt: OpaquePointer?
    guard sqlite3_prepare_v2(db, "PRAGMA table_info(\(table))", -1, &stmt, nil) == SQLITE_OK, let stmt = stmt else { return [] }
    var out = Set<String>()
    while sqlite3_step(stmt) == SQLITE_ROW { if let c = sqlite3_column_text(stmt, 1) { out.insert(String(cString: c)) } }
    sqlite3_finalize(stmt)
    return out
}

func bindHexID(_ stmt: OpaquePointer, _ uuid: String) {
    let hexID = uuid.replacingOccurrences(of: "-", with: "").uppercased()
    sqlite3_bind_text(stmt, 1, hexID, -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self))
}

func uuidStringFromHex(_ hex: String) -> String {
    let h = hex.uppercased()
    guard h.count == 32 else { return h }
    let i = { (n: Int) in h.index(h.startIndex, offsetBy: n) }
    return "\(h[..<i(8)])-\(h[i(8)..<i(12)])-\(h[i(12)..<i(16)])-\(h[i(16)..<i(20)])-\(h[i(20)..<i(32)])"
}

/// Every reminder's flagged / urgent state, read once per process from the store: reminder id -> (flagged, urgent).
/// nil when the store cannot be read at all; a reminder missing from the map simply has neither state known.
var _reminderStatesCache: [String: (flagged: Bool, urgent: Bool)]? = nil
func reminderStates() -> [String: (flagged: Bool, urgent: Bool)]? {
    if let c = _reminderStatesCache { return c }
    let rows = storeQueryAll({ db in
        let cols = tableColumns(db, "ZREMCDREMINDER")
        guard cols.contains("ZFLAGGED") else { return nil }
        let urgent = cols.contains("ZISURGENTSTATEENABLEDFORCURRENTUSER") ? "ZISURGENTSTATEENABLEDFORCURRENTUSER" : "NULL"
        return "SELECT hex(ZIDENTIFIER), ZFLAGGED, \(urgent) FROM ZREMCDREMINDER WHERE ZMARKEDFORDELETION = 0"
    }, { _ in }, { stmt in
        guard let hex = sqlite3_column_text(stmt, 0) else { return nil }
        return ["id": uuidStringFromHex(String(cString: hex)), "flagged": sqlite3_column_int(stmt, 1) != 0,
                "urgent": sqlite3_column_type(stmt, 2) != SQLITE_NULL && sqlite3_column_int(stmt, 2) != 0]
    })
    guard let rows = rows else { return nil }
    var map: [String: (flagged: Bool, urgent: Bool)] = [:]
    for r in rows { if let id = r["id"] as? String { map[id.uppercased()] = (r["flagged"] as? Bool ?? false, r["urgent"] as? Bool ?? false) } }
    _reminderStatesCache = map
    return map
}

/// One list's store state: pinned, groceries (+ locale) and smart-list type, from its ZREMCDBASELIST row.
func listStoreState(listUUID: String) -> (pinned: Bool, groceries: Bool, groceryLocale: String?, smartListType: String?)? {
    let rows = storeQuery({ db in
        let cols = tableColumns(db, "ZREMCDBASELIST")
        guard cols.contains("ZISPINNEDBYCURRENTUSER") else { return nil }
        let grocery = cols.contains("ZSHOULDCATEGORIZEGROCERYITEMS") ? "ZSHOULDCATEGORIZEGROCERYITEMS" : "NULL"
        let locale = cols.contains("ZGROCERYLOCALEID") ? "ZGROCERYLOCALEID" : "NULL"
        let smart = cols.contains("ZSMARTLISTTYPE") ? "ZSMARTLISTTYPE" : "NULL"
        return "SELECT ZISPINNEDBYCURRENTUSER, \(grocery), \(locale), \(smart) FROM ZREMCDBASELIST WHERE hex(ZIDENTIFIER) = ?"
    }, { bindHexID($0, listUUID) }, { stmt in
        ["pinned": sqlite3_column_int(stmt, 0) != 0,
         "groceries": sqlite3_column_type(stmt, 1) != SQLITE_NULL && sqlite3_column_int(stmt, 1) != 0,
         "grocery_locale": sqlite3_column_text(stmt, 2).map { String(cString: $0) } as Any,
         "smart_list_type": sqlite3_column_text(stmt, 3).map { String(cString: $0) } as Any]
    })
    guard let r = rows?.first else { return nil }
    return (r["pinned"] as? Bool ?? false, r["groceries"] as? Bool ?? false,
            r["grocery_locale"] as? String, r["smart_list_type"] as? String)
}

/// The custom smart lists in the store: rows of ZREMCDBASELIST whose smart-list type is the custom one.
/// The filter column is the app's own JSON filter document; it is passed through verbatim, never reinterpreted.
func storeSmartLists() -> [[String: Any]]? {
    let rows = storeQueryAll({ db in
        let cols = tableColumns(db, "ZREMCDBASELIST")
        guard cols.contains("ZSMARTLISTTYPE") else { return nil }
        return "SELECT hex(ZIDENTIFIER), ZCKIDENTIFIER, ZNAME, ZSMARTLISTTYPE, ZFILTERDATA, ZISPINNEDBYCURRENTUSER FROM ZREMCDBASELIST WHERE ZMARKEDFORDELETION = 0 AND ZSMARTLISTTYPE IS NOT NULL"
    }, { _ in }, { stmt in
        var out: [String: Any] = ["name": sqlite3_column_text(stmt, 2).map { String(cString: $0) } ?? "",
                                  "smart_list_type": sqlite3_column_text(stmt, 3).map { String(cString: $0) } ?? ""]
        if let hex = sqlite3_column_text(stmt, 0) { out["id"] = uuidStringFromHex(String(cString: hex)) }
        if let ck = sqlite3_column_text(stmt, 1) { out["ck_id"] = String(cString: ck) }
        if let blob = sqlite3_column_blob(stmt, 4) {
            let data = Data(bytes: blob, count: Int(sqlite3_column_bytes(stmt, 4)))
            if let text = String(data: data, encoding: .utf8) { out["filter"] = text }
        }
        if sqlite3_column_type(stmt, 5) != SQLITE_NULL { out["pinned"] = sqlite3_column_int(stmt, 5) != 0 }
        return out
    })
    return rows
}

/// The templates in the store (ZREMCDTEMPLATE), with the number of saved reminders each one holds.
func storeTemplates() -> [[String: Any]]? {
    let rows = storeQueryAll({ db in
        let cols = tableColumns(db, "ZREMCDTEMPLATE")
        guard cols.contains("ZNAME") else { return nil }
        let savedAlive = tableColumns(db, "ZREMCDSAVEDREMINDER").contains("ZMARKEDFORDELETION") ? " AND S.ZMARKEDFORDELETION = 0" : ""
        let alive = cols.contains("ZMARKEDFORDELETION") ? " WHERE T.ZMARKEDFORDELETION = 0" : ""
        return """
            SELECT hex(T.ZIDENTIFIER), T.ZCKIDENTIFIER, T.ZNAME,
                   (SELECT COUNT(*) FROM ZREMCDSAVEDREMINDER S WHERE S.ZTEMPLATE = T.Z_PK\(savedAlive))
            FROM ZREMCDTEMPLATE T\(alive)
            """
    }, { _ in }, { stmt in
        var out: [String: Any] = ["name": sqlite3_column_text(stmt, 2).map { String(cString: $0) } ?? "",
                                  "reminder_count": Int(sqlite3_column_int64(stmt, 3))]
        if let hex = sqlite3_column_text(stmt, 0) { out["id"] = uuidStringFromHex(String(cString: hex)) }
        if let ck = sqlite3_column_text(stmt, 1) { out["ck_id"] = String(cString: ck) }
        return out
    })
    return rows
}

/// A reminder's attachments (the images and files the app shows on it), from the store.
/// Live attachments are REMCDAttachment objects, and Core Data keeps that whole hierarchy in the root
/// table ZREMCDOBJECT: a row's kind is its Z_ENT, whose numbers are store-local and must be looked up
/// in the store's own Z_PRIMARYKEY, and the row links to its reminder through ZREMINDER2 — the one ZREMINDERn column every attachment row in the store actually fills. Verified
/// against the real store on 2026-12-09: the owner's own attachments and every test add are rows of
/// ZREMCDOBJECT, while ZREMCDSAVEDATTACHMENT holds only the single copy a template made — the first
/// version of this read queried that table (joined to ZREMCDREMINDER, which its ZREMINDER does not
/// reference either), so it could never return a live attachment. The filename reported is the store's:
/// the name the attachment was added under, which for this helper is the name the caller asked for
/// (the add stages its file under exactly that name). The file itself is kept in the account's Files
/// folder under its SHA-512 name; that storage name is not the attachment's name and is not reported.
func storeAttachments(reminderUUID: String) -> [[String: Any]]? {
    let rows = storeQuery({ db in
        let cols = tableColumns(db, "ZREMCDOBJECT")
        guard cols.contains("ZFILENAME"), cols.contains("ZREMINDER2") else { return nil }
        // This store's entity numbers for the attachment kinds, and the CASE naming them in the result.
        var ents: [String] = []
        var cases: [String] = []
        var stmt: OpaquePointer?
        if sqlite3_prepare_v2(db, "SELECT Z_ENT, Z_NAME FROM Z_PRIMARYKEY WHERE Z_NAME IN ('REMCDImageAttachment', 'REMCDFileAttachment', 'REMCDAudioAttachment')", -1, &stmt, nil) == SQLITE_OK, let stmt = stmt {
            while sqlite3_step(stmt) == SQLITE_ROW {
                let ent = sqlite3_column_int(stmt, 0)
                let name = sqlite3_column_text(stmt, 1).map { String(cString: $0) } ?? ""
                let kind = name == "REMCDImageAttachment" ? "image" : name == "REMCDAudioAttachment" ? "audio" : "file"
                ents.append(String(ent))
                cases.append("WHEN \(ent) THEN '\(kind)'")
            }
            sqlite3_finalize(stmt)
        }
        guard !ents.isEmpty else { return nil }
        let alive = cols.contains("ZMARKEDFORDELETION") ? " AND O.ZMARKEDFORDELETION = 0" : ""
        return """
            SELECT O.ZFILENAME, O.ZUTI, CASE O.Z_ENT \(cases.joined(separator: " ")) ELSE 'file' END FROM ZREMCDOBJECT O
            JOIN ZREMCDREMINDER R ON O.ZREMINDER2 = R.Z_PK
            WHERE hex(R.ZIDENTIFIER) = ? AND O.Z_ENT IN (\(ents.joined(separator: ",")))\(alive)
            """
    }, { bindHexID($0, reminderUUID) }, { stmt in
        ["filename": sqlite3_column_text(stmt, 0).map { String(cString: $0) } ?? "",
         "type": sqlite3_column_text(stmt, 1).map { String(cString: $0) } ?? "",
         "kind": sqlite3_column_text(stmt, 2).map { String(cString: $0) } ?? ""]
    })
    return rows
}

/// The writable iCloud account of a REMStore, the way RemCTL finds it: the primary active CloudKit account,
/// else the default account when it is a CloudKit one. nil when neither is available.
func fetchWritableAccount(_ remStoreObj: NSObject) -> NSObject? {
    var err: NSError?
    if let a = remCallWithError0(remStoreObj, "fetchPrimaryActiveCloudKitAccountWithError:", &err) as? NSObject { return a }
    if let a = remCallWithError0(remStoreObj, "fetchDefaultAccountWithError:", &err) as? NSObject,
       NSStringFromClass(type(of: a)).range(of: "CloudKit", options: .caseInsensitive) != nil { return a }
    return nil
}

/// A REMSaveRequest plus its account change item, for the account-level writes (smart lists, templates).
func makeAccountSave(_ remStoreObj: NSObject) -> (save: NSObject, accountChange: NSObject, account: NSObject)? {
    guard let account = fetchWritableAccount(remStoreObj), let saveReq = makeREMSaveRequest(remStoreObj),
          let accountChange = saveReq.perform(NSSelectorFromString("updateAccount:"), with: account)?.takeUnretainedValue() as? NSObject
    else { return nil }
    return (saveReq, accountChange, account)
}

/// The change item for one reminder inside a fresh save request on its own store.
func reminderChange(_ r: EKReminder) -> (save: NSObject, change: NSObject, rem: NSObject)? {
    guard let rem = remReminder(from: r), let remStoreObj = remStore(from: rem), let saveReq = makeREMSaveRequest(remStoreObj),
          let change = saveReq.perform(NSSelectorFromString("updateReminder:"), with: rem)?.takeUnretainedValue() as? NSObject
    else { return nil }
    return (saveReq, change, rem)
}

/// The change item for one list inside a fresh save request.
func listChange(_ list: EKCalendar) -> (save: NSObject, change: NSObject)? {
    guard let remStoreObj = makeREMStore(), let remList = fetchREMList(remStoreObj, listUUID: list.calendarIdentifier),
          let saveReq = makeREMSaveRequest(remStoreObj),
          let change = saveReq.perform(NSSelectorFromString("updateList:"), with: remList)?.takeUnretainedValue() as? NSObject
    else { return nil }
    return (saveReq, change)
}


// MARK: - Lists and reminders

func allLists() -> [EKCalendar] { store.calendars(for: .reminder) }

func findList(id: String?, name: String?) -> EKCalendar {
    let lists = allLists()
    if let id = id {
        guard let l = lists.first(where: { $0.calendarIdentifier == id }) else { fail("list not found (-1728)") }
        return l
    }
    if let name = name {
        let hits = lists.filter { $0.title == name }
        if hits.isEmpty { fail("list not found (-1728): \(name)") }
        if hits.count > 1 { fail("several lists are named '\(name)'; pass list_id (from reminders_list_lists) to choose one") }
        return hits[0]
    }
    guard let d = store.defaultCalendarForNewReminders() ?? lists.first else { fail("no Reminders list is available") }
    return d
}

/// JXA ids are "x-apple-reminder://<calendarItemIdentifier>"; everything here uses the bare form, and accepts either.
let jxaIdPrefix = "x-apple-reminder://"
func bareId(_ id: String) -> String { id.hasPrefix(jxaIdPrefix) ? String(id.dropFirst(jxaIdPrefix.count)) : id }

func reminderJSON(_ r: EKReminder) -> [String: Any] {
    var out: [String: Any] = ["id": bareId(r.calendarItemIdentifier), "title": r.title ?? "", "notes": r.notes ?? "", "completed": r.isCompleted,
            "due": jsonOrNull(dueISO(r.dueDateComponents)), "priority": r.priority,
            "list": r.calendar.title, "list_id": r.calendar.calendarIdentifier, "account": r.calendar.source.title]
    if let u = readURLAttachment(from: r) ?? r.url?.absoluteString { out["url"] = u }
    if let rem = remReminder(from: r),
       let parent = rem.perform(NSSelectorFromString("parentReminder"))?.takeUnretainedValue() as? NSObject,
       let pid = remUUIDString(parent) { out["parent_id"] = pid }
    if let states = reminderStates(), let st = states[bareId(r.calendarItemIdentifier).uppercased()] {
        out["flagged"] = st.flagged
        out["urgent"] = st.urgent
    }
    if let rule = r.recurrenceRules?.first { out["repeat"] = ruleText(rule) }
    let alerts: [[String: Any]] = (r.alarms ?? []).compactMap { a in
        if let loc = locationJSON(a) { return ["location": loc] }
        if let d = a.absoluteDate { return ["at": isoZ(d)] }
        return ["minutes_before": Int((-a.relativeOffset / 60).rounded())]
    }
    if !alerts.isEmpty { out["alerts"] = alerts }
    if let done = r.completionDate { out["completed_at"] = isoZ(done) }
    return out
}

func fetchIncomplete(in lists: [EKCalendar]) -> [EKReminder] {
    let predicate = store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: lists)
    let sem = DispatchSemaphore(value: 0)
    var out: [EKReminder] = []
    var answered = false
    store.fetchReminders(matching: predicate) { r in out = r ?? []; answered = true; sem.signal() }
    if sem.wait(timeout: .now() + 55) == .timedOut || !answered {
        fail("Reminders did not answer within 55s")          // silence here used to be indistinguishable from an empty list
    }
    return out
}

func findReminder(id: String) -> EKReminder {
    guard let item = store.calendarItem(withIdentifier: bareId(id)) as? EKReminder else { fail("reminder not found (-1728)") }
    return item
}

func saveOrFail(_ r: EKReminder) {
    do { try store.save(r, commit: true) } catch { fail("could not save: \(error.localizedDescription)") }
}

// MARK: - Repeat rules, alerts, completed reminders

// A subset of RFC 5545 RRULE, as the tools accept it: FREQ (DAILY, WEEKLY, MONTHLY or YEARLY; nothing finer, which is also what the
// calendar refuses), INTERVAL, BYDAY (with an ordinal like 1MO or -1FR for monthly and yearly rules), BYMONTHDAY, BYMONTH, and COUNT
// or UNTIL. Anything else is refused by name rather than silently dropped.
let weekdays: [String: EKWeekday] = ["SU": .sunday, "MO": .monday, "TU": .tuesday, "WE": .wednesday, "TH": .thursday, "FR": .friday, "SA": .saturday]

func untilDate(_ v: String) -> Date {
    let compact = try! NSRegularExpression(pattern: "^(\\d{4})(\\d{2})(\\d{2})(?:T(\\d{2})(\\d{2})(\\d{2})Z?)?$")
    let ns = v as NSString
    if let m = compact.firstMatch(in: v, range: NSRange(location: 0, length: ns.length)) {
        let y = intAt(ns, m, 1)!, mo = intAt(ns, m, 2)!, d = intAt(ns, m, 3)!
        guard realCalendarDate(y, mo, d) else { fail("UNTIL is not a real date: \(v)") }
        var comps = DateComponents(year: y, month: mo, day: d, hour: intAt(ns, m, 4) ?? 23, minute: intAt(ns, m, 5) ?? 59, second: intAt(ns, m, 6) ?? 59)
        comps.timeZone = m.range(at: 4).location != NSNotFound ? TimeZone(secondsFromGMT: 0) : localZone
        var cal = Calendar(identifier: .gregorian); cal.timeZone = comps.timeZone!
        return cal.date(from: comps)!
    }
    return dueInstant(v)                                     // an ISO date or date-time, as for due dates
}

func recurrenceRule(_ text: String) -> EKRecurrenceRule {
    var parts: [String: String] = [:]
    for piece in text.replacingOccurrences(of: "RRULE:", with: "").split(separator: ";") {
        let kv = piece.split(separator: "=", maxSplits: 1).map { String($0).trimmingCharacters(in: .whitespaces).uppercased() }
        guard kv.count == 2, !kv[1].isEmpty else { fail("repeat: '\(piece)' is not KEY=VALUE") }
        parts[kv[0]] = kv[1]
    }
    let known: Set<String> = ["FREQ", "INTERVAL", "BYDAY", "BYMONTHDAY", "BYMONTH", "COUNT", "UNTIL"]
    if let odd = parts.keys.first(where: { !known.contains($0) }) { fail("repeat: \(odd) is not supported (use FREQ, INTERVAL, BYDAY, BYMONTHDAY, BYMONTH, COUNT or UNTIL)") }
    let freqs: [String: EKRecurrenceFrequency] = ["DAILY": .daily, "WEEKLY": .weekly, "MONTHLY": .monthly, "YEARLY": .yearly]
    guard let freqName = parts["FREQ"], let freq = freqs[freqName] else { fail("repeat needs FREQ=DAILY, WEEKLY, MONTHLY or YEARLY") }
    let interval = Int(parts["INTERVAL"] ?? "1") ?? 0
    guard interval >= 1 && interval <= 999 else { fail("repeat: INTERVAL must be 1 to 999") }
    var days: [EKRecurrenceDayOfWeek]? = nil
    if let byday = parts["BYDAY"] {
        days = byday.split(separator: ",").map { token in
            let t = String(token)
            let code = String(t.suffix(2)), ordinal = String(t.dropLast(2))
            guard let wd = weekdays[code] else { fail("repeat: '\(t)' is not a weekday") }
            if ordinal.isEmpty { return EKRecurrenceDayOfWeek(wd) }
            guard let n = Int(ordinal), n != 0, abs(n) <= 53, freq == .monthly || freq == .yearly else {
                fail("repeat: '\(t)' needs FREQ=MONTHLY or YEARLY and an ordinal like 1 or -1")
            }
            return EKRecurrenceDayOfWeek(wd, weekNumber: n)
        }
    }
    let ints: (String, ClosedRange<Int>) -> [NSNumber]? = { key, range in
        guard let v = parts[key] else { return nil }
        return v.split(separator: ",").map { x -> NSNumber in
            guard let n = Int(x), range.contains(abs(n)), n != 0 else { fail("repeat: \(key) value '\(x)' is out of range") }
            return NSNumber(value: n)
        }
    }
    let monthDays = ints("BYMONTHDAY", 1...31), months = ints("BYMONTH", 1...12)
    var end: EKRecurrenceEnd? = nil
    if let count = parts["COUNT"] {
        guard let n = Int(count), n >= 1 && n <= 1000 else { fail("repeat: COUNT must be 1 to 1000") }
        end = EKRecurrenceEnd(occurrenceCount: n)
    } else if let until = parts["UNTIL"] {
        end = EKRecurrenceEnd(end: untilDate(until))
    }
    return EKRecurrenceRule(recurrenceWith: freq, interval: interval, daysOfTheWeek: days, daysOfTheMonth: monthDays,
                            monthsOfTheYear: months, weeksOfTheYear: nil, daysOfTheYear: nil, setPositions: nil, end: end)
}

func ruleText(_ r: EKRecurrenceRule) -> String {
    let names: [EKRecurrenceFrequency: String] = [.daily: "DAILY", .weekly: "WEEKLY", .monthly: "MONTHLY", .yearly: "YEARLY"]
    var out = ["FREQ=\(names[r.frequency] ?? "DAILY")"]
    if r.interval > 1 { out.append("INTERVAL=\(r.interval)") }
    let codes = Dictionary(uniqueKeysWithValues: weekdays.map { ($1, $0) })
    if let d = r.daysOfTheWeek, !d.isEmpty {
        out.append("BYDAY=" + d.map { ($0.weekNumber != 0 ? String($0.weekNumber) : "") + (codes[$0.dayOfTheWeek] ?? "MO") }.joined(separator: ","))
    }
    if let d = r.daysOfTheMonth, !d.isEmpty { out.append("BYMONTHDAY=" + d.map { $0.stringValue }.joined(separator: ",")) }
    if let m = r.monthsOfTheYear, !m.isEmpty { out.append("BYMONTH=" + m.map { $0.stringValue }.joined(separator: ",")) }
    if let e = r.recurrenceEnd {
        if e.occurrenceCount > 0 { out.append("COUNT=\(e.occurrenceCount)") }
        else if let d = e.endDate {
            let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.timeZone = TimeZone(secondsFromGMT: 0)
            f.dateFormat = "yyyyMMdd'T'HHmmss'Z'"
            out.append("UNTIL=" + f.string(from: d))
        }
    }
    return out.joined(separator: ";")
}

func isoZ(_ d: Date) -> String {
    let f = ISO8601DateFormatter()
    f.timeZone = TimeZone(secondsFromGMT: 0)
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return f.string(from: d)
}

/// Alerts from the tool arguments: "30,5" minutes before the due time and/or "iso,iso" absolute times. nil when neither was given.
func alarms(before: String?, at: String?) -> [EKAlarm]? {
    guard before != nil || at != nil else { return nil }
    var out: [EKAlarm] = []
    for m in (before ?? "").split(separator: ",").map({ $0.trimmingCharacters(in: .whitespaces) }) where !m.isEmpty {
        guard let n = Int(m), n >= 0 && n <= 60 * 24 * 60 else { fail("alerts_minutes_before: '\(m)' must be 0 to 86400 minutes") }
        out.append(EKAlarm(relativeOffset: TimeInterval(-n * 60)))
    }
    for t in (at ?? "").split(separator: ",").map({ $0.trimmingCharacters(in: .whitespaces) }) where !t.isEmpty {
        out.append(EKAlarm(absoluteDate: dueInstant(t)))
    }
    if out.count > 10 { fail("at most 10 alerts") }
    return out
}

/// The alert the Reminders app keeps at the due time itself (an absolute alarm at exactly the due instant): kept when alerts are replaced.
func dueAlarm(_ r: EKReminder) -> EKAlarm? {
    guard let comps = r.dueDateComponents, comps.hour != nil else { return nil }
    var cal = Calendar(identifier: .gregorian); cal.timeZone = comps.timeZone ?? localZone
    guard let due = cal.date(from: comps) else { return nil }
    return (r.alarms ?? []).first { a in a.absoluteDate.map { abs($0.timeIntervalSince(due)) < 1 } ?? false }
}

func applyAlarms(_ r: EKReminder, _ new: [EKAlarm], keepLocation: Bool = true) {
    let keep = dueAlarm(r)
    let keepLoc = keepLocation ? existingLocationAlarm(r) : nil
    for a in r.alarms ?? [] { r.removeAlarm(a) }
    if let keep = keep { r.addAlarm(keep) }
    if let keepLoc = keepLoc { r.addAlarm(keepLoc) }
    for a in new { r.addAlarm(a) }
}

func fetch(_ predicate: NSPredicate) -> [EKReminder] {
    let sem = DispatchSemaphore(value: 0)
    var out: [EKReminder] = []
    var answered = false
    store.fetchReminders(matching: predicate) { r in out = r ?? []; answered = true; sem.signal() }
    if sem.wait(timeout: .now() + 55) == .timedOut || !answered { fail("Reminders did not answer within 55s") }
    return out
}

// MARK: - Dispatch

switch op {
case "reminder_lists":
    ensureAccess()                                           // v1 omitted this, so a denied helper returned [] and looked like an empty Reminders
    let lists = allLists()
    if lists.isEmpty { fail("Reminders reported no lists at all, which usually means the account has not finished loading; try again shortly") }
    printJSON(lists.map { list -> [String: Any] in
        var row: [String: Any] = ["id": list.calendarIdentifier, "name": list.title, "account": list.source.title]
        if let st = listStoreState(listUUID: list.calendarIdentifier) {
            row["pinned"] = st.pinned
            row["groceries"] = st.groceries
            if let locale = st.groceryLocale { row["grocery_locale"] = locale }
        }
        return row
    })

case "reminders_list":
    ensureAccess()
    let listId = args["list_id"] as? String
    let listName = args["list"] as? String
    let lists: [EKCalendar] = (listId != nil || listName != nil) ? [findList(id: listId, name: listName)] : allLists()
    if lists.isEmpty { fail("Reminders reported no lists at all, which usually means the account has not finished loading; try again shortly") }
    let mode = (args["completed"] as? String) ?? "no"
    guard ["no", "only", "all"].contains(mode) else { fail("completed must be no, only or all") }
    var items = mode == "only" ? [] : fetchIncomplete(in: lists)
    var done: [EKReminder] = []
    if mode != "no" {
        let before = (args["completed_before"] as? String).map(dueInstant) ?? Date()
        let since = (args["completed_since"] as? String).map(dueInstant) ?? before.addingTimeInterval(-30 * 86400)
        guard since < before, before.timeIntervalSince(since) <= 366 * 86400 else { fail("the completed window must be at most 366 days, since before before") }
        done = fetch(store.predicateForCompletedReminders(withCompletionDateStarting: since, ending: before, calendars: lists))
        done.sort { ($0.completionDate ?? .distantPast) > ($1.completionDate ?? .distantPast) }    // newest first
    }
    if let q = (args["query"] as? String)?.lowercased(), !q.isEmpty {
        items = items.filter { ($0.title ?? "").lowercased().contains(q) || ($0.notes ?? "").lowercased().contains(q) }
        done = done.filter { ($0.title ?? "").lowercased().contains(q) || ($0.notes ?? "").lowercased().contains(q) }
    }
    let keyed = items.map { (r: $0, due: dueISO($0.dueDateComponents)) }
        .sorted { a, b in
            if a.due == nil && b.due == nil { return false }
            if a.due == nil { return false }
            if b.due == nil { return true }
            return a.due! < b.due!                           // same "undated last, then ascending" order the cache produces
        }
    let limit = max(1, (args["limit"] as? Int) ?? 50)
    let rows = keyed.map { $0.r } + done                     // active first (soonest due), then completed (newest first)
    var sectionInfo: [String: (names: [String: String], memberships: [String: String])] = [:]
    var sectionInfoTried: Set<String> = []
    let outRows = rows.prefix(limit).map { r -> [String: Any] in
        var row = reminderJSON(r)
        let lid = r.calendar.calendarIdentifier
        if !sectionInfoTried.contains(lid) {
            sectionInfoTried.insert(lid)
            if let info = softSectionInfo(listUUID: lid) { sectionInfo[lid] = info }
        }
        if let info = sectionInfo[lid], let sid = info.memberships[bareId(r.calendarItemIdentifier)] {
            row["section_id"] = sid
            if let n = info.names[sid] { row["section"] = n }
        }
        return row
    }
    printJSON(["reminders": outRows])                        // no "cached" key: every read is live

case "reminder_create":
    ensureAccess()
    guard let title = args["title"] as? String, !title.isEmpty else { fail("title is required") }
    let comps = (args["due"] as? String).map(dueComponents)  // validate the date BEFORE creating anything, as the JS script does
    let newURL = (args["url"] as? String).map(parseURL)      // and the URL, location and tags too: nothing is saved when one is bad
    let newLoc = makeLocationAlarm(lat: args["location_latitude"] as? String, lon: args["location_longitude"] as? String,
                                   title: args["location_title"] as? String, radius: args["location_radius_meters"] as? Int,
                                   proximity: args["location_proximity"] as? String)
    var notes = args["notes"] as? String
    if let tagsArg = args["tags"] as? String { notes = applyTags(notes, tagsArg) }
    let list = findList(id: args["list_id"] as? String, name: args["list"] as? String)
    var sectionTarget: [String: Any]? = nil
    if (args["section_id"] as? String) != nil || (args["section"] as? String) != nil {
        sectionTarget = findSection(sectionsForList(list).sections, id: args["section_id"] as? String, name: args["section"] as? String)   // resolved BEFORE anything is created
    }
    let r = EKReminder(eventStore: store)
    r.title = title
    r.calendar = list
    if let notes = notes { r.notes = notes }
    if let priority = args["priority"] as? Int { r.priority = priority }
    if let comps = comps { r.dueDateComponents = comps }
    if let newURL = newURL { r.url = newURL }
    let rule = (args["repeat"] as? String).map(recurrenceRule)          // parsed before saving anything
    if rule != nil && comps == nil { fail("a repeating reminder needs a due date") }
    let newAlarms = alarms(before: args["alerts_before"] as? String, at: args["alerts_at"] as? String)
    if let rule = rule { r.addRecurrenceRule(rule) }
    if let newAlarms = newAlarms { for a in newAlarms { r.addAlarm(a) } }
    if let newLoc = newLoc { r.addAlarm(newLoc) }
    saveOrFail(r)
    var saved = r
    if let urlString = args["url"] as? String {
        // The app-visible URL lives in a REMURLAttachment (private ReminderKit); EKCalendarItem.url above is not
        // shown by the Mac app. Must happen AFTER the save so the REMReminder exists; re-fetch so the change item is
        // built on the saved instance. Best-effort: the EKCalendarItem.url is already set if the bridge cannot run.
        let fresh = findReminder(id: bareId(r.calendarItemIdentifier))
        _ = writeURLAttachment(fresh, urlString)
        saved = findReminder(id: bareId(r.calendarItemIdentifier))
    }
    var createdOut = reminderJSON(saved)
    if let target = sectionTarget, let sid = target["id"] as? String {
        // The membership is a second, ReminderKit save (see the bridge note): the section was resolved before the
        // reminder existed, so a failure here is reported plainly rather than leaving the caller guessing.
        guard let rem = remReminder(from: saved), let remStoreObj = remStore(from: rem),
              let remList = rem.perform(NSSelectorFromString("list"))?.takeUnretainedValue() as? NSObject,
              writeSectionMembership(remStoreObj: remStoreObj, remList: remList, reminderUUID: bareId(saved.calendarItemIdentifier), sectionUUID: sid) else {
            fail("the reminder was created, but putting it in the section '\(target["name"] as? String ?? sid)' failed: the private ReminderKit bridge could not save the section membership")
        }
        createdOut["section_id"] = sid
        if let n = target["name"] as? String { createdOut["section"] = n }
    }
    printJSON(createdOut)

case "reminder_update":
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    let clearDue = (args["clear_due"] as? Bool) == true
    let comps = clearDue ? nil : (args["due"] as? String).map(dueComponents)   // validate BEFORE touching anything: v1 mutated title and
    let touchesDue = clearDue || comps != nil                                  // notes first and could leave a half-applied edit behind
    let rule = (args["repeat"] as? String).map(recurrenceRule)
    let clearRepeat = (args["clear_repeat"] as? Bool) == true
    let newAlarms = alarms(before: args["alerts_before"] as? String, at: args["alerts_at"] as? String)
    let urlArg = args["url"] as? String                                       // a new address, or "" to clear it
    let touchesURL = urlArg != nil
    let newURL: URL? = urlArg.flatMap { $0.isEmpty ? nil : parseURL($0) }
    let clearLocation = (args["clear_location"] as? Bool) == true
    let newLoc = makeLocationAlarm(lat: args["location_latitude"] as? String, lon: args["location_longitude"] as? String,
                                   title: args["location_title"] as? String, radius: args["location_radius_meters"] as? Int,
                                   proximity: args["location_proximity"] as? String)
    let touchesLocation = newLoc != nil || clearLocation
    let tagsArg = args["tags"] as? String
    guard args["title"] as? String != nil || args["notes"] as? String != nil || args["priority"] as? Int != nil || touchesDue
          || rule != nil || clearRepeat || newAlarms != nil || touchesURL || touchesLocation || tagsArg != nil else {
        fail("nothing to update")
    }
    let r = findReminder(id: id)
    if rule != nil && ((clearDue) || (comps == nil && r.dueDateComponents == nil)) { fail("a repeating reminder needs a due date") }
    if let title = args["title"] as? String { r.title = title }
    if let notes = args["notes"] as? String { r.notes = notes }
    if let priority = args["priority"] as? Int { r.priority = priority }
    if touchesDue { r.dueDateComponents = comps }
    if touchesURL { r.url = newURL }
    if let tagsArg = tagsArg { r.notes = applyTags(r.notes, tagsArg) }
    if clearRepeat || rule != nil { for old in r.recurrenceRules ?? [] { r.removeRecurrenceRule(old) } }
    if let rule = rule { r.addRecurrenceRule(rule) }
    if let newAlarms = newAlarms { applyAlarms(r, newAlarms, keepLocation: newLoc == nil && !clearLocation) }
    if let newLoc = newLoc {
        if let old = existingLocationAlarm(r) { r.removeAlarm(old) }
        r.addAlarm(newLoc)
    } else if clearLocation {
        if let old = existingLocationAlarm(r) { r.removeAlarm(old) }
    }
    saveOrFail(r)
    var saved = r
    if touchesURL {
        // See reminder_create: the attachment write happens after the save, on a freshly re-fetched reminder.
        // "" clears the attachment; anything else sets it. Best-effort, EKCalendarItem.url is already set.
        let fresh = findReminder(id: id)
        _ = writeURLAttachment(fresh, urlArg?.isEmpty == true ? nil : urlArg)
        saved = findReminder(id: id)
    }
    printJSON(reminderJSON(saved))

case "reminder_complete":
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    let r = findReminder(id: id)
    r.isCompleted = (args["completed"] as? Bool) ?? true
    saveOrFail(r)
    printJSON(["id": bareId(r.calendarItemIdentifier), "title": r.title ?? "", "completed": r.isCompleted])

case "reminder_delete":
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    let r = findReminder(id: id)
    let title = r.title ?? ""
    if (args["preview"] as? Bool) == true {
        // Preview for the server's two-step delete: the reminder as it stands, nothing removed.
        printJSON(reminderJSON(r))
    } else {
        // With expected (the title the preview showed), refuse if the reminder changed underneath the confirmation.
        if let expected = args["expected"] as? String, expected != title {
            fail("the reminder changed since the preview (it is '\(title)' now): preview it again before deleting")
        }
        do { try store.remove(r, commit: true) } catch { fail("could not delete: \(error.localizedDescription)") }
        printJSON(["deleted": bareId(id), "title": title])
    }

case "reminder_move":
    // Moves the SAME reminder to another list (its id, notes, due date, priority and completion stay), so nothing is deleted and
    // recreated. EventKit cannot move an item between accounts (sources); that is refused with a clear message instead.
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    guard args["list_id"] as? String != nil || args["list"] as? String != nil else { fail("list or list_id is required") }
    let target = findList(id: args["list_id"] as? String, name: args["list"] as? String)
    let r = findReminder(id: id)
    let from = r.calendar.title
    if r.calendar.calendarIdentifier == target.calendarIdentifier {
        var out = reminderJSON(r); out["moved"] = false; out["from"] = from
        printJSON(out)
        exit(0)
    }
    guard target.allowsContentModifications else { fail("the list '\(target.title)' is read-only") }
    guard r.calendar.source.sourceIdentifier == target.source.sourceIdentifier else {
        fail("'\(from)' and '\(target.title)' are in different accounts (\(r.calendar.source.title), \(target.source.title)); "
             + "EventKit cannot move a reminder between accounts: create a copy with reminders_create_reminder, then delete the original with reminders_delete_reminder")
    }
    r.calendar = target
    saveOrFail(r)
    var out = reminderJSON(r); out["moved"] = true; out["from"] = from
    printJSON(out)

case "reminder_list_create":
    ensureAccess()
    guard let name = (args["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !name.isEmpty else { fail("name is required") }
    var source: EKSource
    if let account = args["account"] as? String {
        let hits = allLists().map { $0.source }.filter { $0.title == account }
        guard let s = hits.first else { fail("no Reminders account called '\(account)' (see reminders_list_lists for account names)") }
        source = s
    } else {
        guard let d = store.defaultCalendarForNewReminders() ?? allLists().first else { fail("no Reminders account is available") }
        source = d.source
    }
    if allLists().contains(where: { $0.source.sourceIdentifier == source.sourceIdentifier && $0.title.lowercased() == name.lowercased() }) {
        fail("there is already a list called '\(name)' in \(source.title)")
    }
    let list = EKCalendar(for: .reminder, eventStore: store)
    list.title = name
    list.source = source
    do { try store.saveCalendar(list, commit: true) } catch { fail("could not create the list: \(error.localizedDescription)") }
    printJSON(["id": list.calendarIdentifier, "name": list.title, "account": source.title])

case "reminder_list_update":
    ensureAccess()
    guard let id = args["list_id"] as? String, let name = (args["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
          !name.isEmpty else { fail("list_id and name are required") }
    let list = findList(id: id, name: nil)
    guard list.allowsContentModifications else { fail("the list '\(list.title)' is read-only") }
    let old = list.title
    list.title = name
    do { try store.saveCalendar(list, commit: true) } catch { fail("could not rename the list: \(error.localizedDescription)") }
    printJSON(["id": list.calendarIdentifier, "from": old, "name": list.title])

case "reminder_list_delete":
    // Reminders has no trash: deleting a list deletes every reminder in it for good. The server previews first (preview: the
    // count of every reminder in the list, of any age, done or not, and a sample) and passes delete_reminders, with the count the
    // owner confirmed as expected, only after the owner's yes; this refuses anything else.
    ensureAccess()
    guard let id = args["list_id"] as? String, let name = args["name"] as? String else { fail("list_id and name are required") }
    let list = findList(id: id, name: nil)
    guard list.title == name else { fail("that list_id is the list '\(list.title)', not '\(name)'. Nothing was deleted.") }
    if let d = store.defaultCalendarForNewReminders(), d.calendarIdentifier == list.calendarIdentifier {
        fail("'\(list.title)' is the default list for new reminders, so it is not deleted")
    }
    guard list.allowsContentModifications else { fail("the list '\(list.title)' is read-only") }
    let items = fetch(store.predicateForReminders(in: [list]))
    let count = items.count
    if (args["preview"] as? Bool) == true {
        printJSON(["preview": true, "name": list.title, "reminders": count, "sample": items.prefix(3).map { $0.title ?? "" }])
        exit(0)
    }
    if count > 0 && (args["delete_reminders"] as? Bool) != true { fail("the list holds \(count) reminders; nothing was deleted") }
    if let expected = args["expected"] as? Int, expected != count {
        fail("the list holds \(count) reminders now, not the \(expected) that were confirmed; nothing was deleted")
    }
    do { try store.removeCalendar(list, commit: true) } catch { fail("could not delete the list: \(error.localizedDescription)") }
    printJSON(["deleted": true, "name": list.title, "reminders_deleted": count])

case "reminder_sections":
    ensureAccess()
    let list = findList(id: args["list_id"] as? String, name: args["list"] as? String)
    let info = sectionsForList(list)
    printJSON(["list": list.title, "list_id": list.calendarIdentifier, "account": list.source.title,
               "sections": info.sections, "memberships_available": info.membershipsAvailable])

case "reminder_section_create":
    ensureAccess()
    guard let name = (args["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !name.isEmpty else { fail("name is required") }
    let list = findList(id: args["list_id"] as? String, name: args["list"] as? String)
    guard let remStoreObj = makeREMStore(), let remList = fetchREMList(remStoreObj, listUUID: list.calendarIdentifier) else {
        fail("sections are not available: the private ReminderKit bridge could not run on this Mac")
    }
    let existing = fetchREMSections(remStoreObj, listUUID: list.calendarIdentifier) ?? []
    if existing.contains(where: { ($0["name"] as? String)?.lowercased() == name.lowercased() }) {
        fail("there is already a section called '\(name)' in '\(list.title)'")
    }
    guard let saveReq = makeREMSaveRequest(remStoreObj),
          let listChange = saveReq.perform(NSSelectorFromString("updateList:"), with: remList)?.takeUnretainedValue() as? NSObject,
          let context = listChange.perform(NSSelectorFromString("sectionsContextChangeItem"))?.takeUnretainedValue() as? NSObject else {
        fail("sections are not available for the list '\(list.title)' (its account does not support them)")
    }
    let addSel = NSSelectorFromString("addListSectionWithDisplayName:toListSectionContextChangeItem:")
    guard saveReq.responds(to: addSel),
          let change = saveReq.perform(addSel, with: name as NSString, with: context)?.takeUnretainedValue() as? NSObject,
          let newID = remUUIDString(change) else { fail("could not create the section") }
    // The app maintains the section ordering explicitly: existing sections in their current order, the new one last.
    var ordering: [AnyObject] = []
    var orderingOK = true
    for s in existing {
        if let sid = s["id"] as? String, let oid = remObjectID(entity: "REMCDListSection", uuid: sid) { ordering.append(oid as AnyObject) } else { orderingOK = false }
    }
    if let oid = remObjectID(entity: "REMCDListSection", uuid: newID) { ordering.append(oid as AnyObject) } else { orderingOK = false }
    if orderingOK {
        _ = context.perform(NSSelectorFromString("setUnsavedSectionIDsOrdering:"), with: ordering)
        _ = context.perform(NSSelectorFromString("setShouldUpdateSectionsOrdering:"), with: NSNumber(value: true))
    }
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not create the section: \(saveErr?.localizedDescription ?? "the save failed")") }
    printJSON(["id": newID, "name": name, "list": list.title, "list_id": list.calendarIdentifier])

case "reminder_section_set":
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    let clear = (args["clear_section"] as? Bool) == true
    guard clear || (args["section_id"] as? String) != nil || (args["section"] as? String) != nil else { fail("section_id, section or clear_section is required") }
    let r = findReminder(id: id)
    var target: [String: Any]? = nil
    if !clear {
        target = findSection(sectionsForList(r.calendar).sections, id: args["section_id"] as? String, name: args["section"] as? String)
    }
    guard let rem = remReminder(from: r), let remStoreObj = remStore(from: rem),
          let remList = rem.perform(NSSelectorFromString("list"))?.takeUnretainedValue() as? NSObject else {
        fail("sections are not available: the private ReminderKit bridge could not run on this Mac")
    }
    let targetID = target?["id"] as? String
    guard writeSectionMembership(remStoreObj: remStoreObj, remList: remList, reminderUUID: bareId(r.calendarItemIdentifier), sectionUUID: targetID) else {
        fail("could not save the section membership: the private ReminderKit bridge failed")
    }
    var out = reminderJSON(r)
    if let target = target, let sid = targetID {
        out["section_id"] = sid
        if let n = target["name"] as? String { out["section"] = n }
    }
    printJSON(out)

case "reminder_subtasks":
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    let r = findReminder(id: id)
    guard let rem = remReminder(from: r),
          let context = rem.perform(NSSelectorFromString("subtaskContext"))?.takeUnretainedValue() as? NSObject else {
        fail("subtasks are not available: the private ReminderKit bridge could not run on this Mac")
    }
    var err: NSError?
    guard let subs = remCallWithError0(context, "fetchRemindersWithError:", &err) as? NSArray else {
        fail("could not read the subtasks: \(err?.localizedDescription ?? "the private ReminderKit bridge failed")")
    }
    var out: [[String: Any]] = []
    for case let s as NSObject in subs {
        guard let sid = remUUIDString(s), let ek = store.calendarItem(withIdentifier: sid) as? EKReminder else { continue }
        out.append(reminderJSON(ek))
    }
    printJSON(["id": bareId(r.calendarItemIdentifier), "subtasks": out])

case "reminder_subtask_create":
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    guard let title = args["title"] as? String, !title.isEmpty else { fail("title is required") }
    let comps = (args["due"] as? String).map(dueComponents)  // validate before creating anything
    let parent = findReminder(id: id)
    guard let rem = remReminder(from: parent), let remStoreObj = remStore(from: rem),
          let saveReq = makeREMSaveRequest(remStoreObj),
          let parentChange = saveReq.perform(NSSelectorFromString("updateReminder:"), with: rem)?.takeUnretainedValue() as? NSObject,
          let context = parentChange.perform(NSSelectorFromString("subtaskContext"))?.takeUnretainedValue() as? NSObject else {
        fail("subtasks are not available: the private ReminderKit bridge could not run on this Mac")
    }
    let addSel = NSSelectorFromString("addReminderWithTitle:toReminderSubtaskContextChangeItem:")
    guard saveReq.responds(to: addSel),
          let change = saveReq.perform(addSel, with: title as NSString, with: context)?.takeUnretainedValue() as? NSObject,
          let newID = remUUIDString(change) else { fail("could not create the subtask") }
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not create the subtask: \(saveErr?.localizedDescription ?? "the save failed")") }
    let sub = findReminder(id: newID)
    if let notes = args["notes"] as? String { sub.notes = notes }
    if let priority = args["priority"] as? Int { sub.priority = priority }
    if let comps = comps { sub.dueDateComponents = comps }
    if args["notes"] as? String != nil || args["priority"] as? Int != nil || comps != nil { saveOrFail(sub) }
    printJSON(reminderJSON(findReminder(id: newID)))

case "reminder_set_flagged":
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    guard let flagged = args["flagged"] as? Bool else { fail("flagged (true or false) is required") }
    let r = findReminder(id: id)
    guard let (saveReq, change, _) = reminderChange(r),
          let context = change.perform(NSSelectorFromString("flaggedContext"))?.takeUnretainedValue() as? NSObject,
          remSetInt(context, "setFlagged:", flagged ? 1 : 0) else {
        fail("flagging is not available: the private ReminderKit bridge could not run on this Mac")
    }
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not save the flag: \(saveErr?.localizedDescription ?? "the save failed")") }
    _reminderStatesCache = nil
    var out = reminderJSON(findReminder(id: id))
    out["flagged"] = flagged
    printJSON(out)

case "reminder_set_urgent":
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    guard let urgent = args["urgent"] as? Bool else { fail("urgent (true or false) is required") }
    let r = findReminder(id: id)
    guard let (saveReq, change, _) = reminderChange(r),
          let context = change.perform(NSSelectorFromString("urgentAlarmContext"))?.takeUnretainedValue() as? NSObject,
          remSetBool(context, "setIsUrgentStateEnabledForCurrentUser:", urgent) else {
        fail("the Urgent flag is not available: the private ReminderKit bridge could not run on this Mac (Urgent needs macOS 26 or newer)")
    }
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not save the Urgent flag: \(saveErr?.localizedDescription ?? "the save failed")") }
    _reminderStatesCache = nil
    var out = reminderJSON(findReminder(id: id))
    out["urgent"] = urgent
    printJSON(out)

case "reminder_list_set_pinned":
    ensureAccess()
    guard let pinned = args["pinned"] as? Bool else { fail("pinned (true or false) is required") }
    let list = findList(id: args["list_id"] as? String, name: args["list"] as? String)
    guard let (saveReq, change) = listChange(list), remSetBool(change, "setIsPinned:", pinned) else {
        fail("pinning a list is not available: the private ReminderKit bridge could not run on this Mac")
    }
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not save the pin: \(saveErr?.localizedDescription ?? "the save failed")") }
    printJSON(["id": list.calendarIdentifier, "name": list.title, "account": list.source.title, "pinned": pinned])

case "reminder_list_set_groceries":
    ensureAccess()
    guard let groceries = args["groceries"] as? Bool else { fail("groceries (true or false) is required") }
    let list = findList(id: args["list_id"] as? String, name: args["list"] as? String)
    guard let (saveReq, change) = listChange(list),
          let context = change.perform(NSSelectorFromString("groceryContextChangeItem"))?.takeUnretainedValue() as? NSObject,
          remSetBool(context, "setShouldCategorizeGroceryItems:", groceries) else {
        fail("a Groceries list is not available: the private ReminderKit bridge could not run on this Mac")
    }
    if let locale = args["locale"] as? String, !locale.isEmpty {
        let sel = NSSelectorFromString("setGroceryLocaleID:")
        guard context.responds(to: sel) else { fail("the grocery locale is not available on this Mac") }
        _ = context.perform(sel, with: locale as NSString)
    }
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not save the Groceries setting: \(saveErr?.localizedDescription ?? "the save failed")") }
    var out: [String: Any] = ["id": list.calendarIdentifier, "name": list.title, "account": list.source.title, "groceries": groceries]
    if let locale = args["locale"] as? String, !locale.isEmpty { out["grocery_locale"] = locale }
    printJSON(out)

case "reminder_smart_lists":
    ensureAccess()
    guard let lists = storeSmartLists() else {
        fail("smart lists are not available: Reminders' store could not be read on this Mac")
    }
    printJSON(["smart_lists": lists])

case "reminder_smart_list_create":
    ensureAccess()
    guard let name = (args["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !name.isEmpty else { fail("name is required") }
    // The filter document is the app's own JSON shape (the same bytes Reminders stores in ZFILTERDATA):
    // {"operation": "and"|"or" (only with several filters), "flagged": true,
    //  "priorities": ["high"|"medium"|"low"|"none"], "hashtags": {"hashtags": {"operation": ..., "include": [...], "exclude": []}}}
    var filters: [String: Any] = [:]
    if (args["flagged"] as? Bool) == true { filters["flagged"] = true }
    if let priorities = args["priorities"] as? String {
        let names = priorities.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces).lowercased() }.filter { !$0.isEmpty }
        let allowed: Set<String> = ["high", "medium", "low", "none"]
        guard names.allSatisfy(allowed.contains) else { fail("priorities must be a comma-separated list of high, medium, low, none") }
        if !names.isEmpty { filters["priorities"] = names }
    }
    if let tags = args["tags"] as? String {
        let names = tags.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: "#", with: "") }.filter { !$0.isEmpty }
        if !names.isEmpty {
            let tagOp = ((args["match"] as? String) == "any") ? "or" : "and"
            filters["hashtags"] = ["hashtags": ["operation": tagOp, "include": names, "exclude": [String]()]]
        }
    }
    guard !filters.isEmpty else { fail("a smart list needs at least one filter: flagged, priorities or tags") }
    if filters.count > 1 { filters["operation"] = ((args["match"] as? String) == "any") ? "or" : "and" }
    guard let filterData = try? JSONSerialization.data(withJSONObject: filters, options: [.sortedKeys]) else { fail("the filter could not be encoded") }
    guard let remStoreObj = makeREMStore(), let (saveReq, accountChange, account) = makeAccountSave(remStoreObj) else {
        fail("smart lists are not available: the private ReminderKit bridge could not find a writable iCloud account on this Mac")
    }
    if let caps = account.perform(NSSelectorFromString("capabilities"))?.takeUnretainedValue() as? NSObject,
       remGetBool(caps, "supportsCustomSmartLists") == false {
        fail("the iCloud account on this Mac does not support custom smart lists")
    }
    guard let change = remCall3(saveReq, "addCustomSmartListWithName:toAccountChangeItem:smartListObjectID:", name as NSString, accountChange, nil) as? NSObject else {
        fail("smart lists are not available: the private ReminderKit bridge could not run on this Mac")
    }
    // Reminders only treats the new list as a live custom smart list once account ownership is explicit
    // (the same steps RemCTL found necessary): parent owner, account membership, name in the custom context,
    // the custom type, the supported-version floor, then the filter itself.
    if change.responds(to: NSSelectorFromString("setParentOwnerID:")),
       let oid = account.perform(NSSelectorFromString("objectID"))?.takeUnretainedValue() as? NSObject {
        _ = change.perform(NSSelectorFromString("setParentOwnerID:"), with: oid)
    }
    if accountChange.responds(to: NSSelectorFromString("addSmartListChangeItem:")) {
        _ = accountChange.perform(NSSelectorFromString("addSmartListChangeItem:"), with: change)
    }
    if let custom = change.perform(NSSelectorFromString("customContext"))?.takeUnretainedValue() as? NSObject,
       custom.responds(to: NSSelectorFromString("setName:")) {
        _ = custom.perform(NSSelectorFromString("setName:"), with: name as NSString)
    }
    _ = change.perform(NSSelectorFromString("setValue:forKey:"), with: NSNumber(value: 20220430), with: "minimumSupportedVersion")
    _ = change.perform(NSSelectorFromString("setValue:forKey:"), with: NSNumber(value: 20220430), with: "effectiveMinimumSupportedVersion")
    guard change.responds(to: NSSelectorFromString("setSmartListType:")) else { fail("smart lists are not available on this Mac") }
    _ = change.perform(NSSelectorFromString("setSmartListType:"), with: "com.apple.reminders.smartlist.custom" as NSString)
    guard change.responds(to: NSSelectorFromString("setFilterData:")) else { fail("smart list filters are not available on this Mac") }
    _ = change.perform(NSSelectorFromString("setFilterData:"), with: filterData as NSData)
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not create the smart list: \(saveErr?.localizedDescription ?? "the save failed")") }
    guard let newID = remUUIDString(change) else { fail("the smart list was saved but its id could not be read back") }
    printJSON(["id": newID, "name": name, "filter": String(data: filterData, encoding: .utf8) ?? ""])

case "reminder_smart_list_delete":
    ensureAccess()
    guard let id = args["id"] as? String, !id.isEmpty else { fail("id is required") }
    guard let remStoreObj = makeREMStore(),
          let oid = remObjectID(entity: "REMCDSmartList", uuid: bareId(id)) else {
        fail("smart lists are not available: the private ReminderKit bridge could not run on this Mac")
    }
    var err: NSError?
    guard let smartList = remCallWithError(remStoreObj, "fetchCustomSmartListWithObjectID:error:", oid as AnyObject, &err) as? NSObject else {
        fail("smart list not found (-1728): \(err?.localizedDescription ?? "no custom smart list has that id")")
    }
    let account = (smartList.perform(NSSelectorFromString("account"))?.takeUnretainedValue() as? NSObject) ?? fetchWritableAccount(remStoreObj)
    guard let account = account, let saveReq = makeREMSaveRequest(remStoreObj),
          let accountChange = saveReq.perform(NSSelectorFromString("updateAccount:"), with: account)?.takeUnretainedValue() as? NSObject,
          let change = saveReq.perform(NSSelectorFromString("updateSmartList:"), with: smartList)?.takeUnretainedValue() as? NSObject,
          change.responds(to: NSSelectorFromString("removeFromParentWithAccountChangeItem:")) else {
        fail("smart lists are not available: the private ReminderKit bridge could not run on this Mac")
    }
    _ = change.perform(NSSelectorFromString("removeFromParentWithAccountChangeItem:"), with: accountChange)
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not delete the smart list: \(saveErr?.localizedDescription ?? "the save failed")") }
    printJSON(["deleted": true, "id": bareId(id)])

case "reminder_templates":
    ensureAccess()
    guard let templates = storeTemplates() else {
        fail("templates are not available: Reminders' store could not be read on this Mac")
    }
    printJSON(["templates": templates])

case "reminder_template_create":
    ensureAccess()
    guard let name = (args["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !name.isEmpty else { fail("name is required") }
    let list = findList(id: args["list_id"] as? String, name: args["list"] as? String)
    guard let remStoreObj = makeREMStore(), let (saveReq, accountChange, _) = makeAccountSave(remStoreObj),
          let listOID = remObjectID(entity: "REMCDList", uuid: list.calendarIdentifier),
          let configCls = objc_getClass("REMTemplateConfiguration") as? AnyClass,
          let uninit = (configCls as AnyObject).perform(NSSelectorFromString("alloc"))?.takeUnretainedValue() as? NSObject else {
        fail("templates are not available: the private ReminderKit bridge could not run on this Mac")
    }
    let initSel = NSSelectorFromString("initWithSourceListID:shouldSaveCompleted:")
    guard let method = class_getInstanceMethod(configCls, initSel) else { fail("templates are not available on this Mac") }
    typealias ConfigInit = @convention(c) (AnyObject, Selector, AnyObject?, Bool) -> AnyObject?
    let includeCompleted = (args["include_completed"] as? Bool) == true
    guard let config = unsafeBitCast(method_getImplementation(method), to: ConfigInit.self)(uninit, initSel, listOID as AnyObject, includeCompleted) as? NSObject,
          let change = remCall3(saveReq, "addTemplateWithName:configuration:toAccountChangeItem:", name as NSString, config, accountChange) as? NSObject else {
        fail("templates are not available: the private ReminderKit bridge could not run on this Mac")
    }
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not create the template: \(saveErr?.localizedDescription ?? "the save failed")") }
    guard let newID = remUUIDString(change) else { fail("the template was saved but its id could not be read back") }
    printJSON(["id": newID, "name": name, "source_list": list.title, "source_list_id": list.calendarIdentifier, "include_completed": includeCompleted])

case "reminder_template_apply":
    ensureAccess()
    guard let id = args["id"] as? String, !id.isEmpty else { fail("id is required") }
    guard let remStoreObj = makeREMStore(),
          let oid = remObjectID(entity: "REMCDTemplate", uuid: bareId(id)) else {
        fail("templates are not available: the private ReminderKit bridge could not run on this Mac")
    }
    var err: NSError?
    guard let templateObj = remCallWithError(remStoreObj, "fetchTemplateWithObjectID:error:", oid as AnyObject, &err) as? NSObject else {
        fail("template not found (-1728): \(err?.localizedDescription ?? "no template has that id")")
    }
    guard let (saveReq, accountChange, _) = makeAccountSave(remStoreObj),
          let change = remCall2(saveReq, "addListUsingTemplate:toAccountChangeItem:", templateObj, accountChange) as? NSObject else {
        fail("templates are not available: the private ReminderKit bridge could not run on this Mac")
    }
    if let name = (args["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !name.isEmpty,
       change.responds(to: NSSelectorFromString("setName:")) {
        _ = change.perform(NSSelectorFromString("setName:"), with: name as NSString)
    }
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not create the list from the template: \(saveErr?.localizedDescription ?? "the save failed")") }
    guard let newID = remUUIDString(change) else { fail("the list was created but its id could not be read back") }
    printJSON(["id": newID, "template_id": bareId(id)])

case "reminder_template_delete":
    ensureAccess()
    guard let id = args["id"] as? String, !id.isEmpty else { fail("id is required") }
    guard let remStoreObj = makeREMStore(),
          let oid = remObjectID(entity: "REMCDTemplate", uuid: bareId(id)) else {
        fail("templates are not available: the private ReminderKit bridge could not run on this Mac")
    }
    var err: NSError?
    guard let templateObj = remCallWithError(remStoreObj, "fetchTemplateWithObjectID:error:", oid as AnyObject, &err) as? NSObject else {
        fail("template not found (-1728): \(err?.localizedDescription ?? "no template has that id")")
    }
    guard let saveReq = makeREMSaveRequest(remStoreObj),
          let change = saveReq.perform(NSSelectorFromString("updateTemplate:"), with: templateObj)?.takeUnretainedValue() as? NSObject,
          change.responds(to: NSSelectorFromString("removeFromParentAccount")) else {
        fail("templates are not available: the private ReminderKit bridge could not run on this Mac")
    }
    _ = change.perform(NSSelectorFromString("removeFromParentAccount"))
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not delete the template: \(saveErr?.localizedDescription ?? "the save failed")") }
    printJSON(["deleted": true, "id": bareId(id)])

case "reminder_attachments":
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    let r = findReminder(id: id)
    guard let attachments = storeAttachments(reminderUUID: bareId(r.calendarItemIdentifier)) else {
        fail("attachments are not available: Reminders' store could not be read on this Mac")
    }
    printJSON(["id": bareId(r.calendarItemIdentifier), "attachments": attachments])

case "reminder_attachment_add_image":
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    // The length is refused on the base64 string itself, before decoding (the encoded form of the largest allowed image).
    guard let b64 = args["image_base64"] as? String, b64.count <= (5 * 1024 * 1024 / 3 + 2) * 4, let data = Data(base64Encoded: b64), !data.isEmpty else { fail("image_base64 must be the base64 of an image file of at most 5 MB") }
    guard data.count <= 5 * 1024 * 1024 else { fail("the image is over 5 MB") }
    // The image's real dimensions, from the image itself: ReminderKit wants them with the file, and a wrong
    // size would be stored as the attachment's size. Anything ImageIO cannot read is not an image we can add.
    guard let source = CGImageSourceCreateWithData(data as CFData, nil),
          let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
          let width = props[kCGImagePropertyPixelWidth] as? Int, let height = props[kCGImagePropertyPixelHeight] as? Int,
          width > 0, height > 0 else { fail("that data is not a readable image") }
    let filename = (args["filename"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "image.png"
    let safeName = filename.replacingOccurrences(of: "/", with: "_")
    guard safeName != "." && safeName != ".." else { fail("the file name is not usable") }   // a dot name would stage outside the private directory
    // Staged under exactly the requested name, inside a private subdirectory: the store keeps the
    // source file's name as the attachment's filename (verified against the real store), so a staging
    // name with a unique prefix would become the name the app shows for the attachment.
    let stageDir = FileManager.default.temporaryDirectory.appendingPathComponent("icloud-reminder-image-\(UUID().uuidString)")
    let tmp = stageDir.appendingPathComponent(safeName)
    defer { try? FileManager.default.removeItem(at: stageDir) }
    do {
        try FileManager.default.createDirectory(at: stageDir, withIntermediateDirectories: true)
        try data.write(to: tmp)
    } catch { fail("the image could not be staged on this Mac") }
    let r = findReminder(id: id)
    // The attachments the reminder already has, so the save below can be confirmed against the store.
    let attachmentsBefore = storeAttachments(reminderUUID: bareId(r.calendarItemIdentifier))
    guard let (saveReq, change, _) = reminderChange(r),
          let context = change.perform(NSSelectorFromString("attachmentContext"))?.takeUnretainedValue() as? NSObject else {
        fail("image attachments are not available: the private ReminderKit bridge could not run on this Mac")
    }
    let sel = NSSelectorFromString("addImageAttachmentWithURL:width:height:error:")
    guard context.responds(to: sel), let method = class_getInstanceMethod(type(of: context), sel) else {
        fail("image attachments are not available on this Mac")
    }
    typealias AddImage = @convention(c) (AnyObject, Selector, AnyObject, UInt, UInt, UnsafeMutablePointer<NSError?>) -> AnyObject?
    var addErr: NSError?
    guard unsafeBitCast(method_getImplementation(method), to: AddImage.self)(context, sel, tmp as NSURL, UInt(width), UInt(height), &addErr) != nil else {
        fail("could not add the image: \(addErr?.localizedDescription ?? "ReminderKit refused it")")
    }
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not save the attachment: \(saveErr?.localizedDescription ?? "the save failed")") }
    // Confirm the save in the store before reporting success. A save that reports no error is not
    // proof the attachment landed — this feature's read was pointed at the wrong table for a whole
    // build, and nothing could tell. The new attachment must appear in the store read (a fresh row:
    // a name the reminder did not have, or another copy of the staged name) within a short wait for
    // the store to settle. When the store could not be read beforehand the check cannot run and the
    // save stands as the bridge reported it.
    if let before = attachmentsBefore {
        let beforeNames = before.map { $0["filename"] as? String ?? "" }
        var confirmed = false
        for _ in 0..<10 where !confirmed {
            if let now = storeAttachments(reminderUUID: bareId(r.calendarItemIdentifier)), now.count > before.count {
                let nowNames = now.map { $0["filename"] as? String ?? "" }
                confirmed = nowNames.contains { !beforeNames.contains($0) }
                    || nowNames.filter { $0 == safeName }.count > beforeNames.filter { $0 == safeName }.count
            }
            if !confirmed { Thread.sleep(forTimeInterval: 0.2) }
        }
        guard confirmed else { fail("the attachment save reported success but the attachment could not be found in Reminders' store afterwards") }
    }
    printJSON(["id": bareId(r.calendarItemIdentifier), "filename": safeName, "width": width, "height": height, "bytes": data.count])

case "reminder_attachment_add_file":
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    // The length is refused on the base64 string itself, before decoding (the encoded form of the largest allowed file).
    guard let b64 = args["file_base64"] as? String, b64.count <= (5 * 1024 * 1024 / 3 + 2) * 4, let data = Data(base64Encoded: b64), !data.isEmpty else { fail("file_base64 must be the base64 of a file of at most 5 MB") }
    guard data.count <= 5 * 1024 * 1024 else { fail("the file is over 5 MB") }
    guard let filename = (args["filename"] as? String).flatMap({ $0.isEmpty ? nil : $0 }) else { fail("filename is required") }
    let safeName = filename.replacingOccurrences(of: "/", with: "_")
    guard safeName != "." && safeName != ".." else { fail("the file name is not usable") }   // a dot name would stage outside the private directory
    // The name must carry its extension: ReminderKit types the attachment from the staged file's name
    // (verified against the real store on 2026-12-09: a .pdf is stored as com.adobe.pdf, a .txt as
    // public.plain-text, a .zip as public.zip-archive), so an extensionless name would store the file
    // untyped rather than as the document it is.
    guard (safeName as NSString).pathExtension != "" else { fail("the file name needs its extension (for example report.pdf), so Reminders can type the file") }
    // Staged under exactly the requested name, inside a private subdirectory, for the same reason as
    // the image add: the store keeps the source file's name as the attachment's filename.
    let stageDir = FileManager.default.temporaryDirectory.appendingPathComponent("icloud-reminder-file-\(UUID().uuidString)")
    let tmp = stageDir.appendingPathComponent(safeName)
    defer { try? FileManager.default.removeItem(at: stageDir) }
    do {
        try FileManager.default.createDirectory(at: stageDir, withIntermediateDirectories: true)
        try data.write(to: tmp)
    } catch { fail("the file could not be staged on this Mac") }
    let r = findReminder(id: id)
    // The attachments the reminder already has, so the save below can be confirmed against the store.
    let attachmentsBefore = storeAttachments(reminderUUID: bareId(r.calendarItemIdentifier))
    guard let (saveReq, change, _) = reminderChange(r),
          let context = change.perform(NSSelectorFromString("attachmentContext"))?.takeUnretainedValue() as? NSObject else {
        fail("file attachments are not available: the private ReminderKit bridge could not run on this Mac")
    }
    let sel = NSSelectorFromString("addFileAttachmentWithURL:error:")
    guard context.responds(to: sel), let method = class_getInstanceMethod(type(of: context), sel) else {
        fail("file attachments are not available on this Mac")
    }
    // The runtime's own type encoding for this call is @32@0:8@16^@24: it returns the REMFileAttachment
    // it created and reports failure through the error out-parameter. Verified live on 2026-12-09: a
    // PDF, a text file and a zip each landed as a REMCDFileAttachment row (filename kept, typed from the
    // extension) with the bytes in the account's Files folder, and read back from a fresh process.
    typealias AddFile = @convention(c) (AnyObject, Selector, AnyObject, UnsafeMutablePointer<NSError?>) -> AnyObject?
    var addErr: NSError?
    guard unsafeBitCast(method_getImplementation(method), to: AddFile.self)(context, sel, tmp as NSURL, &addErr) != nil else {
        fail("could not add the file: \(addErr?.localizedDescription ?? "ReminderKit refused it")")
    }
    var saveErr: NSError?
    guard remSave(saveReq, &saveErr) else { fail("could not save the attachment: \(saveErr?.localizedDescription ?? "the save failed")") }
    // Confirm the save in the store before reporting success, exactly like the image add: the new
    // attachment must appear in the store read within a short wait for the store to settle. When the
    // store could not be read beforehand the check cannot run and the save stands as reported.
    if let before = attachmentsBefore {
        let beforeNames = before.map { $0["filename"] as? String ?? "" }
        var confirmed = false
        for _ in 0..<10 where !confirmed {
            if let now = storeAttachments(reminderUUID: bareId(r.calendarItemIdentifier)), now.count > before.count {
                let nowNames = now.map { $0["filename"] as? String ?? "" }
                confirmed = nowNames.contains { !beforeNames.contains($0) }
                    || nowNames.filter { $0 == safeName }.count > beforeNames.filter { $0 == safeName }.count
            }
            if !confirmed { Thread.sleep(forTimeInterval: 0.2) }
        }
        guard confirmed else { fail("the attachment save reported success but the attachment could not be found in Reminders' store afterwards") }
    }
    printJSON(["id": bareId(r.calendarItemIdentifier), "filename": safeName, "bytes": data.count])

case "reminder_url_attachment":
    // Diagnostic only (not exposed by the server): reads the REMURLAttachment directly, so a test can tell the
    // app-visible URL apart from EKCalendarItem.url. Run the binary directly on the Mac for this.
    ensureAccess()
    guard let id = args["id"] as? String else { fail("id is required") }
    let r = findReminder(id: id)
    printJSON(["id": bareId(r.calendarItemIdentifier), "title": r.title ?? "",
               "url_attachment": jsonOrNull(readURLAttachment(from: r)),
               "url": jsonOrNull(r.url?.absoluteString), "bridge": reminderKitLoaded])

default:
    fail("unknown operation \(op)")
}
