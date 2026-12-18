import AppKit
import AVFoundation
import ImageIO
import os
import SwiftUI

/// One explicit shutter press, one JPEG in memory. Preview never opens a microphone or a recording.
@MainActor
final class PeepCamera: NSObject, NSWindowDelegate, ObservableObject {
    private enum Phase {
        case starting, preview, capturing
        case unavailable(String, settings: Bool)
    }

    @Published private var phase = Phase.starting
    private var window: NSPanel?
    private var device: PhotoCamera?
    private var captured: Data?
    private var finish: (@MainActor @Sendable (Data?) -> Void)?
    private var token: UUID?
    var isVisible: Bool { window != nil }

    func show(onCapture: @escaping (Data) -> Void, onCancel: @escaping () -> Void = {}) {
        if let window {
            window.makeKeyAndOrderFront(nil)
            onCancel()
            return
        }
        let id = UUID()
        token = id
        phase = .starting
        finish = { data in
            if let data { onCapture(data) } else { onCancel() }
        }
        let panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 416, height: 296),
                            styleMask: [.titled, .closable], backing: .buffered, defer: false)
        panel.isReleasedWhenClosed = false
        panel.hidesOnDeactivate = false
        panel.level = .floating
        panel.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
        panel.title = "Take a photo"
        panel.delegate = self
        panel.contentView = NSHostingView(rootView: CameraSheet(camera: self))
        window = panel
        NotificationCenter.default.addObserver(self, selector: #selector(appHidden(_:)),
                                               name: NSApplication.didHideNotification, object: NSApp)
        panel.center()
        NSApp.activate()
        panel.makeKeyAndOrderFront(nil)
        guard let purpose = Bundle.main.object(forInfoDictionaryKey: "NSCameraUsageDescription") as? String,
              !purpose.isEmpty else {
            phase = .unavailable("This build is missing its camera permission description.", settings: false)
            return
        }
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized: start(id)
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .video) { [weak self] allowed in
                Task { @MainActor in
                    guard let self, self.token == id else { return }
                    if allowed { self.start(id) } else { self.denied() }
                }
            }
        case .denied: denied()
        default: phase = .unavailable("Camera access is restricted on this Mac.", settings: false)
        }
    }

    private func denied() {
        phase = .unavailable("Allow camera access for OpenPeeP in System Settings, then reopen this window.",
                             settings: true)
    }

    private func start(_ id: UUID) {
        let camera = PhotoCamera { [weak self] event in
            guard let self, self.token == id else { return }
            switch event {
            case .ready: self.phase = .preview
            case .failed(let reason):
                self.phase = .unavailable(reason, settings: false)
            case .photo(let data):
                self.captured = data
                self.close()
            }
        }
        device = camera
        camera.start()
    }

    private func takePhoto() {
        guard case .preview = phase, let device else { return }
        phase = .capturing
        device.capture()
    }

    @objc private func appHidden(_ notification: Notification) { close() }
    func close() { window?.close() }

    func windowWillClose(_ notification: Notification) {
        guard let panel = notification.object as? NSPanel, panel === window else { return }
        token = nil    // Discard any late permission, start or photo callbacks, including after a reopen.
        NotificationCenter.default.removeObserver(self, name: NSApplication.didHideNotification, object: NSApp)
        let camera = device, data = captured, done = finish
        panel.delegate = nil
        panel.contentView = nil
        window = nil
        captured = nil
        device = nil
        finish = nil
        if let camera {
            camera.stop { done?(data) }
        } else {
            done?(nil)
        }
    }

    /// Honor image orientation, then encode only the pixels. Leave camera and location metadata behind.
    /// The harness accepts at most 3 MB after base64 encoding, including on high-resolution webcams.
    nonisolated static func attachment(from data: Data) -> Data? {
        let options = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                       kCGImageSourceCreateThumbnailWithTransform: true,
                       kCGImageSourceThumbnailMaxPixelSize: 1536] as CFDictionary
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options) else { return nil }
        for quality in [0.82, 0.65] {
            let bytes = NSMutableData()
            guard let output = CGImageDestinationCreateWithData(bytes, "public.jpeg" as CFString, 1, nil)
            else { return nil }
            CGImageDestinationAddImage(output, image, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
            if CGImageDestinationFinalize(output), bytes.length <= 2_250_000 { return bytes as Data }
        }
        return nil
    }

    private struct CameraSheet: View {
        @ObservedObject var camera: PeepCamera

        private var ready: Bool {
            if case .preview = camera.phase { return true }
            return false
        }

        var body: some View {
            VStack(spacing: 0) {
                ZStack {
                    Color.black
                    switch camera.phase {
                    case .starting:
                        ProgressView("Starting camera…").controlSize(.small)
                    case .unavailable(let message, let settings):
                        VStack(spacing: 12) {
                            Image(systemName: "video.slash").font(.title)
                            Text(message).multilineTextAlignment(.center).frame(maxWidth: 288)
                            if settings {
                                Button("Open Camera Settings") {
                                    camera.close()
                                    if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera") {
                                        NSWorkspace.shared.open(url)
                                    }
                                }
                            }
                        }
                    case .preview, .capturing:
                        if let device = camera.device {
                            CameraFeed(preview: device.preview)
                                .accessibilityLabel("Live camera preview")
                        }
                        if !ready { ProgressView() }
                    }
                }
                .environment(\.colorScheme, .dark)
                .frame(width: 416, height: 234)
                HStack {
                    Text("One photo").font(.callout).foregroundStyle(.secondary)
                    Spacer()
                    Button("Cancel") { camera.close() }.keyboardShortcut(.cancelAction)
                    Button { camera.takePhoto() } label: { Label("Capture", systemImage: "camera.fill") }
                        .buttonStyle(.borderedProminent)
                        .disabled(!ready)
                }
                .controlSize(.large)
                .padding(.horizontal, 16)
                .frame(height: 62)
            }
            .frame(width: 416, height: 296)
        }
    }
}

private struct CameraFeed: NSViewRepresentable {
    let preview: AVCaptureVideoPreviewLayer

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        view.layer = preview
        view.wantsLayer = true
        return view
    }

    func updateNSView(_ view: NSView, context: Context) {}
}

/// All AV session state and shutdown run in order, even if a window is closed during startRunning().
private final class PhotoCamera: NSObject, AVCapturePhotoCaptureDelegate, @unchecked Sendable {
    enum Event { case ready, photo(Data), failed(String) }

    private let queue = DispatchQueue(label: "OpenPeeP.Camera", qos: .userInitiated)
    private let session = AVCaptureSession()
    private let output = AVCapturePhotoOutput()
    private let deliver: @MainActor @Sendable (Event) -> Void
    private let closing = OSAllocatedUnfairLock(initialState: false)
    private var stopped = false
    private var jpeg: Data?
    let preview: AVCaptureVideoPreviewLayer

    init(deliver: @escaping @MainActor @Sendable (Event) -> Void) {
        self.deliver = deliver
        preview = AVCaptureVideoPreviewLayer(session: session)
        preview.videoGravity = .resizeAspect
        super.init()
    }

    func start() {
        queue.async { [self] in
            guard !stopped, !closing.withLock({ $0 }) else { return }
            guard let source = AVCaptureDevice.default(for: .video),
                  let input = try? AVCaptureDeviceInput(device: source), session.canAddInput(input) else {
                finish(.failed("No camera is available. Connect a camera and try again."))
                return
            }
            session.addInput(input)
            if session.canSetSessionPreset(.photo) { session.sessionPreset = .photo }
            guard session.canAddOutput(output) else {
                finish(.failed("This camera cannot take a still photo."))
                return
            }
            session.addOutput(output)
            guard output.availablePhotoCodecTypes.contains(.jpeg) else {
                finish(.failed("This camera does not support JPEG photos."))
                return
            }
            for name in [AVCaptureSession.runtimeErrorNotification, AVCaptureSession.wasInterruptedNotification] {
                NotificationCenter.default.addObserver(self, selector: #selector(interrupted(_:)), name: name, object: session)
            }
            NotificationCenter.default.addObserver(self, selector: #selector(interrupted(_:)),
                                                   name: AVCaptureDevice.wasDisconnectedNotification, object: source)
            guard !closing.withLock({ $0 }) else { return }
            session.startRunning()
            guard session.isRunning else {
                finish(.failed("The camera could not start. Close other camera apps and try again."))
                return
            }
            DispatchQueue.main.async { [deliver] in deliver(.ready) }
        }
    }

    @objc private func interrupted(_ notification: Notification) {
        queue.async { [self] in finish(.failed("The camera connection was interrupted. Reopen the camera to try again.")) }
    }

    func capture() {
        queue.async { [self] in
            guard !stopped, !closing.withLock({ $0 }), session.isRunning,
                  output.connection(with: .video)?.isActive == true else {
                finish(.failed("The camera is no longer available."))
                return
            }
            let options = AVCapturePhotoSettings(format: [AVVideoCodecKey: AVVideoCodecType.jpeg])
            output.capturePhoto(with: options, delegate: self)
            queue.asyncAfter(deadline: .now() + 10) { [weak self] in
                self?.finish(.failed("The camera did not respond. Reopen it and try again."))
            }
        }
    }

    func photoOutput(_ output: AVCapturePhotoOutput, didFinishProcessingPhoto photo: AVCapturePhoto,
                     error: Error?) {
        let data = error == nil ? photo.fileDataRepresentation() : nil
        queue.async { [self] in if !stopped { jpeg = data } }
    }

    func photoOutput(_ output: AVCapturePhotoOutput, didFinishCaptureFor resolvedSettings: AVCaptureResolvedPhotoSettings,
                     error: Error?) {
        queue.async { [self] in
            guard !stopped else { return }
            if error == nil, let jpeg, let attachment = PeepCamera.attachment(from: jpeg) {
                finish(.photo(attachment))
            } else {
                finish(.failed("The photo could not be captured. Reopen the camera and try again."))
            }
        }
    }

    private func finish(_ event: Event) {
        guard !stopped else { return }
        shutdown()
        DispatchQueue.main.async { [deliver] in deliver(event) }
    }

    func stop(completion: @escaping @MainActor @Sendable () -> Void) {
        closing.withLock { $0 = true }
        queue.async { [self] in
            shutdown()
            DispatchQueue.main.async { completion() }
        }
    }

    private func shutdown() {
        guard !stopped else { return }
        stopped = true
        NotificationCenter.default.removeObserver(self)
        if session.isRunning { session.stopRunning() }
        for output in session.outputs { session.removeOutput(output) }
        for input in session.inputs { session.removeInput(input) }
        jpeg = nil
    }
}
