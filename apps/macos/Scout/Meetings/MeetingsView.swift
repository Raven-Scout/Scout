import AppKit
import SwiftUI

/// The Meetings page (the prototype's `#meetingsPg`, `renderM`): under the header, a space switch when the
/// vault has two spaces or more, today's meetings, then every series Scout tracks with its dated meetings. A row
/// opens the meeting's page on this page's own stack, under a breadcrumb rooted at "Meetings"; a link on that
/// page opens over it on the same stack.
///
/// The catalog is read off the main actor (`MeetingsCatalog.load`) when the page appears, whenever the Knowledge
/// Base's watcher scans (while the list shows; once on coming back to it from a page), when the app comes back to
/// the front and when the day changes (`DayTick`). The list stays as it is while it reloads, and the space and
/// "Show all" stay as picked.
struct MeetingsView: View {
    let scoutDirectory: URL
    /// Bumped when something asks for Meetings, so it closes the pages open over its list.
    let homeRequest: Int
    /// Today's start (`ActionItemsDay.today()`); tests fix it.
    let now: () -> Date
    /// Reads the catalog (`MeetingsCatalog.load`); tests count the reads. `@MainActor`, never a plain async
    /// closure: while it was a plain one, CI's Xcode 26.3 build crashed in the Meetings tests with
    /// "+[Swift.MainActor URLByAppendingPathComponent:]", the main actor passed where the URL belongs.
    let load: @MainActor (URL, String) async -> MeetingsCatalog?

    static let subtitle = "Every meeting series Scout tracks. Each meeting has one file with its prep, your notes and Scout's synthesis."
    static let emptyLine = "Scout tracks no meetings yet. A briefing run adds a series when a recurring meeting is on your calendar."
    static let noneTodayLine = "No tracked meetings in this space today."
    static let noFilesLine = "No meeting files in this series yet."

    @EnvironmentObject private var knowledgeBase: KnowledgeBaseService
    /// The day changes at midnight: "Today" and the reload follow it.
    @ObservedObject private var dayTick: DayTick
    /// The window's: opens a note on the Knowledge Base page.
    @Environment(\.openKBNote) private var openKBNote
    /// The window's questions, for a question's page on this stack (`BriefingStackPages.questionPage`).
    @Environment(\.questionsService) private var questionsService
    @Environment(\.questionsWriter) private var questionsWriter
    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale

    /// Nil until the first read.
    @State private var catalog: MeetingsCatalog?
    /// Bumped when the app comes to the front: the catalog is read again.
    @State private var activations = 0
    /// The space switch: nil is All.
    @State private var space: String?
    /// Series (`Series.id`) showing every meeting, not only the newest ten.
    @State private var showingAll: Set<String> = []
    /// Whether a series was opened (true) or shut (false) by hand, by `Series.id`; one not in here is open when
    /// it has a meeting today.
    @State private var openByHand: [String: Bool] = [:]
    /// The index generation the list last read at, held while a page is on top: the list under a page is not
    /// read again on every scan, only once when it shows again. Nil: the list shows and follows the index.
    @State private var heldGeneration: Int?
    @State private var stack: BriefingStack
    @State private var drafts = PageDrafts()
    @State private var editors = MeetingEditors()
    @State private var pageSlotHolder = PageSlotHolder.Box()
    @FocusState private var listFocused: Bool
    /// The cursor row (`rowIdentifier`).
    @State private var cursor: String?

    /// `space`: the space switch's first pick (nil, All, in the window; tests start on another).
    init(scoutDirectory: URL, startingRoute: BriefingRoute? = nil, homeRequest: Int,
         now: @escaping () -> Date = { ActionItemsDay.today() }, dayTick: DayTick = .shared,
         space: String? = nil,
         load: @escaping @MainActor (URL, String) async -> MeetingsCatalog? = { await MeetingsCatalog.load(scoutDirectory: $0, today: $1) }) {
        self.scoutDirectory = scoutDirectory
        self.homeRequest = homeRequest
        self.now = now
        self.load = load
        _space = State(initialValue: space)
        _dayTick = ObservedObject(wrappedValue: dayTick)
        var stack = BriefingStack()
        if let startingRoute {
            stack.push(startingRoute, resolveMeeting: ActionItemsView.meetingResolver(scoutDirectory))
        }
        _stack = State(initialValue: stack)
    }

    // MARK: - What the page shows (pure)

    /// Today (or a later day): "prep ready", or "synthesis written" once it has one; an earlier day:
    /// "synthesis written" or "no synthesis"; then "1 note" / "N notes" when it has notes. Nothing without a summary.
    nonisolated static func rowTags(_ meeting: MeetingsCatalog.Meeting, today: String) -> [String] {
        guard let summary = meeting.summary else { return [] }
        var tags: [String]
        if summary.hasSynthesis {
            tags = ["synthesis written"]
        } else {
            tags = [meeting.date >= today ? "prep ready" : "no synthesis"]
        }
        if summary.noteCount > 0 {
            tags.append(summary.noteCount == 1 ? "1 note" : "\(summary.noteCount) notes")
        }
        return tags
    }

    /// "1 meeting", "3 meetings".
    nonisolated static func countLabel(_ count: Int) -> String {
        count == 1 ? "1 meeting" : "\(count) meetings"
    }

    /// The newest `MeetingsCatalog.readPerSeries` until "Show all" is asked for.
    nonisolated static func shown(_ series: MeetingsCatalog.Series, showAll: Bool) -> [MeetingsCatalog.Meeting] {
        showAll ? series.meetings : Array(series.meetings.prefix(MeetingsCatalog.readPerSeries))
    }

    /// Today's meetings and the series in `space` (nil: all).
    nonisolated static func filtered(_ catalog: MeetingsCatalog, space: String?)
        -> (today: [MeetingsCatalog.Meeting], series: [MeetingsCatalog.Series]) {
        guard let space else { return (catalog.today, catalog.series) }
        return (catalog.today.filter { $0.space == space }, catalog.series.filter { $0.space == space })
    }

    /// The ref a row opens: target the path, name the series name, time from the summary, no status.
    nonisolated static func ref(_ meeting: MeetingsCatalog.Meeting, series: MeetingsCatalog.Series) -> MeetingRef {
        MeetingRef(target: meeting.path, name: series.name, time: meeting.summary?.time, status: nil)
    }

    /// The space switch's pick after a reload: kept while the vault still has it among two spaces or more, else
    /// All (nil).
    nonisolated static func keptSpace(_ space: String?, in spaces: [String]) -> String? {
        guard let space, spaces.count >= 2, spaces.contains(space) else { return nil }
        return space
    }

    /// What VoiceOver says as the cursor reaches a row: "Platform standup, Tue, Dec 1".
    nonisolated static func announcement(series: String, when: String) -> String {
        "\(series), \(when)"
    }

    nonisolated enum RowPlace: Sendable { case today, series }

    /// A row's identity in the list (and for tests): a meeting of today shows twice, under Today and its series.
    nonisolated static func rowIdentifier(_ place: RowPlace, path: String) -> String {
        "meetings-row \(place == .today ? "today" : "series") \(path)"
    }

    // MARK: - Body

    var body: some View {
        ZStack {
            listPage
                // Under a page the list stays alive, so its scroll, folds and cursor are there on Back, but
                // nothing reaches it: not the pointer, not Tab, not VoiceOver.
                .opacity(stack.top == nil ? 1 : 0)
                .disabled(stack.top != nil)
                .accessibilityHidden(stack.top != nil)
                .allowsHitTesting(stack.top == nil)
            if let top = stack.top {
                page(for: top)
                    .id(stack.topID)
                    .background(DS.Paper.base)
            }
        }
        // The page slot's key holder, outside the page's `.id`: Esc between one page and the next goes Back.
        .background { PageSlotHolder(holder: pageSlotHolder) { if stack.top != nil { stack.back() } } }
        .onAppear {
            // Opened with a page on top: the list under it holds this generation (`stackChanged`).
            if stack.top != nil { heldGeneration = knowledgeBase.indexGeneration }
            knowledgeBase.load()
        }
        // The holder's editors are let go of when the page goes for good (a sidebar switch), as when their pages
        // leave the stack: saved, and a failed save is told.
        .onDisappear { BriefingStackPages.stackGone(editors: editors) }
        .task(id: LoadKey(generation: heldGeneration ?? knowledgeBase.indexGeneration, activation: activations,
                          today: today)) {
            // A cancelled read gives nil: the list keeps what it shows.
            guard let read = await load(scoutDirectory, today) else { return }
            if read != catalog { catalog = read }
        }
        .onChange(of: catalog?.spaces) { _, spaces in
            if let spaces { space = Self.keptSpace(space, in: spaces) }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            activations += 1
        }
        .onChange(of: stack) { old, new in stackChanged(from: old, to: new) }
        .onChange(of: listFocused) { _, focused in
            if focused, stack.top != nil { listFocused = false }
        }
        .onChange(of: homeRequest) { _, _ in stack.popToList() }
    }

    private struct LoadKey: Equatable {
        let generation: Int
        let activation: Int
        let today: String
    }

    /// "yyyy-MM-dd" of `now` in the page's calendar.
    private var today: String { ActionItemsDay.stem(for: now(), timeZone: calendar.timeZone) }

    private var listPage: some View {
        VStack(spacing: 0) {
            header
            list
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Meetings")
                .dsFont(.display, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
                .fixedSize()
                .accessibilityAddTraits(.isHeader)
            Text(Self.subtitle)
                .dsFont(.label)
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
        }
        // The prototype's `.head { padding: 22px 32px 14px }`.
        .padding(.top, 22)
        .padding(.bottom, 14)
        .padding(.horizontal, 32)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DS.Paper.base)
        .overlay(alignment: .bottom) { EditorialRule() }
    }

    // MARK: - The list

    /// The space the list shows: the one picked while the vault still has it and two spaces or more.
    private func shownSpace(_ catalog: MeetingsCatalog) -> String? {
        Self.keptSpace(space, in: catalog.spaces)
    }

    private func isOpen(_ series: MeetingsCatalog.Series) -> Bool {
        openByHand[series.id] ?? series.meetings.contains { $0.date == today }
    }

    /// One drawn row: where it sits, its meeting and its series, and its when column.
    private struct Row {
        let id: String
        let meeting: MeetingsCatalog.Meeting
        let series: MeetingsCatalog.Series
        let when: String
    }

    /// The series of each meeting of today, by its space and slug.
    private func seriesOf(_ meeting: MeetingsCatalog.Meeting, in catalog: MeetingsCatalog) -> MeetingsCatalog.Series? {
        catalog.series.first { $0.space == meeting.space && $0.slug == meeting.slug }
    }

    private func todayRows(_ catalog: MeetingsCatalog, space: String?) -> [Row] {
        Self.filtered(catalog, space: space).today.compactMap { meeting in
            seriesOf(meeting, in: catalog).map {
                Row(id: Self.rowIdentifier(.today, path: meeting.path), meeting: meeting, series: $0,
                    when: meeting.summary?.time ?? "Today")
            }
        }
    }

    private func seriesRows(_ series: MeetingsCatalog.Series) -> [Row] {
        Self.shown(series, showAll: showingAll.contains(series.id)).map {
            Row(id: Self.rowIdentifier(.series, path: $0.path), meeting: $0, series: series, when: when($0))
        }
    }

    /// Every row the arrow keys walk, top to bottom: today's, then each open series'.
    private var navigableRows: [Row] {
        guard let catalog else { return [] }
        let space = shownSpace(catalog)
        return todayRows(catalog, space: space)
            + Self.filtered(catalog, space: space).series.filter(isOpen).flatMap(seriesRows)
    }

    private var list: some View {
        ScrollViewReader { proxy in
            ThinScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    listContent
                }
                // The prototype's `.scroll { padding: 20px 32px 40px }`.
                .padding(.horizontal, 32)
                .padding(.top, 20)
                .padding(.bottom, 40)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .dsFocusContainer($listFocused, showsCursor: listOwnsKeys)
            .keyboardListNavigation(
                when: listOwnsKeys,
                ids: { navigableRows.map(\.id) },
                selection: $cursor,
                announce: { id in navigableRows.first { $0.id == id }.map { Self.announcement(series: $0.series.name, when: $0.when) } }
            ) { id in
                proxy.scrollTo(id)
            }
            // Return or Space opens the cursor row's meeting.
            .onKeyPress(keys: [.return, .space], phases: .down) { press in
                guard listOwnsKeys, press.modifiers.isEmpty, let cursor,
                      let row = navigableRows.first(where: { $0.id == cursor }) else { return .ignored }
                open(row)
                return .handled
            }
            .onKeyPress(.escape) {
                // A page just opened from here: the list keeps the keys until the page takes them, a turn
                // later. An Esc in that turn goes Back.
                if stack.top != nil {
                    guard listFocused else { return .ignored }
                    stack.back()
                    return .handled
                }
                guard listOwnsKeys, cursor != nil else { return .ignored }
                cursor = nil
                return .handled
            }
            .dsFocusOnAppear($listFocused)
        }
    }

    private var listOwnsKeys: Bool { stack.top == nil && listFocused }

    @ViewBuilder
    private var listContent: some View {
        if let catalog {
            if catalog.series.isEmpty {
                emptyLine(Self.emptyLine)
            } else {
                let space = shownSpace(catalog)
                let ringed = KeyboardListNavigation.ringed(cursor, in: navigableRows.map(\.id))
                if catalog.spaces.count >= 2 {
                    let options: [(label: String, value: String?)] =
                        [(label: "All", value: nil)]
                        + catalog.spaces.map { (label: MeetingsCatalog.spaceLabel($0), value: $0) }
                    EditorialSegmentedControl(selection: $space, options: options, accessibilityLabel: "Space")
                }
                todaySection(todayRows(catalog, space: space), ringed: ringed)
                seriesSection(Self.filtered(catalog, space: space).series, ringed: ringed)
            }
        } else {
            ProgressView()
                .frame(maxWidth: .infinity)
                .padding(.top, 40)
        }
    }

    /// The prototype's `h2.sh`: an uppercase label with its count.
    private func sectionHeader(_ title: String, count: Int) -> some View {
        SectionHeading(title: title, count: "\(count)", isHeader: true)
            .padding(.bottom, 8)
    }

    /// The prototype's `.empty`.
    private func emptyLine(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.body))
            .foregroundStyle(DS.Ink.p3)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 18)
            .padding(.vertical, 14)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func todaySection(_ rows: [Row], ringed: String?) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            sectionHeader("Today", count: rows.count)
            if rows.isEmpty {
                emptyLine(Self.noneTodayLine)
            } else {
                rowList(rows, ringed: ringed, dimsPast: true)
                    .clipShape(RoundedRectangle(cornerRadius: 12))
                    .editorialCard(padding: 0, cornerRadius: 12)
            }
        }
    }

    private func seriesSection(_ series: [MeetingsCatalog.Series], ringed: String?) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            sectionHeader("Series", count: series.count)
            VStack(alignment: .leading, spacing: 10) {
                ForEach(series) { item in
                    seriesCard(item, ringed: ringed)
                }
            }
        }
    }

    /// The prototype's `details.series`: a header that opens and shuts it, then its meetings.
    private func seriesCard(_ series: MeetingsCatalog.Series, ringed: String?) -> some View {
        let open = isOpen(series)
        let rows = open ? seriesRows(series) : []
        return VStack(alignment: .leading, spacing: 0) {
            Button {
                withMotion(.easeInOut(duration: 0.15)) { openByHand[series.id] = !open }
            } label: {
                seriesHead(series, open: open)
            }
            .buttonStyle(.plainHit) // ds-guard: hit area, the series' header opens and shuts it
            .accessibilityLabel(seriesLabel(series))
            .accessibilityValue(open ? "Expanded" : "Collapsed")
            if open {
                VStack(alignment: .leading, spacing: 0) {
                    if rows.isEmpty {
                        emptyLine(Self.noFilesLine)
                    } else {
                        rowList(rows, ringed: ringed)
                    }
                    if series.meetings.count > rows.count {
                        Button("Show all \(series.meetings.count)") {
                            showingAll.insert(series.id)
                        }
                        .buttonStyle(.ds(.quiet, size: .small))
                        .padding(.horizontal, 14)
                        .padding(.vertical, 8)
                        // Across the card, as the rules between rows.
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .overlay(alignment: .top) { EditorialRule() }
                    }
                }
                .overlay(alignment: .top) { EditorialRule() }
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: 12))
        .editorialCard(padding: 0, cornerRadius: 12)
    }

    private func seriesHead(_ series: MeetingsCatalog.Series, open: Bool) -> some View {
        HStack(alignment: .center, spacing: 10) {
            Text(verbatim: "›")
                .font(DS.font(.body))
                .foregroundStyle(DS.Ink.p3)
                .rotationEffect(.degrees(open ? 90 : 0))
                .frame(width: 12)
                .accessibilityHidden(true)
            // The prototype's 17 for the series name: `.title` (18), one step over the rows' `.headline`.
            Text(series.name)
                .dsFont(.title, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
                .lineLimit(1)
            SpaceChip(space: series.space)
            Text(Self.countLabel(series.meetings.count))
                .dsTag(.mono)
            Spacer(minLength: 8)
            if let match = series.match {
                Text("matches \"\(match)\"")
                    .dsTag(.mono)
                    .lineLimit(1)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .contentShape(Rectangle())
    }

    private func seriesLabel(_ series: MeetingsCatalog.Series) -> String {
        var parts = [series.name, MeetingsCatalog.spaceLabel(series.space), Self.countLabel(series.meetings.count)]
        if let match = series.match { parts.append("matches \"\(match)\"") }
        return parts.joined(separator: ", ")
    }

    /// A series row's day: "Today 09:30" (or "Today"), else "Tue, Dec 1".
    private func when(_ meeting: MeetingsCatalog.Meeting) -> String {
        guard meeting.date == today else {
            return BriefingBreadcrumb.meetingDay(meeting.date, calendar: calendar, locale: locale)
        }
        return ["Today", meeting.summary?.time].compactMap { $0 }.joined(separator: " ")
    }

    /// A meeting of today's list that is over: its file has a Synthesis, which Scout writes after the meeting
    /// (the run that marks the day's rail row "done").
    nonisolated static func isPast(_ meeting: MeetingsCatalog.Meeting) -> Bool {
        meeting.summary?.hasSynthesis == true
    }

    /// Rows on one surface, a hairline between two (the prototype's `.list`). `dimsPast`: today's list, where
    /// a meeting that is over is dimmed as on the rail.
    private func rowList(_ rows: [Row], ringed: String?, dimsPast: Bool = false) -> some View {
        let first = rows.first?.id
        return VStack(alignment: .leading, spacing: 0) {
            ForEach(rows, id: \.id) { row in
                MeetingRowView(when: row.when, title: row.series.name, space: row.meeting.space,
                               tags: Self.rowTags(row.meeting, today: today),
                               isCursor: cursor == row.id, isRinged: ringed == row.id, identifier: row.id) {
                    // The cursor row on Back; the list takes the keys back then (`stackChanged`).
                    cursor = row.id
                    open(row)
                }
                .opacity(dimsPast && Self.isPast(row.meeting) ? DS.Opacity.dimmed : 1)
                .id(row.id)
                .overlay(alignment: .top) {
                    if row.id != first { EditorialRule() }
                }
            }
        }
    }

    // MARK: - The page stack

    private func open(_ row: Row) {
        push(.meeting(Self.ref(row.meeting, series: row.series)))
    }

    private func push(_ route: BriefingRoute) {
        stack.push(route, resolveMeeting: ActionItemsView.meetingResolver(scoutDirectory))
    }

    /// A link on a page here: a meeting file opens its page, anything else the note page, on this stack. A link
    /// to an action item's context note opens as a note too: this page has no day's action items (Decision 16).
    private func openNote(_ target: String) {
        push(BriefingLinkRoute.route(for: target, in: [],
                                     resolveMeeting: ActionItemsView.meetingResolver(scoutDirectory)))
    }

    private var stackPages: BriefingStackPages {
        BriefingStackPages(stack: $stack, scoutDirectory: scoutDirectory, editors: editors,
                           holder: pageSlotHolder, openNote: openNote, openKBNote: openKBNote)
    }

    @ViewBuilder
    private func page(for route: BriefingRoute) -> some View {
        let today = self.today
        let crumbs = BriefingBreadcrumb.crumbs(
            stack.path, root: .meetings, today: today,
            dayLabel: { BriefingBreadcrumb.meetingDay($0, calendar: calendar, locale: locale) },
            meetingTitle: stackPages.meetingTitle(at:),
            questionTitle: BriefingStackPages.questionTitle(questionsService)
        ) { _ in nil }
        switch route {
        case .meeting(let meeting):
            // No Status: it shows only on a page opened from the Daily Briefing's rail row (Decision 14).
            stackPages.meetingPage(meeting, route: route, today: today, crumbs: crumbs, railRows: [])
        case .note(let target):
            stackPages.notePage(target, crumbs: crumbs)
        case .question(let id):
            // Nothing on this page opens one; drawn as on every stack. No day here: its action item row opens
            // the context note.
            stackPages.questionPage(id, route: route, crumbs: crumbs, questions: questionsService,
                                    write: questionsWriter.map(QuestionsView.write(through:)), drafts: drafts)
        case .item, .digest:
            // Nothing here opens one (`openNote` never gives it): go back rather than show an empty page.
            Color.clear.onAppear { stack.back() }
        }
    }

    /// The pages' drafts, editors and keys, as on every page stack; the last page closed puts the keys back on
    /// the list, its cursor on the row it was opened from.
    private func stackChanged(from old: BriefingStack, to new: BriefingStack) {
        // The list under a page holds the generation it read at; shown again, it follows (and reads once if
        // the index moved meanwhile).
        if new.top == nil {
            heldGeneration = nil
        } else if heldGeneration == nil {
            heldGeneration = knowledgeBase.indexGeneration
        }
        if BriefingStackPages.stackChanged(from: old, to: new, drafts: drafts, editors: editors,
                                           holder: pageSlotHolder) {
            return
        }
        guard old.top != nil else { return }
        // A turn later: the list is enabled again only once this update lands.
        DispatchQueue.main.async { listFocused = true }
    }
}
