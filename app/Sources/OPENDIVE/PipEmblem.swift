import AppKit
import SwiftUI

/// Pip's looks. Classic is the original droplet diver; Emblem is the calm, Marathon-style one: a flat droplet
/// (a circle with a 90° apex), no face, its state shown on a visor like a small display, a straight snorkel bar.
enum PipTheme: String, CaseIterable, Identifiable {
    case classic, shell, coral
    static let key = "pipTheme"
    var id: String { rawValue }

    var title: String {
        switch self {
        case .classic: return "Classic"
        case .shell: return "Emblem · Shell"
        case .coral: return "Emblem · Coral"
        }
    }

    struct Colors { let body, visor, accent, dim, tube, alert: Color }

    /// The interface's active colour for this look: buttons, progress, marks. It is the mascot's own colour, so the
    /// app and Pip read as one thing.
    var accent: Color {
        switch self {
        case .classic: return Color(hex: 0xFF7878)  // Pip's coral
        case .shell: return Color(hex: 0xE4E7E0)    // the bone of the shell
        case .coral: return Color(hex: 0xE08B6D)
        }
    }

    static var current: PipTheme { PipTheme(rawValue: UserDefaults.standard.string(forKey: key) ?? "") ?? .classic }

    var emblemColors: Colors {
        switch self {
        case .coral:
            return Colors(body: Color(hex: 0xE08B6D), visor: Color(hex: 0x1A2233), accent: Color(hex: 0xE4E7E0),
                          dim: Color(hex: 0x3E4A5E), tube: Color(hex: 0x1A2233), alert: Color(hex: 0xF2B8A4))
        default:
            return Colors(body: Color(hex: 0xE4E7E0), visor: Color(hex: 0x121412), accent: Color(hex: 0xE08B6D),
                          dim: Color(hex: 0x3A4038), tube: Color(hex: 0xE08B6D), alert: Color(hex: 0xF2B8A4))
        }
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
        func rect(_ x: Double, _ y: Double, _ w: Double, _ h: Double) -> Path {
            Path(CGRect(x: x * k, y: y * k, width: w * k, height: h * k))
        }

        let r = 34.0, cx = 50.0, cy = 62.0
        let apexY = cy - r * 2.0.squareRoot()
        let d = r * 0.5.squareRoot()
        var body = Path()
        body.move(to: CGPoint(x: cx * k, y: apexY * k))
        body.addLine(to: CGPoint(x: (cx + d) * k, y: (cy - d) * k))
        body.addArc(center: CGPoint(x: cx * k, y: cy * k), radius: r * k,
                    startAngle: .degrees(-45), endAngle: .degrees(225), clockwise: false)
        body.closeSubpath()
        ctx.fill(body, with: .color(colors.body))

        // snorkel: one bar, a square cap, a joint to the visor
        ctx.fill(rect(86, 24, 5, 34), with: .color(colors.tube))
        ctx.fill(rect(83.5, 19, 10, 7), with: .color(colors.tube))
        ctx.fill(rect(76, 53, 15, 5), with: .color(colors.tube))

        // the visor, and what it shows
        ctx.fill(rect(24, 47, 52, 18), with: .color(colors.visor))
        let midY = 56.0
        switch phase {
        case .idle, .typing, .stopped:
            ctx.fill(rect(26, midY - 2, 4, 4), with: .color(colors.accent.opacity(phase == .stopped ? 0.4 : 1)))
            ctx.fill(rect(34, midY - 1, 32, 2), with: .color(colors.dim))
        case .listening:
            let shape = [0.3, 0.65, 1.0, 0.65, 0.3]
            for (i, s) in shape.enumerated() {
                let h = max(3, 14 * s * (0.35 + min(level, 1) * 1.1))
                ctx.fill(rect(32 + Double(i) * 8, midY - h / 2, 4, h), with: .color(colors.accent))
            }
        case .thinking:
            let lit = Int(t * 3) % 3
            for i in 0..<3 {
                ctx.fill(rect(37 + Double(i) * 10, midY - 2, 4, 4), with: .color(i == lit ? colors.accent : colors.dim))
            }
        case .acting:
            ctx.fill(rect(28, midY - 2, 44, 4), with: .color(colors.accent.opacity(0.45)))
            let x = 28 + (sin(t * 2.2) + 1) / 2 * 32  // a lit segment sweeps the bar
            ctx.fill(rect(x, midY - 2, 12, 4), with: .color(colors.accent))
        case .confirming, .paused:
            for i in 0..<2 {
                var chevron = Path()
                let x0 = 40 + Double(i) * 10
                chevron.move(to: CGPoint(x: x0 * k, y: (midY - 5) * k))
                chevron.addLine(to: CGPoint(x: (x0 + 6) * k, y: midY * k))
                chevron.addLine(to: CGPoint(x: x0 * k, y: (midY + 5) * k))
                ctx.stroke(chevron, with: .color(colors.accent), style: StrokeStyle(lineWidth: 3 * k, lineCap: .square))
            }
        case .done:
            var check = Path()
            check.move(to: CGPoint(x: 41 * k, y: midY * k))
            check.addLine(to: CGPoint(x: 47 * k, y: (midY + 5) * k))
            check.addLine(to: CGPoint(x: 59 * k, y: (midY - 6) * k))
            ctx.stroke(check, with: .color(colors.accent), style: StrokeStyle(lineWidth: 3.2 * k, lineCap: .square))
        case .error:
            var cross = Path()
            cross.move(to: CGPoint(x: 45 * k, y: (midY - 5) * k)); cross.addLine(to: CGPoint(x: 55 * k, y: (midY + 5) * k))
            cross.move(to: CGPoint(x: 55 * k, y: (midY - 5) * k)); cross.addLine(to: CGPoint(x: 45 * k, y: (midY + 5) * k))
            ctx.stroke(cross, with: .color(colors.alert), style: StrokeStyle(lineWidth: 3 * k, lineCap: .square))
        }
    }
}
