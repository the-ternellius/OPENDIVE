import AppKit
import SwiftUI

/// Pip's looks. Classic is the original droplet diver. The emblems are the calm, geometric ones: a droplet made of a
/// circle and a 90° apex, no face, its state shown on a visor like a small screen, a straight snorkel bar; both are
/// drawn as liquid glass. Arctic Dot is icy white with a cyan screen; Screen Ninja is black glass with a violet one.
enum PipTheme: String, CaseIterable, Identifiable {
    case classic
    case arctic = "shell"  // was "Emblem · Shell": a stored choice keeps working
    case ninja
    static let key = "pipTheme"
    var id: String { rawValue }

    var title: String {
        switch self {
        case .classic: return "Classic"
        case .arctic: return "Arctic Dot"
        case .ninja: return "Screen Ninja"
        }
    }

    struct Colors {
        let top, bottom: Color      // the body's glass, lit from above
        let visor, accent, dim, tube, alert: Color
        let rim: Color              // light caught by the edge
        let inner: Color            // light gathered at the bottom, inside
    }

    /// The interface's active colour for this look: buttons, progress, marks. It is the mascot's own colour, so the
    /// app and Pip read as one thing.
    var accent: Color {
        switch self {
        case .classic: return Color(hex: 0xFF7878)  // Pip's coral
        case .arctic: return Color(hex: 0xDDEFF7)   // ice
        case .ninja: return Color(hex: 0x9A8CFF)    // the ninja's screen
        }
    }

    static var current: PipTheme { PipTheme(rawValue: UserDefaults.standard.string(forKey: key) ?? "") ?? .classic }

    var emblemColors: Colors {
        switch self {
        case .ninja:
            return Colors(top: Color(hex: 0x3B4150), bottom: Color(hex: 0x07080B), visor: Color(hex: 0x020305),
                          accent: Color(hex: 0x9A8CFF), dim: Color(hex: 0x2A2D3A), tube: Color(hex: 0x353A4A),
                          alert: Color(hex: 0xFF8FA3), rim: Color(hex: 0xC9CCFF), inner: Color(hex: 0x6F5CFF))
        default:
            return Colors(top: Color(hex: 0xFFFFFF), bottom: Color(hex: 0xBFD3DF), visor: Color(hex: 0x111C29),
                          accent: Color(hex: 0x7FD8F7), dim: Color(hex: 0x2B3B4C), tube: Color(hex: 0xE3EDF3),
                          alert: Color(hex: 0xF2B8A4), rim: Color(hex: 0xFFFFFF), inner: Color(hex: 0xBDEBFF))
        }
    }
}

/// What the user calls the assistant: Peep, unless they pick another name in setup or in Settings. The harness gets it
/// too, so calling the assistant by its name works whatever it is.
enum AssistantName {
    static let key = "assistantName"
    static let standard = "Peep"

    static var current: String { clean(UserDefaults.standard.string(forKey: key)) }

    /// Trimmed, at most 32 characters; empty means the standard name.
    static func clean(_ raw: String?) -> String {
        let name = String((raw ?? "").split(whereSeparator: \.isWhitespace).joined(separator: " ").prefix(32))
        return name.isEmpty ? standard : name
    }
}

extension Color {
    /// `self` blended toward `other` by `p` (0…1), in sRGB.
    func mix(_ other: Color, _ p: Double) -> Color {
        guard let a = NSColor(self).usingColorSpace(.sRGB), let b = NSColor(other).usingColorSpace(.sRGB) else { return other }
        let p = min(1, max(0, p))
        return Color(.sRGB, red: a.redComponent + (b.redComponent - a.redComponent) * p,
                     green: a.greenComponent + (b.greenComponent - a.greenComponent) * p,
                     blue: a.blueComponent + (b.blueComponent - a.blueComponent) * p, opacity: 1)
    }

    init(hex: UInt32, opacity: Double = 1) {
        self.init(.sRGB, red: Double((hex >> 16) & 0xFF) / 255, green: Double((hex >> 8) & 0xFF) / 255,
                  blue: Double(hex & 0xFF) / 255, opacity: opacity)
    }
}

struct PipEmblem: View {
    var phase: Phase
    var level: Double = 0
    var size: CGFloat = 44
    var colors: PipTheme.Colors
    var animated = true
    var time: Double? = nil

    var body: some View {
        if animated && time == nil {
            TimelineView(.animation(minimumInterval: calm ? 1.0 / 8 : 1.0 / 30)) { timeline in
                canvas(t: timeline.date.timeIntervalSinceReferenceDate)
            }
        } else {
            canvas(t: time ?? 0.3)
        }
    }

    private var calm: Bool { phase == .idle || phase == .stopped }

    private func canvas(t: Double) -> some View {
        Canvas { context, canvasSize in draw(&context, canvasSize, t) }
            .frame(width: size, height: size)
            .opacity(phase == .stopped ? 0.6 : 1)
    }

    /// The drawing lives in a 104-unit square, the same geometry as the design canvas.
    private func draw(_ context: inout GraphicsContext, _ canvasSize: CGSize, _ t: Double) {
        let k = min(canvasSize.width, canvasSize.height) / 104
        var ctx = context
        // a breath, not a bounce: half a unit up and down; a listening Pip leans in with the voice
        let breath = sin(t * 1.6) * 0.5 * k
        let lean = phase == .listening ? min(level, 1) * 1.5 * k : 0
        ctx.translateBy(x: 0, y: breath - lean)
        func pt(_ x: Double, _ y: Double) -> CGPoint { CGPoint(x: x * k, y: y * k) }
        func rect(_ x: Double, _ y: Double, _ w: Double, _ h: Double) -> Path {
            Path(CGRect(x: x * k, y: y * k, width: w * k, height: h * k))
        }
        func bar(_ x: Double, _ y: Double, _ w: Double, _ h: Double, _ r: Double) -> Path {
            Path(roundedRect: CGRect(x: x * k, y: y * k, width: w * k, height: h * k), cornerRadius: r * k, style: .continuous)
        }

        let r = 34.0, cx = 50.0, cy = 62.0
        let apexY = cy - r * 2.0.squareRoot()
        let d = r * 0.5.squareRoot()
        var body = Path()
        body.move(to: pt(cx, apexY))
        body.addLine(to: pt(cx + d, cy - d))
        body.addArc(center: pt(cx, cy), radius: r * k, startAngle: .degrees(-45), endAngle: .degrees(225), clockwise: false)
        body.closeSubpath()

        // snorkel: one bar, a cap and a joint, glassy too
        for (x, y, w, h) in [(86.0, 24.0, 5.0, 34.0), (83.5, 19.0, 10.0, 7.0), (76.0, 53.0, 15.0, 5.0)] {
            let piece = bar(x, y, w, h, 1.6)
            ctx.fill(piece, with: .color(colors.tube))
            ctx.fill(bar(x + 0.8, y + 0.6, 1.2, max(1, h - 1.2), 0.6), with: .color(colors.rim.opacity(0.45)))
        }

        // the body: glass lit from above
        ctx.fill(body, with: .linearGradient(Gradient(colors: [colors.top, colors.bottom]),
                                              startPoint: pt(cx, apexY), endPoint: pt(cx, cy + r)))
        var glass = ctx
        glass.clip(to: body)
        // light gathered at the bottom, as in a drop
        glass.fill(body, with: .radialGradient(Gradient(colors: [colors.inner.opacity(0.75), colors.inner.opacity(0)]),
                                                center: pt(cx, cy + r + 2), startRadius: 0, endRadius: 34 * k))
        // a thick edge: bright along the upper left, tinted along the lower right
        glass.stroke(body, with: .linearGradient(Gradient(stops: [.init(color: colors.rim.opacity(0.8), location: 0),
                                                                   .init(color: colors.rim.opacity(0.12), location: 0.42),
                                                                   .init(color: .clear, location: 0.62),
                                                                   .init(color: colors.inner.opacity(0.7), location: 1)]),
                                                  startPoint: pt(20, 20), endPoint: pt(84, 96)),
                     lineWidth: 7 * k)
        // a soft crescent along the left of the circle, and a sharp glint down the apex
        glass.drawLayer { layer in
            layer.addFilter(.blur(radius: 1.6 * k))
            var crescent = Path()
            crescent.addArc(center: pt(cx, cy), radius: (r - 6) * k, startAngle: .degrees(148), endAngle: .degrees(214), clockwise: false)
            layer.stroke(crescent, with: .color(colors.rim.opacity(0.7)), style: StrokeStyle(lineWidth: 4 * k, lineCap: .round))
        }
        var glint = Path()
        glint.move(to: pt(47.2, 21.0))
        glint.addLine(to: pt(36.0, 32.2))
        glass.stroke(glint, with: .color(.white.opacity(0.95)), style: StrokeStyle(lineWidth: 2.2 * k, lineCap: .round))
        // a hairline of light outside the edge
        ctx.stroke(body, with: .linearGradient(Gradient(colors: [colors.rim.opacity(0.6), .clear]),
                                               startPoint: pt(25, 15), endPoint: pt(60, 60)), lineWidth: 0.9 * k)

        // the visor: a small screen of dark glass
        let visor = bar(24, 47, 52, 18, 4.5)
        ctx.fill(visor, with: .color(colors.visor))
        var screen = ctx
        screen.clip(to: visor)
        screen.fill(rect(24, 47, 52, 8), with: .linearGradient(Gradient(colors: [.white.opacity(0.16), .clear]),
                                                                startPoint: pt(50, 47), endPoint: pt(50, 56)))
        ctx.stroke(visor, with: .linearGradient(Gradient(colors: [colors.rim.opacity(0.45), colors.rim.opacity(0.05)]),
                                                startPoint: pt(50, 47), endPoint: pt(50, 65)), lineWidth: 0.8 * k)
        // what it shows, with the screen's own glow around it
        let midY = 56.0
        screen.drawLayer { layer in
            layer.addFilter(.blur(radius: 2.4 * k))
            display(&layer, k: k, midY: midY, t: t, rect: rect, pt: pt, alpha: 0.9)
        }
        display(&screen, k: k, midY: midY, t: t, rect: rect, pt: pt, alpha: 1)
    }

    private func display(_ ctx: inout GraphicsContext, k: Double, midY: Double, t: Double,
                         rect: (Double, Double, Double, Double) -> Path, pt: (Double, Double) -> CGPoint, alpha: Double) {
        let lit = colors.accent.opacity(alpha)
        switch phase {
        case .idle, .typing, .stopped:
            ctx.fill(Path(ellipseIn: CGRect(x: 26.5 * k, y: (midY - 2.2) * k, width: 4.4 * k, height: 4.4 * k)),
                     with: .color(colors.accent.opacity(alpha * (phase == .stopped ? 0.4 : 1))))
            ctx.fill(rect(34, midY - 1, 32, 2), with: .color(colors.dim.opacity(alpha)))
        case .listening:
            let shape = [0.3, 0.65, 1.0, 0.65, 0.3]
            for (i, s) in shape.enumerated() {
                let h = max(3, 14 * s * (0.35 + min(level, 1) * 1.1))
                ctx.fill(Path(roundedRect: CGRect(x: (32 + Double(i) * 8) * k, y: (midY - h / 2) * k, width: 4 * k, height: h * k),
                              cornerRadius: 2 * k), with: .color(lit))
            }
        case .thinking:
            let on = Int(t * 3) % 3
            for i in 0..<3 {
                ctx.fill(Path(ellipseIn: CGRect(x: (37 + Double(i) * 10) * k, y: (midY - 2) * k, width: 4 * k, height: 4 * k)),
                         with: .color(i == on ? lit : colors.dim.opacity(alpha)))
            }
        case .acting:
            ctx.fill(rect(28, midY - 2, 44, 4), with: .color(colors.accent.opacity(0.4 * alpha)))
            let x = 28 + (sin(t * 2.2) + 1) / 2 * 32  // a lit segment sweeps the bar
            ctx.fill(rect(x, midY - 2, 12, 4), with: .color(lit))
        case .confirming, .paused:
            for i in 0..<2 {
                var chevron = Path()
                let x0 = 40 + Double(i) * 10
                chevron.move(to: pt(x0, midY - 5))
                chevron.addLine(to: pt(x0 + 6, midY))
                chevron.addLine(to: pt(x0, midY + 5))
                ctx.stroke(chevron, with: .color(lit), style: StrokeStyle(lineWidth: 3 * k, lineCap: .round, lineJoin: .round))
            }
        case .done:
            var check = Path()
            check.move(to: pt(41, midY))
            check.addLine(to: pt(47, midY + 5))
            check.addLine(to: pt(59, midY - 6))
            ctx.stroke(check, with: .color(lit), style: StrokeStyle(lineWidth: 3.2 * k, lineCap: .round, lineJoin: .round))
        case .error:
            var cross = Path()
            cross.move(to: pt(45, midY - 5)); cross.addLine(to: pt(55, midY + 5))
            cross.move(to: pt(55, midY - 5)); cross.addLine(to: pt(45, midY + 5))
            ctx.stroke(cross, with: .color(colors.alert.opacity(alpha)), style: StrokeStyle(lineWidth: 3 * k, lineCap: .round))
        }
    }
}
