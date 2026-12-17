import AppKit
import SwiftUI

/// Offscreen renders of the UI (no permissions needed): `OPENDIVE --snapshot <folder>`.
/// Also makes the Dock and menu bar icons from Pip.
@MainActor
enum Snapshots {
    static func render<V: View>(_ view: V, scale: CGFloat = 2) -> NSImage? {
        let renderer = ImageRenderer(content: view)
        renderer.scale = scale
        return renderer.nsImage
    }

    static func appIcon(scale: CGFloat = 0.5) -> NSImage? {
        let icon = ZStack {
            RoundedRectangle(cornerRadius: 230, style: .continuous)
                .fill(LinearGradient(colors: [Color(red: 0.06, green: 0.12, blue: 0.26), Color(red: 0.02, green: 0.35, blue: 0.52)],
                                     startPoint: .top, endPoint: .bottom))
                .frame(width: 1024, height: 1024)
            ForEach(0..<6, id: \.self) { i in
                Circle().stroke(.white.opacity(0.25), lineWidth: 8)
                    .frame(width: CGFloat(30 + i * 14), height: CGFloat(30 + i * 14))
                    .offset(x: CGFloat(-300 + i * 120), y: CGFloat(330 - i * 60))
            }
            PipMascot(phase: .acting, size: 820, animated: false, time: 0.2)
        }
        .frame(width: 1024, height: 1024)
        return render(icon, scale: scale)
    }

    static func menuBarIcon() -> NSImage? {
        let image = render(PipMascot(phase: .listening, size: 18, animated: false, time: 0.3), scale: 2)
        image?.size = NSSize(width: 18, height: 18)
        return image
    }

    static func write(_ image: NSImage?, to url: URL) {
        guard let image, let tiff = image.tiffRepresentation, let bitmap = NSBitmapImageRep(data: tiff),
              let png = bitmap.representation(using: .png, properties: [:]) else {
            print("could not render \(url.lastPathComponent)")
            return
        }
        try? png.write(to: url)
        print("wrote \(url.path)")
    }

    static func writeAll(to folder: URL) {
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let backdrop = LinearGradient(colors: [Color(white: 0.16), Color(white: 0.10)], startPoint: .top, endPoint: .bottom)

        // 1. Pip in every state
        let phases: [(Phase, String, Double)] = [(.idle, "idle", 0), (.listening, "listening", 0.7), (.thinking, "thinking", 0),
                                                 (.acting, "working", 0), (.confirming, "review", 0), (.done, "done", 0)]
        let grid = HStack(spacing: 28) {
            ForEach(phases, id: \.1) { item in
                VStack(spacing: 10) {
                    PipMascot(phase: item.0, level: item.2, size: 110, animated: false, time: 0.45)
                    Text(item.1).font(.system(size: 13, weight: .medium)).foregroundStyle(.white.opacity(0.8))
                }
            }
        }
        .padding(30)
        .background(backdrop)
        write(render(grid), to: folder.appendingPathComponent("pip-states.png"))
        for theme in [PipTheme.shell, .coral] {
            let row = HStack(spacing: 28) {
                ForEach(phases, id: \.1) { item in
                    VStack(spacing: 10) {
                        PipMascot(phase: item.0, level: item.2, size: 110, animated: false, time: 0.45, theme: theme)
                        Text(item.1).font(.system(size: 13, weight: .medium)).foregroundStyle(.white.opacity(0.8))
                    }
                }
            }
            .padding(30)
            .background(Color(hex: 0x121412))
            write(render(row), to: folder.appendingPathComponent("pip-states-\(theme.rawValue).png"))
        }

        // 2. The top widget, as it sits under the menu bar
        let state = AppState()
        let actions = TopActions(submit: { _ in }, stop: {}, hide: {}, toggleMute: {}, answer: { _, _ in })
        func top(_ configure: (AppState) -> Void) -> some View {
            let s = AppState()
            configure(s)
            return StaticTop(state: s, actions: actions)
        }
        let widgets = VStack(spacing: 18) {
            top { $0.phase = .idle }
            top { $0.phase = .listening; $0.transcript = "Draw a usage diagram in Kleki"; $0.audioLevel = 0.6 }
            top { $0.phase = .acting; $0.title = "Draw usage diagram" }
            SnapshotTalkField()
            top {
                $0.phase = .confirming; $0.title = "Reply to Anna"
                $0.confirm = ConfirmRequest(id: "s4", label: "Click “Send”", reason: "it would send")
            }
            top { $0.phase = .done; $0.detail = "Sent the reply to Anna"; $0.lastMetrics = "⚡ first action 0.8s · total 3.1s · 5 steps" }
        }
        .padding(26)
        .frame(width: 520)
        .background(backdrop)
        _ = state
        write(render(widgets), to: folder.appendingPathComponent("top-widget.png"))

        // 3. The overlay: annotation, agent pointer, answer cards over a fake window
        let overlay = ZStack(alignment: .topLeading) {
            RoundedRectangle(cornerRadius: 12).fill(Color(white: 0.97)).frame(width: 900, height: 520).offset(x: 40, y: 40)
            Text("How your usage works").font(.system(size: 26, weight: .bold)).foregroundStyle(.black).offset(x: 90, y: 80)
            RoundedRectangle(cornerRadius: 8).stroke(Color.black, lineWidth: 2).frame(width: 150, height: 70).offset(x: 120, y: 170)
            Text("Shared\nallowance").font(.system(size: 16, weight: .semibold)).foregroundStyle(.black).offset(x: 150, y: 185)
            AnnotationView(annotation: Annotation(id: "a1", shape: "circle", rect: CGRect(x: 120, y: 170, width: 150, height: 70),
                                                  text: "This box is the shared allowance"), onClose: {})
            Ripple().position(x: 600, y: 330)
            AgentPointer(size: 30).position(x: 612, y: 344)
            CaptionStack(cards: [
                Card(id: "c1", text: "I can't hear the music", anchor: CGPoint(x: 600, y: 330), streaming: false),
                Card(id: "c2", text: "Only Up was open earlier", anchor: nil, streaming: false),
                Card(id: "c3", text: "It may still be", anchor: nil, streaming: true),
            ], screen: CGSize(width: 980, height: 600))
        }
        .frame(width: 980, height: 600, alignment: .topLeading)
        .background(Color(white: 0.85))
        write(render(overlay), to: folder.appendingPathComponent("overlay.png"))
        write(appIcon(scale: 1), to: folder.appendingPathComponent("app-icon.png"))
        writeSettings(to: folder.appendingPathComponent("settings.png"))
        for step in OnboardingStep.allCases {
            writeOnboarding(step, to: folder.appendingPathComponent("onboarding-\(step.rawValue + 1)-\(step.label.lowercased()).png"))
        }
    }
}

extension Snapshots {
    /// The Settings window draws AppKit controls, so it is captured with cacheDisplay instead of ImageRenderer.
    /// One setup step in a real (offscreen) window, so native controls and materials draw as they do on screen.
    static func writeOnboarding(_ step: OnboardingStep, to url: URL) {
        let state = AppState()
        state.connected = true
        state.brains[0].hasKey = true
        state.brainChecks["claude"] = BrainCheck(ok: true, detail: "claude-haiku-5-5 is ready")
        if step == .voice { state.onboardingHeard = "Hi Pip, can you hear me?" }
        let model = OnboardingModel(step: step)
        model.selected = "claude"
        model.brainReady = true
        let actions = OnboardingActions(checkBrain: { _, _, _ in }, useBrain: { _, _, _ in }, setDemo: { _ in },
                                        listen: {}, finish: {})
        let host = NSHostingView(rootView: OnboardingView(state: state, model: model, meter: state.meter, actions: actions))
        let window = NSWindow(contentRect: CGRect(x: -3000, y: -3000, width: 780, height: 560),
                              styleMask: [.borderless], backing: .buffered, defer: false)
        window.contentView = host
        let size = CGSize(width: 780, height: 560)
        host.frame.size = size
        window.setContentSize(size)
        host.layoutSubtreeIfNeeded()
        RunLoop.current.run(until: Date().addingTimeInterval(0.3))
        guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return }
        host.cacheDisplay(in: host.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: url)
        print("wrote \(url.path)")
    }

    static func writeSettings(to url: URL) {
        let state = AppState()
        state.brain = "claude"
        state.brains[1].hasKey = true
        state.brainChecks["cerebras"] = BrainCheck(ok: true, detail: "qwen-3.8-27b is ready")
        state.vlaStatus = "ready"
        state.dexterURL = "ws://127.0.0.1:8765/ws"
        state.escalateOptions = [ModelOption(id: "claude-sonnet-5-5", label: "Sonnet 5.5", note: "Answers at once (thinking off): hard steps without a pause."),
                                 ModelOption(id: "claude-opus-5-5", label: "Opus 5.5", note: "Thinks first: deeper on hard steps, 2-30 s."),
                                 ModelOption(id: "", label: "Off", note: "Hard steps stay with the model above.")]
        let actions = SettingsActions(useBrain: { _, _, _ in }, checkBrain: { _, _, _ in }, setSpeeds: { _, _ in },
                                      setEscalate: { _ in }, setInstant: { _ in },
                                      setDexter: { _ in }, setVoice: { _, _ in }, setShortcut: { _ in },
                                      setLiveKey: { _ in }, setLive: { _ in })
        let host = NSHostingView(rootView: SettingsView(state: state, actions: actions))
        let window = NSWindow(contentRect: CGRect(x: -3000, y: -3000, width: 520, height: 900), styleMask: [.titled],
                              backing: .buffered, defer: false)
        window.contentView = host
        let size = CGSize(width: 520, height: 900)  // the window's own height; the form scrolls inside it
        host.frame.size = size
        window.setContentSize(size)
        host.layoutSubtreeIfNeeded()
        RunLoop.current.run(until: Date().addingTimeInterval(0.3))
        guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return }
        host.cacheDisplay(in: host.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: url)
        print("wrote \(url.path)")
    }
}

/// TopView without live timelines, for offscreen rendering.
private struct StaticTop: View {
    @ObservedObject var state: AppState
    var actions: TopActions

    var body: some View {
        VStack(spacing: 6) {
            PipMascot(phase: state.phase, level: state.audioLevel, size: 46, animated: false, time: 0.45)
            Pill(text: state.pillText, showStop: true, onStop: {})
            if let request = state.confirm { ConfirmCard(request: request, onAnswer: { _ in }) }
            if let metrics = state.lastMetrics {
                Text(metrics)
                    .font(.system(size: 10, weight: .medium).monospacedDigit())
                    .foregroundStyle(.white.opacity(0.85))
                    .padding(.horizontal, 8).padding(.vertical, 3)
                    .background(Capsule().fill(Color(white: 0.2, opacity: 0.85)))
            }
        }
    }
}

private struct SnapshotTalkField: View {
    var body: some View {
        HStack(spacing: 8) {
            PipMascot(phase: .listening, level: 0.3, size: 22, animated: false, time: 0.4)
            Text("Talk or type").font(.system(size: 14)).foregroundStyle(.white.opacity(0.45))
            Spacer()
            LevelDots(level: 0.4)
            StopButton(action: {})
        }
        .padding(.leading, 8).padding(.trailing, 6).padding(.vertical, 6)
        .frame(width: 300)
        .background(Capsule().fill(Color(white: 0.16, opacity: 0.95)))
        .overlay(Capsule().strokeBorder(Color(red: 0.25, green: 0.55, blue: 1.0), lineWidth: 2))
    }
}
