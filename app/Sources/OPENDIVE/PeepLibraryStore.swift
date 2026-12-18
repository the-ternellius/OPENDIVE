import Foundation
import ImageIO
import SQLite3
import UniformTypeIdentifiers

enum PeepLibraryError: LocalizedError {
    case storage, image, tooLarge, badURL, unavailable, busy, invalidText

    var errorDescription: String? {
        switch self {
        case .storage: return "Couldn’t read or save your library. Check storage and file permissions."
        case .image: return "Can’t read this image. Try a JPEG, PNG, GIF, WebP or HEIC file."
        case .tooLarge: return "That file is too large. Choose a smaller image."
        case .badURL: return "This link can’t be opened. Use a public HTTPS address."
        case .unavailable: return "Search is unavailable. Try again or open the search in your browser."
        case .busy: return "The search service is busy. Please try again in a minute."
        case .invalidText: return "Add an image or enter up to 16,000 characters."
        }
    }
}

/// All outbound links, including links read from disk, pass through this gate.
/// Automatic media downloads use a separate, narrower allowlist.
enum PeepLibraryURL {
    static func checked(_ url: URL?) -> URL? {
        guard let url, url.absoluteString.utf8.count <= 4096,
              url.scheme?.lowercased() == "https", url.user == nil, url.password == nil,
              url.port == nil || url.port == 443,
              let host = url.host?.lowercased(), host.utf8.count <= 253,
              host.range(of: #"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]+$"#,
                         options: .regularExpression) != nil,
              !["localhost", "local", "internal", "home", "lan", "invalid"].contains(host.split(separator: ".").last.map(String.init) ?? "")
        else { return nil }
        return url
    }

    static func media(_ url: URL?) -> URL? {
        guard let url = checked(url), let host = url.host?.lowercased(),
              ["thumb.wikimedia.org", "upload.wikimedia.org"].contains(host),
              url.path.hasPrefix("/wikipedia/") else { return nil }
        return url
    }
}

enum PeepLibraryPhoto {
    static let maxInput = 16 * 1024 * 1024
    static let maxJPEG = 5 * 1024 * 1024

    static func readFile(_ url: URL) throws -> Data {
        guard url.isFileURL, let handle = try? FileHandle(forReadingFrom: url) else { throw PeepLibraryError.image }
        defer { try? handle.close() }
        guard let bytes = try handle.read(upToCount: maxInput + 1), bytes.count <= maxInput else {
            throw PeepLibraryError.tooLarge
        }
        return try jpeg(bytes)
    }

    /// Downsample at decode time, bake orientation into pixels and discard camera/GPS metadata.
    static func jpeg(_ input: Data, edge: Int = 2048) throws -> Data {
        guard input.count <= maxInput else { throw PeepLibraryError.tooLarge }
        let noCache = [kCGImageSourceShouldCache: false] as CFDictionary
        guard let src = CGImageSourceCreateWithData(input as CFData, noCache),
              let type = CGImageSourceGetType(src) as String?,
              ["public.jpeg", "public.png", "public.heic", "public.heif", "org.webmproject.webp", "com.compuserve.gif"].contains(type),
              let properties = CGImageSourceCopyPropertiesAtIndex(src, 0, noCache) as? [CFString: Any],
              let w = properties[kCGImagePropertyPixelWidth] as? Int,
              let h = properties[kCGImagePropertyPixelHeight] as? Int, w > 0, h > 0
        else { throw PeepLibraryError.image }
        guard w <= 20000, h <= 20000, w * h <= 52_000_000 else { throw PeepLibraryError.tooLarge }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: edge,
            kCGImageSourceShouldCacheImmediately: true
        ]
        let data = NSMutableData()
        guard let frame = CGImageSourceCreateThumbnailAtIndex(src, 0, options as CFDictionary),
              let writer = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil)
        else { throw PeepLibraryError.image }
        CGImageDestinationAddImage(writer, frame, [
            kCGImageDestinationLossyCompressionQuality: 0.88,
            kCGImageDestinationBackgroundColor: CGColor(gray: 1, alpha: 1)
        ] as CFDictionary)
        guard CGImageDestinationFinalize(writer) else { throw PeepLibraryError.image }
        guard data.length <= maxJPEG else { throw PeepLibraryError.tooLarge }
        return data as Data
    }
}

struct PeepLibraryItem: Identifiable {
    let id: String
    var text: String
    let source: URL?
    let credit: String
    let thumbnail: Data?
    let modified: Date

    var title: String {
        if text.first == "{", let file = PeepArtifact.parse(text) {
            return file.ext.uppercased() + " · " + file.summary
        }
        return text.split(whereSeparator: \.isNewline).first.map(String.init) ?? source?.host ?? "Photo"
    }
}

/// Private, local store. A picture, its caption, source and preview commit (or delete) together.
/// Keep full-sized pictures out of list queries and out of UserDefaults.
final class PeepLibraryStore {
    private var db: OpaquePointer?
    private let folder: URL

    init(folder: URL = URL.applicationSupportDirectory.appending(path: "OpenPeeP/Library", directoryHint: .isDirectory)) {
        self.folder = folder
    }

    deinit { sqlite3_close(db) }

    private func open() throws {
        if db != nil { return }
        let fm = FileManager.default
        do {
            try fm.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            guard try folder.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink != true else { throw PeepLibraryError.storage }
            try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: folder.path)
            // SQLite NOFOLLOW checks each component, including the /var → /private/var alias.
            guard let real = realpath(folder.path, nil) else { throw PeepLibraryError.storage }
            defer { free(real) }
            let file = String(cString: real) + "/Notes.sqlite3"
            guard sqlite3_open_v2(file, &db, SQLITE_OPEN_CREATE | SQLITE_OPEN_READWRITE | SQLITE_OPEN_NOFOLLOW, nil) == SQLITE_OK else {
                throw PeepLibraryError.storage
            }
            try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file)
            sqlite3_busy_timeout(db, 250)
            guard sqlite3_exec(db, """
                PRAGMA trusted_schema = OFF;
                PRAGMA secure_delete = ON;
                CREATE TABLE IF NOT EXISTS notes (
                  id TEXT PRIMARY KEY, body TEXT NOT NULL, source TEXT, credit TEXT NOT NULL,
                  photo BLOB, thumbnail BLOB, modified REAL NOT NULL
                );
                """, nil, nil, nil) == SQLITE_OK else { throw PeepLibraryError.storage }
        } catch {
            sqlite3_close(db)
            db = nil
            throw PeepLibraryError.storage
        }
    }

    private func query<T>(_ sql: String, _ read: (OpaquePointer) throws -> T) throws -> T {
        try open()
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &statement, nil) == SQLITE_OK, let statement else {
            throw PeepLibraryError.storage
        }
        defer { sqlite3_finalize(statement) }
        return try read(statement)
    }

    private static let copyBytes = unsafeBitCast(-1, to: sqlite3_destructor_type.self)

    private func bind(_ stmt: OpaquePointer, _ i: Int32, _ value: String) throws {
        guard sqlite3_bind_text(stmt, i, value, -1, Self.copyBytes) == SQLITE_OK else { throw PeepLibraryError.storage }
    }

    private func bind(_ stmt: OpaquePointer, _ i: Int32, _ value: Data) throws {
        let rc = value.withUnsafeBytes { sqlite3_bind_blob(stmt, i, $0.baseAddress, Int32($0.count), Self.copyBytes) }
        guard rc == SQLITE_OK else { throw PeepLibraryError.storage }
    }

    private func blob(_ stmt: OpaquePointer, _ column: Int32, max: Int) throws -> Data? {
        let n = Int(sqlite3_column_bytes(stmt, column))
        if n == 0 { return nil }
        guard n <= max, let raw = sqlite3_column_blob(stmt, column) else { throw PeepLibraryError.storage }
        return Data(bytes: raw, count: n)
    }

    private func write(_ stmt: OpaquePointer) throws {
        guard sqlite3_step(stmt) == SQLITE_DONE, sqlite3_changes(db) == 1 else { throw PeepLibraryError.storage }
    }

    private func validated(_ text: String, allowEmpty: Bool) throws -> String {
        let body = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard (allowEmpty || !body.isEmpty), body.count <= 16_000, !body.utf8.contains(0) else {
            throw PeepLibraryError.invalidText
        }
        return body
    }

    @discardableResult
    func insert(_ text: String, photo: Data?, source: URL?, credit: String = "") throws -> String {
        let body = try validated(text, allowEmpty: photo != nil || source != nil)
        if source != nil && PeepLibraryURL.checked(source) == nil { throw PeepLibraryError.badURL }
        let image = try photo.map { try PeepLibraryPhoto.jpeg($0) }
        let preview = try image.map { try PeepLibraryPhoto.jpeg($0, edge: 140) }
        let id = UUID().uuidString
        try query("INSERT INTO notes (id, body, source, credit, photo, thumbnail, modified) VALUES (?, ?, ?, ?, ?, ?, ?)") { stmt in
            try bind(stmt, 1, id)
            try bind(stmt, 2, body)
            if let source { try bind(stmt, 3, source.absoluteString) }
            try bind(stmt, 4, String(credit.prefix(512)))
            if let image { try bind(stmt, 5, image) }
            if let preview { try bind(stmt, 6, preview) }
            sqlite3_bind_double(stmt, 7, Date().timeIntervalSince1970)
            try write(stmt)
        }
        return id
    }

    func items() throws -> [PeepLibraryItem] {
        try query("SELECT id, body, source, credit, thumbnail, modified FROM notes ORDER BY modified DESC") { stmt in
            func field(_ i: Int32) -> String {
                sqlite3_column_text(stmt, i).map { String(cString: $0) } ?? ""
            }
            var items: [PeepLibraryItem] = []
            while true {
                switch sqlite3_step(stmt) {
                case SQLITE_DONE: return items
                case SQLITE_ROW:
                    let source = PeepLibraryURL.checked(URL(string: field(2)))
                    items.append(PeepLibraryItem(id: field(0), text: field(1), source: source, credit: field(3),
                                                 thumbnail: try blob(stmt, 4, max: 128 * 1024),
                                                 modified: Date(timeIntervalSince1970: sqlite3_column_double(stmt, 5))))
                default: throw PeepLibraryError.storage
                }
            }
        }
    }

    func image(_ id: String) throws -> Data? {
        try query("SELECT photo FROM notes WHERE id = ?") { stmt in
            try bind(stmt, 1, id)
            guard sqlite3_step(stmt) == SQLITE_ROW else { throw PeepLibraryError.storage }
            return try blob(stmt, 0, max: PeepLibraryPhoto.maxJPEG)
        }
    }

    func revise(_ item: PeepLibraryItem, text: String) throws {
        let body = try validated(text, allowEmpty: item.source != nil || item.thumbnail != nil)
        try query("UPDATE notes SET body = ?, modified = ? WHERE id = ?") { stmt in
            try bind(stmt, 1, body)
            sqlite3_bind_double(stmt, 2, Date().timeIntervalSince1970)
            try bind(stmt, 3, item.id)
            try write(stmt)
        }
    }

    func remove(_ id: String) throws {
        try query("DELETE FROM notes WHERE id = ?") { stmt in
            try bind(stmt, 1, id)
            try write(stmt)
        }
    }
}
