import SwiftUI

/// Which change's detail is open.
struct ChangeSelection: Identifiable, Equatable {
    let id: String
}

/// The Changes tab: what Scout changed about how it works, in words the owner can read cold, and the few changes
/// that need his say.
///
/// Top to bottom: the title with a one-line status, "Needs you" (at most five rows, the sidebar badge's count),
/// "This week", "Did it help?", "You and Scout this week" (the trend behind "Show trend"), and the history as
/// collapsed weeks with the older rules changed without asking as one grey line at its foot. Everything is read
/// through `ChangesService`; the owner's decisions go through `ChangesDecisions` and never touch a file.
struct ChangesView: View {
    @EnvironmentObject var service: ChangesService
    @EnvironmentObject var decisions: ChangesDecisions
    /// Where the vault is: the review sheet reads a pending governance file from under it (read-only).
    var vaultDirectory: URL? = nil
    /// The clock and calendar, passed in so a test can pin the day.
    var now: () -> Date = { Date() }
    var calendar: Calendar = .current
    /// A change to Scout's own code waits on the Health page: the status line says so, with a link there.
    var ownCodeWaiting: Bool = false
    /// Opens the Health page.
    var openHealth: () -> Void = {}

    @StateObject private var detailModel = ChangeDetailModel()
    /// The change whose detail is open.
    @State private var opened: ChangeSelection?
    /// The history's open weeks, by their first day.
    @State private var expanded: Set<Date> = []
    /// The line the arrow keys are on while the history has the keyboard focus.
    @State private var cursorID: String?
    /// The history's own focus: one Tab stop for every line, the arrow keys move between them.
    @FocusState private var listFocused: Bool
    /// Opens a Knowledge Base note by vault-relative path; set by the main window.
    @Environment(\.openKBNote) private var openKBNote

    static let noChangesMessage = "No changes recorded yet."
    static let nothingEarlierMessage = "Nothing changed before this week."
    static let unsupportedMessage = "Update Scout's engine to see this page."
    static let unverifiedBanner = "Scout couldn't confirm this history just now, so Undo is off."
    static let defaultSubtitle = "What Scout changed about how it works."
    static let historyHeading = "Earlier"

    var body: some View {
        ScrollViewReader { proxy in
            page
                .onChange(of: cursorID) { _, id in
                    if let id, listFocused { proxy.scrollTo(id) }
                }
        }
    }

    private var page: some View {
        let snapshot = service.snapshot
        let anchor = Self.anchor(snapshot, now: now(), calendar: calendar)
        return ScrollView {
            // A VStack, not a LazyVStack: the same height-estimation loop as #83.
            VStack(alignment: .leading, spacing: 16) {
                header(snapshot, anchor: anchor)
                NeedsYouSection(items: NeedsYou.items(snapshot: snapshot, consent: decisions.consent),
                                vaultDirectory: vaultDirectory, decisions: decisions, service: service,
                                onOpen: { id in snapshot.map { open(id, in: $0.changes.changes) } })
                content(anchor: anchor)
            }
            .frame(maxWidth: 920, alignment: .leading)
            .padding(.horizontal, 42)
            .padding(.top, 28)
            .padding(.bottom, 64)
            .frame(maxWidth: .infinity, alignment: .center)
        }
        .scrollIndicators(.visible)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
        .sheet(item: $opened) { selection in
            ChangeDetailView(
                changeID: selection.id, vaultDirectory: vaultDirectory, model: detailModel,
                decisions: decisions, service: service,
                openNote: { openKBNote?($0) },
                openFile: { NSWorkspace.shared.open($0) },
                onClose: { opened = nil })
        }
        .task {
            // AppState reads at launch; this covers a window opened before the engine was ready.
            if case .idle = service.state { await service.refresh() }
            // The owner's out-of-vault answer: read when the tab appears, and again after each refresh.
            _ = await decisions.perform(.consentShow)
        }
        .onChange(of: service.snapshot) { _, _ in
            Task { _ = await decisions.perform(.consentShow) }
        }
    }

    /// The question shows only once the engine has said "not asked"; unread or unreadable shows nothing.
    static func showsConsentCard(_ answer: ConsentAnswer) -> Bool { answer == .notAsked }

    // MARK: - Header

    private func header(_ snapshot: ChangesSnapshot?, anchor: Date) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Changes")
                .dsFont(.display, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
            Text(NeedsYou.status(snapshot: snapshot, consent: decisions.consent, anchor: anchor, calendar: calendar,
                                 ownCodeWaiting: ownCodeWaiting)
                 ?? Self.defaultSubtitle)
                .font(DS.font(.body))
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
            if ownCodeWaiting, snapshot != nil {
                Button("Open Health", action: openHealth)
                    .buttonStyle(.ds(.link, size: .small))
                    .help("Open the Health page")
            }
        }
        .padding(.bottom, 6)
        .overlay(alignment: .bottom) { EditorialRule() }
    }

    // MARK: - Content

    @ViewBuilder
    private func content(anchor: Date) -> some View {
        switch service.state {
        case .idle, .loading:
            ProgressView()
                .frame(maxWidth: .infinity, alignment: .center)
                .padding(.top, 60)
        case .unsupported:
            Text(Self.unsupportedMessage)
                .font(DS.font(.body))
                .foregroundStyle(DS.Ink.p2)
                .padding(.top, 24)
        case .failed(let message):
            VStack(alignment: .leading, spacing: 10) {
                Text(message)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Status.err)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Retry") { Task { await service.refresh() } }
                    .buttonStyle(.ds(.primary, size: .small))
            }
            .padding(.top, 24)
        case .loaded(let snapshot):
            loaded(snapshot, anchor: anchor)
        }
    }

    @ViewBuilder
    private func loaded(_ snapshot: ChangesSnapshot, anchor: Date) -> some View {
        let rows = snapshot.changes.changes
        if let problem = service.refreshProblem {
            Text(Self.refreshBanner(problem))
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
        }
        ForEach(Self.bannerTitles(for: snapshot.changes), id: \.self) { title in
            DSBanner(tone: .warning, title: title)
        }
        ThisWeekCard(week: ChangeWeeks.thisWeek(rows, anchor: anchor, calendar: calendar),
                     testing: snapshot.digest.testing,
                     testingCount: ThisWeekCard.testingCount(rows: rows, listed: snapshot.digest.testing.count),
                     flagged: snapshot.changes.governanceBypassed,
                     showsFlagged: Self.showsFlagged(snapshot.changes),
                     anchor: anchor, calendar: calendar,
                     canOpen: ChangeDescription.hasMoreThanItsRow,
                     onOpen: { open($0, in: rows) })
        DidItHelpCard(paragraph: DidItHelp.paragraph(TrialCounts(rows)))
        EngagementCard(snapshot: snapshot, today: now(), calendar: calendar, onSelect: { open($0, in: rows) })
        history(snapshot, anchor: anchor)
    }

    // MARK: - The history

    @ViewBuilder
    private func history(_ snapshot: ChangesSnapshot, anchor: Date) -> some View {
        let rows = snapshot.changes.changes
        let lines = ChangeWeeks.history(rows, anchor: anchor, calendar: calendar)
        let ids = Self.navigableIDs(lines, expanded: expanded)
        VStack(alignment: .leading, spacing: 10) {
            Text(Self.historyHeading)
                .dsFont(.headline, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
            if rows.isEmpty {
                Text(Self.noChangesMessage)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
            } else if lines.isEmpty {
                Text(Self.nothingEarlierMessage)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
            } else {
                let ringed = KeyboardListNavigation.ringed(cursorID, in: ids)
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(lines) { line in
                        switch line {
                        case .week(let week):
                            weekBlock(week, anchor: anchor, ringed: ringed)
                        case .quiet(_, _, let first, let last):
                            Text(ChangeWeeks.quietLine(first: first, last: last, anchor: anchor, calendar: calendar))
                                .font(DS.font(.caption))
                                .foregroundStyle(DS.Ink.p3)
                                .padding(.vertical, 2)
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .editorialCard()
                // ↑ ↓ Home End step through the weeks and open changes; Return opens or closes a week, or opens a change.
                .dsFocusContainer($listFocused)
                .keyboardListNavigation(
                    when: listFocused,
                    ids: { ids },
                    selection: $cursorID,
                    announce: { id in Self.spokenLabel(id, lines: lines, anchor: anchor, calendar: calendar) }
                )
                .onKeyPress(.return) {
                    guard listFocused, let id = KeyboardListNavigation.ringed(cursorID, in: ids) else { return .ignored }
                    if let week = Self.week(id, in: lines) {
                        toggle(week)
                        return .handled
                    }
                    guard ChangeDescription.opens(id, in: rows) else { return .ignored }
                    opened = ChangeSelection(id: id)
                    return .handled
                }
            }
            if Self.showsFlagged(snapshot.changes) {
                BypassedStrip(items: snapshot.changes.governanceBypassed, part: .before, anchor: anchor,
                              calendar: calendar,
                              canOpen: { ChangeDescription.opens($0, in: rows) },
                              onOpen: { open($0, in: rows) })
            }
        }
    }

    private func weekBlock(_ week: ChangeWeek, anchor: Date, ringed: String?) -> some View {
        let isOpen = expanded.contains(week.first)
        let id = Self.weekID(week)
        return VStack(alignment: .leading, spacing: 8) {
            Button {
                cursorID = id
                // In the click's own action (see `SchedulesMasterTable.row`).
                listFocused = true
                toggle(week)
            } label: {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    Text(ChangeWeeks.span(first: week.first, last: week.last, anchor: anchor, calendar: calendar))
                        .font(DS.font(.label, weight: .semibold))
                        .foregroundStyle(DS.Ink.p1)
                        .frame(minWidth: 130, alignment: .leading)
                    Text(ChangeWeeks.countLine(week))
                        .font(DS.font(.label))
                        .foregroundStyle(DS.Ink.p2)
                    Spacer(minLength: 8)
                    Image(systemName: isOpen ? "chevron.down" : "chevron.right")
                        .foregroundStyle(DS.Ink.p3)
                        .accessibilityHidden(true)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .dsContainerItem()
            .dsCursorRing(ringed == id, cornerRadius: 6)
            .id(id)
            .accessibilityLabel(Self.weekLabel(week, anchor: anchor, calendar: calendar))
            .accessibilityHint(isOpen ? "Closes the week" : "Opens the week")
            if isOpen {
                ForEach(week.groups) { part in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(part.group.heading(part.rows.count))
                            .font(DS.font(.caption, weight: .semibold))
                            .foregroundStyle(DS.Ink.p2)
                        ForEach(part.rows) { row in
                            // A change with nothing more to say than its line is not a button.
                            ChangeCard(row: row, onOpen: ChangeDescription.hasMoreThanItsRow(row) ? {
                                cursorID = row.id
                                listFocused = true
                                opened = ChangeSelection(id: row.id)
                            } : nil, now: anchor, calendar: calendar)
                            .dsContainerItem()
                            .dsCursorRing(ringed == row.id, cornerRadius: 6)
                            .id(row.id)
                        }
                    }
                    .padding(.leading, 14)
                }
            }
        }
    }

    private func toggle(_ week: ChangeWeek) {
        if expanded.contains(week.first) { expanded.remove(week.first) } else { expanded.insert(week.first) }
    }

    /// Opens a change's detail, from a line, a dot on the trend or a flagged edit. A change that is no longer in the
    /// list, or has nothing more to say than its line, opens nothing.
    private func open(_ id: String, in rows: [ChangeRow]) {
        guard ChangeDescription.opens(id, in: rows) else { return }
        opened = ChangeSelection(id: id)
    }

    // MARK: - Pure rules

    /// The day "this week" ends on: the digest's last day once read, else today.
    static func anchor(_ snapshot: ChangesSnapshot?, now: Date, calendar: Calendar) -> Date {
        ChangeWeeks.anchor(digestDays: snapshot?.digest.days.map(\.date) ?? [], now: now, calendar: calendar)
    }

    /// The rules changed without asking are shown once the history is confirmed, or whenever the engine sent them.
    /// While it is unconfirmed and the engine sent nothing, the banner already says so: stay quiet.
    static func showsFlagged(_ changes: ChangesDocument) -> Bool {
        changes.verified || changes.governanceBypassed != nil
    }

    static func weekID(_ week: ChangeWeek) -> String { "week-\(week.index)" }

    /// The history's lines the arrow keys stop on: each week, and each change of an open week, in reading order.
    static func navigableIDs(_ lines: [HistoryLine], expanded: Set<Date>) -> [String] {
        lines.flatMap { line -> [String] in
            guard case .week(let week) = line else { return [] }
            let open = expanded.contains(week.first) ? week.groups.flatMap { $0.rows.map(\.id) } : []
            return [weekID(week)] + open
        }
    }

    static func week(_ id: String, in lines: [HistoryLine]) -> ChangeWeek? {
        for line in lines {
            if case .week(let week) = line, weekID(week) == id { return week }
        }
        return nil
    }

    /// "Nov 26 to Dec 2: 8 changes · 1 to how Scout works for you".
    static func weekLabel(_ week: ChangeWeek, anchor: Date, calendar: Calendar) -> String {
        "\(ChangeWeeks.span(first: week.first, last: week.last, anchor: anchor, calendar: calendar)): \(ChangeWeeks.countLine(week))"
    }

    static func spokenLabel(_ id: String, lines: [HistoryLine], anchor: Date, calendar: Calendar) -> String? {
        if let week = week(id, in: lines) { return weekLabel(week, anchor: anchor, calendar: calendar) }
        for line in lines {
            if case .week(let week) = line, let row = week.rows.first(where: { $0.id == id }) {
                return ChangeCard.spokenLabel(row)
            }
        }
        return nil
    }

    /// The grey line over a snapshot a later refresh couldn't replace.
    static func refreshBanner(_ problem: String) -> String {
        "Couldn't refresh this page: \(problem) Showing what Scout read last."
    }

    /// The banners over a loaded history: only that it couldn't be confirmed.
    static func bannerTitles(for changes: ChangesDocument) -> [String] {
        changes.verified ? [] : [unverifiedBanner]
    }

    /// The sidebar badge: everything in the page's "Needs you" section (changes waiting for the owner's OK, changes
    /// that look harmful, and the one-time question while it is unanswered), the rows behind "Show N more" included.
    /// Change rows count only from a loaded snapshot; the question counts once the engine has said "not asked".
    static func needsYouCount(_ state: ChangesService.State, consent: ConsentAnswer = .unknown) -> Int {
        var snapshot: ChangesSnapshot?
        if case .loaded(let loaded) = state { snapshot = loaded }
        return NeedsYou.items(snapshot: snapshot, consent: consent).count
    }
}
