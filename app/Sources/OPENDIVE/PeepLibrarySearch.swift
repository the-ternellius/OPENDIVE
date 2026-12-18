import Foundation

enum PeepLibrarySection: String, CaseIterable {
    case web = "Web", reference = "Wikipedia", images = "Images", saved = "Saved"

    var icon: String {
        switch self {
        case .web: "globe"
        case .reference: "book"
        case .images: "photo.on.rectangle"
        case .saved: "tray"
        }
    }

    var provider: String {
        switch self {
        case .web: "DuckDuckGo"
        case .reference: "Wikipedia"
        case .images: "Wikimedia Commons"
        case .saved: "On this Mac"
        }
    }
}

struct PeepSearchRequest: Identifiable {
    let id = UUID()
    let section: PeepLibrarySection
    let query: String

    private var wiki: String {
        query.range(of: #"\p{Cyrillic}"#, options: .regularExpression) == nil ? "en.wikipedia.org" : "ru.wikipedia.org"
    }

    private func url(host: String, path: String, _ items: [String: String]) -> URL {
        var parts = URLComponents()
        parts.scheme = "https"
        parts.host = host
        parts.path = path
        parts.queryItems = items.keys.sorted().map { URLQueryItem(name: $0, value: items[$0]) }
        // In form-encoded queries a literal + would be interpreted as a space.
        parts.percentEncodedQuery = parts.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        return parts.url! // Fixed host/path. URLComponents encodes all user input.
    }

    var inBrowser: URL {
        switch section {
        case .images:
            url(host: "commons.wikimedia.org", path: "/wiki/Special:MediaSearch", ["type": "image", "search": query])
        case .reference:
            url(host: wiki, path: "/wiki/Special:Search", ["search": query])
        default:
            url(host: "duckduckgo.com", path: "/", ["q": query])
        }
    }

    // If Commons' full-text backend is temporarily busy, its separate file-name index still works.
    // Keep the request on the same host and use the exact same media and attribution policy.
    var fileIndex: URL {
        url(host: "commons.wikimedia.org", path: "/w/api.php", [
            "action": "query", "format": "json", "formatversion": "2", "generator": "allpages",
            "gapprefix": query.prefix(1).uppercased() + query.dropFirst(), "gapnamespace": "6", "gaplimit": "12",
            "prop": "imageinfo", "iiprop": "url|mime|size|extmetadata",
            "iiextmetadatafilter": "Artist|LicenseShortName", "iiurlwidth": "1280"
        ])
    }

    var endpoint: URL {
        switch section {
        case .web:
            url(host: "html.duckduckgo.com", path: "/html/", ["q": query])
        case .reference:
            url(host: wiki, path: "/w/rest.php/v1/search/page", ["q": query, "limit": "12"])
        case .images:
            url(host: "commons.wikimedia.org", path: "/w/api.php", [
                "action": "query", "format": "json", "formatversion": "2", "generator": "search",
                "gsrsearch": query + " filetype:bitmap", "gsrnamespace": "6", "gsrlimit": "12",
                "prop": "imageinfo", "iiprop": "url|mime|size|extmetadata",
                "iiextmetadatafilter": "Artist|LicenseShortName", "iiurlwidth": "1280"
            ])
        case .saved: preconditionFailure("Saved notes never go to search")
        }
    }

    /// The snippets returned by MediaWiki have search highlights. Keep only plain text,
    /// never feed HTML into a view capable of fetching referenced resources.
    private func plain(_ raw: String?) -> String {
        guard let raw else { return "" }
        return String(raw.prefix(1800)).replacingOccurrences(of: "<[^>]*>", with: "", options: .regularExpression)
            .replacingOccurrences(of: "&quot;", with: "\"").replacingOccurrences(of: "&amp;", with: "&")
            .replacingOccurrences(of: "&#39;", with: "'").replacingOccurrences(of: "&nbsp;", with: " ")
            .replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    func decode(_ data: Data) throws -> [PeepSearchHit] {
        let decoder = JSONDecoder()
        switch section {
        case .reference:
            struct Page: Decodable {
                let id: Int
                let title: String
                let description, excerpt: String?
            }
            struct Response: Decodable { let pages: [Page] }
            return try decoder.decode(Response.self, from: data).pages.prefix(12).map { page in
                let label = plain(page.description)
                return PeepSearchHit(title: page.title, summary: label.isEmpty ? plain(page.excerpt) : label,
                                     source: url(host: wiki, path: "/w/index.php", ["curid": String(page.id)]),
                                     picture: nil)
            }
        case .images:
            struct Credit: Decodable { let value: String? }
            struct Info: Decodable {
                let thumburl, descriptionurl, mime: String?
                let extmetadata: [String: Credit]?
            }
            struct Page: Decodable {
                let title: String
                let index: Int?
                let imageinfo: [Info]?
            }
            struct Results: Decodable { let pages: [Page] }
            struct Response: Decodable {
                struct Failure: Decodable { let code: String }
                let query: Results?
                let error: Failure?
            }
            let response = try decoder.decode(Response.self, from: data)
            if let error = response.error {
                throw error.code.contains("busy") || error.code.contains("ratelimit") ?
                    PeepLibraryError.busy : PeepLibraryError.unavailable
            }
            let pages = response.query?.pages.sorted { a, b in
                if let ai = a.index, let bi = b.index { return ai < bi }
                if a.index != nil || b.index != nil { return a.index != nil }
                return a.title < b.title
            } ?? []
            return pages.prefix(12).compactMap { page in
                guard let info = page.imageinfo?.first, ["image/jpeg", "image/png", "image/webp", "image/gif"].contains(info.mime ?? ""),
                      let src = info.descriptionurl, let link = PeepLibraryURL.checked(URL(string: src)),
                      link.host?.lowercased() == "commons.wikimedia.org",
                      let name = info.thumburl, let media = PeepLibraryURL.media(URL(string: name)) else { return nil }
                let credit = ["Artist", "LicenseShortName"].map { String(plain(info.extmetadata?[$0]?.value).prefix(180)) }
                    .filter { !$0.isEmpty }.joined(separator: " · ")
                let filename = page.title.hasPrefix("File:") ? String(page.title.dropFirst(5)) : page.title
                let title = filename.replacingOccurrences(of: #"(?i)\.(?:png|jpe?g|webp|gif)$"#, with: "", options: .regularExpression)
                return PeepSearchHit(title: title, summary: credit, source: link, picture: media)
            }
        default: throw PeepLibraryError.badURL
        }
    }
}

struct PeepSearchHit: Identifiable {
    let title: String
    let summary: String
    let source: URL
    let picture: URL?
    var id: URL { source }
}

private final class PeepRedirectGuard: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        // A Wikimedia redirect may switch from the thumbnail service to the upload host.
        let from = task.originalRequest?.url
        let image = PeepLibraryURL.media(from) != nil && PeepLibraryURL.media(request.url) != nil
        let same = PeepLibraryURL.checked(request.url) != nil && from?.host == request.url?.host
        completionHandler(image || same ? request : nil)
    }
}

/// One private session with no cookies, credentials, disk cache or cross-origin redirect chain.
final class PeepSearchClient {
    private static let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        config.httpShouldSetCookies = false
        config.httpMaximumConnectionsPerHost = 3
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.timeoutIntervalForRequest = 12
        config.timeoutIntervalForResource = 25
        config.httpAdditionalHeaders = ["User-Agent": "OpenPeeP/2.0 (https://github.com/the-ternellius/OpenPeeP)"]
        return URLSession(configuration: config, delegate: PeepRedirectGuard(), delegateQueue: nil)
    }()

    private static func cirrusBusy(_ data: Data) -> Bool {
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let error = json["error"] as? [String: Any] else { return false }
        return error["code"] as? String == "cirrussearch-too-busy-error"
    }

    static func results(for request: PeepSearchRequest) async throws -> [PeepSearchHit] {
        guard request.section == .reference || request.section == .images,
              !request.query.isEmpty, request.query.count <= 256 else { throw PeepLibraryError.badURL }
        var bytes = try await download(request.endpoint, media: false, maxSize: 1_048_576)
        // Commons can return a transient Cirrus backend error in a successful response.
        // Retry only that specific error, never a service rate limit or a cancelled search.
        if request.section == .images && cirrusBusy(bytes) {
            try await Task.sleep(for: .seconds(2))
            bytes = try await download(request.endpoint, media: false, maxSize: 1_048_576)
            if cirrusBusy(bytes) {
                try Task.checkCancellation()
                let indexed = try await download(request.fileIndex, media: false, maxSize: 1_048_576)
                let hits = try request.decode(indexed)
                guard !hits.isEmpty else { throw PeepLibraryError.busy }
                return hits
            }
        }
        try Task.checkCancellation()
        return try request.decode(bytes)
    }

    static func image(_ url: URL) async throws -> Data {
        guard let url = PeepLibraryURL.media(url) else { throw PeepLibraryError.badURL }
        let bytes = try await download(url, media: true, maxSize: 6 * 1024 * 1024)
        try Task.checkCancellation()
        return try PeepLibraryPhoto.jpeg(bytes, edge: 1600)
    }

    // Bound the *decoded* stream as well as advertised Content-Length (which may be missing).
    private static func download(_ url: URL, media: Bool, maxSize: Int) async throws -> Data {
        let (bytes, response) = try await session.bytes(from: url)
        var finished = false
        defer { if !finished { bytes.task.cancel() } }
        if let status = (response as? HTTPURLResponse)?.statusCode {
            if status == 429 || status == 503 { throw PeepLibraryError.busy }
            guard status == 200 else { throw PeepLibraryError.unavailable }
        }
        let mime = response.mimeType?.lowercased() ?? ""
        guard media ? mime.hasPrefix("image/") : mime == "application/json" else { throw PeepLibraryError.unavailable }
        guard response.expectedContentLength <= maxSize else { throw PeepLibraryError.tooLarge }
        var data = Data()
        data.reserveCapacity(Int(max(response.expectedContentLength, 8192)))
        for try await byte in bytes {
            guard data.count < maxSize else { throw PeepLibraryError.tooLarge }
            if data.count % 16384 == 0 { try Task.checkCancellation() }
            data.append(byte)
        }
        finished = true
        return data
    }
}
