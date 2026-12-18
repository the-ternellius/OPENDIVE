import CoreGraphics
import Foundation

/// A point-space effect. The two clipped pieces share the *same* captured pixels and cut line.
/// Time is absolute so that a dropped frame doesn't change the trajectory or extend the effect.
struct NinjaCut {
    let image: CGImage
    let area: CGRect
    let reduced: Bool
    var duration: TimeInterval { reduced ? 0.42 : 0.96 }
    let redrawBounds: CGRect

    private let paper: CGColor
    private let angle: CGFloat
    private let reach: CGFloat
    private let radius: CGFloat
    private let ice = CGColor(red: 0.40, green: 0.91, blue: 1, alpha: 1)
    private let coral = CGColor(red: 1, green: 0.44, blue: 0.34, alpha: 1)
    private let white = CGColor(gray: 1, alpha: 1)

    init(image: CGImage, area: CGRect, reduced: Bool) {
        self.image = image
        self.area = area
        self.reduced = reduced
        paper = Self.borderColor(of: image)
        // A wide toolbar gets a shallower cut than a square icon. Keep the slash visible on both.
        let slope = min(1.15, max(0.22, area.height * 0.72 / max(1, area.width)))
        angle = atan(slope)
        reach = min(area.width / cos(angle), area.height / sin(angle)) / 2
        radius = hypot(area.width, area.height) / 2
        let side = radius + 280
        redrawBounds = CGRect(x: area.midX - side, y: area.midY - side - 1_200,
                              width: 2 * side, height: 2 * side + 1_200)
    }

    func draw(in ctx: CGContext, at time: TimeInterval) {
        ctx.saveGState()
        defer { ctx.restoreGState() }
        let rect = CGRect(x: -area.width / 2, y: -area.height / 2, width: area.width, height: area.height)
        ctx.translateBy(x: area.midX, y: area.midY)
        ctx.setLineCap(.round)
        if reduced {
            // Static, brief confirmation. No flash, particles, movement or replacement of the element.
            ctx.setStrokeColor(coral)
            ctx.setLineWidth(2)
            ctx.stroke(rect.insetBy(dx: -2, dy: -2))
            ctx.rotate(by: angle)
            ctx.setStrokeColor(white)
            ctx.setShadow(offset: .zero, blur: 3, color: CGColor(gray: 0, alpha: 0.9))
            line(ctx, -reach - 6, reach + 6, 0)
            return
        }

        let t = CGFloat(max(0, time))
        let flight = max(0, t - 0.13)
        if flight > 0 {
            // A temporary, locally sampled patch hides the intact original behind the flying pieces.
            ctx.saveGState()
            ctx.setAlpha(1 - smooth((flight - 0.48) / 0.28))
            ctx.setFillColor(paper)
            ctx.fill(rect)
            ctx.restoreGState()
            for side: CGFloat in [-1, 1] { drawPiece(in: ctx, rect: rect, side: side, t: flight) }
        }
        ctx.rotate(by: angle)
        if t < 0.38 { drawBlade(in: ctx, t: t) }
        if t > 0.05, t < 0.72 { drawSparks(in: ctx, t: t) }
    }

    private func drawPiece(in ctx: CGContext, rect: CGRect, side: CGFloat, t: CGFloat) {
        let opacity = 1 - smooth((t - 0.53) / 0.28)
        guard opacity > 0 else { return }
        ctx.saveGState()
        defer { ctx.restoreGState() }
        let speed = min(270, 155 + radius * 0.28)
        let gravity = min(3_100, 1_900 + radius * 1.4)
        let dx = -side * sin(angle) * speed * t
        let dy = (side * cos(angle) * speed + 60) * t - gravity * t * t / 2
        // Pivot each piece around its own approximate centre of mass.
        let orbit = min(area.height, area.width) * side * 0.22
        let pivot = CGPoint(x: -sin(angle) * orbit, y: cos(angle) * orbit)
        ctx.translateBy(x: dx + pivot.x, y: dy + pivot.y)
        ctx.rotate(by: side * t * max(0.37, 1.40 - radius / 520))
        ctx.translateBy(x: -pivot.x, y: -pivot.y)
        ctx.setAlpha(opacity)
        // Clip to opposing half-planes, including when a very long label is cut top to bottom.
        ctx.rotate(by: angle)
        let extent = radius + 2
        ctx.clip(to: CGRect(x: -extent, y: side > 0 ? 0 : -extent, width: extent * 2, height: extent))
        ctx.rotate(by: -angle)
        ctx.draw(image, in: rect)
        ctx.clip(to: rect)
        ctx.rotate(by: angle)
        ctx.setStrokeColor(side > 0 ? ice : coral)
        ctx.setLineWidth(2.4)
        line(ctx, -reach, reach, 0)
        ctx.setStrokeColor(white)
        ctx.setLineWidth(0.9)
        line(ctx, -reach, reach, 0)
    }

    private func drawBlade(in ctx: CGContext, t: CGFloat) {
        let span = reach + min(110, max(48, radius * 0.36))
        let tip = span * (2 * smooth(t / 0.17) - 1)
        let tail = span * (2 * smooth((t - 0.092) / 0.285) - 1)
        let length = tip - tail
        guard length > 0 else { return }
        let weight = 1 - smooth((t - 0.15) / 0.225)
        ctx.saveGState()
        defer { ctx.restoreGState() }
        ctx.setAlpha(weight)
        // A tapered sliver, with two fine reflections peeling away behind its tip.
        ctx.move(to: CGPoint(x: tail, y: 0))
        ctx.addQuadCurve(to: CGPoint(x: tip, y: 0), control: CGPoint(x: tip - length * 0.25, y: 5.5))
        ctx.addQuadCurve(to: CGPoint(x: tail, y: 0), control: CGPoint(x: tip - length * 0.38, y: -3))
        ctx.setShadow(offset: .zero, blur: 9, color: ice)
        ctx.setFillColor(white)
        ctx.fillPath()
        ctx.setShadow(offset: .zero, blur: 0, color: nil)
        for side: CGFloat in [-1, 1] {
            ctx.move(to: CGPoint(x: tail + length * (side > 0 ? 0.04 : 0.20), y: side * 1.5))
            ctx.addQuadCurve(to: CGPoint(x: tip, y: 0),
                             control: CGPoint(x: tail + length * 0.65, y: side * weight * 11))
            ctx.setLineWidth(side > 0 ? 1.2 : 0.75)
            ctx.setStrokeColor(side > 0 ? ice : coral)
            ctx.strokePath()
        }
        let r = 3.2 * weight
        ctx.fillEllipse(in: CGRect(x: tip - r, y: -r, width: 2 * r, height: 2 * r))
    }

    private func drawSparks(in ctx: CGContext, t: CGFloat) {
        // Deterministic emission positions avoid jitter between frames. Gravity points down in screen space.
        let count = min(32, 12 + Int(radius / 12))
        for i in 0..<count {
            let f = CGFloat(i) / CGFloat(count - 1)
            let age = t - 0.054 - 0.088 * f
            let seed = CGFloat(i * 43 + 17)
            let life = 0.31 + 0.19 * cos(seed)
            guard age > 0, age < life else { continue }
            let vx = 110 + 175 * cos(4.5 * seed)
            let vy = 265 * sin(seed)
            let x = reach * (2 * f - 1) + vx * age - sin(angle) * 405 * age * age
            let y = vy * age - cos(angle) * 405 * age * age
            let fade = 1 - age / life
            ctx.setAlpha(fade)
            ctx.setStrokeColor(i % 3 == 0 ? coral : (i % 3 == 1 ? ice : white))
            ctx.setLineWidth(0.8 + fade * (i % 4 == 0 ? 2 : 0.7))
            ctx.move(to: CGPoint(x: x, y: y))
            ctx.addLine(to: CGPoint(x: x - vx * 0.028 * fade, y: y - vy * 0.028 * fade))
            ctx.strokePath()
        }
    }

    private func line(_ ctx: CGContext, _ left: CGFloat, _ right: CGFloat, _ y: CGFloat) {
        ctx.move(to: CGPoint(x: left, y: y))
        ctx.addLine(to: CGPoint(x: right, y: y))
        ctx.strokePath()
    }

    private func smooth(_ value: CGFloat) -> CGFloat {
        let f = min(1, max(0, value))
        return f * f * (3 - 2 * f)
    }

    /// Median edge colour keeps an occasional bright glyph out of the temporary backdrop.
    private static func borderColor(of image: CGImage) -> CGColor {
        let n = 16
        guard let ctx = CGContext(data: nil, width: n, height: n, bitsPerComponent: 8, bytesPerRow: n * 4,
                                  space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue),
              let data = ctx.data else { return CGColor(gray: 0.16, alpha: 1) }
        ctx.interpolationQuality = .medium
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: n, height: n))
        let pixels = data.assumingMemoryBound(to: UInt8.self)
        let edge = (0..<(n * n)).filter { $0 < n || $0 >= n * (n - 1) || $0 % n == 0 || $0 % n == n - 1 }
        func channel(_ c: Int) -> CGFloat {
            let values = edge.map { pixels[4 * $0 + c] }.sorted()
            return CGFloat(values[values.count / 2]) / 255
        }
        return CGColor(red: channel(0), green: channel(1), blue: channel(2), alpha: 1)
    }
}
