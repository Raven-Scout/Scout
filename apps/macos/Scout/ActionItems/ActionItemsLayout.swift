import Foundation

/// Which rows of the drawn sections are on screen. Task windows are keyed by
/// section id, so every question about rows reads the sections as built
/// (`ActionItemsPage.sections`).
nonisolated enum ActionItemsLayout {
    /// Rows "Select all" may take: the built rows of the task sections, Focus's
    /// picks included. Meetings, Digest and the Done list are left out.
    static func selectableRows(in sections: [ActionSection], windows: [UUID: TaskWindow]) -> [ActionTask] {
        sections
            .filter { ![.meetings, .digest, .done].contains($0.kind) }
            .flatMap { Array((windows[$0.id] ?? TaskWindow()).visible($0.tasks)) }
    }

    /// Every row the page shows: the built rows, plus the Done list in full.
    static func shownRows(in sections: [ActionSection], windows: [UUID: TaskWindow]) -> [ActionTask] {
        sections.flatMap { section in
            section.kind == .done ? section.tasks[...] : (windows[section.id] ?? TaskWindow()).visible(section.tasks)
        }
    }

    /// Where a reopened task lands on the page: its section and row, so the
    /// caller can open that section and grow its window to the row.
    static func revealTarget(
        in sections: [ActionSection], subject: String, shortPrefix: String?
    ) -> (section: UUID, index: Int)? {
        for section in sections where section.kind != .done {
            if let index = reopenedRow(in: section.tasks, subject: subject, shortPrefix: shortPrefix) {
                return (section.id, index)
            }
        }
        return nil
    }

    /// The open row a reopened task is now, by its tag, else by its title.
    static func reopenedRow(in tasks: [ActionTask], subject: String, shortPrefix: String?) -> Int? {
        tasks.firstIndex { task in
            guard !task.done else { return false }
            if let shortPrefix { return task.shortPrefix == shortPrefix }
            return task.matchableSubject == subject
        }
    }
}
