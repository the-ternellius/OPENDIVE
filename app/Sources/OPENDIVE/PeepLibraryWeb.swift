import SwiftUI
import WebKit

/// DuckDuckGo renders its own results. No scraped snippets, JS bridge, shared cookies or background query suggestions.
struct PeepWebResults: NSViewRepresentable {
    let request: PeepSearchRequest
    var loading: (Bool) -> Void
    var error: (String) -> Void
    var select: (URL) -> Void

    static func provider(_ url: URL) -> Bool {
        guard let host = PeepLibraryURL.checked(url)?.host?.lowercased() else { return false }
        return ["html.duckduckgo.com", "duckduckgo.com", "lite.duckduckgo.com"].contains(host)
    }

    /// The HTML search page uses both direct links and /l/?uddg=<target> wrappers.
    /// Strip the wrapper before presenting the actual destination to the user.
    static func destination(_ url: URL) -> URL? {
        if provider(url), url.path == "/l/" || url.path == "/l" {
            let target = URLComponents(url: url, resolvingAgainstBaseURL: false)?
                .queryItems?.first(where: { $0.name == "uddg" })?.value
            return target.flatMap { PeepLibraryURL.checked(URL(string: $0)) }
        }
        return provider(url) ? nil : PeepLibraryURL.checked(url)
    }

    func makeCoordinator() -> Coordinator { Coordinator(owner: self) }

    func makeNSView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.defaultWebpagePreferences.allowsContentJavaScript = false
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        let browser = WKWebView(frame: .zero, configuration: config)
        browser.navigationDelegate = context.coordinator
        browser.allowsLinkPreview = false
        browser.load(URLRequest(url: request.endpoint, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 18))
        return browser
    }

    func updateNSView(_ browser: WKWebView, context: Context) {
        context.coordinator.owner = self
    }

    static func dismantleNSView(_ browser: WKWebView, coordinator: Coordinator) {
        browser.navigationDelegate = nil
        browser.stopLoading()
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        var owner: PeepWebResults
        init(owner: PeepWebResults) { self.owner = owner }

        func webView(_ view: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            guard let url = action.request.url, !action.shouldPerformDownload else {
                decisionHandler(.cancel)
                return
            }
            if action.navigationType == .linkActivated, let link = PeepWebResults.destination(url) {
                decisionHandler(.cancel)
                owner.select(link)
                return
            }
            if PeepWebResults.provider(url), url.path != "/l/", url.path != "/l", action.targetFrame?.isMainFrame == true {
                decisionHandler(.allow)
            } else {
                decisionHandler(.cancel)
                owner.error(PeepLibraryError.badURL.localizedDescription)
            }
        }

        func webView(_ view: WKWebView, decidePolicyFor response: WKNavigationResponse,
                     decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
            guard let http = response.response as? HTTPURLResponse, http.statusCode == 200,
                  let url = http.url, PeepWebResults.provider(url), response.isForMainFrame,
                  response.canShowMIMEType, http.mimeType == "text/html", http.expectedContentLength < 2_000_000 else {
                decisionHandler(.cancel)
                owner.error(PeepLibraryError.unavailable.localizedDescription)
                return
            }
            decisionHandler(.allow)
        }

        func webView(_ view: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
            owner.loading(true)
        }

        func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) {
            owner.loading(false)
        }

        func webView(_ view: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            report(error)
        }

        func webView(_ view: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            report(error)
        }

        func webViewWebContentProcessDidTerminate(_ view: WKWebView) {
            owner.error(PeepLibraryError.unavailable.localizedDescription)
        }

        private func report(_ error: Error) {
            if (error as NSError).code != NSURLErrorCancelled {
                owner.error(PeepLibraryError.unavailable.localizedDescription)
            }
        }
    }
}
