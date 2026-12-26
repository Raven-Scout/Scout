import SwiftUI

/// "New and changed": what the Knowledge Base page opens on. What Scout
/// wrote lately, one entry for each run or session, newest first, each note
/// a row that opens it. What is newer than the last look is marked.
struct KBChangesView: View {
    @ObservedObject var feed: KBChangesService
    /// The page's notes, to tell a note that can be opened from one that is gone.
    let tree: [KBNode]
    /// False until the page's notes have been read: until then no note is
    /// called gone.
    let treeLoaded: Bool
    /// Changes whenever the page's notes do: a reason to read again.
    let treeGeneration: Int
    /// The page visit this view belongs to (`KBChangesService.look`).
    let visit: UUID
    let onOpen: (String) -> Void
    let onShowMap: () -> Void

    @State private var showsEarlier = false
    @State private var showsRecords = false
    /// Entries whose every note is listed, not just the first few.
    @State private var unfolded: Set<String> = []
    /// The change the undo sheet is open for.
    @State private var undoing: KBUndoRequest?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                KBChangesView.heading
                content
            }
            .padding(.horizontal, 28).padding(.vertical, 20)
            .frame(maxWidth: 760, alignment: .leading)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .sheet(item: $undoing) { request in
            KBUndoSheet(model: feed.undoModel(for: request), onClose: { undoing = nil })
        }
        .onAppear { feed.look(visit: visit) }
        .onChange(of: treeGeneration) { _, _ in feed.refreshIfStale() }
        .task {
            // While the list is on screen it is read again every few minutes.
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(300))
                if !Task.isCancelled { feed.refreshIfStale(maxAge: 240) }
            }
        }
    }

    static var heading: some View {
        Text("NEW AND CHANGED")
            .font(DS.font(.caption2, weight: .semibold)).tracking(0.6)
            .foregroundStyle(DS.Ink.p4)
            .accessibilityAddTraits(.isHeader)
            .accessibilityLabel("New and changed")
    }

    @ViewBuilder
    private var content: some View {
        switch feed.state {
        case .idle, .loading:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("Reading what Scout changed…").font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
            }
            .accessibilityElement(children: .combine)
        case .failed(let failure):
            KBChangesView.problem(title: "Couldn't read what changed", message: failure.message,
                                  retry: { feed.refresh() }, showMap: onShowMap)
        case .loaded:
            loaded
        }
    }

    /// The failure state: what went wrong, a retry, and the map as the way on.
    static func problem(title: String, message: String, retry: (@MainActor () -> Void)?,
                        showMap: @escaping @MainActor () -> Void) -> some View {
        var actions: [ProblemAction] = []
        if let retry { actions.append(.retry(retry)) }
        actions.append(ProblemAction("Open the Map", perform: showMap))
        return DSBanner(tone: .warning, title: title, message: message, actions: actions)
    }

    @ViewBuilder
    private var loaded: some View {
        let now = Date()
        let visible = KBChanges.visible(feed.entries, showingRecords: showsRecords)
        let hiddenRecordEntries = feed.entries.count - KBChanges.visible(feed.entries, showingRecords: false).count
        HStack(spacing: 8) {
            Text(KBChanges.summary(entries: visible, lastLooked: feed.newSince,
                                   windowHours: feed.windowHours, now: now))
                .font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
            if feed.isRefreshing {
                ProgressView().controlSize(.mini).accessibilityLabel("Checking for newer changes")
            }
        }
        if let problem = feed.refreshProblem {
            HStack(spacing: 8) {
                Text("Couldn't check for newer changes. \(problem.message)")
                    .font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Try again") { feed.refresh() }.buttonStyle(.ds(.link, size: .small))
            }
        }
        if visible.isEmpty {
            Text(KBChanges.emptySentence(windowHours: feed.windowHours, hiddenRecordEntries: hiddenRecordEntries))
                .font(DS.font(.body)).foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            let shown = showsEarlier ? visible : Array(visible.prefix(KBChanges.firstEntries))
            VStack(alignment: .leading, spacing: 18) {
                ForEach(shown) { entry in
                    entryView(entry, now: now)
                }
            }
        }
        footer(visible: visible.count, hiddenRecordEntries: hiddenRecordEntries)
    }

    @ViewBuilder
    private func footer(visible: Int, hiddenRecordEntries: Int) -> some View {
        let earlier = visible - KBChanges.firstEntries
        let hasRecords = hiddenRecordEntries > 0 || feed.entries.contains { !$0.records.isEmpty }
        if (earlier > 0 && !showsEarlier) || hasRecords {
            HStack(spacing: 16) {
                if earlier > 0 && !showsEarlier {
                    Button("Earlier (\(earlier))") { showsEarlier = true }
                        .buttonStyle(.ds(.link, size: .small))
                }
                Spacer(minLength: 0)
                if hasRecords {
                    Button(showsRecords ? "Hide Scout's own records" : "Show Scout's own records") {
                        showsRecords.toggle()
                    }
                    .buttonStyle(.ds(.link, size: .small))
                    .help("Logs, audits and queues Scout keeps for itself")
                }
            }
        }
    }

    private func entryView(_ entry: KBChangeEntry, now: Date) -> some View {
        let isNew = KBChanges.isNew(entry, since: feed.newSince)
        let listed = KBChanges.listed(entry, showingRecords: showsRecords)
        let open = unfolded.contains(entry.id)
        let rows = open ? listed : Array(listed.prefix(KBChanges.firstNotes))
        let more = listed.count - rows.count
        return VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                if isNew {
                    Circle().fill(DS.Accent.fill).frame(width: 6, height: 6).accessibilityHidden(true)
                }
                Text(KBChanges.when(entry, now: now))
                    .font(DS.font(.caption, weight: .semibold)).foregroundStyle(DS.Ink.p2)
                Text("·").font(DS.font(.caption)).foregroundStyle(DS.Ink.p4).accessibilityHidden(true)
                Text(entry.source.label).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                if entry.saves > 1 {
                    Text("·").font(DS.font(.caption)).foregroundStyle(DS.Ink.p4).accessibilityHidden(true)
                    Text(PlainText.count(entry.saves, "save")).font(DS.font(.caption)).foregroundStyle(DS.Ink.p4)
                }
                if isNew {
                    Text("New").font(DS.font(.caption2, weight: .semibold)).foregroundStyle(DS.Accent.ink)
                        .accessibilityLabel("New since you last looked")
                }
                Spacer(minLength: 8)
                if let request = KBUndoRequest(entry: entry, notes: listed) {
                    Button("Undo…") { undoing = request }
                        .buttonStyle(.ds(.link, size: .small))
                        .help("See what taking this back would change, then choose")
                        .accessibilityLabel("Undo: \(entry.sentence)")
                }
            }
            .lineLimit(1)
            if !entry.sentence.isEmpty {
                Text(entry.sentence)
                    .font(DS.font(.body)).foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            VStack(alignment: .leading, spacing: 1) {
                ForEach(rows) { note in
                    noteRow(note).contextMenu {
                        if let request = KBUndoRequest(entry: entry, notes: [note]) {
                            Button("Undo this note's changes…") { undoing = request }
                        }
                    }
                }
            }
            HStack(spacing: 12) {
                if more > 0 {
                    Button("\(more) more") { unfolded.insert(entry.id) }
                        .buttonStyle(.ds(.link, size: .small))
                }
                if !showsRecords, !entry.records.isEmpty {
                    Text("and \(PlainText.count(entry.records.count, "record")) of Scout's own")
                        .font(DS.font(.caption2)).foregroundStyle(DS.Ink.p4)
                }
            }
        }
        .accessibilityElement(children: .contain)
    }

    /// The folders a note sits in, for the grey words beside its name.
    nonisolated static func folders(of path: String) -> String {
        path.split(separator: "/").dropFirst().dropLast().joined(separator: " / ")
    }

    @ViewBuilder
    private func noteRow(_ note: KBChangeEntry.Note) -> some View {
        let label = HStack(spacing: 6) {
            Image(systemName: "doc.text").font(DS.font(.caption2)).foregroundStyle(DS.Ink.p4)
                .accessibilityHidden(true)
            Text(note.name).font(DS.font(.label, weight: .medium)).foregroundStyle(DS.Ink.p1)
                .lineLimit(1).truncationMode(.middle)
            if note.isPrivate {
                Image(systemName: "lock.fill").font(DS.font(.caption2)).foregroundStyle(DS.Ink.p4)
                    .accessibilityLabel("Private")
            }
            Text(Self.folders(of: note.path)).font(DS.font(.caption2)).foregroundStyle(DS.Ink.p4)
                .lineLimit(1).truncationMode(.middle)
            Spacer(minLength: 0)
        }
        .padding(.vertical, 3)
        .contentShape(Rectangle())
        if !treeLoaded || KBChanges.holds(note.path, in: tree) {
            Button { onOpen(note.path) } label: { label }
                .buttonStyle(.plainHit) // ds-guard: hit area (a note row)
                .help("Open \(note.name)")
        } else {
            // Deleted or moved since, or a file the page doesn't list.
            label.opacity(0.6).help("This note is no longer where it was")
        }
    }
}
