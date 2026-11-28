import SwiftUI

/// The Lab tab's fixed words.
nonisolated enum LabListCopy {
    static let subtitle = "Scout's research"
    static let empty = "No research threads yet. Scout proposes some in its next research run."
    static let engineTooOld = "The Lab needs a newer Scout engine. Update Scout to see research threads."
    static let engineUnavailable = "The Lab appears once the Scout engine is ready."
    static func failed(_ m: String) -> String { "Couldn't read the lab: \(m)" }
    /// The chip on a row the engine couldn't read cleanly.
    static let broken = "Doesn't match the lab format"
    static let noSelection = "Choose a thread to read it."
}

/// The Lab tab: Scout's research threads, grouped (`LabListModel.groups`), on
/// the left, and the chosen thread on the right. Everything it shows comes
/// from `scoutctl lab list` through `LabService`; it never reads a lab file.
struct LabListView: View {
    @EnvironmentObject var lab: LabService
    @EnvironmentObject var appState: AppState
    /// The chosen thread's slug.
    @State var selection: String?
    @State private var collapsed: Set<LabGroup> = Set(LabGroup.allCases.filter(Self.startsCollapsed))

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
    }

    // MARK: - Header

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(SidebarItem.lab.title)
                .dsFont(.display, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
            Text(LabListCopy.subtitle)
                .font(DS.font(.body))
                .foregroundStyle(DS.Ink.p3)
        }
    }

    // MARK: - List

    private var listColumn: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                listContent
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .scrollIndicators(.visible)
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
            DSBanner(tone: .error, title: LabListCopy.failed(m))
        default:
            // Ready, or a failed re-read over the last good list, which stays.
            if case .failed(let m) = lab.availability {
                DSBanner(tone: .warning, title: LabListCopy.failed(m))
            }
            if let list = lab.list, !list.threads.isEmpty {
                ForEach(LabListModel.groups(list, seen: appState.labSeen), id: \.0) { group, rows in
                    groupSection(group, rows)
                }
            } else {
                message(icon: "flask", LabListCopy.empty)
            }
        }
    }

    private func groupSection(_ group: LabGroup, _ rows: [LabRow]) -> some View {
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
                    rowButton(row)
                }
            }
        }
    }

    private func rowButton(_ row: LabRow) -> some View {
        let isSelected = selection == row.id
        return Button {
            selection = row.id
        } label: {
            LabRowView(row: row)
                .editorialCard(padding: 12, selected: isSelected)
        }
        .buttonStyle(.dsCard())
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens \(row.title)")
        .accessibilitySelected(isSelected)
        .accessibilityIdentifier("lab-row-\(row.id)")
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
        if let selection, let row = selectedRow(selection) {
            LabThreadPlaceholder(row: row)
        } else {
            Text(LabListCopy.noSelection)
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p3)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func selectedRow(_ slug: String) -> LabRow? {
        guard let list = lab.list else { return nil }
        return LabListModel.groups(list, seen: appState.labSeen).flatMap { $0.1 }.first { $0.id == slug }
    }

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

/// One thread in the list: its title, its question on one line, its progress
/// and last run, and its markers.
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
            Text("\(row.progress) · \(LabListView.lastRunText(row.lastRun))")
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .lineLimit(1)
            if row.needsYouReason != nil || row.isBroken {
                HStack(spacing: 6) {
                    if let reason = row.needsYouReason {
                        DSPill(reason, tone: .attention)
                    }
                    if row.isBroken {
                        DSPill(LabListCopy.broken, tone: .warn, symbol: "exclamationmark.triangle")
                    }
                }
                .padding(.top, 2)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Stands in for the thread page (Task 7's `LabThreadView`) until it lands:
/// the chosen row's title and question.
private struct LabThreadPlaceholder: View {
    let row: LabRow

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(row.title)
                .dsFont(.title, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
            Text(row.question)
                .font(DS.font(.body))
                .foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(28)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }
}
