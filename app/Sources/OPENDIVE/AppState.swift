import SwiftUI

enum Phase: String {
    case idle, listening, typing, thinking, acting, paused, confirming, done, error, stopped
}

enum InputMode: String { case voice, typing }

/// A caption: streams in word by word next to where the agent is working (Skydive's "subtitles").
struct Card: Identifiable, Equatable {
    let id: String
    var text: String
    var anchor: CGPoint?
    var streaming: Bool
}

struct Annotation: Identifiable, Equatable {
    let id: String
    let shape: String
    let rect: CGRect
    let text: String?
    var color: String = "coral"
    /// For "line" and a two-point "arrow": the second point (screen points).
    var to: CGPoint? = nil
}

/// A small card Pip keeps on screen and updates (a to-do list, a running summary).
struct Note: Identifiable, Equatable {
    let id: String
    var title: String
    var items: [String]
    var done: Set<Int>
    var corner: String
}

struct ConfirmRequest: Identifiable, Equatable {
    let id: String
    let label: String
    let reason: String
    /// Sending goes by itself after this many seconds unless stopped (Skydive's timer); nil = wait for a yes.
}

struct AgentCursor: Equatable {
    enum Mode { case hidden, fly, follow }
    var mode: Mode = .hidden
    var point: CGPoint = .zero
    var clicks: Int = 0  // bumps on every click: drives the ripple
}

/// The single source of truth for the UI. Everything the harness says ends up here.
@MainActor
final class AppState: ObservableObject {
    static let shared = AppState()

    @Published var mode: AssistMode = .ask
    @Published var role = PeepRole(rawValue: UserDefaults.standard.string(forKey: "peepRole") ?? "") ?? .general
    @Published var expanded = false
    @Published var editingCorrection = false
    @Published var reply = ""
    @Published var artifact: PeepArtifact?
    @Published var think = false
    @Published var questionID: String?
    @Published var questionText = ""
    @Published var reference = ""
    @Published var photoPreview: NSImage?
    var photoData: Data?
    var thread = UUID().uuidString
    var readRequest: String?
    @Published var phase: Phase = .idle
    @Published var inputMode: InputMode = .voice
    @Published var title = ""
    @Published var transcript = ""
    @Published var typed = ""
    @Published var detail = ""
    @Published var cards: [Card] = []
    @Published var captionsHovered = false  // the pointer is over the captions: their close button shows
    @Published var annotations: [Annotation] = []
    @Published var notes: [Note] = []
    @Published var confirm: ConfirmRequest?
    /// The microphone level lives in its own small object: it changes many times a second while the mic is on, and
    /// as a field of AppState it made every view watching the state (the full-screen overlay too) redraw each time.
    let meter = AudioMeter()
    var audioLevel: Double {
        get { meter.level }
        set { meter.level = newValue }
    }
    @Published var connected = false
    @Published var vlaStatus = "off"
    @Published var planner = ""
    @Published var lastMetrics: String?
    @Published var cursor = AgentCursor()
    @Published var visible = true
    @Published var muted = false
    @Published var toast: String?
    // Settings window
    @Published var brains: [BrainInfo] = BrainInfo.defaults
    @Published var brain = "claude"
    @Published var brainChecks: [String: BrainCheck] = [:]
    @Published var noticedAt: Date?  // Pip just understood the words were for it: a hop and a glint
    @Published var talkingAt: Date?  // Pip is answering: it bobs as it speaks
    @Published var onboarding = false  // the setup window is open: speech goes to its voice check, not to tasks
    @Published var onboardingHeard = ""
    @Published var dexterURL = ""
    @Published var modelSpeed = "default"
    /// Start Spotlight, an app or a tab from half a sentence with a local model (off: it shares the GPU).
    @Published var instant = false
    @Published var escalateModel = "claude-sonnet-5-5"  // the model a failed step is replanned with
    @Published var escalateOptions: [ModelOption] = []
    @Published var actionSpeed = "balanced"
    @Published var voiceLocale: String?
    @Published var speakReplies = false
    @Published var shortcut = "⌃Space"
    @Published var screenRecordingOK: Bool?
    @Published var accessibilityOK: Bool?
    /// Live mode (Gemini Live): one realtime model hears, watches and acts while it talks.
    @Published var live = false
    @Published var liveDetail = ""
    @Published var liveHasKey = false

    var busy: Bool { [.thinking, .acting, .paused, .confirming].contains(phase) }

    /// The text in the pill under the mascot, exactly where Skydive shows "Listening" or the task name.
    var pillText: String {
        if questionID != nil { return "Waiting for you" }
        switch phase {
        case .idle: return live ? (muted ? "Live · Muted" : "Live") : "\(mode.title) · \(muted ? "Muted" : "Listening")"
        case .listening: return "Listening"
        case .typing: return "Talk or type"
        case .thinking: return title.isEmpty ? "Thinking…" : title
        case .acting: return title.isEmpty ? "Working…" : title
        case .paused: return "Paused – you have the mouse"
        case .confirming: return "Waiting for you"
        case .done: return detail.isEmpty ? "Done" : detail
        case .error: return detail.isEmpty ? "Something went wrong" : detail
        case .stopped: return "Stopped"
        }
    }

    /// Create or update a caption by id (partial text while the model is still writing it).
    func caption(id: String, text: String, anchor: CGPoint?, streaming: Bool) {
        if let index = cards.firstIndex(where: { $0.id == id }) {
            cards[index].text = text
            cards[index].streaming = streaming
            if cards[index].anchor == nil { cards[index].anchor = anchor }
        } else {
            cards.append(Card(id: id, text: text, anchor: anchor ?? cards.last?.anchor, streaming: streaming))
            if cards.count > 6 { cards.removeFirst(cards.count - 6) }
        }
    }

    func say(_ text: String) {
        caption(id: UUID().uuidString, text: text, anchor: cards.last?.anchor, streaming: false)
    }

    func resetForTask() {
        title = ""
        detail = ""
        cards.removeAll()
        confirm = nil
        lastMetrics = nil
    }
}


/// The microphone level, watched only by the views that show it (the mascot, the level dots).
final class AudioMeter: ObservableObject {
    @Published var level: Double = 0
    private var lastShown = Date.distantPast

    /// Smooth a raw level in, publishing at most 20 times a second and only on a visible change.
    func feed(_ raw: Double) {
        let next = level * 0.6 + raw * 0.4
        let now = Date()
        if abs(next - level) < 0.02 && next > 0.01 { return }
        if now.timeIntervalSince(lastShown) < 0.05 && abs(next - level) < 0.15 { return }
        lastShown = now
        level = next
    }
}
