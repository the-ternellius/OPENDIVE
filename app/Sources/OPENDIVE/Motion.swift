import SwiftUI

/// Time-driven motion for the setup scenes. Every animated view takes `t` (seconds since its scene began) and works
/// out its own look from it, so the same view plays live (a TimelineView supplies `t`) and renders offscreen at any
/// instant (`--onboarding-video` writes the frames that make a preview film without touching the screen).
enum Ease {
    static func clamp(_ x: Double) -> Double { min(1, max(0, x)) }
    /// 0→1 between `start` and `start + duration`.
    static func progress(_ t: Double, _ start: Double, _ duration: Double) -> Double {
        duration <= 0 ? (t >= start ? 1 : 0) : clamp((t - start) / duration)
    }
    static func outCubic(_ x: Double) -> Double { 1 - pow(1 - clamp(x), 3) }
    static func outQuint(_ x: Double) -> Double { 1 - pow(1 - clamp(x), 5) }
    static func inOutCubic(_ x: Double) -> Double {
        let x = clamp(x)
        return x < 0.5 ? 4 * x * x * x : 1 - pow(-2 * x + 2, 3) / 2
    }
    /// A soft spring that overshoots a little, then settles (a damped cosine).
    static func spring(_ x: Double, bounce: Double = 0.18) -> Double {
        let x = clamp(x)
        return 1 - exp(-6 * x) * cos(x * .pi * (1.5 + bounce * 4)) * (1 - x)
    }
}

/// The scene clock: live, it counts from when the view appeared; for a render, it is fixed.
struct SceneClock<Content: View>: View {
    var fixed: Double?
    var paused = false
    @ViewBuilder var content: (Double) -> Content
    @State private var start = Date()

    var body: some View {
        if let fixed {
            content(fixed)
        } else {
            TimelineView(.animation(minimumInterval: 1.0 / 60, paused: paused)) { timeline in
                content(timeline.date.timeIntervalSince(start))
            }
            .onAppear { start = Date() }
        }
    }
}

/// Words that rise out of a blur one after another, the way a voice would say them.
struct RevealText: View {
    var text: String
    var t: Double
    var start: Double = 0
    var stagger: Double = 0.045
    var duration: Double = 0.55
    var font: Font
    var color: Color = .white
    var alignment: HorizontalAlignment = .leading

    var body: some View {
        let words = text.split(separator: " ", omittingEmptySubsequences: true).map(String.init)
        WordFlow(spacing: 0.28, lineSpacing: 2, alignment: alignment) {
            ForEach(Array(words.enumerated()), id: \.offset) { index, word in
                let p = Ease.outCubic(Ease.progress(t, start + Double(index) * stagger, duration))
                Text(word + " ")
                    .font(font)
                    .foregroundStyle(color)
                    .opacity(p)
                    .blur(radius: (1 - p) * 8)
                    .offset(y: (1 - p) * 10)
            }
        }
    }

    /// When the last word has fully arrived.
    static func end(of text: String, start: Double = 0, stagger: Double = 0.045, duration: Double = 0.55) -> Double {
        start + Double(max(0, text.split(separator: " ").count - 1)) * stagger + duration
    }
}

/// A wrapping row of words (Text can't animate word by word on its own).
struct WordFlow: Layout {
    var spacing: Double = 0
    var lineSpacing: Double = 0
    var alignment: HorizontalAlignment = .leading

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let rows = arrange(width: proposal.width ?? .infinity, subviews: subviews)
        let height = rows.reduce(0) { $0 + $1.height } + Double(max(0, rows.count - 1)) * lineSpacing
        let width = rows.map(\.width).max() ?? 0
        return CGSize(width: proposal.width ?? width, height: height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for row in arrange(width: bounds.width, subviews: subviews) {
            var x: Double
            switch alignment {
            case .center: x = bounds.minX + (bounds.width - row.width) / 2
            case .trailing: x = bounds.maxX - row.width
            default: x = bounds.minX
            }
            for index in row.items {
                let size = subviews[index].sizeThatFits(.unspecified)
                subviews[index].place(at: CGPoint(x: x, y: y + row.height - size.height), proposal: .unspecified)
                x += size.width
            }
            y += row.height + lineSpacing
        }
    }

    private struct Row { var items: [Int] = []; var width: Double = 0; var height: Double = 0 }

    private func arrange(width: Double, subviews: Subviews) -> [Row] {
        var rows: [Row] = [Row()]
        for index in subviews.indices {
            let size = subviews[index].sizeThatFits(.unspecified)
            if rows[rows.count - 1].width + size.width > width, !rows[rows.count - 1].items.isEmpty {
                rows.append(Row())
            }
            rows[rows.count - 1].items.append(index)
            rows[rows.count - 1].width += size.width
            rows[rows.count - 1].height = max(rows[rows.count - 1].height, size.height)
        }
        return rows
    }
}

/// Slow light under the scene: a few large soft glows drifting on long loops. Pure SwiftUI, so it renders offscreen.
struct Aurora: View {
    var t: Double
    var colors: [Color]
    var base: Color
    var intensity: Double = 1

    var body: some View {
        Canvas { context, size in
            context.fill(Path(CGRect(origin: .zero, size: size)), with: .color(base))
            context.addFilter(.blur(radius: min(size.width, size.height) * 0.16))
            for (index, color) in colors.enumerated() {
                let phase = Double(index) * 1.7
                let x = size.width * (0.5 + 0.38 * sin(t * 0.11 + phase))
                let y = size.height * (0.55 + 0.32 * cos(t * 0.083 + phase * 1.3))
                let r = min(size.width, size.height) * (0.42 + 0.08 * sin(t * 0.2 + phase))
                context.opacity = 0.55 * intensity
                context.fill(Path(ellipseIn: CGRect(x: x - r, y: y - r, width: r * 2, height: r * 2)), with: .color(color))
            }
        }
    }
}
