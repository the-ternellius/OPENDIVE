import AppKit
import SwiftUI

/// Draws the setup stage offscreen, frame by frame, from a script: `OPENDIVE --onboarding-film <folder> [fps]`
/// writes PNG frames (join them with ffmpeg) and `--snapshot` writes one still per scene. Nothing is shown on screen,
/// no permission is asked and no setting is changed: the script fills a private model and app state.
@MainActor
enum OnboardingFilm {
    static let size = CGSize(width: 1440, height: 900)

    struct Shot {
        var step: OnboardingStep
        var seconds: Double
        var setup: (_ model: OnboardingModel, _ state: AppState, _ t: Double) -> Void
    }

    static let script: [Shot] = [
        Shot(step: .wake, seconds: 5.6) { _, _, _ in },
        Shot(step: .ears, seconds: 4.4) { model, state, t in
            model.granted[.microphone] = t > 1.0
            let words = ["Hi", "\(AssistantName.current),", "can", "you", "hear", "me?"]
            let shown = words.enumerated().filter { 1.5 + Double($0.offset) * 0.28 < t }.map(\.element)
            state.transcript = shown.joined(separator: " ")
            state.onboardingHeard = t > 3.4 ? state.transcript : ""
            state.meter.level = t > 1.4 && t < 3.3 ? 0.45 + 0.3 * sin(t * 11) : 0.02
        },
        Shot(step: .brain, seconds: 4.2) { model, state, t in
            model.selected = "claude"
            let key = "sk-ant-api03-pipdemo-0000000000"
            model.key = t > 2.0 ? "" : String(key.prefix(max(0, Int((t - 0.8) * 40))))
            if t > 1.6 {
                model.checkSentAt = Date()
                state.brainChecks["claude"] = BrainCheck(ok: t > 2.5 ? true : nil, detail: t > 2.5 ? "ready" : "checking…")
            } else {
                model.checkSentAt = nil
                state.brainChecks["claude"] = nil
            }
            model.brainReady = t > 2.5
            model.latency = t > 2.5 ? 412 : nil
        },
        Shot(step: .eyes, seconds: 3.2) { model, _, t in
            if t > 0.8 { model.asked.insert(.screen) } else { model.asked.remove(.screen) }
            model.granted[.screen] = t > 2.0
        },
        Shot(step: .hands, seconds: 2.8) { model, _, t in
            if t > 0.6 { model.asked.insert(.accessibility) } else { model.asked.remove(.accessibility) }
            model.granted[.accessibility] = t > 1.5
        },
        Shot(step: .look, seconds: 3.6) { model, _, t in
            // classic → coral at 1.1 s → shell at 2.3 s; the accent blends over 0.45 s after each pick
            let (from, now, at): (PipTheme, PipTheme, Double) = t < 1.1 ? (.classic, .classic, -9) : (t < 2.3 ? (.classic, .ninja, 1.1) : (.ninja, .arctic, 2.3))
            UserDefaults.standard.set(now.rawValue, forKey: PipTheme.key)
            model.themeFrom = from
            model.themeChangedAt = at < 0 ? nil : Date().addingTimeInterval(-(t - at))
        },
        Shot(step: .shortcut, seconds: 2.8) { model, _, t in model.shortcutTried = t > 1.5 },
        Shot(step: .first, seconds: 6.6) { model, _, t in model.finishingAt = t > 4.7 ? Date() : nil },
    ]

    /// A stand-in desktop around the setup window: a soft wallpaper and the menu bar.
    static func desktop() -> some View {
        ZStack(alignment: .top) {
            LinearGradient(colors: [Color(hex: 0x9DB7CC), Color(hex: 0xC9B8A8), Color(hex: 0xE7D2BE)],
                           startPoint: .topLeading, endPoint: .bottomTrailing)
            Rectangle().fill(Color.white.opacity(0.35)).frame(height: 26)
        }
        .frame(width: size.width, height: size.height)
    }

    static func frame(_ shot: Shot, previous: OnboardingStep?, t: Double, finale: Double?, sea: Double = 0) -> some View {
        let state = AppState()
        state.connected = true
        state.brains[0].model = "claude-haiku-5-5"
        let model = OnboardingModel(step: shot.step)
        model.previous = previous
        model.moves = script.firstIndex { $0.step == shot.step } ?? 0
        shot.setup(model, state, t)
        let actions = OnboardingActions(checkBrain: { _, _, _ in }, useBrain: { _, _, _ in }, setDemo: { _ in },
                                        listen: {}, finish: { _ in }, later: {})
        // the finale: after 0.45 s only Pip's pill remains, and it flies to the top of the screen
        let flight = finale.map { Ease.inOutCubic(Ease.progress($0, 0.45, 0.75)) }
        return ZStack {
            desktop()
            if let flight, flight > 0 {
                HomePill(t: t)
                    .environment(\.stageAccent, PipTheme.current.accent)
                    .environment(\.stageFilm, true)
                    .environment(\.colorScheme, .dark)
                    .offset(y: -(Double(size.height) / 2 - 66) * flight)
            } else {
                OnboardingStage(state: state, model: model, meter: state.meter, actions: actions,
                                frame: StageFrame(t: t, finale: finale, sea: sea))
                    .shadow(color: .black.opacity(0.35), radius: 40, y: 20)
            }
        }
        .frame(width: size.width, height: size.height)
        .environment(\.colorScheme, .dark)
    }

    static func write(_ view: some View, to url: URL, scale: CGFloat = 1) {
        let renderer = ImageRenderer(content: view)
        renderer.scale = scale
        guard let image = renderer.cgImage else { return }
        let rep = NSBitmapImageRep(cgImage: image)
        try? rep.representation(using: .png, properties: [:])?.write(to: url)
    }

    static func preservingTheme(_ work: () -> Void) {
        let saved = UserDefaults.standard.string(forKey: PipTheme.key)
        work()
        if let saved { UserDefaults.standard.set(saved, forKey: PipTheme.key) } else { UserDefaults.standard.removeObject(forKey: PipTheme.key) }
    }

    /// The whole flow as numbered frames.
    static func film(to folder: URL, fps: Double = 30) {
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        preservingTheme {
            UserDefaults.standard.set(PipTheme.classic.rawValue, forKey: PipTheme.key)  // the film starts classic
            var index = 0
            var previous: OnboardingStep?
            var clock = 0.0
            for shot in script {
                let frames = Int(shot.seconds * fps)
                for i in 0..<frames {
                    let t = Double(i) / fps
                    var finale: Double? = nil
                    if shot.step == .first, t > 4.7 { finale = t - 4.7 }
                    write(frame(shot, previous: previous, t: t, finale: finale, sea: clock + t),
                          to: folder.appendingPathComponent(String(format: "%05d.png", index)))
                    index += 1
                }
                previous = shot.step
                clock += shot.seconds
            }
            print("wrote \(index) frames to \(folder.path)")
        }
    }

    /// One still per scene, at the moment its scene has settled.
    static func stills(to folder: URL) {
        preservingTheme {
            UserDefaults.standard.set(PipTheme.classic.rawValue, forKey: PipTheme.key)
            var previous: OnboardingStep?
            var clock = 0.0
            for shot in script {
                let t = shot.step == .first ? 2.3 : shot.seconds - 0.2
                defer { clock += shot.seconds }
                let url = folder.appendingPathComponent("onboarding-\(shot.step.rawValue)-\(shot.step.code.lowercased().replacingOccurrences(of: " ", with: "-")).png")
                write(frame(shot, previous: previous, t: t, finale: nil, sea: clock + t), to: url)
                print("wrote \(url.path)")
                previous = shot.step
            }
        }
    }
}
