import AppKit
import Carbon.HIToolbox

/// System-wide shortcuts through Carbon hot keys: they work without Accessibility access and are consumed,
/// so ⌘D does not also reach the app in front.
final class HotKeys {
    struct Combo: Equatable {
        let keyCode: UInt32
        let modifiers: UInt32
        let title: String

        static let controlSpace = Combo(keyCode: UInt32(kVK_Space), modifiers: UInt32(controlKey), title: "⌃Space")
        static let optionSpace = Combo(keyCode: UInt32(kVK_Space), modifiers: UInt32(optionKey), title: "⌥Space")
        static let commandShiftSpace = Combo(keyCode: UInt32(kVK_Space), modifiers: UInt32(cmdKey | shiftKey), title: "⇧⌘Space")
        static let commandD = Combo(keyCode: UInt32(kVK_ANSI_D), modifiers: UInt32(cmdKey), title: "⌘D")
        static let toggleChoices = [controlSpace, optionSpace, commandShiftSpace]
    }

    private static var handlers: [UInt32: () -> Void] = [:]
    private static var installed = false
    private var refs: [UInt32: EventHotKeyRef] = [:]

    init() {
        Self.installHandler()
    }

    private static func installHandler() {
        guard !installed else { return }
        installed = true
        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        InstallEventHandler(GetApplicationEventTarget(), { _, event, _ in
            var id = EventHotKeyID()
            GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil,
                              MemoryLayout<EventHotKeyID>.size, nil, &id)
            let handler = HotKeys.handlers[id.id]
            DispatchQueue.main.async { handler?() }
            return noErr
        }, 1, &spec, nil, nil)
    }

    @discardableResult
    func register(id: UInt32, combo: Combo, handler: @escaping () -> Void) -> Bool {
        unregister(id: id)
        var ref: EventHotKeyRef?
        let hotKeyID = EventHotKeyID(signature: OSType(0x4F44_5645), id: id)  // 'ODVE'
        let status = RegisterEventHotKey(combo.keyCode, combo.modifiers, hotKeyID, GetApplicationEventTarget(), 0, &ref)
        guard status == noErr, let ref else { return false }
        refs[id] = ref
        Self.handlers[id] = handler
        return true
    }

    func unregister(id: UInt32) {
        if let ref = refs.removeValue(forKey: id) { UnregisterEventHotKey(ref) }
        Self.handlers[id] = nil
    }
}

/// Esc pressed twice within a second stops the task (needs Input Monitoring / Accessibility for the global part).
final class DoubleEscape {
    private var last = Date.distantPast
    private var monitors: [Any] = []
    /// The harness's process: Esc it presses itself (leaving a text box in a drawing app) is not the user's stop.
    var harnessPid: Int64 = -1

    init(onDouble: @escaping () -> Void) {
        let check: (NSEvent) -> Void = { [weak self] event in
            guard event.keyCode == UInt16(kVK_Escape), let self else { return }
            if let source = event.cgEvent?.getIntegerValueField(.eventSourceUnixProcessID), source == self.harnessPid {
                return
            }
            let now = Date()
            if now.timeIntervalSince(self.last) < 1.0 {
                self.last = .distantPast
                onDouble()
            } else {
                self.last = now
            }
        }
        if let global = NSEvent.addGlobalMonitorForEvents(matching: .keyDown, handler: check) { monitors.append(global) }
        if let local = NSEvent.addLocalMonitorForEvents(matching: .keyDown, handler: { check($0); return $0 }) {
            monitors.append(local)
        }
    }
}
