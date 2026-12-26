import SwiftUI

/// The page with no note open. It opens on "New and changed": what Scout
/// wrote since the list was last looked at (`KBChangesView`). The map of
/// every note and the note-health report are each one click away, behind a
/// quiet row of links in the header, and one click back. The map's web page
/// is made when it is asked for, never on opening the page.
struct KBOverviewView: View {
    @ObservedObject var service: KnowledgeBaseService
    let onNavigate: (String) -> Void
    /// A note to select on the map (from a note's "Connections").
    var mapFocus: String? = nil
    /// With `mapFocus`: show only it and the notes linked to or from it.
    var mapFocusConnections: Bool = false
    /// Where "New and changed" comes from. Nil where there is no engine to
    /// ask (a view hosted on its own).
    var changes: KBChangesService? = nil
    /// The page visit this view belongs to (`KBChangesService.look`).
    var visit: UUID = KBOverviewView.unvisited

    /// One id for every view made without a visit, so they count as one.
    static let unvisited = UUID()

    typealias Pane = KnowledgeBaseService.OverviewPane

    /// What each pane is called on its link and in its header.
    nonisolated static func title(_ pane: Pane) -> String {
        switch pane {
        case .changes: return "New and changed"
        case .map: return "Map"
        case .health: return "Note health"
        }
    }

    /// The links a pane's header offers: the other two panes. On the
    /// landing view that is the quiet row "Map · Note health".
    nonisolated static func links(from pane: Pane) -> [Pane] {
        [Pane.map, .health].filter { $0 != pane }
    }

    /// Canonical hub notes, in display order. On layout v2 each is looked for
    /// at the path the layout gives it first, because a stem isn't unique
    /// there: every space has a `projects.md`, and the stem resolves to
    /// whichever the tree lists last. On layout v1 the stem comes first, as
    /// it always did, so a moved hub keeps its link (review of 2026-12-10).
    /// Either way the other lookup is the fallback. Hubs that resolve to
    /// nothing on disk are hidden.
    nonisolated static let quickLinks: [(stem: String, path: String, label: String, icon: String)] = [
        ("people",          VaultLayout.peopleIndex,               "People",   "person.2"),
        ("projects",        VaultLayout.defaultProjectsIndex,      "Projects", "folder"),
        ("issues",          "knowledge-base/issues.md",            "Issues",   "exclamationmark.triangle"),
        ("review-queue",    VaultLayout.reviewQueue,               "Review",   "checkmark.circle"),
    ]

    /// The hubs that exist, each with the path its link opens. `present` is
    /// every file in the tree; `resolve` is the wikilink index.
    nonisolated static func presentQuickLinks(
        present: Set<String>, v2: Bool = true, resolve: (String) -> String?
    ) -> [(path: String, label: String, icon: String)] {
        quickLinks.compactMap { ql in
            let byPath: String? = present.contains(ql.path) ? ql.path : nil
            let byStem: String? = resolve(ql.stem).flatMap { present.contains($0) ? $0 : nil }
            guard let found = v2 ? (byPath ?? byStem) : (byStem ?? byPath) else { return nil }
            return (found, ql.label, ql.icon)
        }
    }

    private func presentQuickLinks() -> [(path: String, label: String, icon: String)] {
        Self.presentQuickLinks(present: Set(service.tree.flatMap(\.allFiles).map(\.relativePath)),
                               v2: service.isV2, resolve: service.resolveWikilink)
    }

    var body: some View {
        let loading = KnowledgeBaseView.showsLoading(service.state, treeIsEmpty: service.tree.isEmpty)
        VStack(spacing: 0) {
            switch service.overviewPane {
            case .changes:
                landingHeader(loading: loading)
                EditorialRule()
                changesPane
            case .map:
                paneHeader(.map)
                EditorialRule()
                if loading {
                    // Not the map's "No notes yet" while the first scan runs
                    // (UI audit #76).
                    KnowledgeBaseView.LoadingState()
                } else {
                    KBMapWebView(service: service, mode: .vault, focus: mapFocus,
                                 focusConnections: mapFocusConnections, onOpen: onNavigate)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            case .health:
                paneHeader(.health)
                EditorialRule()
                if loading {
                    KnowledgeBaseView.LoadingState()
                } else {
                    ScrollView {
                        KBStatsView(stats: service.networkStats(), onOpen: onNavigate)
                            .padding(28)
                            .frame(maxWidth: 820, alignment: .leading)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var changesPane: some View {
        if let changes {
            KBChangesView(feed: changes, tree: service.tree,
                          treeLoaded: !KnowledgeBaseView.showsLoading(service.state, treeIsEmpty: service.tree.isEmpty),
                          treeGeneration: service.indexGeneration, visit: visit, onOpen: onNavigate,
                          onShowMap: { service.overviewPane = .map })
        } else {
            // In a scroll view, as the list is: a banner measured at a
            // near-zero width wraps a word a line, and that height must not
            // become the page's (see `KBNoteColumnLayout`).
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    KBChangesView.heading
                    KBChangesView.problem(
                        title: "What changed can't be listed here",
                        message: "This view has no way to ask Scout's engine what it wrote.",
                        retry: nil, showMap: { service.overviewPane = .map })
                }
                .padding(.horizontal, 28).padding(.vertical, 20)
                .frame(maxWidth: 760, alignment: .leading)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    /// The quiet row of links to the other panes.
    private func paneLinks(from pane: Pane) -> some View {
        HStack(spacing: 6) {
            ForEach(Array(Self.links(from: pane).enumerated()), id: \.element) { i, target in
                if i > 0 {
                    Text("·").font(DS.font(.label)).foregroundStyle(DS.Ink.p4).accessibilityHidden(true)
                }
                Button(Self.title(target)) { service.overviewPane = target }
                    .buttonStyle(.ds(.link, size: .small))
                    .help(target == .map ? "Every note as a map" : "Notes with no links, and links that go nowhere")
            }
        }
    }

    private func landingHeader(loading: Bool) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Knowledge Base")
                        .dsFont(.hero, .serif, weight: .semibold).foregroundStyle(DS.Ink.p1)
                        .glossaryHelp(.knowledgeBase)
                    Text(loading ? "Loading notes…" : Self.sizeLine(service.networkStats()))
                        .font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
                }
                Spacer(minLength: 12)
                paneLinks(from: .changes)
            }
            let links = presentQuickLinks()
            if !links.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(links, id: \.path) { ql in
                            Button { onNavigate(ql.path) } label: {
                                HStack(spacing: 5) {
                                    Image(systemName: ql.icon).font(DS.font(.caption2))
                                        .foregroundStyle(DS.Accent.ink)
                                    Text(ql.label)
                                }
                                .dsTag()
                            }
                            .buttonStyle(.plainHit) // ds-guard: hit area (a link chip; only its icon is accent)
                            .help("Open \(ql.label)")
                        }
                    }
                }
            }
        }
        .padding(.horizontal, 20).padding(.top, 14).padding(.bottom, 12)
    }

    static func sizeLine(_ net: KBNetworkStats) -> String {
        "\(net.noteCount.formatted()) notes · \(net.linkCount.formatted()) links"
    }

    /// The map's and the health report's header: the way back, the pane's
    /// name, and the link to the other one.
    private func paneHeader(_ pane: Pane) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Button { service.overviewPane = .changes } label: {
                Label(Self.title(.changes), systemImage: "chevron.left")
            }
            .buttonStyle(.ds(.link, size: .small))
            .help("Back to what Scout changed")
            Text(Self.title(pane))
                .dsFont(.headline, .serif, weight: .semibold).foregroundStyle(DS.Ink.p1)
            Spacer(minLength: 12)
            paneLinks(from: pane)
        }
        .padding(.horizontal, 20).padding(.vertical, 12)
    }
}
