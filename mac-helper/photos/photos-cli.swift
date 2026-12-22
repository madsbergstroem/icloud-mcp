// Apple Photos for icloud-mac-helper: search, albums, metadata and image data through PhotoKit, plus the write
// operations (favorite, create album, add/remove from an album, trash) that the server only ever asks for when its
// Photos write tools are registered — ENABLE_PHOTOS_WRITE, off by default, so a standard install never sends them.
// Built on the Mac by install.sh (never shipped compiled) and ad-hoc signed, with an embedded Info.plist whose usage
// string is what makes macOS show the Photos permission prompt at all (the same pattern as the Reminders program).
//
// Contract: `photos-cli <op> '<json args>'`. Exit 0 with one JSON value on stdout; nonzero exit with a plain-text message
// on stderr. The read operations only ever fetch; the write operations change exactly the one photo or album named.
//
// What PhotoKit does NOT expose on macOS, so this program refuses rather than guesses:
// - People's names. Faces and people live in the Photos app's own data; no public PhotoKit API returns them, so a
//   `person` filter fails with that explanation instead of returning wrong results.
// - Keywords/tags an owner typed in Photos. Same reason: not part of the public asset model. `keyword` here matches
//   the file name, which is where screenshot and camera names carry their text.
// Place search works from each photo's recorded coordinates, reverse-geocoded on this Mac and matched by name.
import Foundation
import AppKit
import Photos
import CoreLocation
import ImageIO
import UniformTypeIdentifiers

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

func printJSON(_ value: Any) {
    guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]) else { fail("could not encode the result") }
    FileHandle.standardOutput.write(data)
}

guard CommandLine.arguments.count >= 3 else { fail("usage: photos-cli <op> '<json args>'") }
let op = CommandLine.arguments[1]
guard let argData = CommandLine.arguments[2].data(using: .utf8),
      let args = (try? JSONSerialization.jsonObject(with: argData)) as? [String: Any] else { fail("arguments must be a JSON object") }

func pump(_ seconds: Double, _ done: () -> Bool) -> Bool {
    let end = Date().addingTimeInterval(seconds)
    while !done() && Date() < end { RunLoop.main.run(until: Date().addingTimeInterval(0.05)) }
    return done()
}

// MARK: - Permission

func requirePhotosAccess() {
    let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
    if status == .authorized || status == .limited { return }
    if status == .notDetermined {
        var newStatus: PHAuthorizationStatus? = nil
        PHPhotoLibrary.requestAuthorization(for: .readWrite) { newStatus = $0 }
        _ = pump(120, { newStatus != nil })
        if newStatus == .authorized || newStatus == .limited { return }
    }
    fail("Photos access is not granted to \"iCloud Mac Helper (Photos)\". Open System Settings > Privacy & Security > Photos and enable it, then try again.")
}

// MARK: - Dates

let isoOut: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    return f
}()

func parseDate(_ value: Any?) -> Date? {
    guard let text = value as? String, !text.isEmpty else { return nil }
    if let d = isoOut.date(from: text) { return d }
    let day = DateFormatter()
    day.dateFormat = "yyyy-MM-dd"
    day.timeZone = TimeZone.current
    return day.date(from: text)
}

// MARK: - Asset fields

func filename(of asset: PHAsset) -> String {
    PHAssetResource.assetResources(for: asset).first?.originalFilename ?? ""
}

/// The original file's size in bytes, when PhotoKit reports one. PHAssetResource has no public fileSize property; the
/// value is read defensively (NSNumber or Int), and a missing or malformed value simply means "unknown" — callers omit
/// the field or fall back to measuring the data itself, never a guess.
func resourceSize(_ resource: PHAssetResource) -> Int? {
    let raw = resource.value(forKey: "fileSize")
    if let n = raw as? NSNumber { return n.intValue }
    if let i = raw as? Int { return i }
    return nil
}

func mediaTypeName(_ asset: PHAsset) -> String {
    switch asset.mediaType {
    case .image: return "image"
    case .video: return "video"
    case .audio: return "audio"
    default: return "unknown"
    }
}

func subtypeNames(_ asset: PHAsset) -> [String] {
    var out: [String] = []
    let st = asset.mediaSubtypes
    if st.contains(.photoScreenshot) { out.append("screenshot") }
    if st.contains(.photoPanorama) { out.append("panorama") }
    if st.contains(.photoLive) { out.append("live") }
    if st.contains(.photoDepthEffect) { out.append("portrait") }
    if st.contains(.videoTimelapse) { out.append("timelapse") }
    if st.contains(.videoHighFrameRate) { out.append("slow_motion") }
    if st.contains(.videoScreenRecording) { out.append("screen_recording") }
    return out
}

var geocodeCache: [String: String] = [:]

func placeName(for location: CLLocation) -> String? {
    let key = String(format: "%.3f,%.3f", location.coordinate.latitude, location.coordinate.longitude)
    if let hit = geocodeCache[key] { return hit.isEmpty ? nil : hit }
    var name: String? = nil, done = false
    CLGeocoder().reverseGeocodeLocation(location) { marks, _ in
        if let m = marks?.first {
            name = [m.name, m.locality, m.administrativeArea, m.country].compactMap { $0 }.first
            if let n = m.name, let l = m.locality, n != l { name = "\(n), \(l)" }
        }
        done = true
    }
    _ = pump(15, { done })
    geocodeCache[key] = name ?? ""
    return name
}

func assetJSON(_ asset: PHAsset, withPlace: Bool) -> [String: Any] {
    var out: [String: Any] = [
        "id": asset.localIdentifier,
        "filename": filename(of: asset),
        "media_type": mediaTypeName(asset),
        "created": isoOut.string(from: asset.creationDate ?? asset.modificationDate ?? Date(timeIntervalSince1970: 0)),
        "width": asset.pixelWidth,
        "height": asset.pixelHeight,
        "favorite": asset.isFavorite,
        "hidden": asset.isHidden,
    ]
    if let m = asset.modificationDate { out["modified"] = isoOut.string(from: m) }
    let subs = subtypeNames(asset)
    if !subs.isEmpty { out["subtypes"] = subs }
    if asset.mediaType == .video || asset.mediaType == .audio { out["duration_seconds"] = (asset.duration * 10).rounded() / 10 }
    if let loc = asset.location {
        var place: [String: Any] = ["latitude": loc.coordinate.latitude, "longitude": loc.coordinate.longitude]
        if withPlace, let name = placeName(for: loc) { place["name"] = name }
        out["location"] = place
    }
    return out
}

func fetchAsset(_ id: String) -> PHAsset {
    let found = PHAsset.fetchAssets(withLocalIdentifiers: [id], options: nil)
    guard found.count == 1, let asset = found.firstObject else { fail("no photo with id \(id) was found") }
    return asset
}

func fetchAlbum(_ id: String) -> PHAssetCollection {
    let found = PHAssetCollection.fetchAssetCollections(withLocalIdentifiers: [id], options: nil)
    guard found.count == 1, let album = found.firstObject else { fail("no album with id \(id) was found") }
    return album
}

/// Run one PhotoKit change and wait for it: the write operations below are the only places this program changes
/// anything, each behind its own server-registered tool (ENABLE_PHOTOS_WRITE on the server, off by default).
func perform(_ changes: @escaping () -> Void) {
    var done = false, failure: Error? = nil
    PHPhotoLibrary.shared().performChanges(changes) { ok, error in
        if !ok { failure = error }
        done = true
    }
    guard pump(60, { done }) else { fail("Photos did not finish the change within 60 seconds") }
    if let failure = failure { fail("Photos refused the change: \(failure.localizedDescription)") }
}

// MARK: - Operations

func doSearch() {
    if let person = args["person"] as? String, !person.isEmpty {
        fail("searching by person is not possible: PhotoKit on macOS does not expose people's names to any program (they exist only inside the Photos app), so this would return wrong results. Search by date, place or file name instead.")
    }
    let after = parseDate(args["after"])
    let before = parseDate(args["before"])
    let keyword = (args["keyword"] as? String)?.lowercased()
    let place = (args["place"] as? String)?.lowercased()
    let media = args["media_type"] as? String
    let favoritesOnly = (args["favorites_only"] as? Bool) ?? false
    let limit = max(1, min((args["limit"] as? Int) ?? 20, 200))

    let options = PHFetchOptions()
    options.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
    var predicates: [NSPredicate] = []
    if let after = after { predicates.append(NSPredicate(format: "creationDate >= %@", after as NSDate)) }
    if let before = before { predicates.append(NSPredicate(format: "creationDate <= %@", before as NSDate)) }
    if media == "image" { predicates.append(NSPredicate(format: "mediaType == %d", PHAssetMediaType.image.rawValue)) }
    if media == "video" { predicates.append(NSPredicate(format: "mediaType == %d", PHAssetMediaType.video.rawValue)) }
    if favoritesOnly { predicates.append(NSPredicate(format: "favorite == YES")) }
    if !predicates.isEmpty { options.predicate = NSCompoundPredicate(andPredicateWithSubpredicates: predicates) }

    var assets: [PHAsset] = []
    if let albumId = args["album_id"] as? String, !albumId.isEmpty {
        let cols = PHAssetCollection.fetchAssetCollections(withLocalIdentifiers: [albumId], options: nil)
        guard cols.count == 1, let album = cols.firstObject else { fail("no album with id \(albumId) was found") }
        PHAsset.fetchAssets(in: album, options: options).enumerateObjects { a, _, _ in assets.append(a) }
    } else {
        PHAsset.fetchAssets(with: options).enumerateObjects { a, _, _ in assets.append(a) }
    }

    var matched: [[String: Any]] = []
    var total = 0
    var geocoded = 0
    for asset in assets {
        if let keyword = keyword, !keyword.isEmpty {
            if !filename(of: asset).lowercased().contains(keyword) { continue }
        }
        if let place = place, !place.isEmpty {
            guard let loc = asset.location else { continue }
            if geocoded >= 300 { continue }        // reverse geocoding is a network call per place; a place search scans at most 300 located photos
            geocoded += 1
            guard let name = placeName(for: loc)?.lowercased(), name.contains(place) else { continue }
        }
        total += 1
        if matched.count < limit { matched.append(assetJSON(asset, withPlace: place != nil)) }
    }
    printJSON(["photos": matched, "total_matched": total, "returned": matched.count])
}

func smartAlbumName(_ subtype: PHAssetCollectionSubtype) -> String {
    switch subtype {
    case .smartAlbumFavorites: return "Favorites"
    case .smartAlbumRecentlyAdded: return "Recently Added"
    case .smartAlbumVideos: return "Videos"
    case .smartAlbumScreenshots: return "Screenshots"
    case .smartAlbumSelfPortraits: return "Selfies"
    case .smartAlbumPanoramas: return "Panoramas"
    case .smartAlbumLivePhotos: return "Live Photos"
    case .smartAlbumDepthEffect: return "Portrait"
    case .smartAlbumLongExposures: return "Long Exposure"
    case .smartAlbumAnimated: return "Animated"
    case .smartAlbumUnableToUpload: return "Unable to Upload"
    case .smartAlbumScreenRecordings: return "Screen Recordings"
    case .smartAlbumRAW: return "RAW"
    case .smartAlbumAllHidden: return "Hidden"
    case .smartAlbumGeneric: return "Smart album"
    case .smartAlbumUserLibrary: return "Library"
    case .albumRegular: return "Album"
    default: return "Album"
    }
}

func doAlbums() {
    var out: [[String: Any]] = []
    func add(_ result: PHFetchResult<PHAssetCollection>, kind: String) {
        result.enumerateObjects { album, _, _ in
            let count = PHAsset.fetchAssets(in: album, options: nil).count
            out.append(["id": album.localIdentifier, "title": album.localizedTitle ?? "", "kind": kind,
                        "subtype": smartAlbumName(album.assetCollectionSubtype), "count": count])
        }
    }
    add(PHAssetCollection.fetchAssetCollections(with: .album, subtype: .any, options: nil), kind: "album")
    add(PHAssetCollection.fetchAssetCollections(with: .smartAlbum, subtype: .any, options: nil), kind: "smart_album")
    let lists = PHCollectionList.fetchTopLevelUserCollections(with: nil)
    lists.enumerateObjects { list, _, _ in
        guard let folder = list as? PHCollectionList else { return }
        out.append(["id": folder.localIdentifier, "title": folder.localizedTitle ?? "", "kind": "folder", "subtype": "Folder", "count": PHCollection.fetchCollections(in: folder, options: nil).count])
    }
    printJSON(["albums": out])
}

func doMetadata() {
    guard let id = args["id"] as? String, !id.isEmpty else { fail("id is required") }
    let asset = fetchAsset(id)
    var out = assetJSON(asset, withPlace: true)
    var albums: [String] = []
    PHAssetCollection.fetchAssetCollectionsContaining(asset, with: .album, options: nil).enumerateObjects { a, _, _ in
        if let t = a.localizedTitle { albums.append(t) }
    }
    if !albums.isEmpty { out["albums"] = albums }
    if let resource = PHAssetResource.assetResources(for: asset).first {
        out["file_type"] = resource.uniformTypeIdentifier
        if let size = resourceSize(resource) { out["file_bytes"] = size }
    }
    printJSON(out)
}

func doData() {
    guard let id = args["id"] as? String, !id.isEmpty else { fail("id is required") }
    let size = (args["size"] as? String) ?? "full"
    let maxBytes = max(1024, min((args["max_bytes"] as? Int) ?? 7_340_032, 7_340_032))
    let asset = fetchAsset(id)
    let manager = PHImageManager.default()

    if size == "preview" {
        // Ask PhotoKit for a rendition at the preview size: loading the whole original just to
        // thumbnail it here would hold a large RAW file in memory in full for a 1024-pixel result.
        let opts = PHImageRequestOptions()
        opts.version = .current
        opts.isNetworkAccessAllowed = true
        opts.deliveryMode = .highQualityFormat
        opts.resizeMode = .exact
        var image: NSImage? = nil, done = false
        manager.requestImage(for: asset, targetSize: CGSize(width: 1024, height: 1024), contentMode: .aspectFit, options: opts) { img, _ in image = img; done = true }
        guard pump(90, { done }), let nsImage = image,
              let thumb = nsImage.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
            fail("Photos did not return a preview of this photo within 90 seconds (it may still be downloading from iCloud)")
        }
        let data = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else { fail("could not encode the preview") }
        CGImageDestinationAddImage(dest, thumb, [kCGImageDestinationLossyCompressionQuality: 0.85] as CFDictionary)
        guard CGImageDestinationFinalize(dest) else { fail("could not encode the preview") }
        if data.length > maxBytes { fail("even the preview is \(data.length) bytes, over the \(maxBytes)-byte limit") }
        printJSON(["id": asset.localIdentifier, "filename": filename(of: asset), "content_type": "image/jpeg",
                   "bytes": data.length, "content_base64": data.base64EncodedString()])
        return
    }

    // Refuse an oversized original BEFORE asking Photos for its data: when the size is known, nothing is downloaded.
    if let resource = PHAssetResource.assetResources(for: asset).first, let known = resourceSize(resource), known > maxBytes {
        fail("this photo is \(known) bytes, over the \(maxBytes)-byte limit; ask for size \"preview\" for a smaller rendition, or raise max_bytes up to 7340032")
    }
    guard let resource = PHAssetResource.assetResources(for: asset).first else { fail("this photo has no file Photos can read") }
    let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("icloud-photos-\(UUID().uuidString)")
    FileManager.default.createFile(atPath: tmp.path, contents: nil)
    guard let handle = try? FileHandle(forWritingTo: tmp) else { fail("could not stage this photo on this Mac") }
    defer { try? handle.close(); try? FileManager.default.removeItem(at: tmp) }
    let ropts = PHAssetResourceRequestOptions()
    ropts.isNetworkAccessAllowed = true
    var received = 0, finished = false, over = false
    var loadError: Error? = nil
    let requestID = PHAssetResourceManager.default().requestData(for: resource, options: ropts, dataReceivedHandler: { chunk in
        received += chunk.count
        if received > maxBytes { over = true; return }
        handle.write(chunk)
    }, completionHandler: { error in loadError = error; finished = true })
    guard pump(90, { finished || over }) else {
        PHAssetResourceManager.default().cancelDataRequest(requestID)
        fail("Photos did not return this photo's data within 90 seconds (it may still be downloading from iCloud)")
    }
    if over {
        PHAssetResourceManager.default().cancelDataRequest(requestID)
        fail("this photo is over the \(maxBytes)-byte limit; ask for size \"preview\" for a smaller rendition, or raise max_bytes up to 7340032")
    }
    if let loadError { fail("Photos could not read this photo: \(loadError.localizedDescription)") }
    guard finished, let data = try? Data(contentsOf: tmp) else { fail("could not read the staged photo") }
    let uti = PHAssetResource.assetResources(for: asset).first?.uniformTypeIdentifier ?? "public.image"
    let type = UTType(uti)
    printJSON(["id": asset.localIdentifier, "filename": filename(of: asset),
               "content_type": type?.preferredMIMEType ?? "application/octet-stream",
               "bytes": data.count, "content_base64": data.base64EncodedString()])
}

// MARK: - Write operations (only ever invoked under the server's ENABLE_PHOTOS_WRITE, off by default)

func doSetFavorite() {
    guard let id = args["id"] as? String, !id.isEmpty else { fail("id is required") }
    guard let favorite = args["favorite"] as? Bool else { fail("favorite is required") }
    let asset = fetchAsset(id)
    perform { PHAssetChangeRequest(for: asset).isFavorite = favorite }
    printJSON(["id": asset.localIdentifier, "favorite": favorite])
}

func doCreateAlbum() {
    guard let title = (args["title"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty else { fail("title is required") }
    var createdId: String? = nil
    perform {
        let request = PHAssetCollectionChangeRequest.creationRequestForAssetCollection(withTitle: title)
        createdId = request.placeholderForCreatedAssetCollection.localIdentifier
    }
    guard let createdId = createdId else { fail("Photos did not return the new album") }
    printJSON(["created": true, "id": createdId, "title": title])
}

func doAlbumAdd() { albumMembership(add: true) }
func doAlbumRemove() { albumMembership(add: false) }

func albumMembership(add: Bool) {
    guard let albumId = args["album_id"] as? String, !albumId.isEmpty else { fail("album_id is required") }
    guard let id = args["id"] as? String, !id.isEmpty else { fail("id is required") }
    let album = fetchAlbum(albumId)
    let operation: PHCollectionEditOperation = add ? .addContent : .removeContent
    guard album.canPerform(operation) else {
        fail("the album \"\(album.localizedTitle ?? "")\" cannot be changed (only the owner's own albums can)")
    }
    let asset = fetchAsset(id)
    perform {
        guard let request = PHAssetCollectionChangeRequest(for: album) else { return }
        if add { request.addAssets([asset] as NSArray) } else { request.removeAssets([asset] as NSArray) }
    }
    printJSON(["album_id": album.localIdentifier, "id": asset.localIdentifier, "added": add, "removed": !add])
}

func doTrash() {
    guard let id = args["id"] as? String, !id.isEmpty else { fail("id is required") }
    let asset = fetchAsset(id)
    let name = filename(of: asset)
    perform { PHAssetChangeRequest.deleteAssets([asset] as NSArray) }
    printJSON(["trashed": true, "id": id, "filename": name])
}

// The person refusal is answered before the permission check: it needs no library access, and its explanation is the
// whole answer, so it should reach the caller even on a Mac where Photos access has not been granted yet.
if op == "photos_search", let person = args["person"] as? String, !person.isEmpty {
    fail("searching by person is not possible: PhotoKit on macOS does not expose people's names to any program (they exist only inside the Photos app), so this would return wrong results. Search by date, place or file name instead.")
}
if op == "photos_status" {
    let status: String
    switch PHPhotoLibrary.authorizationStatus(for: .readWrite) {
    case .authorized: status = "authorized"
    case .limited: status = "limited"
    case .denied: status = "denied"
    case .restricted: status = "restricted"
    default: status = "notDetermined"
    }
    printJSON(["authorization": status])
    exit(0)
}
requirePhotosAccess()
switch op {
case "photos_search": doSearch()
case "photos_albums": doAlbums()
case "photos_metadata": doMetadata()
case "photos_data": doData()
case "photos_set_favorite": doSetFavorite()
case "photos_create_album": doCreateAlbum()
case "photos_album_add": doAlbumAdd()
case "photos_album_remove": doAlbumRemove()
case "photos_trash": doTrash()
default: fail("unknown operation \(op)")
}
