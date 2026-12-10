import AppKit
import SwiftUI

/// The page's list: up to three short sections of rows, "Needs you" first.
/// "Needs you" is always there and says so when it is empty; "Working now"
/// and "Waiting on GitHub" are drawn only when they hold something.
///
/// Rows keep their identity across refreshes, so a session that changes
/// state moves to its new section in place: the scroll position and the open
/// detail pane stay where they were.
struct SessionsSectionsView: View {
    let page: SessionsPage
    let now: Date
    @Binding var selectedID: String?
    let onOpenInClaude: () -> Void

    /// The list's own width: below `SessionRowView.stacksBelow` a row puts
    /// its buttons under its text instead of beside it.
    @State private var width: CGFloat?
    /// The list is one Tab stop; ↑ ↓ Home End move between its rows once it
    /// has the keys, and a click on a row gives it them. Without this a
    /// keyboard-only user couldn't pick a session, so couldn't reach its pane.
    @FocusState private var listFocused: Bool

    /// The rows in the order drawn, each session once: one that needs you
    /// and has helpers working is in two sections, and the arrows stop on
    /// its first row.
    static func keyboardOrder(_ page: SessionsPage) -> [String] {
        var seen: Set<String> = []
        return page.sections.flatMap { page.rows(in: $0) }.map(\.id).filter { seen.insert($0).inserted }
    }

    /// The section whose copy of `id` the arrows stop on, ring and scroll to:
    /// the first one drawn. The other copy is still selected with it.
    static func keyboardSection(of id: String, in page: SessionsPage) -> SessionsSection? {
        page.sections.first { section in page.rows(in: section).contains { $0.id == id } }
    }

    /// The session VoiceOver names as the arrow keys reach `id`.
    static func name(of id: String, in page: SessionsPage) -> String? {
        page.sections.lazy.flatMap { page.rows(in: $0) }.first { $0.id == id }?.session.displayTitle
    }

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    ForEach(page.sections) { section in
                        self.section(section)
                    }
                }
                .padding(.horizontal, 24)
                .padding(.vertical, 16)
                .frame(maxWidth: .infinity, alignment: .leading)
                .motionAnimation(.easeInOut(duration: 0.2), value: page.sections.map { page.rows(in: $0).map(\.id) })
            }
            .dsFocusContainer($listFocused)
            .keyboardListNavigation(
                when: listFocused,
                ids: { Self.keyboardOrder(page) },
                selection: $selectedID,
                announce: { Self.name(of: $0, in: page) }
            ) { id in
                proxy.scrollTo(id)
            }
        }
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
    }

    private func section(_ section: SessionsSection) -> some View {
        let rows = page.rows(in: section)
        // The row the ring marks while the list has the keys: the open one,
        // else the first, which ↓ picks from nothing.
        let ringed = KeyboardListNavigation.ringed(selectedID, in: Self.keyboardOrder(page))
        return VStack(alignment: .leading, spacing: 6) {
            TodaySectionHeader(title: section.title, note: page.headingNote(for: section))
                .padding(.horizontal, SessionRowView.inset)
            if rows.isEmpty {
                Text("Nothing needs you.")
                    .dsFont(.body, .serif)
                    .foregroundStyle(DS.Ink.p3)
                    .padding(.horizontal, SessionRowView.inset)
                    .padding(.vertical, 6)
            }
            ForEach(rows) { row in
                // A session in two sections: only its first copy is the
                // keyboard's, so one ring shows and scrolling goes to one place.
                let isKeyboardCopy = Self.keyboardSection(of: row.id, in: page) == section
                SessionRowView(
                    row: row,
                    now: now,
                    isSelected: selectedID == row.id,
                    stacked: (width ?? .infinity) < SessionRowView.stacksBelow,
                    isRinged: isKeyboardCopy && ringed == row.id,
                    onSelect: {
                        selectedID = row.id
                        // In the click's own action: set a turn later, a
                        // focus move out of the sidebar is dropped.
                        listFocused = true
                    },
                    onOpenInClaude: onOpenInClaude)
                    .id(isKeyboardCopy ? row.id : "\(section.rawValue)/\(row.id)")
                if row.id != rows.last?.id {
                    EditorialRule(color: DS.Rule.soft)
                        .padding(.horizontal, SessionRowView.inset)
                }
            }
        }
    }
}

/// One session: its title, where it is from and how long ago, then one plain
/// line saying why it is on the page. Clicking the text opens the detail
/// pane. A row that needs you carries "Open in Claude"; a row about a pull
/// request offers to open it; a working row has no button, because there is
/// nothing to do.
struct SessionRowView: View {
    let row: SessionsPageRow
    let now: Date
    var isSelected = false
    /// Buttons under the text, for a narrow list.
    var stacked = false
    /// The list's keyboard cursor is on this row (`dsCursorRing`).
    var isRinged = false
    let onSelect: () -> Void
    let onOpenInClaude: () -> Void

    @State private var hovering = false

    /// What a row keeps clear on each side, so its highlight has a margin.
    static let inset: CGFloat = 10
    static let stacksBelow: CGFloat = 620

    var body: some View {
        let layout = stacked
            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8))
            : AnyLayout(HStackLayout(alignment: .center, spacing: 12))
        layout {
            Button(action: onSelect) { text }
                .buttonStyle(.plainHit) // ds-guard: hit area — the row's text opens its details
                .dsContainerItem()
                .accessibilityHint("Shows this session's details")
                .accessibilityAddTraits(isSelected ? .isSelected : [])
            if hasActions {
                HStack(spacing: 8) { actions }
                    .fixedSize()
            }
        }
        .padding(.horizontal, Self.inset)
        .padding(.vertical, 10)
        .background {
            RoundedRectangle(cornerRadius: 6)
                .fill(DS.Paper.sunk.opacity(isSelected ? 1 : hovering ? 0.5 : 0))
        }
        .dsCursorRing(isRinged, cornerRadius: 6, outset: 0)
        .onHover { hovering = $0 }
    }

    private var text: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(row.session.displayTitle)
                .dsFont(.body, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
                .lineLimit(2)
                .multilineTextAlignment(.leading)
                .fixedSize(horizontal: false, vertical: true)
            Text(SessionsWording.meta(for: row, now: now))
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .lineLimit(1)
                .truncationMode(.tail)
            if let why {
                Text(why)
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p2)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let note = SessionsWording.outOfDateNote(row.session, now: now) {
                Text(note)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The sentence under the title. A working row says nothing more: the
    /// section it is in already does.
    private var why: String? {
        row.section == .working ? nil : SessionsWording.why(row.session, now: now)
    }

    private var pullRequestURL: URL? {
        guard row.section != .working, SessionsWording.isAboutPullRequest(row.session, now: now) else { return nil }
        return row.session.livePR?.webURL
    }

    private var hasActions: Bool { row.section == .needsYou || pullRequestURL != nil }

    @ViewBuilder
    private var actions: some View {
        if let url = pullRequestURL {
            Button("Open pull request") { NSWorkspace.shared.open(url) }
                .buttonStyle(.ds(.secondary, size: .small))
        }
        if row.section == .needsYou {
            if row.session.isInClaudeApp {
                Button("Open in Claude", action: onOpenInClaude)
                    .buttonStyle(.ds(.primary, size: .small))
                    .help(SessionOpenInClaude.help)
            } else {
                SessionResumeButton(session: row.session, role: .primary)
            }
        }
    }
}
