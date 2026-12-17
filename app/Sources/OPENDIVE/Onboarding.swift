import AppKit
import AVFoundation
import Speech
import SwiftUI

/// First run: a short, native setup assistant. Pick a brain and prove its key works, allow the macOS permissions
/// Pip needs (macOS asks; Pip never clicks those dialogs), hear the microphone once, learn the shortcut.
/// Progress survives a relaunch (Screen Recording often asks to reopen the app).
enum OnboardingStep: Int, CaseIterable {
    case welcome, brain, permissions, voice, ready

    var label: String {
        switch self {
        case .welcome: return "Welcome"
        case .brain: return "Brain"
        case .permissions: return "Permissions"
        case .voice: return "Voice"
        case .ready: return "Ready"
        }
    }
}

enum PermissionKind: CaseIterable {
    case accessibility, screen, microphone, speech

    var title: String {
        switch self {
        case .accessibility: return "Accessibility"
        case .screen: return "Screen Recording"
        case .microphone: return "Microphone"
        case .speech: return "Speech Recognition"
        }
    }

    var why: String {
        switch self {
        case .accessibility: return "Click, type and press buttons for you"
        case .screen: return "See what is on the screen"
        case .microphone: return "Hear what you ask"
        case .speech: return "Turn speech into text on this Mac"
        }
    }

    var symbol: String {
        switch self {
        case .accessibility: return "hand.point.up.left"
        case .screen: return "rectangle.dashed.badge.record"
        case .microphone: return "mic"
        case .speech: return "waveform"
        }
    }

    var required: Bool { self != .speech }  // the on-device recognizer works without Apple's speech service

    var settingsPane: String {
        switch self {
        case .accessibility: return "Privacy_Accessibility"
        case .screen: return "Privacy_ScreenCapture"
        case .microphone: return "Privacy_Microphone"
        case .speech: return "Privacy_SpeechRecognition"
        }
    }
}

struct OnboardingActions {
    var checkBrain: (_ id: String, _ model: String, _ key: String?) -> Void
    var useBrain: (_ id: String, _ model: String, _ key: String?) -> Void
    var setDemo: (_ on: Bool) -> Void
    var listen: () -> Void
    var finish: () -> Void
}

@MainActor
final class OnboardingModel: ObservableObject {
    static let stepKey = "onboardingStep"
    static let doneKey = "onboarded"

    @Published var step: OnboardingStep
    @Published var granted: [PermissionKind: Bool] = [:]
    @Published var asked: Set<PermissionKind> = []
    @Published var selected = "claude"
    @Published var key = ""
    @Published var demo = UserDefaults.standard.bool(forKey: "demoMode")
    @Published var brainReady = false
    private var timer: Timer?

    init(step: OnboardingStep? = nil) {
        self.step = step ?? OnboardingStep(rawValue: UserDefaults.standard.integer(forKey: Self.stepKey)) ?? .welcome
        refresh()
    }

    static var needed: Bool { !UserDefaults.standard.bool(forKey: doneKey) }

    func go(_ next: OnboardingStep) {
        withAnimation(.easeInOut(duration: 0.2)) { step = next }
        UserDefaults.standard.set(next.rawValue, forKey: Self.stepKey)
    }

    func next() { if let n = OnboardingStep(rawValue: step.rawValue + 1) { go(n) } }
    func back() { if let p = OnboardingStep(rawValue: step.rawValue - 1) { go(p) } }

    /// Permissions change in System Settings, outside the app: look again every second while the window is open.
    func watch() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.refresh() }
        }
    }

    func stopWatching() {
        timer?.invalidate()
        timer = nil
    }

    func refresh() {
        let now: [PermissionKind: Bool] = [
            .accessibility: AXIsProcessTrusted(),
            .screen: CGPreflightScreenCaptureAccess(),
            .microphone: AVCaptureDevice.authorizationStatus(for: .audio) == .authorized,
            .speech: SFSpeechRecognizer.authorizationStatus() == .authorized,
        ]
        if now != granted { granted = now }
    }

    var requiredAllowed: Bool { PermissionKind.allCases.filter(\.required).allSatisfy { granted[$0] == true } }

    /// The macOS prompt the first time; System Settings once macOS has stopped asking.
    func request(_ kind: PermissionKind) {
        let first = !asked.contains(kind)
        asked.insert(kind)
        switch kind {
        case .accessibility:
            let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            if AXIsProcessTrustedWithOptions(options) { refresh(); return }
            if !first { openSettings(kind) }
        case .screen:
            if CGRequestScreenCaptureAccess() { refresh(); return }
            if !first { openSettings(kind) }
        case .microphone:
            if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
                AVCaptureDevice.requestAccess(for: .audio) { _ in Task { @MainActor in self.refresh() } }
            } else {
                openSettings(kind)
            }
        case .speech:
            if SFSpeechRecognizer.authorizationStatus() == .notDetermined {
                SFSpeechRecognizer.requestAuthorization { _ in Task { @MainActor in self.refresh() } }
            } else {
                openSettings(kind)
            }
        }
    }

    func openSettings(_ kind: PermissionKind) {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(kind.settingsPane)") {
            NSWorkspace.shared.open(url)
        }
    }
}

// MARK: - view

struct OnboardingView: View {
    @ObservedObject var state: AppState
    @ObservedObject var model: OnboardingModel
    @ObservedObject var meter: AudioMeter
    var actions: OnboardingActions

    var body: some View {
        HStack(spacing: 0) {
            sidebar
            Divider()
            VStack(alignment: .leading, spacing: 0) {
                content
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                    .padding(.horizontal, 40)
                    .padding(.top, 52)
                footer
            }
        }
        .frame(width: 780, height: 560)
        .background(VisualEffect(material: .windowBackground))
    }

    // MARK: sidebar

    private var mascotPhase: Phase {
        switch model.step {
        case .welcome: return .idle
        case .brain: return state.brainChecks[model.selected]?.ok == nil && state.brainChecks[model.selected] != nil ? .thinking : .idle
        case .permissions: return model.requiredAllowed ? .done : .confirming
        case .voice: return state.onboardingHeard.isEmpty ? .listening : .done
        case .ready: return .done
        }
    }

    private var sidebar: some View {
        VStack(alignment: .leading, spacing: 28) {
            PipMascot(phase: mascotPhase, level: meter.level, size: 96)
                .frame(maxWidth: .infinity)
                .padding(.top, 52)
            VStack(alignment: .leading, spacing: 14) {
                ForEach(OnboardingStep.allCases, id: \.self) { step in
                    HStack(spacing: 10) {
                        ZStack {
                            Circle()
                                .fill(step.rawValue < model.step.rawValue ? Color.accentColor : Color.clear)
                                .overlay(Circle().stroke(step == model.step ? Color.accentColor : Color.secondary.opacity(0.4), lineWidth: 1.5))
                                .frame(width: 20, height: 20)
                            if step.rawValue < model.step.rawValue {
                                Image(systemName: "checkmark").font(.system(size: 10, weight: .bold)).foregroundStyle(.white)
                            } else {
                                Text("\(step.rawValue + 1)").font(.system(size: 11, weight: .semibold, design: .rounded))
                                    .foregroundStyle(step == model.step ? Color.accentColor : .secondary)
                            }
                        }
                        Text(step.label)
                            .font(.system(size: 13, weight: step == model.step ? .semibold : .regular))
                            .foregroundStyle(step == model.step ? .primary : .secondary)
                    }
                }
            }
            .padding(.horizontal, 28)
            Spacer()
        }
        .frame(width: 220)
        .background(VisualEffect(material: .sidebar))
    }

    // MARK: footer

    private var footer: some View {
        HStack {
            if model.step != .welcome {
                Button("Back") { model.back() }
                    .keyboardShortcut(.cancelAction)
            }
            Spacer()
            if let skip = skipTitle {
                Button(skip) { model.next() }
            }
            Button(primaryTitle) { primary() }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .disabled(!canContinue)
        }
        .controlSize(.large)
        .padding(.horizontal, 40)
        .padding(.vertical, 24)
    }

    private var primaryTitle: String {
        switch model.step {
        case .welcome: return "Get Started"
        case .ready: return "Start Using Pip"
        default: return "Continue"
        }
    }

    private var skipTitle: String? {
        switch model.step {
        case .brain: return model.brainReady || model.demo ? nil : "Set Up Later"
        case .permissions: return model.requiredAllowed ? nil : "Later"
        case .voice: return state.onboardingHeard.isEmpty ? "Skip" : nil
        default: return nil
        }
    }

    private var canContinue: Bool {
        switch model.step {
        case .brain: return model.brainReady || model.demo
        case .permissions: return model.requiredAllowed
        case .voice: return !state.onboardingHeard.isEmpty
        default: return true
        }
    }

    private func primary() {
        if model.step == .ready { actions.finish() } else { model.next() }
    }

    // MARK: steps

    @ViewBuilder private var content: some View {
        switch model.step {
        case .welcome: welcome
        case .brain: brain
        case .permissions: permissions
        case .voice: voice
        case .ready: ready
        }
    }

    private func heading(_ title: String, _ subtitle: String) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title).font(.system(size: 28, weight: .bold))
            Text(subtitle).font(.system(size: 15)).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
    }

    private var welcome: some View {
        VStack(alignment: .leading, spacing: 28) {
            heading("Meet Pip", "Talk to your Mac in your own words. Pip clicks, types and finds things for you, and starts while you are still talking")
            VStack(alignment: .leading, spacing: 16) {
                feature("waveform", "Say what you want", "In any language, the way you would ask a person")
                feature("cursorarrow.rays", "Watch it work", "Pip's own cursor and captions show every step")
                feature("hand.raised", "Stay in control", "Pip asks before it sends, deletes or pays. Esc stops it")
            }
            Text("Setup takes about two minutes").font(.system(size: 13)).foregroundStyle(.secondary)
        }
    }

    private func feature(_ symbol: String, _ title: String, _ text: String) -> some View {
        HStack(alignment: .top, spacing: 14) {
            Image(systemName: symbol).font(.system(size: 18)).foregroundStyle(Color.accentColor).frame(width: 26)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: 14, weight: .semibold))
                Text(text).font(.system(size: 13)).foregroundStyle(.secondary)
            }
        }
    }

    // brain

    private var choices: [BrainInfo] { state.brains }

    private var brain: some View {
        VStack(alignment: .leading, spacing: 20) {
            heading("Choose Pip's brain", "The model that understands you and plans each step. You can change it any time in Settings")
            ScrollView {
                VStack(spacing: 8) {
                    ForEach(choices) { info in brainRow(info) }
                    demoRow
                }
                .padding(.bottom, 4)
            }
        }
    }

    private func brainRow(_ info: BrainInfo) -> some View {
        let picked = model.selected == info.id && !model.demo
        return VStack(alignment: .leading, spacing: 12) {
            Button {
                model.demo = false
                model.selected = info.id
                model.key = ""
                model.brainReady = state.brainChecks[info.id]?.ok == true
            } label: {
                HStack(spacing: 12) {
                    Image(systemName: picked ? "largecircle.fill.circle" : "circle")
                        .foregroundStyle(picked ? Color.accentColor : .secondary)
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(info.label).font(.system(size: 14, weight: .semibold))
                            if info.id == "claude" { tag("Recommended") }
                            if info.hasKey { tag("Key saved") }
                        }
                        Text(info.note).font(.system(size: 12)).foregroundStyle(.secondary).lineLimit(2)
                    }
                    Spacer()
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if picked { keyForm(info) }
        }
        .padding(14)
        .background(RoundedRectangle(cornerRadius: 10).fill(Color.primary.opacity(picked ? 0.07 : 0.03)))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(picked ? Color.accentColor.opacity(0.6) : Color.clear, lineWidth: 1))
    }

    @ViewBuilder private func keyForm(_ info: BrainInfo) -> some View {
        let check = state.brainChecks[info.id]
        VStack(alignment: .leading, spacing: 10) {
            if info.needsKey || info.id == "claude" {
                HStack(spacing: 8) {
                    SecureField(info.hasKey ? "Saved in your Keychain. Paste a new key to replace it" : "Paste your API key",
                                text: $model.key)
                        .textFieldStyle(.roundedBorder)
                    if let url = info.keyURL.flatMap(URL.init(string:)) {
                        Link("Get a key", destination: url).font(.system(size: 13))
                    }
                }
                if info.id == "claude" {
                    Text("No key? Run “ant auth login” in Terminal to sign in instead")
                        .font(.system(size: 12)).foregroundStyle(.secondary)
                }
            }
            HStack(spacing: 10) {
                Button(check?.ok == nil && check != nil ? "Checking…" : "Check and Use") {
                    let key = model.key.trimmingCharacters(in: .whitespacesAndNewlines)
                    model.brainReady = false
                    actions.checkBrain(info.id, info.model, key.isEmpty ? nil : key)
                }
                .disabled((check?.ok == nil && check != nil) || !state.connected)
                if !state.connected {
                    ProgressView().controlSize(.small)
                    Text("Starting Pip…").font(.system(size: 12)).foregroundStyle(.secondary)
                }
                if let check {
                    if check.ok == nil {
                        ProgressView().controlSize(.small)
                    } else {
                        Image(systemName: check.ok == true ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                            .foregroundStyle(check.ok == true ? Color.green : Color.orange)
                    }
                    Text(check.detail).font(.system(size: 12)).foregroundStyle(.secondary).lineLimit(2)
                }
            }
        }
        .padding(.leading, 28)
        .onChange(of: check) { _, now in
            // a key that works becomes the brain at once: the user should not have to press a second button
            if now?.ok == true, !model.brainReady {
                model.brainReady = true
                model.key = ""
                actions.useBrain(info.id, info.model, nil)
                if model.demo || UserDefaults.standard.bool(forKey: "demoMode") { actions.setDemo(false) }
            }
        }
    }

    private var demoRow: some View {
        Button {
            model.demo = true
            actions.setDemo(true)
        } label: {
            HStack(spacing: 12) {
                Image(systemName: model.demo ? "largecircle.fill.circle" : "circle")
                    .foregroundStyle(model.demo ? Color.accentColor : .secondary)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Try without a key").font(.system(size: 14, weight: .semibold))
                    Text("See how Pip works on a sample request. It will not touch your apps")
                        .font(.system(size: 12)).foregroundStyle(.secondary)
                }
                Spacer()
            }
            .padding(14)
            .background(RoundedRectangle(cornerRadius: 10).fill(Color.primary.opacity(model.demo ? 0.07 : 0.03)))
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(model.demo ? Color.accentColor.opacity(0.6) : Color.clear, lineWidth: 1))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func tag(_ text: String) -> some View {
        Text(text)
            .font(.system(size: 10, weight: .semibold))
            .padding(.horizontal, 6).padding(.vertical, 2)
            .background(Capsule().fill(Color.accentColor.opacity(0.15)))
            .foregroundStyle(Color.accentColor)
    }

    // permissions

    private var permissions: some View {
        VStack(alignment: .leading, spacing: 20) {
            heading("Allow Pip to help", "macOS asks you in its own window. Pip never answers those for you, and you can change them later in System Settings")
            VStack(spacing: 0) {
                ForEach(PermissionKind.allCases, id: \.self) { kind in
                    permissionRow(kind)
                    if kind != PermissionKind.allCases.last { Divider().padding(.leading, 48) }
                }
            }
            .background(RoundedRectangle(cornerRadius: 10).fill(Color.primary.opacity(0.04)))
            if model.asked.contains(.screen) && model.granted[.screen] != true {
                Label("After you allow Screen Recording, macOS may ask to reopen Pip. Setup continues where you left off",
                      systemImage: "info.circle")
                    .font(.system(size: 12)).foregroundStyle(.secondary)
            }
        }
        .onAppear { model.refresh() }
    }

    private func permissionRow(_ kind: PermissionKind) -> some View {
        let ok = model.granted[kind] == true
        return HStack(spacing: 14) {
            Image(systemName: kind.symbol).font(.system(size: 17)).foregroundStyle(Color.accentColor).frame(width: 22)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(kind.title).font(.system(size: 14, weight: .semibold))
                    if !kind.required { Text("Optional").font(.system(size: 11)).foregroundStyle(.secondary) }
                }
                Text(kind.why).font(.system(size: 12)).foregroundStyle(.secondary)
            }
            Spacer()
            if ok {
                Label("Allowed", systemImage: "checkmark.circle.fill")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(.green)
            } else {
                Button(model.asked.contains(kind) ? "Open Settings" : "Allow…") { model.request(kind) }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
    }

    // voice

    private var voice: some View {
        VStack(alignment: .leading, spacing: 24) {
            heading("Say hello", "Say anything, for example “Hi Pip”. This only checks that Pip hears you")
            VStack(spacing: 18) {
                LevelBars(level: meter.level)
                    .frame(height: 44)
                Text(state.onboardingHeard.isEmpty ? (state.transcript.isEmpty ? "Listening…" : state.transcript)
                                                   : "“\(state.onboardingHeard)”")
                    .font(.system(size: 18, weight: state.onboardingHeard.isEmpty ? .regular : .semibold))
                    .foregroundStyle(state.onboardingHeard.isEmpty && state.transcript.isEmpty ? .secondary : .primary)
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: .infinity)
                if !state.onboardingHeard.isEmpty {
                    Label("Pip heard you", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
                }
            }
            .padding(.vertical, 28)
            .frame(maxWidth: .infinity)
            .background(RoundedRectangle(cornerRadius: 12).fill(Color.primary.opacity(0.04)))
            if model.granted[.microphone] != true {
                Label("Allow the microphone in the previous step to use your voice", systemImage: "mic.slash")
                    .font(.system(size: 12)).foregroundStyle(.secondary)
            }
        }
        .onAppear { actions.listen() }
    }

    // ready

    private var ready: some View {
        VStack(alignment: .leading, spacing: 24) {
            heading("Pip is ready", "Pip waits at the top of the screen. Talk any time, or press the shortcut to show or hide it")
            HStack(spacing: 10) {
                Text("Show or hide Pip").font(.system(size: 14))
                Text(state.shortcut)
                    .font(.system(size: 13, weight: .medium, design: .monospaced))
                    .padding(.horizontal, 8).padding(.vertical, 4)
                    .background(RoundedRectangle(cornerRadius: 6).fill(Color.primary.opacity(0.08)))
            }
            VStack(alignment: .leading, spacing: 10) {
                Text("Try saying").font(.system(size: 13, weight: .semibold)).foregroundStyle(.secondary)
                example("Open Calculator and compute 56 × 78")
                example("Remind me to call Anna tomorrow at 10")
                example("What is open on my screen?")
            }
            if model.demo {
                Label("Demo mode: Pip shows a sample plan and does not touch your apps. Choose a brain in Settings to use it for real",
                      systemImage: "info.circle")
                    .font(.system(size: 12)).foregroundStyle(.secondary)
            }
        }
    }

    private func example(_ text: String) -> some View {
        HStack(spacing: 10) {
            Image(systemName: "quote.bubble").foregroundStyle(Color.accentColor)
            Text(text).font(.system(size: 14))
        }
    }
}

/// Five bars that follow the microphone level.
struct LevelBars: View {
    var level: Double

    var body: some View {
        HStack(alignment: .center, spacing: 5) {
            ForEach(0..<9, id: \.self) { i in
                let shape = [0.35, 0.55, 0.75, 0.9, 1.0, 0.9, 0.75, 0.55, 0.35][i]
                Capsule()
                    .fill(Color.accentColor.opacity(level > 0.02 ? 1 : 0.35))
                    .frame(width: 6, height: max(6, 44 * shape * min(1, 0.15 + level * 1.6)))
            }
        }
        .animation(.easeOut(duration: 0.12), value: level)
    }
}

struct VisualEffect: NSViewRepresentable {
    var material: NSVisualEffectView.Material

    func makeNSView(context: Context) -> NSVisualEffectView {
        let view = NSVisualEffectView()
        view.material = material
        view.blendingMode = .behindWindow
        view.state = .followsWindowActiveState
        return view
    }

    func updateNSView(_ view: NSVisualEffectView, context: Context) { view.material = material }
}

// MARK: - window

@MainActor
final class OnboardingWindow {
    private var window: NSWindow?
    private let state: AppState
    private let actions: OnboardingActions
    let model = OnboardingModel()

    init(state: AppState, actions: OnboardingActions) {
        self.state = state
        self.actions = actions
    }

    var isOpen: Bool { window?.isVisible == true }

    func show(from start: OnboardingStep? = nil) {
        if let start { model.go(start) }
        if window == nil {
            let view = OnboardingView(state: state, model: model, meter: state.meter, actions: actions)
            let host = NSHostingController(rootView: view)
            let window = NSWindow(contentViewController: host)
            window.styleMask = [.titled, .closable, .fullSizeContentView]
            window.titlebarAppearsTransparent = true
            window.titleVisibility = .hidden
            window.isMovableByWindowBackground = true
            window.isReleasedWhenClosed = false
            window.title = "Welcome to Pip"
            window.setContentSize(NSSize(width: 780, height: 560))
            window.center()
            self.window = window
            // closed with the red button: speech goes back to tasks, and setup offers itself again next launch
            NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: window, queue: .main) {
                [weak self] _ in
                Task { @MainActor in
                    self?.model.stopWatching()
                    self?.state.onboarding = false
                }
            }
        }
        state.onboarding = true
        model.watch()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    func close() {
        model.stopWatching()
        state.onboarding = false
        window?.close()
    }
}
