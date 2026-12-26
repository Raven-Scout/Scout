import Combine
import SwiftUI

// MARK: - Pure rules

/// Somewhere a change's reason can take the owner.
nonisolated enum DetailLink: Equatable, Sendable {
    /// A note in the Knowledge Base tab, by vault-relative path.
    case note(label: String, path: String)
    /// A file inside the vault, opened with the system.
    case file(label: String, url: URL)

    var label: String {
        switch self {
        case .note(let label, _), .file(let label, _): return label
        }
    }

    /// Opens the link through the two handlers the caller supplies.
    @MainActor
    func perform(openNote: (String) -> Void, openFile: (URL) -> Void) {
        switch self {
        case .note(_, let path): openNote(path)
        case .file(_, let url): openFile(url)
        }
    }
}

/// One before/after pair in the detail's small multiples.
nonisolated struct DetailMultiple: Equatable, Sendable {
    let title: String
    let before: Double?
    let after: Double?
}

/// The words and numbers behind the change list and the change detail. Pure.
nonisolated enum DetailModel {
    static let undoQueuedMessage = "Undo queued: the next dreaming run takes back the lines this change made."
    static let wrongRecordedMessage = "Noted: this verdict is marked wrong."
    static let invalidMessage = "Scout can't do that for this change."

    // MARK: Words

    /// The reason in plain words, or nil when the engine recorded none: the line is then left out. Never an
    /// identifier.
    static func gloss(_ why: ChangeWhy) -> String? {
        let text = why.gloss.trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }

    static func overlapLine(_ test: ChangeTest) -> String? {
        let count = test.overlap.count
        guard count > 0 else { return nil }
        return "\(count) \(count == 1 ? "change" : "changes") landed in this window; the effect is shared"
    }

    /// Where the change's undo stands, in words. `pending` is an Undo the owner asked for that no refreshed
    /// row shows yet.
    static func rollbackStatus(_ row: ChangeRow, in changes: [ChangeRow], pending: Bool) -> String? {
        if let by = row.test.rolledBackBy {
            let name = changes.first { $0.id == by }?.summary
            return name.map { "Rolled back by \u{201C}\($0)\u{201D}." } ?? "Rolled back by a later change."
        }
        if pending { return undoQueuedMessage }
        if let reverts = row.reverts {
            let name = changes.first { $0.id == reverts }?.summary
            return name.map { "This change takes back \u{201C}\($0)\u{201D}." } ?? "This change takes back an earlier one."
        }
        return nil
    }

    /// The engine's verdict reasons (`scout/changes/verdicts.py`, `judge`) in the owner's words, worded as the
    /// dreaming wrap words them.
    static let reasonPhrases: [String: String] = [
        "away": "You were away for much of the test, so it can't tell",
        "noise-up": "More of what Scout raised went unanswered, and you didn't use Scout more",
        "recurrence-up": "The mistake it targeted happened more",
        "named-negative": "You replied negatively about it",
        "recurrence-zero": "The mistake it targeted stopped happening",
        "engagement-up": "You used Scout more, and no more went unanswered",
    ]
    /// A reason this build doesn't know (a newer engine's): said once, never as the engine's token.
    static let otherReason = "Another reason the test recorded"

    /// Why the verdict is what it is: each reason as a plain phrase, in the engine's order, once each.
    static func reasonWords(_ reasons: [String]) -> [String] {
        var out: [String] = []
        for reason in reasons where !reason.isEmpty {
            let phrase = reasonPhrases[reason] ?? otherReason
            if !out.contains(phrase) { out.append(phrase) }
        }
        return out
    }

    // MARK: Small multiples

    /// Engagement per day, what went unanswered per day, then each target's recurrences, baseline against after.
    /// Empty until the engine has measured a baseline.
    static func multiples(_ row: ChangeRow) -> [DetailMultiple] {
        guard let baseline = row.test.baseline else { return [] }
        let after = row.test.after
        var rows = [
            DetailMultiple(title: "Your engagement per day", before: baseline.engagement, after: after?.engagement),
            DetailMultiple(title: "Went unanswered per day", before: baseline.noise, after: after?.noise),
        ]
        var unnamed = 0
        for key in baseline.recurrences.keys.sorted() {
            let title: String
            if key == row.why.ref, !row.why.gloss.trimmingCharacters(in: .whitespaces).isEmpty {
                title = "Came back: \(row.why.gloss)"
            } else {
                unnamed += 1
                title = "Came back: a related mistake (\(unnamed))"
            }
            rows.append(DetailMultiple(title: title, before: Double(baseline.recurrences[key] ?? 0),
                                       after: after.map { Double($0.recurrences[key] ?? 0) }))
        }
        return rows
    }

    /// True while a trial is still running: the "after" figures have not been measured.
    static func afterIsPending(_ rows: [DetailMultiple]) -> Bool {
        !rows.isEmpty && rows.contains { $0.after == nil }
    }

    // MARK: Links

    /// `^[a-z0-9][a-z0-9-]{0,80}$`, checked by hand: a regex `$` also matches before a trailing newline.
    static func isWishlistSlug(_ s: String) -> Bool {
        let bytes = Array(s.utf8)
        guard (1...81).contains(bytes.count) else { return false }
        func alnum(_ b: UInt8) -> Bool { (b >= 48 && b <= 57) || (b >= 97 && b <= 122) }
        return alnum(bytes[0]) && bytes.dropFirst().allSatisfy { alnum($0) || $0 == UInt8(ascii: "-") }
    }

    /// `<folder>/<name>` under the vault, when the file exists and is really inside that folder once symlinks
    /// are followed. `folder` is vault-relative.
    private static func file(_ name: String, in folder: String, vault: URL, exists: (URL) -> Bool) -> URL? {
        let root = vault.resolvingSymlinksInPath().standardizedFileURL
        let file = root.appendingPathComponent("\(folder)/\(name)").resolvingSymlinksInPath().standardizedFileURL
        guard file.path.hasPrefix(root.path + "/\(folder)/"), exists(file) else { return nil }
        return file
    }

    /// `<wishlist folder>/<slug>.md` under the vault, when the slug is well formed and the file is really inside
    /// the vault's wishlist folder once symlinks are followed: `scout/records/wishlist/` on layout v2, else
    /// `docs/wishlist/` (a vault that hasn't moved). The slug is engine input.
    static func wishlistURL(slug: String, vault: URL?, exists: (URL) -> Bool = { FileManager.default.fileExists(atPath: $0.path) }) -> URL? {
        guard isWishlistSlug(slug), let vault else { return nil }
        return file("\(slug).md", in: VaultLayout.wishlistDir, vault: vault, exists: exists)
            ?? file("\(slug).md", in: VaultLayout.V1.wishlistDir, vault: vault, exists: exists)
    }

    /// Where the mistake audit opens. On layout v2 it is one of Scout's records, outside the knowledge base,
    /// so the Knowledge Base tab can't show it: it opens with the system, like a wishlist entry. On layout v1
    /// it is a knowledge-base note. Nil when the vault has neither (no link is better than a dead one).
    static func mistakeAuditLink(vault: URL?, exists: (URL) -> Bool = { FileManager.default.fileExists(atPath: $0.path) }) -> DetailLink? {
        guard let vault else { return nil }
        let label = "Open the mistake audit"
        let v2 = VaultLayout.mistakeAudit as NSString
        if let url = file(v2.lastPathComponent, in: v2.deletingLastPathComponent, vault: vault, exists: exists) {
            return .file(label: label, url: url)
        }
        let v1 = VaultLayout.V1.mistakeAudit as NSString
        if file(v1.lastPathComponent, in: v1.deletingLastPathComponent, vault: vault, exists: exists) != nil {
            return .note(label: label, path: VaultLayout.V1.mistakeAudit)
        }
        return nil
    }

    /// What the reason links to: a pattern opens the mistake audit; a wishlist reason opens its file.
    static func links(for why: ChangeWhy, vault: URL?, exists: (URL) -> Bool = { FileManager.default.fileExists(atPath: $0.path) }) -> [DetailLink] {
        switch why.type {
        case "pattern":
            return mistakeAuditLink(vault: vault, exists: exists).map { [$0] } ?? []
        case "wishlist":
            return wishlistURL(slug: why.ref, vault: vault, exists: exists)
                .map { [.file(label: "Open the wishlist entry", url: $0)] } ?? []
        default:
            return []
        }
    }

    // MARK: Pending undos

    /// The undo ids still waiting: those whose row has not been shown rolled back by a refresh.
    static func stillPending(_ pending: Set<String>, rows: [ChangeRow]) -> Set<String> {
        pending.filter { id in
            guard let row = rows.first(where: { $0.id == id }) else { return false }
            return row.test.rolledBackBy == nil
        }
    }
}

// MARK: - State

/// What the open change's detail is doing: the diff it loaded, the Undo it is waiting to confirm, and
/// the undos that were queued. Shared by the list and its sheet, so a queued undo survives closing the sheet.
@MainActor
final class ChangeDetailModel: ObservableObject {
    enum DiffState: Equatable {
        case idle
        case loading
        /// The diff as the engine printed it. Shown on screen only; never logged.
        case loaded(String)
        case failed(String)
    }

    /// The change the owner is being asked to undo.
    @Published var confirmingUndoID: String?
    @Published private(set) var message: String?
    @Published private(set) var diff: DiffState = .idle
    /// The loaded diff read as files, counts and marked lines; nil until it loads, and when there is none.
    @Published private(set) var edit: EditSummary?
    @Published private(set) var busy = false
    private var openID: String?

    /// Starts a fresh detail: nothing from the last change carries over.
    func open(_ id: String) {
        guard openID != id else { return }
        openID = id
        message = nil
        diff = .idle
        edit = nil
        confirmingUndoID = nil
    }

    /// True once `open(id)` has made `id` the change this model's diff, edit and message belong to. Until then
    /// they are the last change's, and the detail shows none of them.
    func isShowing(_ id: String) -> Bool { openID == id }

    /// True while a result for `id` should still be shown: nothing else has been opened since.
    private func isCurrent(_ id: String) -> Bool { openID == nil || openID == id }

    /// `pending` is `ChangesDecisions.pendingUndos`, which outlives this model and the tab.
    func canUndo(_ row: ChangeRow, verified: Bool, pending: Set<String>) -> Bool {
        ChangeActions.canUndo(row, verified: verified) && !pending.contains(row.id) && !busy
    }

    func canMarkWrong(_ row: ChangeRow) -> Bool {
        ChangeActions.canMarkWrong(row) && !busy
    }

    /// Opens the confirmation. Nothing runs until `confirmUndo`.
    func askToUndo(_ row: ChangeRow, verified: Bool, pending: Set<String>) {
        guard canUndo(row, verified: verified, pending: pending) else { return }
        confirmingUndoID = row.id
    }

    func cancelUndo() { confirmingUndoID = nil }

    /// The owner pressed Undo in the confirmation. `presented` is the id the dialog was shown for (its
    /// `presenting:` value, captured when it appeared), so the answer reaches `performUndo` even when the
    /// dialog's own dismissal has already cleared `confirmingUndoID`. Closes the question.
    func confirmUndo(presented id: String) -> String {
        confirmingUndoID = nil
        return id
    }

    /// Runs the undo for an id `confirmUndo(presented:)` returned. Undo is queued, not done: the engine records
    /// the decision and a later dreaming run applies it. One the engine can see the run would decline, it refuses
    /// in words, and nothing is queued.
    func performUndo(id: String, decisions: ChangesDecisions, service: ChangesService) async {
        guard let snapshot = service.snapshot, let row = snapshot.changes.changes.first(where: { $0.id == id }),
              canUndo(row, verified: snapshot.changes.verified, pending: decisions.pendingUndos) else { return }
        busy = true
        defer { busy = false }
        switch await decisions.perform(.undo(changeID: id)) {
        case .done:
            decisions.noteUndoQueued(id)
            if isCurrent(id) { message = DetailModel.undoQueuedMessage }
            await service.refresh()
            decisions.reconcilePendingUndos(with: service)
        case .refused(let words):
            if isCurrent(id) { message = words }
        case .invalid:
            if isCurrent(id) { message = DetailModel.invalidMessage }
        }
    }

    func markWrong(_ row: ChangeRow, decisions: ChangesDecisions, service: ChangesService) async {
        guard canMarkWrong(row) else { return }
        busy = true
        defer { busy = false }
        switch await decisions.perform(.wrong(changeID: row.id)) {
        case .done:
            if isCurrent(row.id) { message = DetailModel.wrongRecordedMessage }
            await service.refresh()
            decisions.reconcilePendingUndos(with: service)
        case .refused(let words):
            if isCurrent(row.id) { message = words }
        case .invalid:
            if isCurrent(row.id) { message = DetailModel.invalidMessage }
        }
    }

    /// Loads the diff when the owner asks for it.
    func loadDiff(for row: ChangeRow, decisions: ChangesDecisions) async {
        guard diff != .loading else { return }
        diff = .loading
        edit = nil
        let result = await decisions.perform(.diff(changeID: row.id))
        // The owner may have opened another change while the engine ran: that result is not theirs to see.
        guard isCurrent(row.id) else { return }
        switch result {
        case .done(let text):
            // A change with no own files prints nothing (an older engine, a bare newline): that is no diff.
            let empty = text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            edit = empty ? nil : EditSummary.parse(text)
            diff = .loaded(empty ? "" : text)
        case .refused(let words):
            diff = .failed(words)
        case .invalid:
            diff = .failed(DetailModel.invalidMessage)
        }
    }
}

// MARK: - View

/// One change in full, in a sheet no taller than what it has to say: what kind of change it is, where its trial
/// stands, what it touched, the before/after numbers when there are any, the exact edit behind "Technical
/// details", and the owner's two decisions when they apply.
struct ChangeDetailView: View {
    let changeID: String
    var vaultDirectory: URL?
    @ObservedObject var model: ChangeDetailModel
    @ObservedObject var decisions: ChangesDecisions
    @ObservedObject var service: ChangesService
    let openNote: (String) -> Void
    let openFile: (URL) -> Void
    let onClose: () -> Void

    static let undoQuestion = "Undo this change?"
    static let undoDetail = "The next dreaming run takes back the lines it made."
    static let missingMessage = "This change is no longer in the list."
    static let disputeLabel = "This verdict is wrong"
    static let afterPendingNote = "The \u{201C}after\u{201D} figures come when the trial ends."
    static let sheetWidth: CGFloat = 620
    /// The tallest the sheet's text gets before it scrolls.
    static let maxContentHeight: CGFloat = 540

    /// The model's diff, edit and message, but only once they are this change's: the model outlives the sheet,
    /// so on the first frame it still holds the last change's.
    private var diff: ChangeDetailModel.DiffState { model.isShowing(changeID) ? model.diff : .idle }
    private var edit: EditSummary? { model.isShowing(changeID) ? model.edit : nil }
    private var message: String? { model.isShowing(changeID) ? model.message : nil }

    private var snapshotRow: (row: ChangeRow, document: ChangesDocument)? {
        guard let document = service.snapshot?.changes,
              let row = document.changes.first(where: { $0.id == changeID }) else { return nil }
        return (row, document)
    }

    var body: some View {
        let found = snapshotRow
        VStack(alignment: .leading, spacing: 16) {
            FittedScrollView(maxHeight: Self.maxContentHeight, estimate: 240) {
                Group {
                    if let found {
                        detail(found.row, document: found.document)
                    } else {
                        Text(Self.missingMessage)
                            .font(DS.font(.body))
                            .foregroundStyle(DS.Ink.p3)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            footer(found?.row, verified: found?.document.verified ?? false)
        }
        .padding(24)
        .frame(width: Self.sheetWidth)
        .background(DS.Paper.base)
        .onAppear { model.open(changeID) }
        .onChange(of: service.state) { _, _ in decisions.reconcilePendingUndos(with: service) }
        .confirmationDialog(Self.undoQuestion, isPresented: Binding(
            get: { model.confirmingUndoID != nil }, set: { if !$0 { model.cancelUndo() } }
        ), titleVisibility: .visible, presenting: model.confirmingUndoID) { presented in
            // The id comes in with the dialog, not from the model: SwiftUI may reset the binding (clearing
            // `confirmingUndoID`) before this action runs.
            Button("Undo", role: .destructive) {
                let id = model.confirmUndo(presented: presented)
                Task { await model.performUndo(id: id, decisions: decisions, service: service) }
            }
            Button("Cancel", role: .cancel) { model.cancelUndo() }
        } message: { _ in
            Text(Self.undoDetail)
        }
    }

    // MARK: Content

    @ViewBuilder
    private func detail(_ row: ChangeRow, document: ChangesDocument) -> some View {
        let pending = decisions.pendingUndos.contains(row.id) && row.test.rolledBackBy == nil
        let about = ChangeDescription.aboutLines(row, in: document.changes, pending: pending, now: Date())
        VStack(alignment: .leading, spacing: 16) {
            header(row)
            VStack(alignment: .leading, spacing: 6) {
                ForEach(about, id: \.self) { line in
                    Text(verbatim: line)
                        .font(DS.font(.body))
                        .foregroundStyle(DS.Ink.p1)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            touched(row)
            multiples(row)
            if let overlap = DetailModel.overlapLine(row.test) {
                Text(overlap).font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            reasons(row)
            links(row)
            notes(ChangeDescription.notes(row, verified: document.verified, message: message, saidAbove: about))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func header(_ row: ChangeRow) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Text(verbatim: row.summary)
                    .dsFont(.headline, .serif, weight: .medium)
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                VerdictPill(test: row.test)
            }
            if let reason = DetailModel.gloss(row.why) {
                Text(verbatim: reason)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text(row.ts.formatted(date: .abbreviated, time: .shortened))
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
        }
    }

    /// What the change touched in a sentence, then the exact edit behind "Technical details".
    @ViewBuilder
    private func touched(_ row: ChangeRow) -> some View {
        let sentence = ChangeDescription.changedLine(row, edit: edit)
        let offersEdit = ChangeDescription.offersEdit(row, asked: diff != .idle)
        if sentence != nil || offersEdit {
            VStack(alignment: .leading, spacing: 8) {
                if let sentence {
                    Text(verbatim: sentence)
                        .font(DS.font(.body))
                        .foregroundStyle(DS.Ink.p1)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if offersEdit {
                    EditDetailsView(state: diff, edit: edit) {
                        Task { await model.loadDiff(for: row, decisions: decisions) }
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func multiples(_ row: ChangeRow) -> some View {
        let rows = DetailModel.multiples(row)
        if !rows.isEmpty {
            VStack(alignment: .leading, spacing: 12) {
                Text("Before and after")
                    .dsFont(.body, .serif, weight: .semibold)
                    .foregroundStyle(DS.Ink.p1)
                let top = max(rows.flatMap { [$0.before ?? 0, $0.after ?? 0] }.max() ?? 0, 0.0001)
                ForEach(Array(rows.enumerated()), id: \.offset) { _, item in
                    multipleRow(item, scaleMax: top)
                }
                if DetailModel.afterIsPending(rows) {
                    Text(Self.afterPendingNote).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                }
            }
        }
    }

    private func multipleRow(_ item: DetailMultiple, scaleMax: Double) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(verbatim: item.title).font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
            bar("Before", value: item.before, scaleMax: scaleMax, color: DS.Ink.p4)
            // No empty bar for a figure that has not been measured yet: the note under the block says when.
            if item.after != nil { bar("After", value: item.after, scaleMax: scaleMax, color: DS.Ink.p2) }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(item.title): before \(Self.number(item.before)), after \(Self.number(item.after))")
    }

    private func bar(_ name: String, value: Double?, scaleMax: Double, color: Color) -> some View {
        HStack(spacing: 8) {
            Text(name).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3).frame(width: 44, alignment: .leading)
            GeometryReader { geo in
                RoundedRectangle(cornerRadius: 2).fill(color)
                    .frame(width: max(1, geo.size.width * CGFloat((value ?? 0) / scaleMax)), height: 8)
                    .frame(maxHeight: .infinity, alignment: .center)
            }
            .frame(height: 10)
            Text(value.map { Self.number($0) } ?? "\u{2013}").font(DS.font(.caption)).foregroundStyle(DS.Ink.p2)
                .frame(width: 52, alignment: .trailing)
        }
        .accessibilityHidden(true)
    }

    static func number(_ value: Double?) -> String {
        guard let value else { return "not measured yet" }
        return value.formatted(.number.precision(.fractionLength(0...2)))
    }

    @ViewBuilder
    private func reasons(_ row: ChangeRow) -> some View {
        let words = DetailModel.reasonWords(row.test.reasons)
        if !words.isEmpty {
            VStack(alignment: .leading, spacing: 2) {
                Text("Why this verdict").font(DS.font(.label, weight: .semibold)).foregroundStyle(DS.Ink.p2)
                ForEach(words, id: \.self) {
                    Text($0).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    @ViewBuilder
    private func links(_ row: ChangeRow) -> some View {
        let links = DetailModel.links(for: row.why, vault: vaultDirectory)
        if !links.isEmpty {
            HStack(spacing: 10) {
                ForEach(links, id: \.label) { link in
                    Button(link.label) { link.perform(openNote: openNote, openFile: openFile) }
                        .buttonStyle(.ds(.secondary, size: .small))
                }
            }
        }
    }

    /// The small lines at the foot: what the owner already answered, why Undo is off, what the last press did.
    @ViewBuilder
    private func notes(_ lines: [String]) -> some View {
        if !lines.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                ForEach(lines, id: \.self) { line in
                    Text(verbatim: line)
                        .font(DS.font(.label))
                        .foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    // MARK: Footer

    /// The owner's decisions on the left, each only when it applies to this change; Close on the right.
    private func footer(_ row: ChangeRow?, verified: Bool) -> some View {
        HStack(spacing: 10) {
            if let row {
                if ChangeDescription.offersUndo(row) {
                    Button("Undo") { model.askToUndo(row, verified: verified, pending: decisions.pendingUndos) }
                        .buttonStyle(.ds(.secondary, size: .small))
                        .disabled(!model.canUndo(row, verified: verified, pending: decisions.pendingUndos))
                }
                if ChangeDescription.canDispute(row) {
                    Button(Self.disputeLabel) {
                        Task { await model.markWrong(row, decisions: decisions, service: service) }
                    }
                    .buttonStyle(.ds(.secondary, size: .small))
                    .disabled(!model.canMarkWrong(row))
                }
            }
            Spacer(minLength: 0)
            Button("Close", action: onClose)
                .buttonStyle(.ds(.secondary, size: .small))
                .keyboardShortcut(.cancelAction)
        }
    }
}
