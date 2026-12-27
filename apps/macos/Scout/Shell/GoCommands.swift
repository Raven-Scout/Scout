import SwiftUI

// MARK: - Page metadata

/// Display data for each main-window page, shared by the sidebar, the Go
/// menu and VoiceOver, so the three can't drift apart.
nonisolated extension SidebarItem {
    var title: String {
        switch self {
        case .controlCenter: return "Control Center"
        case .health:        return "Health"
        case .sessions:      return "Sessions"
        case .actionItems:   return "Daily Briefing"
        case .questions:     return "Questions"
        case .meetings:      return "Meetings"
        case .schedules:     return "Schedules"
        case .changes:       return "Changes"
        case .lab:           return "Lab"
        case .knowledgeBase: return "Knowledge Base"
        }
    }

    var systemImage: String {
        switch self {
        case .controlCenter: return "chart.bar.doc.horizontal"
        case .health:        return "heart.text.square"
        case .sessions:      return "rectangle.stack.badge.person.crop"
        case .actionItems:   return "checklist"
        case .questions:     return "questionmark.circle"
        case .meetings:      return "calendar"
        case .schedules:     return "calendar.badge.clock"
        case .changes:       return "chart.xyaxis.line"
        case .lab:           return "flask"
        case .knowledgeBase: return "books.vertical"
        }
    }

    /// The Go menu's ⌘-number: the page's place among the keyed rows down the
    /// sidebar, both groups counted, so ⌘3 is the third row that has a key. Settings isn't a page: the
    /// Settings row at the foot opens the ⌘, window (UI audit #10). Spelled
    /// out per page, not derived from the case order: there are only nine
    /// digits, so a new page has to be given
    /// one (or `nil`, no shortcut) on purpose — this switch won't compile
    /// until it is. `AccessibilityFoundationTests` checks the keys stay unique
    /// and in sidebar order.
    var goShortcutKey: Character? {
        switch self {
        case .controlCenter: return "6"
        case .health:        return "7"
        case .sessions:      return "3"
        case .actionItems:   return "1"
        // All nine digits are taken (design D8): the Go menu lists Questions without a key.
        case .questions:     return nil
        case .meetings:      return "2"
        case .schedules:     return "8"
        case .changes:       return "9"
        case .lab:           return "4"
        case .knowledgeBase: return "5"
        }
    }

    /// The sidebar's two groups: what Scout does for the owner, unheaded,
    /// then the pages about Scout itself under a heading. Together they are
    /// `allCases`, in order.
    static let groups: [(title: String?, items: [SidebarItem])] = [
        (nil, workPages),
        ("Scout itself", systemPages),
    ]

    /// Stable identifier for UI tests: `sidebar-<page>`.
    var accessibilityIdentifier: String {
        switch self {
        case .controlCenter: return "sidebar-control-center"
        case .health:        return "sidebar-health"
        case .sessions:      return "sidebar-sessions"
        case .actionItems:   return "sidebar-action-items"
        case .questions:     return "sidebar-questions"
        case .meetings:      return "sidebar-meetings"
        case .schedules:     return "sidebar-schedules"
        case .changes:       return "sidebar-changes"
        case .lab:           return "sidebar-lab"
        case .knowledgeBase: return "sidebar-knowledge-base"
        }
    }

    /// How VoiceOver reads a row's badge ("3 need you", "1 update").
    func badgeDescription(_ count: Int) -> String {
        switch self {
        case .sessions, .changes, .lab: return "\(count) need\(count == 1 ? "s" : "") you"
        case .questions: return "\(count) open"
        default:         return "\(count)"
        }
    }
}

// MARK: - Go menu

/// The Go menu: one item per page, ⌘1–⌘9 down the sidebar, like Finder's
/// Go menu (Settings isn't a page: it is the app menu's ⌘, window). It
/// fronts the main window (reopening it if it was closed) and switches the
/// sidebar through `AppState.requestedSidebar`, the same path the menu-bar
/// panel already uses.
struct GoCommands: Commands {
    let appState: AppState
    @Environment(\.openWindow) private var openWindow

    var body: some Commands {
        // Menus are built at launch, before any window or the menu-bar panel
        // appears, so this is the one place an `openWindow` exists when
        // "Start in menu bar" suppressed the main window. Hand it over for
        // a Dock-icon click (`AppDelegate.applicationShouldHandleReopen`).
        let _ = adoptOpener()
        CommandMenu("Go") {
            GoMenuItems(appState: appState)
        }
    }

    private func adoptOpener() {
        guard appState.openMainWindow == nil else { return }
        appState.openMainWindow = { [openWindow] in openWindow(id: "main") }
    }
}

private struct GoMenuItems: View {
    let appState: AppState
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        // The sidebar's groups, with a separator between them as the sidebar has.
        ForEach(Array(SidebarItem.groups.enumerated()), id: \.offset) { index, group in
            if index > 0 { Divider() }
            ForEach(group.items, id: \.self) { item in
                Button(item.title) {
                    appState.requestedSidebar = item
                    openWindow(id: "main")
                    NSApp.activate(ignoringOtherApps: true)   // as the menu-bar panel does
                }
                .keyboardShortcut(item.goShortcutKey.map { KeyboardShortcut(KeyEquivalent($0), modifiers: .command) })
            }
        }
    }
}
