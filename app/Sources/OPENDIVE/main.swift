import AppKit

let arguments = CommandLine.arguments
let app = NSApplication.shared

if let index = arguments.firstIndex(of: "--snapshot") {
    let folder = arguments.count > index + 1 ? arguments[index + 1] : "snapshots"
    MainActor.assumeIsolated {
        Snapshots.writeAll(to: URL(fileURLWithPath: folder))
    }
    exit(0)
}

let controller = MainActor.assumeIsolated { AppController() }
app.delegate = controller
app.run()
