import AppKit
import ScreenCaptureKit
@preconcurrency import Vision

/// The real application never receives an input event from this effect. Only our temporary
/// panels move. Capture is local, scoped to the current request and excludes OpenPeeP itself.
@MainActor
final class ScreenNinja {
    private var panels: [NinjaPanel] = []
    private var work: Task<Void, Never>?
    private var screenObserver: NSObjectProtocol?
    private var failure: ((String) -> Void)?
    var isActive: Bool { !panels.isEmpty }

    func slice(target: String? = nil, onError: @escaping (String) -> Void = { _ in }) {
        cancel()
        guard CGPreflightScreenCaptureAccess() || CGRequestScreenCaptureAccess() else {
            onError("Allow Screen Recording for OpenPeeP in System Settings, then try Screen Ninja again.")
            return
        }
        failure = onError
        let name = NinjaText.label(from: target)
        panels = NSScreen.screens.compactMap { screen in
            guard let display = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber
            else { return nil }
            let panel = NinjaPanel(screen: screen, displayID: display.uint32Value)
            panel.dismiss = { [weak self] in self?.cancel() }
            panel.picker.choose = { [weak self, weak panel] rect in
                guard let panel else { return }
                self?.cut(rect, on: panel)
            }
            return panel
        }
        guard !panels.isEmpty else { fail("No display is available."); return }
        screenObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in MainActor.assumeIsolated { self?.cancel() } }
        for panel in panels { panel.orderFrontRegardless() }
        (panels.first { $0.frame.contains(NSEvent.mouseLocation) } ?? panels[0]).makeKey()
        if name.isEmpty {
            choose()
        } else {
            work = Task { [weak self] in await self?.locate(name) }
        }
    }

    func cancel() {
        work?.cancel()
        work = nil
        if let screenObserver { NotificationCenter.default.removeObserver(screenObserver) }
        screenObserver = nil
        for panel in panels {
            panel.picker.stop()
            panel.orderOut(nil)
            panel.close()
        }
        panels.removeAll()
        failure = nil
    }

    private func fail(_ message: String) {
        let report = failure
        cancel()
        report?(message)
    }

    private func locate(_ name: String) async {
        var matches: [(NinjaPanel, CGRect)] = []
        // Inspect one display at a time. Never keep a full set of Retina screenshots in memory.
        for panel in panels {
            guard !Task.isCancelled else { return }
            let bounds = panel.picker.bounds
            guard let image = try? await screenshot(on: panel, area: bounds) else { continue }
            let boxes = (try? await NinjaText.find(name, in: image)) ?? []
            guard !Task.isCancelled else { return }
            for box in boxes {
                // Vision and this unflipped AppKit view both have a lower-left origin.
                let area = VNImageRectForNormalizedRect(box, Int(bounds.width), Int(bounds.height))
                    .insetBy(dx: -8, dy: -5).integral.intersection(bounds)
                if area.width >= 6, area.height >= 6 { matches.append((panel, area)) }
            }
        }
        guard !Task.isCancelled else { return }
        if matches.count == 1, let (panel, area) = matches.first {
            cut(area, on: panel)
        } else {
            // Ambiguous labels never select an arbitrary copy. Click a candidate, or draw any area.
            for (panel, area) in matches { panel.picker.candidates.append(area) }
            choose(missing: matches.isEmpty)
        }
    }

    private func choose(missing: Bool = false) {
        for panel in panels {
            panel.ignoresMouseEvents = false
            panel.picker.select(missing: missing)
        }
    }

    private func cut(_ area: CGRect, on panel: NinjaPanel) {
        work?.cancel()
        for other in panels {
            other.ignoresMouseEvents = true
            if other !== panel { other.orderOut(nil) }
        }
        panel.makeKey()
        panel.picker.waitForCut()
        work = Task { [weak self] in
            guard let self, !Task.isCancelled else { return }
            do {
                // Re-read just the selected pixels. The user may have taken time to pick a label.
                let image = try await self.screenshot(on: panel, area: area)
                guard !Task.isCancelled else { return }
                let reduced = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
                panel.picker.play(NinjaCut(image: image, area: area, reduced: reduced))
            } catch {
                guard !Task.isCancelled else { return }
                self.fail("Couldn’t read this display. Check Screen Recording access for OpenPeeP.")
            }
        }
    }

    private func screenshot(on panel: NinjaPanel, area: CGRect) async throws -> CGImage {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        try Task.checkCancellation()
        guard let display = content.displays.first(where: { $0.displayID == panel.displayID }) else {
            throw CocoaError(.fileReadNoSuchFile)
        }
        let own = content.applications.filter { $0.processID == ProcessInfo.processInfo.processIdentifier }
        let filter = SCContentFilter(display: display, excludingApplications: own, exceptingWindows: [])
        if #available(macOS 14.2, *) { filter.includeMenuBar = true }
        let config = SCStreamConfiguration()
        config.showsCursor = false
        // ScreenCaptureKit's source is top-left, display-local, in points even on a scaled display.
        config.sourceRect = CGRect(x: area.minX, y: panel.picker.bounds.height - area.maxY,
                                   width: area.width, height: area.height)
        config.width = Int((area.width * panel.scale).rounded())
        config.height = Int((area.height * panel.scale).rounded())
        return try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
    }
}

enum NinjaText {
    /// The shortcut has already consumed “slice” or “разрежь”. Keep the label's case and internal punctuation.
    static func label(from target: String?) -> String {
        let trim = CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: ".,!?…:«»„“”\""))
        var text = (target ?? "").trimmingCharacters(in: trim)
        text = text.replacingOccurrences(of: #"(?i)[,\s]+(?:please|пожалуйста)$"#,
                                         with: "", options: .regularExpression).trimmingCharacters(in: trim)
        let prefix = #"(?i)^(?:the\s+)?(?:(?:button|icon|label|text)(?:\s+(?:named|called))?|кнопку|иконку|значок|надпись|текст)\s+"#
        let suffix = #"(?i)^(?:the\s+)?(.+)\s+(?:button|icon|label)$"#
        if let match = text.range(of: prefix, options: .regularExpression) {
            text.removeSubrange(match)
        } else {
            text = text.replacingOccurrences(of: suffix, with: "$1", options: .regularExpression)
        }
        return text.trimmingCharacters(in: trim)
    }

    /// Runs on the cooperative pool. Matching a single word in a longer line selects just that word.
    static func find(_ name: String, in image: CGImage) async throws -> [CGRect] {
        guard !Task.isCancelled, !name.isEmpty else { return [] }
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false
        request.minimumTextHeight = 8 / Float(max(image.height, 1))
        if let supported = try? request.supportedRecognitionLanguages() {
            let languages = ["en-US", "ru-RU"].filter(supported.contains)
            if !languages.isEmpty { request.recognitionLanguages = languages }
        }
        let handler = VNImageRequestHandler(cgImage: image)
        return try await withTaskCancellationHandler {
            try handler.perform([request])
            var matches: [CGRect] = []
            for observation in request.results ?? [] {
                guard !Task.isCancelled else { return [] }
                guard let line = observation.topCandidates(1).first, line.confidence >= 0.4 else { continue }
                let text = line.string
                var start = text.startIndex
                while start < text.endIndex,
                      let range = text.range(of: name, options: [.caseInsensitive, .diacriticInsensitive],
                                             range: start..<text.endIndex), !range.isEmpty {
                    if let region = try? line.boundingBox(for: range) { matches.append(region.boundingBox) }
                    start = range.upperBound
                }
            }
            return matches
        } onCancel: { request.cancel() }
    }
}

@MainActor
private final class NinjaPanel: NSPanel {
    let displayID: CGDirectDisplayID
    let scale: CGFloat
    let picker: NinjaPicker
    var dismiss: (() -> Void)?
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    init(screen: NSScreen, displayID: CGDirectDisplayID) {
        self.displayID = displayID
        scale = screen.backingScaleFactor
        picker = NinjaPicker(frame: CGRect(origin: .zero, size: screen.frame.size))
        super.init(contentRect: screen.frame, styleMask: [.borderless, .nonactivatingPanel],
                   backing: .buffered, defer: false)
        isReleasedWhenClosed = false
        level = .popUpMenu
        backgroundColor = .clear
        isOpaque = false
        hasShadow = false
        hidesOnDeactivate = false
        ignoresMouseEvents = true
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        contentView = picker
        setFrame(screen.frame, display: true)
    }

    override func sendEvent(_ event: NSEvent) {
        if event.type == .keyDown, event.keyCode == 53 { dismiss?(); return }
        super.sendEvent(event)
    }

    override func cancelOperation(_ sender: Any?) { dismiss?() }
}

@MainActor
private final class NinjaPicker: NSView {
    var choose: ((CGRect) -> Void)?
    var candidates: [CGRect] = []
    private var instruction = "Finding the label…     Esc to cancel"
    private var picking = false
    private var origin: CGPoint?
    private var region: CGRect?
    private var cut: NinjaCut?
    private var started = 0.0
    private var timer: Timer?

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    func select(missing: Bool) {
        picking = true
        let message = candidates.isEmpty ? "Drag around an element" : "Click a match or drag around an element"
        instruction = (missing ? "No match. " : "") + message + "     Esc to cancel"
        window?.invalidateCursorRects(for: self)
        needsDisplay = true
    }

    func waitForCut() {
        picking = false
        instruction = ""
        window?.invalidateCursorRects(for: self)
        needsDisplay = true
    }

    func play(_ effect: NinjaCut) {
        cut = effect
        started = CACurrentMediaTime()
        needsDisplay = true
        let link = Timer(timeInterval: effect.reduced ? effect.duration : 1 / 60, repeats: true) { [weak self] timer in
            MainActor.assumeIsolated {
                guard let self, let cut = self.cut else { timer.invalidate(); return }
                if CACurrentMediaTime() - self.started >= cut.duration {
                    (self.window as? NinjaPanel)?.dismiss?()
                } else {
                    self.setNeedsDisplay(cut.redrawBounds)
                }
            }
        }
        timer = link
        RunLoop.main.add(link, forMode: .common)
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        cut = nil
        choose = nil
    }

    override func resetCursorRects() {
        if picking { addCursorRect(bounds, cursor: .crosshair) }
    }

    override func rightMouseDown(with event: NSEvent) { (window as? NinjaPanel)?.dismiss?() }

    override func mouseDown(with event: NSEvent) {
        guard picking else { return }
        origin = convert(event.locationInWindow, from: nil)
        region = nil
    }

    override func mouseDragged(with event: NSEvent) {
        guard picking, let origin else { return }
        let p = convert(event.locationInWindow, from: nil)
        region = CGRect(x: origin.x, y: origin.y, width: p.x - origin.x, height: p.y - origin.y)
            .standardized.integral.intersection(bounds)
        needsDisplay = true
    }

    override func mouseUp(with event: NSEvent) {
        guard picking, let origin else { return }
        mouseDragged(with: event)
        self.origin = nil
        if let region, region.width >= 6, region.height >= 6 {
            choose?(region)
        } else if let hit = candidates.first(where: { $0.contains(origin) }) {
            choose?(hit)
        }
    }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.clear(dirtyRect)
        if let cut {
            cut.draw(in: ctx, at: CACurrentMediaTime() - started)
            return
        }
        if picking {
            NSColor.black.withAlphaComponent(0.24).setFill()
            dirtyRect.fill()
            for rect in region.map({ [$0] }) ?? candidates where !rect.isEmpty {
                ctx.clear(rect)
                let path = NSBezierPath(roundedRect: rect.insetBy(dx: -1, dy: -1), xRadius: 4, yRadius: 4)
                NSColor.black.withAlphaComponent(0.42).setStroke()
                path.lineWidth = 3
                path.stroke()
                NSColor.white.setStroke()
                path.lineWidth = 1.5
                path.stroke()
            }
        }
        guard !instruction.isEmpty, origin == nil else { return }
        let hint = NSAttributedString(string: instruction, attributes: [
            .font: NSFont.systemFont(ofSize: 13, weight: .medium), .foregroundColor: NSColor.white
        ])
        let size = hint.size()
        let point = CGPoint(x: (bounds.width - size.width) / 2, y: 80)
        NSColor(white: 0.07, alpha: 0.94).setFill()
        NSBezierPath(roundedRect: CGRect(origin: point, size: size).insetBy(dx: -16, dy: -10),
                     xRadius: 18, yRadius: 18).fill()
        hint.draw(at: point)
    }
}
