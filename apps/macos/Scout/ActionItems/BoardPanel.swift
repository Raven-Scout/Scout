import Combine
import Foundation

/// The details panel over the Board: which item it shows, and whether leaving
/// it now would lose something.
///
/// A write takes a moment, and the panel can change under it: another item's
/// details can be open by the time it returns. So every write names the panel
/// it came from, and only that panel is closed, or told of the failure.
@MainActor
final class BoardPanel: ObservableObject {
    @Published var item: OpenBoardItem? {
        didSet { if item?.id != oldValue?.id { hasDraft = false } }
    }
    /// A comment in the panel is typed but not saved.
    @Published var hasDraft = false
    /// Writes under way, by the panel they came from.
    @Published private var writes: [UUID: Int] = [:]

    /// A write from the open panel is under way.
    var isSaving: Bool { item.map { writes[$0.id] != nil } ?? false }

    /// Why the panel can't go to something else now, or nil when it can.
    var staysBecause: String? {
        if isSaving { return "Still saving. Try again in a moment." }
        if hasDraft { return "Send or cancel your comment first." }
        return nil
    }

    /// Follows the open item through a changed file. One that is gone closes
    /// the panel, but not over a comment that isn't saved, or a write whose
    /// outcome the panel still has to show.
    func follow(in columns: [ActionBoardColumn]) {
        guard let open = item else { return }
        if let next = open.followed(in: columns) {
            item = next
        } else if staysBecause == nil {
            item = nil
        }
    }

    /// Runs a write from the panel `id`, then closes that panel when the write
    /// finished with its item. `settle` brings the panel in line with the file
    /// as it is after a failure. The card shows a failure itself, so `report`
    /// gets it only when that panel is no longer open.
    func perform(
        _ op: WriteOp, from id: UUID,
        write: @MainActor () async throws -> Void,
        settle: () -> Void,
        report: (Error) -> Void
    ) async throws {
        writes[id, default: 0] += 1
        do {
            try await write()
        } catch {
            finished(id)
            settle()
            if item?.id != id { report(error) }
            throw error
        }
        finished(id)
        if OpenBoardItem.closes(after: op), item?.id == id { item = nil }
    }

    private func finished(_ id: UUID) {
        let left = (writes[id] ?? 1) - 1
        writes[id] = left > 0 ? left : nil
    }
}
