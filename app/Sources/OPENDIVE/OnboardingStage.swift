import AppKit
import AVFoundation
import SwiftUI

// The first run, between Perplexity's glass and Skydive's sky: Pip's own world is under water, light falls from the
// surface and glass bubbles rise through it. One window, scenes that dissolve into each other, serif statements,
// frosted glass panels and pill buttons in Pip's colour. Every scene is a function of its clock `t`, so the film
// renderer (`OnboardingFilm`) can draw any instant offscreen.

enum Sea {
    static let surface = Color(hex: 0x8ED2F0)
    static let upper = Color(hex: 0x2C82BA)
    static let mid = Color(hex: 0x0F4673)
    static let deep = Color(hex: 0x06182B)
    static let ink = Color(hex: 0x081A2A)       // text on Pip-coloured pills
    static let soft = Color.white.opacity(0.74)
    static let faint = Color.white.opacity(0.52)
}

private struct StageAccentKey: EnvironmentKey { static let defaultValue = PipTheme.classic.accent }
private struct FilmKey: EnvironmentKey { static let defaultValue = false }

extension EnvironmentValues {
    /// The stage's active colour: the chosen Pip's colour, blended over 0.45 s when the look changes.
    var stageAccent: Color {
        get { self[StageAccentKey.self] }
        set { self[StageAccentKey.self] = newValue }
    }

    /// Drawn offscreen for the film: no AppKit-backed views and no live materials.
    var stageFilm: Bool {
        get { self[FilmKey.self] }
        set { self[FilmKey.self] = newValue }
    }
}

enum StageFont {
    static func statement(_ size: CGFloat) -> Font { .system(size: size, weight: .regular, design: .serif) }
    static func body(_ size: CGFloat = 16, _ weight: Font.Weight = .regular) -> Font { .system(size: size, weight: weight) }
    static func small(_ size: CGFloat = 13) -> Font { .system(size: size) }
}

/// Enter: rise out of a blur. Headline, subtitle and controls follow each other by about 80 ms.
struct Rise: ViewModifier {
    var t: Double
    var delay: Double
    var duration = 0.56

    func body(content: Content) -> some View {
        let p = Ease.outQuint(Ease.progress(t, delay, duration * 1.25))
        content.opacity(Ease.outCubic(Ease.progress(t, delay, duration * 0.8)))
            .blur(radius: (1 - p) * 10).offset(y: (1 - p) * 22).scaleEffect(0.97 + 0.03 * p)
    }
}

extension View {
    func rise(_ t: Double, _ delay: Double, duration: Double = 0.56) -> some View {
        modifier(Rise(t: t, delay: delay, duration: duration))
    }
}

// MARK: - the sea

/// Pip's world: a deep blue gradient, slow shafts of light from the surface, glass bubbles rising, drifting specks.
struct Underwater: View {
    var t: Double

    private struct Bubble { let x: Double; let r: Double; let speed: Double; let phase: Double; let far: Bool }
    private static let bubbles: [Bubble] = [
        Bubble(x: 0.08, r: 70, speed: 14, phase: 0.10, far: true), Bubble(x: 0.88, r: 120, speed: 10, phase: 0.55, far: true),
        Bubble(x: 0.72, r: 46, speed: 22, phase: 0.30, far: false), Bubble(x: 0.18, r: 24, speed: 34, phase: 0.80, far: false),
        Bubble(x: 0.93, r: 16, speed: 40, phase: 0.20, far: false), Bubble(x: 0.30, r: 9, speed: 52, phase: 0.45, far: false),
        Bubble(x: 0.62, r: 12, speed: 48, phase: 0.92, far: false), Bubble(x: 0.81, r: 7, speed: 60, phase: 0.66, far: false),
        Bubble(x: 0.05, r: 11, speed: 44, phase: 0.37, far: false), Bubble(x: 0.47, r: 150, speed: 7, phase: 0.05, far: true),
        Bubble(x: 0.40, r: 6, speed: 58, phase: 0.15, far: false), Bubble(x: 0.97, r: 30, speed: 26, phase: 0.74, far: false),
    ]

    var body: some View {
        Canvas { context, size in
            let w = size.width, h = size.height
            context.fill(Path(CGRect(origin: .zero, size: size)), with: .linearGradient(
                Gradient(stops: [.init(color: Sea.upper, location: 0), .init(color: Sea.mid, location: 0.45),
                                 .init(color: Sea.deep, location: 1)]),
                startPoint: .zero, endPoint: CGPoint(x: 0, y: h)))
            // the lit surface far above
            context.fill(Path(CGRect(origin: .zero, size: size)),
                         with: .radialGradient(Gradient(colors: [Sea.surface.opacity(0.55), Sea.surface.opacity(0)]),
                                               center: CGPoint(x: w * 0.5, y: -h * 0.15), startRadius: 0, endRadius: h * 0.62))
            // shafts of light, swaying slowly
            context.drawLayer { layer in
                layer.addFilter(.blur(radius: 26))
                for i in 0..<6 {
                    let base = w * (0.12 + Double(i) * 0.16) + sin(t * 0.13 + Double(i) * 1.9) * w * 0.03
                    let spread = w * (0.05 + 0.02 * Double(i % 3))
                    var ray = Path()
                    ray.move(to: CGPoint(x: base - 10, y: -20))
                    ray.addLine(to: CGPoint(x: base + 18, y: -20))
                    ray.addLine(to: CGPoint(x: base + spread + h * 0.12, y: h * 0.95))
                    ray.addLine(to: CGPoint(x: base - spread + h * 0.12, y: h * 0.95))
                    ray.closeSubpath()
                    let a = 0.05 + 0.035 * (sin(t * 0.4 + Double(i) * 2.3) + 1) / 2
                    layer.fill(ray, with: .linearGradient(Gradient(colors: [Color.white.opacity(a), .clear]),
                                                          startPoint: CGPoint(x: base, y: 0), endPoint: CGPoint(x: base, y: h)))
                }
            }
            // far bubbles out of focus, near ones sharp
            context.drawLayer { layer in
                layer.addFilter(.blur(radius: 9))
                for b in Self.bubbles where b.far { draw(b, in: &layer, w: w, h: h) }
            }
            for b in Self.bubbles where !b.far { draw(b, in: &context, w: w, h: h) }
            // marine snow
            for i in 0..<46 {
                let seed = Double(i) * 12.9898
                let fx = (sin(seed) * 43758.5453).truncatingRemainder(dividingBy: 1)
                let fy = (sin(seed * 1.7) * 24634.6345).truncatingRemainder(dividingBy: 1)
                let x = abs(fx) * w + sin(t * 0.2 + seed) * 8
                let y = (abs(fy) * h + t * (4 + Double(i % 5))).truncatingRemainder(dividingBy: h)
                let r = 0.8 + Double(i % 3) * 0.5
                context.fill(Path(ellipseIn: CGRect(x: x, y: y, width: r * 2, height: r * 2)),
                             with: .color(.white.opacity(0.08 + 0.06 * Double(i % 4))))
            }
        }
    }

    private func draw(_ b: Bubble, in context: inout GraphicsContext, w: Double, h: Double) {
        let travel = h + b.r * 4
        let y = h + b.r * 2 - (t * b.speed + b.phase * travel).truncatingRemainder(dividingBy: travel)
        let x = b.x * w + sin(t * 0.7 + b.phase * 9) * (6 + b.r * 0.08)
        let rect = CGRect(x: x - b.r, y: y - b.r, width: b.r * 2, height: b.r * 2)
        let circle = Path(ellipseIn: rect)
        context.fill(circle, with: .radialGradient(Gradient(colors: [Color.white.opacity(0.03), Color.white.opacity(0.16)]),
                                                   center: CGPoint(x: x, y: y), startRadius: b.r * 0.2, endRadius: b.r))
        context.stroke(circle, with: .color(.white.opacity(0.34)), lineWidth: max(0.8, b.r * 0.025))
        let glint = CGRect(x: x - b.r * 0.62, y: y - b.r * 0.66, width: b.r * 0.46, height: b.r * 0.28)
        context.fill(Path(ellipseIn: glint), with: .color(.white.opacity(0.62)))
        var rim = Path()
        rim.addArc(center: CGPoint(x: x, y: y), radius: b.r * 0.82, startAngle: .degrees(20), endAngle: .degrees(80), clockwise: false)
        context.stroke(rim, with: .color(.white.opacity(0.22)), lineWidth: max(0.8, b.r * 0.04))
    }
}

// MARK: - controls

struct TextLink: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(StageFont.small(13))
            .foregroundStyle(Sea.faint.opacity(configuration.isPressed ? 0.5 : 1))
            .contentShape(Rectangle())
    }
}

/// Text with a soft light band sweeping across it, for work in progress ("Checking the key…").
struct Shimmer: View {
    var text: String
    var t: Double
    var font = StageFont.small(13)

    var body: some View {
        Text(text).font(font).foregroundStyle(Sea.faint)
            .overlay(
                GeometryReader { g in
                    let x = (t.truncatingRemainder(dividingBy: 1.6) / 1.6) * (g.size.width + 80) - 40
                    LinearGradient(colors: [.clear, .white, .clear], startPoint: .leading, endPoint: .trailing)
                        .frame(width: 60)
                        .offset(x: x)
                }
                .mask(Text(text).font(font))
            )
    }
}

struct Statement: View {
    var text: String
    var t: Double
    var start = 0.05
    var size: CGFloat = 46

    var body: some View {
        RevealText(text: text, t: t, start: start, stagger: 0.06, duration: 0.6, font: StageFont.statement(size),
                   color: .white, alignment: .center)
    }
}

struct Lead: View {
    var text: String
    var t: Double
    var delay = 0.2

    var body: some View {
        Text(text).font(StageFont.body(17)).foregroundStyle(Sea.soft)
            .multilineTextAlignment(.center).fixedSize(horizontal: false, vertical: true)
            .rise(t, delay)
    }
}

struct Privacy: View {
    var text: String

    var body: some View {
        HStack(spacing: 7) {
            Image(systemName: "lock.fill").font(.system(size: 10))
            Text(text).font(StageFont.small(12))
        }
        .foregroundStyle(Sea.faint)
    }
}

struct Status: View {
    var ok: Bool
    var text: String
    @Environment(\.stageAccent) private var accent

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: ok ? "checkmark.circle.fill" : "circle.dotted").font(.system(size: 13))
                .foregroundStyle(ok ? accent : Sea.faint)
            Text(text).font(StageFont.small(13)).foregroundStyle(ok ? .white : Sea.faint)
        }
    }
}

// MARK: - the stage

/// What a still or a film frame shows instead of the live clock.
struct StageFrame {
    var t: Double           // seconds since the current scene began
    var finale: Double?     // seconds since the finale began
    var sea: Double = 0     // seconds since setup opened: the sea's own clock
}

struct OnboardingStage: View {
    @ObservedObject var state: AppState
    @ObservedObject var model: OnboardingModel
    @ObservedObject var meter: AudioMeter
    var actions: OnboardingActions
    var frame: StageFrame? = nil
    @AppStorage(PipTheme.key) private var themeRaw = PipTheme.classic.rawValue

    static let size = CGSize(width: 1120, height: 720)
    static let opened = Date()
    /// How far the plankton rushes ahead each time the camera travels to the next scene (seconds of flow).
    static let travel = 3.2
    static let travelTime = 1.5

    var body: some View {
        if let frame {
            stage(t: frame.t, finale: frame.finale, sea: frame.sea)
        } else {
            TimelineView(.animation(minimumInterval: 1.0 / 60)) { timeline in
                let now = timeline.date
                stage(t: now.timeIntervalSince(model.changedAt),
                      finale: model.finishingAt.map { now.timeIntervalSince($0) },
                      sea: now.timeIntervalSince(Self.opened))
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

    private func stage(t: Double, finale: Double?, sea: Double) -> some View {
        let dim = finale.map { Ease.inOutCubic(Ease.progress($0, 0, 0.4)) } ?? 0
        // the camera travels through the sea from the last scene's view to this one's, and the plankton rushes past
        let travel = Ease.inOutCubic(Ease.progress(t, 0, Self.travelTime))
        let from = SeaCamera.of(model.previous ?? model.step)
        let to = SeaCamera.of(model.step)
        var camera = SeaCamera.mix(from, to, travel)
        // the glows change faster than the camera travels, in step with the scenes
        let fade = Ease.inOutCubic(Ease.progress(t, 0, 0.6))
        camera.glowA = from.glowA + (to.glowA - from.glowA) * fade
        camera.glowB = from.glowB + (to.glowB - from.glowB) * fade
        let rush = finale.map { pow(Ease.progress($0, 0, 1.2), 2) * 5 } ?? 0
        if let finale {  // the finale: the light gathers and goes dark behind Pip's pill
            let k = Ease.inOutCubic(Ease.progress(finale, 0, 0.9))
            camera.zoom *= 1 + 0.6 * k
            camera.glow *= 1 - 0.85 * k
            camera.glowA *= 1 - 0.9 * k
            camera.glowB *= 1 - 0.9 * k
            camera.spot.z *= 1 - 0.35 * k
        }
        let flow = sea + Self.travel * (Double(max(0, model.moves - 1)) + (model.moves > 0 ? travel : 0)) + rush
        let voice = (model.step == .ears || model.step == .first) ? meter.level : 0
        return ZStack {
            DeepSeaView(time: flow, camera: camera, energy: voice, accent: accent)
                .opacity(1 - (finale.map { Ease.inOutCubic(Ease.progress($0, 0.2, 0.3)) } ?? 0))
            ZStack {
                // a dive: going on, the scene before comes toward you and dissolves while the next one surfaces from
                // the depth; going back, the other way round
                let back = (model.previous?.rawValue ?? 0) > model.step.rawValue
                if let previous = model.previous, t < 0.5 {
                    let k = Ease.inOutCubic(Ease.progress(t, 0, 0.5))
                    scene(previous, t: 12)
                        .scaleEffect(1 + (back ? -0.06 : 0.09) * k)
                        .opacity(1 - k).blur(radius: k * 16)
                        .allowsHitTesting(false)
                }
                let arrive = Ease.spring(Ease.progress(t, 0.08, 0.95), bounce: 0.12)
                scene(model.step, t: t - 0.14)
                    .scaleEffect(model.previous == nil ? 1 : (back ? 1.06 : 0.93) + (back ? -0.06 : 0.07) * arrive)
                if model.step != .wake {
                    GlassProgress(index: model.step.rawValue, from: model.previous.map(\.rawValue).flatMap { $0 >= 1 ? $0 : nil },
                                  count: OnboardingStep.counted, t: t)
                        .rise(t, 0.05, duration: 0.4)
                        .frame(maxHeight: .infinity, alignment: .top).padding(.top, 22)
                }
            }
            .opacity(1 - dim)
            .blur(radius: dim * 12)
            // the finale: everything gives way to Pip's pill, which is what stays on screen
            if let finale {
                HomePill(t: sea)
                    .opacity(Ease.progress(finale, 0.1, 0.3))
                    .scaleEffect(0.92 + 0.08 * Ease.spring(Ease.progress(finale, 0.1, 0.5), bounce: 0.3))
            }
        }
        .frame(width: Self.size.width, height: Self.size.height)
        .clipShape(RoundedRectangle(cornerRadius: 22, style: .continuous))
        .environment(\.stageAccent, accent)
        .environment(\.stageFilm, film)
        .environment(\.colorScheme, .dark)
    }

    @ViewBuilder private func scene(_ step: OnboardingStep, t: Double) -> some View {
        switch step {
        case .wake: WakeScene(t: t, next: { model.go(.ears) }, later: actions.later)
        case .ears: EarsScene(state: state, model: model, meter: meter, actions: actions, t: t)
        case .brain: BrainScene(state: state, model: model, actions: actions, t: t)
        case .eyes: PermissionScene(model: model, kind: .screen, t: t, title: "Let \(AssistantName.current) see your screen",
                                    line: "So \(AssistantName.current) knows what you mean by “this”",
                                    points: ["Reads the window you are in", "Finds buttons and text by their names",
                                             "Looks only while it works for you"],
                                    privacy: "Screenshots go only to the brain you picked",
                                    clip: "eyes", loop: 9.8, moments: [(0, "Finds Google among the favourites"),
                                                                       (3.2, "Reads the calendar: Friday, 4 pm"),
                                                                       (6.6, "Sees both years and joins them")],
                                    next: { model.go(.hands) }, back: { model.go(.brain) })
        case .hands: PermissionScene(model: model, kind: .accessibility, t: t, title: "Give \(AssistantName.current) a hand",
                                     line: "Lets \(AssistantName.current) click, type and scroll for you",
                                     points: ["Presses buttons by name, not by guessing", "Types with real keys",
                                              "Esc twice stops it at any moment"],
                                     privacy: "\(AssistantName.current) asks before anything you cannot undo",
                                     clip: "hands", loop: 9.5, moments: [(0, "Ticks off a reminder"),
                                                                         (3.2, "Opens a quick event in Calendar"),
                                                                         (6.3, "Places the text on the canvas")],
                                     next: { model.go(.look) }, back: { model.go(.eyes) })
        case .look: LookScene(model: model, t: t, theme: $themeRaw)
        case .shortcut: ShortcutScene(state: state, model: model, t: t)
        case .first: FirstScene(state: state, model: model, meter: meter, actions: actions, t: t)
        }
    }
}

/// Where Pip lives after setup: the pill at the top of the screen. The finale ends on it.
struct HomePill: View {
    var t: Double
    @Environment(\.stageAccent) private var accent

    var body: some View {
        HStack(spacing: 12) {
            PipMascot(phase: .done, size: 34, animated: false, time: t)
            Text("I'm up here whenever you need me").font(StageFont.body(15, .medium)).foregroundStyle(.white)
        }
        .padding(.leading, 10).padding(.trailing, 22)
        .frame(height: 54)
        .glass(27)
        .overlay(Capsule().strokeBorder(accent.opacity(0.6), lineWidth: 1))
    }
}

// MARK: - scenes

struct WakeScene: View {
    var t: Double
    var next: () -> Void
    var later: () -> Void
    @Environment(\.stageFilm) private var film
    @Environment(\.stageAccent) private var accent

    var body: some View {
        // Pip comes up out of the wave, says hello, then its hand flies a word into the sentence
        let rise = Ease.spring(Ease.progress(t, 0.25, 1.2), bounce: 0.12)
        let phase: Phase = t < 1.3 ? .thinking : (t < 2.0 ? .listening : .done)
        return ZStack {
            VStack(spacing: 0) {
                Spacer()
                ZStack {
                    Halo(color: accent, t: t, size: 360).opacity(Ease.outCubic(Ease.progress(t, 0.5, 1.4)))
                    PipMascot(phase: phase, level: t < 2.0 ? 0.35 + sin(t * 9) * 0.2 : 0, size: 170,
                              animated: !film, time: film ? t : nil)
                        .offset(y: (1 - rise) * 520)
                }
                .frame(height: 190)
                .padding(.bottom, 18)
                Statement(text: "Hi, I'm \(AssistantName.current)", t: t, start: 1.2, size: 76)
                    .frame(width: 760)
                ChipLine(t: t, start: 1.85)
                    .padding(.top, 8)
                Button("Let's go", action: next)
                    .buttonStyle(PillPrimary())
                    .keyboardShortcut(.defaultAction)
                    .rise(t, 3.0)
                    .padding(.top, 26)
                Spacer()
            }
            VStack {
                Spacer()
                HStack {
                    Text("Setup takes about two minutes").font(StageFont.small(12)).foregroundStyle(Sea.faint)
                    Spacer()
                    Button("Set up later", action: later).buttonStyle(TextLink())
                }
                .rise(t, 3.2)
                .padding(.horizontal, 30).padding(.bottom, 24)
            }
        }
    }
}

struct EarsScene: View {
    @ObservedObject var state: AppState
    @ObservedObject var model: OnboardingModel
    @ObservedObject var meter: AudioMeter
    var actions: OnboardingActions
    var t: Double
    @Environment(\.stageAccent) private var accent
    @Environment(\.stageFilm) private var film

    var body: some View {
        let allowed = model.granted[.microphone] == true
        let heard = state.onboardingHeard
        let live = heard.isEmpty ? state.transcript : heard
        let quiet = allowed && live.isEmpty && (model.listeningSince.map { Date().timeIntervalSince($0) > 5 } ?? false)
        return VStack(spacing: 0) {
            Spacer().frame(height: 92)
            Statement(text: "Say hi to \(AssistantName.current)", t: t, size: 52)
            Lead(text: allowed ? "Say anything. Your words appear as you speak" : "\(AssistantName.current) needs the microphone to hear what you ask",
                 t: t).frame(width: 520).padding(.top, 12)
            Spacer()
            // what you said, large, as you say it
            Group {
                if !live.isEmpty {
                    Text(live).font(StageFont.statement(36)).foregroundStyle(.white)
                        .multilineTextAlignment(.center).frame(width: 720)
                } else {
                    PipMascot(phase: allowed ? .listening : .confirming, level: meter.level, size: 120,
                              animated: !film, time: film ? t : nil)
                }
            }
            .frame(height: 130)
            .rise(t, 0.3)
            Spacer().frame(height: 28)
            // the composer, as Pip will look at the top of the screen
            HStack(spacing: 14) {
                Image(systemName: allowed ? "mic.fill" : "mic.slash").font(.system(size: 16))
                    .foregroundStyle(allowed ? accent : Sea.faint)
                Text(allowed ? (quiet ? Self.quietHint : (heard.isEmpty ? "Listening…" : "\(AssistantName.current) heard you"))
                             : "Allow the microphone to talk to \(AssistantName.current)")
                    .font(StageFont.body(16)).foregroundStyle(quiet ? accent : Sea.soft)
                Spacer()
                if allowed {
                    Levels(level: meter.level, accent: accent)
                } else {
                    Button("Allow") { model.request(.microphone) }.buttonStyle(PillPrimary()).keyboardShortcut(.defaultAction)
                        .scaleEffect(0.86)
                }
            }
            .padding(.leading, 22).padding(.trailing, allowed ? 22 : 6)
            .frame(width: 560, height: 62)
            .glass(31)
            // the composer swells and glows with the voice, like a drop of water taking the sound
            .shadow(color: accent.opacity(allowed ? 0.15 + 0.5 * meter.level : 0), radius: 18 + 26 * meter.level)
            .scaleEffect(allowed ? 1 + 0.045 * meter.level : 1)
            .rise(t, 0.36)
            Privacy(text: "Speech becomes text on this Mac").padding(.top, 16).rise(t, 0.42)
            Spacer()
            HStack {
                Button("Back") { model.go(.wake) }.buttonStyle(PillSecondary()).keyboardShortcut(.cancelAction)
                Spacer()
                if allowed {
                    if heard.isEmpty { Button("Skip") { model.go(.brain) }.buttonStyle(TextLink()).padding(.trailing, 14) }
                    Button("Continue") { model.go(.brain) }.buttonStyle(PillPrimary())
                        .keyboardShortcut(.defaultAction).disabled(heard.isEmpty)
                }
            }
            .padding(.horizontal, 30).padding(.bottom, 26)
            .rise(t, 0.5)
        }
        .onAppear { if allowed { start() } }
        .onChange(of: allowed) { _, now in if now { start() } }
    }

    /// Names the input Pip listens to, so a wrong one (a headset in a drawer, a display's microphone) is obvious.
    static var quietHint: String {
        if let name = AVCaptureDevice.default(for: .audio)?.localizedName {
            return "Can't hear you through “\(name)”. Pick the input in Control Center"
        }
        return "Can't hear you. Check the input in Control Center"
    }

    private func start() {
        model.listeningSince = Date()
        actions.listen()
    }
}

/// A small live level meter, as on a voice composer.
struct Levels: View {
    var level: Double
    var accent: Color

    var body: some View {
        HStack(spacing: 3) {
            ForEach(0..<5, id: \.self) { i in
                let shape = [0.4, 0.75, 1.0, 0.75, 0.4][i]
                Capsule().fill(accent)
                    .frame(width: 3, height: max(4, 22 * shape * min(1, 0.2 + level * 1.5)))
            }
        }
        .frame(height: 22)
    }
}

struct BrainScene: View {
    @ObservedObject var state: AppState
    @ObservedObject var model: OnboardingModel
    var actions: OnboardingActions
    var t: Double
    @Environment(\.stageAccent) private var accent
    @Environment(\.stageFilm) private var film

    var body: some View {
        let info = state.brains.first { $0.id == model.selected }
        let check = state.brainChecks[model.selected]
        let checking = check != nil && check?.ok == nil && model.checkSentAt != nil
        return VStack(spacing: 0) {
            Spacer().frame(height: 80)
            Statement(text: "Pick \(AssistantName.current)'s brain", t: t, size: 48)
            Lead(text: "The model that understands you and plans each step. Switch any time", t: t)
                .frame(width: 560).padding(.top, 10)
            Spacer().frame(height: 30)
            HStack(alignment: .top, spacing: 0) {
                VStack(spacing: 4) {
                    ForEach(Array(state.brains.enumerated()), id: \.element.id) { index, brain in
                        row(title: short(brain), note: tag(brain), picked: !model.demo && model.selected == brain.id) {
                            model.demo = false
                            model.selected = brain.id
                            model.key = ""
                            model.latency = nil
                            model.brainReady = state.brainChecks[brain.id]?.ok == true
                        }
                        .rise(t, 0.28 + Double(index) * 0.035)
                    }
                    row(title: "Try without a key", note: "A demo that touches nothing", picked: model.demo) {
                        model.demo = true
                        actions.setDemo(true)
                    }
                    .rise(t, 0.28 + Double(state.brains.count) * 0.035)
                }
                .frame(width: 400)
                .padding(14)
                Rectangle().fill(Color.white.opacity(0.12)).frame(width: 1).padding(.vertical, 18)
                VStack(alignment: .leading, spacing: 16) {
                    if model.demo {
                        Text("\(AssistantName.current) shows a sample plan on a sample request, and does not touch your apps")
                            .font(StageFont.body(15)).foregroundStyle(Sea.soft).fixedSize(horizontal: false, vertical: true)
                        Spacer()
                    } else if let info {
                        Text(info.note).font(StageFont.small(13)).foregroundStyle(Sea.faint)
                            .fixedSize(horizontal: false, vertical: true)
                        keyField(info)
                        if let url = info.keyURL.flatMap(URL.init(string:)) {
                            if film {
                                Text("Get a key ↗").font(StageFont.small(13)).foregroundStyle(Sea.soft)
                            } else {
                                Button("Get a key ↗") { NSWorkspace.shared.open(url) }.buttonStyle(TextLink())
                            }
                        }
                        Spacer()
                        Group {
                            if checking {
                                Shimmer(text: "Checking the key with a real request…", t: t)
                            } else if check?.ok == true || model.brainReady {
                                VStack(alignment: .leading, spacing: 2) {
                                    Status(ok: true, text: "It works")
                                    if let latency = model.latency {
                                        Text("\(latency) ms").font(StageFont.statement(34)).foregroundStyle(.white)
                                        Text("from question to first word").font(StageFont.small(12)).foregroundStyle(Sea.faint)
                                    }
                                }
                            } else if let check, check.ok == false {
                                Text(check.detail).font(StageFont.small(13)).foregroundStyle(accent).lineLimit(3)
                            } else {
                                Privacy(text: "Your key stays in this Mac's Keychain")
                            }
                        }
                    }
                }
                .frame(width: 330, alignment: .leading)
                .frame(maxHeight: .infinity, alignment: .top)
                .padding(22)
            }
            .frame(width: 790, height: 330)
            .glass(26)
            .rise(t, 0.24)
            Spacer()
            HStack {
                Button("Back") { model.go(.ears) }.buttonStyle(PillSecondary()).keyboardShortcut(.cancelAction)
                Spacer()
                if model.demo || model.brainReady {
                    Button("Continue") { model.go(.eyes) }.buttonStyle(PillPrimary()).keyboardShortcut(.defaultAction)
                } else {
                    Button("Set up later") { model.go(.eyes) }.buttonStyle(TextLink()).padding(.trailing, 14)
                    Button(checking ? "Checking" : "Check the key") { send(info) }
                        .buttonStyle(PillPrimary()).keyboardShortcut(.defaultAction)
                        .disabled(checking || !state.connected)
                }
            }
            .padding(.horizontal, 30).padding(.bottom, 26)
            .rise(t, 0.5)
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

    private func short(_ brain: BrainInfo) -> String { brain.label.replacingOccurrences(of: " (Anthropic)", with: "") }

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
                ZStack {
                    Circle().strokeBorder(picked ? accent : Color.white.opacity(0.35), lineWidth: 1.5)
                    if picked { Circle().fill(accent).padding(4) }
                }
                .frame(width: 16, height: 16)
                Text(title).font(StageFont.body(14, picked ? .semibold : .regular)).foregroundStyle(.white)
                Spacer()
                Text(note).font(StageFont.small(12)).foregroundStyle(Sea.faint)
            }
            .padding(.horizontal, 14)
            .frame(height: 36)
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Color.white.opacity(picked ? 0.1 : 0)))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    @ViewBuilder private func keyField(_ info: BrainInfo) -> some View {
        let placeholder = info.hasKey ? "Saved. Paste a new key to replace it"
                                      : (info.needsKey ? "Paste your API key" : "Key, or sign in with ant auth login")
        ZStack(alignment: .leading) {
            if film {
                Text(model.key.isEmpty ? placeholder : String(repeating: "•", count: min(model.key.count, 26)))
                    .font(StageFont.body(14)).foregroundStyle(model.key.isEmpty ? Sea.faint : .white)
            } else {
                SecureField(placeholder, text: $model.key)
                    .textFieldStyle(.plain).font(StageFont.body(14)).foregroundStyle(.white)
                    .onSubmit { send(info) }
            }
        }
        .padding(.horizontal, 14)
        .frame(maxWidth: .infinity, minHeight: 42, maxHeight: 42, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Sea.deep.opacity(0.45)))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(Color.white.opacity(0.18), lineWidth: 1))
    }
}

/// A permission, wide: why and what on the left, Pip doing it for real on the right (a looping clip from the demo, or
/// a drawing of it when the clip is not there). Granted in System Settings, it moves on by itself.
struct PermissionScene: View {
    @ObservedObject var model: OnboardingModel
    var kind: PermissionKind
    var t: Double
    var title: String
    var line: String
    var points: [String]
    var privacy: String
    var clip: String
    var loop: Double
    var moments: [(Double, String)]
    var next: () -> Void
    var back: () -> Void
    @Environment(\.stageAccent) private var accent

    var body: some View {
        let ok = model.granted[kind] == true
        return HStack(alignment: .center, spacing: 40) {
            VStack(alignment: .leading, spacing: 0) {
                Spacer()
                Text(kind == .screen ? "Eyes" : "Hands").font(StageFont.small(13)).foregroundStyle(accent).rise(t, 0)
                    .padding(.bottom, 10)
                RevealText(text: title, t: t, start: 0.06, stagger: 0.06, duration: 0.6, font: StageFont.statement(44),
                           color: .white)
                Text(line).font(StageFont.body(17)).foregroundStyle(Sea.soft).fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 12).rise(t, 0.22)
                VStack(alignment: .leading, spacing: 10) {
                    ForEach(Array(points.enumerated()), id: \.offset) { index, point in
                        HStack(alignment: .top, spacing: 10) {
                            Image(systemName: "checkmark").font(.system(size: 11, weight: .semibold)).foregroundStyle(accent)
                                .padding(.top, 3)
                            Text(point).font(StageFont.body(15)).foregroundStyle(.white)
                        }
                        .rise(t, 0.3 + Double(index) * 0.06)
                    }
                }
                .padding(.top, 22)
                Privacy(text: privacy).padding(.top, 18).rise(t, 0.5)
                HStack(spacing: 14) {
                    if ok {
                        Status(ok: true, text: "\(kind.title) is allowed")
                        Spacer()
                        Button("Continue", action: next).buttonStyle(PillPrimary()).keyboardShortcut(.defaultAction)
                    } else {
                        Button(model.asked.contains(kind) ? "Open System Settings" : "Allow \(kind.title)") { model.request(kind) }
                            .buttonStyle(PillPrimary()).keyboardShortcut(.defaultAction)
                        if model.asked.contains(kind) { Shimmer(text: "Waiting for System Settings…", t: t) }
                    }
                }
                .padding(.top, 26)
                .rise(t, 0.56)
                if kind == .screen && model.asked.contains(.screen) && !ok {
                    Text("If macOS asks to quit and reopen \(AssistantName.current), do it. Setup continues right here")
                        .font(StageFont.small(12)).foregroundStyle(Sea.faint).padding(.top, 12)
                }
                Spacer()
                HStack(spacing: 16) {
                    Button("Back", action: back).buttonStyle(PillSecondary()).keyboardShortcut(.cancelAction)
                    if !ok { Button("Later", action: next).buttonStyle(TextLink()) }
                }
                .padding(.bottom, 26)
                .rise(t, 0.6)
            }
            .frame(width: 400, alignment: .leading)
            DemoPanel(clip: clip, loop: loop, moments: moments, t: t, kind: kind, ok: ok)
                .frame(width: 590, height: 382)
                .rise(t, 0.12, duration: 0.9)
        }
        .padding(.leading, 56).padding(.trailing, 44)
        .onChange(of: ok) { _, now in
            if now { DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { if model.granted[kind] == true { next() } } }
        }
    }
}

/// Where the onboarding clips are: in the app bundle, or (running from the source tree) next to the code.
@MainActor
enum OnboardingClips {
    static func url(_ name: String) -> URL? {
        if let url = Bundle.main.url(forResource: name, withExtension: "mp4", subdirectory: "onboarding") { return url }
        // from the source tree: next to the harness the app points at, or above a `swift build` binary
        var roots: [URL] = []
        if let harness = HarnessLink.harnessPath { roots.append(URL(fileURLWithPath: harness).deletingLastPathComponent()) }
        var folder = Bundle.main.executableURL?.deletingLastPathComponent()
        for _ in 0..<5 {
            guard let current = folder else { break }
            roots.append(current)
            folder = current.deletingLastPathComponent()
        }
        for root in roots {
            for sub in ["app/Resources/onboarding", "Resources/onboarding"] {
                let url = root.appendingPathComponent(sub).appendingPathComponent("\(name).mp4")
                if FileManager.default.fileExists(atPath: url.path) { return url }
            }
        }
        return nil
    }
}

/// Pip at work, set in a pane of liquid glass that hangs turned toward the text: the demo clip on a loop (live) or
/// its frame at `t` (film), a caption that follows the clip's moments, and for the eyes a band of light that reads
/// across the screen each time a new moment starts.
struct DemoPanel: View {
    var clip: String
    var loop: Double
    var moments: [(Double, String)]
    var t: Double
    var kind: PermissionKind
    var ok: Bool
    @Environment(\.stageFilm) private var film
    @Environment(\.stageAccent) private var accent

    var body: some View {
        let url = OnboardingClips.url(clip)
        let clipTime = film ? max(0, t) : (url.flatMap { ClipClock.time($0) } ?? max(0, t))
        let local = clipTime.truncatingRemainder(dividingBy: loop)
        let index = moments.lastIndex { $0.0 <= local } ?? 0
        let since = local - (moments.isEmpty ? 0 : moments[index].0)
        let screen = RoundedRectangle(cornerRadius: 20, style: .continuous)
        let enter = Ease.spring(Ease.progress(t, 0.1, 1.2), bounce: 0.15)
        return ZStack(alignment: .bottomLeading) {
            Group {
                if let url {
                    if film { FilmFrame(url: url, t: max(0, t)) } else { LoopingVideo(url: url) }
                } else {
                    ZStack {
                        LinearGradient(colors: [Sea.surface.opacity(0.35), Sea.upper.opacity(0.2)], startPoint: .top, endPoint: .bottom)
                        PermissionArt(kind: kind, t: t, ok: false, accent: accent).scaleEffect(1.3)
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .overlay {
                if kind == .screen { ReadingLight(progress: Ease.inOutCubic(Ease.progress(since, 0.1, 1.5)), accent: accent) }
            }
            .clipShape(screen)
            if !moments.isEmpty { caption(index: index, since: since).padding(14) }
            if ok {
                Image(systemName: "checkmark.circle.fill").font(.system(size: 28)).foregroundStyle(accent)
                    .background(Circle().fill(Sea.ink).padding(3))
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topTrailing)
                    .padding(14)
                    .transition(.scale)
            }
        }
        .overlay { Rim(shape: screen, strength: 1.1).allowsHitTesting(false) }
        .shadow(color: accent.opacity(0.22), radius: 46)
        .shadow(color: Color.black.opacity(0.45), radius: 30, y: 16)
        .background {
            // the screen's light: it is part of this view, so it arrives, scales and leaves with the screen (behind the
            // shadows, which belong to the screen alone)
            GeometryReader { g in
                ScreenGlow(square: kind != .screen, t: t, screen: g.size)
                    .padding(-220)
            }
        }
        .scaleEffect(0.94 + 0.06 * enter)
    }

    /// What Pip is doing in the clip right now, in a glass chip; it changes with the clip's moment.
    private func caption(index: Int, since: Double) -> some View {
        let into = Ease.outCubic(Ease.progress(since, 0, 0.45))
        return HStack(spacing: 8) {
            Circle().fill(accent).frame(width: 7, height: 7).opacity(0.55 + 0.45 * (sin(t * 3) + 1) / 2)
                .shadow(color: accent, radius: 4)
            Text(moments[index].1)
                .font(StageFont.small(12.5)).foregroundStyle(.white)
                .opacity(into).blur(radius: (1 - into) * 5).offset(y: (1 - into) * 6)
            Text("\(index + 1)/\(moments.count)").font(.system(size: 11, weight: .medium).monospacedDigit())
                .foregroundStyle(Sea.faint)
        }
        .padding(.horizontal, 13).frame(height: 30)
        .background(Capsule().fill(Sea.deep.opacity(0.55)))
        .glassCapsule(clear: true, rim: 0.9)
    }
}

/// A band of light that sweeps across the screen: Pip reading it.
struct ReadingLight: View {
    var progress: Double
    var accent: Color

    var body: some View {
        GeometryReader { g in
            let x = -160 + (g.size.width + 320) * progress
            LinearGradient(stops: [.init(color: .clear, location: 0), .init(color: accent.opacity(0.10), location: 0.35),
                                   .init(color: .white.opacity(0.28), location: 0.5), .init(color: Color(hex: 0x9FE3FF).opacity(0.12), location: 0.62),
                                   .init(color: .clear, location: 1)],
                           startPoint: .leading, endPoint: .trailing)
                .frame(width: 160)
                .offset(x: x)
                .opacity(progress > 0 && progress < 1 ? 1 : 0)
                .blendMode(.plusLighter)
        }
        .allowsHitTesting(false)
    }
}

/// The playing clips' clocks, so a caption can follow the frame that is on screen.
@MainActor
enum ClipClock {
    final class Weak { weak var player: AVPlayer?; init(_ p: AVPlayer) { player = p } }
    static var players: [URL: Weak] = [:]

    static func time(_ url: URL) -> Double? {
        guard let player = players[url]?.player else { return nil }
        let seconds = CMTimeGetSeconds(player.currentTime())
        return seconds.isFinite ? seconds : nil
    }
}

/// A muted clip on a loop.
struct LoopingVideo: NSViewRepresentable {
    let url: URL

    func makeNSView(context: Context) -> LoopingVideoView { LoopingVideoView(url: url) }
    func updateNSView(_ view: LoopingVideoView, context: Context) {}
}

final class LoopingVideoView: NSView {
    private let playerLayer = AVPlayerLayer()
    private var looper: AVPlayerLooper?

    init(url: URL) {
        super.init(frame: .zero)
        wantsLayer = true
        let player = AVQueuePlayer()
        player.isMuted = true
        looper = AVPlayerLooper(player: player, templateItem: AVPlayerItem(url: url))
        MainActor.assumeIsolated { ClipClock.players[url] = ClipClock.Weak(player) }
        playerLayer.player = player
        playerLayer.videoGravity = .resizeAspectFill
        layer?.addSublayer(playerLayer)
        player.play()
    }

    required init?(coder: NSCoder) { nil }

    override func layout() {
        super.layout()
        playerLayer.frame = bounds
    }
}

/// The clip's frame at `t` (looped), for the offscreen film.
struct FilmFrame: View {
    let url: URL
    var t: Double
    private static var generators: [URL: (AVAssetImageGenerator, Double)] = [:]

    var body: some View {
        if let image = Self.frame(url, t) {
            Image(decorative: image, scale: 1).resizable().aspectRatio(contentMode: .fill)
        } else {
            Color.black
        }
    }

    static func frame(_ url: URL, _ t: Double) -> CGImage? {
        if generators[url] == nil {
            let asset = AVURLAsset(url: url)
            let generator = AVAssetImageGenerator(asset: asset)
            generator.requestedTimeToleranceBefore = .zero
            generator.requestedTimeToleranceAfter = .zero
            generator.maximumSize = CGSize(width: 1280, height: 800)
            generators[url] = (generator, max(0.1, CMTimeGetSeconds(asset.duration)))
        }
        guard let (generator, duration) = generators[url] else { return nil }
        let at = CMTime(seconds: t.truncatingRemainder(dividingBy: duration), preferredTimescale: 600)
        return try? generator.copyCGImage(at: at, actualTime: nil)
    }
}

/// What the permission enables, drawn in glass: a screen with a scanning light, or a cursor pressing a button.
struct PermissionArt: View {
    var kind: PermissionKind
    var t: Double
    var ok: Bool
    var accent: Color

    var body: some View {
        ZStack {
            if kind == .screen {
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color.white.opacity(0.1))
                    .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(Color.white.opacity(0.4), lineWidth: 1))
                    .overlay(alignment: .topLeading) {
                        VStack(alignment: .leading, spacing: 8) {
                            ForEach(0..<4, id: \.self) { i in
                                Capsule().fill(Color.white.opacity(0.35)).frame(width: [120, 160, 90, 140][i], height: 6)
                            }
                        }
                        .padding(18)
                    }
                    .overlay {
                        GeometryReader { g in
                            let y = (sin(t * 1.4) + 1) / 2 * g.size.height
                            Rectangle().fill(LinearGradient(colors: [.clear, accent.opacity(0.8), .clear],
                                                            startPoint: .leading, endPoint: .trailing))
                                .frame(height: 2).offset(y: y).shadow(color: accent, radius: 8)
                        }
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                    }
                    .frame(width: 230, height: 140)
                    .rotation3DEffect(.degrees(12), axis: (x: 1, y: -0.4, z: 0))
            } else {
                let press = t.truncatingRemainder(dividingBy: 2.2) / 2.2
                let down = press > 0.55 && press < 0.7
                let move = Ease.inOutCubic(min(1, press / 0.55))
                Capsule().fill(down ? accent : Color.white.opacity(0.14))
                    .overlay(Capsule().strokeBorder(Color.white.opacity(0.45), lineWidth: 1))
                    .overlay(Text("Send").font(StageFont.body(15, .semibold)).foregroundStyle(down ? Sea.ink : .white))
                    .frame(width: 150, height: 48)
                    .scaleEffect(down ? 0.96 : 1)
                Image(systemName: "cursorarrow")
                    .font(.system(size: 34, weight: .regular))
                    .foregroundStyle(.white)
                    .shadow(color: Sea.deep.opacity(0.5), radius: 6, y: 3)
                    .offset(x: 60 - move * 40, y: 50 - move * 36)
            }
            if ok {
                Image(systemName: "checkmark.circle.fill").font(.system(size: 30)).foregroundStyle(accent)
                    .background(Circle().fill(Sea.ink).padding(3))
                    .offset(x: 120, y: -56)
            }
        }
    }
}

struct LookScene: View {
    @ObservedObject var model: OnboardingModel
    var t: Double
    @Binding var theme: String
    @AppStorage(AssistantName.key) private var name = AssistantName.standard
    @Environment(\.stageFilm) private var film

    var body: some View {
        VStack(spacing: 0) {
            Spacer().frame(height: 92)
            Statement(text: "Make \(AssistantName.clean(name)) yours", t: t, size: 52)
            Lead(text: "Pick a look and a name. Neither changes what it can do", t: t).padding(.top, 12)
            Spacer()
            HStack(spacing: 34) {
                ForEach(Array(PipTheme.allCases.enumerated()), id: \.element) { index, look in
                    let picked = theme == look.rawValue
                    Button {
                        guard theme != look.rawValue else { return }
                        model.themeFrom = PipTheme(rawValue: theme) ?? .classic
                        model.themeChangedAt = Date()
                        theme = look.rawValue
                    } label: {
                        VStack(spacing: 16) {
                            ZStack {
                                Circle().fill(look.accent.opacity(picked ? 0.16 : 0))
                                Circle().strokeBorder(look.accent.opacity(picked ? 0.9 : 0), lineWidth: 2)
                                PipMascot(phase: picked ? .done : .typing, size: 110, animated: false, time: t, theme: look)
                            }
                            .frame(width: 190, height: 190)
                            .modifier(GlassPane(shape: Circle(), clear: true, rim: picked ? 1.3 : 0.8))
                            .scaleEffect(picked ? 1.04 : 0.96)
                            .shadow(color: picked ? look.accent.opacity(0.5) : .clear, radius: 26)
                            .offset(y: sin(t * 1.3 + Double(index) * 2) * 4)
                            Text(look.title).font(StageFont.body(14, picked ? .semibold : .regular))
                                .foregroundStyle(picked ? .white : Sea.soft)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .rise(t, 0.3 + Double(index) * 0.08)
                }
            }
            // what to call it: the name it answers to when other people are around
            HStack(spacing: 12) {
                Text("Name").font(StageFont.small(13)).foregroundStyle(Sea.soft)
                if film {
                    Text(AssistantName.clean(name)).font(StageFont.body(17, .medium)).foregroundStyle(.white)
                        .frame(width: 200, alignment: .leading)
                } else {
                    TextField(AssistantName.standard, text: $name)
                        .textFieldStyle(.plain).font(StageFont.body(17, .medium)).foregroundStyle(.white)
                        .frame(width: 200)
                }
            }
            .padding(.horizontal, 22).frame(height: 48)
            .glassCapsule(clear: true, rim: 0.9)
            .padding(.top, 34)
            .rise(t, 0.45)
            Privacy(text: "Change both any time in Settings").padding(.top, 14).rise(t, 0.5)
            Spacer()
            HStack {
                Button("Back") { model.go(.hands) }.buttonStyle(PillSecondary()).keyboardShortcut(.cancelAction)
                Spacer()
                Button("Continue") { model.go(.shortcut) }.buttonStyle(PillPrimary()).keyboardShortcut(.defaultAction)
            }
            .padding(.horizontal, 30).padding(.bottom, 26)
            .rise(t, 0.55)
        }
    }
}

struct ShortcutScene: View {
    static let names = ["⌃": "control", "⌥": "option", "⌘": "command", "⇧": "shift", "⇪": "caps lock"]
    @ObservedObject var state: AppState
    @ObservedObject var model: OnboardingModel
    var t: Double
    @Environment(\.stageAccent) private var accent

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
        return VStack(spacing: 0) {
            Spacer().frame(height: 92)
            Statement(text: "Your shortcut to \(AssistantName.current)", t: t, size: 52)
            Lead(text: "Show or hide \(AssistantName.current) from anywhere. Try it now", t: t).padding(.top, 12)
            Spacer()
            HStack(spacing: 18) {
                ForEach(Array(keys.enumerated()), id: \.offset) { index, key in
                    VStack(alignment: key.count > 1 ? .leading : .center, spacing: 10) {
                        Text(key).font(.system(size: key.count > 1 ? 30 : 44, weight: .regular)).foregroundStyle(.white)
                        if let name = Self.names[key] { Text(name).font(StageFont.small(13)).foregroundStyle(Sea.soft) }
                    }
                    .padding(.horizontal, key.count > 1 ? 34 : 0)
                    .frame(minWidth: 150, minHeight: 150)
                    .glass(30)
                    .overlay(RoundedRectangle(cornerRadius: 30, style: .continuous)
                        .strokeBorder(model.shortcutTried ? accent : .clear, lineWidth: 2))
                    .shadow(color: model.shortcutTried ? accent.opacity(0.5) : .clear, radius: 24)
                    .offset(y: sin(t * 1.1 + Double(index) * 1.6) * 5)
                    .rise(t, 0.3 + Double(index) * 0.1, duration: 0.7)
                }
            }
            .background {
                // glass tiles under the keys, on the keys' own pitch: they come and go with this row
                KeyTilesGlow(keys: keys.count, pitch: 168, t: t)
                    .frame(width: 1120, height: 720)
                    .opacity(Ease.outCubic(Ease.progress(t, 0.1, 0.7)))
            }
            Group {
                if model.shortcutTried {
                    Status(ok: true, text: "That's it")
                } else {
                    Shimmer(text: "Press \(state.shortcut) twice: \(AssistantName.current) hides, then comes back", t: t, font: StageFont.body(15))
                }
            }
            .padding(.top, 34)
            .rise(t, 0.5)
            Spacer()
            HStack {
                Button("Back") { model.go(.look) }.buttonStyle(PillSecondary()).keyboardShortcut(.cancelAction)
                Spacer()
                Button("Continue") { model.go(.first) }.buttonStyle(PillPrimary()).keyboardShortcut(.defaultAction)
            }
            .padding(.horizontal, 30).padding(.bottom, 26)
            .rise(t, 0.55)
        }
        .onChange(of: state.visible) { _, _ in model.shortcutTried = true }
    }
}

/// The first task, for real: Pip listens and the composer takes typing. What is said or typed here runs as soon as
/// the window has flown home, on the real desktop.
struct FirstScene: View {
    @ObservedObject var state: AppState
    @ObservedObject var model: OnboardingModel
    @ObservedObject var meter: AudioMeter
    var actions: OnboardingActions
    var t: Double
    @Environment(\.stageAccent) private var accent
    @Environment(\.stageFilm) private var film
    @State private var typed = ""

    static let ideas = ["Open Calculator and work out 18% of 64", "Make a note that says hello", "What is on my screen?"]

    var body: some View {
        let speaking = !state.transcript.isEmpty
        return VStack(spacing: 0) {
            Spacer().frame(height: 92)
            Statement(text: "Ask \(AssistantName.current) to do something", t: t, size: 52)
            Lead(text: "Say it or type it, \(AssistantName.current) starts right away", t: t).padding(.top, 12)
            Spacer()
            HStack(spacing: 14) {
                PipMascot(phase: speaking ? .listening : .idle, level: meter.level, size: 36, animated: !film, time: film ? t : nil)
                ZStack(alignment: .leading) {
                    if speaking {
                        Text(state.transcript).font(StageFont.body(17)).foregroundStyle(.white).lineLimit(1).truncationMode(.head)
                    } else if film {
                        Text("Ask \(AssistantName.current) anything…").font(StageFont.body(17)).foregroundStyle(Sea.faint)
                    } else {
                        TextField("Ask \(AssistantName.current) anything…", text: $typed)
                            .textFieldStyle(.plain).font(StageFont.body(17)).foregroundStyle(.white)
                            .onSubmit { if !typed.trimmingCharacters(in: .whitespaces).isEmpty { finish(typed) } }
                    }
                }
                Spacer(minLength: 8)
                Levels(level: meter.level, accent: accent)
                Image(systemName: "mic.fill").font(.system(size: 16)).foregroundStyle(accent)
                    .anchorPreference(key: GuideTargets.self, value: .bounds) { ["mic": $0] }
            }
            .padding(.leading, 14).padding(.trailing, 22)
            .frame(width: 640, height: 66)
            .glass(33)
            .overlay(Capsule().strokeBorder(accent.opacity(speaking ? 0.8 : 0.35), lineWidth: speaking ? 2 : 1))
            .shadow(color: accent.opacity(speaking ? 0.45 : 0.15), radius: speaking ? 28 : 18)
            .rise(t, 0.28)
            HStack(spacing: 10) {
                ForEach(Array(Self.ideas.enumerated()), id: \.offset) { index, idea in
                    Button { finish(idea) } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "sparkle").font(.system(size: 11)).foregroundStyle(accent)
                            Text(idea).font(StageFont.body(13)).foregroundStyle(.white)
                        }
                        .padding(.horizontal, 14)
                        .frame(height: 36)
                        .glass(18)
                        .contentShape(Capsule())
                        .anchorPreference(key: GuideTargets.self, value: .bounds) { index == 0 ? ["idea": $0] : [:] }
                    }
                    .buttonStyle(.plain)
                    .rise(t, 0.38 + Double(index) * 0.07)
                }
            }
            .padding(.top, 20)
            VStack(spacing: 6) {
                Text("\(AssistantName.current) listens all the time. When other people are around, start with “\(AssistantName.current)”")
                    .font(StageFont.small(13)).foregroundStyle(Sea.soft)
                Privacy(text: "Esc twice stops \(AssistantName.current) at any moment")
            }
            .padding(.top, 26)
            .rise(t, 0.6)
            Spacer()
            HStack {
                Button("Back") { model.go(.shortcut) }.buttonStyle(PillSecondary()).keyboardShortcut(.cancelAction)
                Spacer()
                Button("Finish") { finish(nil) }.buttonStyle(PillPrimary()).keyboardShortcut(.defaultAction)
            }
            .padding(.horizontal, 30).padding(.bottom, 26)
            .rise(t, 0.62)
        }
        .overlayPreferenceValue(GuideTargets.self) { anchors in
            // once, at the start: Pip's hand shows the two ways in, an idea to tap and the microphone
            GeometryReader { g in
                GuideCursor(t: t, idea: anchors["idea"].map { g[$0] }, mic: anchors["mic"].map { g[$0] }, size: g.size)
                    .opacity(speaking || !typed.isEmpty ? 0 : 1)
            }
            .allowsHitTesting(false)
        }
        .onAppear {
            guard !film else { return }
            model.listeningSince = Date()
            actions.listen()
        }

        .onChange(of: state.onboardingHeard) { _, heard in
            // said out loud while this scene is up: that is the first task
            let words = heard.trimmingCharacters(in: .whitespacesAndNewlines)
            if !words.isEmpty { finish(words) }
        }
    }

    private func finish(_ task: String?) {
        guard model.finishingAt == nil else { return }
        model.firstTask = task
        model.finishingAt = Date()
        actions.finishing()
        // the window flies home as Pip's pill, then the real widget takes over and runs the task
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.3) { actions.finish(task) }
    }
}

// MARK: - window

final class StageWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

/// The window's root: the stage scaled into the window, and, once the finale is under way, only Pip's pill, so the
/// window can shrink around it and fly to the top of the screen.
struct StageRoot: View {
    @ObservedObject var model: OnboardingModel
    let stage: OnboardingStage

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30, paused: model.finishingAt == nil)) { timeline in
            let flying = model.finishingAt.map { timeline.date.timeIntervalSince($0) > 0.45 } ?? false
            if flying {
                HomePill(t: timeline.date.timeIntervalSinceReferenceDate)
                    .environment(\.stageAccent, PipTheme.current.accent)
                    .environment(\.colorScheme, .dark)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                GeometryReader { g in
                    let s = min(g.size.width / OnboardingStage.size.width, g.size.height / OnboardingStage.size.height)
                    stage
                        .scaleEffect(s)
                        .frame(width: g.size.width, height: g.size.height)
                }
            }
        }
    }
}

@MainActor
final class OnboardingWindow {
    private var window: StageWindow?
    private let state: AppState
    private let actions: OnboardingActions
    let model = OnboardingModel()

    init(state: AppState, actions: OnboardingActions) {
        self.state = state
        self.actions = actions
    }

    var isOpen: Bool { window?.isVisible == true }

    private var visible: NSRect { (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900) }

    /// Centred, at the stage's size, or smaller on small screens.
    private var homeFrame: NSRect {
        let size = OnboardingStage.size
        let scale = min(1, (visible.width - 80) / size.width, (visible.height - 60) / size.height)
        let w = size.width * scale, h = size.height * scale
        return NSRect(x: visible.midX - w / 2, y: visible.midY - h / 2, width: w, height: h)
    }

    func show(from start: OnboardingStep? = nil) {
        if let start {
            model.previous = nil
            model.step = start
            model.changedAt = Date()
        }
        model.finishingAt = nil
        if window == nil {
            let window = StageWindow(contentRect: homeFrame, styleMask: [.borderless], backing: .buffered, defer: false)
            window.isOpaque = false
            window.backgroundColor = .clear
            window.hasShadow = true
            window.isMovableByWindowBackground = true
            window.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
            window.isReleasedWhenClosed = false
            let stage = OnboardingStage(state: state, model: model, meter: state.meter, actions: actions)
            window.contentView = NSHostingView(rootView: StageRoot(model: model, stage: stage))
            self.window = window
        }
        window?.setFrame(homeFrame, display: true)
        window?.alphaValue = 0
        state.onboarding = true
        model.refresh()
        model.watch()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.5
            window?.animator().alphaValue = 1
        }
    }

    /// The finale: the window shrinks around Pip's pill and rises to the top centre of the screen.
    func flyHome() {
        guard let window else { return }
        let full = (NSScreen.main ?? NSScreen.screens.first)?.frame ?? visible
        let pill = NSRect(x: full.midX - 200, y: visible.maxY - 70, width: 400, height: 64)
        window.hasShadow = false
        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.75
            context.timingFunction = CAMediaTimingFunction(controlPoints: 0.6, 0, 0.2, 1)
            window.animator().setFrame(pill, display: true)
        }
    }

    func close() {
        model.stopWatching()
        state.onboarding = false
        guard let window else { return }
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = 0.3
            window.animator().alphaValue = 0
        }, completionHandler: {
            Task { @MainActor in window.orderOut(nil) }
        })
    }
}
