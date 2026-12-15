import AVFoundation
import Foundation

/// The fast on-device recognizer: the `opendive-asr` helper (tinyasr) in ~/.opendive/asr, fed with the microphone.
/// It finds the end of a sentence 0.25-0.35 s after the last word and handles phrases that mix languages.
/// The helper is a separate GPL program; this class only talks to it through pipes (see asr/README.md).
final class FastRecognizer: @unchecked Sendable {
    static let folder = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".opendive/asr")
    static var helper: URL { folder.appendingPathComponent("opendive-asr") }
    static var model: URL { folder.appendingPathComponent("model.tzf") }
    static var vad: URL { folder.appendingPathComponent("vad.onnx") }

    /// Installed (scripts/setup-asr.sh) and not turned off with `defaults write dev.opendive.app voiceEngine apple`.
    static var isWanted: Bool {
        let fm = FileManager.default
        let installed = fm.isExecutableFile(atPath: helper.path) && fm.fileExists(atPath: model.path)
            && fm.fileExists(atPath: vad.path)
        return installed && UserDefaults.standard.string(forKey: "voiceEngine") != "apple"
    }

    /// Called on the main queue with each line of events from the helper.
    var onEvents: (([[String: Any]]) -> Void)?
    /// Called on the main queue if the helper stops on its own.
    var onExit: ((Int32) -> Void)?

    private let process = Process()
    private let input = Pipe()
    private let output = Pipe()
    private let writes = DispatchQueue(label: "dev.opendive.asr.write")
    private var converter: AVAudioConverter?
    private let outFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16000, channels: 1, interleaved: false)!
    private var stopping = false

    /// Starts the helper. `langs`: language codes to recognize in, e.g. ["en"] (fastest) or ["en", "ru"].
    func start(langs: [String], inputFormat: AVAudioFormat) throws {
        signal(SIGPIPE, SIG_IGN)  // a write after the helper exits must fail, not kill the app
        converter = AVAudioConverter(from: inputFormat, to: outFormat)
        process.executableURL = Self.helper
        process.arguments = [Self.model.path, Self.vad.path, langs.joined(separator: ","), "4"]
        process.standardInput = input
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        let lines = LineBuffer()
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            if chunk.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            for line in lines.append(chunk) {
                guard let events = (try? JSONSerialization.jsonObject(with: line)) as? [[String: Any]] else { continue }
                DispatchQueue.main.async { self?.onEvents?(events) }
            }
        }
        process.terminationHandler = { [weak self] process in
            let status = process.terminationStatus
            DispatchQueue.main.async {
                guard let self, !self.stopping else { return }
                self.onExit?(status)
            }
        }
        try process.run()
    }

    /// From the audio thread: resample to 16 kHz mono and hand the samples to the helper.
    func feed(_ buffer: AVAudioPCMBuffer) {
        guard let converter, !stopping else { return }
        let ratio = outFormat.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 64
        guard let converted = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: capacity) else { return }
        var fed = false
        var error: NSError?
        converter.convert(to: converted, error: &error) { _, status in
            if fed {
                status.pointee = .noDataNow
                return nil
            }
            fed = true
            status.pointee = .haveData
            return buffer
        }
        guard error == nil, converted.frameLength > 0, let samples = converted.floatChannelData?[0] else { return }
        let bytes = Data(bytes: samples, count: Int(converted.frameLength) * MemoryLayout<Float>.size)
        let handle = input.fileHandleForWriting
        writes.async { try? handle.write(contentsOf: bytes) }
    }

    func stop() {
        stopping = true
        writes.async { [input] in try? input.fileHandleForWriting.close() }
        if process.isRunning {
            DispatchQueue.global().asyncAfter(deadline: .now() + 1) { [process] in
                if process.isRunning { process.terminate() }
            }
        }
    }
}

/// Splits a byte stream into lines (the helper prints one JSON array per line).
private final class LineBuffer: @unchecked Sendable {
    private var data = Data()

    func append(_ chunk: Data) -> [Data] {
        data.append(chunk)
        var lines: [Data] = []
        while let newline = data.firstIndex(of: 0x0A) {
            lines.append(Data(data[data.startIndex..<newline]))
            data.removeSubrange(data.startIndex...newline)
        }
        return lines
    }
}
