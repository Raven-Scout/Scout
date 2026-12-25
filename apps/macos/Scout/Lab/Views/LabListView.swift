import SwiftUI

/// The Lab tab's fixed words.
nonisolated enum LabListCopy {
    static let subtitle = "Scout's research"
    static let empty = "No research threads yet. Scout proposes some in its next research run."
    static let engineTooOld = "The Lab needs a newer version of Scout. Update Scout to see your research."
    static let engineUnavailable = "Scout is getting ready. The Lab will be here in a moment."
    /// A failed read of the list, in plain words; what the engine said is behind
    /// "Technical details" (`failedDetails`).
    static let failedTitle = "Scout couldn't read the Lab just now."
    /// The engine's own words for a failed read, without its "Error: " prefix.
    static func failedDetails(_ m: String) -> String {
        let prefix = "Error: "
        return m.hasPrefix(prefix) ? String(m.dropFirst(prefix.count)) : m
    }
    /// The mark on a row the engine couldn't read cleanly.
    static let broken = "May be incomplete"
    /// The mark on a row with an experiment planned or running.
    static let experiment = "Experiment"
    /// The mark on a row with replies from Scout not yet read.
    static func scoutReplied(_ count: Int) -> String {
        count == 1 ? "Scout replied" : "Scout replied \(count) times"
    }
    /// On a proposal card: open the thread before answering.
    static let readFirst = "Read first"
    // The walkthrough behind the header link (`LabWalkthroughPanel`).
    static let howItWorks = "How the Lab works"
    static let close = "Close"
    static let back = "Back"
    static let next = "Next"
    static let done = "Done"
    // Notes opened inside the Lab (`LabReadingPane`).
    static let openInKB = "Open in Knowledge Base"
    static let noteMissing = "This note doesn't exist yet"
    /// A link in text that no note answers to. It may be another name (an alias) of a note
    /// that exists, so it doesn't say the note is missing.
    static func noteNotFound(_ name: String) -> String { "Couldn't find a note named “\(name)”." }
    /// Before the links to the notes behind a finding.
    static let read = "Read:"
    /// Before the threads that rest on a note (`KBEditorView`).
    static let usedInTheLab = "Used in the Lab:"
}

/// The Lab tab: Scout's research threads, grouped (`LabListModel.groups`), on
/// the left, and the chosen thread on the right. With no thread chosen the right
/// side shows the newest findings (`LabFindingsPane`). Everything it shows comes
/// from `scoutctl lab` through `LabService`; it never reads a lab file. A link to a
/// note opens it over the right side (`LabReadingPane`).
struct LabListView: View {
    @EnvironmentObject var lab: LabService
    @EnvironmentObject var appState: AppState
    @EnvironmentObject var knowledgeBase: KnowledgeBaseService
    @Environment(\.undoManager) private var undoManager
    /// The chosen thread and the pages open over it.
    @StateObject private var reader: LabReader
    private let privacy: KBPrivacyLabelService?
    /// Approve and Decline on the proposal cards: where each answer stands.
    @StateObject private var answers = LabProposalAnswers()
    @State private var collapsed: Set<LabGroup> = Set(LabGroup.allCases.filter(Self.startsCollapsed))
    /// Keyboard focus on the list: Tab onto it, or a click on a row (see `rowButton`).
    @FocusState private var listFocused: Bool
    /// The walkthrough's current step, from 0.
    @State private var walkthroughStep = 0
    /// "How the Lab works" was clicked: the walkthrough shows in the right pane until a
    /// thread is chosen or the panel is closed. It never shows on its own.
    @State private var walkthroughRequested = false

    /// `initialSelection` lets tests render the page with a thread open.
    /// `privacy` gives a note opened here the lock the Knowledge Base shows on it.
    init(initialSelection: String? = nil, privacy: KBPrivacyLabelService? = nil) {
        self.init(reader: LabReader(base: initialSelection), privacy: privacy)
    }

    /// Tests pass their own reader, to follow links and see where they lead.
    init(reader: @autoclosure @escaping () -> LabReader, privacy: KBPrivacyLabelService? = nil) {
        _reader = StateObject(wrappedValue: reader())
        self.privacy = privacy
    }

    /// Closed and rejected threads are history: their group opens on request.
    nonisolated static func startsCollapsed(_ group: LabGroup) -> Bool {
        group == .closedAndRejected
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
                .padding(.horizontal, 28)
                .padding(.top, 24)
                .padding(.bottom, 12)
            EditorialRule()
            HStack(alignment: .top, spacing: 0) {
                listColumn
                    .frame(minWidth: 280, idealWidth: 340, maxWidth: 380, maxHeight: .infinity)
                Rectangle().fill(DS.Rule.soft).frame(width: 0.5)
                LabReadingPane(reader: reader, privacy: privacy) { isShown in detailColumn(isShown: isShown) }
                    .frame(minWidth: 320, maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
        // Every link in the Lab takes one route: over the page it was clicked on.
        .environment(\.openKBNote, StableAction { [reader, knowledgeBase] in reader.follow($0, in: knowledgeBase) })
        .environment(\.kbWikilinkHandler, { [reader, knowledgeBase] in reader.handleWikilink($0, in: knowledgeBase) })
        // A [#TAG] chip searches the Knowledge Base for the tag, as it does there.
        .environment(\.kbTagHandler, { [appState] in appState.requestKBTag($0) })
        // The Lab may be the first page opened: links need the note index.
        .onAppear {
            knowledgeBase.load()
            openPendingThread()
        }
        .onChange(of: appState.pendingLabThread) { _, _ in openPendingThread() }
        .onChange(of: lab.list) { _, _ in openPendingThread() }
        // A request still waiting for the list when the user leaves is dropped, so it can't
        // fire on some later visit.
        .onDisappear { appState.pendingLabThread = nil }
        .onChange(of: knowledgeBase.state) { _, _ in reader.resume(in: knowledgeBase) }
        .onChange(of: lab.list?.threads.map(\.slug) ?? []) { old, new in reader.listChanged(from: old, to: new) }
        // Choosing a thread closes the walkthrough.
        .onChange(of: selection) { _, chosen in
            if chosen != nil { walkthroughRequested = false }
        }
        // The list carries one sentence of each finding and no proposal's day, so the newest
        // finding's page and each proposal's are read once each (`LabService` keeps them).
        .task(id: Self.newestFinding(front)?.key) {
            if let newest = Self.newestFinding(front) { await lab.loadFindingDetail(newest) }
        }
        .task(id: proposalSlugs) { await lab.loadProposedDays(proposalSlugs) }
    }

    /// What the right pane shows with no thread chosen.
    private var front: LabFindingsFront { LabFindings.front(lab.list) }

    private var proposalSlugs: [String] {
        lab.list.map(LabListModel.proposalSlugs) ?? []
    }

    /// The finding the pane shows whole, if it shows any.
    nonisolated static func newestFinding(_ front: LabFindingsFront) -> LabFinding? {
        if case .findings(let newest, _) = front { return newest }
        return nil
    }

    /// The chosen thread's slug.
    private var selection: String? { reader.base }

    // MARK: - Header

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(SidebarItem.lab.title)
                .dsFont(.display, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text(LabListCopy.subtitle)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
                Spacer(minLength: 0)
                howItWorksLink
            }
        }
    }

    // MARK: - Walkthrough

    /// Opens the walkthrough at step 1, in place of the findings or any open thread.
    private var howItWorksLink: some View {
        Button(LabListCopy.howItWorks) {
            choose(nil)
            walkthroughStep = 0
            walkthroughRequested = true
        }
        .buttonStyle(.ds(.link, size: .small))
    }

    private var showsWalkthrough: Bool {
        LabWalkthrough.showsPanel(selection: selection, requested: walkthroughRequested)
    }

    /// "Done" and "Close": back to the findings, until "How the Lab works" is clicked again.
    private func closeWalkthrough() {
        walkthroughRequested = false
        walkthroughStep = 0
    }

    // MARK: - List

    /// The rows as drawn: the groups in order, the collapsed ones left out.
    private var groups: [(LabGroup, [LabRow])] {
        guard let list = lab.list else { return [] }
        return LabListModel.groups(list, seen: appState.labSeen, proposedDays: lab.proposedDays)
    }

    private var listColumn: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    listContent
                }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .scrollIndicators(.visible)
            // ↑ ↓ Home End step through the open groups' rows, as in the other lists (#767).
            .dsFocusContainer($listFocused)
            .keyboardListNavigation(
                when: listFocused,
                ids: { Self.keyboardOrder(groups, collapsed: collapsed) },
                // At either end of the list a key hands back the thread it is on; choosing
                // that again would close the note open over it.
                selection: Binding(get: { reader.base }, set: { if $0 != reader.base { choose($0) } }),
                announce: { slug in Self.rowTitle(slug, in: groups) }
            ) { slug in
                proxy.scrollTo(slug)
            }
        }
    }

    /// The order the arrow keys walk: each open group's rows, top to bottom. A collapsed
    /// group's rows aren't drawn, so the keys skip them.
    nonisolated static func keyboardOrder(_ groups: [(LabGroup, [LabRow])], collapsed: Set<LabGroup>) -> [String] {
        groups.filter { !collapsed.contains($0.0) }.flatMap { $0.1.map(\.id) }
    }

    /// What VoiceOver says when the keys move to `slug`.
    nonisolated static func rowTitle(_ slug: String, in groups: [(LabGroup, [LabRow])]) -> String? {
        groups.lazy.flatMap(\.1).first { $0.id == slug }?.title
    }

    @ViewBuilder
    private var listContent: some View {
        switch lab.availability {
        case .engineTooOld:
            message(icon: "arrow.up.circle", LabListCopy.engineTooOld)
        case .engineUnavailable:
            message(icon: "hourglass", LabListCopy.engineUnavailable)
        case .loading where lab.list == nil:
            ProgressView().frame(maxWidth: .infinity).padding(.top, 40)
        case .failed(let m) where lab.list == nil:
            failedBanner(.error, m)
        default:
            // Ready, or a failed re-read over the last good list, which stays.
            if case .failed(let m) = lab.availability {
                failedBanner(.warning, m)
            }
            if let list = lab.list, !list.threads.isEmpty {
                let groups = LabListModel.groups(list, seen: appState.labSeen, proposedDays: lab.proposedDays)
                // The row a focused list rings: the open thread while it's drawn, else the
                // first, the one ↓ picks from nothing (`KeyboardListNavigation.ringed`).
                let ringed = KeyboardListNavigation.ringed(selection, in: Self.keyboardOrder(groups, collapsed: collapsed))
                ForEach(groups, id: \.0) { group, rows in
                    groupSection(group, rows, ringed: ringed)
                }
            } else {
                message(icon: "flask", LabListCopy.empty)
            }
        }
    }

    /// A failed read's "Try again": reads the list again (a read already running is
    /// joined, not doubled: `LabService.refresh`).
    static func retry(_ lab: LabService) -> ProblemAction {
        .retry { Task { await lab.refresh() } }
    }

    /// A failed read in plain words, with Try again and the engine's words behind
    /// "Technical details".
    private func failedBanner(_ tone: DS.BannerTone, _ message: String) -> some View {
        DSBanner(tone: tone, accessibilityTitle: LabListCopy.failedTitle) {
            DSBannerText(title: LabListCopy.failedTitle, actions: [Self.retry(lab)])
            LabTechnicalDetails(lines: [LabListCopy.failedDetails(message)])
        }
    }

    private func groupSection(_ group: LabGroup, _ rows: [LabRow], ringed: String?) -> some View {
        let isCollapsed = collapsed.contains(group)
        return VStack(alignment: .leading, spacing: 8) {
            Button {
                withMotion(.easeInOut(duration: 0.15)) {
                    if isCollapsed { collapsed.remove(group) } else { collapsed.insert(group) }
                }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: isCollapsed ? "chevron.right" : "chevron.down")
                        .font(DS.font(.caption2, weight: .semibold))
                    Text(group.title)
                        .font(DS.font(.caption, weight: .semibold))
                    Text("\(rows.count)")
                        .font(DS.font(.caption, .mono))
                        .foregroundStyle(DS.Ink.p4)
                    Spacer(minLength: 0)
                }
                .foregroundStyle(DS.Ink.p3)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plainHit) // ds-guard: hit area — a group's disclosure header, like the Resolved toggle
            .accessibilityLabel("\(group.title), \(rows.count) thread\(rows.count == 1 ? "" : "s")")
            .accessibilityValue(isCollapsed ? "collapsed" : "expanded")
            .accessibilityHint(isCollapsed ? "Shows these threads" : "Hides these threads")

            if !isCollapsed {
                ForEach(rows) { row in
                    if Self.isProposalCard(row) {
                        proposalCard(row, ringed: ringed == row.id)
                    } else {
                        rowButton(row, ringed: ringed == row.id)
                    }
                }
            }
        }
    }

    /// A proposal is drawn as a card the owner can answer in place.
    nonisolated static func isProposalCard(_ row: LabRow) -> Bool {
        row.proposalLine != nil
    }

    /// A proposal: its title, its whole question and what it starts with, which open the
    /// thread, then Approve, Decline and "Read first". The card stays until the engine has
    /// taken the answer and the list says the thread moved on (`LabProposalAnswers`).
    private func proposalCard(_ row: LabRow, ringed: Bool) -> some View {
        let isSelected = selection == row.id
        return VStack(alignment: .leading, spacing: 10) {
            Button {
                choose(row.id)
                listFocused = true
            } label: {
                LabRowView(row: row, fullQuestion: true)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plainHit) // ds-guard: hit area — a proposal card's reading part opens the thread; its answers are their own buttons
            .dsContainerItem()
            .accessibilityElement(children: .combine)
            .accessibilityHint("Opens \(row.title)")
            LabProposalAnswerBar(
                title: row.title,
                state: answers.state(row.id),
                onAnswer: { answerProposal(row.id, $0) },
                onRead: {
                    choose(row.id)
                    listFocused = true
                },
                onDismiss: { answers.dismiss(row.id) })
        }
        .editorialCard(padding: 12, selected: isSelected)
        .dsCursorRing(ringed, cornerRadius: 8)
        .accessibilityElement(children: .contain)
        .accessibilitySelected(isSelected)
        .accessibilityIdentifier("lab-row-\(row.id)")
        .id(row.id)
    }

    /// Sends a card's answer through the same engine command the thread page's header runs.
    /// A refusal is said on the card, not in the window's banner.
    private func answerProposal(_ slug: String, _ answer: LabProposalAnswer) {
        let actions = LabActions(writer: appState.labWriter, service: lab, undo: appState.vaultUndo)
        let manager = undoManager
        let answers = answers
        Task {
            await answers.answer(slug, answer) { op in
                await actions.attempt(op, undoManager: manager, reportProblem: false)
            }
        }
    }

    private func rowButton(_ row: LabRow, ringed: Bool) -> some View {
        let isSelected = selection == row.id
        return Button {
            choose(row.id)
            // In the click's own action, so the arrow keys then move from this row
            // (see `SchedulesMasterTable.row`).
            listFocused = true
        } label: {
            LabRowView(row: row)
                .editorialCard(padding: 12, selected: isSelected)
        }
        .buttonStyle(.dsCard())
        // The list's stop and arrows reach every row; a row isn't a stop of its own.
        .dsContainerItem()
        // Tab onto the list rings this row (UI audit T4).
        .dsCursorRing(ringed, cornerRadius: 8)
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens \(row.title)")
        .accessibilitySelected(isSelected)
        .accessibilityIdentifier("lab-row-\(row.id)")
        .id(row.id)
    }

    private func message(icon: String, _ text: String) -> some View {
        VStack(spacing: 12) {
            Image(systemName: icon)
                .font(DS.symbol(22))
                .foregroundStyle(DS.Ink.p3)
                .accessibilityHidden(true)
            Text(text)
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p2)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 40)
    }

    // MARK: - Detail

    /// `isShown` is false while a note or another thread is open over it.
    @ViewBuilder
    private func detailColumn(isShown: Bool) -> some View {
        // Any selection opens its page, even once the thread has left the list:
        // the page then reads "gone" with a way back (Review Focus 4).
        if let selection {
            // A thread read before opens at once from the kept copy; the page refreshes behind it.
            LabThreadView(slug: selection,
                          initialPhase: LabThreadRefresh.openingPhase(cached: lab.cachedThread(selection)),
                          onBack: { choose(nil) },
                          isShown: isShown,
                          isVaultFile: { [index = knowledgeBase.index] in index.namesOnlyAVaultFile($0) })
                .id(selection)
        } else if showsWalkthrough {
            ScrollView {
                LabWalkthroughPanel(steps: LabWalkthrough.steps(experimentsOn: lab.list?.switches?.experiments),
                                    index: $walkthroughStep, onDismiss: closeWalkthrough)
                    .padding(28)
                    .frame(maxWidth: .infinity, alignment: .topLeading)
            }
            .scrollIndicators(.automatic)
        } else {
            let front = front
            LabFindingsPane(front: front,
                            newestDetail: Self.newestFinding(front).flatMap { lab.detail(for: $0) },
                            open: open)
        }
    }

    /// A thread picked in the list or on the right (nil: the findings page). A thread asked
    /// for from a note and still waiting for the list gives way to it.
    private func choose(_ slug: String?) {
        appState.pendingLabThread = nil
        reader.choose(slug)
    }

    /// Opens a thread from a finding or a note. Its row may sit in a collapsed group, which
    /// opens so the chosen row is on screen.
    private func open(_ slug: String) {
        if let group = Self.group(of: slug, in: groups) { collapsed.remove(group) }
        choose(slug)
    }

    /// Chooses the thread a note asked for (`AppState.requestOpenLabThread`) once the list is
    /// read; one the list doesn't have leaves the page as it is.
    private func openPendingThread() {
        guard let slug = appState.pendingLabThread, let list = lab.list else { return }
        appState.pendingLabThread = nil
        if list.threads.contains(where: { $0.slug == slug }) { open(slug) }
    }

    /// The group `slug`'s row is drawn in; nil for a thread that has left the list.
    nonisolated static func group(of slug: String, in groups: [(LabGroup, [LabRow])]) -> LabGroup? {
        groups.first { $0.1.contains { $0.id == slug } }?.0
    }

    /// A row's third line: its newest result, day first; a proposal's status line; else
    /// progress and last run.
    nonisolated static func thirdLine(_ row: LabRow) -> String {
        row.latestLine ?? row.proposalLine ?? "\(row.progress) · \(lastRunText(row.lastRun))"
    }

    /// A finding wraps to this many lines in its row before it is cut.
    nonisolated static let thirdLineLimit = 3

    // MARK: - Dates

    /// "Last run Nov 21" from the engine's `last_run` stamp (`2026-11-21T01:11`
    /// or `2026-11-21 01:11`). A stamp the app can't read is shown as written.
    nonisolated static func lastRunText(_ stamp: String?) -> String {
        guard let stamp else { return "No runs yet" }
        let parse = DateFormatter()
        parse.locale = Locale(identifier: "en_US_POSIX")
        parse.timeZone = TimeZone(secondsFromGMT: 0)
        parse.dateFormat = "yyyy-MM-dd"
        guard stamp.count >= 10, let day = parse.date(from: String(stamp.prefix(10))) else {
            return "Last run \(stamp)"
        }
        let show = DateFormatter()
        show.locale = Locale(identifier: "en_US_POSIX")
        show.timeZone = TimeZone(secondsFromGMT: 0)
        show.dateFormat = "MMM d"
        return "Last run \(show.string(from: day))"
    }
}

/// A private thread's pill, in its list row and on its page: the KB tree's lock
/// (`KBPrivacyBadge`) with the word, as the Lab's other markers are pills.
struct LabPrivatePill: View {
    var body: some View {
        DSPill(LabThreadModel.privatePill, tone: .neutral, symbol: KBPrivacyBadge.locked.systemImage)
            .help(LabThreadModel.privateHelp)
    }
}

/// The Lab's walkthrough, opened from the header's "How the Lab works": one step at a time,
/// with a small static sketch of the part it explains, page dots, Back and Next. "Done" on the
/// last step and "Close" call `onDismiss`. Keys: ⌘[ is Back, ⌘] is Next. Return is not bound: in
/// a main-window pane it would fire from anywhere, and on the last step close the panel.
struct LabWalkthroughPanel: View {
    let steps: [LabWalkthroughStep]
    /// The current step, from 0; kept by the list so "How the Lab works" can reset it.
    @Binding var index: Int
    let onDismiss: () -> Void

    private var current: Int { min(max(index, 0), steps.count - 1) }
    private var isLast: Bool { current == steps.count - 1 }

    var body: some View {
        if !steps.isEmpty {
            panel(steps[current])
        }
    }

    private func panel(_ step: LabWalkthroughStep) -> some View {
        return VStack(alignment: .leading, spacing: 16) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(LabListCopy.howItWorks.uppercased())
                    .font(DS.font(.caption2, weight: .semibold))
                    .foregroundStyle(DS.Ink.p3)
                    .accessibilityLabel(LabListCopy.howItWorks)
                Spacer(minLength: 8)
                // The position and the title are the panel's label; VoiceOver reads them once.
                Text(LabWalkthrough.position(current, of: steps.count))
                    .font(DS.font(.caption, .mono))
                    .foregroundStyle(DS.Ink.p4)
                    .accessibilityHidden(true)
            }
            VStack(alignment: .leading, spacing: 12) {
                LabWalkthroughSketch(part: step.part)
                Text(step.title)
                    .dsFont(.title, .serif, weight: .medium)
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityHidden(true)
                InlineMarkdownText(step.body)
                    .dsFont(.body, .serif)
                    .foregroundStyle(DS.Ink.p2)
                    .lineSpacing(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .id(current)
            .transition(.opacity)
            HStack(spacing: 8) {
                dots
                Spacer(minLength: 12)
                if current > 0 {
                    Button(LabListCopy.back) { go(to: current - 1) }
                        .buttonStyle(.dsSecondary)
                        .keyboardShortcut(AppShortcut.labStepBack)
                        .help(ShortcutLabel.help(LabListCopy.back, AppShortcut.labStepBack))
                }
                Button(isLast ? LabListCopy.done : LabListCopy.next) {
                    if isLast { onDismiss() } else { go(to: current + 1) }
                }
                .buttonStyle(.dsPrimary)
                .help(isLast ? "" : ShortcutLabel.help(LabListCopy.next, AppShortcut.labStepNext))
            }
            // ⌘] is Next. A hidden carrier holds it so that it never closes the panel on the
            // last step, where the visible button reads Done.
            .background {
                Button("") { go(to: current + 1) }
                    .keyboardShortcut(AppShortcut.labStepNext)
                    .disabled(isLast)
                    .opacity(0)
                    .frame(width: 0, height: 0)
                    .accessibilityHidden(true)
            }
            HStack {
                Spacer(minLength: 0)
                Button(LabListCopy.close, action: onDismiss)
                    .buttonStyle(.ds(.link, size: .small))
            }
        }
        .frame(maxWidth: 520, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(LabWalkthrough.panelLabel(current, of: steps.count, title: step.title))
    }

    /// One dot per step, the current one dark. The position is in the panel's label.
    private var dots: some View {
        HStack(spacing: 6) {
            ForEach(steps.indices, id: \.self) { i in
                Circle()
                    .fill(i == current ? DS.Ink.p2 : DS.Rule.hard)
                    .frame(width: 6, height: 6)
            }
        }
        .accessibilityHidden(true)
    }

    private func go(to step: Int) {
        withMotion(.easeInOut(duration: 0.2)) { index = step }
    }
}

/// A walkthrough step's small static drawing of the part of the Lab it explains, built
/// from the app's own pieces: grey bars stand in for text. Decorative: VoiceOver skips it.
private struct LabWalkthroughSketch: View {
    let part: LabWalkthroughPart

    var body: some View {
        content
            .frame(maxWidth: 360, alignment: .leading)
            .padding(14)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(DS.Paper.sunk, in: RoundedRectangle(cornerRadius: 8))
            .accessibilityHidden(true)
    }

    @ViewBuilder
    private var content: some View {
        switch part {
        case .thread:
            VStack(alignment: .leading, spacing: 6) {
                bar(150, strong: true)
                bar(220)
                HStack(spacing: 6) { code("Q1"); bar(120) }
                HStack(spacing: 6) { code("Q2"); bar(90) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .editorialCard(padding: 10)
        case .proposals:
            VStack(alignment: .leading, spacing: 8) {
                Text(LabGroup.needsYou.title)
                    .font(DS.font(.caption, weight: .semibold))
                    .foregroundStyle(DS.Ink.p3)
                VStack(alignment: .leading, spacing: 6) {
                    bar(160, strong: true)
                    bar(210)
                    HStack(spacing: 6) {
                        DSPill(LabVerb.approve.title)
                        DSPill(LabVerb.reject.title)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .editorialCard(padding: 10)
            }
        case .page:
            VStack(alignment: .leading, spacing: 8) {
                LabSectionHeading(LabThreadModel.believesNow)
                bar(230)
                bar(170)
                LabSectionHeading(LabThreadModel.whatChangedTitle)
                    .padding(.top, 4)
                HStack(spacing: 6) { DSPill(LabThreadCopy.running, tone: .info); bar(130) }
                HStack(spacing: 6) { DSPill("PASS", tone: .ok); bar(150) }
            }
        case .comments:
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    code("Q3")
                    bar(150, strong: true)
                    DSPill(LabListCopy.scoutReplied(1), tone: .info)
                }
                comment("alex", width: 170)
                comment("Scout", width: 140)
                    .padding(.leading, 16)
            }
        case .experiments:
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) { bar(150, strong: true); DSPill(LabListCopy.experiment) }
                bar(200)
                HStack(spacing: 6) { code("E1"); bar(120); DSPill("planned") }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .editorialCard(padding: 10)
        }
    }

    /// A line of text, drawn as a grey bar.
    private func bar(_ width: CGFloat, strong: Bool = false) -> some View {
        Capsule()
            .fill(strong ? DS.Ink.decorative : DS.Rule.hard)
            .frame(width: width, height: 5)
    }

    /// A QID or EID, as the thread page sets them.
    private func code(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption, .mono, weight: .medium))
            .foregroundStyle(DS.Ink.p3)
    }

    /// A comment: a rule, its author's name and a line of text.
    private func comment(_ author: String, width: CGFloat) -> some View {
        HStack(spacing: 6) {
            Rectangle().fill(DS.Rule.hard).frame(width: 2, height: 14)
            Text(author)
                .font(DS.font(.caption, .mono))
                .foregroundStyle(DS.Ink.p3)
            bar(width)
        }
    }
}

/// One thread in the list: its title, its question (on one line, or whole on a proposal
/// card), its newest result on up to three lines (else its status line), and its marks,
/// all in words.
private struct LabRowView: View {
    let row: LabRow
    /// A proposal card shows its whole question: it is what is being approved.
    var fullQuestion = false

    /// A proposal card's Approve and Decline say what it waits for, so it needs no pill.
    private var reason: String? { fullQuestion ? nil : row.needsYouReason }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(row.title)
                .font(DS.font(.body, weight: .semibold))
                .foregroundStyle(DS.Ink.p1)
                .multilineTextAlignment(.leading)
                .lineLimit(2)
                .frame(maxWidth: .infinity, alignment: .leading)
            Text(row.question)
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p2)
                .multilineTextAlignment(.leading)
                .lineLimit(fullQuestion ? nil : 1)
                .truncationMode(.tail)
                .fixedSize(horizontal: false, vertical: fullQuestion)
            Text(LabListView.thirdLine(row))
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .multilineTextAlignment(.leading)
                .lineLimit(LabListView.thirdLineLimit)
                .fixedSize(horizontal: false, vertical: true)
            if reason != nil || row.isBroken || row.isPrivate || row.hasExperiment || row.unseenReplies > 0 {
                HStack(spacing: 6) {
                    if let reason {
                        DSPill(reason, tone: .attention)
                    }
                    if row.unseenReplies > 0 {
                        DSPill(LabListCopy.scoutReplied(row.unseenReplies), tone: .info)
                    }
                    if row.hasExperiment {
                        DSPill(LabListCopy.experiment)
                    }
                    if row.isBroken {
                        DSPill(LabListCopy.broken, tone: .warn, symbol: "exclamationmark.triangle")
                    }
                    if row.isPrivate {
                        LabPrivatePill()
                    }
                }
                .padding(.top, 2)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
