import SwiftUI

/// Settings ▸ Research from agents ▸ Review: the research notes that wait for the owner, and one of them open with
/// its whole text, then Accept and Reject under it.
///
/// Every string an agent wrote (title, agent, run, date, text) is shown with `Text(verbatim:)` in the mono voice:
/// never Markdown, never with links detected. The engine has already made hidden characters visible (`\u{…}`). What
/// the engine refuses is shown in its own words. Accept asks nothing more: its button comes after the whole text.
struct ResearchReviewSheet: View {
    @ObservedObject var service: InboxReviewService
    var onClose: () -> Void = {}
    /// Tells VoiceOver what a decision came to, at a priority that moving back to the list doesn't cut off.
    var announce: (String) -> Void = { ListCursorAnnouncement.post($0) }

    /// The open note as the owner opened it, split once. A later read of the list never changes the text under their
    /// eyes, and Accept passes this text's hash.
    @State private var opened: ResearchNoteView.Shown?

    static let intro = "An agent in Agnes wrote these notes and nobody has checked them. Scout's scheduled runs can't "
        + "read a note until you accept it. Leaving one alone is fine: it stays as it is, and nothing asks again."
    static let stale = "The list couldn't be read again, so what's here may be out of date."

    var body: some View {
        // By path: two notes can carry one id. One that no longer waits gives way to the list.
        let open = opened.flatMap { shown in service.research.contains { $0.path == shown.note.path } ? shown : nil }
        VStack(alignment: .leading, spacing: 14) {
            Text("Research from agents")
                .font(DS.font(.headline, weight: .semibold))
                .foregroundStyle(DS.Ink.p1)
                .accessibilityAddTraits(.isHeader)
            if open == nil {
                Text(Self.intro)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Button("Back to the list") { opened = nil }
                    .buttonStyle(.dsLink)
            }
            if let message = service.researchMessage {
                Text(verbatim: message)
                    .font(DS.font(.caption))
                    .foregroundStyle(service.researchFailed ? DS.Status.err : DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityLabel(Text(verbatim: Self.spoken(message, failed: service.researchFailed)))
            }
            if service.researchReadError != nil && !service.research.isEmpty {
                Text(Self.stale)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let open {
                ResearchNoteView(open, work: service.work,
                                 accept: { decide(open.note) { await service.acceptResearch(open.note) } },
                                 reject: { decide(open.note) { await service.rejectResearch(open.note.noteID) } })
                    .id(open.note.path)
            } else {
                list
            }
            HStack {
                Button(service.work == .loadingResearch ? "Reading…" : "Refresh") { Task { await service.loadResearch() } }
                    .buttonStyle(.dsSecondary)
                    .disabled(service.work != nil)
                Spacer()
                Button("Done") { onClose() }
                    .buttonStyle(.dsPrimary)
                    .keyboardShortcut(.cancelAction)
                    .disabled(service.work != nil)   // a step's result lands in this sheet
            }
        }
        .padding(20)
        .frame(minWidth: 600, idealWidth: 680, minHeight: 520, idealHeight: 640)
        .task { await service.loadResearch() }
    }

    /// Run `step` on `note`, then go back to the list when `leaves` says so, unless another note was opened meanwhile.
    private func decide(_ note: InboxReview.Research,
                        _ step: @escaping () async -> InboxReviewService.ResearchOutcome) {
        Task {
            let outcome = await step()
            if opened?.note == note, Self.leaves(note, after: outcome, now: service.research) { opened = nil }
            if let message = service.researchMessage { announce(Self.spoken(message, failed: service.researchFailed)) }
        }
    }

    /// What a step said, for VoiceOver: the colour that marks a problem can't be heard.
    static func spoken(_ message: String, failed: Bool) -> String { failed ? "Problem: \(message)" : message }

    /// Whether to go back to the list from `note` after a step: it is decided; the engine says it changed or no
    /// longer waits; or the list read since has another text for it, or none. Then the owner opens it again.
    static func leaves(_ note: InboxReview.Research, after outcome: InboxReviewService.ResearchOutcome,
                       now list: [InboxReview.Research]) -> Bool {
        switch outcome {
        case .decided, .refused(code: "note_changed"), .refused(code: "not_waiting"): return true
        case .refused, .failed: return list.first { $0.path == note.path }?.sha256 != note.sha256
        }
    }

    /// How much of a title a row shows: the note shows all of it.
    static let rowTitleLength = 300

    /// `title` as a row shows it and reads it out: its start, and "…" when there is more.
    static func rowTitle(_ title: String) -> String {
        title.count > rowTitleLength ? String(title.prefix(rowTitleLength)) + "…" : title
    }

    private var list: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                if service.research.isEmpty {
                    if service.work == .loadingResearch {
                        Text("Reading the list…").font(DS.font(.caption)).foregroundStyle(DS.Ink.p2)
                    } else if service.researchReadError == nil {
                        Text("No research waits for you.").font(DS.font(.caption)).foregroundStyle(DS.Ink.p2)
                    }
                }
                ForEach(service.research, id: \.path) { note in row(note) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func row(_ note: InboxReview.Research) -> some View {
        let byline = [note.agentName, Self.saved(note.createdAt)].filter { !$0.isEmpty }
        return VStack(alignment: .leading, spacing: 0) {
            Button {
                service.clearResearchMessage()   // it was about another note
                opened = ResearchNoteView.Shown(note)
            } label: {
                HStack(spacing: 12) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: Self.rowTitle(note.title))
                            .font(DS.font(.label, .mono, weight: .medium))
                            .foregroundStyle(DS.Ink.p1)
                            .lineLimit(1)
                            .truncationMode(.tail)
                        if !byline.isEmpty {
                            Text(verbatim: byline.joined(separator: " · "))
                                .font(DS.font(.caption, .mono))
                                .foregroundStyle(DS.Ink.p2)
                                .lineLimit(1)
                                .truncationMode(.tail)
                        }
                    }
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.right")
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p4)
                }
                .padding(.vertical, 10)
            }
            .buttonStyle(.plainHit)
            .accessibilityLabel(Text(verbatim: ([Self.rowTitle(note.title)] + byline).joined(separator: ", ")))
            .accessibilityHint("Shows the whole note. Nothing changes until you accept or reject it.")
            Rectangle().fill(DS.Rule.soft).frame(height: 0.5).opacity(0.6)
        }
    }

    /// `created_at` in this Mac's time, or as it is written when it isn't a time: it is the agent's word.
    static func saved(_ createdAt: String) -> String {
        AgentCopiesModel.date(createdAt)?.formatted(date: .abbreviated, time: .shortened) ?? createdAt
    }
}

/// One research note: what is known about it, its whole text, and under that the decision.
struct ResearchNoteView: View {
    /// A note with its title and text already in pieces, split once when it is opened rather than on every render.
    struct Shown: Equatable {
        let note: InboxReview.Research
        let title: [String]
        let text: [String]

        init(_ note: InboxReview.Research) {
            self.note = note
            title = ResearchNoteView.pieces(note.title)
            text = ResearchNoteView.pieces(note.text)
        }
    }

    let shown: Shown
    let work: InboxReviewService.Work?
    let accept: () -> Void
    let reject: () -> Void

    private var note: InboxReview.Research { shown.note }

    init(_ shown: Shown, work: InboxReviewService.Work?, accept: @escaping () -> Void,
         reject: @escaping () -> Void) {
        self.shown = shown
        self.work = work
        self.accept = accept
        self.reject = reject
    }

    init(note: InboxReview.Research, work: InboxReviewService.Work?, accept: @escaping () -> Void,
         reject: @escaping () -> Void) {
        self.init(Shown(note), work: work, accept: accept, reject: reject)
    }

    static let decision = "Accept lets Scout's scheduled runs read this note from then on. Reject takes it out of the "
        + "vault; git history keeps it."

    var body: some View {
        ScrollView {
            // Lazy, and the text in pieces: one `Text` of a long note is laid out whole before the sheet can draw.
            LazyVStack(alignment: .leading, spacing: 0) {
                // The title in pieces too: an agent's title has no length limit. Its ids are below the text's: a lazy
                // stack keeps one child per id across both.
                ForEach(shown.title.enumerated().map { (id: -1 - $0.offset, text: $0.element) }, id: \.id) { piece in
                    Text(verbatim: piece.text)
                        .font(DS.font(.body, .mono, weight: .medium))
                        .foregroundStyle(DS.Ink.p1)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                VStack(alignment: .leading, spacing: 4) {
                    if !note.agentName.isEmpty { field("Agent: \(note.agentName)") }
                    if !note.createdAt.isEmpty { field("Saved: \(ResearchReviewSheet.saved(note.createdAt))") }
                    if !note.agnesRun.isEmpty { field("Run: \(note.agnesRun)") }
                }
                .padding(.top, 4)
                .padding(.bottom, 10)
                let pieces = shown.text
                ForEach(Array(pieces.enumerated()), id: \.offset) { i, piece in
                    Text(verbatim: piece)
                        .font(DS.font(.body, .mono))
                        .foregroundStyle(DS.Ink.p1)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 10)
                        .padding(.top, i == 0 ? 10 : 0)
                        .padding(.bottom, i == pieces.count - 1 ? 10 : 0)
                        .background(DS.Rule.soft.opacity(0.25))
                }
                buttons.padding(.top, 14)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var buttons: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(Self.decision)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 10) {
                Button(work == .acceptingResearch(note.noteID) ? "Accepting…" : "Accept", action: accept)
                    .buttonStyle(.dsSecondary)
                    .accessibilityHint("Scout's scheduled runs can read this note from then on.")
                Button(work == .rejectingResearch(note.noteID) ? "Rejecting…" : "Reject", action: reject)
                    .buttonStyle(.dsSecondary)
                    .accessibilityHint("Takes the note out of the vault. Git history keeps it.")
            }
            .disabled(work != nil)
        }
    }

    private func field(_ text: String) -> some View {
        Text(verbatim: text)
            .font(DS.font(.caption, .mono))
            .foregroundStyle(DS.Ink.p2)
            .fixedSize(horizontal: false, vertical: true)
    }

    // MARK: - A long note

    /// About how much text one piece holds: a screen or two.
    nonisolated static let pieceLength = 4_000

    /// `text` in pieces of whole lines. A line longer than a piece is cut after a space, where it would wrap anyway,
    /// into pieces of its own; nothing is left out.
    nonisolated static func pieces(_ text: String) -> [String] {
        guard !text.isEmpty else { return [] }
        let lines = text.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline).flatMap(cut)
        return TextChunks.split(lines, size: 100, maxBytes: pieceLength).map { $0.joined(separator: "\n") }
    }

    nonisolated private static func cut(_ line: Substring) -> [String] {
        var rest = line
        var parts: [String] = []
        while let limit = rest.index(rest.startIndex, offsetBy: pieceLength, limitedBy: rest.endIndex),
              limit < rest.endIndex {
            let end = rest[..<limit].lastIndex(of: " ").map { rest.index(after: $0) } ?? limit
            parts.append(String(rest[..<end]))
            rest = rest[end...]
        }
        return parts + [String(rest)]
    }
}
