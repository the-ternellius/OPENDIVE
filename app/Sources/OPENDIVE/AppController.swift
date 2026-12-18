import ImageIO
import UniformTypeIdentifiers
import AppKit
import ApplicationServices
import Combine
import SwiftUI

final class TopPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

/// Glue: panel at the top center, overlay, harness link, voice, shortcuts and the menu bar item.
@MainActor
final class AppController: NSObject, NSApplicationDelegate {
    let state = AppState.shared
    let link = HarnessLink()
    let library = PeepLibrary()
    private var oneShot: AssistMode?
    private var scanJob: Task<Void, Never>?
    let ninja = ScreenNinja()
    let camera = PeepCamera()
    let voice = VoiceInput()
    let speaker = Speaker()
    let hotKeys = HotKeys()
    var panel: TopPanel!
    var host: NSHostingView<AnyView>!
    var overlay: OverlayController!
    var statusItem: NSStatusItem!
    var doubleEscape: DoubleEscape?
    var stateObserver: Any?
    var cursorHideWork: DispatchWorkItem?
    var captionsHideWork: DispatchWorkItem?
    var awaitingVoiceTitle = false
    var settingsWindow: SettingsWindow!
    var onboardingWindow: OnboardingWindow!
    var doneWork: DispatchWorkItem?

    private let defaults = UserDefaults.standard
    private var modelSpeed: String { defaults.string(forKey: "modelSpeed") ?? "default" }
    private var actionSpeed: String { defaults.string(forKey: "actionSpeed") ?? "balanced" }
    private var voiceLocale: String? { defaults.string(forKey: "voiceLocale") }
    private var setupMicReportAt = Date.distantPast
    private var sentName = ""  // the name the harness last heard
    private var nameObserver: Any?
    private var nameSend: DispatchWorkItem?
    private var speakReplies: Bool { defaults.object(forKey: "speakReplies") as? Bool ?? false }
    private var toggleCombo: HotKeys.Combo {
        HotKeys.Combo.toggleChoices.first { $0.title == defaults.string(forKey: "toggleShortcut") } ?? .controlSpace
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        NSApp.applicationIconImage = Snapshots.appIcon()
        if defaults.bool(forKey: "demoMode") { state.mode = .act }
        library.onUse = { [weak self] text, data in
            self?.attach(text, data)
        }
        buildPanel()
        // a new name (setup or Settings) goes to the harness once the typing settles
        nameObserver = NotificationCenter.default.addObserver(forName: UserDefaults.didChangeNotification, object: nil,
                                                              queue: .main) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, AssistantName.current != self.sentName else { return }
                self.nameSend?.cancel()
                let work = DispatchWorkItem { [weak self] in
                    guard let self else { return }
                    self.sentName = AssistantName.current
                    self.link.send(["type": "settings", "name": self.sentName])
                }
                self.nameSend = work
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.6, execute: work)
            }
        }
        overlay = OverlayController(state: state) { [weak self] id in
            self?.state.annotations.removeAll { $0.id == id }
            self?.state.notes.removeAll { $0.id == id }
        }
        settingsWindow = SettingsWindow(state: state, actions: settingsActions())
        onboardingWindow = OnboardingWindow(state: state, actions: onboardingActions())
        buildStatusItem()
        wireLink()
        wireVoice()
        registerShortcuts()
        doubleEscape = DoubleEscape { [weak self] in self?.stop() }
        state.inputMode = InputMode(rawValue: defaults.string(forKey: "inputMode") ?? "voice") ?? .voice
        state.muted = defaults.bool(forKey: "setupTypingOnly")
        link.start()
        if OnboardingModel.needed && AXIsProcessTrusted() && CGPreflightScreenCaptureAccess() {
            defaults.set(true, forKey: OnboardingModel.doneKey)  // set up before the assistant existed: don't nag
        }
        if CommandLine.arguments.contains("--onboarding") {
            showSetup(from: .wake)  // `open OPENDIVE.app --args --onboarding`: setup again, on demand
        } else if OnboardingModel.needed {
            showSetup()  // it asks for each permission with a reason instead of all prompts at once
        } else {
            show()
        }
    }

    /// Ask macOS for the two permissions the harness (a child of this app) needs. Prompts appear only when missing.
    private func requestPermissions() {
        if !CGPreflightScreenCaptureAccess() { CGRequestScreenCaptureAccess() }
        let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(options)
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        toggle()
        return false
    }

    func applicationWillTerminate(_ notification: Notification) {
        voice.stop()
        ninja.cancel()
        camera.close()
        link.shutdown()
    }

    // MARK: - panel

    private func buildPanel() {
        panel = TopPanel(contentRect: CGRect(x: 0, y: 0, width: 360, height: 120),
                         styleMask: [.nonactivatingPanel, .borderless], backing: .buffered, defer: false)
        panel.isFloatingPanel = true
        panel.level = .popUpMenu
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = false
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        let actions = TopActions(
            submit: { [weak self] text in self?.submit(text) },
            stop: { [weak self] in self?.stop() },
            hide: { [weak self] in self?.hide() },
            toggleMute: { [weak self] in self?.toggleMute() },
            answer: { [weak self] id, approve in self?.answer(id: id, approve: approve) },
            instant: { [weak self] command in self?.instant(command) })
        host = NSHostingView(rootView: AnyView(TopView(state: state, actions: actions)))
        panel.contentView = host
        stateObserver = state.objectWillChange.sink { [weak self] _ in
            DispatchQueue.main.async { self?.layoutPanel() }
        }
        layoutPanel()
    }

    private func layoutPanel() {
        guard let screen = NSScreen.screens.first else { return }
        let size = host.fittingSize
        let top = screen.visibleFrame.maxY + 2
        let frame = CGRect(x: screen.frame.midX - size.width / 2, y: top - size.height, width: size.width, height: size.height)
        if panel.frame != frame { panel.setFrame(frame, display: true) }
    }

    private func show() {
        state.visible = true
        if !state.onboarding { panel.orderFrontRegardless() }  // during setup the pill waits for the finale
        overlay.window.orderFrontRegardless()
        registerModeShortcut()
        startOrStopVoice()
        if state.inputMode == .typing { panel.makeKey() }
        if canSpeculate { link.send(["type": "prewarm"]) }
        // the user just brought Pip up: what they say next is for Pip, even "hi, can you hear us?"
        link.send(["type": "attention", "reason": "just opened \(AssistantName.current)", "seconds": 30])
    }

    /// Setup takes the stage: Pip's pill steps out of sight (it still listens, for setup's voice check) and comes
    /// back at the end, when the setup window flies up into it.
    private func showSetup(from start: OnboardingStep? = nil) {
        if state.busy || state.confirm != nil || awaitingVoiceTitle { stop() }
        clearThread()
        panel.orderOut(nil)
        if state.live { requestLive(false) }
        voice.stop()
        state.transcript = ""
        onboardingWindow.show(from: start)
    }

    private func hide() {
        if state.busy || state.confirm != nil || awaitingVoiceTitle { stop() }
        if state.live { requestLive(false) }
        if state.photoData != nil || !state.reference.isEmpty { clearThread() }
        ninja.cancel()
        camera.close()
        library.hide()
        if !state.busy { link.send(["type": "cancel_partials"]) }
        state.visible = false
        panel.orderOut(nil)
        hotKeys.unregister(id: 2)
        voice.stop()
    }

    private func toggle() {
        if state.busy { stop(); return }
        state.visible ? hide() : show()
    }

    private func releaseKeyboard() {
        // give typing back to the app the user (and the agent) works in
        if panel.isKeyWindow { panel.resignKey() }
    }

    // MARK: - actions

    private func submit(_ text: String) {
        route(text, voiceInput: false)
    }

    private func submitVoice(_ text: String) {
        route(text, voiceInput: true)
    }

    private func stop() {
        scanJob?.cancel()
        scanJob = nil
        awaitingVoiceTitle = false
        state.readRequest = nil
        restoreMode()
        state.editingCorrection = false
        state.questionID = nil
        ninja.cancel()
        camera.close()
        link.send(["type": "stop"])
        speaker.stop()
        if state.busy { state.phase = .stopped }
        state.confirm = nil
        state.cursor.mode = .hidden
    }

    private func answer(id: String, approve: Bool) {
        link.send(["type": "confirm", "id": id, "approve": approve])
        state.confirm = nil
        releaseKeyboard()
    }

    /// Live mode switched (by the harness's live_state, or locally): the microphone restarts with echo
    /// cancellation and the player on, or back to the local recognizer.
    private func setLive(on: Bool) {
        if on {
            clearThread()
            state.expanded = false
        }
        state.live = on
        voice.stop()
        voice.live = on
        startOrStopVoice()
        if !on { state.transcript = "" }
    }

    private func requestLive(_ on: Bool) {
        if on && state.busy { notify("Finish or stop the active task first."); return }
        if on && !state.liveHasKey {
            settingsWindow.show()  // a Gemini key is needed first
            return
        }
        link.send(["type": "live", "on": on])
    }

    private func toggleMute() {
        state.muted.toggle()
        if !state.muted { defaults.removeObject(forKey: "setupTypingOnly") }
        startOrStopVoice()
    }

    private func setMode(_ mode: InputMode) {
        state.inputMode = mode
        defaults.set(mode.rawValue, forKey: "inputMode")
        startOrStopVoice()
        if mode == .typing { panel.makeKey() } else { releaseKeyboard() }
    }

    private func startOrStopVoice() {
        // Setup starts the voice test only after microphone access is granted.
        let testingVoice = state.onboarding && onboardingWindow.model.granted[.microphone] == true
        if testingVoice || (!state.onboarding && state.visible && !state.muted) {
            voice.start(localeIdentifier: voiceLocale)
        } else {
            voice.stop()
        }
    }

    // MARK: - wiring

    private func registerShortcuts() {
        hotKeys.register(id: 1, combo: toggleCombo) { [weak self] in self?.toggle() }
    }

    private func registerModeShortcut() {
        hotKeys.register(id: 2, combo: .commandD) { [weak self] in
            guard let self else { return }
            self.setMode(self.state.inputMode == .voice ? .typing : .voice)
        }
    }

    private func wireVoice() {
        voice.onLiveAudio = { [weak self] data in
            guard self?.state.onboarding == false else { return }
            self?.link.send(["type": "live_audio", "data": data.base64EncodedString()])
        }
        voice.onLevel = { [weak self] level in
            guard let self else { return }
            self.state.meter.feed(level)
            // during setup, every 10 s: how loud the microphone is, so "it does not hear me" can be told apart from
            // a quiet input (a number, never the audio or the words)
            if self.state.onboarding && Date().timeIntervalSince(self.setupMicReportAt) > 10 {
                self.setupMicReportAt = Date()
                let peak = Int(self.voice.takePeak().rounded())
                let gain = String(format: "%.1f", self.voice.recognizerGain)
                self.link.send(["type": "client_log", "text": "voice: setup microphone, loudest sound in 10 s: \(peak) dBFS, gain ×\(gain)"])
            }
        }
        voice.onPartial = { [weak self] text in
            guard let self, !self.state.live else { return }
            if self.state.onboarding {  // setup's voice check: show what was heard, plan nothing
                if self.state.transcript.isEmpty {
                    self.link.send(["type": "client_log", "text": "voice: setup hears a phrase"])
                }
                self.state.transcript = text
                return
            }
            if self.state.transcript.isEmpty && self.canSpeculate { self.link.send(["type": "prewarm"]) }  // warm up while the user speaks
            self.state.transcript = text
            // plan ahead on every partial (the harness keeps it to a few plans a second); safe first steps start
            // from two words: "open Spotlight" is enough to start opening it while the rest is still being said
            if self.maySpeculate(text) && text.split(separator: " ").count >= 2 { self.link.send(["type": "speculate", "text": text]) }
            if !self.state.busy { self.state.phase = .listening }
        }
        voice.onFinal = { [weak self] text in
            guard let self, !self.state.live else { return }
            if self.state.onboarding {
                self.state.onboardingHeard = text.trimmingCharacters(in: .whitespacesAndNewlines)
                self.state.transcript = ""
                let words = text.split(separator: " ").count  // how much, never what: logs hold no user text
                self.link.send(["type": "client_log", "text": "voice: setup heard a phrase of \(words) words"])
                return
            }
            self.submitVoice(text)
        }
        voice.onPause = { [weak self] text in
            guard self?.state.live != true, self?.state.onboarding != true else { return }  // setup plans nothing
            if self?.maySpeculate(text) == true { self?.link.send(["type": "speculate", "text": text, "pause": true]) }  // a pause: plan ahead even in chatter
        }
        voice.onError = { [weak self] message in
            self?.state.say(message)
            self?.scheduleCaptionsHide()
            self?.link.send(["type": "client_log", "text": "voice error shown: " + message])
        }
        voice.onLog = { [weak self] message in
            NSLog("OPENDIVE voice: %@", message)
            self?.link.send(["type": "client_log", "text": "voice: " + message])
        }
        speaker.onSpeaking = { [weak self] seconds in self?.voice.suppress(for: seconds) }
    }

    private func wireLink() {
        link.onConnection = { [weak self] up in
            guard let self else { return }
            self.state.connected = up
            if !up {
                self.restoreMode()
                self.scanJob?.cancel()
                self.scanJob = nil
                self.awaitingVoiceTitle = false
                self.state.confirm = nil
                self.state.readRequest = nil
                self.state.questionID = nil
                self.state.editingCorrection = false
                if self.state.busy { self.state.phase = .error; self.state.detail = "Reconnecting…" }
            }
            if up {
                if self.state.visible && !self.state.onboarding {  // Pip just started and is on screen: listen for real
                    self.link.send(["type": "attention", "reason": "just started \(AssistantName.current)", "seconds": 30])
                }
                // a (re)started harness remembers no drawings: show none, so nothing is left over from a past run
                self.state.annotations.removeAll()
                self.state.notes.removeAll()
                // nor a task: one that was running when the harness went away will never say it is done, and its
                // captions would stay on screen with Pip shown as working
                if self.state.busy { self.state.phase = .idle }
                self.state.confirm = nil
                self.scheduleCaptionsHide()
                self.link.send(["type": "settings", "model_speed": self.modelSpeed, "action_speed": self.actionSpeed,
                                "name": AssistantName.current])
                self.sentName = AssistantName.current
            }
            self.rebuildMenu()
        }
        link.onEvent = { [weak self] event in self?.handle(event) }
    }

    private func handle(_ event: [String: Any]) {
        let type = event["type"] as? String ?? ""
        switch type {
        case "assist_review":
            if let id = event["id"] as? String, id == state.readRequest { state.title = "Checking the answer…" }
        case "assist_result", "assist_error":
            receiveReply(event, failed: type == "assist_error")
        case "question":
            guard let id = event["id"] as? String, let text = event["text"] as? String else { return }
            if state.questionID != id { chime() }
            state.questionText = text
            state.questionID = id
            state.editingCorrection = false
            state.phase = .paused
            if !state.visible { show() }
        case "follow_up":
            chime()
            if let text = event["text"] as? String, state.cards.last?.text != text { state.say(text); scheduleCaptionsHide() }
        case "question_closed":
            if let id = event["id"] as? String, state.questionID == id { state.questionID = nil; releaseKeyboard() }
        case "hello", "status":
            state.planner = event["planner"] as? String ?? state.planner
            state.vlaStatus = event["vla"] as? String ?? state.vlaStatus
            if let brain = event["brain"] as? String { state.brain = brain }
            if let url = event["dexter_url"] as? String { state.dexterURL = url }
            if let hasKey = event["live_key"] as? Bool { state.liveHasKey = hasKey }
            if let pid = event["pid"] as? Int { doubleEscape?.harnessPid = Int64(pid) }
            if let on = event["live"] as? Bool, on != state.live { setLive(on: on) }
            if let permissions = event["permissions"] as? [String: Any] {
                state.screenRecordingOK = permissions["screen_recording"] as? Bool
                state.accessibilityOK = permissions["accessibility"] as? Bool
            }
            rebuildMenu()
        case "brains":
            if let current = event["current"] as? String { state.brain = current }
            if let instant = event["instant"] as? Bool { state.instant = instant }
            if let escalate = event["escalate"] as? [String: Any] {
                if let current = escalate["current"] as? String { state.escalateModel = current }
                state.escalateOptions = (escalate["options"] as? [[String: Any]] ?? []).compactMap { m in
                    guard let id = m["id"] as? String else { return nil }
                    return ModelOption(id: id, label: m["label"] as? String ?? id, note: m["note"] as? String ?? "")
                }
            }
            if let items = event["items"] as? [[String: Any]] {
                state.brains = items.compactMap { item in
                    guard let id = item["id"] as? String, let label = item["label"] as? String else { return nil }
                    let models = (item["models"] as? [[String: Any]] ?? []).compactMap { m -> ModelOption? in
                        guard let mid = m["id"] as? String else { return nil }
                        return ModelOption(id: mid, label: m["label"] as? String ?? mid, note: m["note"] as? String ?? "")
                    }
                    return BrainInfo(id: id, label: label, model: item["model"] as? String ?? "",
                                     hasKey: item["has_key"] as? Bool ?? false, needsKey: item["needs_key"] as? Bool ?? false,
                                     keyURL: item["key_url"] as? String, note: item["note"] as? String ?? "", models: models)
                }
            }
            rebuildMenu()
        case "brain_check":
            if let id = event["brain"] as? String {
                state.brainChecks[id] = BrainCheck(ok: event["ok"] as? Bool, detail: event["detail"] as? String ?? "")
            }
        case "task":
            if (event["source"] as? String) != "voice" {
                if !state.busy { state.resetForTask() }
                state.phase = .thinking
            }
        case "state":
            if ["stopped", "done", "error", "ignored"].contains(event["state"] as? String ?? "") { state.editingCorrection = false; restoreMode() }
            let detail = event["detail"] as? String ?? ""
            switch event["state"] as? String {
            case "thinking": if !awaitingVoiceTitle { state.phase = .thinking }
            case "acting": state.phase = .acting
            case "ignored":
                // the planner judged the phrase not meant for Pip. "Thinking" was this phrase's own state (nothing
                // else runs while a phrase is judged), so it must end here: checking busy left Pip on "Thinking"
                // forever, since thinking counts as busy. Say so briefly: a real request skipped by mistake shows.
                awaitingVoiceTitle = false
                if state.phase == .thinking || !state.busy {
                    state.phase = .done
                    state.detail = "Not for me? Say “\(AssistantName.current), …”"
                    scheduleIdle(after: 2.5)
                }
            case "paused": state.phase = .paused
            case "confirming": state.phase = .confirming
            case "done":
                state.phase = .done
                state.detail = detail == "Done" ? "" : detail
                scheduleIdle()
            case "stopped": state.phase = .stopped; scheduleIdle()
            case "error":
                state.phase = .error
                state.detail = detail
                state.say(detail)
                scheduleCaptionsHide()  // an error card goes away like any other card
                scheduleIdle(after: 6)
            default: break
            }
        case "title":
            if awaitingVoiceTitle {
                awaitingVoiceTitle = false
                state.resetForTask()
            }
            state.title = event["text"] as? String ?? ""
            if !state.busy { state.phase = .thinking }
        case "heard":
            // the words were for Pip (named, the answer to its question, or for the planner to read): show it heard
            if let verdict = event["verdict"] as? String, verdict == "for_me" || verdict == "ask_planner" {
                state.noticedAt = Date()
            }
        case "say_partial", "say":
            state.talkingAt = Date()
            let text = event["text"] as? String ?? ""
            let id = event["id"] as? String ?? UUID().uuidString
            var anchor: CGPoint?
            if let x = event["x"] as? Double, let y = event["y"] as? Double { anchor = CGPoint(x: x, y: y) }
            if awaitingVoiceTitle {  // an answer with no title: the task was accepted
                awaitingVoiceTitle = false
                state.resetForTask()
            }
            state.caption(id: id, text: text, anchor: anchor, streaming: type == "say_partial")
            scheduleCaptionsHide()
            if type == "say" && speakReplies && state.inputMode == .voice && !state.muted && !state.live {
                speaker.say(text, language: voiceLocale)
            }
        case "live_state":
            let on = event["on"] as? Bool ?? false
            state.liveDetail = event["detail"] as? String ?? ""
            if let hasKey = event["has_key"] as? Bool { state.liveHasKey = hasKey }
            if on != state.live { setLive(on: on) }
            rebuildMenu()
        case "live_audio":
            if let text = event["data"] as? String, let data = Data(base64Encoded: text) { voice.playLive(data) }
        case "live_interrupted":
            voice.interruptLive()
        case "live_heard":
            if state.live {
                state.transcript = event["text"] as? String ?? ""
                if !state.busy { state.phase = .listening }
            }
        case "remembered":
            state.toast = "Remembered: " + (event["text"] as? String ?? "")
            DispatchQueue.main.asyncAfter(deadline: .now() + 4) { [weak self] in self?.state.toast = nil }
        case "cursor":
            handleCursor(event)
        case "annotate":  // a new drawing, or a new version of one with the same id (edit, recolor)
            if let id = event["id"] as? String, let r = event["rect"] as? [Double], r.count == 4 {
                var to: CGPoint?
                if let p = event["to"] as? [Double], p.count == 2 { to = CGPoint(x: p[0], y: p[1]) }
                let annotation = Annotation(id: id, shape: event["shape"] as? String ?? "circle",
                                            rect: CGRect(x: r[0], y: r[1], width: r[2], height: r[3]),
                                            text: event["text"] as? String, color: event["color"] as? String ?? "coral",
                                            to: to)
                if let index = state.annotations.firstIndex(where: { $0.id == id }) {
                    state.annotations[index] = annotation
                } else {
                    state.annotations.append(annotation)
                }
            }
        case "erase_annotation":
            if let id = event["id"] as? String {
                state.annotations.removeAll { $0.id == id }
                state.notes.removeAll { $0.id == id }
            }
        case "note":
            if let id = event["id"] as? String {
                let note = Note(id: id, title: event["title"] as? String ?? "",
                                items: event["items"] as? [String] ?? [],
                                done: Set(event["done"] as? [Int] ?? []), corner: event["corner"] as? String ?? "top-right")
                if let index = state.notes.firstIndex(where: { $0.id == id }) {
                    state.notes[index] = note
                } else {
                    state.notes.append(note)
                }
            }
        case "clear_annotations":
            if event["keep_notes"] as? Bool != true { state.notes.removeAll() }
            state.annotations.removeAll()
        case "confirm_request":
            guard state.visible && !state.onboarding else {
                answer(id: event["id"] as? String ?? "", approve: false)
                return
            }
            state.confirm = ConfirmRequest(id: event["id"] as? String ?? "", label: event["label"] as? String ?? "",
                                           reason: event["reason"] as? String ?? "")
            state.editingCorrection = false
            chime()
            panel.makeKey()  // Return = Continue, Esc = Stop
        case "confirm_closed":
            if state.confirm?.id == event["id"] as? String {
                state.confirm = nil
                releaseKeyboard()
            }
        case "metrics":
            state.lastMetrics = Self.formatMetrics(event)
            DispatchQueue.main.asyncAfter(deadline: .now() + 8) { [weak self] in
                if self?.state.busy == false { self?.state.lastMetrics = nil }
            }
        default:
            break
        }
    }

    private func handleCursor(_ event: [String: Any]) {
        cursorHideWork?.cancel()
        switch event["action"] as? String {
        case "follow":
            state.cursor.mode = .follow
        case "idle":
            scheduleCursorHide()
        default:
            if let x = event["x"] as? Double, let y = event["y"] as? Double {
                state.cursor.mode = .fly
                state.cursor.point = CGPoint(x: x, y: y)
                state.cursor.clicks += 1
                scheduleCursorHide()
            }
        }
    }

    private func scheduleCaptionsHide() {
        captionsHideWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self, !self.state.busy else { return }
            withAnimation(.easeOut(duration: 0.4)) { self.state.cards.removeAll() }
        }
        captionsHideWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 14, execute: work)
    }

    private func scheduleCursorHide() {
        let work = DispatchWorkItem { [weak self] in self?.state.cursor.mode = .hidden }
        cursorHideWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4, execute: work)
    }

    private func scheduleIdle(after seconds: Double = 3) {
        doneWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self, !self.state.busy else { return }
            self.state.phase = .idle
            self.state.title = ""
        }
        doneWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: work)
    }

    static func formatMetrics(_ event: [String: Any]) -> String? {
        func s(_ key: String) -> String? {
            guard let ms = event[key] as? Double ?? (event[key] as? Int).map(Double.init) else { return nil }
            return String(format: "%.1fs", ms / 1000)
        }
        var parts: [String] = []
        if let first = s("first_action_ms") { parts.append("first action \(first)") }
        if let total = s("total_ms") { parts.append("total \(total)") }
        if let actions = event["actions"] as? Int, actions > 0 { parts.append("\(actions) steps") }
        return parts.isEmpty ? nil : "⚡ " + parts.joined(separator: " · ")
    }

    // MARK: - menu bar item

    private func buildStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        statusItem.button?.image = Snapshots.menuBarIcon()
        rebuildMenu()
    }

    private func syncSettingsState() {
        state.modelSpeed = modelSpeed
        state.actionSpeed = actionSpeed
        state.voiceLocale = voiceLocale
        state.speakReplies = speakReplies
        state.shortcut = toggleCombo.title
    }

    private func onboardingActions() -> OnboardingActions {
        let settings = settingsActions()
        return OnboardingActions(
            checkBrain: settings.checkBrain,
            useBrain: settings.useBrain,
            setDemo: { [weak self] on in
                guard let self, self.defaults.bool(forKey: "demoMode") != on else { return }
                self.defaults.set(on, forKey: "demoMode")
                self.link.restartHarness()  // the harness starts again with or without --demo
            },
            listen: { [weak self] in
                guard let self else { return }
                self.state.onboardingHeard = ""
                // a microphone that already runs keeps running: a restart leaves a gap in which the first words are
                // lost (the watchdogs and the wake-up restart look after a deaf one); one allowed just now starts here
                if !self.voice.running { self.startOrStopVoice() }
            },
            finish: { [weak self] task in
                guard let self else { return }
                self.defaults.set(true, forKey: OnboardingModel.doneKey)
                self.defaults.removeObject(forKey: OnboardingModel.stepKey)
                let typingOnly = self.onboardingWindow.model.granted[.microphone] != true
                if typingOnly || self.defaults.bool(forKey: "setupTypingOnly") {
                    self.state.muted = typingOnly
                    self.defaults.set(typingOnly, forKey: "setupTypingOnly")
                }
                if typingOnly {
                    self.state.inputMode = .typing
                    self.defaults.set(InputMode.typing.rawValue, forKey: "inputMode")
                }
                self.state.transcript = ""
                self.onboardingWindow.close()
                self.show()
                // setup is over: the first words after it are for Pip, without having to say its name
                self.link.send(["type": "attention", "reason": "just finished setting up \(AssistantName.current)", "seconds": 120])
                if let task {  // the first task runs once the stage is gone, so Pip sees the real desktop
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                        if !self.defaults.bool(forKey: "demoMode") {
                            self.oneShot = .ask
                            self.state.mode = .act
                        }
                        self.submit(task)
                    }
                }
            },
            later: { [weak self] in
                guard let self else { return }
                if self.onboardingWindow.model.granted[.microphone] != true { self.state.muted = true }
                self.onboardingWindow.close()
                self.show()
            },
            finishing: { [weak self] in
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.45) { self?.onboardingWindow.flyHome() }
            }
        )
    }

    private func settingsActions() -> SettingsActions {
        SettingsActions(
            useBrain: { [weak self] id, model, key in
                var message: [String: Any] = ["type": "configure", "brain": id, "model": model]
                if let key { message["api_key"] = key }
                self?.state.brainChecks[id] = BrainCheck(ok: nil, detail: "switching…")
                self?.link.send(message)
            },
            checkBrain: { [weak self] id, model, key in
                var message: [String: Any] = ["type": "check_brain", "brain": id, "model": model]
                if let key { message["api_key"] = key }
                self?.state.brainChecks[id] = BrainCheck(ok: nil, detail: "checking…")
                self?.link.send(message)
            },
            setSpeeds: { [weak self] model, action in
                self?.defaults.set(model, forKey: "modelSpeed")
                self?.defaults.set(action, forKey: "actionSpeed")
                self?.link.send(["type": "settings", "model_speed": model, "action_speed": action])
                self?.rebuildMenu()
            },
            setEscalate: { [weak self] model in
                self?.link.send(["type": "settings", "escalate_model": model])
            },
            setInstant: { [weak self] on in
                self?.link.send(["type": "settings", "instant": on])
            },
            setDexter: { [weak self] url in
                self?.link.send(["type": "configure", "dexter_url": url.trimmingCharacters(in: .whitespaces)])
            },
            setVoice: { [weak self] locale, speak in
                guard let self else { return }
                self.defaults.set(locale, forKey: "voiceLocale")
                self.defaults.set(speak, forKey: "speakReplies")
                self.voice.stop()
                self.startOrStopVoice()
                self.rebuildMenu()
            },
            setShortcut: { [weak self] title in
                self?.defaults.set(title, forKey: "toggleShortcut")
                self?.registerShortcuts()
                self?.rebuildMenu()
            },
            setLiveKey: { [weak self] key in
                self?.link.send(["type": "live_key", "key": key.trimmingCharacters(in: .whitespacesAndNewlines)])
            },
            setLive: { [weak self] on in self?.requestLive(on) })
    }

    private func rebuildMenu() {
        syncSettingsState()
        let menu = NSMenu()
        func item(_ title: String, checked: Bool = false, action: @escaping () -> Void) -> NSMenuItem {
            let menuItem = ClosureMenuItem(title: title, action: action)
            menuItem.state = checked ? .on : .off
            return menuItem
        }
        menu.addItem(item("Show / hide OpenPeeP  (\(toggleCombo.title))") { [weak self] in self?.toggle() })
        menu.addItem(item("Typing mode  (⌘D)", checked: state.inputMode == .typing) { [weak self] in
            guard let self else { return }
            self.setMode(self.state.inputMode == .voice ? .typing : .voice)
        })
        menu.addItem(.separator())
        for mode in AssistMode.allCases {
            let option = item(mode.title + "  ·  " + mode.hint, checked: state.mode == mode && !state.live) { [weak self] in
                self?.instant(.mode(mode))
            }
            option.isEnabled = !state.busy && !state.live
            menu.addItem(option)
        }
        let roleMenu = NSMenuItem(title: "Role · " + state.role.title, action: nil, keyEquivalent: "")
        roleMenu.submenu = NSMenu()
        for role in PeepRole.allCases {
            roleMenu.submenu?.addItem(item(role.title, checked: state.role == role) { [weak self] in self?.instant(.role(role)) })
        }
        menu.addItem(roleMenu)
        menu.addItem(item("Think on next request", checked: state.think) { [weak self] in self?.instant(.think) })
        menu.addItem(.separator())
        menu.addItem(item("Saved notes & images…") { [weak self] in self?.instant(.library) })
        menu.addItem(item("New note…") { [weak self] in self?.instant(.note("")) })
        menu.addItem(item("Search the web…") { [weak self] in self?.instant(.search("", false)) })
        menu.addItem(item("Find images…") { [weak self] in self?.instant(.search("", true)) })
        menu.addItem(item("Take a photo…") { [weak self] in self?.instant(.camera) })
        menu.addItem(item("Attach image…") { [weak self] in self?.instant(.file) })
        if PipTheme.current == .ninja {
            menu.addItem(item("Screen Ninja · Slice region…") { [weak self] in self?.instant(.slice(nil)) })
        }
        menu.addItem(item("Clear conversation") { [weak self] in self?.instant(.clear) })
        menu.addItem(.separator())
        let model = NSMenuItem(title: "Model speed", action: nil, keyEquivalent: "")
        model.submenu = NSMenu()
        for (value, title) in [("default", "Default"), ("fastest", "Fastest")] {
            model.submenu?.addItem(item(title, checked: modelSpeed == value) { [weak self] in
                self?.defaults.set(value, forKey: "modelSpeed")
                self?.link.send(["type": "settings", "model_speed": value])
                self?.rebuildMenu()
            })
        }
        menu.addItem(model)
        let action = NSMenuItem(title: "Action speed", action: nil, keyEquivalent: "")
        action.submenu = NSMenu()
        for (value, title) in [("deliberate", "Deliberate"), ("balanced", "Balanced"), ("fast", "Fast")] {
            action.submenu?.addItem(item(title, checked: actionSpeed == value) { [weak self] in
                self?.defaults.set(value, forKey: "actionSpeed")
                self?.link.send(["type": "settings", "action_speed": value])
                self?.rebuildMenu()
            })
        }
        menu.addItem(action)
        let shortcut = NSMenuItem(title: "Shortcut", action: nil, keyEquivalent: "")
        shortcut.submenu = NSMenu()
        for combo in HotKeys.Combo.toggleChoices {
            shortcut.submenu?.addItem(item(combo.title, checked: combo == toggleCombo) { [weak self] in
                self?.defaults.set(combo.title, forKey: "toggleShortcut")
                self?.registerShortcuts()
                self?.rebuildMenu()
            })
        }
        menu.addItem(shortcut)
        let language = NSMenuItem(title: "Voice language", action: nil, keyEquivalent: "")
        language.submenu = NSMenu()
        let locales: [(String?, String)] = [(nil, "System")] + VoiceLanguage.available.map { ($0.code, $0.label) }
        for (value, title) in locales {
            language.submenu?.addItem(item(title, checked: voiceLocale == value) { [weak self] in
                self?.defaults.set(value, forKey: "voiceLocale")
                self?.voice.stop()
                self?.startOrStopVoice()
                self?.rebuildMenu()
            })
        }
        menu.addItem(language)
        menu.addItem(item("Speak replies", checked: speakReplies) { [weak self] in
            guard let self else { return }
            self.defaults.set(!self.speakReplies, forKey: "speakReplies")
            self.rebuildMenu()
        })
        menu.addItem(item("Live mode (Gemini)", checked: state.live) { [weak self] in
            guard let self else { return }
            self.requestLive(!self.state.live)
        })
        menu.addItem(.separator())
        let brainMenu = NSMenuItem(title: "Brain", action: nil, keyEquivalent: "")
        brainMenu.submenu = NSMenu()
        for brain in state.brains {
            let options = brain.models.isEmpty ? [ModelOption(id: brain.model, label: "", note: "")] : brain.models
            for option in options {
                let title = option.label.isEmpty ? brain.label : "\(brain.id == "claude" ? "Claude" : brain.label) · \(option.label)"
                let checked = state.brain == brain.id && brain.model == option.id
                brainMenu.submenu?.addItem(item(title, checked: checked) { [weak self] in
                    guard let self else { return }
                    if brain.needsKey && !brain.hasKey {
                        self.settingsWindow.show()  // a key is needed first
                        return
                    }
                    self.state.brainChecks[brain.id] = BrainCheck(ok: nil, detail: "switching…")
                    self.link.send(["type": "configure", "brain": brain.id, "model": option.id])
                })
            }
        }
        menu.addItem(brainMenu)
        let settings = ClosureMenuItem(title: "Settings…") { [weak self] in self?.settingsWindow.show() }
        settings.keyEquivalent = ","
        menu.addItem(settings)
        menu.addItem(ClosureMenuItem(title: "Setup Assistant…") { [weak self] in self?.showSetup(from: .wake) })
        if defaults.bool(forKey: "demoMode") {
            menu.addItem(item("Demo mode", checked: true) { [weak self] in
                self?.defaults.set(false, forKey: "demoMode")
                self?.link.restartHarness()
                self?.rebuildMenu()
            })
        }
        let current = state.brains.first { $0.id == state.brain }
        let modelLabel = current?.models.first { $0.id == current?.model }?.label ?? current?.model ?? ""
        let brainLabel = current.map { "\($0.label)\($0.models.isEmpty ? "" : " · " + modelLabel)" } ?? state.planner
        let status = NSMenuItem(title: state.connected ? "Brain: \(brainLabel)" : "Harness: not connected",
                                action: nil, keyEquivalent: "")
        status.isEnabled = false
        menu.addItem(status)
        func mark(_ ok: Bool?) -> String { ok == true ? "✓" : ok == false ? "✗" : "?" }
        let perms = NSMenuItem(title: "Screen Recording \(mark(state.screenRecordingOK)) · Accessibility \(mark(state.accessibilityOK))",
                               action: nil, keyEquivalent: "")
        perms.isEnabled = false
        menu.addItem(perms)
        if state.screenRecordingOK == false || state.accessibilityOK == false {
            menu.addItem(item("Open Privacy settings…") {
                let pane = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
                if let url = URL(string: pane) { NSWorkspace.shared.open(url) }
            })
        }
        let vla = NSMenuItem(title: "Dexter-1: \(String(state.vlaStatus.prefix(70)))", action: nil, keyEquivalent: "")
        vla.isEnabled = false
        menu.addItem(vla)
        menu.addItem(item("Restart harness") { [weak self] in self?.link.restartHarness() })
        menu.addItem(.separator())
        menu.addItem(item("Quit OpenPeeP") { NSApp.terminate(nil) })
        statusItem.menu = menu
    }
}

final class ClosureMenuItem: NSMenuItem {
    private let closure: () -> Void

    init(title: String, action: @escaping () -> Void) {
        closure = action
        super.init(title: title, action: #selector(run), keyEquivalent: "")
        target = self
    }

    @available(*, unavailable)
    required init(coder: NSCoder) { fatalError() }

    @objc private func run() { closure() }
}

// MARK: - Instant Assistant

extension AppController {
    private var canSpeculate: Bool {
        state.mode == .act && !state.busy && !state.live && !state.think && state.role == .general
            && state.reference.isEmpty && defaults.bool(forKey: "earlyVoiceActions")
    }

    private func maySpeculate(_ text: String) -> Bool {
        guard canSpeculate, state.visible, oneShot == nil,
              let words = PeepShortcuts.addressed(text, name: AssistantName.current),
              PeepShortcuts.route(words) == nil, PeepShortcuts.parse(words) == nil else { return false }
        // Only a narrow set of unambiguous desktop prefixes may run before speech ends.
        guard !["open peep", "открой кам"].contains(where: { words.lowercased().hasPrefix($0) }) else { return false }
        return words.range(of: #"(?i)^(?:open|launch|switch to|открой|запусти|переключись на)\s+\S+"#,
                           options: .regularExpression) != nil
    }

    private func notify(_ message: String) {
        state.toast = message
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) { [weak self] in
            if self?.state.toast == message { self?.state.toast = nil }
        }
    }

    private func chime() {
        if defaults.object(forKey: "questionChime") as? Bool ?? true {
            NSSound(named: "Tink")?.play()
        }
    }

    private func clearThread() {
        scanJob?.cancel()
        scanJob = nil
        if state.readRequest != nil { state.phase = .idle; restoreMode() }
        state.readRequest = nil
        state.thread = UUID().uuidString
        state.reference = ""
        state.reply = ""
        state.artifact = nil
        state.photoData = nil
        state.photoPreview = nil
        state.annotations.removeAll { $0.id.hasPrefix("guide-") }
        link.send(["type": "clear_assist"])
    }

    private func attach(_ text: String, _ photo: Data?) {
        guard !state.busy && !state.live else { notify("Finish the current session first."); return }
        clearThread()
        state.mode = .ask
        if let file = PeepArtifact.parse(text) {
            state.reply = text
            state.artifact = file
        }
        state.reference = String(text.prefix(6000))
        state.photoData = photo
        state.photoPreview = photo.flatMap { NSImage(data: $0) }
        state.expanded = true
        show()
        setMode(.typing)
        rebuildMenu()
    }

    private func instant(_ command: InstantCommand) {
        if command == .clear { clearThread(); return }
        if command == .edit {
            state.editingCorrection = true
            panel.makeKey()
            return
        }
        if state.live { notify("Exit Live mode to use these controls."); return }
        if state.busy { notify("Finish the current request first."); return }
        switch command {
        case .mode(let mode):
            if state.photoData != nil && mode != .ask { notify("Ask about the photo first, or remove it."); return }
            if mode != state.mode {
                link.send(["type": "cancel_partials"])
                clearThread()
                state.mode = mode
            }
            if mode == .act && !defaults.bool(forKey: "demoMode") { requestPermissions() }
            if mode == .show && !CGPreflightScreenCaptureAccess() { CGRequestScreenCaptureAccess() }
            if !state.visible { show() }
            state.expanded = true
            rebuildMenu()
        case .role(let role):
            state.role = role
            defaults.set(role.rawValue, forKey: "peepRole")
            state.thread = UUID().uuidString
            rebuildMenu()
        case .think:
            state.think.toggle()
            let primary = state.brains.first { $0.id == state.brain }?.model
            if state.think && (state.brain != "claude" || primary == state.escalateModel || ["off", "", "0"].contains(state.escalateModel)) {
                notify("Choose Claude and a stronger model in Settings for Think.")
                state.think = false
            }
            rebuildMenu()
        case .scan:
            guard let photo = state.photoData else { return }
            let id = UUID().uuidString
            state.readRequest = id
            state.title = "Reading on this Mac…"
            state.phase = .thinking
            state.artifact = nil
            state.reply = ""
            scanJob = Task { @MainActor [weak self] in
                let result = try? await PeepScan.read(photo)
                guard let self, !Task.isCancelled, self.state.readRequest == id else { return }
                self.scanJob = nil
                self.state.readRequest = nil
                self.state.phase = .idle
                self.state.title = ""
                if let result, !result.isEmpty {
                    self.state.reply = result
                    self.notify("Read on this Mac. Review the text before using it.")
                } else { self.notify("No readable text. Try a sharper photo.") }
            }
        case .camera:
            camera.show { [weak self] image in self?.attach("", image) }
        case .file:
            let choose = NSOpenPanel()
            choose.allowedContentTypes = [.image]
            choose.canChooseDirectories = false
            choose.allowsMultipleSelection = false
            choose.begin { [weak self] result in
                guard result == .OK, let url = choose.url, let self else { return }
                let keys = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                            kCGImageSourceCreateThumbnailWithTransform: true,
                            kCGImageSourceThumbnailMaxPixelSize: 1536] as CFDictionary
                guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
                      let image = CGImageSourceCreateThumbnailAtIndex(source, 0, keys),
                      let data = NSBitmapImageRep(cgImage: image).representation(using: .jpeg, properties: [.compressionFactor: 0.78]),
                      data.count <= 2_250_000 else { self.notify("Choose a smaller image."); return }
                self.attach("", data)
            }
        case .library: library.showLibrary()
        case .search(let query, let images):
            library.showSearch(query, images: images)
        case .note(let text):
            if text.isEmpty { library.newNote() }
            else if library.saveNote(text) { notify("Saved to notes") }
            else { library.newNote(text) }
        case .save:
            let text = state.artifact != nil ? state.reply : [state.reference, state.reply].filter { !$0.isEmpty }.joined(separator: "\n\n")
            if library.saveNote(text, imageData: state.photoData) { notify("Saved to notes") }
            else { library.newNote(text, imageData: state.photoData) }
        case .exportFile:
            guard let file = state.artifact else { return }
            let dialog = NSSavePanel()
            dialog.nameFieldStringValue = "Peep." + file.ext
            if let type = UTType(filenameExtension: file.ext) { dialog.allowedContentTypes = [type] }
            dialog.begin { [weak self] result in
                guard result == .OK, let url = dialog.url else { return }
                do {
                    try file.data.write(to: url, options: .atomic)
                    self?.notify("Saved " + url.lastPathComponent)
                } catch { self?.notify("Could not save. Choose a writable folder.") }
            }
        case .useAnswer:
            let reply = state.reply
            guard !reply.isEmpty else { return }
            guard reply.count <= 6000 else { notify("Export or shorten this reply before using it in a task."); return }
            if !defaults.bool(forKey: "demoMode") { requestPermissions() }
            clearThread()
            state.reference = String(reply.prefix(6000))
            state.mode = .act
            state.expanded = true
            setMode(.typing)
            notify("Describe what to do with this text. Nothing runs until you submit.")
            rebuildMenu()
        case .removeReference: clearThread()
        case .slice(let target):
            guard PipTheme.current == .ninja else { notify("Choose Screen Ninja in Settings → Look."); return }
            releaseKeyboard()
            state.expanded = false
            ninja.slice(target: target) { [weak self] message in self?.notify(message) }
        case .expand:
            if state.expanded && (state.photoData != nil || !state.reference.isEmpty) { clearThread() }
            state.expanded.toggle()
        case .close:
            if state.photoData != nil || !state.reference.isEmpty { clearThread() }
            state.expanded = false
        case .clear, .edit: break
        }
    }

    private func restoreMode() {
        if let oneShot {
            state.mode = oneShot
            self.oneShot = nil
            rebuildMenu()
        }
    }

    private func route(_ raw: String, voiceInput: Bool) {
        guard !state.onboarding else { return }
        let named = PeepShortcuts.addressed(raw, name: AssistantName.current)
        var words = (named ?? raw).trimmingCharacters(in: .whitespacesAndNewlines)
        state.transcript = ""
        guard !words.isEmpty else { return }
        if voiceInput && !state.visible { return }
        if words.lowercased() == "/long" || (words.lowercased().hasPrefix("/long ") &&
            (voiceInput || state.live || state.busy || state.photoData != nil)) {
            notify("Type /long and a task without a photo. Up to 8 hours of Do. Model costs apply.")
            return
        }
        if PeepShortcuts.stop(words) && (state.busy || ninja.isActive || camera.isVisible) { stop(); return }
        if scanJob != nil { return }
        if let ticket = state.questionID {
            guard !voiceInput || named != nil else { return }
            link.send(["type": "answer", "id": ticket, "text": words])
            releaseKeyboard()
            return
        }
        if voiceInput && state.confirm != nil && ["no", "нет", "не отправляй", "отмени", "nein", "non"].contains(
            words.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: " .!?"))) {
            stop()
            return
        }
        if state.busy && state.readRequest == nil {
            if voiceInput && named == nil && (oneShot != nil || state.confirm != nil) { return }
            if state.confirm != nil && !voiceInput { return }
            state.editingCorrection = false
            link.send(["type": "task", "text": raw, "source": voiceInput ? "voice" : "typed"])
            releaseKeyboard()
            return
        }
        if voiceInput && named == nil && (state.mode != .act || !state.reference.isEmpty) {
            if !state.busy { state.phase = .idle }
            return
        }
        if voiceInput && state.readRequest != nil && named == nil { return }
        if !state.live && state.readRequest == nil && state.reference.isEmpty && state.photoData == nil,
           (!voiceInput || named != nil),
           let command = PeepShortcuts.parse(words) {
            link.send(["type": "cancel_partials"])
            state.phase = .idle
            releaseKeyboard()
            instant(command)
            return
        }
        guard state.connected else { state.phase = .error; notify("Reconnecting. Please try again."); return }
        let extended = !voiceInput && !state.live && !state.busy && state.photoData == nil
            && PeepShortcuts.longTask(words) != nil
        if extended {
            words = PeepShortcuts.longTask(words) ?? words
            oneShot = state.mode
            state.mode = .act
            link.send(["type": "cancel_partials"])
            if !defaults.bool(forKey: "demoMode") { requestPermissions() }
        } else if !state.live && !state.busy && state.reference.isEmpty && state.photoData == nil,
           (!voiceInput || named != nil),
           let (mode, task) = PeepShortcuts.route(words) {
            words = task
            oneShot = state.mode
            state.mode = mode
            link.send(["type": "cancel_partials"])
            if mode == .act && !defaults.bool(forKey: "demoMode") { requestPermissions() }
            if mode == .show && !CGPreflightScreenCaptureAccess() { CGRequestScreenCaptureAccess() }
        }
        state.resetForTask()
        let doTask = state.mode == .act || state.live
        var message: [String: Any] = [
            "type": doTask ? "task" : "assist", "source": voiceInput ? "voice" : "typed",
            "text": doTask && voiceInput && oneShot == nil ? raw : words, "mode": state.mode.rawValue,
            "role": state.role.rawValue, "think": state.think, "reference": state.reference
        ]
        if doTask {
            guard state.photoData == nil else { notify("Remove the photo before using Do."); return }
            if oneShot != nil { message["source"] = "typed" }
            awaitingVoiceTitle = voiceInput && oneShot == nil
            state.phase = awaitingVoiceTitle ? .idle : .thinking
            state.expanded = false
            state.reference = ""
        } else {
            awaitingVoiceTitle = false
            let id = UUID().uuidString
            state.readRequest = id
            state.reply = ""
            state.artifact = nil
            state.phase = .thinking
            state.title = state.think ? "Thinking…" : state.mode == .show ? "Looking…" : "Answering…"
            state.annotations.removeAll { $0.id.hasPrefix("guide-") }
            message["id"] = id
            message["thread"] = state.thread
            if let data = state.photoData { message["image"] = data.base64EncodedString() }
        }
        state.think = false
        if extended { message["extended"] = true }
        releaseKeyboard()
        link.send(message)
    }

    private func receiveReply(_ event: [String: Any], failed: Bool) {
        guard let id = event["id"] as? String, id == state.readRequest else { return }
        state.readRequest = nil
        defer { restoreMode() }
        state.phase = failed ? .error : .idle
        state.title = ""
        let text = event["text"] as? String ?? ""
        if failed {
            state.detail = text
            state.say(text)
            scheduleCaptionsHide()
            scheduleIdle(after: 6)
            state.expanded = true
            return
        }
        state.reply = text
        state.artifact = state.mode == .ask ? PeepArtifact.parse(text) : nil
        state.expanded = true
        if let box = event["rect"] as? [Double], box.count == 4, state.mode == .show {
            let mark = "guide-" + id
            state.annotations.append(Annotation(id: mark, shape: "box",
                rect: CGRect(x: box[0], y: box[1], width: box[2], height: box[3]), text: nil))
            DispatchQueue.main.asyncAfter(deadline: .now() + 12) { [weak self] in
                self?.state.annotations.removeAll { $0.id == mark }
            }
        }
        if let end = text.last, "?？؟".contains(end) { chime() }
        if speakReplies && state.inputMode == .voice && !state.muted && !state.live {
            speaker.say(state.artifact?.summary ?? text, language: voiceLocale)
        }
    }
}
