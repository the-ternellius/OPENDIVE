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

if let index = arguments.firstIndex(of: "--onboarding-film") {
    let folder = arguments.count > index + 1 ? arguments[index + 1] : "onboarding-film"
    let fps = arguments.count > index + 2 ? Double(arguments[index + 2]) ?? 30 : 30
    MainActor.assumeIsolated {
        OnboardingFilm.film(to: URL(fileURLWithPath: folder), fps: fps)
    }
    exit(0)
}

let controller = MainActor.assumeIsolated { AppController() }
app.delegate = controller
app.run()
