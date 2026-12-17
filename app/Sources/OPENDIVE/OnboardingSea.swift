import AppKit
import SwiftUI

// The setup stage's world and materials: the night sea drawn by the GPU (app/Shaders/DeepSea.metal), a camera that
// moves through it from scene to scene, liquid glass (Apple's own on macOS 26, a drawn stand-in offscreen and on older
// systems), glass pills and the progress lens, and the scripted moments: Pip's cursor flying a word into a sentence.

// MARK: - the sea

/// The compiled shader: in the app bundle, or (running from the source tree) next to the code.
@MainActor
enum SeaShader {
    static let library: ShaderLibrary? = {
        if let url = Bundle.main.url(forResource: "DeepSea", withExtension: "metallib") { return ShaderLibrary(url: url) }
        var roots: [URL] = []
        if let harness = HarnessLink.harnessPath { roots.append(URL(fileURLWithPath: harness).deletingLastPathComponent()) }
        var folder = Bundle.main.executableURL?.deletingLastPathComponent()
        for _ in 0..<5 {
            guard let current = folder else { break }
            roots.append(current)
            folder = current.deletingLastPathComponent()
        }
        for root in roots {
            for sub in ["app/Resources", "Resources"] {
                let url = root.appendingPathComponent(sub).appendingPathComponent("DeepSea.metallib")
                if FileManager.default.fileExists(atPath: url.path) { return ShaderLibrary(url: url) }
            }
        }
        return nil
    }()
}

/// What the sea shows in a scene. The first scene has the wave: the camera's centre in screen-height units from the
/// middle, zoom, turn (radians), how much of it shows and how bright it is. Every later scene has a glow of its own
/// instead (weights in `glowA`: halftone dots, an eclipse orb, light bars on a horizon, a soft gradient square;
/// `glowB`: light rising from below, lit glass tiles), placed by `spot` (centre x, y and scale). Between scenes
/// everything blends: leaving the first scene, the wave curls up into a spiral that turns away into the distance.
struct SeaCamera {
    var x: Double
    var y: Double
    var zoom: Double
    var turn: Double
    var wave: Double = 1
    var glow: Double = 1
    var focus = SIMD4<Double>(0, 0, 0.5, 0.3)  // where the words are: centre and radii, in the same units
    var calm = 0.0                             // how much the light softens there
    var glowA = SIMD4<Double>(0, 0, 0, 0)
    var glowB = SIMD4<Double>(0, 0, 0, 0)
    var spot = SIMD4<Double>(0, 0, 1, 0)

    /// The wave, gone: a small spiral far away, turned on past where it was.
    private static func away(focus: SIMD4<Double>, calm: Double, glowA: SIMD4<Double> = .zero, glowB: SIMD4<Double> = .zero,
                             spot: SIMD4<Double>) -> SeaCamera {
        SeaCamera(x: 0.06, y: -0.04, zoom: 0.08, turn: 3.2, wave: 0, glow: 0.6, focus: focus, calm: calm,
                  glowA: glowA, glowB: glowB, spot: spot)
    }

    /// Where the horizon of light bars sits (say hi, first task); the other glows are fixed in the shader, and the
    /// lights that belong to a screen or to keys are drawn with them (`ScreenGlow`, `KeyTilesGlow`).
    private static let horizon = SIMD4<Double>(0, 0.355, 0.95, 0)
    private static let dark = SIMD4<Double>(0, 0, 1, 0)  // glowB.z: the water darkens for a scene's own light

    static func of(_ step: OnboardingStep) -> SeaCamera {
        switch step {
        case .wake: SeaCamera(x: 0.24, y: 0.07, zoom: 1.22, turn: 0.0, focus: [0, 0.10, 0.40, 0.17], calm: 0.8, spot: horizon)
        // the voice: light bars on a horizon under the composer, taller as the user speaks
        case .ears: away(focus: [0, -0.18, 0.5, 0.24], calm: 0.6, glowA: [0, 0, 1, 0], spot: horizon)
        // the brain: a halftone field behind the glass panel, blue turning to Pip's colour
        case .brain: away(focus: [0, -0.32, 0.5, 0.12], calm: 0.5, glowA: [1, 0, 0, 0], spot: horizon)
        // the eyes and the hands: the light is the demo screen's own, so the water only darkens around it
        case .eyes: away(focus: [-0.45, 0.02, 0.30, 0.42], calm: 0.7, glowB: dark, spot: horizon)
        case .hands: away(focus: [-0.45, 0.02, 0.30, 0.42], calm: 0.7, glowB: dark, spot: horizon)
        // the look: light rising from below, under the three Pips
        case .look: away(focus: [0, -0.34, 0.45, 0.12], calm: 0.4, glowB: [1, 0, 0, 0], spot: horizon)
        // the shortcut: the tiles are drawn under the keys
        case .shortcut: away(focus: [0, -0.30, 0.45, 0.14], calm: 0.5, glowB: dark, spot: horizon)
        // the first task: the voice's horizon again, a little lower, under the composer and the ideas
        case .first: away(focus: [0, -0.10, 0.58, 0.36], calm: 0.6, glowA: [0, 0, 1, 0], spot: [0, 0.37, 1.1, 0])
        }
    }

    static func mix(_ a: SeaCamera, _ b: SeaCamera, _ k: Double) -> SeaCamera {
        func m(_ x: Double, _ y: Double) -> Double { x + (y - x) * k }
        return SeaCamera(x: m(a.x, b.x), y: m(a.y, b.y), zoom: a.zoom * pow(b.zoom / a.zoom, k), turn: m(a.turn, b.turn),
                         wave: m(a.wave, b.wave), glow: m(a.glow, b.glow), focus: a.focus + (b.focus - a.focus) * k,
                         calm: m(a.calm, b.calm), glowA: a.glowA + (b.glowA - a.glowA) * k,
                         glowB: a.glowB + (b.glowB - a.glowB) * k, spot: a.spot + (b.spot - a.spot) * k)
    }
}

/// The night sea. `time` is the sea's own clock (it runs faster while the camera travels, so the plankton rushes
/// past); `energy` is the user's voice. Without the compiled shader it falls back to the drawn sea.
struct DeepSeaView: View {
    private static func f4(_ v: SIMD4<Double>) -> Shader.Argument { .float4(Float(v.x), Float(v.y), Float(v.z), Float(v.w)) }
    var time: Double
    var camera: SeaCamera
    var energy: Double = 0
    var accent: Color

    var body: some View {
        if let library = SeaShader.library {
            GeometryReader { g in
                Rectangle().fill(Color.black)
                    .colorEffect(library.deepSea(
                        .float2(g.size), .float(Float(time.truncatingRemainder(dividingBy: 3600))),
                        .float4(Float(camera.x), Float(camera.y), Float(camera.zoom), Float(camera.turn)),
                        .float4(Float(camera.wave), Float(energy), Float(camera.calm), Float(camera.glow)),
                        .float4(Float(camera.focus.x), Float(camera.focus.y), Float(camera.focus.z), Float(camera.focus.w)),
                        Self.f4(camera.glowA), Self.f4(camera.glowB), Self.f4(camera.spot),
                        .color(accent)))
            }
        } else {
            Underwater(t: time)
        }
    }
}

// MARK: - liquid glass

/// A pane of liquid glass: Apple's own on macOS 26 (it bends and lights what is behind it), elsewhere a drawn one —
/// dark water seen through it, light on its upper rim and a cool glint along the lower edge.
struct GlassPane<S: InsettableShape>: ViewModifier {
    var shape: S
    var clear = false          // a lens over something to see through, not a frosted pane under text
    var tint: Color? = nil
    var rim = 1.0
    @Environment(\.stageFilm) private var film

    func body(content: Content) -> some View {
        content
            .background { if film || !Self.native { drawn } }
            .modifier(NativeGlass(shape: shape, clear: clear, tint: tint, on: !film && Self.native))
            .overlay { Rim(shape: shape, strength: rim * (film || !Self.native ? 1 : 0.55)).allowsHitTesting(false) }
    }

    static var native: Bool {
        if #available(macOS 26.0, *) { return true }
        return false
    }

    @ViewBuilder private var drawn: some View {
        ZStack {
            if film {
                shape.fill(Color(hex: 0x0A2342).opacity(clear ? 0.30 : 0.62))
            } else {
                shape.fill(.ultraThinMaterial).environment(\.colorScheme, .dark)
            }
            if let tint { shape.fill(tint.opacity(0.55)) }
            shape.fill(LinearGradient(stops: [.init(color: .white.opacity(0.16), location: 0),
                                              .init(color: .white.opacity(0.03), location: 0.45),
                                              .init(color: .white.opacity(0.0), location: 0.75),
                                              .init(color: Color(hex: 0x8ED2F0).opacity(0.08), location: 1)],
                                       startPoint: .top, endPoint: .bottom))
        }
        .shadow(color: Color.black.opacity(0.35), radius: 26, y: 14)
    }
}

private struct NativeGlass<S: InsettableShape>: ViewModifier {
    var shape: S
    var clear: Bool
    var tint: Color?
    var on: Bool

    func body(content: Content) -> some View {
        if on, #available(macOS 26.0, *) {
            let base: SwiftUI.Glass = clear ? .clear : .regular
            content.glassEffect(base.tint(tint).interactive(), in: shape)
        } else {
            content
        }
    }
}

/// The light on a glass edge: bright along the top, almost nothing on the sides, a cool glint underneath.
struct Rim<S: InsettableShape>: View {
    var shape: S
    var strength = 1.0

    var body: some View {
        ZStack {
            shape.strokeBorder(LinearGradient(stops: [.init(color: .white.opacity(0.85 * strength), location: 0),
                                                      .init(color: .white.opacity(0.18 * strength), location: 0.3),
                                                      .init(color: .white.opacity(0.04 * strength), location: 0.62),
                                                      .init(color: Color(hex: 0x9FE3FF).opacity(0.45 * strength), location: 1)],
                                               startPoint: .top, endPoint: .bottom), lineWidth: 1.1)
            // a soft inner sheen just under the top edge
            shape.inset(by: 2).stroke(Color.white.opacity(0.22 * strength), lineWidth: 2).blur(radius: 2.5)
                .mask(LinearGradient(colors: [.white, .clear], startPoint: .top, endPoint: .center))
        }
    }
}

extension View {
    func glass(_ radius: CGFloat = 24, clear: Bool = false, tint: Color? = nil) -> some View {
        modifier(GlassPane(shape: RoundedRectangle(cornerRadius: radius, style: .continuous), clear: clear, tint: tint))
    }

    func glassCapsule(clear: Bool = false, tint: Color? = nil, rim: Double = 1) -> some View {
        modifier(GlassPane(shape: Capsule(), clear: clear, tint: tint, rim: rim))
    }
}

// MARK: - controls

/// The main action: a pill of glass tinted in Pip's colour. It sinks a little under the finger and springs back.
struct PillPrimary: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View { PillPrimaryLabel(configuration: configuration) }
}

private struct PillPrimaryLabel: View {
    let configuration: ButtonStyleConfiguration
    @Environment(\.isEnabled) private var enabled
    @Environment(\.stageAccent) private var accent
    @Environment(\.stageFilm) private var film

    var body: some View {
        configuration.label
            .font(StageFont.body(15, .semibold))
            .foregroundStyle(Sea.ink.opacity(enabled ? 1 : 0.55))
            .padding(.horizontal, 28)
            .frame(height: 46)
            .background {
                // the drawn glass shows the colour as paint under its light; Apple's glass carries it as its tint
                if film || !GlassPane<Capsule>.native { Capsule().fill(accent.opacity(enabled ? 1 : 0.3)) }
            }
            .glassCapsule(tint: enabled ? accent : accent.opacity(0.25), rim: 1.2)
            .shadow(color: accent.opacity(enabled ? 0.5 : 0), radius: 22, y: 8)
            .scaleEffect(configuration.isPressed ? 0.95 : 1)
            .animation(.spring(response: 0.28, dampingFraction: 0.5), value: configuration.isPressed)
    }
}

/// A clear glass pill for the way back and other quiet choices.
struct PillSecondary: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(StageFont.body(15, .medium))
            .foregroundStyle(Color.white.opacity(configuration.isPressed ? 0.6 : 0.94))
            .padding(.horizontal, 24)
            .frame(height: 46)
            .glassCapsule(clear: true, rim: 0.8)
            .contentShape(Capsule())
            .scaleEffect(configuration.isPressed ? 0.95 : 1)
            .animation(.spring(response: 0.28, dampingFraction: 0.5), value: configuration.isPressed)
    }
}

/// Progress as a glass track with a drop of Pip's colour in it that travels to the current step, stretching on the way.
struct GlassProgress: View {
    var index: Int      // 1…count
    var from: Int?
    var count: Int
    var t: Double
    @Environment(\.stageAccent) private var accent

    var body: some View {
        let pitch = 21.0
        let start = Double(from ?? index)
        let p = Ease.spring(Ease.progress(t, 0.05, 0.8), bounce: 0.22)
        let pos = start + (Double(index) - start) * p
        let travel = sin(.pi * Ease.clamp(Ease.progress(t, 0.05, 0.55))) * (from == nil || from == index ? 0 : 1)
        let stretch = 14 * travel
        let width = pitch * Double(count - 1) + 30
        return ZStack(alignment: .leading) {
            HStack(spacing: pitch - 6) {
                ForEach(1...count, id: \.self) { i in
                    Circle().fill(Color.white.opacity(i < index ? 0.75 : 0.28)).frame(width: 6, height: 6)
                }
            }
            .padding(.leading, 12)
            Capsule()
                .fill(LinearGradient(colors: [accent.mix(.white, 0.35), accent], startPoint: .top, endPoint: .bottom))
                .frame(width: 20 + stretch, height: 10)
                .shadow(color: accent.opacity(0.8), radius: 8)
                .offset(x: 12 + 3 + (pos - 1) * pitch - (20 + stretch) / 2)  // centred on the dot
        }
        .frame(width: width, height: 24, alignment: .leading)
        .glassCapsule(clear: true, rim: 0.9)
    }
}

// MARK: - scripted moments

enum Measure {
    /// The width of a line of system text, so a slot can open to fit a word before it lands.
    static func width(_ text: String, size: CGFloat, weight: NSFont.Weight = .regular) -> Double {
        let font = NSFont.systemFont(ofSize: size, weight: weight)
        return Double((text as NSString).size(withAttributes: [.font: font]).width.rounded(.up))
    }
}

/// A point on a cubic Bézier.
private func bezier(_ p0: CGPoint, _ p1: CGPoint, _ p2: CGPoint, _ p3: CGPoint, _ t: Double) -> CGPoint {
    let u = 1 - t
    let a = u * u * u, b = 3 * u * u * t, c = 3 * u * t * t, d = t * t * t
    return CGPoint(x: a * p0.x + b * p1.x + c * p2.x + d * p3.x, y: a * p0.y + b * p1.y + c * p2.y + d * p3.y)
}

/// "Just say it and I'll [open the app]": Pip's cursor flies a glowing glass word into the sentence, the sentence
/// makes room for it, and then the word changes every couple of seconds, the cursor tapping it each time.
struct ChipLine: View {
    var t: Double
    var start: Double
    var prefix = "Just say it and I'll"
    static let phrases = ["open the app", "fill in the form", "draw the diagram", "find the answer", "book the meeting"]
    static let cycle = 2.1
    static let flight = 1.05
    @Environment(\.stageAccent) private var accent

    private static let font: CGFloat = 21
    private static func chipWidth(_ phrase: String) -> Double { Measure.width(phrase, size: font, weight: .medium) + 16 + 14 + 34 }

    var body: some View {
        let local = t - start
        let fly = Ease.inOutCubic(Ease.progress(local, 0, Self.flight))
        let landed = local >= Self.flight
        let after = max(0, local - Self.flight)
        let index = landed ? Int(after / Self.cycle) % Self.phrases.count : 0
        let previous = (index + Self.phrases.count - 1) % Self.phrases.count
        let sinceChange = landed ? after.truncatingRemainder(dividingBy: Self.cycle) : 0
        let changing = landed && after >= Self.cycle
        // the slot opens as the word comes in, and springs between word widths later on
        let open = Ease.spring(Ease.progress(local, Self.flight * 0.62, 0.7), bounce: 0.2)
        let widthNow = Self.chipWidth(Self.phrases[index])
        let widthBefore = changing ? Self.chipWidth(Self.phrases[previous]) : widthNow
        let morph = changing ? Ease.spring(Ease.progress(sinceChange, 0.05, 0.65), bounce: 0.25) : 1
        let chipW = widthBefore + (widthNow - widthBefore) * morph
        let slot = chipW * open

        return HStack(spacing: 12) {
            Text(prefix).font(.system(size: Self.font, weight: .regular)).foregroundStyle(Sea.soft)
                .opacity(Ease.outCubic(Ease.progress(local, -0.5, 0.5)))
            Color.clear.frame(width: max(0, slot), height: 42)
                .overlay {
                    flightLayer(fly: fly, landed: landed, chipW: chipW, local: local, sinceChange: sinceChange,
                                index: index, previous: previous, changing: changing)
                }
        }
        .frame(height: 60)
    }

    @ViewBuilder
    private func flightLayer(fly: Double, landed: Bool, chipW: Double, local: Double, sinceChange: Double,
                             index: Int, previous: Int, changing: Bool) -> some View {
        // the flight path, relative to the slot's centre: in from the lower right, over a soft arc
        let p0 = CGPoint(x: 330, y: 190), p1 = CGPoint(x: 300, y: -60), p2 = CGPoint(x: 120, y: -110), p3 = CGPoint.zero
        let at = bezier(p0, p1, p2, p3, fly)
        let land = Ease.progress(local, Self.flight, 0.5)
        let settle = landed ? 1 + 0.08 * (1 - Ease.spring(land, bounce: 0.35)) : 1
        // the cursor: carries the word, lets go, drifts aside, then taps the word before each change
        let tapIn = Ease.progress(sinceChange, Self.cycle - 0.45, 0.2)
        let tapOut = Ease.progress(sinceChange, Self.cycle - 0.2, 0.25)
        let tap = landed ? (tapIn - tapOut) : 0
        let rest = CGPoint(x: chipW / 2 + 26, y: 28)
        let grip = CGPoint(x: chipW / 2 - 18, y: 12)
        let drift = landed ? Ease.outCubic(Ease.progress(local, Self.flight + 0.05, 0.6)) : 0
        let cursorBase = CGPoint(x: at.x + grip.x + (rest.x - grip.x) * drift, y: at.y + grip.y + (rest.y - grip.y) * drift)
        let cursor = CGPoint(x: cursorBase.x - 14 * tap, y: cursorBase.y - 10 * tap)
        let visible = Ease.outCubic(Ease.progress(local, 0, 0.25))

        ZStack {
            // a trail of light behind the flight
            if !landed {
                ForEach(0..<16, id: \.self) { i in
                    let back = max(0, fly - Double(i) * 0.028)
                    let q = bezier(p0, p1, p2, p3, back)
                    let size = 7.0 - Double(i) * 0.38
                    Circle().fill(i % 3 == 0 ? Palette.amber : accent.mix(.white, 0.3))
                        .frame(width: size, height: size)
                        .blur(radius: Double(i) * 0.25)
                        .opacity((1 - Double(i) / 16) * 0.85 * visible)
                        .offset(x: q.x + grip.x + sin(Double(i) * 2.1 + local * 9) * 3, y: q.y + grip.y + Double(i) * 0.6)
                }
            }
            // the word
            chip(width: chipW, index: index, previous: previous, changing: changing, sinceChange: sinceChange)
                .scaleEffect(settle * (landed ? 1 - 0.04 * tap : 0.92))
                .offset(x: at.x, y: at.y)
                .opacity(visible)
            // a burst where it lands
            if landed && local < Self.flight + 0.8 {
                let b = Ease.outCubic(Ease.progress(local, Self.flight, 0.7))
                ForEach(0..<10, id: \.self) { i in
                    let angle = Double(i) / 10 * 2 * .pi + 0.3
                    let reach = (chipW / 2 + 18) * b
                    Capsule().fill(i % 2 == 0 ? Palette.amber : accent.mix(.white, 0.4))
                        .frame(width: 9 * (1 - b) + 2, height: 3)
                        .rotationEffect(.radians(angle))
                        .offset(x: cos(angle) * reach, y: sin(angle) * reach * 0.55)
                        .opacity(1 - b)
                }
            }
            // Pip's hand
            ZStack {
                CursorGlowSoft(color: accent)
                AgentPointer(size: 26).offset(x: 9, y: 11)
            }
            .offset(x: cursor.x, y: cursor.y)
            .opacity(visible * (landed ? 0.95 : 1))
        }
    }

    private func chip(width: Double, index: Int, previous: Int, changing: Bool, sinceChange: Double) -> some View {
        let out = changing ? Ease.inOutCubic(Ease.progress(sinceChange, 0, 0.28)) : 1
        let into = changing ? Ease.outCubic(Ease.progress(sinceChange, 0.16, 0.42)) : 1
        return HStack(spacing: 8) {
            Image(systemName: "sparkle").font(.system(size: 14, weight: .semibold)).foregroundStyle(Palette.amber)
                .rotationEffect(.degrees(changing ? 180 * Ease.outCubic(Ease.progress(sinceChange, 0, 0.6)) : 0))
            ZStack(alignment: .leading) {
                if changing && out < 1 {
                    Text(Self.phrases[previous]).opacity(1 - out).blur(radius: out * 6).offset(y: -10 * out)
                }
                Text(Self.phrases[index]).opacity(into).blur(radius: (1 - into) * 6).offset(y: 10 * (1 - into))
            }
            .font(.system(size: Self.font, weight: .medium))
            .foregroundStyle(.white)
            .fixedSize()
        }
        .padding(.horizontal, 16)
        .frame(width: width, height: 42, alignment: .leading)
        .clipped()
        .glassCapsule(clear: true, tint: accent.opacity(0.28), rim: 1.3)
        .shadow(color: accent.opacity(0.55), radius: 18)
    }
}

/// A soft light around Pip's hand while it flies.
struct CursorGlowSoft: View {
    var color: Color
    var body: some View {
        Circle()
            .fill(RadialGradient(colors: [color.opacity(0.45), color.opacity(0)], center: .center, startRadius: 2, endRadius: 40))
            .frame(width: 80, height: 80)
            .allowsHitTesting(false)
    }
}

/// A slow glow of Pip's colour behind something important, breathing.
struct Halo: View {
    var color: Color
    var t: Double
    var size: CGFloat = 320

    var body: some View {
        Circle()
            .fill(RadialGradient(colors: [color.opacity(0.42), color.opacity(0.12), .clear], center: .center,
                                 startRadius: 0, endRadius: size / 2))
            .frame(width: size, height: size)
            .scaleEffect(1 + 0.04 * sin(t * 1.4))
            .blendMode(.plusLighter)
            .allowsHitTesting(false)
    }
}

// MARK: - the guide on the last scene

struct GuideTargets: PreferenceKey {
    static let defaultValue: [String: Anchor<CGRect>] = [:]
    static func reduce(value: inout [String: Anchor<CGRect>], nextValue: () -> [String: Anchor<CGRect>]) {
        value.merge(nextValue()) { $1 }
    }
}

/// Pip's hand comes in, touches the first idea ("tap one"), glides to the microphone ("or just say it"), presses it
/// and leaves: a demonstration, it runs nothing.
struct GuideCursor: View {
    var t: Double
    var idea: CGRect?
    var mic: CGRect?
    var size: CGSize
    @Environment(\.stageAccent) private var accent

    var body: some View {
        if let idea, let mic {
            let start = CGPoint(x: size.width * 0.82, y: size.height + 40)
            let a = CGPoint(x: idea.midX + idea.width * 0.18, y: idea.midY + 4)
            let b = CGPoint(x: mic.midX + 2, y: mic.midY + 2)
            let away = CGPoint(x: mic.midX + 120, y: mic.midY + 160)
            let leg1 = Ease.inOutCubic(Ease.progress(t, 1.0, 0.95))
            let leg2 = Ease.inOutCubic(Ease.progress(t, 2.55, 0.85))
            let leg3 = Ease.inOutCubic(Ease.progress(t, 4.1, 0.7))
            let p: CGPoint = {
                func lerp(_ x: CGPoint, _ y: CGPoint, _ k: Double, arc: Double) -> CGPoint {
                    let dx = Double(y.x - x.x) * k, dy = Double(y.y - x.y) * k - sin(Double.pi * k) * arc
                    return CGPoint(x: Double(x.x) + dx, y: Double(x.y) + dy)
                }
                if t < 2.55 { return lerp(start, a, leg1, arc: 60) }
                if t < 4.1 { return lerp(a, b, leg2, arc: 50) }
                return lerp(b, away, leg3, arc: -20)
            }()
            let pressA = Ease.progress(t, 2.0, 0.18) - Ease.progress(t, 2.25, 0.2)
            let pressB = Ease.progress(t, 3.45, 0.18) - Ease.progress(t, 3.7, 0.2)
            let shown = Ease.outCubic(Ease.progress(t, 1.0, 0.3)) * (1 - Ease.progress(t, 4.4, 0.4))
            let label = t < 2.55 ? "Tap an idea" : "or just say it"
            let labelIn = t < 2.55 ? Ease.outCubic(Ease.progress(t, 1.7, 0.35)) : Ease.outCubic(Ease.progress(t, 3.2, 0.35))
            ZStack(alignment: .topLeading) {
                // a ring of light where the hand presses
                ring(around: idea.insetBy(dx: -3, dy: -3), radius: Double(idea.height) / 2 + 3, k: pressA)
                ring(around: mic.insetBy(dx: -12, dy: -12), radius: Double(mic.height) / 2 + 12, k: pressB)
                ZStack(alignment: .topLeading) {
                    CursorGlowSoft(color: accent).offset(x: -40, y: -40)
                    AgentPointer(size: 26).offset(x: -3, y: -2)
                        .scaleEffect(1 - 0.12 * max(pressA, pressB), anchor: .topLeading)
                    Text(label)
                        .font(StageFont.small(12.5)).foregroundStyle(.white)
                        .padding(.horizontal, 11).frame(height: 26)
                        .background(Capsule().fill(Sea.deep.opacity(0.55)))
                        .glassCapsule(clear: true, rim: 0.8)
                        .fixedSize()
                        .offset(x: 24, y: 24)
                        .opacity(labelIn)
                        .blur(radius: (1 - labelIn) * 4)
                }
                .offset(x: p.x, y: p.y)
            }
            .opacity(shown)
        }
    }

    private func ring(around rect: CGRect, radius: Double, k: Double) -> some View {
        RoundedRectangle(cornerRadius: radius, style: .continuous)
            .strokeBorder(accent, lineWidth: 2)
            .shadow(color: accent, radius: 10)
            .frame(width: rect.width, height: rect.height)
            .scaleEffect(1 + 0.06 * k)
            .opacity(k)
            .offset(x: rect.minX, y: rect.minY)
    }
}

// MARK: - lights that belong to a view

/// The light behind a demo screen: an eclipse around it (eyes) or a soft square of colour (hands). It is part of the
/// screen's view, so it comes, goes and scales with the screen, frame for frame. Added light: black adds nothing.
struct ScreenGlow: View {
    var square: Bool
    var t: Double
    var screen: CGSize
    @Environment(\.stageAccent) private var accent

    var body: some View {
        if let library = SeaShader.library {
            GeometryReader { g in
                Rectangle().fill(Color.black)
                    .colorEffect(library.screenGlow(.float2(g.size), .float(Float(t)),
                                                    .float4(Float(screen.width / 2), Float(screen.height / 2), square ? 1 : 0, 0),
                                                    .color(accent)))
            }
            .blendMode(.plusLighter)
            .allowsHitTesting(false)
        }
    }
}

/// The glass tiles under the shortcut's keys, laid out on the keys' own pitch.
struct KeyTilesGlow: View {
    var keys: Int
    var pitch: CGFloat
    var t: Double
    @Environment(\.stageAccent) private var accent

    var body: some View {
        if let library = SeaShader.library {
            GeometryReader { g in
                Rectangle().fill(Color.black)
                    .colorEffect(library.keyTilesGlow(.float2(g.size), .float(Float(t)),
                                                      .float4(Float(pitch), Float(keys), 0, 0), .color(accent)))
            }
            .blendMode(.plusLighter)
            .allowsHitTesting(false)
        }
    }
}
