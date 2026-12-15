import AVFoundation
import Speech

/// Always-on, on-device speech input while OPENDIVE is open (like Skydive's listening mode).
/// An utterance ends after a short silence; the final text becomes a task.
@MainActor
final class VoiceInput {
    var onPartial: ((String) -> Void)?
    var onFinal: ((String) -> Void)?
    var onLevel: ((Double) -> Void)?
    var onError: ((String) -> Void)?
    /// The user paused mid-utterance: a good moment to start planning speculatively.
    var onPause: ((String) -> Void)?
    /// Diagnostics (forwarded to the harness log).
    var onLog: ((String) -> Void)?

    /// Silence that ends an utterance. Shorter when the recognizer already put a full stop or a question mark.
    var endOfUtteranceSilence: TimeInterval = 0.85
    var endOfSentenceSilence: TimeInterval = 0.45
    var pauseForSpeculation: TimeInterval = 0.3
    private var pauseTimer: Timer?
    private(set) var running = false
    private var suppressedUntil = Date.distantPast

    private let engine = AVAudioEngine()
    private var recognizer: SFSpeechRecognizer?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var lastText = ""
    private var silenceTimer: Timer?
    private var generation = 0
    private var consecutiveErrors = 0
    private var onDevice = true
    private var retryWork: DispatchWorkItem?

    // the fast recognizer (tinyasr helper), when installed
    private var fast: FastRecognizer?
    private var fastSingleLanguage = true
    private var fastCommitted: [String] = []
    private var fastPartial: [String] = []
    private var fastFinalUntil = 0.0  // audio time already delivered as a final phrase
    private var fastLastEnd = 0.0
    private var fastAwaitingCommit = false
    private var fastTimer: Timer?
    private var localeIdentifier: String?

    func start(localeIdentifier: String?) {
        guard !running else { return }
        self.localeIdentifier = localeIdentifier
        if FastRecognizer.isWanted {
            AVCaptureDevice.requestAccess(for: .audio) { granted in
                Task { @MainActor in
                    guard granted else {
                        self.onError?("Microphone access is off (System Settings → Privacy → Microphone)")
                        return
                    }
                    if !self.beginFast(localeIdentifier: localeIdentifier) {
                        self.startApple(localeIdentifier: localeIdentifier)
                    }
                }
            }
            return
        }
        startApple(localeIdentifier: localeIdentifier)
    }

    private func startApple(localeIdentifier: String?) {
        SFSpeechRecognizer.requestAuthorization { status in
            Task { @MainActor in
                guard status == .authorized else {
                    self.onError?("Speech recognition is not allowed (System Settings → Privacy → Speech Recognition)")
                    return
                }
                AVCaptureDevice.requestAccess(for: .audio) { granted in
                    Task { @MainActor in
                        guard granted else {
                            self.onError?("Microphone access is off (System Settings → Privacy → Microphone)")
                            return
                        }
                        self.begin(localeIdentifier: localeIdentifier)
                    }
                }
            }
        }
    }

    private func begin(localeIdentifier: String?) {
        let locale = localeIdentifier.map(Locale.init(identifier:)) ?? Locale.current
        recognizer = SFSpeechRecognizer(locale: locale) ?? SFSpeechRecognizer()
        guard let recognizer, recognizer.isAvailable else {
            onError?("Speech recognition is unavailable for \(locale.identifier)")
            return
        }
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak self] buffer, _ in
            let level = Self.rms(buffer)
            Task { @MainActor in
                guard let self else { return }
                self.request?.append(buffer)
                self.onLevel?(Date() < self.suppressedUntil ? 0 : level)
            }
        }
        engine.prepare()
        do {
            try engine.start()
        } catch {
            onError?("Microphone failed: \(error.localizedDescription)")
            return
        }
        running = true
        consecutiveErrors = 0
        onLog?("voice started: \(recognizer.locale.identifier), on-device \(recognizer.supportsOnDeviceRecognition)")
        newUtterance()
    }

    private func newUtterance() {
        guard running, let recognizer else { return }
        task?.cancel()
        generation += 1
        let current = generation
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        if onDevice && recognizer.supportsOnDeviceRecognition { request.requiresOnDeviceRecognition = true }
        request.addsPunctuation = true
        self.request = request
        lastText = ""
        task = recognizer.recognitionTask(with: request) { [weak self] result, error in
            Task { @MainActor in
                guard let self, current == self.generation else { return }
                if let result {
                    self.consecutiveErrors = 0
                    let text = result.bestTranscription.formattedString
                    guard Date() >= self.suppressedUntil, !text.isEmpty, text != self.lastText else { return }
                    self.lastText = text
                    self.onPartial?(text)
                    self.armSilenceTimer()
                    if result.isFinal { self.finish() }
                } else if let error {
                    self.recognitionFailed(error as NSError)
                }
            }
        }
    }

    /// Never retry in a tight loop: back off, log the real error, and fall back to server recognition if the
    /// on-device model keeps failing (for example when the language's on-device asset is missing).
    private func recognitionFailed(_ error: NSError) {
        let benign = error.domain == "kAFAssistantErrorDomain" && [1110, 216, 301].contains(error.code)
        if benign {  // silence timeout or a cancel: just listen again, without counting it as a failure
            retryWork?.cancel()
            let work = DispatchWorkItem { [weak self] in self?.newUtterance() }
            retryWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25, execute: work)
            return
        }
        consecutiveErrors += 1
        let detail = "\(error.domain) \(error.code): \(error.localizedDescription)"
        if consecutiveErrors <= 3 || consecutiveErrors % 10 == 0 {
            onLog?("speech task failed (#\(consecutiveErrors), on-device \(onDevice)): \(detail)")
        }
        if consecutiveErrors == 3 && onDevice {
            onDevice = false
            onLog?("on-device recognition keeps failing; using Apple server recognition")
            onError?("On-device speech recognition failed (\(error.code)); using Apple's server recognition instead")
        }
        if consecutiveErrors == 8 {
            onError?("Speech recognition keeps failing: \(error.localizedDescription)")
        }
        let delay = min(10.0, 0.25 * pow(2.0, Double(min(consecutiveErrors, 6))))
        retryWork?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.newUtterance() }
        retryWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    // MARK: - fast recognizer (tinyasr)

    /// A chosen voice language means one language: the end of a phrase is final about 0.3 s after the last word.
    /// "System" listens in all of the user's languages and waits for the surest text (about 0.6-0.9 s).
    private func beginFast(localeIdentifier: String?) -> Bool {
        let langs: [String]
        if let localeIdentifier, let code = Locale(identifier: localeIdentifier).language.languageCode?.identifier {
            langs = [code]
        } else {
            var codes: [String] = []
            for id in Locale.preferredLanguages {
                if let code = Locale(identifier: id).language.languageCode?.identifier, !codes.contains(code) {
                    codes.append(code)
                }
            }
            langs = Array(codes.prefix(3))
        }
        fastSingleLanguage = langs.count == 1
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        let recognizer = FastRecognizer()
        recognizer.onEvents = { [weak self] events in self?.handleFast(events) }
        recognizer.onExit = { [weak self, weak recognizer] status in
            guard let self, let recognizer, self.fast === recognizer else { return }
            self.onLog?("fast recognizer exited (\(status)); using Apple's")
            self.stop()
            self.startApple(localeIdentifier: self.localeIdentifier)
        }
        do {
            try recognizer.start(langs: langs, inputFormat: format)
        } catch {
            onLog?("fast recognizer did not start: \(error.localizedDescription)")
            return false
        }
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak self] buffer, _ in
            recognizer.feed(buffer)
            let level = Self.rms(buffer)
            Task { @MainActor in
                guard let self else { return }
                self.onLevel?(Date() < self.suppressedUntil ? 0 : level)
            }
        }
        engine.prepare()
        do {
            try engine.start()
        } catch {
            recognizer.stop()
            onError?("Microphone failed: \(error.localizedDescription)")
            return false
        }
        fast = recognizer
        running = true
        resetFastPhrase()
        fastFinalUntil = 0
        onLog?("voice started: fast recognizer (tinyasr), languages \(langs.joined(separator: ","))")
        return true
    }

    private var fastText: String {
        var text = (fastCommitted + fastPartial).filter { $0 != "\n" }.joined(separator: " ")
        while text.hasSuffix(".") && text.hasSuffix("...") { text.removeLast(3) }  // "...": the speaker goes on
        return text.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func words(_ list: Any?) -> [[String: Any]] { list as? [[String: Any]] ?? [] }

    private func handleFast(_ events: [[String: Any]]) {
        guard fast != nil else { return }
        for event in events {
            switch event["type"] as? String {
            case "partial":
                let open = words(event["open"]) + words(event["tail"])
                fastPartial = open.compactMap { $0["text"] as? String }
                if let end = open.last?["end"] as? Double { fastLastEnd = max(fastLastEnd, end) }
                fastChanged()
            case "commit":
                let fresh = words(event["words"]).filter { ($0["start"] as? Double ?? 0) >= fastFinalUntil - 0.05 }
                fastCommitted += fresh.compactMap { $0["text"] as? String }
                fastPartial = []
                if let end = fresh.last?["end"] as? Double { fastLastEnd = max(fastLastEnd, end) }
                if fastAwaitingCommit {
                    finishFast(until: fastLastEnd)
                } else {
                    fastChanged()
                }
            case "eou":
                let p = event["p"] as? Double ?? 0
                let at = event["at"] as? Double ?? fastLastEnd
                guard !fastText.isEmpty else { continue }
                if p > 0.5 {
                    if fastSingleLanguage {
                        finishFast(until: at)
                    } else {  // several languages: the surest text comes with the commit, a moment later
                        fastAwaitingCommit = true
                        armFastTimer(1.0) { $0.finishFast(until: at) }
                    }
                } else {
                    onPause?(fastText)
                }
            case "language":
                onLog?("fast recognizer: language \(event["lang"] as? String ?? "?")")
            case "ready":
                onLog?("fast recognizer ready: \(event["langs"] ?? "")")
            case "error":
                onLog?("fast recognizer error: \(event["detail"] as? String ?? "?")")
            default:
                break
            }
        }
    }

    private func fastChanged() {
        let text = fastText
        guard Date() >= suppressedUntil, !text.isEmpty, text != lastText else { return }
        lastText = text
        onPartial?(text)
        if !fastAwaitingCommit {
            armFastTimer(1.6) { $0.finishFast(until: $0.fastLastEnd) }  // no end-of-turn signal: end it anyway
        }
    }

    private func armFastTimer(_ seconds: TimeInterval, _ action: @escaping @MainActor (VoiceInput) -> Void) {
        fastTimer?.invalidate()
        fastTimer = Timer.scheduledTimer(withTimeInterval: seconds, repeats: false) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                action(self)
            }
        }
    }

    private func finishFast(until: Double) {
        let text = fastText
        fastFinalUntil = max(fastFinalUntil, until)
        resetFastPhrase()
        if !text.isEmpty && Date() >= suppressedUntil { onFinal?(text) }
    }

    private func resetFastPhrase() {
        fastTimer?.invalidate()
        fastCommitted = []
        fastPartial = []
        fastAwaitingCommit = false
        lastText = ""
    }

    private func armSilenceTimer() {
        silenceTimer?.invalidate()
        pauseTimer?.invalidate()
        let sentenceDone = lastText.last.map { ".?!…".contains($0) } ?? false
        let silence = sentenceDone ? endOfSentenceSilence : endOfUtteranceSilence
        silenceTimer = Timer.scheduledTimer(withTimeInterval: silence, repeats: false) { [weak self] _ in
            Task { @MainActor in self?.finish() }
        }
        let text = lastText
        pauseTimer = Timer.scheduledTimer(withTimeInterval: pauseForSpeculation, repeats: false) { [weak self] _ in
            Task { @MainActor in self?.onPause?(text) }
        }
    }

    private func finish() {
        silenceTimer?.invalidate()
        pauseTimer?.invalidate()
        let text = lastText.trimmingCharacters(in: .whitespacesAndNewlines)
        newUtterance()
        if !text.isEmpty { onFinal?(text) }
    }

    /// Ignore the microphone for a while (while OPENDIVE itself speaks).
    func suppress(for seconds: TimeInterval) {
        suppressedUntil = Date().addingTimeInterval(seconds)
        if fast != nil {
            fastFinalUntil = max(fastFinalUntil, fastLastEnd + seconds)  // OPENDIVE's own voice is not a request
            resetFastPhrase()
        } else if !lastText.isEmpty {
            newUtterance()
        }
    }

    func stop() {
        guard running else { return }
        running = false
        if let fast {
            self.fast = nil
            fast.stop()
            resetFastPhrase()
        }
        retryWork?.cancel()
        silenceTimer?.invalidate()
        task?.cancel()
        request?.endAudio()
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        onLevel?(0)
    }

    nonisolated private static func rms(_ buffer: AVAudioPCMBuffer) -> Double {
        guard let data = buffer.floatChannelData?[0] else { return 0 }
        let n = Int(buffer.frameLength)
        guard n > 0 else { return 0 }
        var sum: Float = 0
        for i in 0..<n { sum += data[i] * data[i] }
        let rms = sqrt(sum / Float(n))
        return Double(min(1, max(0, (20 * log10(max(rms, 1e-6)) + 50) / 40)))  // -50..-10 dBFS -> 0..1
    }
}

/// Speaks "say" lines in voice mode.
@MainActor
final class Speaker: NSObject, AVSpeechSynthesizerDelegate {
    private let synth = AVSpeechSynthesizer()
    var onSpeaking: ((TimeInterval) -> Void)?

    func say(_ text: String, language: String?) {
        let utterance = AVSpeechUtterance(string: text)
        utterance.rate = 0.55
        if let language, let voice = AVSpeechSynthesisVoice(language: language) { utterance.voice = voice }
        onSpeaking?(Double(text.count) / 12 + 0.6)
        synth.speak(utterance)
    }

    func stop() { synth.stopSpeaking(at: .immediate) }
}
