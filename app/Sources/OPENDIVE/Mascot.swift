import SwiftUI

/// Pip, the OPENDIVE mascot: a little coral droplet diving with a mask and snorkel.
/// It sits where Skydive's orb sits and plays the same role: idle, listening, thinking, working.
enum Palette {
    static let coralTop = Color(red: 1.00, green: 0.72, blue: 0.42)
    static let coralBottom = Color(red: 1.00, green: 0.36, blue: 0.54)
    static let coral = Color(red: 1.00, green: 0.47, blue: 0.47)
    static let navy = Color(red: 0.10, green: 0.16, blue: 0.29)
    static let glassTop = Color(red: 0.91, green: 0.98, blue: 1.00)
    static let glassBottom = Color(red: 0.58, green: 0.88, blue: 0.95)
    static let teal = Color(red: 0.13, green: 0.76, blue: 0.71)
    static let tealDark = Color(red: 0.07, green: 0.56, blue: 0.53)
    static let amber = Color(red: 1.00, green: 0.76, blue: 0.29)
}

struct PipMascot: View {
    var phase: Phase
    var level: Double = 0
    var size: CGFloat = 44
    var look: CGVector? = nil  // pupils look this way (unit-ish vector); nil = by phase
    var animated = true
    var time: Double? = nil  // fixed time for snapshots
    var theme: PipTheme? = nil  // nil = the look chosen in Settings
    @AppStorage(PipTheme.key) private var chosen = PipTheme.classic.rawValue

    var body: some View {
        let look = theme ?? PipTheme(rawValue: chosen) ?? .classic
        if look != .classic {
            PipEmblem(phase: phase, level: level, size: size, colors: look.emblemColors, animated: animated, time: time)
        } else if animated && time == nil {
            // 30 fps is plenty for a small mascot, and an idle one only breathes: redrawing it at the display's
            // 60-120 Hz all day cost the app ~11% CPU and the window server more
            TimelineView(.animation(minimumInterval: dim ? 1.0 / 8 : 1.0 / 30)) { timeline in
                canvas(t: timeline.date.timeIntervalSinceReferenceDate)
            }
        } else {
            canvas(t: time ?? 0.3)
        }
    }

    private var dim: Bool { phase == .idle || phase == .stopped }

    private func canvas(t: Double) -> some View {
        Canvas { context, canvasSize in
            draw(in: &context, size: canvasSize, t: t)
        }
        .frame(width: size, height: size)
        .saturation(dim ? 0.35 : 1)
        .opacity(dim ? 0.62 : 1)
    }

    // MARK: - drawing

    private func draw(in context: inout GraphicsContext, size canvasSize: CGSize, t: Double) {
        let s = min(canvasSize.width, canvasSize.height)
        let inner = s * 0.78
        let origin = CGPoint(x: (canvasSize.width - inner) / 2, y: (canvasSize.height - inner) / 2)

        // motion per phase
        var bob = sin(t * 1.7) * s * 0.025
        var scale = 1.0
        var tilt = 0.0
        var shake = 0.0
        switch phase {
        case .listening: scale = 1 + min(level, 1) * 0.16; bob *= 0.6
        case .acting: tilt = -0.14 + sin(t * 6) * 0.03; bob = sin(t * 5) * s * 0.02
        case .thinking: bob = sin(t * 2.6) * s * 0.03
        case .done: bob = -abs(sin(t * 4)) * s * 0.04
        case .error: shake = sin(t * 28) * s * 0.02
        default: break
        }

        // glow behind the body
        let glowColor: Color? = {
            switch phase {
            case .listening: return Palette.coral.opacity(0.25 + min(level, 1) * 0.45)
            case .acting, .thinking: return Palette.coral.opacity(0.28 + (sin(t * 3) + 1) * 0.12)
            case .confirming: return Palette.amber.opacity(0.55)
            case .error: return Color.red.opacity(0.4)
            default: return nil
            }
        }()
        if let glowColor {
            let r = s * 0.5
            let rect = CGRect(x: canvasSize.width / 2 - r, y: canvasSize.height / 2 - r, width: r * 2, height: r * 2)
            context.fill(
                Path(ellipseIn: rect),
                with: .radialGradient(
                    Gradient(colors: [glowColor, glowColor.opacity(0)]),
                    center: CGPoint(x: rect.midX, y: rect.midY), startRadius: r * 0.35, endRadius: r))
        }

        var ctx = context
        ctx.translateBy(x: canvasSize.width / 2 + shake, y: canvasSize.height / 2 + bob)
        ctx.rotate(by: .radians(tilt))
        ctx.scaleBy(x: scale, y: scale)
        ctx.translateBy(x: -canvasSize.width / 2, y: -canvasSize.height / 2)

        func p(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: origin.x + x * inner, y: origin.y + y * inner) }
        func r(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat) -> CGRect {
            CGRect(x: origin.x + x * inner, y: origin.y + y * inner, width: w * inner, height: h * inner)
        }

        // thinking bubbles from the snorkel
        if phase == .thinking || phase == .listening && level > 0.15 {
            for i in 0..<3 {
                let phaseT = (t * 0.9 + Double(i) / 3).truncatingRemainder(dividingBy: 1)
                let y = 0.10 - phaseT * 0.32
                let x = 0.88 + sin((t + Double(i)) * 4) * 0.03
                let d = 0.05 + Double(i) * 0.015
                ctx.stroke(Path(ellipseIn: r(x - d / 2, y - d / 2, d, d)),
                           with: .color(.white.opacity(0.85 * (1 - phaseT))), lineWidth: inner * 0.018)
            }
        }

        // snorkel (behind the body edge)
        var tube = Path()
        tube.move(to: p(0.70, 0.52))
        tube.addQuadCurve(to: p(0.90, 0.40), control: p(0.88, 0.55))
        tube.addLine(to: p(0.90, 0.13))
        ctx.stroke(tube, with: .color(Palette.tealDark), style: StrokeStyle(lineWidth: inner * 0.085, lineCap: .round))
        ctx.stroke(tube, with: .color(Palette.teal), style: StrokeStyle(lineWidth: inner * 0.06, lineCap: .round))
        // light running along the tube, like on a glass rod
        var sheen = ctx
        sheen.translateBy(x: -inner * 0.013, y: -inner * 0.004)
        sheen.stroke(tube, with: .color(.white.opacity(0.42)), style: StrokeStyle(lineWidth: inner * 0.016, lineCap: .round))
        ctx.fill(Path(roundedRect: r(0.855, 0.20, 0.09, 0.045), cornerRadius: inner * 0.01), with: .color(.white.opacity(0.9)))

        // body: a droplet, point up, diving down
        var body = Path()
        body.move(to: p(0.50, 0.04))
        body.addCurve(to: p(0.90, 0.60), control1: p(0.62, 0.20), control2: p(0.90, 0.36))
        body.addCurve(to: p(0.50, 0.97), control1: p(0.90, 0.82), control2: p(0.72, 0.97))
        body.addCurve(to: p(0.10, 0.60), control1: p(0.28, 0.97), control2: p(0.10, 0.82))
        body.addCurve(to: p(0.50, 0.04), control1: p(0.10, 0.36), control2: p(0.38, 0.20))
        body.closeSubpath()
        ctx.fill(body, with: .linearGradient(Gradient(colors: [Palette.coralTop, Palette.coralBottom]),
                                              startPoint: p(0.5, 0.05), endPoint: p(0.5, 0.97)))
        // liquid glass: everything below stays inside the drop
        var glass = ctx
        glass.clip(to: body)
        // light gathered at the bottom, as in a drop of water
        glass.fill(body, with: .radialGradient(Gradient(colors: [Color(red: 1, green: 0.86, blue: 0.72).opacity(0.55), .clear]),
                                                center: p(0.5, 0.98), startRadius: 0, endRadius: inner * 0.42))
        // the rim: a thick edge that catches light on the upper left and a warm glow on the lower right
        glass.stroke(body, with: .linearGradient(Gradient(stops: [.init(color: .white.opacity(0.75), location: 0),
                                                                   .init(color: .white.opacity(0.12), location: 0.4),
                                                                   .init(color: .clear, location: 0.6),
                                                                   .init(color: Color(red: 1, green: 0.8, blue: 0.7).opacity(0.6), location: 1)]),
                                                  startPoint: p(0.12, 0.12), endPoint: p(0.88, 0.95)),
                     lineWidth: inner * 0.075)
        // a soft crescent of light that follows the drop's upper left curve
        glass.drawLayer { layer in
            layer.addFilter(.blur(radius: inner * 0.018))
            var crescent = Path()
            crescent.move(to: p(0.45, 0.15))
            crescent.addQuadCurve(to: p(0.20, 0.50), control: p(0.24, 0.27))
            layer.stroke(crescent, with: .color(.white.opacity(0.62)), style: StrokeStyle(lineWidth: inner * 0.05, lineCap: .round))
        }
        // and the sharp highlight on its crown
        var glint = Path()
        glint.move(to: p(0.46, 0.13))
        glint.addQuadCurve(to: p(0.33, 0.27), control: p(0.37, 0.17))
        glass.stroke(glint, with: .color(.white.opacity(0.9)), style: StrokeStyle(lineWidth: inner * 0.022, lineCap: .round))
        // a hairline of light on the outside of the edge
        ctx.stroke(body, with: .linearGradient(Gradient(colors: [.white.opacity(0.55), .clear]),
                                               startPoint: p(0.2, 0.1), endPoint: p(0.6, 0.6)), lineWidth: inner * 0.012)

        // mask strap and frame
        ctx.fill(Path(roundedRect: r(0.09, 0.50, 0.82, 0.07), cornerRadius: inner * 0.03), with: .color(Palette.navy))
        let frame = Path(roundedRect: r(0.19, 0.40, 0.62, 0.25), cornerRadius: inner * 0.12)
        ctx.fill(frame, with: .color(Palette.navy))
        // the mask's rim, glassy too: lit along the top, deep along the bottom
        var rim = ctx
        rim.clip(to: frame)
        rim.stroke(frame, with: .linearGradient(Gradient(colors: [.white.opacity(0.38), .clear, Color(red: 0.35, green: 0.55, blue: 0.9).opacity(0.35)]),
                                                startPoint: p(0.5, 0.40), endPoint: p(0.5, 0.65)),
                   lineWidth: inner * 0.03)

        // lenses
        let lensR: CGFloat = 0.092
        let lenses = [p(0.37, 0.525), p(0.63, 0.525)]
        for c in lenses {
            let rect = CGRect(x: c.x - lensR * inner, y: c.y - lensR * inner, width: lensR * 2 * inner, height: lensR * 2 * inner)
            ctx.fill(Path(ellipseIn: rect), with: .linearGradient(Gradient(colors: [Palette.glassTop, Palette.glassBottom]),
                                                                    startPoint: CGPoint(x: rect.midX, y: rect.minY),
                                                                    endPoint: CGPoint(x: rect.midX, y: rect.maxY)))
            ctx.stroke(Path(ellipseIn: rect.insetBy(dx: inner * 0.005, dy: inner * 0.005)),
                       with: .linearGradient(Gradient(colors: [.white.opacity(0.9), Palette.glassBottom.opacity(0.2)]),
                                             startPoint: CGPoint(x: rect.minX, y: rect.minY), endPoint: CGPoint(x: rect.maxX, y: rect.maxY)),
                       lineWidth: inner * 0.012)
        }

        // eyes
        let blink = phase != .done && (t.truncatingRemainder(dividingBy: 4.2) < 0.12)
        let gaze: CGVector = look ?? {
            switch phase {
            case .thinking: return CGVector(dx: 0.6, dy: -0.7)
            case .acting: return CGVector(dx: 0.2, dy: 0.8)
            case .paused: return CGVector(dx: -0.9, dy: 0)
            case .confirming: return CGVector(dx: 0, dy: 0.9)
            default: return CGVector(dx: sin(t * 0.7) * 0.35, dy: 0.1)
            }
        }()
        for c in lenses {
            if phase == .done {
                var arc = Path()
                arc.move(to: CGPoint(x: c.x - 0.045 * inner, y: c.y + 0.015 * inner))
                arc.addQuadCurve(to: CGPoint(x: c.x + 0.045 * inner, y: c.y + 0.015 * inner),
                                 control: CGPoint(x: c.x, y: c.y - 0.055 * inner))
                ctx.stroke(arc, with: .color(Palette.navy), style: StrokeStyle(lineWidth: inner * 0.028, lineCap: .round))
                continue
            }
            let pupilR = (phase == .confirming ? 0.032 : 0.042) * inner
            let center = CGPoint(x: c.x + gaze.dx * 0.03 * inner, y: c.y + gaze.dy * 0.03 * inner)
            let height = blink ? pupilR * 0.25 : pupilR * 2
            ctx.fill(Path(ellipseIn: CGRect(x: center.x - pupilR, y: center.y - height / 2, width: pupilR * 2, height: height)),
                     with: .color(Palette.navy))
            if !blink {
                ctx.fill(Path(ellipseIn: CGRect(x: center.x + pupilR * 0.15, y: center.y - pupilR * 0.75,
                                                width: pupilR * 0.6, height: pupilR * 0.6)), with: .color(.white))
            }
            // glass glint: a curved sliver of light along the lens' upper left
            var sliver = Path()
            sliver.addArc(center: c, radius: lensR * inner * 0.74, startAngle: .degrees(200), endAngle: .degrees(255), clockwise: false)
            ctx.stroke(sliver, with: .color(.white.opacity(0.85)), style: StrokeStyle(lineWidth: inner * 0.016, lineCap: .round))
        }

        // cheeks and smile
        for x in [0.27, 0.73] {
            ctx.fill(Path(ellipseIn: r(x - 0.05, 0.70, 0.10, 0.05)), with: .color(Color(red: 1, green: 0.42, blue: 0.55).opacity(0.45)))
        }
        var mouth = Path()
        let open = phase == .listening ? min(level, 1) * 0.05 : 0
        mouth.move(to: p(0.43, 0.745))
        mouth.addQuadCurve(to: p(0.57, 0.745), control: p(0.50, 0.81 + open))
        ctx.stroke(mouth, with: .color(Palette.navy), style: StrokeStyle(lineWidth: inner * 0.03, lineCap: .round))
    }
}

/// OPENDIVE's own pointer: a coral arrow with a white rim (Skydive uses a blue rounded triangle).
struct AgentPointer: View {
    var size: CGFloat = 26

    var body: some View {
        Canvas { ctx, sz in
            let k = sz.width / 24
            var arrow = Path()
            arrow.move(to: CGPoint(x: 3 * k, y: 2 * k))
            arrow.addLine(to: CGPoint(x: 3 * k, y: 19 * k))
            arrow.addLine(to: CGPoint(x: 7.6 * k, y: 15 * k))
            arrow.addLine(to: CGPoint(x: 10.8 * k, y: 21.6 * k))
            arrow.addLine(to: CGPoint(x: 13.8 * k, y: 20.2 * k))
            arrow.addLine(to: CGPoint(x: 10.7 * k, y: 13.8 * k))
            arrow.addLine(to: CGPoint(x: 16.8 * k, y: 13.6 * k))
            arrow.closeSubpath()
            ctx.stroke(arrow, with: .color(.white), style: StrokeStyle(lineWidth: 2.6 * k, lineJoin: .round))
            ctx.fill(arrow, with: .linearGradient(Gradient(colors: [Palette.coralTop, Palette.coralBottom]),
                                                   startPoint: .zero, endPoint: CGPoint(x: 0, y: 22 * k)))
        }
        .frame(width: size, height: size)
        .shadow(color: .black.opacity(0.35), radius: 3, y: 1)
    }
}
