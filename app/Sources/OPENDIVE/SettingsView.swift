import AppKit
import SwiftUI

struct ModelOption: Identifiable, Equatable {
    let id: String
    let label: String
    let note: String

    static let claude: [ModelOption] = [
        ModelOption(id: "claude-opus-5-5", label: "Opus 5.5", note: "$4 / $20 per 1M tokens. Fastest adds fast mode."),
        ModelOption(id: "claude-sonnet-5-5", label: "Sonnet 5.5", note: "$2 / $10 per 1M tokens. No fast mode."),
        ModelOption(id: "claude-haiku-5-5", label: "Haiku 5.5", note: "$0.10 / $0.50 per 1M tokens. No fast mode."),
        ModelOption(id: "claude-fable-5-2", label: "Fable 5.2", note: "$8 / $40 per 1M tokens. Most capable."),
    ]
}

/// One planner preset as the harness describes it (keys never leave the harness; only `hasKey`).
struct BrainInfo: Identifiable, Equatable {
    let id: String
    let label: String
    var model: String
    var hasKey: Bool
    let needsKey: Bool
    let keyURL: String?
    let note: String
    var models: [ModelOption] = []

    static let defaults: [BrainInfo] = [
        BrainInfo(id: "claude", label: "Claude (Anthropic)", model: "claude-opus-5-5", hasKey: false, needsKey: false,
                  keyURL: "https://platform.claude.com",
                  note: "Paid API. Best understanding. A key here, or “ant auth login” in a terminal.",
                  models: ModelOption.claude),
        BrainInfo(id: "cerebras", label: "Cerebras · Qwen3.8-27B", model: "qwen-3.8-27b", hasKey: false, needsKey: true,
                  keyURL: "https://cloud.cerebras.ai",
                  note: "Paid: $0.99 / $1.49 per million tokens. $5 trial credit for 30 days (needs a payment method)."),
        BrainInfo(id: "openai", label: "OpenAI · GPT-6 Luna", model: "gpt-6-luna", hasKey: false, needsKey: true,
                  keyURL: "https://platform.openai.com/api-keys",
                  note: "Paid: $0.10 / $0.50 per million tokens. OpenAI's fastest model; reasoning off for speed."),
        BrainInfo(id: "deepseek", label: "DeepSeek · V4.1 Flash", model: "deepseek-flash", hasKey: false, needsKey: true,
                  keyURL: "https://platform.deepseek.com/api_keys",
                  note: "Paid: $0.15 / $0.60 per million tokens off-peak. V4.1-Flash-1214; thinking off for speed."),
        BrainInfo(id: "ollama", label: "Local · Ollama", model: "llama3.2", hasKey: false, needsKey: false,
                  keyURL: "https://ollama.com", note: "Free, runs on this Mac. Slower and much less capable."),
    ]
}

struct BrainCheck: Equatable {
    var ok: Bool?
    var detail: String
}

struct SettingsActions {
    var useBrain: (_ id: String, _ model: String, _ key: String?) -> Void
    var checkBrain: (_ id: String, _ model: String, _ key: String?) -> Void
    var setSpeeds: (_ model: String, _ action: String) -> Void
    var setEscalate: (_ model: String) -> Void
    var setInstant: (_ on: Bool) -> Void
    var setDexter: (_ url: String) -> Void
    var setVoice: (_ locale: String?, _ speak: Bool) -> Void
    var setShortcut: (_ title: String) -> Void
    var setLiveKey: (_ key: String) -> Void
    var setLive: (_ on: Bool) -> Void
}

struct SettingsView: View {
    @ObservedObject var state: AppState
    var actions: SettingsActions
    @State private var selected = ""
    @State private var model = ""
    @State private var key = ""
    @State private var dexter = ""
    @State private var liveKey = ""
    @State private var loaded = false
    @State private var customModel = false
    @AppStorage("earlyVoiceActions") private var earlyVoiceActions = false
    @AppStorage("questionChime") private var questionChime = true
    @AppStorage(PipTheme.key) private var pipTheme = PipTheme.classic.rawValue
    @AppStorage(AssistantName.key) private var assistantName = AssistantName.standard
    private static let custom = "__custom__"

    private var info: BrainInfo? { state.brains.first { $0.id == selected } }

    var body: some View {
        Form {
            Section {
                Picker("Brain", selection: $selected) {
                    ForEach(state.brains) { brain in
                        HStack(spacing: 6) {
                            Text(brain.label)
                            if brain.id == state.brain {
                                Text("in use").font(.caption).foregroundStyle(.secondary)
                            }
                        }
                        .tag(brain.id)
                    }
                }
                .pickerStyle(.radioGroup)
                .onChange(of: selected) { _, id in
                    model = state.brains.first { $0.id == id }?.model ?? ""
                    customModel = !(state.brains.first { $0.id == id }?.models.contains { $0.id == model } ?? true)
                    key = ""
                }
                if let info {
                    Text(info.note).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    if info.models.isEmpty {
                        TextField("Model", text: $model)
                    } else {
                        Picker("Model", selection: Binding(
                            get: { customModel ? Self.custom : model },
                            set: { picked in
                                customModel = picked == Self.custom
                                if !customModel { model = picked }
                            })) {
                            ForEach(info.models) { option in Text(option.label).tag(option.id) }
                            Divider()
                            Text("Custom model id…").tag(Self.custom)
                        }
                        if customModel {
                            TextField("Model id", text: $model, prompt: Text("e.g. claude-opus-5"))
                        } else if let option = info.models.first(where: { $0.id == model }) {
                            Text(option.note).font(.callout).foregroundStyle(.secondary)
                        }
                    }
                    if info.id != "ollama" {
                        SecureField(info.hasKey ? "Key saved in Keychain — type to replace" : "API key", text: $key)
                        if let url = info.keyURL.flatMap(URL.init(string:)) {
                            Link(info.id == "claude" ? "Get a key at platform.claude.com" : "Get a key at cloud.cerebras.ai",
                                 destination: url)
                                .font(.callout)
                        }
                    }
                    HStack {
                        Button("Use this brain") {
                            actions.useBrain(info.id, model, key.isEmpty ? nil : key)
                            key = ""
                        }
                        .keyboardShortcut(.defaultAction)
                        .disabled(info.needsKey && !info.hasKey && key.isEmpty)
                        Button("Check") { actions.checkBrain(info.id, model, key.isEmpty ? nil : key) }
                        Spacer()
                        checkLabel(for: info.id)
                    }
                }
                if !state.escalateOptions.isEmpty {
                    Picker("For hard steps", selection: Binding(get: { state.escalateModel }, set: {
                        state.escalateModel = $0
                        actions.setEscalate($0)
                    })) {
                        ForEach(state.escalateOptions) { option in Text(option.label).tag(option.id) }
                    }
                    .pickerStyle(.segmented)
                    if let option = state.escalateOptions.first(where: { $0.id == state.escalateModel }) {
                        Text(option.note).font(.callout).foregroundStyle(.secondary)
                    }
                }
            } header: {
                Text("Brain — understands the request, plans, answers")
            } footer: {
                Text("Memory belongs to OPENDIVE, not to the model: switching brains keeps the session and ~/.opendive/memory.md.")
                    .font(.caption).foregroundStyle(.secondary)
            }

            Section("Speed") {
                Picker("Model speed", selection: Binding(get: { state.modelSpeed }, set: {
                    state.modelSpeed = $0
                    actions.setSpeeds($0, state.actionSpeed)
                })) {
                    Text("Default").tag("default")
                    Text("Fastest").tag("fastest")
                }
                .pickerStyle(.segmented)
                Picker("Action speed", selection: Binding(get: { state.actionSpeed }, set: {
                    state.actionSpeed = $0
                    actions.setSpeeds(state.modelSpeed, $0)
                })) {
                    Text("Deliberate").tag("deliberate")
                    Text("Balanced").tag("balanced")
                    Text("Fast").tag("fast")
                }
                .pickerStyle(.segmented)
                Toggle("Start from half a sentence", isOn: Binding(get: { state.instant }, set: {
                    state.instant = $0
                    actions.setInstant($0)
                }))
                Text("A local model opens Spotlight, an app or a tab while you are still talking, before the cloud answers. "
                     + "It shares the graphics chip with the screen capture and the hand, so other steps can get slower.")
                    .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }

            Section {
                HStack {
                    TextField("Dexter-1 server", text: $dexter, prompt: Text("ws://127.0.0.1:8765/ws"))
                    Button("Apply") { actions.setDexter(dexter) }
                }
                Text("Status: \(state.vlaStatus)").font(.callout).foregroundStyle(.secondary)
            } header: {
                Text("Hands — Dexter-1 VLA")
            } footer: {
                Text("Empty = fast paths only. On this Mac: `uv run opendive dexter-server`. A 4090 box is ~5x faster.")
                    .font(.caption).foregroundStyle(.secondary)
            }

            Section {
                Toggle("Live mode", isOn: Binding(get: { state.live }, set: { actions.setLive($0) }))
                    .disabled(!state.liveHasKey && !state.live)
                HStack {
                    SecureField(state.liveHasKey ? "Key saved in Keychain — type to replace" : "Gemini API key",
                                text: $liveKey)
                    Button("Save") {
                        actions.setLiveKey(liveKey)
                        liveKey = ""
                    }
                    .disabled(liveKey.trimmingCharacters(in: .whitespaces).isEmpty)
                }
                if !state.liveDetail.isEmpty {
                    Text("Status: \(state.liveDetail)").font(.callout).foregroundStyle(.secondary)
                }
            } header: {
                Text("Live mode — Gemini Live")
            } footer: {
                Text("One realtime model hears you, watches the screen (up to one frame a second, only when it changes) and acts while it talks. Your voice and screen frames go to Google while it is on. Key from aistudio.google.com.")
                    .font(.caption).foregroundStyle(.secondary)
            }

            Section {
                TextField("Name", text: $assistantName, prompt: Text(AssistantName.standard))
                Picker("Look", selection: $pipTheme) {
                    ForEach(PipTheme.allCases) { theme in Text(theme.title).tag(theme.rawValue) }
                }
            } header: {
                Text(AssistantName.clean(assistantName))
            } footer: {
                Text("Say the name when other people are around, so it knows you mean it.")
                    .font(.caption).foregroundStyle(.secondary)
            }

            Section("Voice and shortcut") {
                Picker("Voice language", selection: Binding(get: { state.voiceLocale ?? "" }, set: {
                    state.voiceLocale = $0.isEmpty ? nil : $0
                    actions.setVoice(state.voiceLocale, state.speakReplies)
                })) {
                    Text("System").tag("")
                    ForEach(VoiceLanguage.available, id: \.code) { language in
                        Text(language.label).tag(language.code)
                    }
                }
                Toggle("Speak replies", isOn: Binding(get: { state.speakReplies }, set: {
                    state.speakReplies = $0
                    actions.setVoice(state.voiceLocale, $0)
                }))
                Toggle("Play a sound when Peep needs an answer", isOn: $questionChime)
                Toggle("Start simple actions while I speak in Do mode", isOn: $earlyVoiceActions)
                Text("Early actions can run before you finish the sentence. Keep this off in shared spaces.")
                    .font(.caption).foregroundStyle(.secondary)
                Picker("Show / hide", selection: Binding(get: { state.shortcut }, set: {
                    state.shortcut = $0
                    actions.setShortcut($0)
                })) {
                    ForEach(HotKeys.Combo.toggleChoices, id: \.title) { Text($0.title).tag($0.title) }
                }
            }
        }
        .formStyle(.grouped)
        .frame(minWidth: 520, maxWidth: .infinity, maxHeight: .infinity)
        .onAppear(perform: load)
        .onChange(of: state.brains) { _, _ in if !loaded { load() } }
    }

    private func load() {
        selected = state.brain
        model = state.brains.first { $0.id == state.brain }?.model ?? ""
        customModel = !(state.brains.first { $0.id == state.brain }?.models.contains { $0.id == model } ?? true)
        dexter = state.dexterURL
        loaded = !state.brains.isEmpty
    }

    @ViewBuilder
    private func checkLabel(for id: String) -> some View {
        if let check = state.brainChecks[id] {
            HStack(spacing: 4) {
                switch check.ok {
                case .some(true): Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                case .some(false): Image(systemName: "xmark.octagon.fill").foregroundStyle(.red)
                case .none: ProgressView().controlSize(.small)
                }
                Text(check.detail).font(.callout).lineLimit(2)
            }
        }
    }
}

@MainActor
final class SettingsWindow {
    private var window: NSWindow?
    private let state: AppState
    private let actions: SettingsActions

    init(state: AppState, actions: SettingsActions) {
        self.state = state
        self.actions = actions
    }

    func show() {
        if window == nil {
            let host = NSHostingController(rootView: SettingsView(state: state, actions: actions))
            host.sizingOptions = []  // the window keeps the height set below; the form scrolls inside it
            let window = NSWindow(contentViewController: host)
            window.title = "OPENDIVE Settings"
            window.styleMask = [.titled, .closable, .miniaturizable, .resizable]
            window.isReleasedWhenClosed = false
            window.contentMinSize = NSSize(width: 520, height: 320)
            window.setContentSize(NSSize(width: 520, height: 760))
            self.window = window
        }
        if let window, let visible = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame {
            // never taller than the space between the menu bar and the Dock
            var frame = window.frame
            frame.size.height = min(frame.height, visible.height - 24)
            frame.origin.x = visible.midX - frame.width / 2
            frame.origin.y = visible.maxY - frame.height - 12
            window.setFrame(frame, display: false)
        }
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }
}
