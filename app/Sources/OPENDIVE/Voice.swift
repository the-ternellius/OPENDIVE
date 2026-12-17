import AVFoundation
import AppKit
import ObjCCatch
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
    /// Live mode (Gemini Live): the microphone also goes out as 16 kHz PCM, and the model's voice plays here.
    /// Set before start(); changing it needs a restart of the voice input.
    var live = false
    var onLiveAudio: ((Data) -> Void)?
    private let liveAudio = LiveAudio()
    private var playerAttached = false

    /// Silence that ends an utterance. Shorter when the recognizer already put a full stop or a question mark.
    var endOfUtteranceSilence: TimeInterval = 0.85
    var endOfSentenceSilence: TimeInterval = 0.45
    var pauseForSpeculation: TimeInterval = 0.3
    private var pauseTimer: Timer?
    private(set) var running = false
    private var suppressedUntil = Date.distantPast

    private var engine = AVAudioEngine()
    private var engineMode = 0  // 0: plain, 1: Live with echo cancellation, 2: Live without it
    private var voiceProcessingFailed = false
    private var deviceObserver: Any?  // echo cancellation would not start on this Mac's audio setup
    private var recognizer: SFSpeechRecognizer?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var lastText = ""
    private var silenceTimer: Timer?
    private var generation = 0
    private var consecutiveErrors = 0
    private var onDevice = true
    private var retryWork: DispatchWorkItem?
    private var micRetry: DispatchWorkItem?
    private var micAttempts = 0  // failed microphone starts in a row (a device switching over: AirPods, a call app)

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

    // a microphone that runs but hears nothing: after the Mac sleeps, an engine can go on "running" and deliver no
    // buffers or only zeros, with no configuration change to say so
    private var wakeObservers: [Any] = []
    private var watchdog: Timer?
    private let buffers = BufferClock()  // stamped on the audio thread, so a busy main thread can't make it look stale
    private var revivals: [Date] = []
    private var peakDB = -120.0  // the loudest buffer since the last report, in dBFS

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
        let live = configureLive()  // may replace the engine: take its input node only after this
        let input = engine.inputNode
        guard let format = micFormat(input) else {
            if !retryMicrophone("no input format yet") { onError?("Microphone failed: no input device") }
            return
        }
        live?.prepare(inputFormat: format)
        let tap: AVAudioNodeTapBlock = { [weak self] buffer, _ in
            if let live, let data = live.pcm16(buffer) {
                DispatchQueue.main.async { self?.onLiveAudio?(data) }
            }
            let level = Self.rms(buffer)
            let db = Self.dbfs(buffer)
            self?.buffers.note(zero: Self.isZero(buffer))
            Task { @MainActor in
                guard let self else { return }
                self.request?.append(buffer)
                self.onLevel?(Date() < self.suppressedUntil ? 0 : level)
                self.noteBuffer(db: db)
            }
        }
        do {
            try startEngine(input, format: format, tap: tap)
        } catch {
            input.removeTap(onBus: 0)
            if self.live && engineMode == 1 {
                voiceProcessingFailed = true
                onLog?("echo cancellation would not start (\(error.localizedDescription)); Live runs without it")
                begin(localeIdentifier: localeIdentifier)
                return
            }
            if !retryMicrophone(error.localizedDescription) { onError?("Microphone failed: \(error.localizedDescription)") }
            return
        }
        running = true
        startWatchdog()
        micAttempts = 0
        consecutiveErrors = 0
        onLog?("voice started: \(recognizer.locale.identifier), on-device \(recognizer.supportsOnDeviceRecognition)")
        newUtterance()
    }

    private var toldServerRecognition = false

    private func newUtterance() {
        guard running, let recognizer else { return }
        task?.cancel()
        generation += 1
        let current = generation
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        if onDevice && recognizer.supportsOnDeviceRecognition { request.requiresOnDeviceRecognition = true }
        if onDevice && !recognizer.supportsOnDeviceRecognition && !toldServerRecognition {
            // say it once: speech in a language with no on-device model goes to Apple's servers
            toldServerRecognition = true
            onLog?("no on-device speech model for \(recognizer.locale.identifier): Apple server recognition")
            onError?("Speech in \(recognizer.locale.identifier) is recognised on Apple's servers: this Mac has no "
                     + "on-device model for it (System Settings → Keyboard → Dictation can add one)")
        }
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
        let live = configureLive()  // may replace the engine: take its input node only after this
        let input = engine.inputNode
        guard let format = micFormat(input) else {
            if retryMicrophone("no input format yet") { return true }  // handled: no second recognizer meanwhile
            onError?("Microphone failed: no input device")
            return true
        }
        live?.prepare(inputFormat: format)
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
        let tap: AVAudioNodeTapBlock = { [weak self] buffer, _ in
            recognizer.feed(buffer)
            if let live, let data = live.pcm16(buffer) {
                DispatchQueue.main.async { self?.onLiveAudio?(data) }
            }
            let level = Self.rms(buffer)
            let db = Self.dbfs(buffer)
            self?.buffers.note(zero: Self.isZero(buffer))
            Task { @MainActor in
                guard let self else { return }
                self.onLevel?(Date() < self.suppressedUntil ? 0 : level)
                self.noteBuffer(db: db)
            }
        }
        do {
            try startEngine(input, format: format, tap: tap)
        } catch {
            recognizer.stop()
            input.removeTap(onBus: 0)
            if self.live && engineMode == 1 {
                voiceProcessingFailed = true
                onLog?("echo cancellation would not start (\(error.localizedDescription)); Live runs without it")
                return beginFast(localeIdentifier: localeIdentifier)
            }
            // the microphone, not the recognizer, failed: Apple's recognizer would fail on it the same way
            if !retryMicrophone(error.localizedDescription) { onError?("Microphone failed: \(error.localizedDescription)") }
            return true
        }
        fast = recognizer
        running = true
        startWatchdog()
        micAttempts = 0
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

    // MARK: - starting the engine safely

    /// The format to tap the microphone in: what the device delivers now. After a switch (AirPods going into call
    /// mode at 16 kHz, Google Meet taking the microphone) the node's output format can still be the old one, and a tap
    /// in it fails with "format mismatch". With echo cancellation on, the processed output is what to tap.
    private func micFormat(_ input: AVAudioInputNode) -> AVAudioFormat? {
        let format = engineMode == 1 ? input.outputFormat(forBus: 0) : input.inputFormat(forBus: 0)
        return format.sampleRate > 0 && format.channelCount > 0 ? format : nil
    }

    /// A microphone that would not start while a device is switching over is tried again on a fresh engine
    /// (0.4, 0.8, 1.6, 3.2, 6.4 s) before the error is shown. True when a retry is scheduled.
    private func retryMicrophone(_ reason: String) -> Bool {
        guard micAttempts < 5 else { return false }
        micAttempts += 1
        let delay = 0.4 * pow(2.0, Double(micAttempts - 1))
        onLog?("microphone not ready (\(reason)): trying again in \(String(format: "%.1f", delay)) s")
        engineMode = -1  // a fresh engine sees the device as it is now
        micRetry?.cancel()
        let work = DispatchWorkItem { [weak self] in
            Task { @MainActor in
                guard let self, !self.running else { return }
                self.start(localeIdentifier: self.localeIdentifier)
            }
        }
        micRetry = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
        return true
    }

    /// Install the tap and start the engine. AVAudioEngine raises Objective-C exceptions (not Swift errors) for a
    /// format that no longer matches or a device that went away; they are turned into errors here instead of
    /// ending the app.
    private func startEngine(_ input: AVAudioInputNode, format: AVAudioFormat, tap: @escaping AVAudioNodeTapBlock) throws {
        var failure: Error?
        let engine = self.engine
        if let exception = ODCatchException({
            input.removeTap(onBus: 0)
            input.installTap(onBus: 0, bufferSize: 1024, format: format, block: tap)
            engine.prepare()
            do { try engine.start() } catch { failure = error }
        }) {
            throw AudioException(exception)
        }
        if let failure { throw failure }
        watchDevices()
    }

    /// AirPods connect, an HDMI display brings its speakers: the engine's configuration changes under it. Start the
    /// microphone again on a fresh engine instead of leaving it dead (or crashing on the next format mismatch).
    private func watchDevices() {
        if wakeObservers.isEmpty {
            // the Mac or its screens woke up: an engine from before the sleep can be running yet deaf
            let center = NSWorkspace.shared.notificationCenter
            for name in [NSWorkspace.didWakeNotification, NSWorkspace.screensDidWakeNotification] {
                wakeObservers.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                    MainActor.assumeIsolated {
                        guard let self, self.running else { return }
                        self.onLog?("the Mac woke up: starting the microphone again on a fresh engine")
                        self.restartFresh()
                    }
                })
            }
        }
        guard deviceObserver == nil else { return }
        deviceObserver = NotificationCenter.default.addObserver(
            forName: .AVAudioEngineConfigurationChange, object: nil, queue: .main
        ) { [weak self] note in
            MainActor.assumeIsolated {
                guard let self, self.running, (note.object as AnyObject?) === self.engine else { return }
                self.onLog?("audio devices changed: restarting the microphone")
                let locale = self.localeIdentifier
                self.stop()
                self.engineMode = -1  // a fresh engine for the new devices
                self.start(localeIdentifier: locale)
            }
        }
    }

    // MARK: - Live mode audio

    /// Before the engine starts: echo cancellation and the player for Live mode, or neither. Returns the live audio
    /// path to feed from the tap (nil when Live mode is off).
    private func configureLive() -> LiveAudio? {
        let mode = !live ? 0 : voiceProcessingFailed ? 2 : 1
        if engineMode != mode {
            // voice processing cannot be switched on an engine that has already run (-10875): start afresh
            engine.stop()
            engine = AVAudioEngine()
            engineMode = mode
            playerAttached = false
            liveAudio.renewPlayer()
        }
        guard live else { return nil }
        let input = engine.inputNode
        do {
            guard mode == 1 else { throw NSError(domain: "OPENDIVE", code: 1, userInfo: [NSLocalizedDescriptionKey: "it did not start before"]) }
            if !input.isVoiceProcessingEnabled {
                var failure: Error?
                if let exception = ODCatchException({
                    do { try input.setVoiceProcessingEnabled(true) } catch { failure = error }
                }) {
                    throw AudioException(exception)
                }
                if let failure { throw failure }
            }
            if #available(macOS 14.0, *) {  // do not turn the user's music down while Pip listens
                input.voiceProcessingOtherAudioDuckingConfiguration =
                    AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: .min)
            }
            liveAudio.echoCancelled = true
        } catch {
            liveAudio.echoCancelled = false
            onLog?("echo cancellation unavailable (\(error.localizedDescription)); the mic pauses while Pip speaks")
        }
        if !playerAttached {
            engine.attach(liveAudio.player)
            engine.connect(liveAudio.player, to: engine.mainMixerNode, format: LiveAudio.playFormat)
            playerAttached = true
        }
        return liveAudio
    }

    /// The model's voice (24 kHz 16-bit mono PCM).
    func playLive(_ data: Data) {
        guard running, live else { return }
        liveAudio.play(data)
    }

    /// The user talked over the model: stop its voice at once.
    func interruptLive() {
        liveAudio.interrupt()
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
        micRetry?.cancel()  // turned off, or restarted for new devices: no retry of the old start
        micRetry = nil
        micAttempts = 0
        guard running else { return }
        // which path stopped it, for the log: a stop nobody asked for once cost the first words of a phrase
        onLog?("voice stopped by " + Thread.callStackSymbols.dropFirst().prefix(3).map {
            String($0.split(separator: " ", omittingEmptySubsequences: true).dropFirst(3).prefix(1).joined())
        }.joined(separator: " < "))
        running = false
        watchdog?.invalidate()
        watchdog = nil
        if let fast {
            self.fast = nil
            fast.stop()
            resetFastPhrase()
        }
        retryWork?.cancel()
        silenceTimer?.invalidate()
        task?.cancel()
        request?.endAudio()
        liveAudio.interrupt()
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        onLevel?(0)
    }

    // MARK: - a deaf microphone

    /// Stop, and start again on a new AVAudioEngine, which sees the devices as they are now.
    func restartFresh(localeIdentifier: String? = nil) {
        let locale = localeIdentifier ?? self.localeIdentifier
        stop()
        engineMode = -1
        start(localeIdentifier: locale)
    }

    /// Every second while running: no buffer for 3 s means the engine stopped delivering; exact zeros for 2 s mean
    /// a dead input. Both are read from stamps the audio thread writes itself.
    private func startWatchdog() {
        watchdog?.invalidate()
        buffers.reset()
        watchdog = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.running else { return }
                let (last, zeros) = self.buffers.read()
                let now = Date()
                if now.timeIntervalSince(last) > 3 {
                    self.revive("delivered no sound for 3 s")
                } else if let zeros, now.timeIntervalSince(zeros) >= 2 {
                    self.revive("gave only silence for 2 s")
                }
            }
        }
    }

    /// A buffer's loudness, for the setup log.
    private func noteBuffer(db: Double) {
        guard running else { return }
        peakDB = max(peakDB, db)
    }

    /// Start the microphone again on a fresh engine, at most 3 times in 2 minutes; after that, say so once.
    private func revive(_ reason: String) {
        let now = Date()
        revivals = revivals.filter { now.timeIntervalSince($0) < 120 }
        if revivals.count >= 3 {
            if revivals.count == 3 {
                revivals.append(now)
                onError?("The microphone gives no sound. Check the input in System Settings → Sound")
            }
            return
        }
        revivals.append(now)
        onLog?("the microphone \(reason): starting it again on a fresh engine")
        restartFresh()
    }

    /// The loudest sound since the last call, in dBFS (speech near a Mac's microphone is about -35 to -15),
    /// and starts a new count. For diagnostics: a number, never the audio.
    /// How much the fast recognizer currently amplifies the microphone (1 = not at all).
    var recognizerGain: Double { fast?.gain ?? 1 }

    func takePeak() -> Double {
        defer { peakDB = -120 }
        return peakDB
    }

    nonisolated private static func dbfs(_ buffer: AVAudioPCMBuffer) -> Double {
        guard let data = buffer.floatChannelData?[0] else { return -120 }
        let n = Int(buffer.frameLength)
        guard n > 0 else { return -120 }
        var sum: Float = 0
        for i in 0..<n { sum += data[i] * data[i] }
        return Double(20 * log10(max(sqrt(sum / Float(n)), 1e-6)))
    }

    nonisolated private static func isZero(_ buffer: AVAudioPCMBuffer) -> Bool {
        guard let data = buffer.floatChannelData?[0] else { return false }
        let n = Int(buffer.frameLength)
        guard n > 0 else { return false }
        for i in 0..<n where data[i] != 0 { return false }
        return true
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


/// An Objective-C exception from AVAudioEngine, as a Swift error.
struct AudioException: LocalizedError {
    let name: String
    let reason: String
    init(_ exception: NSException) {
        name = exception.name.rawValue
        reason = exception.reason ?? ""
    }
    var errorDescription: String? { "\(name): \(reason)" }
}


/// When the microphone last delivered a buffer, and since when it has delivered only exact zeros. Written on the
/// audio thread, read by the watchdog on the main thread.
final class BufferClock: @unchecked Sendable {
    private let lock = NSLock()
    private var last = Date()
    private var zeros: Date?

    func note(zero: Bool) {
        let now = Date()
        lock.lock()
        last = now
        if zero { if zeros == nil { zeros = now } } else { zeros = nil }
        lock.unlock()
    }

    func reset() {
        lock.lock(); last = Date(); zeros = nil; lock.unlock()
    }

    func read() -> (Date, Date?) {
        lock.lock(); defer { lock.unlock() }
        return (last, zeros)
    }
}
