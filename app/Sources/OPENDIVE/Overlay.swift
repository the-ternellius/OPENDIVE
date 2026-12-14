import AppKit
import SwiftUI

/// Screen-space hit targets (close buttons) the click-through overlay must let the mouse reach.
struct HotRectsKey: PreferenceKey {
    static var defaultValue: [CGRect] = []
    static func reduce(value: inout [CGRect], nextValue: () -> [CGRect]) { value.append(contentsOf: nextValue()) }
}

extension View {
    func reportsHotRect() -> some View {
        background(GeometryReader { geo in
            Color.clear.preference(key: HotRectsKey.self, value: [geo.frame(in: .named("overlay"))])
        })
    }
}

/// Answer card: black, rounded, white text - like Skydive's on-screen replies.
struct AnswerCard: View {
    var text: String
    var streaming: Bool

    var body: some View {
        HStack(alignment: .lastTextBaseline, spacing: 6) {
            Text(text)
                .font(.system(size: 16, weight: .regular))
                .foregroundStyle(.white)
                .multilineTextAlignment(.leading)
                .fixedSize(horizontal: false, vertical: true)
            if streaming {
                Circle().fill(.white).frame(width: 8, height: 8)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
        .background(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(Color.black.opacity(0.94)))
        .shadow(color: .black.opacity(0.25), radius: 10, y: 3)
        .frame(maxWidth: 460, alignment: .leading)
    }
}

/// Captions sit just below and left of where the agent worked (or the pointer), like Skydive's subtitles,
/// and flip above / leftwards near the screen edges.
struct CaptionStack: View {
    var cards: [Card]
    var screen: CGSize
    private let width: CGFloat = 440

    var body: some View {
        let anchor = cards.first?.anchor ?? CGPoint(x: screen.width - width - 60, y: 120)
        let below = anchor.y + 260 < screen.height
        let x = min(max(anchor.x - 40, 16), screen.width - width - 16)
        VStack(alignment: .leading, spacing: 5) {
            ForEach(cards) { card in
                HStack(alignment: .lastTextBaseline, spacing: 6) {
                    Text(card.text)
                        .font(.system(size: 16))
                        .foregroundStyle(.white)
                        .fixedSize(horizontal: false, vertical: true)
                    if card.streaming { Circle().fill(.white).frame(width: 8, height: 8) }
                }
                .transition(.opacity)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(Color.black.opacity(0.94)))
        .shadow(color: .black.opacity(0.25), radius: 10, y: 3)
        .frame(width: width, alignment: .leading)
        .padding(.leading, x)
        .padding(.top, below ? anchor.y + 40 : 0)
        .padding(.bottom, below ? 0 : max(0, screen.height - anchor.y + 24))
        .frame(width: screen.width, height: screen.height, alignment: below ? .topLeading : .bottomLeading)
        .animation(.spring(response: 0.28, dampingFraction: 0.85), value: cards)
        .opacity(cards.isEmpty ? 0 : 1)
    }
}

struct AnnotationView: View {
    var annotation: Annotation
    var onClose: () -> Void
    @State private var drawn: CGFloat = 0

    private var frame: CGRect { annotation.rect.insetBy(dx: -12, dy: -10) }

    var body: some View {
        ZStack(alignment: .topLeading) {
            shape
                .trim(from: 0, to: drawn)
                .stroke(Palette.coral, style: StrokeStyle(lineWidth: 4, lineCap: .round, lineJoin: .round))
                .shadow(color: Palette.coral.opacity(0.45), radius: 6)
                .allowsHitTesting(false)
            if let text = annotation.text, !text.isEmpty {
                AnswerCard(text: text, streaming: false)
                    .frame(maxWidth: 320, alignment: .leading)
                    .fixedSize()
                    .position(x: frame.midX, y: frame.maxY + 34)
            }
            Button(action: onClose) {
                Image(systemName: "xmark")
                    .font(.system(size: 9, weight: .bold))
                    .foregroundStyle(.white)
                    .frame(width: 20, height: 20)
                    .background(Circle().fill(Color.black.opacity(0.85)))
            }
            .buttonStyle(.plain)
            .reportsHotRect()
            .position(x: frame.minX, y: frame.minY)
        }
        .onAppear { withAnimation(.easeOut(duration: 0.45)) { drawn = 1 } }
    }

    private var shape: Path {
        switch annotation.shape {
        case "box":
            return Path(roundedRect: frame, cornerRadius: 10)
        case "arrow":
            let tip = CGPoint(x: annotation.rect.minX - 4, y: annotation.rect.minY - 4)
            let tail = CGPoint(x: tip.x - 90, y: tip.y - 70)
            var path = Path()
            path.move(to: tail)
            path.addQuadCurve(to: tip, control: CGPoint(x: tail.x + 10, y: tip.y - 10))
            let angle = atan2(tip.y - (tip.y - 10), tip.x - (tail.x + 10))
            for delta in [-0.5, 0.5] {
                path.move(to: tip)
                path.addLine(to: CGPoint(x: tip.x - 16 * cos(angle + delta), y: tip.y - 16 * sin(angle + delta)))
            }
            return path
        case "label":
            return Path()
        default:  // a slightly hand-drawn circle
            var path = Path()
            let cx: Double = frame.midX
            let cy: Double = frame.midY
            let rx: Double = frame.width / 2
            let ry: Double = frame.height / 2
            let seed: Double = Double(abs(annotation.id.hashValue % 7))
            let steps = 64
            for i in 0...(steps + 6) {
                let a: Double = Double(i) / Double(steps) * 2 * Double.pi - Double.pi / 2
                let wobble: Double = 1 + 0.025 * sin(a * 3 + seed)
                let point = CGPoint(x: cx + rx * wobble * cos(a), y: cy + ry * wobble * sin(a))
                if i == 0 { path.move(to: point) } else { path.addLine(to: point) }
            }
            return path
        }
    }
}

struct Ripple: View {
    @State private var grow = false
    var body: some View {
        Circle()
            .stroke(Palette.coral, lineWidth: 3)
            .frame(width: 44, height: 44)
            .scaleEffect(grow ? 1.4 : 0.2)
            .opacity(grow ? 0 : 0.9)
            .onAppear { withAnimation(.easeOut(duration: 0.45)) { grow = true } }
            .allowsHitTesting(false)
    }
}

struct AgentCursorLayer: View {
    var cursor: AgentCursor
    var screenHeight: CGFloat

    var body: some View {
        switch cursor.mode {
        case .hidden:
            EmptyView()
        case .fly:
            ZStack {
                Ripple().id(cursor.clicks).position(cursor.point)
                AgentPointer(size: 28)
                    .position(x: cursor.point.x + 10, y: cursor.point.y + 12)
                    .animation(.spring(response: 0.28, dampingFraction: 0.82), value: cursor.point)
            }
        case .follow:
            // Dexter-1 drives the real pointer: ring it so it is clearly the agent's hand.
            TimelineView(.animation) { _ in
                let m = NSEvent.mouseLocation
                let p = CGPoint(x: m.x, y: screenHeight - m.y)
                ZStack {
                    Circle().stroke(Palette.coral, lineWidth: 3).frame(width: 34, height: 34)
                        .shadow(color: Palette.coral.opacity(0.7), radius: 8)
                    PipMascot(phase: .acting, size: 18, animated: false).offset(x: 22, y: 20)
                }
                .position(p)
            }
            .allowsHitTesting(false)
        }
    }
}

struct OverlayView: View {
    @ObservedObject var state: AppState
    var size: CGSize
    var onCloseAnnotation: (String) -> Void

    var body: some View {
        ZStack(alignment: .topLeading) {
            ForEach(state.annotations) { annotation in
                AnnotationView(annotation: annotation, onClose: { onCloseAnnotation(annotation.id) })
            }
            CaptionStack(cards: state.cards, screen: size)
                .allowsHitTesting(false)
            AgentCursorLayer(cursor: state.cursor, screenHeight: size.height)
        }
        .frame(width: size.width, height: size.height, alignment: .topLeading)
        .coordinateSpace(name: "overlay")
    }
}

/// A transparent, click-through window over the whole main display. Only close buttons take clicks.
@MainActor
final class OverlayController {
    let window: NSWindow
    private var hotRects: [CGRect] = []
    private var timer: Timer?
    private let screenHeight: CGFloat

    init(state: AppState, onCloseAnnotation: @escaping (String) -> Void) {
        let screen = NSScreen.screens.first ?? NSScreen.main!
        screenHeight = screen.frame.height
        window = NSWindow(contentRect: screen.frame, styleMask: .borderless, backing: .buffered, defer: false)
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = false
        window.level = .statusBar
        window.ignoresMouseEvents = true
        window.isReleasedWhenClosed = false
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        let root = OverlayView(state: state, size: screen.frame.size, onCloseAnnotation: onCloseAnnotation)
        let host = NSHostingView(rootView: AnyView(root.onPreferenceChange(HotRectsKey.self) { [weak self] rects in
            MainActor.assumeIsolated { self?.hotRects = rects }
        }))
        host.frame = CGRect(origin: .zero, size: screen.frame.size)
        window.contentView = host
        window.setFrame(screen.frame, display: true)
        window.orderFrontRegardless()
        timer = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.updateMousePassThrough() }
        }
    }

    private func updateMousePassThrough() {
        let m = NSEvent.mouseLocation
        let p = CGPoint(x: m.x, y: screenHeight - m.y)
        let overHot = hotRects.contains { $0.insetBy(dx: -4, dy: -4).contains(p) }
        if window.ignoresMouseEvents == overHot { window.ignoresMouseEvents = !overHot }
    }
}
