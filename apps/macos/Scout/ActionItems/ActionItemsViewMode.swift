import Foundation

/// The view modes `scout-display.json` can name in `actionItems.defaultView`.
/// The page offers two of them (`offeredCases`). Topics is no longer a view;
/// the case stays so a profile that names it still reads and saves unchanged,
/// and opens the List.
nonisolated enum ActionItemsViewMode: String, CaseIterable, Identifiable, Hashable, Sendable {
    case list
    case board
    case topics

    var id: String { rawValue }

    static let `default`: ActionItemsViewMode = .list

    /// What the page's switch and Settings let the reader pick.
    static let offeredCases: [ActionItemsViewMode] = [.list, .board]

    /// The view the page draws for this value.
    var offered: ActionItemsViewMode { Self.offeredCases.contains(self) ? self : .default }

    var displayName: String {
        switch self {
        case .list:  return "List"
        case .board: return "Board"
        case .topics: return "Topics"
        }
    }
}
