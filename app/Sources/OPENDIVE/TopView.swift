import SwiftUI

/// The pill under the mascot: dark capsule, white semibold text, white stop button. Same anatomy as Skydive's.
struct Pill: View {
    var text: String
    var showStop: Bool
    var onStop: () -> Void

    var body: some View {
        HStack(spacing: 8) {
            Text(text)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(.white)
                .lineLimit(1)
                .truncationMode(.tail)
                .frame(maxWidth: 300)
                .fixedSize(horizontal: true, vertical: false)
            if showStop {
                StopButton(action: onStop)
            }
        }
        .padding(.leading, 12)
        .padding(.trailing, showStop ? 5 : 12)
        .padding(.vertical, 5)
        .background(Capsule().fill(Color(white: 0.20, opacity: 0.92)))
        .overlay(Capsule().strokeBorder(.white.opacity(0.10), lineWidth: 0.5))
        .shadow(color: .black.opacity(0.25), radius: 8, y: 2)
    }
}

struct StopButton: View {
    var action: () -> Void
    var body: some View {
        Button(action: action) {
            ZStack {
                Circle().fill(.white)
                RoundedRectangle(cornerRadius: 2.5).fill(Color(white: 0.15)).frame(width: 8, height: 8)
            }
            .frame(width: 20, height: 20)
        }
        .buttonStyle(.plain)
        .help("Stop (Esc Esc)")
    }
}

/// "Talk or type": the mascot turns into this field in typing mode (⌘D).
struct TalkField: View {
    @ObservedObject var state: AppState
    var onSubmit: (String) -> Void
    var onStop: () -> Void
    @FocusState private var focused: Bool
    @State private var sent = ""  // the request just sent, dissolving out of the field
    @State private var dissolving = false

    var body: some View {
        HStack(spacing: 8) {
            MeterMascot(meter: state.meter, phase: state.busy ? .acting : .listening, size: 22)
            TextField("Talk or type", text: $state.typed)
                .textFieldStyle(.plain)
                .font(.system(size: 14))
                .foregroundStyle(.white)
                .focused($focused)
                .overlay(alignment: .leading) {
                    // like Skydive: the sent words blur and drift up out of the field instead of vanishing
                    Text(sent)
                        .font(.system(size: 14))
                        .foregroundStyle(.white)
                        .lineLimit(1)
                        .blur(radius: dissolving ? 7 : 0)
                        .opacity(dissolving ? 0 : 1)
                        .offset(y: dissolving ? -9 : 0)
                        .allowsHitTesting(false)
                }
                .onSubmit {
                    let text = state.typed.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !text.isEmpty {
                        onSubmit(text)
                        sent = text
                        dissolving = false
                        withAnimation(.easeOut(duration: 0.45)) { dissolving = true }
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { if dissolving { sent = "" } }
                    }
                    state.typed = ""
                }
            MeterDots(meter: state.meter, muted: state.muted)
            StopButton(action: onStop)
        }
        .padding(.leading, 8)
        .padding(.trailing, 6)
        .padding(.vertical, 6)
        .frame(width: 300)
        .background(Capsule().fill(Color(white: 0.16, opacity: 0.95)))
        .overlay(Capsule().strokeBorder(Color(red: 0.25, green: 0.55, blue: 1.0), lineWidth: 2))
        .shadow(color: .black.opacity(0.3), radius: 10, y: 3)
        .onAppear { focused = true }
    }
}

/// The "····" in Skydive's field: four dots that bounce with the microphone level.
struct LevelDots: View {
    var level: Double
    var body: some View {
        HStack(spacing: 2.5) {
            ForEach(0..<4, id: \.self) { i in
                Capsule()
                    .fill(.white.opacity(0.85))
                    .frame(width: 2.5, height: 2.5 + CGFloat(level) * CGFloat([6, 10, 8, 5][i]))
            }
        }
        .frame(width: 20, height: 14)
        .animation(.easeOut(duration: 0.08), value: level)
    }
}

/// The review pause before a sensitive step.
struct ConfirmCard: View {
    var request: ConfirmRequest
    var onAnswer: (Bool) -> Void
    /// The card takes the keyboard when it appears, maybe while the user is typing elsewhere: a Return meant for
    /// their chat must not approve a send. Yes is armed a moment after the card shows; Stop always works.
    @State private var armed = false
    static let armAfter = 0.6

    private var counting: Bool { request.countdown != nil && !request.held }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30, paused: !counting)) { timeline in
            let total = request.countdown ?? 0
            let left = max(0, total - timeline.date.timeIntervalSince(request.shownAt))
            VStack(alignment: .leading, spacing: 10) {
                Text(heading(left: left))
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(.white.opacity(0.6))
                Text(request.label)
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(.white)
                    .lineLimit(2)
                Text(request.reason.prefix(1).uppercased() + request.reason.dropFirst())
                    .font(.system(size: 12))
                    .foregroundStyle(.white.opacity(0.7))
                if request.countdown != nil {
                    GeometryReader { geo in
                        Capsule().fill(.white.opacity(0.12))
                            .overlay(alignment: .leading) {
                                Capsule().fill(Palette.amber)
                                    .frame(width: geo.size.width * (request.held ? 1 : left / max(total, 0.1)))
                            }
                    }
                    .frame(height: 4)
                }
                HStack(spacing: 8) {
                    Spacer()
                    Button { onAnswer(false) } label: {
                        Text("Stop").font(.system(size: 13, weight: .semibold)).foregroundStyle(.white)
                            .padding(.horizontal, 14).padding(.vertical, 6)
                            .background(Capsule().fill(.white.opacity(0.14)))
                    }
                    .buttonStyle(.plain)
                    .keyboardShortcut(.cancelAction)
                    if request.countdown != nil {
                        Button { onAnswer(true) } label: {
                            HStack(spacing: 4) {
                                Text("Send now")
                                Image(systemName: "arrow.right.to.line")
                            }
                            .font(.system(size: 13, weight: .semibold)).foregroundStyle(.black)
                            .padding(.horizontal, 14).padding(.vertical, 6)
                            .background(Capsule().fill(.white))
                        }
                        .buttonStyle(.plain)
                        .keyboardShortcut(.tab, modifiers: [])
                        .disabled(!armed)
                        .opacity(armed ? 1 : 0.5)
                        Button("") { onAnswer(true) }.keyboardShortcut(.defaultAction).hidden().frame(width: 0)
                            .disabled(!armed)
                    } else {
                        Button { onAnswer(true) } label: {
                            HStack(spacing: 4) {
                                Text("Continue")
                                Image(systemName: "return")
                            }
                            .font(.system(size: 13, weight: .semibold)).foregroundStyle(.black)
                            .padding(.horizontal, 14).padding(.vertical, 6)
                            .background(Capsule().fill(.white))
                        }
                        .buttonStyle(.plain)
                        .keyboardShortcut(.defaultAction)
                        .disabled(!armed)
                        .opacity(armed ? 1 : 0.5)
                    }
                }
            }
        }
        .task(id: request.id) {
            armed = false
            try? await Task.sleep(nanoseconds: UInt64(Self.armAfter * 1_000_000_000))
            armed = true
        }
        .padding(14)
        .frame(width: 320)
        .background(RoundedRectangle(cornerRadius: 18).fill(Color.black.opacity(0.94)))
        .overlay(RoundedRectangle(cornerRadius: 18).strokeBorder(Palette.amber.opacity(0.6), lineWidth: 1))
        .shadow(color: .black.opacity(0.35), radius: 14, y: 4)
    }

    private func heading(left: Double) -> String {
        guard request.countdown != nil else { return "Review before I continue" }
        if request.held { return "Paused - Tab or say “send”, Esc to stop" }
        return "Sending in \(Int(left.rounded(.up))) s - Tab sends now, Esc stops"
    }
}

/// Everything in the floating panel at the top center of the screen.
struct TopView: View {
    @ObservedObject var state: AppState
    var actions: TopActions
    @State private var hovering = false

    var body: some View {
        VStack(spacing: 6) {
            if state.inputMode == .typing && !state.busy {
                TalkField(state: state, onSubmit: actions.submit, onStop: actions.stop)
                    .transition(.scale(scale: 0.6).combined(with: .opacity))
            } else {
                ZStack(alignment: .topLeading) {
                    LivelyMascot(state: state, meter: state.meter, size: 46)
                        .onTapGesture { actions.toggleMute() }
                    if hovering {
                        Button(action: actions.hide) {
                            Image(systemName: "xmark")
                                .font(.system(size: 8, weight: .bold))
                                .foregroundStyle(.white)
                                .frame(width: 16, height: 16)
                                .background(Circle().fill(Color(white: 0.25)))
                        }
                        .buttonStyle(.plain)
                        .offset(x: -4, y: -2)
                        .help("Hide (⌃Space)")
                    }
                }
                .onHover { hovering = $0 }
                Pill(text: state.pillText, showStop: true, onStop: actions.stop)
                    .transition(.opacity)
            }
            if let request = state.confirm {
                ConfirmCard(request: request, onAnswer: { actions.answer(request.id, $0) })
                    .transition(.move(edge: .top).combined(with: .opacity))
            }
            if let toast = state.toast {
                Text(toast)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(.white)
                    .lineLimit(2)
                    .frame(maxWidth: 300)
                    .padding(.horizontal, 10).padding(.vertical, 4)
                    .background(Capsule().fill(Palette.teal.opacity(0.9)))
                    .transition(.opacity)
            }
            if let metrics = state.lastMetrics, !state.busy {
                Text(metrics)
                    .font(.system(size: 10, weight: .medium).monospacedDigit())
                    .foregroundStyle(.white.opacity(0.85))
                    .padding(.horizontal, 8).padding(.vertical, 3)
                    .background(Capsule().fill(Color(white: 0.2, opacity: 0.85)))
                    .transition(.opacity)
            }
        }
        .padding(10)
        .animation(.spring(response: 0.32, dampingFraction: 0.8), value: state.inputMode)
        .animation(.spring(response: 0.32, dampingFraction: 0.8), value: state.confirm)
        .animation(.easeInOut(duration: 0.2), value: state.phase)
        .fixedSize()
    }
}

struct TopActions {
    var submit: (String) -> Void
    var stop: () -> Void
    var hide: () -> Void
    var toggleMute: () -> Void
    var answer: (String, Bool) -> Void
}


/// The mascot fed by the microphone meter: only this view redraws when the level moves.
struct MeterMascot: View {
    @ObservedObject var meter: AudioMeter
    var phase: Phase
    var size: CGFloat

    var body: some View {
        PipMascot(phase: phase, level: meter.level, size: size)
    }
}

struct MeterDots: View {
    @ObservedObject var meter: AudioMeter
    var muted: Bool

    var body: some View {
        LevelDots(level: muted ? 0 : meter.level)
    }
}


/// The widget's Pip, alive: rings go out from it while you talk, it hops with a glint when it understands the words
/// were for it, and it bobs while it answers.
struct LivelyMascot: View {
    @ObservedObject var state: AppState
    @ObservedObject var meter: AudioMeter
    var size: CGFloat

    private var active: Bool {
        let recent = { (date: Date?) in date.map { Date().timeIntervalSince($0) < 2.5 } ?? false }
        return state.phase == .listening || recent(state.noticedAt) || recent(state.talkingAt)
    }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30, paused: !active)) { timeline in
            let now = timeline.date
            let accent = PipTheme.current.accent
            let noticed = state.noticedAt.map { now.timeIntervalSince($0) } ?? 99
            let talking = state.talkingAt.map { now.timeIntervalSince($0) } ?? 99
            let hop = noticed < 0.7 ? sin(min(1, noticed / 0.7) * .pi) * size * 0.16 : 0
            let pop = noticed < 0.5 ? 1 + sin(min(1, noticed / 0.5) * .pi) * 0.12 : 1
            let bob = talking < 1.6 ? sin(now.timeIntervalSinceReferenceDate * 14) * size * 0.025 : 0
            let level = min(1, meter.level * 1.4)
            ZStack {
                if state.phase == .listening && level > 0.04 {
                    // the voice, as rings leaving Pip
                    ForEach(0..<3, id: \.self) { i in
                        let p = (now.timeIntervalSinceReferenceDate * 0.9 + Double(i) / 3).truncatingRemainder(dividingBy: 1)
                        Circle()
                            .stroke(accent.opacity((1 - p) * 0.55 * level), lineWidth: 1.5)
                            .frame(width: size * (0.9 + p * 0.9), height: size * (0.9 + p * 0.9))
                    }
                }
                if noticed < 0.9 {
                    // the glint of "that's for me"
                    let p = noticed / 0.9
                    ForEach(0..<6, id: \.self) { i in
                        let angle = Double(i) / 6 * 2 * .pi - .pi / 2
                        Capsule().fill(accent.opacity(1 - p))
                            .frame(width: 2.5, height: size * 0.16)
                            .offset(y: -size * (0.55 + p * 0.35))
                            .rotationEffect(.radians(angle))
                    }
                }
                PipMascot(phase: state.phase, level: meter.level, size: size)
                    .scaleEffect(pop)
                    .offset(y: -hop + bob)
            }
            .frame(width: size, height: size)
        }
    }
}
