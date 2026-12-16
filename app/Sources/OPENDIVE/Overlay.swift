import AppKit
import SwiftUI

/// Screen-space hit targets (close buttons) the click-through overlay must let the mouse reach.
struct HotRectsKey: PreferenceKey {
    static var defaultValue: [CGRect] = []
    static func reduce(value: inout [CGRect], nextValue: () -> [CGRect]) { value.append(contentsOf: nextValue()) }
}

/// Where the captions are on screen, to show their close button while the pointer is over them.
struct CaptionRectKey: PreferenceKey {
    static var defaultValue: CGRect = .zero
    static func reduce(value: inout CGRect, nextValue: () -> CGRect) {
        let next = nextValue()
        if next != .zero { value = next }
    }
}

extension View {
    func reportsHotRect() -> some View {
        background(GeometryReader { geo in
            Color.clear.preference(key: HotRectsKey.self, value: [geo.frame(in: .named("overlay"))])
        })
    }
}

/// Answer card: light, rounded, dark text, the way Skydive writes on top of the screen. Text arrives in chunks from
/// the model; it is revealed at an even pace with a breathing dot at its end, and a recolor ("make it green") fades
/// the card into the new color.
struct AnswerCard: View {
    var text: String
    var streaming: Bool
    var tint: Color? = nil

    var body: some View {
        let ink = CardStyle.ink(on: tint)
        HStack(alignment: .lastTextBaseline, spacing: 6) {
            TypewriterText(target: text, streaming: streaming)
                .font(.system(size: 16, weight: .regular))
                .foregroundStyle(ink)
                .multilineTextAlignment(.leading)
                .fixedSize(horizontal: false, vertical: true)
            if streaming {
                BreathingDot(color: ink)
                    .transition(.scale(scale: 0.2).combined(with: .opacity))
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
        .background(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(tint ?? CardStyle.paper))
        .shadow(color: .black.opacity(0.18), radius: 14, y: 4)
        .frame(maxWidth: 460, alignment: .leading)
        .animation(.easeInOut(duration: 0.35), value: tint)
        .animation(.easeOut(duration: 0.2), value: streaming)
    }
}

enum CardStyle {
    static let paper = Color(white: 0.985)
    static let text = Color(white: 0.08)

    /// Dark text on light cards (white, green, yellow), white text on dark ones (blue, purple, red, black).
    static func ink(on tint: Color?) -> Color {
        guard let tint, let rgb = NSColor(tint).usingColorSpace(.sRGB) else { return text }
        let luminance = 0.2126 * rgb.redComponent + 0.7152 * rgb.greenComponent + 0.0722 * rgb.blueComponent
        return luminance > 0.55 ? text : .white
    }
}

/// Reveals `target` at an even pace (about 90 characters a second) instead of in the model's chunks; a text that is
/// not a continuation of what is shown appears at once.
struct TypewriterText: View {
    var target: String
    var streaming: Bool
    @State private var shown = 0
    @State private var startedAt = Date()
    @State private var from = 0
    private static let charsPerSecond = 90.0

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 60, paused: shown >= target.count)) { timeline in
            let count = visibleCount(at: timeline.date)
            Text(String(target.prefix(count)))
                .onChange(of: count) { _, now in if now >= target.count { shown = target.count } }
        }
        .onAppear { shown = streaming ? 0 : target.count; from = shown; startedAt = Date() }
        .onChange(of: target) { old, new in
            if !new.hasPrefix(String(old.prefix(min(old.count, shown)))) || !streaming && old.isEmpty {
                shown = new.count  // a different text: no typing
            }
            from = min(shown, new.count)
            startedAt = Date()
        }
    }

    private func visibleCount(at date: Date) -> Int {
        let grown = from + Int(date.timeIntervalSince(startedAt) * Self.charsPerSecond)
        return min(target.count, max(grown, shown))
    }
}

/// The dot at the end of text that is still being written: it breathes.
struct BreathingDot: View {
    var color: Color

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30)) { timeline in
            let phase = (sin(timeline.date.timeIntervalSinceReferenceDate * 2 * .pi / 1.1) + 1) / 2
            Circle().fill(color)
                .frame(width: 8, height: 8)
                .scaleEffect(0.75 + 0.25 * phase)
                .opacity(0.55 + 0.45 * phase)
        }
        .frame(width: 8, height: 8)
    }
}

/// A card appears like Skydive's: from slightly smaller and blurred, settling with a spring.
struct CardAppear: ViewModifier {
    @State private var shown = false

    func body(content: Content) -> some View {
        content
            .scaleEffect(shown ? 1 : 0.94, anchor: .topLeading)
            .blur(radius: shown ? 0 : 6)
            .opacity(shown ? 1 : 0)
            .onAppear { withAnimation(.spring(response: 0.34, dampingFraction: 0.82)) { shown = true } }
    }
}

/// Captions sit just below and left of where the agent worked (or the pointer), like Skydive's subtitles,
/// and flip above / leftwards near the screen edges.
struct CaptionStack: View {
    var cards: [Card]
    var screen: CGSize
    var hovered: Bool = false
    var onClose: () -> Void = {}
    private let width: CGFloat = 440

    var body: some View {
        let anchor = cards.first?.anchor ?? CGPoint(x: screen.width - width - 60, y: 120)
        let below = anchor.y + 260 < screen.height
        let x = min(max(anchor.x - 40, 16), screen.width - width - 16)
        VStack(alignment: .leading, spacing: 5) {
            ForEach(cards) { card in
                HStack(alignment: .lastTextBaseline, spacing: 6) {
                    TypewriterText(target: card.text, streaming: card.streaming)
                        .font(.system(size: 16))
                        .foregroundStyle(CardStyle.text)
                        .fixedSize(horizontal: false, vertical: true)
                    if card.streaming {
                        BreathingDot(color: CardStyle.text)
                            .transition(.scale(scale: 0.2).combined(with: .opacity))
                    }
                }
                .transition(.asymmetric(insertion: .opacity.combined(with: .offset(y: 6)), removal: .opacity))
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(CardStyle.paper))
        .shadow(color: .black.opacity(0.18), radius: 14, y: 4)
        .background(GeometryReader { geo in
            Color.clear.preference(key: CaptionRectKey.self, value: cards.isEmpty ? .zero : geo.frame(in: .named("overlay")))
        })
        .overlay(alignment: .topTrailing) {
            if hovered && !cards.isEmpty {  // the pointer is over the captions: they can be closed
                Button(action: onClose) {
                    Image(systemName: "xmark")
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(.white)
                        .frame(width: 20, height: 20)
                        .background(Circle().fill(Color.black.opacity(0.78)))
                }
                .buttonStyle(.plain)
                .help("Close")
                .accessibilityLabel("Close captions")
                .reportsHotRect()
                .offset(x: 7, y: -7)
                .transition(.opacity)
            }
        }
        .animation(.easeOut(duration: 0.12), value: hovered)
        .modifier(CardAppear())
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

    private var ink: Color { Self.color(annotation.color) }

    static func color(_ name: String) -> Color {
        switch name.lowercased() {
        case "red": return Color(red: 1.0, green: 0.27, blue: 0.27)
        case "yellow": return Color(red: 1.0, green: 0.84, blue: 0.2)
        case "green": return Color(red: 0.2, green: 0.82, blue: 0.45)
        case "blue": return Color(red: 0.25, green: 0.56, blue: 1.0)
        case "purple": return Color(red: 0.66, green: 0.42, blue: 1.0)
        case "white": return .white
        case "black": return .black
        case "teal": return Palette.teal
        default: return Palette.coral
        }
    }

    var body: some View {
        ZStack(alignment: .topLeading) {
            if annotation.shape == "highlight" {
                RoundedRectangle(cornerRadius: 6).fill(ink.opacity(0.28))
                    .frame(width: annotation.rect.width + 8, height: annotation.rect.height + 6)
                    .position(x: annotation.rect.midX, y: annotation.rect.midY)
                    .opacity(drawn)
                    .allowsHitTesting(false)
            }
            shape
                .trim(from: 0, to: drawn)
                .stroke(ink, style: StrokeStyle(lineWidth: 4, lineCap: .round, lineJoin: .round))
                .shadow(color: ink.opacity(0.45), radius: 6)
                .allowsHitTesting(false)
            if annotation.shape == "text", let text = annotation.text, !text.isEmpty {
                Text(text)  // handwriting-like text right on the screen, no card
                    .font(.system(size: 22, weight: .heavy, design: .rounded))
                    .foregroundStyle(ink)
                    .shadow(color: .black.opacity(0.7), radius: 2)
                    .shadow(color: .black.opacity(0.4), radius: 6)
                    .fixedSize()
                    .position(x: annotation.rect.minX, y: annotation.rect.minY)
                    .offset(x: 0, y: 0)
                    .opacity(drawn)
                    .allowsHitTesting(false)
            } else if let text = annotation.text, !text.isEmpty {
                AnswerCard(text: text, streaming: false, tint: annotation.color == "coral" || annotation.color.isEmpty ? nil : ink)
                    .modifier(CardAppear())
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
        .animation(.easeInOut(duration: 0.35), value: annotation.color)  // "make it green": a fade, not a jump
    }

    private var shape: Path {
        switch annotation.shape {
        case "box":
            return Path(roundedRect: frame, cornerRadius: 10)
        case "underline":
            var path = Path()
            path.move(to: CGPoint(x: annotation.rect.minX - 4, y: annotation.rect.maxY + 4))
            path.addQuadCurve(to: CGPoint(x: annotation.rect.maxX + 4, y: annotation.rect.maxY + 3),
                              control: CGPoint(x: annotation.rect.midX, y: annotation.rect.maxY + 8))
            return path
        case "highlight", "text", "label":
            return Path()
        case "line", "arrow" where annotation.to != nil:
            let from = CGPoint(x: annotation.rect.midX, y: annotation.rect.midY)
            let tip = annotation.to ?? from
            var path = Path()
            path.move(to: from)
            path.addLine(to: tip)
            if annotation.shape == "arrow" {
                let angle = atan2(tip.y - from.y, tip.x - from.x)
                for delta in [-0.5, 0.5] {
                    path.move(to: tip)
                    path.addLine(to: CGPoint(x: tip.x - 16 * cos(angle + delta), y: tip.y - 16 * sin(angle + delta)))
                }
            }
            return path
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

/// A soft light around the agent's hand, so the eye finds it at once while it moves fast.
struct CursorGlow: View {
    var body: some View {
        Circle()
            .fill(RadialGradient(colors: [Palette.coral.opacity(0.38), Palette.coral.opacity(0)],
                                 center: .center, startRadius: 2, endRadius: 46))
            .frame(width: 92, height: 92)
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
                CursorGlow().position(cursor.point)
                    .animation(.spring(response: 0.12, dampingFraction: 0.9), value: cursor.point)
                AgentPointer(size: 28)
                    .position(x: cursor.point.x + 10, y: cursor.point.y + 12)
                    .animation(.spring(response: 0.12, dampingFraction: 0.9), value: cursor.point)  // keeps up
            }
        case .follow:
            // Dexter-1 drives the real pointer: ring it so it is clearly the agent's hand.
            TimelineView(.animation(minimumInterval: 1.0 / 60)) { _ in
                let m = NSEvent.mouseLocation
                let p = CGPoint(x: m.x, y: screenHeight - m.y)
                ZStack {
                    CursorGlow()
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
            ForEach(state.notes) { note in
                NoteCard(note: note, onClose: { onCloseAnnotation(note.id) })
                    .frame(width: size.width, height: size.height, alignment: NoteCard.alignment(note.corner))
            }
            CaptionStack(cards: state.cards, screen: size, hovered: state.captionsHovered,
                         onClose: { withAnimation(.easeOut(duration: 0.2)) { state.cards.removeAll() } })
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
    private var captionRect: CGRect = .zero
    private let state: AppState
    private var timer: Timer?
    private let screenHeight: CGFloat

    init(state: AppState, onCloseAnnotation: @escaping (String) -> Void) {
        let screen = NSScreen.screens.first ?? NSScreen.main!
        screenHeight = screen.frame.height
        self.state = state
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
        }.onPreferenceChange(CaptionRectKey.self) { [weak self] rect in
            MainActor.assumeIsolated { self?.captionRect = rect }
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
        // the captions stay click-through; only their close button takes clicks, shown while the pointer is near
        let overCaptions = captionRect != .zero && captionRect.insetBy(dx: -12, dy: -12).contains(p)
        if state.captionsHovered != overCaptions { state.captionsHovered = overCaptions }
    }
}

/// A card Pip keeps updated in a corner: a to-do list with done items struck through.
struct NoteCard: View {
    var note: Note
    var onClose: () -> Void

    static func alignment(_ corner: String) -> Alignment {
        switch corner {
        case "top-left": return .topLeading
        case "bottom-left": return .bottomLeading
        case "bottom-right": return .bottomTrailing
        default: return .topTrailing
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack {
                if !note.title.isEmpty {
                    Text(note.title).font(.system(size: 14, weight: .bold, design: .rounded)).foregroundStyle(.white)
                }
                Spacer(minLength: 12)
                Button(action: onClose) {
                    Image(systemName: "xmark").font(.system(size: 9, weight: .bold)).foregroundStyle(.white.opacity(0.8))
                        .frame(width: 18, height: 18).background(Circle().fill(.white.opacity(0.12)))
                }
                .buttonStyle(.plain)
                .reportsHotRect()
            }
            ForEach(Array(note.items.enumerated()), id: \.offset) { index, item in
                let done = note.done.contains(index)
                HStack(alignment: .firstTextBaseline, spacing: 7) {
                    Image(systemName: done ? "checkmark.circle.fill" : "circle")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(done ? Palette.teal : .white.opacity(0.55))
                    Text(item)
                        .font(.system(size: 13, weight: .medium))
                        .strikethrough(done, color: .white.opacity(0.7))
                        .foregroundStyle(.white.opacity(done ? 0.5 : 0.95))
                        .fixedSize(horizontal: false, vertical: true)
                }
                .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
        .padding(14)
        .frame(width: 260, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 16).fill(Color.black.opacity(0.88)))
        .shadow(color: .black.opacity(0.35), radius: 12, y: 4)
        .padding(.top, 70).padding(.horizontal, 20).padding(.bottom, 90)
        .animation(.easeOut(duration: 0.25), value: note)
    }
}
