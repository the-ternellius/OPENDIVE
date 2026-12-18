import Foundation
import ImageIO
import Vision

/// On-device OCR of the attached image only. Never opens a capture device.
enum PeepScan {
    enum Failure: LocalizedError {
        case invalid, oversized, empty, timeout

        var errorDescription: String? {
            switch self {
            case .invalid: return "Couldn’t read this photo. Try a different image."
            case .oversized: return "This image is too large. Crop the photo and try again."
            case .empty: return "No readable text found. Try a clearer photo."
            case .timeout: return "Scan timed out. Try a smaller crop."
            }
        }
    }

    private static let queue = DispatchQueue(label: "OpenPeeP.scan", qos: .userInitiated)

    static func read(_ data: Data) async throws -> String {
        try Task.checkCancellation()
        guard data.count <= 12 * 1024 * 1024 else { throw Failure.oversized }
        let job = Job()
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                job.start(data, continuation)
            }
        } onCancel: {
            job.finish(.failure(CancellationError()))
        }
    }

    // Vision performs synchronously. A separate timer releases the caller even
    // if the decoder or Vision is still unwinding. All shared state is locked.
    private final class Job: @unchecked Sendable {
        private let lock = NSLock()
        private var reply: CheckedContinuation<String, Error>?
        private var active: VNRecognizeTextRequest?

        func start(_ data: Data, _ continuation: CheckedContinuation<String, Error>) {
            lock.withLock { reply = continuation }
            if Task.isCancelled { finish(.failure(CancellationError())); return }
            DispatchQueue.global().asyncAfter(deadline: .now() + 12) { [weak self] in
                self?.finish(.failure(Failure.timeout))
            }
            queue.async { [self] in
                guard lock.withLock({ reply != nil }) else { return }
                finish(Result { try recognize(data) })
            }
        }

        func finish(_ result: Result<String, Error>) {
            let (continuation, request) = lock.withLock {
                defer { reply = nil; active = nil }
                return (reply, active)
            }
            continuation?.resume(with: result)
            if case .failure = result { request?.cancel() }
        }

        private func recognize(_ data: Data) throws -> String {
            guard let source = CGImageSourceCreateWithData(data as CFData, nil),
                  let info = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
                  let width = info[kCGImagePropertyPixelWidth] as? Int, width > 0,
                  let height = info[kCGImagePropertyPixelHeight] as? Int, height > 0 else { throw Failure.invalid }
            guard width <= 16_384, height <= 16_384, width * height <= 64_000_000 else { throw Failure.oversized }
            let options: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true, // rotate and mirror according to EXIF once
                kCGImageSourceThumbnailMaxPixelSize: 2560
            ]
            guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary)
            else { throw Failure.invalid }

            let request = VNRecognizeTextRequest()
            request.recognitionLevel = .accurate
            request.usesLanguageCorrection = true
            request.automaticallyDetectsLanguage = true
            let supported = try request.supportedRecognitionLanguages()
            var languages: [String] = []
            for locale in Locale.preferredLanguages.prefix(4) + ["en-US", "ru-RU"] {
                let code = locale.prefix(2)
                if let match = supported.first(where: { $0 == locale }) ?? supported.first(where: { $0.hasPrefix(code) }),
                   !languages.contains(match) { languages.append(match) }
            }
            if !languages.isEmpty { request.recognitionLanguages = languages }
            let ready = lock.withLock {
                guard reply != nil else { return false }
                active = request
                return true
            }
            guard ready else { throw CancellationError() }
            try VNImageRequestHandler(cgImage: image, orientation: .up).perform([request])
            let lines = (request.results ?? []).compactMap {
                $0.topCandidates(1).first?.string.trimmingCharacters(in: .whitespacesAndNewlines)
            }.filter { !$0.isEmpty }
            guard !lines.isEmpty else { throw Failure.empty }
            return String(lines.joined(separator: "\n").prefix(6000))
        }
    }
}
