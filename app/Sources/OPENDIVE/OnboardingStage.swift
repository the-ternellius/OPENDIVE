import AppKit
import AVFoundation
import SwiftUI

// The first-run stage: the desktop dims and blurs, Pip arrives, and one card walks through setup. Every scene is a
// function of its own clock `t`, so the film renderer can draw any instant (see `OnboardingFilm`).

enum Ink {
    static let bg = Color(hex: 0x121412)
    static let surface = Color(hex: 0x1C1F1C)
    static let raised = Color(hex: 0x242824)
    static let rule = Color(hex: 0x2A2E2A)
    static let text = Color(hex: 0xE4E7E0)
    static let muted = Color(hex: 0x9DA49C)
    static let coral = Color(hex: 0xE08B6D)
}

private struct StageAccentKey: EnvironmentKey { static let defaultValue = PipTheme.classic.accent }

extension EnvironmentValues {
    /// The stage's active colour: the chosen Pip's colour, blended over 0.45 s when the look changes.
    var stageAccent: Color {
        get { self[StageAccentKey.self] }
        set { self[StageAccentKey.self] = newValue }
    }
}

enum StageFont {
    static func display(_ size: CGFloat) -> Font { .system(size: size, weight: .bold).width(.expanded) }
    static func body(_ size: CGFloat = 16, _ weight: Font.Weight = .regular) -> Font { .system(size: size, weight: weight) }
    static func mono(_ size: CGFloat = 11) -> Font { .system(size: size, weight: .medium, design: .monospaced) }
}

/// Enter: rise out of a blur. Headline, subtitle and controls follow each other by about 80 ms.
struct Rise: ViewModifier {
    var t: Double
    var delay: Double
    var duration = 0.52

    func body(content: Content) -> some View {
        let p = Ease.outCubic(Ease.progress(t, delay, duration))
        content.opacity(p).blur(radius: (1 - p) * 8).offset(y: (1 - p) * 12)
    }
}

extension View {
    func rise(_ t: Double, _ delay: Double, duration: Double = 0.52) -> some View {
        modifier(Rise(t: t, delay: delay, duration: duration))
    }
}

/// Small registration crosses in the corners of a panel.
struct PlusMarks: View {
    var inset: CGFloat = 10
    var color = Color(hex: 0x3A403A)

    var body: some View {
        GeometryReader { g in
            ForEach(0..<4, id: \.self) { i in
                let x = i % 2 == 0 ? inset : g.size.width - inset
                let y = i < 2 ? inset : g.size.height - inset
                Path { p in
                    p.move(to: CGPoint(x: x - 5, y: y)); p.addLine(to: CGPoint(x: x + 5, y: y))
                    p.move(to: CGPoint(x: x, y: y - 5)); p.addLine(to: CGPoint(x: x, y: y + 5))
                }
                .stroke(color, lineWidth: 1)
            }
        }
        .allowsHitTesting(false)
    }
}

struct MonoLabel: View {
    var text: String
    var color = Ink.muted

    var body: some View {
        Text(text.uppercased()).font(StageFont.mono(11)).tracking(2).foregroundStyle(color)
    }
}

struct PrimaryStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View { PrimaryLabel(configuration: configuration) }
}

private struct PrimaryLabel: View {
    @Environment(\.stageAccent) private var accent
        let configuration: ButtonStyleConfiguration
        @Environment(\.isEnabled) private var enabled

        var body: some View {
            HStack(spacing: 10) {
                configuration.label.font(StageFont.body(15, .semibold))
                Text("⏎").font(StageFont.mono(12))
            }
            .foregroundStyle(Ink.bg)
            .padding(.horizontal, 20)
            .frame(height: 42)
            .background(accent.opacity(enabled ? (configuration.isPressed ? 0.85 : 1) : 0.3))
            .scaleEffect(configuration.isPressed ? 0.98 : 1)
        }
}

struct GhostStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(StageFont.body(14, .medium))
            .foregroundStyle(Ink.text.opacity(configuration.isPressed ? 0.6 : 1))
            .padding(.horizontal, 16)
            .frame(height: 42)
            .overlay(Rectangle().stroke(Ink.rule, lineWidth: 1))
            .contentShape(Rectangle())
    }
}

struct LinkStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(StageFont.body(13))
            .foregroundStyle(Ink.muted.opacity(configuration.isPressed ? 0.6 : 1))
            .contentShape(Rectangle())
    }
}

/// Text with a soft light band sweeping across it, for work in progress ("Checking key…").
struct Shimmer: View {
    var text: String
    var t: Double
    var font = StageFont.body(13)

    var body: some View {
        Text(text).font(font).foregroundStyle(Ink.muted)
            .overlay(
                GeometryReader { g in
                    let x = (t.truncatingRemainder(dividingBy: 1.6) / 1.6) * (g.size.width + 80) - 40
                    LinearGradient(colors: [.clear, Ink.text, .clear], startPoint: .leading, endPoint: .trailing)
                        .frame(width: 60)
                        .offset(x: x)
                }
                .mask(Text(text).font(font))
            )
    }
}

// MARK: - the stage

/// What a still or a film frame shows instead of the live clock.
struct StageFrame {
    var t: Double           // seconds since the current scene began
    var finale: Double?     // seconds since the finale began
}

struct OnboardingStage: View {
    @ObservedObject var state: AppState
    @ObservedObject var model: OnboardingModel
    @ObservedObject var meter: AudioMeter
    var actions: OnboardingActions
    var frame: StageFrame? = nil
    var stageSize: CGSize? = nil

    var body: some View {
        if let frame {
            stage(t: frame.t, finale: frame.finale)
        } else {
            TimelineView(.animation(minimumInterval: 1.0 / 60)) { timeline in
                let now = timeline.date
                stage(t: now.timeIntervalSince(model.changedAt),
                      finale: model.finishingAt.map { now.timeIntervalSince($0) })
            }
        }
    }

    private var film: Bool { frame != nil }

    /// The chosen look's colour; right after a change it blends from the previous look's.
    private var accent: Color {
        let now = PipTheme(rawValue: themeRaw) ?? .classic
        guard let at = model.themeChangedAt else { return now.accent }
        return model.themeFrom.accent.mix(now.accent, Ease.inOutCubic(Ease.progress(Date().timeIntervalSince(at), 0, 0.45)))
    }

    private func stage(t: Double, finale: Double?) -> some View {
        let fade = finale.map { 1 - Ease.inOutCubic(Ease.progress($0, 0.35, 0.5)) } ?? 1
        return ZStack {
            // the dim over the desktop, with slow light under it
            ZStack {
                Ink.bg.opacity(0.78)
                Aurora(t: (finale ?? 0) + t * 0.6 + Double(model.step.rawValue) * 3,
                       colors: [accent.opacity(0.10), Ink.coral.opacity(0.08), Color(hex: 0x2F45C8).opacity(0.07)],
                       base: .clear, intensity: 0.8)
            }
            .opacity(Ease.outCubic(Ease.progress(model.step == .wake ? t : 1, 0, 0.6)) * fade)
            .ignoresSafeArea()

            if model.step == .wake {
                WakeScene(model: model, t: t, film: film, primary: { model.go(.ears) }, later: actions.later)
                    .opacity(fade)
            } else {
                if model.previous == .wake, t < 0.45 {
                    let p = Ease.inOutCubic(Ease.progress(t, 0, 0.45))
                    WakeScene(model: model, t: 9, film: film, primary: {}, later: {})
                        .opacity(1 - p).blur(radius: p * 14).scaleEffect(1 + p * 0.04).offset(y: -p * 30)
                        .allowsHitTesting(false)
                }
                card(t: t, finale: finale)
            }
        }
        .environment(\.stageAccent, accent)
    }

    // MARK: card

    private func card(t: Double, finale: Double?) -> some View {
        // the finale: the card shrinks into Pip's home at the top center of the screen
        let f = finale.map { Ease.inOutCubic(Ease.progress($0, 0, 0.55)) } ?? 0
        let height = (stageSize?.height ?? NSScreen.main?.frame.height ?? 900)
        let travel = -(height / 2 - 40)
        let arrive = Ease.outCubic(Ease.progress(model.previous == .wake ? t : 1, 0.15, 0.6))
        return VStack(spacing: 0) {
            progress(t: t)
            HStack(spacing: 0) {
                ZStack(alignment: .topLeading) {
                    if let previous = model.previous, t < 0.18, previous != .wake {
                        sceneBody(previous, t: 10).opacity(1 - t / 0.18).blur(radius: t / 0.18 * 8).offset(y: -t / 0.18 * 10)
                            .allowsHitTesting(false)
                    }
                    sceneBody(model.step, t: t - 0.08)
                }
                .frame(width: 452, alignment: .topLeading)
                .frame(maxHeight: .infinity, alignment: .topLeading)
                .padding(.leading, 48).padding(.top, 40).padding(.bottom, 36)
                Spacer(minLength: 0)
                preview(t: t)
                    .frame(width: 330)
                    .frame(maxHeight: .infinity)
                    .padding(24)
            }
        }
        .frame(width: 880, height: 560)
        .background(Ink.bg)
        .overlay(Rectangle().stroke(Ink.rule, lineWidth: 1))
        .overlay(PlusMarks(inset: 14))
        .shadow(color: .black.opacity(0.45), radius: 40, y: 20)
        .scaleEffect((0.96 + 0.04 * arrive) * (1 - 0.94 * f))
        .opacity(arrive * (1 - Ease.progress(finale ?? 0, 0.3, 0.25)))
        .blur(radius: (1 - arrive) * 10)
        .offset(y: travel * f)
    }

    private func progress(t: Double) -> some View {
        let current = model.step.rawValue
        return HStack(spacing: 4) {
            ForEach(1...OnboardingStep.counted, id: \.self) { i in
                GeometryReader { g in
                    ZStack(alignment: .leading) {
                        Rectangle().fill(Ink.rule)
                        if i < current {
                            Rectangle().fill(accent)
                        } else if i == current {
                            // the current segment fills in four steps: the one digital tic
                            let p = (Ease.progress(t, 0.1, 0.4) * 4).rounded(.down) / 4
                            Rectangle().fill(accent).frame(width: g.size.width * p)
                        }
                    }
                }
                .frame(height: 3)
            }
        }
        .padding(.horizontal, 24).padding(.top, 20)
    }

    // MARK: scenes

    @ViewBuilder private func sceneBody(_ step: OnboardingStep, t: Double) -> some View {
        switch step {
        case .wake: EmptyView()
        case .ears: EarsScene(state: state, model: model, meter: meter, actions: actions, t: t)
        case .brain: BrainScene(state: state, model: model, actions: actions, t: t, film: film)
        case .eyes: PermissionScene(model: model, kind: .screen, t: t, title: "Let Pip see your screen",
                                    subtitle: "So Pip knows what you mean by “this” and finds what you name",
                                    points: ["Reads the window you are in", "Finds buttons and text by name",
                                             "Looks only while it works for you"],
                                    privacy: "Screenshots go only to the brain you picked",
                                    next: { model.go(.hands) }, back: { model.go(.brain) })
        case .hands: PermissionScene(model: model, kind: .accessibility, t: t, title: "Give Pip a hand",
                                     subtitle: "Lets Pip click, type and scroll for you",
                                     points: ["Presses buttons by name, not by guessing", "Types with real keys",
                                              "Esc twice stops it at any moment"],
                                     privacy: "Pip asks before anything you cannot undo",
                                     next: { model.go(.look) }, back: { model.go(.eyes) })
        case .look: LookScene(model: model, t: t, theme: themeBinding, film: film)
        case .shortcut: ShortcutScene(state: state, model: model, t: t)
        case .first: FirstScene(model: model, state: state, actions: actions, t: t)
        }
    }

    @AppStorage(PipTheme.key) private var themeRaw = PipTheme.classic.rawValue
    private var themeBinding: Binding<String> { $themeRaw }

    // MARK: preview

    private func preview(t: Double) -> some View {
        ZStack {
            Ink.surface
            PlusMarks(inset: 10)
            VStack(spacing: 22) {
                Spacer(minLength: 0)
                PipMascot(phase: previewPhase, level: meter.level, size: 150, animated: !film, time: film ? t : nil)
                readout(t: t)
                Spacer(minLength: 0)
            }
            .padding(20)
            VStack {
                HStack {
                    MonoLabel(text: "PIP-01 · \(model.step.code)")
                    Spacer()
                    MonoLabel(text: "\(model.step.rawValue)/\(OnboardingStep.counted)")
                }
                Spacer()
            }
            .padding(16)
        }
    }

    private var previewPhase: Phase {
        switch model.step {
        case .wake: return .idle
        case .ears:
            if !state.onboardingHeard.isEmpty { return .done }
            return model.granted[.microphone] == true ? .listening : .confirming
        case .brain:
            let check = state.brainChecks[model.selected]
            if model.demo || model.brainReady { return .done }
            return check != nil && check?.ok == nil ? .thinking : .idle
        case .eyes: return model.granted[.screen] == true ? .done : .confirming
        case .hands: return model.granted[.accessibility] == true ? .done : .confirming
        case .look: return [.idle, .listening, .acting, .done][Int(Date().timeIntervalSince1970 / 1.4) % 4]
        case .shortcut: return model.shortcutTried ? .done : .idle
        case .first: return .listening
        }
    }

    @ViewBuilder private func readout(t: Double) -> some View {
        let rows: [(String, String)] = {
            switch model.step {
            case .ears:
                let device = AVCaptureDevice.default(for: .audio)?.localizedName ?? "Default"
                return [("MIC", model.granted[.microphone] == true ? device : "Not allowed yet"),
                        ("SPEECH", "On this Mac")]
            case .brain:
                let info = state.brains.first { $0.id == model.selected }
                return [("BRAIN", model.demo ? "Demo" : info?.label ?? "—"),
                        ("MODEL", model.demo ? "Canned plan" : info?.model ?? "—"),
                        ("LATENCY", model.latency.map { "\($0) ms" } ?? "—")]
            case .eyes: return [("SCREEN", model.granted[.screen] == true ? "Allowed" : "Waiting")]
            case .hands: return [("HANDS", model.granted[.accessibility] == true ? "Allowed" : "Waiting")]
            case .look: return [("LOOK", (PipTheme(rawValue: themeRaw) ?? .classic).title)]
            case .shortcut: return [("SHORTCUT", state.shortcut)]
            case .first: return [("STATE", "Ready")]
            default: return []
            }
        }()
        VStack(spacing: 0) {
            ForEach(Array(rows.enumerated()), id: \.offset) { index, row in
                HStack {
                    MonoLabel(text: row.0)
                    Spacer()
                    Text(row.1).font(StageFont.mono(12)).foregroundStyle(Ink.text).lineLimit(1)
                }
                .padding(.vertical, 9)
                .overlay(alignment: .top) { if index > 0 { Rectangle().fill(Ink.rule).frame(height: 1) } }
                .rise(t, 0.2 + Double(index) * 0.06)
            }
        }
        .padding(.horizontal, 6)
    }
}

// MARK: - scene pieces

struct SceneHeader: View {
    var t: Double
    var label: String
    var title: String
    var subtitle: String

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            MonoLabel(text: label).rise(t, 0)
            RevealText(text: title, t: t, start: 0.06, stagger: 0.05, duration: 0.5, font: StageFont.display(34), color: Ink.text)
            Text(subtitle).font(StageFont.body(16)).foregroundStyle(Ink.muted)
                .fixedSize(horizontal: false, vertical: true)
                .rise(t, 0.17)
        }
    }
}

struct Privacy: View {
    var text: String

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: "lock").font(.system(size: 11))
            Text(text).font(StageFont.body(12))
        }
        .foregroundStyle(Ink.muted)
    }
}

struct WakeScene: View {
    @ObservedObject var model: OnboardingModel
    @Environment(\.stageAccent) private var accent
    var t: Double
    var film: Bool
    var primary: () -> Void
    var later: () -> Void

    var body: some View {
        let drop = Ease.spring(Ease.progress(t, 0.25, 0.9), bounce: 0.12)
        let phase: Phase = t < 1.15 ? .thinking : (t < 1.9 ? .listening : .done)
        return ZStack {
            VStack(spacing: 30) {
                PipMascot(phase: phase, level: t < 1.9 ? 0.35 + sin(t * 9) * 0.2 : 0, size: 168,
                          animated: !film, time: film ? t : nil)
                    .offset(y: (1 - drop) * -420)
                    .opacity(Ease.progress(t, 0.2, 0.2))
                VStack(spacing: 14) {
                    RevealText(text: "Hi, I'm Pip", t: t, start: 1.15, stagger: 0.09, duration: 0.6,
                               font: StageFont.display(56), color: Ink.text, alignment: .center)
                        .frame(width: 720)
                    Text("I hear you, see your screen and use your Mac for you, while you are still talking")
                        .font(StageFont.body(18)).foregroundStyle(Ink.muted)
                        .multilineTextAlignment(.center).frame(width: 520)
                        .rise(t, 1.65)
                }
                Button("Let's go", action: primary)
                    .buttonStyle(PrimaryStyle())
                    .keyboardShortcut(.defaultAction)
                    .rise(t, 2.15)
            }
            VStack {
                Spacer()
                HStack {
                    MonoLabel(text: "PIP-01 · SETUP").rise(t, 2.3)
                    Spacer()
                    Button("Set up later", action: later).buttonStyle(LinkStyle()).rise(t, 2.3)
                }
                .padding(32)
            }
        }
    }
}

struct EarsScene: View {
    @Environment(\.stageAccent) private var accent
    @ObservedObject var state: AppState
    @ObservedObject var model: OnboardingModel
    @ObservedObject var meter: AudioMeter
    var actions: OnboardingActions
    var t: Double

    var body: some View {
        let allowed = model.granted[.microphone] == true
        let heard = state.onboardingHeard
        let live = heard.isEmpty ? state.transcript : heard
        let quiet = allowed && live.isEmpty && (model.listeningSince.map { Date().timeIntervalSince($0) > 5 } ?? false)
        return VStack(alignment: .leading, spacing: 0) {
            SceneHeader(t: t, label: "01 · Ears", title: "Say hi to Pip",
                        subtitle: allowed ? "Say anything, for example “Hi Pip”. Words appear as you speak"
                                          : "Pip needs the microphone to hear what you ask")
            Spacer(minLength: 18)
            ZStack(alignment: .topLeading) {
                Rectangle().fill(Ink.surface)
                if allowed {
                    VStack(alignment: .leading, spacing: 12) {
                        if live.isEmpty {
                            Text(quiet ? "Can't hear you. Check the input in Control Center" : "Listening…")
                                .font(StageFont.body(17)).foregroundStyle(quiet ? Ink.coral : Ink.muted)
                        } else {
                            Text(live).font(StageFont.display(24)).foregroundStyle(Ink.text)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        if !heard.isEmpty {
                            HStack(spacing: 8) {
                                Rectangle().fill(accent).frame(width: 8, height: 8)
                                MonoLabel(text: "Pip heard you", color: accent)
                            }
                        }
                    }
                    .padding(20)
                } else {
                    Text("macOS asks once. You can change it later in System Settings")
                        .font(StageFont.body(14)).foregroundStyle(Ink.muted).padding(20)
                }
            }
            .frame(height: 150)
            .rise(t, 0.25)
            Spacer(minLength: 18)
            Privacy(text: "Speech becomes text on this Mac").rise(t, 0.3)
            Spacer(minLength: 22)
            HStack(spacing: 12) {
                Button("Back") { model.go(.wake) }.buttonStyle(GhostStyle()).keyboardShortcut(.cancelAction)
                Spacer()
                if allowed && heard.isEmpty {
                    Button("Skip") { model.go(.brain) }.buttonStyle(LinkStyle())
                }
                if allowed {
                    Button("Continue") { model.go(.brain) }.buttonStyle(PrimaryStyle())
                        .keyboardShortcut(.defaultAction).disabled(heard.isEmpty)
                } else {
                    Button("Allow microphone") { model.request(.microphone) }.buttonStyle(PrimaryStyle())
                        .keyboardShortcut(.defaultAction)
                }
            }
            .rise(t, 0.33)
        }
        .onAppear { if allowed { start() } }
        .onChange(of: allowed) { _, now in if now { start() } }
    }

    private func start() {
        model.listeningSince = Date()
        actions.listen()
    }
}

struct BrainScene: View {
    @Environment(\.stageAccent) private var accent
    @ObservedObject var state: AppState
    @ObservedObject var model: OnboardingModel
    var actions: OnboardingActions
    var t: Double
    var film: Bool

    var body: some View {
        let info = state.brains.first { $0.id == model.selected }
        let check = state.brainChecks[model.selected]
        let checking = check != nil && check?.ok == nil && model.checkSentAt != nil
        return VStack(alignment: .leading, spacing: 0) {
            SceneHeader(t: t, label: "02 · Brain", title: "Pick Pip's brain",
                        subtitle: "Who does the thinking. You can switch any time")
            Spacer(minLength: 16)
            VStack(spacing: 0) {
                ForEach(Array(state.brains.enumerated()), id: \.element.id) { index, brain in
                    row(title: short(brain), note: tag(brain), picked: !model.demo && model.selected == brain.id) {
                        model.demo = false
                        model.selected = brain.id
                        model.key = ""
                        model.latency = nil
                        model.brainReady = state.brainChecks[brain.id]?.ok == true
                    }
                    .rise(t, 0.22 + Double(index) * 0.03)
                }
                row(title: "Try without a key", note: "Demo, touches nothing", picked: model.demo) {
                    model.demo = true
                    actions.setDemo(true)
                }
                .rise(t, 0.22 + Double(state.brains.count) * 0.03)
            }
            .overlay(Rectangle().stroke(Ink.rule, lineWidth: 1))
            Spacer(minLength: 14)
            if !model.demo, let info {
                HStack(spacing: 10) {
                    keyField(info)
                    if let url = info.keyURL.flatMap(URL.init(string:)) {
                        if film {
                            Text("Get a key ↗").font(StageFont.body(13)).foregroundStyle(Ink.muted)
                        } else {
                            Button("Get a key ↗") { NSWorkspace.shared.open(url) }.buttonStyle(LinkStyle())
                        }
                    }
                }
                .rise(t, 0.4)
                Spacer(minLength: 10)
                Group {
                    if checking {
                        Shimmer(text: "Checking the key with a real request…", t: t)
                    } else if let check, check.ok == true || model.brainReady {
                        HStack(spacing: 8) {
                            Rectangle().fill(accent).frame(width: 8, height: 8)
                            Text("Works\(model.latency.map { " · answered in \($0) ms" } ?? "")")
                                .font(StageFont.body(13)).foregroundStyle(accent)
                        }
                    } else if let check, check.ok == false {
                        Text(check.detail).font(StageFont.body(13)).foregroundStyle(Ink.coral).lineLimit(2)
                    } else {
                        Privacy(text: "Your key stays in this Mac's Keychain")
                    }
                }
                .frame(height: 18, alignment: .leading)
            } else {
                Privacy(text: "Demo mode shows a sample plan and never touches your apps")
            }
            Spacer(minLength: 16)
            HStack(spacing: 12) {
                Button("Back") { model.go(.ears) }.buttonStyle(GhostStyle()).keyboardShortcut(.cancelAction)
                Spacer()
                if model.demo || model.brainReady {
                    Button("Continue") { model.go(.eyes) }.buttonStyle(PrimaryStyle()).keyboardShortcut(.defaultAction)
                } else {
                    Button("Set up later") { model.go(.eyes) }.buttonStyle(LinkStyle())
                    Button(checking ? "Checking" : "Check") { send(info) }
                        .buttonStyle(PrimaryStyle()).keyboardShortcut(.defaultAction)
                        .disabled(checking || !state.connected)
                }
            }
            .rise(t, 0.45)
        }
        .onChange(of: check) { _, now in
            guard let now, now.ok == true, !model.brainReady, let info else { return }
            model.latency = model.checkSentAt.map { Int(Date().timeIntervalSince($0) * 1000) }
            model.brainReady = true
            model.key = ""
            actions.useBrain(info.id, info.model, nil)  // a key that works becomes the brain at once
            if UserDefaults.standard.bool(forKey: "demoMode") { actions.setDemo(false) }
        }
    }

    private func send(_ info: BrainInfo?) {
        guard let info else { return }
        let key = model.key.trimmingCharacters(in: .whitespacesAndNewlines)
        model.brainReady = false
        model.checkSentAt = Date()
        actions.checkBrain(info.id, info.model, key.isEmpty ? nil : key)
    }

    private func short(_ brain: BrainInfo) -> String {
        brain.label.replacingOccurrences(of: " (Anthropic)", with: "")
    }

    private func tag(_ brain: BrainInfo) -> String {
        switch brain.id {
        case "claude": return brain.hasKey ? "Recommended · key saved" : "Recommended"
        case "cerebras": return "Fastest"
        case "ollama": return "Free, on this Mac"
        default: return brain.hasKey ? "Key saved" : ""
        }
    }

    private func row(title: String, note: String, picked: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 12) {
                Rectangle().fill(picked ? accent : Color.clear).frame(width: 8, height: 8)
                    .overlay(Rectangle().stroke(picked ? accent : Ink.muted.opacity(0.6), lineWidth: 1))
                Text(title).font(StageFont.body(14, picked ? .semibold : .regular)).foregroundStyle(Ink.text)
                Spacer()
                Text(note).font(StageFont.body(12)).foregroundStyle(Ink.muted)
            }
            .padding(.horizontal, 14)
            .frame(height: 34)
            .background(picked ? Ink.raised : Color.clear)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    @ViewBuilder private func keyField(_ info: BrainInfo) -> some View {
        let placeholder = info.hasKey ? "Saved. Paste a new key to replace it"
                                      : (info.needsKey ? "Paste your API key" : "Optional key (or ant auth login)")
        ZStack(alignment: .leading) {
            Rectangle().fill(Ink.surface)
            if film {
                Text(model.key.isEmpty ? placeholder : String(repeating: "•", count: min(model.key.count, 28)))
                    .font(StageFont.mono(13)).foregroundStyle(model.key.isEmpty ? Ink.muted : Ink.text).padding(.horizontal, 12)
            } else {
                SecureField(placeholder, text: $model.key)
                    .textFieldStyle(.plain).font(StageFont.mono(13)).foregroundStyle(Ink.text)
                    .padding(.horizontal, 12)
                    .onSubmit { send(info) }
            }
        }
        .frame(height: 36)
        .overlay(Rectangle().stroke(Ink.rule, lineWidth: 1))
    }
}

struct PermissionScene: View {
    @Environment(\.stageAccent) private var accent
    @ObservedObject var model: OnboardingModel
    var kind: PermissionKind
    var t: Double
    var title: String
    var subtitle: String
    var points: [String]
    var privacy: String
    var next: () -> Void
    var back: () -> Void

    var body: some View {
        let ok = model.granted[kind] == true
        let label = kind == .screen ? "03 · Eyes" : "04 · Hands"
        return VStack(alignment: .leading, spacing: 0) {
            SceneHeader(t: t, label: label, title: title, subtitle: subtitle)
            Spacer(minLength: 18)
            VStack(alignment: .leading, spacing: 10) {
                ForEach(Array(points.enumerated()), id: \.offset) { index, point in
                    HStack(spacing: 12) {
                        Text(String(format: "%02d", index + 1)).font(StageFont.mono(11)).foregroundStyle(Ink.muted)
                        Text(point).font(StageFont.body(15)).foregroundStyle(Ink.text)
                    }
                    .rise(t, 0.24 + Double(index) * 0.05)
                }
            }
            Spacer(minLength: 18)
            HStack {
                Text(kind.title).font(StageFont.body(14, .semibold)).foregroundStyle(Ink.text)
                Spacer()
                if ok {
                    HStack(spacing: 8) {
                        Rectangle().fill(accent).frame(width: 8, height: 8)
                        MonoLabel(text: "Allowed", color: accent)
                    }
                } else {
                    Shimmer(text: model.asked.contains(kind) ? "Waiting for System Settings…" : "Not allowed yet", t: t,
                            font: StageFont.mono(11))
                }
            }
            .padding(.horizontal, 14)
            .frame(height: 42)
            .background(Ink.surface)
            .rise(t, 0.4)
            Spacer(minLength: 12)
            if kind == .screen && model.asked.contains(.screen) && !ok {
                Text("If macOS asks to quit and reopen Pip, do it: setup continues right here")
                    .font(StageFont.body(12)).foregroundStyle(Ink.muted)
            } else {
                Privacy(text: privacy).rise(t, 0.45)
            }
            Spacer(minLength: 20)
            HStack(spacing: 12) {
                Button("Back", action: back).buttonStyle(GhostStyle()).keyboardShortcut(.cancelAction)
                Spacer()
                if ok {
                    Button("Continue", action: next).buttonStyle(PrimaryStyle()).keyboardShortcut(.defaultAction)
                } else {
                    Button("Later", action: next).buttonStyle(LinkStyle())
                    Button(model.asked.contains(kind) ? "Open System Settings" : "Allow") { model.request(kind) }
                        .buttonStyle(PrimaryStyle()).keyboardShortcut(.defaultAction)
                }
            }
            .rise(t, 0.5)
        }
        .onChange(of: ok) { _, now in
            // granted in System Settings: a beat to see it, then on
            if now { DispatchQueue.main.asyncAfter(deadline: .now() + 0.7) { if model.granted[kind] == true { next() } } }
        }
    }
}

struct LookScene: View {
    @Environment(\.stageAccent) private var accent
    @ObservedObject var model: OnboardingModel
    var t: Double
    @Binding var theme: String
    var film: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            SceneHeader(t: t, label: "05 · Look", title: "Make Pip yours",
                        subtitle: "Pick a look. It changes only the drawing, never what Pip can do")
            Spacer(minLength: 20)
            HStack(spacing: 10) {
                ForEach(Array(PipTheme.allCases.enumerated()), id: \.element) { index, look in
                    Button {
                        guard theme != look.rawValue else { return }
                        model.themeFrom = PipTheme(rawValue: theme) ?? .classic
                        model.themeChangedAt = Date()
                        theme = look.rawValue
                    } label: {
                        VStack(spacing: 12) {
                            PipMascot(phase: .idle, size: 72, animated: false, time: 0.3, theme: look)
                            Text(look.title).font(StageFont.body(12, .medium)).foregroundStyle(Ink.text)
                        }
                        .frame(maxWidth: .infinity)
                        .frame(height: 138)
                        .background(theme == look.rawValue ? Ink.raised : Ink.surface)
                        .overlay(Rectangle().stroke(theme == look.rawValue ? accent : Ink.rule, lineWidth: 1))
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .rise(t, 0.24 + Double(index) * 0.06)
                }
            }
            Spacer(minLength: 16)
            Privacy(text: "Change it any time: Settings → Pip → Look").rise(t, 0.42)
            Spacer(minLength: 20)
            HStack(spacing: 12) {
                Button("Back") { model.go(.hands) }.buttonStyle(GhostStyle()).keyboardShortcut(.cancelAction)
                Spacer()
                Button("Continue") { model.go(.shortcut) }.buttonStyle(PrimaryStyle()).keyboardShortcut(.defaultAction)
            }
            .rise(t, 0.48)
        }
    }
}

struct ShortcutScene: View {
    @Environment(\.stageAccent) private var accent
    static let names = ["⌃": "control", "⌥": "option", "⌘": "command", "⇧": "shift", "⇪": "caps"]
    @ObservedObject var state: AppState
    @ObservedObject var model: OnboardingModel
    var t: Double

    var body: some View {
        let keys = state.shortcut.map { String($0) }.reduce(into: [String]()) { parts, ch in
            // "⌃Space" → ["⌃", "Space"]: symbols are keys of their own, letters stay together
            if ch.unicodeScalars.first.map({ CharacterSet.letters.contains($0) }) == true, let last = parts.last,
               last.unicodeScalars.first.map({ CharacterSet.letters.contains($0) }) == true {
                parts[parts.count - 1] += ch
            } else {
                parts.append(ch)
            }
        }
        return VStack(alignment: .leading, spacing: 0) {
            SceneHeader(t: t, label: "06 · Shortcut", title: "Your shortcut to Pip",
                        subtitle: "Show or hide Pip from anywhere. Try it now")
            Spacer(minLength: 22)
            HStack(spacing: 10) {
                ForEach(Array(keys.enumerated()), id: \.offset) { index, key in
                    VStack(spacing: 6) {
                        Text(key).font(StageFont.display(key.count > 1 ? 22 : 28)).foregroundStyle(Ink.text)
                        if let name = Self.names[key] { MonoLabel(text: name) }
                    }
                        .padding(.horizontal, key.count > 1 ? 26 : 0)
                        .frame(minWidth: 84, minHeight: 84)
                        .background(Ink.surface)
                        .overlay(Rectangle().stroke(model.shortcutTried ? accent : Ink.rule, lineWidth: 1))
                        .rise(t, 0.24 + Double(index) * 0.07)
                }
            }
            Spacer(minLength: 16)
            Group {
                if model.shortcutTried {
                    HStack(spacing: 8) {
                        Rectangle().fill(accent).frame(width: 8, height: 8)
                        Text("That's it").font(StageFont.body(14)).foregroundStyle(accent)
                    }
                } else {
                    Shimmer(text: "Press \(state.shortcut) twice", t: t, font: StageFont.body(14))
                }
            }
            .rise(t, 0.4)
            Spacer(minLength: 20)
            HStack(spacing: 12) {
                Button("Back") { model.go(.look) }.buttonStyle(GhostStyle()).keyboardShortcut(.cancelAction)
                Spacer()
                Button("Continue") { model.go(.first) }.buttonStyle(PrimaryStyle()).keyboardShortcut(.defaultAction)
            }
            .rise(t, 0.46)
        }
        .onChange(of: state.visible) { _, _ in model.shortcutTried = true }
    }
}

struct FirstScene: View {
    @Environment(\.stageAccent) private var accent
    @ObservedObject var model: OnboardingModel
    @ObservedObject var state: AppState
    var actions: OnboardingActions
    var t: Double

    static let ideas = ["Open Calculator and work out 18% of 64", "Make a note that says hello", "What is on my screen?"]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            SceneHeader(t: t, label: "07 · First task", title: "Ask Pip to do something",
                        subtitle: "Pick one, or close this and just say what you want")
            Spacer(minLength: 18)
            VStack(alignment: .leading, spacing: 8) {
                ForEach(Array(Self.ideas.enumerated()), id: \.offset) { index, idea in
                    Button { finish(idea) } label: {
                        HStack(spacing: 12) {
                            Text("“").font(StageFont.display(20)).foregroundStyle(accent)
                            Text(idea).font(StageFont.body(15)).foregroundStyle(Ink.text)
                            Spacer()
                            Text("↗").font(StageFont.mono(12)).foregroundStyle(Ink.muted)
                        }
                        .padding(.horizontal, 14)
                        .frame(height: 44)
                        .background(Ink.surface)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .rise(t, 0.24 + Double(index) * 0.06)
                }
            }
            Spacer(minLength: 16)
            Privacy(text: "Esc twice stops Pip at any moment").rise(t, 0.44)
            Spacer(minLength: 20)
            HStack(spacing: 12) {
                Button("Back") { model.go(.shortcut) }.buttonStyle(GhostStyle()).keyboardShortcut(.cancelAction)
                Spacer()
                Button("Finish") { finish(nil) }.buttonStyle(PrimaryStyle()).keyboardShortcut(.defaultAction)
            }
            .rise(t, 0.5)
        }
    }

    private func finish(_ task: String?) {
        guard model.finishingAt == nil else { return }
        model.firstTask = task
        model.finishingAt = Date()
        // the card flies home, then the stage goes and the real widget takes over
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.95) { actions.finish(task) }
    }
}

// MARK: - window

final class StageWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

@MainActor
final class OnboardingWindow {
    private var window: StageWindow?
    private var blur: NSVisualEffectView?
    private let state: AppState
    private let actions: OnboardingActions
    let model = OnboardingModel()

    init(state: AppState, actions: OnboardingActions) {
        self.state = state
        self.actions = actions
    }

    var isOpen: Bool { window?.isVisible == true }

    func show(from start: OnboardingStep? = nil) {
        if let start {
            model.previous = nil
            model.step = start
            model.changedAt = Date()
        }
        model.finishingAt = nil
        let screen = NSScreen.main ?? NSScreen.screens.first
        let frame = screen?.frame ?? CGRect(x: 0, y: 0, width: 1440, height: 900)
        if window == nil {
            let window = StageWindow(contentRect: frame, styleMask: [.borderless], backing: .buffered, defer: false)
            window.isOpaque = false
            window.backgroundColor = .clear
            window.hasShadow = false
            window.level = .normal  // System Settings must be able to come in front of it
            window.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
            window.isReleasedWhenClosed = false
            let container = NSView(frame: CGRect(origin: .zero, size: frame.size))
            let blur = NSVisualEffectView(frame: container.bounds)
            blur.material = .fullScreenUI
            blur.blendingMode = .behindWindow
            blur.state = .active
            blur.appearance = NSAppearance(named: .darkAqua)
            blur.autoresizingMask = [.width, .height]
            container.addSubview(blur)
            let host = NSHostingView(rootView: OnboardingStage(state: state, model: model, meter: state.meter, actions: actions))
            host.frame = container.bounds
            host.autoresizingMask = [.width, .height]
            container.addSubview(host)
            window.contentView = container
            self.window = window
            self.blur = blur
        }
        window?.setFrame(frame, display: true)
        blur?.alphaValue = 0
        state.onboarding = true
        model.refresh()
        model.watch()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.6
            blur?.animator().alphaValue = 1
        }
    }

    func close() {
        model.stopWatching()
        state.onboarding = false
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = 0.35
            blur?.animator().alphaValue = 0
            window?.animator().alphaValue = 0
        }, completionHandler: { [weak self] in
            Task { @MainActor in
                self?.window?.orderOut(nil)
                self?.window?.alphaValue = 1
            }
        })
    }
}
