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

    /// The open note as the owner opened it. A later read of the list never changes the text under their eyes, and
    /// Accept passes this text's hash.
    @State private var opened: InboxReview.Research?

    static let intro = "An agent in Agnes wrote these notes and nobody has checked them. Scout's scheduled runs can't "
        + "read a note until you accept it. Leaving one alone is fine: it stays as it is, and nothing asks again."
    static let stale = "The list couldn't be read again, so what's here may be out of date."

    var body: some View {
        // By path: two notes can carry one id. One that no longer waits gives way to the list.
        let open = opened.flatMap { note in service.research.contains { $0.path == note.path } ? note : nil }
        VStack(alignment: .leading, spacing: 14) {
            Text("Research from agents")
                .font(DS.font(.headline, weight: .semibold))
                .foregroundStyle(DS.Ink.p1)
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
                    .accessibilityLabel(Text(verbatim: service.researchFailed ? "Problem: \(message)" : message))
            }
            if service.researchReadError != nil && !service.research.isEmpty {
                Text(Self.stale)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let open {
                ResearchNoteView(note: open, work: service.work,
                                 accept: { decide(open) { await service.acceptResearch(open) } },
                                 reject: { decide(open) { await service.rejectResearch(open.noteID) } })
                    .id(open.path)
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
    private func decide(_ note: InboxReview.Research, _ step: @escaping () async -> Bool) {
        Task {
            let decided = await step()
            if opened == note, Self.leaves(note, decided: decided, now: service.research) { opened = nil }
        }
    }

    /// Whether to go back to the list from `note`: it is decided, or the list read since no longer has the text on
    /// screen, so the owner has to open the note again to decide on it.
    static func leaves(_ note: InboxReview.Research, decided: Bool, now list: [InboxReview.Research]) -> Bool {
        decided || list.first { $0.path == note.path }?.sha256 != note.sha256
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
                opened = note
            } label: {
                HStack(spacing: 12) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: note.title)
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
            .accessibilityLabel(Text(verbatim: ([note.title] + byline).joined(separator: ", ")))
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
    let note: InboxReview.Research
    let work: InboxReviewService.Work?
    let accept: () -> Void
    let reject: () -> Void

    static let decision = "Accept lets Scout's scheduled runs read this note from then on. Reject takes it out of the "
        + "vault; git history keeps it."

    var body: some View {
        ScrollView {
            // Lazy, and the text in pieces: one `Text` of a long note is laid out whole before the sheet can draw.
            LazyVStack(alignment: .leading, spacing: 0) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: note.title)
                        .font(DS.font(.body, .mono, weight: .medium))
                        .foregroundStyle(DS.Ink.p1)
                        .fixedSize(horizontal: false, vertical: true)
                    if !note.agentName.isEmpty { field("Agent: \(note.agentName)") }
                    if !note.createdAt.isEmpty { field("Saved: \(ResearchReviewSheet.saved(note.createdAt))") }
                    if !note.agnesRun.isEmpty { field("Run: \(note.agnesRun)") }
                }
                .padding(.bottom, 10)
                let pieces = Self.pieces(note.text)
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
