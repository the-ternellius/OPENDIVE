import Foundation

/// WebSocket link to the Python harness (ws://127.0.0.1:8777). Reconnects forever; can start the harness itself.
@MainActor
final class HarnessLink {
    var onEvent: (([String: Any]) -> Void)?
    var onConnection: ((Bool) -> Void)?

    private let url: URL
    private var socket: URLSessionWebSocketTask?
    private var failures = 0
    private var process: Process?
    private var connected = false

    init(port: Int = 8777) {
        url = URL(string: "ws://127.0.0.1:\(port)")!
    }

    func start() { connect() }

    private func connect() {
        socket?.cancel(with: .goingAway, reason: nil)
        let socket = URLSession.shared.webSocketTask(with: url)
        self.socket = socket
        socket.resume()
        receive(on: socket)
    }

    private func receive(on socket: URLSessionWebSocketTask) {
        socket.receive { [weak self] result in
            Task { @MainActor in
                guard let self, socket === self.socket else { return }
                switch result {
                case .success(let message):
                    if case .string(let text) = message,
                       let data = text.data(using: .utf8),
                       let event = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                        if !self.connected {
                            self.connected = true
                            self.failures = 0
                            self.onConnection?(true)
                        }
                        self.onEvent?(event)
                    }
                    self.receive(on: socket)
                case .failure:
                    self.dropped()
                }
            }
        }
    }

    private func dropped() {
        if connected { onConnection?(false) }
        connected = false
        failures += 1
        if failures == 2 { launchHarnessIfConfigured() }
        let delay = min(2.0, 0.4 * Double(failures))
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in self?.connect() }
    }

    func send(_ message: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: message),
              let text = String(data: data, encoding: .utf8) else { return }
        socket?.send(.string(text)) { _ in }
    }

    // MARK: - starting the harness

    static var harnessPath: String? {
        if let path = UserDefaults.standard.string(forKey: "harnessPath"), !path.isEmpty { return path }
        return Bundle.main.object(forInfoDictionaryKey: "OPENDIVEHarnessPath") as? String
    }

    /// The brain shipped inside the app (the DMG build): a standalone Python and the harness with its libraries in
    /// Contents/Resources/runtime and Contents/Resources/site. Nil in a build that runs the harness from the sources.
    static var bundledRuntime: (python: URL, site: URL)? {
        guard let resources = Bundle.main.resourceURL else { return nil }
        let python = resources.appendingPathComponent("runtime/bin/python3")
        let site = resources.appendingPathComponent("site")
        guard FileManager.default.isExecutableFile(atPath: python.path),
              FileManager.default.fileExists(atPath: site.appendingPathComponent("opendive").path) else { return nil }
        return (python, site)
    }

    private func launchHarnessIfConfigured() {
        guard process?.isRunning != true, UserDefaults.standard.object(forKey: "autoStartHarness") as? Bool ?? true
        else { return }
        let source = Self.harnessPath.flatMap { FileManager.default.fileExists(atPath: $0) ? $0 : nil }
        let bundled = Self.bundledRuntime
        guard source != nil || bundled != nil else { return }
        let logs = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/OPENDIVE")
        try? FileManager.default.createDirectory(at: logs, withIntermediateDirectories: true)
        let logURL = logs.appendingPathComponent("harness.log")
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        let process = Process()
        let localDexter = UserDefaults.standard.bool(forKey: "startLocalDexter") ? " --local-dexter" : ""
        let demo = UserDefaults.standard.bool(forKey: "demoMode") ? " --demo" : ""  // "Try without a key" in setup
        let path: String
        if let source {  // the sources, through uv (a developer build)
            path = source
            process.executableURL = URL(fileURLWithPath: "/bin/zsh")
            let quoted = source.replacingOccurrences(of: "'", with: "'\\''")
            process.arguments = ["-lc", "cd '\(quoted)' && exec uv run opendive serve\(localDexter)\(demo)"]
        } else if let bundled {  // the brain inside the app: no Python, uv or Terminal needed on this Mac
            path = bundled.site.path
            let work = FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent("Library/Application Support/OPENDIVE")
            try? FileManager.default.createDirectory(at: work, withIntermediateDirectories: true)
            process.executableURL = bundled.python
            process.currentDirectoryURL = work
            process.arguments = ["-s", "-m", "opendive", "serve"] + (localDexter.isEmpty ? [] : ["--local-dexter"])
                + (demo.isEmpty ? [] : ["--demo"])
            var environment = ProcessInfo.processInfo.environment
            environment["PYTHONPATH"] = bundled.site.path
            environment["PYTHONNOUSERSITE"] = "1"
            environment["PYTHONDONTWRITEBYTECODE"] = "1"  // the app bundle stays as it was signed
            process.environment = environment
        } else {
            return
        }
        if let handle = try? FileHandle(forWritingTo: logURL) {
            process.standardOutput = handle
            process.standardError = handle
        }
        do {
            try process.run()
            self.process = process
            NSLog("OPENDIVE: started the harness from %@ (log: %@)", path, logURL.path)
        } catch {
            NSLog("OPENDIVE: could not start the harness: %@", error.localizedDescription)
        }
    }

    func restartHarness() {
        process?.terminate()
        process = nil
        failures = 1
        socket?.cancel(with: .goingAway, reason: nil)
    }

    func shutdown() {
        process?.terminate()
    }
}
