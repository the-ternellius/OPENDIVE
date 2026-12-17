import AppKit
import AVFoundation
import Speech
import SwiftUI

/// First run: a short, native setup assistant. Pick a brain and prove its key works, allow the macOS permissions
/// Pip needs (macOS asks; Pip never clicks those dialogs), hear the microphone once, learn the shortcut.
/// Progress survives a relaunch (Screen Recording often asks to reopen the app).
enum OnboardingStep: Int, CaseIterable {
    case wake, ears, brain, eyes, hands, look, shortcut, first

    /// The mono code in the card's corner.
    var code: String {
        switch self {
        case .wake: return "WAKE"
        case .ears: return "EARS"
        case .brain: return "BRAIN"
        case .eyes: return "EYES"
        case .hands: return "HANDS"
        case .look: return "LOOK"
        case .shortcut: return "SHORTCUT"
        case .first: return "FIRST TASK"
        }
    }

    static let counted = allCases.count - 1  // the wake scene is not a step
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
    var finish: (_ task: String?) -> Void  // closes the stage; a chosen first task runs once Pip is home
    var later: () -> Void  // closes the stage without marking setup done: it offers itself again next launch
    var finishing: () -> Void = {}  // the finale began: the window flies home as Pip's pill
}

@MainActor
final class OnboardingModel: ObservableObject {
    static let stepKey = "onboardingStep"
    static let doneKey = "onboarded"

    @Published var step: OnboardingStep
    @Published var previous: OnboardingStep?
    @Published var changedAt = Date()
    @Published var moves = 0  // scene changes so far: the sea has travelled this many times
    @Published var finishingAt: Date?
    @Published var firstTask: String?
    @Published var checkSentAt: Date?
    @Published var latency: Int?
    @Published var listeningSince: Date?
    @Published var shortcutTried = false
    @Published var themeFrom = PipTheme.classic
    @Published var themeChangedAt: Date?
    @Published var granted: [PermissionKind: Bool] = [:]
    @Published var asked: Set<PermissionKind> = []
    @Published var selected = "claude"
    @Published var key = ""
    @Published var demo = UserDefaults.standard.bool(forKey: "demoMode")
    @Published var brainReady = false
    private var timer: Timer?

    init(step: OnboardingStep? = nil) {
        self.step = step ?? OnboardingStep(rawValue: UserDefaults.standard.integer(forKey: Self.stepKey)) ?? .wake
        refresh()
    }

    static var needed: Bool { !UserDefaults.standard.bool(forKey: doneKey) }

    func go(_ next: OnboardingStep) {
        guard next != step else { return }
        previous = step
        step = next
        moves += 1
        changedAt = Date()
        UserDefaults.standard.set(next.rawValue, forKey: Self.stepKey)
    }

    func next() { if let n = OnboardingStep(rawValue: step.rawValue + 1) { go(n) } }
    func back() { if let p = OnboardingStep(rawValue: step.rawValue - 1) { go(p) } }

    /// Permissions change in System Settings, outside the app: look again twice a second while setup is open.
    func watch() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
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

