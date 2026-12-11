import SwiftUI

/// Health's second view, behind "Show every run" and a run's "Details": the activity calendar
/// (a click on a day narrows the list to it), every run with search and a type filter, and the
/// run detail panel. All three used to sit on Today. The detail opens beside the list on a wide
/// page and over it on a narrow one; ⌘. closes it (and, with none open, goes back to Health),
/// ⌘⇧F toggles it between the two.
struct HealthEveryRunView: View {
    /// What the view opens on.
    nonisolated struct Focus: Equatable, Sendable {
        /// The list starts narrowed to this day.
        var day: Date? = nil
        /// The run to open, by its log's file name (a run from the history)…
        var log: String? = nil
        /// …or by id (a notification's run).
        var runID: Run.ID? = nil
    }

    enum Detail: Equatable {
        case side(Run)
        case full(Run)

        var run: Run {
            switch self {
            case .side(let r), .full(let r): return r
            }
        }
        var isFull: Bool { if case .full = self { return true } else { return false } }
    }

    let focus: Focus
    /// Back to the Health page.
    let close: () -> Void

    @EnvironmentObject var state: AppState
    @State private var dayFilter: Date?
    @State private var detail: Detail?
    @State private var pageWidth: CGFloat?

    static let title = "Every run"
    static let backTitle = "Health"

    /// From this page width the detail sits beside the list; below it, over it. The list keeps
    /// about 400 pt beside the 460 pt panel.
    static let detailBesideFrom: CGFloat = 1000

    nonisolated static func detailBeside(pageWidth: CGFloat?) -> Bool {
        guard let pageWidth else { return true }
        return pageWidth >= detailBesideFrom
    }

    /// The run `focus` names, among the runs the app has read; nil when it names none, or the
    /// run is gone.
    static func run(for focus: Focus, in runs: [Run]) -> Run? {
        if let id = focus.runID { return runs.first { $0.id == id } }
        if let log = focus.log { return runs.first { $0.logPath.lastPathComponent == log } }
        return nil
    }

    var body: some View {
        ZStack(alignment: .topTrailing) {
            list
            if let detail, detail.isFull {
                fullDetail(detail.run)
                    .transition(.opacity)
            }
        }
        .background(
            Group {
                Button("") { closeDetailOrPage() }
                    .keyboardShortcut(AppShortcut.closeDetail)
                Button("") { toggleExpansion() }
                    .keyboardShortcut(AppShortcut.expandDetail)
            }
            .opacity(0)
            .frame(width: 0, height: 0)
            .accessibilityHidden(true)
        )
        .motionAnimation(.easeInOut(duration: 0.18), value: detail)
        .onAppear { apply(focus) }
        .onChange(of: focus) { _, next in apply(next) }
        // The window narrowed under an open side panel: the detail moves over the list.
        .onChange(of: pageWidth) { _, width in
            if !Self.detailBeside(pageWidth: width), case .side(let run) = detail { detail = .full(run) }
        }
    }

    private func apply(_ focus: Focus) {
        dayFilter = focus.day
        if let run = Self.run(for: focus, in: state.sessionLogService.runs) { open(run) }
    }

    private var list: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                VStack(alignment: .leading, spacing: 6) {
                    Button(action: close) {
                        Label(Self.backTitle, systemImage: "chevron.left")
                    }
                    .buttonStyle(.ds(.link, size: .small))
                    .help(ShortcutLabel.help("Back to Health", AppShortcut.closeDetail))
                    Text(Self.title)
                        .dsFont(.display, .serif, weight: .medium)
                        .foregroundStyle(DS.Ink.p1)
                        .accessibilityAddTraits(.isHeader)
                }
                .padding(.bottom, 6)
                .overlay(alignment: .bottom) { EditorialRule() }
                ActivityHeatmapView(dayFilter: $dayFilter)
                HStack(alignment: .top, spacing: 28) {
                    SessionsListView(dayFilter: dayFilter, onSelect: { open($0) },
                                     selectedRunID: detail?.run.id)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    if case .side(let run) = detail {
                        sideDetail(run)
                            .frame(width: 460)
                    }
                }
            }
            .frame(maxWidth: 1180, alignment: .leading)
            .padding(.horizontal, 42)
            .padding(.top, 28)
            .padding(.bottom, 40)
            .frame(maxWidth: .infinity, alignment: .center)
        }
        .background(DS.Paper.base)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { pageWidth = $0 }
    }

    // MARK: - Detail panels

    private func sideDetail(_ run: Run) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            detailHeader(run: run, isExpanded: false)
            EditorialRule()
            RunDetailView(run: run)
        }
        .background(
            RoundedRectangle(cornerRadius: 12)  // ds-guard: not a card — the side detail panel, which floats with a shadow
                .fill(DS.Paper.raised)
                .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(DS.Rule.soft, lineWidth: 0.5))
                .shadow(color: DS.Neumorphic.shadow.opacity(0.4), radius: 8, x: -2, y: 4)
        )
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }

    private func fullDetail(_ run: Run) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            detailHeader(run: run, isExpanded: true)
            EditorialRule()
            RunDetailView(run: run)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
    }

    private func detailHeader(run: Run, isExpanded: Bool) -> some View {
        HStack(alignment: .center, spacing: 10) {
            Button { detail = nil } label: {
                Image(systemName: "chevron.left")
                    .font(DS.font(.label, weight: .medium))
            }
            .buttonStyle(.plainHit)
            .foregroundStyle(DS.Ink.p3)
            .help(ShortcutLabel.help("Close", AppShortcut.closeDetail))
            .accessibilityLabel("Close run details")

            Text(run.displayName)
                .dsFont(.headline, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
            Spacer()
            if Self.detailBeside(pageWidth: pageWidth) {
                Button { toggleExpansion() } label: {
                    Image(systemName: isExpanded
                          ? "arrow.down.right.and.arrow.up.left"
                          : "arrow.up.left.and.arrow.down.right")
                        .font(DS.font(.label))
                        .foregroundStyle(DS.Ink.p3)
                }
                .buttonStyle(.plainHit)
                .help(ShortcutLabel.help(isExpanded ? "Collapse" : "Expand to full screen", AppShortcut.expandDetail))
                .accessibilityLabel(isExpanded ? "Collapse run details" : "Expand run details")
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
    }

    private func open(_ run: Run) {
        detail = Self.detailBeside(pageWidth: pageWidth) ? .side(run) : .full(run)
    }

    private func closeDetailOrPage() {
        if detail != nil { detail = nil } else { close() }
    }

    private func toggleExpansion() {
        guard let d = detail else { return }
        // On a narrow page there is no room beside the list: the detail stays over it.
        guard Self.detailBeside(pageWidth: pageWidth) else { return }
        detail = d.isFull ? .side(d.run) : .full(d.run)
    }
}
