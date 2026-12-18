import AppKit
import Speech
import SwiftUI

enum AssistMode: String, CaseIterable {
    case ask, show, act
    var title: String { self == .act ? "Do" : rawValue.capitalized }
    var icon: String { self == .ask ? "bubble.left" : self == .show ? "scope" : "cursorarrow" }
    var hint: String {
        switch self {
        case .ask: return "Question and attachments only"
        case .show: return "Share one screen image for guidance"
        case .act: return "Control this Mac · type /long for up to 8h"
        }
    }
}

enum PeepRole: String, CaseIterable {
    case general, diagrams, ux, prototype, forms, tables, design
    var fileHint: String? {
        switch self {
        case .diagrams: return "Create a diagram · SVG"
        case .tables: return "Create a table · CSV"
        case .design: return "Build a block model · OBJ"
        default: return nil
        }
    }
    var title: String {
        switch self {
        case .general: return "General"
        case .diagrams: return "Diagram designer"
        case .ux: return "UX / UI reviewer"
        case .prototype: return "Prototype tester"
        case .forms: return "Form helper"
        case .tables: return "Spreadsheet assistant"
        case .design: return "Drawing & 3D"
        }
    }
}

enum InstantCommand: Equatable {
    case mode(AssistMode), role(PeepRole), think, search(String, Bool), library, note(String)
    case camera, file, scan, save, exportFile, useAnswer, clear, removeReference, slice(String?), edit, expand, close
}

struct VoiceLanguage {
    let code: String
    let label: String
    static let available: [VoiceLanguage] = {
        var languages = Set(SFSpeechRecognizer.supportedLocales().map { $0.identifier.replacingOccurrences(of: "_", with: "-") })
        languages.formUnion(["en-US", "ru-RU"])
        return languages.map { code in
            VoiceLanguage(code: code, label: Locale(identifier: code).localizedString(forIdentifier: code) ?? code)
        }.sorted { $0.label.localizedStandardCompare($1.label) == .orderedAscending }
    }()
}

/// Parse complete requests only. Partial transcripts and text inside reference materials never trigger these tools.
enum PeepShortcuts {
    static func addressed(_ words: String, name: String) -> String? {
        let cleaned = words.trimmingCharacters(in: .whitespacesAndNewlines)
        let names = ["peep", "pip", "пип"].contains(name.lowercased()) ? ["peep", "pip", "пип", "openpeep"] : [name]
        let options = names.map { NSRegularExpression.escapedPattern(for: $0) }.joined(separator: "|")
        guard let range = cleaned.range(of: #"(?i)^(?:(?:hey|эй|ok|okay|привет)[, ]+)?(?:"# + options + #")[\s,:.!—-]+"#,
                                        options: .regularExpression) else { return nil }
        return String(cleaned[range.upperBound...]).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func stop(_ text: String) -> Bool {
        ["stop", "cancel", "стоп", "остановись", "отмена", "стоп пип", "стой", "basta", "fermati", "arrête",
         "detente", "stopp", "停止", "止めて"].contains(text.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: " .!?。")))
    }

    static func longTask(_ text: String) -> String? {
        guard text.lowercased().hasPrefix("/long ") else { return nil }
        let task = text.dropFirst(6).trimmingCharacters(in: .whitespacesAndNewlines)
        return task.isEmpty ? nil : task
    }

    static func route(_ text: String) -> (AssistMode, String)? {
        let options: [(AssistMode, String)] = [
            (.act, #"^(/do|do:|сделай:|возьми управление|take control|prendi il controllo|toma el control|prends le contrôle)"#),
            (.show, #"^(/show|show:|покажи на экране|посмотри на экран|look at my screen|show on screen|guarda lo schermo|mira mi pantalla)"#),
            (.ask, #"^(/ask|ask:|ответь:|только объясни|just explain)"#)
        ]
        for (mode, regex) in options {
            if let r = text.range(of: "(?i)" + regex + #"[\s,:—-]+"#, options: .regularExpression),
               r.upperBound != text.endIndex {
                return (mode, String(text[r.upperBound...]))
            }
        }
        return nil
    }

    static func parse(_ text: String) -> InstantCommand? {
        let original = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let clean = original.trimmingCharacters(in: CharacterSet(charactersIn: " .!?。"))
        switch clean.lowercased() {
        case "my notes", "show my peep notes", "мои заметки", "покажи мои заметки", "/notes": return .library
        case "new peep note", "новая заметка пип", "/note": return .note("")
        case "open peep camera", "take a photo", "сделай фото", "открой камеру", "/camera": return .camera
        case "screen ninja", "ниндзя", "режим ниндзя", "/slice": return .slice(nil)
        case "/web": return .search("", false)
        case "/images": return .search("", true)
        default: break
        }
        let rules: [(String, (String) -> InstantCommand)] = [
            (#"^(/note|save (?:a )?note|note to self|запиши в заметки|сохрани (?:в )?заметку|добавь (?:в )?заметки|запомни в заметках|salva nota|guarda una nota|prends une note)"#, { .note($0) }),
            (#"^(/images|(?:show me |find |search (?:for )?)?(?:images|pictures|photos) (?:of|for)|(?:найди|покажи|поищи)(?: мне)? (?:картинки|картинку|фото|изображения|изображение|фотографии)(?: с)?|(?:cerca|mostra) (?:foto|immagini) (?:di|del)|(?:busca|muestra) (?:imágenes|fotos) de|(?:cherche|montre) des images de|bilder von|画像検索|搜索图片)"#, { .search($0, true) }),
            (#"^(/web|search the web for|search (?:online )?for|web search|look up|найди в (?:вебе|интернете|сети)|поищи в интернете|загугли|cerca (?:sul web|online)|busca en internet|cherche sur internet|suche im web|网页搜索)"#, { .search($0, false) }),
            (#"^(/slice|slice|screen ninja slice|разрежь|рассеки|разруби)"#, { .slice($0) })
        ]
        for (pattern, make) in rules {
            guard let match = original.range(of: "(?i)" + pattern + #"[\s:,：]+"#, options: .regularExpression) else { continue }
            let rest = String(original[match.upperBound...]).trimmingCharacters(in: .whitespacesAndNewlines)
            if !rest.isEmpty { return make(rest) }
        }
        return nil
    }
}

struct InstantControls: View {
    @ObservedObject var state: AppState
    var action: (InstantCommand) -> Void
    var renderingSnapshot = false
    private var accent: Color { PipTheme.current.accent }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 4) {
                ForEach(AssistMode.allCases, id: \.self) { mode in
                    Button { action(.mode(mode)) } label: {
                        Label(mode.title, systemImage: mode.icon)
                            .padding(.horizontal, 9).frame(height: 26)
                            .background(Capsule().fill(state.mode == mode ? Color.white.opacity(0.17) : .clear))
                    }
                    .help(mode.hint)
                    .disabled(state.photoData != nil && mode != .ask || state.busy)
                }
                Spacer()
                tool("brain", "Ask or Show uses a second Claude call to check the answer. Do uses the selected step-up model.", .think, active: state.think)
                tool("xmark", "Collapse controls", .close)
            }
            if state.photoData != nil || !state.reference.isEmpty {
                HStack(spacing: 8) {
                    if let image = state.photoPreview {
                        Image(nsImage: image).resizable().scaledToFill().frame(width: 50, height: 46)
                            .clipShape(RoundedRectangle(cornerRadius: 7))
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text(state.photoData == nil ? "Reference" : "Photo attached").fontWeight(.semibold)
                        Text(state.reference.isEmpty ? "Sent to \(state.brain) when you ask" : state.reference)
                            .lineLimit(2).foregroundStyle(.secondary)
                    }
                    Spacer()
                    if state.photoData != nil {
                        Button("Scan") { action(.scan) }.foregroundStyle(accent)
                            .help("Read text on this Mac without sending the photo")
                    }
                    tool("bookmark", "Save reference in notes", .save)
                    tool("xmark.circle", "Remove reference", .removeReference)
                }
            }
            if !state.reply.isEmpty {
                Divider()
                if let file = state.artifact {
                    PeepArtifactView(artifact: file)
                    HStack {
                        Text(file.summary).foregroundStyle(.secondary)
                        Spacer()
                        Button("Export " + file.ext.uppercased()) { action(.exportFile) }
                            .foregroundStyle(accent)
                    }
                } else {
                    ScrollView {
                        Text(state.reply).font(.system(size: 14)).lineSpacing(3)
                            .frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    }
                    .frame(height: min(185, max(48, CGFloat(state.reply.count / 40 + state.reply.components(separatedBy: "\n").count) * 21)))
                }
                HStack(spacing: 13) {
                    Button("Copy") {
                        NSPasteboard.general.clearContents()
                        let value = state.artifact.map { String(decoding: $0.data, as: UTF8.self) } ?? state.reply
                        NSPasteboard.general.setString(value, forType: .string)
                    }
                    Button("Save") { action(.save) }
                    Button("Use in task") { action(.useAnswer) }.foregroundStyle(accent)
                    Spacer()
                    Button("Clear") { action(.clear) }
                }
            }
            Divider()
            HStack(spacing: 11) {
                if renderingSnapshot {
                    // ImageRenderer cannot render an AppKit pop-up menu.
                    HStack(spacing: 5) {
                        Label(state.role.title, systemImage: "person.crop.circle")
                        Image(systemName: "chevron.down").font(.caption2)
                    }
                } else {
                    Menu {
                        ForEach(PeepRole.allCases, id: \.self) { role in
                            Button { action(.role(role)) } label: {
                                if role == state.role { Label(role.title, systemImage: "checkmark") }
                                else { Text(role.title) }
                            }
                        }
                    } label: { Label(state.role.title, systemImage: "person.crop.circle").lineLimit(1) }
                    .menuStyle(.borderlessButton).frame(maxWidth: .infinity, alignment: .leading)
                }
                Spacer()
                tool("globe", "Web search", .search("", false))
                tool("photo.on.rectangle", "Find images", .search("", true))
                tool("camera", "Take a photo", .camera)
                tool("paperclip", "Choose an image", .file)
                tool("book.closed", "Saved notes and pictures", .library)
                if PipTheme.current == .ninja { tool("scissors", "Slice a screen region", .slice(nil)) }
            }
            Text((state.think ? (state.mode == .act ? "Think · " : "Two model calls · ") : "") + (state.inputMode == .voice && state.mode != .act ? "Say “\(AssistantName.current), …” · " : "") + (state.mode == .ask ? state.role.fileHint ?? state.mode.hint : state.mode.hint))
                .font(.system(size: 11)).foregroundStyle(.secondary)
        }
        .buttonStyle(.plain)
        .font(.system(size: 12, weight: .medium))
        .foregroundStyle(Color.white)
        .environment(\.colorScheme, .dark)
        .padding(13).frame(width: 366)
        .background(RoundedRectangle(cornerRadius: 19).fill(Color(white: 0.105, opacity: 0.98)))
        .overlay(RoundedRectangle(cornerRadius: 19).strokeBorder(.white.opacity(0.15), lineWidth: 0.7))
        .shadow(color: .black.opacity(0.24), radius: 8, y: 3)
    }

    private func tool(_ symbol: String, _ tip: String, _ command: InstantCommand, active: Bool = false) -> some View {
        Button { action(command) } label: {
            Image(systemName: symbol).frame(width: 18, height: 20)
                .foregroundStyle(active ? accent : .white).contentShape(Rectangle())
        }.help(tip).accessibilityLabel(tip)
    }
}

struct QuestionCard: View {
    @ObservedObject var state: AppState
    var submit: (String) -> Void
    var stop: () -> Void
    @State private var response = ""
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Label("Waiting for your answer", systemImage: "bubble.left").font(.caption).foregroundStyle(.secondary)
            Text(state.questionText).font(.system(size: 14, weight: .medium)).fixedSize(horizontal: false, vertical: true)
            HStack {
                TextField("Type an answer or say “\(AssistantName.current), …”", text: $response).onSubmit(send)
                Button("Reply", action: send).disabled(response.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                Button("Stop", action: stop)
            }
        }
        .padding(14).frame(width: 370)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 18))
    }
    private func send() {
        let answer = response.trimmingCharacters(in: .whitespacesAndNewlines)
        if !answer.isEmpty { submit(answer) }
    }
}
