import AVFoundation
import Foundation

/// Live mode audio (Gemini Live through the harness): the microphone as 16 kHz 16-bit mono PCM going out, and the
/// model's 24 kHz voice coming back. Playback runs in the same AVAudioEngine as the microphone with macOS voice
/// processing on, so the echo of Pip's own voice is cancelled and the user can talk over it. Where voice processing
/// is unavailable, the microphone is held back while Pip speaks instead.
final class LiveAudio: @unchecked Sendable {
    static let playFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 24000, channels: 1,
                                          interleaved: false)!
    private let sendFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1,
                                           interleaved: true)!
    private(set) var player = AVAudioPlayerNode()
    private var converter: AVAudioConverter?
    private let lock = NSLock()
    private var playingUntil = Date.distantPast
    var echoCancelled = false

    func prepare(inputFormat: AVAudioFormat) {
        converter = AVAudioConverter(from: inputFormat, to: sendFormat)
    }

    /// From the audio thread: the buffer as 16 kHz 16-bit mono PCM, or nil while it must be held back.
    func pcm16(_ buffer: AVAudioPCMBuffer) -> Data? {
        if !echoCancelled {
            lock.lock()
            let speaking = Date() < playingUntil.addingTimeInterval(0.25)
            lock.unlock()
            if speaking { return nil }
        }
        guard let converter else { return nil }
        let ratio = sendFormat.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 64
        guard let converted = AVAudioPCMBuffer(pcmFormat: sendFormat, frameCapacity: capacity) else { return nil }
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
        guard error == nil, converted.frameLength > 0, let samples = converted.int16ChannelData else { return nil }
        return Data(bytes: samples[0], count: Int(converted.frameLength) * 2)
    }

    /// Queue 24 kHz 16-bit mono PCM from the model.
    func play(_ data: Data) {
        let frames = data.count / 2
        guard frames > 0,
              let buffer = AVAudioPCMBuffer(pcmFormat: Self.playFormat, frameCapacity: AVAudioFrameCount(frames))
        else { return }
        buffer.frameLength = AVAudioFrameCount(frames)
        data.withUnsafeBytes { raw in
            let source = raw.bindMemory(to: Int16.self)
            let target = buffer.floatChannelData![0]
            for i in 0..<frames { target[i] = Float(Int16(littleEndian: source[i])) / 32768 }
        }
        player.scheduleBuffer(buffer)
        if player.engine != nil, !player.isPlaying { player.play() }
        lock.lock()
        playingUntil = max(playingUntil, Date()).addingTimeInterval(Double(frames) / 24000)
        lock.unlock()
    }

    /// A fresh player for a new engine (a node belongs to one engine).
    func renewPlayer() {
        player.stop()
        player = AVAudioPlayerNode()
    }

    /// The user talked over Pip: drop what is still queued.
    func interrupt() {
        player.stop()
        lock.lock()
        playingUntil = .distantPast
        lock.unlock()
    }
}
