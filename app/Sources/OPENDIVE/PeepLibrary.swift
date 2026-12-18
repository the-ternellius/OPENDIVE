import AppKit
import SwiftUI
import UniformTypeIdentifiers

private final class PeepReadingPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

private enum PeepLibraryFilter: String, CaseIterable {
    case all = "Everything", text = "Notes", images = "Photos", links = "Links"

    func includes(_ item: PeepLibraryItem) -> Bool {
        switch self {
        case .all: true
        case .text: item.thumbnail == nil && item.source == nil
        case .images: item.thumbnail != nil
        case .links: item.source != nil
        }
    }
}

@MainActor
private final class PeepDraft: ObservableObject, Identifiable {
    let id = UUID()
    let item: PeepLibraryItem?
    let source: URL?
    let credit: String
    let original: String
    @Published var text: String
    @Published var image: Data?
    @Published var importing = false

    init(text: String, image: Data? = nil, source: URL? = nil, credit: String = "", item: PeepLibraryItem? = nil) {
        self.item = item
        self.original = item?.text ?? (source == nil ? "" : text)
        self.text = text
        self.image = image
        self.source = source
        self.credit = credit
    }

    var dirty: Bool { original != text || (image != nil && item == nil && source == nil) }
    var empty: Bool { text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && image == nil && source == nil }

    var reference: String {
        [text, credit, source?.absoluteString ?? ""].filter { !$0.isEmpty }.joined(separator: "\n")
    }
}

/// Keep user-initiated web queries separate from the local note filter and from model requests.
@MainActor
final class PeepLibrary: NSObject, ObservableObject, NSWindowDelegate {
    var onUse: ((String, Data?) -> Void)?
    private let store: PeepLibraryStore
    private var panel: NSPanel?
    private var searchTask: Task<Void, Never>?
    private var noticeTask: Task<Void, Never>?
    private var openGeneration = UUID()

    @Published fileprivate var section: PeepLibrarySection = .saved
    @Published fileprivate var searchText = ""
    @Published fileprivate var localFilter = ""
    @Published fileprivate var filter: PeepLibraryFilter = .all
    @Published fileprivate var loading = false
    @Published fileprivate var request: PeepSearchRequest?
    @Published fileprivate var recent: [PeepSearchRequest] = []
    @Published fileprivate var hits: [PeepSearchHit] = []
    @Published fileprivate var entries: [PeepLibraryItem] = []
    @Published fileprivate var draft: PeepDraft?
    @Published fileprivate var failure: String?
    @Published fileprivate var notice: String?
    @Published fileprivate var focusRequest = UUID()

    override init() {
        store = PeepLibraryStore()
        super.init()
    }

    func showLibrary() {
        present { self.select(.saved) }
    }

    func showSearch(_ query: String = "", images: Bool = false) {
        present {
            self.select(images ? .images : .web)
            self.searchText = query
            if !self.trimmedQuery.isEmpty { self.search() }
        }
    }

    func newNote(_ text: String = "", imageData: Data? = nil) {
        present {
            self.select(.saved)
            do {
                let image = try imageData.map { try PeepLibraryPhoto.jpeg($0) }
                self.draft = PeepDraft(text: text, image: image)
            } catch { self.warning(error) }
        }
    }

    @discardableResult
    func saveNote(_ text: String, imageData: Data? = nil, source: URL? = nil) -> Bool {
        do {
            try store.insert(text, photo: imageData, source: source)
            if panel?.isVisible == true && section == .saved { reload() }
            return true
        } catch {
            if panel?.isVisible == true { warning(error) }
            return false
        }
    }

    private func present(_ update: @escaping () -> Void) {
        openGeneration = UUID()
        let window: NSPanel
        if let panel {
            window = panel
        } else {
            // A nonactivating panel can accept text without making OpenPeeP the foreground app.
            let p = PeepReadingPanel(contentRect: NSRect(x: 0, y: 0, width: 680, height: 535),
                                     styleMask: [.titled, .closable, .resizable, .nonactivatingPanel],
                                     backing: .buffered, defer: false)
            p.title = "OpenPeeP"
            p.titlebarAppearsTransparent = true
            p.isReleasedWhenClosed = false
            p.hidesOnDeactivate = false
            p.level = .floating
            p.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
            p.sharingType = .none
            p.contentMinSize = NSSize(width: 560, height: 440)
            p.delegate = self
            p.contentView = NSHostingView(rootView: PeepShelfView(library: self))
            p.setContentSize(NSSize(width: 680, height: 535))
            p.center()
            window = p
            panel = p
        }
        window.alphaValue = 1
        window.ignoresMouseEvents = false
        window.makeKeyAndOrderFront(nil)
        if draft?.dirty == true {
            confirm("Discard your changes?", detail: "Your unsaved changes will be lost.", button: "Discard") {
                self.draft = nil
                update()
            }
        } else {
            draft = nil
            update()
        }
    }

    func hide() {
        guard let panel else { return }
        // Freeze the current view until the fade finishes. Clearing it here would
        // briefly show an empty library or the search history behind the editor.
        searchTask?.cancel()
        noticeTask?.cancel()
        panel.ignoresMouseEvents = true
        let generation = UUID()
        openGeneration = generation
        NSAnimationContext.runAnimationGroup { context in
            context.duration = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.11
            panel.animator().alphaValue = 0
        } completionHandler: { [weak self, weak panel] in
            Task { @MainActor in
                guard let self, self.openGeneration == generation, let panel else { return }
                panel.orderOut(nil)
                panel.contentView = nil
                panel.delegate = nil
                self.panel = nil
                self.cancelSearch()
                self.notice = nil
                self.entries = []
                if self.draft?.dirty != true { self.draft = nil }
            }
        }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        leaveDraft { self.hide() }
        return false
    }

    fileprivate func back() {
        if draft != nil { leaveDraft {} }
        else if loading { cancelSearch() }
        else { hide() }
    }

    private func leaveDraft(_ action: @escaping () -> Void) {
        let finish = { self.draft = nil; self.focusRequest = UUID(); action() }
        if draft?.dirty == true {
            confirm("Discard your changes?", detail: "Your unsaved changes will be lost.", button: "Discard", action: finish)
        } else { finish() }
    }

    private func confirm(_ title: String, detail: String, button: String, action: @escaping () -> Void) {
        guard let panel, panel.attachedSheet == nil else { return }
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = detail
        alert.addButton(withTitle: "Cancel")
        alert.addButton(withTitle: button).hasDestructiveAction = true
        alert.beginSheetModal(for: panel) { response in
            if response == .alertSecondButtonReturn { action() }
        }
    }

    fileprivate var trimmedQuery: String { searchText.trimmingCharacters(in: .whitespacesAndNewlines) }

    fileprivate func select(_ newValue: PeepLibrarySection) {
        cancelSearch()
        section = newValue
        notice = nil
        if newValue == .saved {
            localFilter = ""
            filter = .all
            reload()
        }
        focusRequest = UUID()
    }

    fileprivate func cancelSearch() {
        searchTask?.cancel()
        searchTask = nil
        loading = false
        request = nil
        hits = []
        failure = nil
    }

    fileprivate func search() {
        guard section != .saved else { return }
        cancelSearch()
        let query = trimmedQuery
        guard !query.isEmpty else { return }
        guard query.count <= 256, query.utf8.count <= 1024 else {
            failure = "Shorten your search to 256 characters or fewer."
            return
        }
        let current = PeepSearchRequest(section: section, query: query)
        recent.removeAll { $0.section == section && $0.query.caseInsensitiveCompare(query) == .orderedSame }
        recent.insert(current, at: 0)
        recent = Array(recent.prefix(8))
        loading = true
        request = current
        guard section != .web else { return } // The private web view handles navigation and cancellation.
        searchTask = Task { [weak self] in
            do {
                let results = try await PeepSearchClient.results(for: current)
                guard !Task.isCancelled, self?.request?.id == current.id else { return }
                self?.hits = results
            } catch {
                guard !Task.isCancelled, self?.request?.id == current.id else { return }
                self?.failure = (error as? PeepLibraryError ?? .unavailable).localizedDescription
            }
            self?.loading = false
        }
    }

    fileprivate func openLink(_ url: URL) {
        guard let url = PeepLibraryURL.checked(url), NSWorkspace.shared.open(url) else {
            warning(PeepLibraryError.badURL)
            return
        }
    }

    fileprivate func inspect(_ hit: PeepSearchHit, data: Data? = nil) {
        let body = hit.picture == nil ? [hit.title, hit.summary].filter { !$0.isEmpty }.joined(separator: "\n\n") : hit.title
        draft = PeepDraft(text: body, image: data, source: hit.source, credit: hit.picture == nil ? "" : hit.summary)
    }

    fileprivate func inspect(_ item: PeepLibraryItem) {
        do {
            draft = PeepDraft(text: item.text, image: try store.image(item.id),
                              source: item.source, credit: item.credit, item: item)
        } catch { warning(error) }
    }

    fileprivate func attach(_ draft: PeepDraft) {
        guard let panel else { return }
        let chooser = NSOpenPanel()
        chooser.canChooseDirectories = false
        chooser.allowsMultipleSelection = false
        chooser.allowedContentTypes = [.png, .jpeg, .heic, .heif, .gif, .webP]
        chooser.beginSheetModal(for: panel) { [weak self, weak draft] response in
            guard response == .OK, let url = chooser.url, let draft else { return }
            draft.importing = true
            Task {
                defer { draft.importing = false }
                do {
                    let bytes = try await Task.detached { try PeepLibraryPhoto.readFile(url) }.value
                    if self?.draft === draft { draft.image = bytes }
                } catch {
                    if self?.draft === draft { self?.warning(error) }
                }
            }
        }
    }

    fileprivate func export(_ data: Data, ext: String = "jpg") {
        guard let panel else { return }
        let chooser = NSSavePanel()
        if let type = UTType(filenameExtension: ext) { chooser.allowedContentTypes = [type] }
        chooser.nameFieldStringValue = "OpenPeeP." + ext
        chooser.beginSheetModal(for: panel) { [weak self] response in
            guard response == .OK, let url = chooser.url, url.isFileURL else { return }
            do { try data.write(to: url, options: .atomic) }
            catch { self?.flash("Couldn’t export this file. Try a different folder.", duration: 5) }
        }
    }

    fileprivate func save(_ draft: PeepDraft) {
        do {
            if let existing = draft.item {
                try store.revise(existing, text: draft.text)
            } else {
                try store.insert(draft.text, photo: draft.image, source: draft.source, credit: draft.credit)
            }
            self.draft = nil
            flash("Saved on this Mac")
            if section == .saved {
                localFilter = ""
                filter = .all
                reload()
            }
        } catch { warning(error) }
    }

    fileprivate func remove(_ item: PeepLibraryItem) {
        confirm("Delete this item?", detail: "This removes the note and its local photo from this Mac.", button: "Delete") {
            do {
                try self.store.remove(item.id)
                self.draft = nil
                self.reload()
            } catch { self.warning(error) }
        }
    }

    fileprivate func use(_ draft: PeepDraft) {
        guard let onUse else { return }
        do {
            let photo = try draft.image.map { bytes -> Data in
                let reduced = try PeepLibraryPhoto.jpeg(bytes, edge: 1536)
                return reduced.count <= 2_200_000 ? reduced : try PeepLibraryPhoto.jpeg(bytes, edge: 1024)
            }
            guard (photo?.count ?? 0) <= 2_200_000 else { throw PeepLibraryError.tooLarge }
            let reference = String(draft.reference.prefix(12000))
            self.draft = nil
            hide()
            onUse(reference, photo)
        } catch { warning(error) }
    }

    fileprivate func copy(_ text: String) {
        NSPasteboard.general.clearContents()
        if NSPasteboard.general.setString(text, forType: .string) { flash("Copied") }
    }

    fileprivate func copyPhoto(_ data: Data) {
        guard let image = NSImage(data: data) else { return }
        NSPasteboard.general.clearContents()
        if NSPasteboard.general.writeObjects([image]) { flash("Photo copied") }
    }

    private func reload() {
        do { entries = try store.items() }
        catch { warning(error) }
    }

    private func warning(_ error: Error) {
        flash((error as? PeepLibraryError ?? .storage).localizedDescription, duration: 6)
    }

    private func flash(_ text: String, duration: Double = 2) {
        noticeTask?.cancel()
        notice = text
        noticeTask = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(duration)) } catch { return }
            self?.notice = nil
        }
    }
}

private struct PeepShelfView: View {
    @ObservedObject var library: PeepLibrary
    @FocusState private var focused: Bool
    private var saved: Bool { library.section == .saved }
    private var field: Binding<String> { saved ? $library.localFilter : $library.searchText }
    private var prompt: String {
        switch library.section {
        case .web: "Search the web"
        case .reference: "Search Wikipedia in English or Russian"
        case .images: "Find a photo on Wikimedia Commons"
        case .saved: "Filter notes, photos and links"
        }
    }

    var body: some View {
        ZStack {
            VStack(spacing: 0) {
                header
                Divider()
                results.frame(maxWidth: .infinity, maxHeight: .infinity).background(.background)
                Divider()
                footer
            }
            .opacity(library.draft == nil ? 1 : 0)
            .disabled(library.draft != nil)
            .allowsHitTesting(library.draft == nil)
            .accessibilityHidden(library.draft != nil)

            if let draft = library.draft {
                PeepNoteEditor(library: library, draft: draft).id(draft.id)
            }
        }
        .frame(minWidth: 560, idealWidth: 680, minHeight: 440, idealHeight: 535)
        .background(Color(nsColor: .windowBackgroundColor))
        .overlay(alignment: .bottom) {
            if let notice = library.notice {
                Text(notice)
                    .font(.callout.weight(.medium))
                    .padding(.horizontal, 15).padding(.vertical, 9)
                    .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12))
                    .shadow(color: .black.opacity(0.13), radius: 5, y: 1)
                    .padding(.horizontal, 24).padding(.bottom, 56).allowsHitTesting(false)
            }
        }
        .onExitCommand { library.back() }
        .onAppear { focused = library.draft == nil }
        .onChange(of: library.focusRequest) { focused = library.draft == nil }
    }

    private var header: some View {
        VStack(spacing: 16) {
            HStack(spacing: 14) {
                Picker("Collection", selection: Binding(get: { library.section }, set: library.select)) {
                    ForEach(PeepLibrarySection.allCases, id: \.self) { section in
                        Text(section.rawValue).tag(section)
                    }
                }
                .labelsHidden().pickerStyle(.segmented).controlSize(.large).frame(maxWidth: 420)
                Spacer(minLength: 0)
                Button { library.draft = PeepDraft(text: "") } label: {
                    Label("New note", systemImage: "square.and.pencil")
                }
                .keyboardShortcut("n")
            }
            HStack(spacing: 12) {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                TextField(prompt, text: field)
                    .textFieldStyle(.plain)
                    .font(.system(size: 19))
                    .focused($focused)
                    .onSubmit { if !saved { library.search() } }
                if !field.wrappedValue.isEmpty {
                    Button {
                        field.wrappedValue = ""
                        library.cancelSearch()
                        focused = true
                    } label: {
                        Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain).help("Clear").accessibilityLabel("Clear")
                }
                if saved {
                    Picker("Filter", selection: $library.filter) {
                        ForEach(PeepLibraryFilter.allCases, id: \.self) { Text($0.rawValue).tag($0) }
                    }.labelsHidden().fixedSize()
                } else if library.loading {
                    Button("Cancel") { library.cancelSearch() }
                } else {
                    Button("Search") { library.search() }
                        .buttonStyle(.borderedProminent).disabled(library.trimmedQuery.isEmpty)
                }
            }.frame(height: 32)
        }.padding(.horizontal, 22).padding(.top, 8).padding(.bottom, 14)
    }

    @ViewBuilder private var results: some View {
        if saved {
            savedList
        } else if let failure = library.failure {
            ContentUnavailableView {
                Label("Couldn’t load results", systemImage: "wifi.exclamationmark")
            } description: {
                Text(failure)
            } actions: {
                Button("Try again") { library.search() }
            }
        } else if let request = library.request {
            if request.section == .web {
                PeepWebResults(request: request) { loading in
                    if library.request?.id == request.id { library.loading = loading }
                } error: { text in
                    if library.request?.id == request.id {
                        library.loading = false
                        library.failure = text
                    }
                } select: { url in
                    if library.request?.id == request.id {
                        let name = url.deletingPathExtension().lastPathComponent
                            .replacingOccurrences(of: "_", with: " ").replacingOccurrences(of: "-", with: " ")
                        let label = (3...120).contains(name.count) ? name : url.host ?? ""
                        library.draft = PeepDraft(text: label, source: url)
                    }
                }
                .id(request.id)
                .overlay(alignment: .top) {
                    if library.loading { ProgressView().progressViewStyle(.linear) }
                }
            } else if library.loading {
                ProgressView("Searching \(request.section.provider)…")
            } else if library.hits.isEmpty {
                ContentUnavailableView.search(text: request.query)
            } else {
                ScrollView {
                    if request.section == .images {
                        LazyVGrid(columns: [GridItem(.adaptive(minimum: 165), spacing: 14)], spacing: 18) {
                            ForEach(library.hits) { hit in
                                PeepImageTile(hit: hit) { bytes in library.inspect(hit, data: bytes) }
                            }
                        }.padding(20)
                    } else {
                        LazyVStack(alignment: .leading, spacing: 0) {
                            ForEach(library.hits) { hit in
                                Button { library.inspect(hit) } label: {
                                    HStack {
                                        VStack(alignment: .leading, spacing: 5) {
                                            Text(hit.title).font(.headline).foregroundStyle(.primary)
                                            if !hit.summary.isEmpty {
                                                Text(hit.summary).foregroundStyle(.secondary).lineLimit(2)
                                            }
                                        }
                                        Spacer()
                                        Image(systemName: "chevron.right").foregroundStyle(.tertiary)
                                    }
                                    .padding(.vertical, 13).contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                                Divider()
                            }
                        }.padding(.horizontal, 22)
                    }
                }.id(request.id)
            }
        } else if !library.recent.isEmpty {
            ScrollView {
                VStack(spacing: 3) {
                    HStack {
                        Text("Recent searches").font(.headline)
                        Spacer()
                        Button("Clear history") {
                            library.recent = []
                            library.searchText = ""
                        }.buttonStyle(.link)
                    }.padding(.bottom, 9)
                    ForEach(library.recent) { item in
                        Button {
                            library.select(item.section)
                            library.searchText = item.query
                            library.search()
                        } label: {
                            HStack(spacing: 12) {
                                Image(systemName: item.section.icon).frame(width: 20).foregroundStyle(.secondary)
                                Text(item.query).lineLimit(1)
                                Spacer()
                                Text(item.section.provider).font(.callout).foregroundStyle(.secondary)
                            }
                            .padding(.vertical, 8).contentShape(Rectangle())
                        }.buttonStyle(.plain)
                    }
                }.padding(22)
            }
        } else {
            ContentUnavailableView(library.section == .images ? "Find a reference" : "Look something up",
                                   systemImage: library.section.icon,
                                   description: Text("Press Return to search \(library.section.provider)."))
        }
    }

    @ViewBuilder private var savedList: some View {
        let local = library.localFilter.trimmingCharacters(in: .whitespacesAndNewlines)
        let visible = library.entries.filter {
            library.filter.includes($0) &&
            (local.isEmpty || [$0.text, $0.source?.absoluteString ?? "", $0.credit].joined(separator: "\n").localizedCaseInsensitiveContains(local))
        }
        if library.entries.isEmpty {
            ContentUnavailableView("Your library", systemImage: "tray",
                                   description: Text("Create a note or save a photo or link from search."))
        } else if visible.isEmpty {
            ContentUnavailableView("No saved items match", systemImage: "line.3.horizontal.decrease.circle",
                                   description: Text("Try a different filter."))
        } else {
            ScrollView {
                LazyVStack(spacing: 0) {
                    ForEach(visible) { entry in
                        Button { library.inspect(entry) } label: {
                            HStack(spacing: 14) {
                                if let thumb = entry.thumbnail, let image = NSImage(data: thumb) {
                                    Image(nsImage: image).resizable().scaledToFill().frame(width: 56, height: 48)
                                        .clipShape(RoundedRectangle(cornerRadius: 7))
                                } else {
                                    Image(systemName: entry.source == nil ? "note.text" : "link")
                                        .font(.title2).foregroundStyle(.secondary).frame(width: 56, height: 48)
                                }
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(entry.title).font(.headline).lineLimit(1)
                                    HStack(spacing: 6) {
                                        if let source = entry.source?.host { Text(source).lineLimit(1) }
                                        Text(entry.modified, format: .dateTime.month().day().hour().minute())
                                    }.foregroundStyle(.secondary).font(.callout)
                                }
                                Spacer()
                                Image(systemName: "chevron.right").foregroundStyle(.tertiary)
                            }
                            .padding(.vertical, 11).contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .contextMenu {
                            Button("View") { library.inspect(entry) }
                            if let url = entry.source {
                                Button("Copy link") { library.copy(url.absoluteString) }
                                Button("Open in browser") { library.openLink(url) }
                            }
                            Button("Delete…", role: .destructive) { library.remove(entry) }
                        }
                        Divider()
                    }
                }.padding(.horizontal, 22)
            }
        }
    }

    private var footer: some View {
        HStack {
            if saved {
                Label("\(library.entries.count) saved on this Mac", systemImage: "internaldrive")
            } else {
                Label(library.section.provider, systemImage: library.section.icon)
                Text("·")
                Text(library.section == .web && library.request != nil ? "Select a link to save it" : "History stays in this session")
            }
            Spacer()
            if let request = library.request {
                Button { library.openLink(request.inBrowser) } label: {
                    Label("Open in browser", systemImage: "arrow.up.forward.square")
                }.buttonStyle(.link)
            }
        }
        .font(.callout).foregroundStyle(.secondary)
        .padding(.horizontal, 20).frame(height: 40)
    }
}

private struct PeepImageTile: View {
    let hit: PeepSearchHit
    let inspect: (Data) -> Void
    @State private var photo: Data?
    @State private var failed = false
    @State private var retry = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            ZStack {
                Rectangle().fill(.quaternary)
                if let photo, let image = NSImage(data: photo) {
                    Button { inspect(photo) } label: {
                        Image(nsImage: image).resizable().scaledToFill()
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(hit.title)
                } else if failed {
                    Button("Try again") { retry += 1 }
                } else {
                    ProgressView().controlSize(.small)
                }
            }
            .frame(height: 124).frame(maxWidth: .infinity)
            .clipShape(RoundedRectangle(cornerRadius: 9))
            Text(hit.title).lineLimit(1).font(.callout.weight(.medium))
        }
        .task(id: retry) {
            guard photo == nil, let url = hit.picture else { return }
            failed = false
            do {
                let bytes = try await PeepSearchClient.image(url)
                if !Task.isCancelled { photo = bytes }
            } catch {
                if !Task.isCancelled { failed = true }
            }
        }
    }
}

private struct PeepNoteEditor: View {
    @ObservedObject var library: PeepLibrary
    @ObservedObject var draft: PeepDraft
    @FocusState private var editing: Bool
    @State private var showData = false
    private var savedFile: PeepArtifact? {
        guard draft.item != nil && draft.text.first == "{" else { return nil }
        return PeepArtifact.parse(draft.text)
    }
    private var photo: NSImage? { draft.image.flatMap(NSImage.init(data:)) }
    private var title: String { draft.item != nil ? "Saved" : draft.source != nil ? "Reference" : "New note" }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 14) {
                Button { library.back() } label: { Label("Back", systemImage: "chevron.left") }
                Text(title).font(.headline)
                Spacer()
                if draft.item == nil && draft.source == nil {
                    if draft.importing {
                        ProgressView().controlSize(.small)
                    } else if draft.image != nil {
                        Button("Remove photo") { draft.image = nil }
                    } else {
                        Button { library.attach(draft) } label: { Label("Add photo", systemImage: "photo") }
                    }
                }
                if let image = draft.image {
                    Button { library.export(image) } label: { Image(systemName: "square.and.arrow.down") }
                        .help("Export photo…").accessibilityLabel("Export photo…")
                }
                Menu("Copy") {
                    Button("Copy text") { library.copy(draft.text) }.disabled(draft.text.isEmpty)
                    if let image = draft.image { Button("Copy photo") { library.copyPhoto(image) } }
                    if let source = draft.source {
                        Button("Copy link") { library.copy(source.absoluteString) }
                        Button("Copy with source") { library.copy(draft.reference) }
                    }
                }
                .fixedSize()
                .disabled(draft.empty)
                if let item = draft.item {
                    Button(role: .destructive) { library.remove(item) } label: { Image(systemName: "trash") }
                        .help("Delete…").accessibilityLabel("Delete…")
                }
            }.padding(.horizontal, 18).padding(.vertical, 12)
            Divider()
            VStack(alignment: .leading, spacing: 12) {
                if let photo {
                    Image(nsImage: photo).resizable().scaledToFit()
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .clipShape(RoundedRectangle(cornerRadius: 8))
                        .accessibilityLabel("Photo")
                }
                if let file = savedFile, !showData {
                    VStack(spacing: 14) {
                        PeepArtifactView(artifact: file)
                        Text(file.summary).font(.headline)
                        HStack(spacing: 12) {
                            Button("View data") { showData = true }
                            Button("Export " + file.ext.uppercased()) { library.export(file.data, ext: file.ext) }
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    if savedFile != nil { Button("Show preview") { showData = false } }
                    TextEditor(text: $draft.text)
                        .font(.system(size: 15))
                        .focused($editing)
                        .scrollContentBackground(.hidden)
                        .frame(minHeight: 60, maxHeight: draft.image == nil ? .infinity : 78)
                        .overlay(alignment: .topLeading) {
                            if draft.text.isEmpty {
                                Text(draft.image == nil ? "Write a note…" : "Add a caption…")
                                    .font(.system(size: 15)).foregroundStyle(.tertiary)
                                    .padding(.leading, 5).allowsHitTesting(false)
                            }
                        }
                }
                if !draft.credit.isEmpty {
                    Text(draft.credit).lineLimit(2).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                }
                if let url = draft.source {
                    HStack(spacing: 12) {
                        Image(systemName: "link").foregroundStyle(.secondary)
                        Text(url.absoluteString).lineLimit(2).truncationMode(.middle).textSelection(.enabled)
                            .font(.callout).foregroundStyle(.secondary)
                        Spacer(minLength: 0)
                        Button("Open in browser") { library.openLink(url) }.buttonStyle(.link)
                    }
                }
            }
            .padding(18).frame(maxWidth: .infinity, maxHeight: .infinity).background(.background)
            Divider()
            HStack {
                Text(draft.reference.count > 6000 ? "Questions include the first 6,000 characters." :
                        draft.item == nil ? "Saves to this Mac" : "On this Mac")
                    .font(.caption).foregroundStyle(.secondary).lineLimit(2)
                Spacer()
                if library.onUse != nil {
                    Button("Use in question") { library.use(draft) }.disabled(draft.empty || draft.importing)
                }
                Button(draft.item == nil ? "Save" : "Save changes") { library.save(draft) }
                    .keyboardShortcut("s")
                    .buttonStyle(.borderedProminent)
                    .disabled(draft.empty || draft.importing || (draft.item != nil && !draft.dirty))
            }
            .padding(.horizontal, 18).padding(.vertical, 14)
        }
        .onAppear { editing = draft.source == nil && draft.item == nil }
    }
}
