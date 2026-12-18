import Foundation
import XCTest
@testable import OPENDIVE

final class LibraryTests: XCTestCase {
    private func rejects(_ why: String, _ block: () throws -> Void) {
        XCTAssertThrowsError(try block(), why) { error in
            XCTAssertTrue(error is PeepLibraryError, "Unexpected error \(error)")
        }
    }

    func testLocalStorage() throws {
        let root = URL.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let onePixel = Data(base64Encoded: "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")!
        let source = URL(string: "https://commons.wikimedia.org/wiki/File:Test.png")!
        let photoID: String
        let textID: String
        do {
            let store = PeepLibraryStore(folder: root)
            textID = try store.insert("  Встреча в пятницу  ", photo: nil, source: nil)
            photoID = try store.insert("Test photo", photo: onePixel, source: source, credit: "A. Creator")
            XCTAssertTrue(try store.items().count == 2, "Insert")
            rejects("Blank note accepted") { try store.insert("  ", photo: nil, source: nil) }
            rejects("Large note accepted") { try store.insert(String(repeating: "A", count: 16_001), photo: nil, source: nil) }
            rejects("Invalid image accepted") { try store.insert("Bad", photo: Data([1, 2]), source: nil) }
            rejects("Local link accepted") { try store.insert("Bad", photo: nil, source: URL(fileURLWithPath: "/tmp")) }
        }
        let store = PeepLibraryStore(folder: root)
        let entries = try store.items()
        XCTAssertTrue(entries.count == 2, "Rejected notes should leave no trace")
        XCTAssertTrue(entries.first(where: { $0.id == textID })?.text == "Встреча в пятницу", "Unicode text")
        guard let entry = entries.first(where: { $0.id == photoID }),
              let data = try store.image(photoID) else { return XCTFail("Lost photo") }
        XCTAssertTrue(data.starts(with: [0xff, 0xd8]) && entry.thumbnail != nil, "Local JPEG and thumbnail")
        XCTAssertTrue(entry.source == source && entry.credit == "A. Creator", "Link and credit")
        try store.revise(entry, text: "Updated caption")
        XCTAssertTrue(try store.items().first(where: { $0.id == photoID })?.text == "Updated caption", "Caption")
        XCTAssertTrue(try store.image(photoID) == data, "Changing text should keep the original JPEG")
        try store.remove(photoID)
        rejects("Photo should have gone") { _ = try store.image(photoID) }
        XCTAssertTrue(try store.items().map(\.id) == [textID], "Delete only the selected entry")
        let attrs = try FileManager.default.attributesOfItem(atPath: root.appending(path: "Notes.sqlite3").path)
        XCTAssertTrue((attrs[.posixPermissions] as? NSNumber)?.intValue == 0o600, "Private database")
    }

    func testReopeningExportInNotes() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let text = #"{"type":"table","headers":["Price"],"rows":[[5],[6]]}"#
        let store = PeepLibraryStore(folder: root)
        _ = try store.insert(text, photo: nil, source: nil)
        let entry = try XCTUnwrap(PeepLibraryStore(folder: root).items().first)
        XCTAssertEqual(entry.title, "CSV · 2 rows · 1 column")
        let file = try XCTUnwrap(PeepArtifact.parse(entry.text))
        XCTAssertEqual(file.data, PeepArtifact.parse(text)?.data)
    }

    @MainActor func testLinksAndResults() async throws {
        for raw in ["javascript:alert(1)", "file:///tmp/image", "http://example.org",
                    "https://127.0.0.1/image", "https://localhost/", "https://test.local/",
                    "https://user@www.example.org/", "https://www.example.org:445/"] {
            XCTAssertTrue(PeepLibraryURL.checked(URL(string: raw)) == nil, "Blocked link \(raw)")
        }
        XCTAssertTrue(PeepLibraryURL.media(URL(string: "https://thumb.wikimedia.org.evil.com/wikipedia/x")) == nil, "Media origin")
        let wrapper = URL(string: "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Ftest%3Ffoo%3Dbar")!
        XCTAssertTrue(PeepWebResults.destination(wrapper)?.absoluteString == "https://example.org/test?foo=bar", "Real result URL")
        let nested = URL(string: "https://duckduckgo.com/l/?uddg=file%3A%2F%2F%2Ftmp%2Fx")!
        XCTAssertTrue(PeepWebResults.destination(nested) == nil, "Dangerous wrapper")
        let query = PeepSearchRequest(section: .web, query: "C++ & Cocoa")
        XCTAssertTrue(query.endpoint.absoluteString.contains("C%2B%2B%20%26%20Cocoa"), "Encoded query")
        let wiki = PeepSearchRequest(section: .reference, query: "Венеция")
        XCTAssertTrue(wiki.endpoint.host == "ru.wikipedia.org", "Language routing")
        let article = Data(#"{"pages":[{"id":21,"title":"Title","excerpt":"<span>Test</span> &amp; text"}]}"#.utf8)
        XCTAssertTrue(try wiki.decode(article).first?.summary == "Test & text", "Plain-text excerpts")
        let images = PeepSearchRequest(section: .images, query: "Venice")
        let record = Data(#"{"query":{"pages":[{"title":"File:Test.jpg","index":1,"imageinfo":[{"mime":"image/jpeg","thumburl":"https://thumb.wikimedia.org/wikipedia/commons/thumb/f/ff/Test.jpg/1280px-Test.jpg","descriptionurl":"https://commons.wikimedia.org/wiki/File:Test.jpg","extmetadata":{"Artist":{"value":"<a>Test</a>"},"LicenseShortName":{"value":"CC BY"}}}]}]}}"#.utf8)
        XCTAssertTrue(try images.decode(record).first?.summary == "Test · CC BY", "Commons credit")
        let indexed = Data(String(decoding: record, as: UTF8.self).replacingOccurrences(of: #""index":1,"#, with: "").utf8)
        XCTAssertEqual(try images.decode(indexed).first?.summary, "Test · CC BY")
        XCTAssertTrue(images.fileIndex.absoluteString.contains("gapprefix=Venice"))
        let blocked = Data(String(decoding: record, as: UTF8.self).replacingOccurrences(of: "thumb.wikimedia.org", with: "example.org").utf8)
        XCTAssertTrue(try images.decode(blocked).isEmpty, "Untrusted remote preview")
        rejects("Busy error") { _ = try images.decode(Data(#"{"error":{"code":"cirrussearch-too-busy-error"}}"#.utf8)) }
    }

    func testOnlineSearch() async throws {
        try XCTSkipUnless(ProcessInfo.processInfo.environment["PEEP_LIBRARY_NETWORK"] == "1", "Optional live Wikipedia and Commons check")
        for text in ["Venice", "Венеция"] {
            let rows = try await PeepSearchClient.results(for: PeepSearchRequest(section: .reference, query: text))
            XCTAssertTrue(!rows.isEmpty, "Wikipedia \(text)")
            print("Wikipedia · \(text) · \(rows.count)")
        }
        let rows = try await PeepSearchClient.results(for: PeepSearchRequest(section: .images, query: "Venice"))
        guard let url = rows.first?.picture else { return XCTFail("No photo") }
        let jpeg = try await PeepSearchClient.image(url)
        XCTAssertTrue(jpeg.starts(with: [0xff, 0xd8]), "Online photo")
        print("Wikimedia Commons · \(rows.count) results · \(jpeg.count) bytes")
    }
}
