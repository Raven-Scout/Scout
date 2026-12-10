import SwiftUI

/// The Lab tab's fixed words.
nonisolated enum LabListCopy {
    static let subtitle = "Scout's research"
    static let empty = "No research threads yet. Scout proposes some in its next research run."
    static let engineTooOld = "The Lab needs a newer Scout engine. Update Scout to see research threads."
    static let engineUnavailable = "The Lab appears once the Scout engine is ready."
    /// The engine's stderr line starts "Error: "; the banner already says it couldn't read.
    static func failed(_ m: String) -> String {
        let prefix = "Error: "
        return "Couldn't read the lab: \(m.hasPrefix(prefix) ? String(m.dropFirst(prefix.count)) : m)"
    }
    /// The chip on a row the engine couldn't read cleanly.
    static let broken = "Doesn't match the lab format"
    // The walkthrough behind the header link (`LabWalkthroughPanel`).
    static let howItWorks = "How the Lab works"
    static let close = "Close"
    static let back = "Back"
    static let next = "Next"
    static let done = "Done"
}

/// The Lab tab: Scout's research threads, grouped (`LabListModel.groups`), on
/// the left, and the chosen thread on the right. With no thread chosen the right
/// side shows the newest findings (`LabFindingsPane`). Everything it shows comes
/// from `scoutctl lab` through `LabService`; it never reads a lab file.
struct LabListView: View {
    @EnvironmentObject var lab: LabService
    @EnvironmentObject var appState: AppState
    /// The chosen thread's slug.
    @State var selection: String?
    @State private var collapsed: Set<LabGroup> = Set(LabGroup.allCases.filter(Self.startsCollapsed))
    /// Keyboard focus on the list: Tab onto it, or a click on a row (see `rowButton`).
    @FocusState private var listFocused: Bool
    /// The walkthrough's current step, from 0.
    @State private var walkthroughStep = 0
    /// "How the Lab works" was clicked: the walkthrough shows in the right pane until a
    /// thread is chosen or the panel is closed. It never shows on its own.
    @State private var walkthroughRequested = false

    /// `initialSelection` lets tests render the page with a thread open.
    init(initialSelection: String? = nil) {
        _selection = State(initialValue: initialSelection)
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
                detailColumn
                    .frame(minWidth: 320, maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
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
            selection = nil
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
                selection: $selection,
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
            DSBanner(tone: .error, title: LabListCopy.failed(m), actions: [Self.retry(lab)])
        default:
            // Ready, or a failed re-read over the last good list, which stays.
            if case .failed(let m) = lab.availability {
                DSBanner(tone: .warning, title: LabListCopy.failed(m), actions: [Self.retry(lab)])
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
                    rowButton(row, ringed: ringed == row.id)
                }
            }
        }
    }

    private func rowButton(_ row: LabRow, ringed: Bool) -> some View {
        let isSelected = selection == row.id
        return Button {
            selection = row.id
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

    @ViewBuilder
    private var detailColumn: some View {
        // Any selection opens its page, even once the thread has left the list:
        // the page then reads "gone" with a way back (Review Focus 4).
        if let selection {
            LabThreadView(slug: selection, onBack: { self.selection = nil })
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
                            open: openFromFindings)
        }
    }

    /// Opens a finding's thread. Its row may sit in a collapsed group, which opens so the
    /// chosen row is on screen.
    private func openFromFindings(_ slug: String) {
        if let group = Self.group(of: slug, in: groups) { collapsed.remove(group) }
        selection = slug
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
                        DSPill("Proposed", tone: .attention)
                        DSPill(LabVerb.approve.title)
                        DSPill(LabVerb.reject.title)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .editorialCard(padding: 10)
            }
        case .page:
            VStack(alignment: .leading, spacing: 8) {
                LabSectionHeading(LabThreadCopy.standing)
                bar(230)
                bar(170)
                LabSectionHeading(LabThreadCopy.latest)
                    .padding(.top, 4)
                HStack(spacing: 6) { DSPill(LabThreadCopy.running, tone: .info); bar(130) }
                HStack(spacing: 6) { DSPill("PASS", tone: .ok); bar(150) }
            }
        case .comments:
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    code("Q3")
                    bar(150, strong: true)
                    Text("💬 1")
                        .font(DS.font(.caption, .mono))
                        .foregroundStyle(DS.Ink.p2)
                }
                comment("alex", width: 170)
                comment(">", width: 140)
                    .padding(.leading, 16)
            }
        case .experiments:
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) { bar(150, strong: true); Text("⚗") }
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

    /// A comment: a rule, its author (or Scout's mark) and a line of text.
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

/// One thread in the list: its title, its question on one line, its newest result
/// on up to three lines (else its status line), and its markers.
private struct LabRowView: View {
    let row: LabRow

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(row.title)
                    .font(DS.font(.body, weight: .semibold))
                    .foregroundStyle(DS.Ink.p1)
                    .lineLimit(2)
                Spacer(minLength: 4)
                if row.hasExperiment {
                    Text("⚗")
                        .accessibilityLabel("Has an experiment")
                }
                if row.unseenReplies > 0 {
                    Text("💬 \(row.unseenReplies)")
                        .font(DS.font(.caption, .mono))
                        .foregroundStyle(DS.Ink.p2)
                        .accessibilityLabel("\(row.unseenReplies) new repl\(row.unseenReplies == 1 ? "y" : "ies") from Scout")
                }
            }
            Text(row.question)
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p2)
                .lineLimit(1)
                .truncationMode(.tail)
            Text(LabListView.thirdLine(row))
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .multilineTextAlignment(.leading)
                .lineLimit(LabListView.thirdLineLimit)
                .fixedSize(horizontal: false, vertical: true)
            if row.needsYouReason != nil || row.isBroken || row.isPrivate {
                HStack(spacing: 6) {
                    if let reason = row.needsYouReason {
                        DSPill(reason, tone: .attention)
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
