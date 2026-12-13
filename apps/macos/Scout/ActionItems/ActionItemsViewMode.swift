import Foundation

/// The view modes `scout-display.json` can name in `actionItems.defaultView`.
/// The page has one view now and ignores the value; the type stays so a
/// profile written while there were three still reads and saves unchanged.
nonisolated enum ActionItemsViewMode: String, CaseIterable, Identifiable, Hashable, Sendable {
    case list
    case board
    case topics

    var id: String { rawValue }

    static let `default`: ActionItemsViewMode = .list

    var displayName: String {
        switch self {
        case .list:  return "List"
        case .board: return "Board"
        case .topics: return "Topics"
        }
    }
}
