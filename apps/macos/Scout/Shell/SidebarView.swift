import SwiftUI

/// The main window's sidebar: a native `List(selection:)` in the sidebar
/// style, so arrow keys move between pages, VoiceOver reads each row as a
/// selectable item with its badge, and the row highlight follows the system.
/// (It was a hand-built stack of buttons with none of that, C7.) The Go menu
/// (`GoCommands`) reaches the same pages, ⌘1–⌘9 in this order.
///
/// Two groups (`SidebarItem.groups`): what Scout does for the owner, with no
/// heading, then "Scout itself". The last row, Settings, isn't a page: it
/// opens the Settings window (⌘,), Scout's only Settings (UI audit #10), and
/// keeps its update count and attention mark so the sidebar still says when
/// Settings needs a look. It also carries the agents' proposals waiting for
/// review (`AgentInbox`) until they have a better home. Being a button, not a
/// selectable row, arrow keys pass over it; ⌘, opens it.
struct SidebarView: View {
    @Binding var selection: SidebarItem
    @Environment(\.openSettings) private var openSettings
    /// Count of agent sessions that need you — drives the badge on the
    /// Sessions row. Hidden when zero.
    var sessionsBadge: Int = 0
    /// Count of changes that need you (awaiting your OK, plus suspect and not yet
    /// undone) — drives the badge on the Changes row. Hidden when zero.
    var changesBadge: Int = 0
    /// Lab proposals, close proposals and unseen Scout replies — drives the
    /// badge on the Lab row (`AppState.labBadge`).
    var labBadge: Int = 0
    /// Open questions (`AppState.questionsBadge`); none on an engine without them.
    var questionsBadge: Int = 0
    /// Number of update tracks (app, plugin) with an update available — drives
    /// the badge on the Settings row; it opens Settings ▸ Updates.
    var settingsBadge: Int = 0
    /// Proposals from the owner's agents waiting for review, last known
    /// included (`AgentInbox.badge`). While any wait, the Settings row's badge
    /// counts them instead of updates, and the row opens Settings ▸ Engine,
    /// where Agent copies has the Review button.
    var agentProposals: Int = 0
    /// Scout knows the owner has an agent inbox and can't tell what waits in
    /// it (`AgentInbox.cannotTell`): a question mark on the Settings row.
    var agentInboxUnknown: Bool = false
    /// True when the engine needs the user's attention (spec §5) — draws a
    /// warning symbol on the Settings row, labelled for VoiceOver.
    var settingsAttention: Bool = false
    /// True when run health is red — draws the warning dot on the Health row.
    var healthAttention: Bool = false
    /// True while the engine gates the tabs (spec §5): every page has nothing
    /// to show, so its row renders dimmed — still selectable (it lands on the
    /// engine gate). The Settings row stays live and undimmed.
    var tabsGated: Bool = false

    var body: some View {
        List(selection: listSelection) {
            ForEach(Array(SidebarItem.groups.enumerated()), id: \.offset) { _, group in
                if let title = group.title {
                    Section(title) { ForEach(group.items, id: \.self) { row($0) } }
                } else {
                    Section { ForEach(group.items, id: \.self) { row($0) } }
                }
            }
            // At the foot, on its own, with no heading.
            Section {
                settingsRow
            }
        }
        .listStyle(.sidebar)
        .accessibilityIdentifier("sidebar")
    }

    /// `List` selects through an optional; the window always shows a page,
    /// so a deselect (clicking empty space) keeps the current one.
    private var listSelection: Binding<SidebarItem?> {
        Binding(get: { selection },
                set: { if let item = $0 { selection = item } })
    }

    /// Pure dimming rule: every page while gated. (The Settings row, which
    /// opens a window rather than a page, never dims.)
    nonisolated static func isDimmed(_ item: SidebarItem, tabsGated: Bool) -> Bool {
        tabsGated
    }

    /// Identifier of the Settings row, for UI tests.
    nonisolated static let settingsRowIdentifier = "sidebar-settings"

    /// What VoiceOver says for the Settings row beyond its title.
    nonisolated static func settingsAccessibilityValue(updates: Int, attention: Bool, agentProposals: Int = 0,
                                                       agentInboxUnknown: Bool = false) -> String {
        var parts: [String] = []
        if agentProposals > 0 {
            parts.append(agentProposals == 1 ? "1 proposal from your agents waiting for review"
                                             : "\(agentProposals) proposals from your agents waiting for review")
        } else if agentInboxUnknown {
            parts.append("can't tell whether your agents proposed anything")
        }
        if updates > 0 { parts.append("\(updates) update\(updates == 1 ? "" : "s") available") }
        if attention { parts.append("needs attention") }
        return parts.joined(separator: ", ")
    }

    /// The Settings row's tooltip, before its shortcut: what its badge counts and which pane holds each.
    /// With proposals waiting the row opens Engine (Agent copies has Review), so an update waiting too is
    /// named with its own pane.
    nonisolated static func settingsHelpTitle(updates: Int, agentProposals: Int) -> String {
        let proposals = agentProposals == 1 ? "1 proposal from your agents is waiting for review"
                                            : "\(agentProposals) proposals from your agents are waiting for review"
        let update = updates == 1 ? "an update is available" : "\(updates) updates are available"
        switch (agentProposals > 0, updates > 0) {
        case (true, true): return "Open Settings: \(proposals) (Engine), and \(update) (Updates)"
        case (true, false): return "Open Settings: \(proposals)"
        case (false, true): return "Open Settings: \(update)"
        case (false, false): return "Open Settings"
        }
    }

    /// The Settings row's badge: the agents' proposals and the updates
    /// available, together (0 = none). VoiceOver names each part.
    nonisolated static func settingsBadgeCount(updates: Int, agentProposals: Int) -> Int {
        agentProposals + updates
    }

    /// The badge count a row shows (0 = none).
    func badge(for item: SidebarItem) -> Int {
        switch item {
        case .sessions:  return sessionsBadge
        case .changes:   return changesBadge
        case .lab:       return labBadge
        case .questions: return questionsBadge
        default:         return 0
        }
    }

    /// What VoiceOver says for a row beyond its title: the badge, the
    /// attention state and the gate. Pure, so it can be unit-tested.
    nonisolated static func accessibilityValue(for item: SidebarItem, badge: Int,
                                               attention: Bool, tabsGated: Bool) -> String {
        var parts: [String] = []
        if badge > 0 { parts.append(item.badgeDescription(badge)) }
        if attention { parts.append("needs attention") }
        if isDimmed(item, tabsGated: tabsGated) { parts.append("unavailable until Scout is set up") }
        return parts.joined(separator: ", ")
    }

    /// Whether a page row carries the attention mark: Health when run
    /// health is red. (The Settings row has its own, `settingsAttention`.)
    private func hasAttention(_ item: SidebarItem) -> Bool {
        item == .health && healthAttention
    }

    /// Opens the Settings window: at Engine when the engine needs the user
    /// (that comes first) or the agents' inbox has something to say (Agent
    /// copies is there), at Updates when an update is waiting, else where it was.
    private var settingsRow: some View {
        Button {
            if settingsAttention || agentProposals > 0 || agentInboxUnknown {
                HelpActions.showEngineSettings(openSettings)
            } else if settingsBadge > 0 {
                HelpActions.showSettings(openSettings, at: SettingsAnchor.updates)
            } else {
                openSettings()
            }
        } label: {
            Label {
                HStack(spacing: 6) {
                    Text("Settings…")
                    if settingsAttention {
                        Image(systemName: "exclamationmark.circle.fill")
                            .foregroundStyle(DS.Status.warn)
                            .help("Needs attention")
                    }
                    if agentProposals == 0 && agentInboxUnknown {
                        Image(systemName: "questionmark.circle")
                            .foregroundStyle(DS.Ink.p3)
                            .help("Scout can't tell whether your agents proposed anything: its last check didn't work")
                    }
                    Spacer(minLength: 0)
                }
                .contentShape(Rectangle())
            } icon: {
                Image(systemName: "gearshape")
            }
        }
        .buttonStyle(.plainHit) // ds-guard: hit area — a sidebar row, drawn like its neighbours
        .badge(Self.settingsBadgeCount(updates: settingsBadge, agentProposals: agentProposals))
        .help(ShortcutLabel.help(Self.settingsHelpTitle(updates: settingsBadge, agentProposals: agentProposals),
                                 AppShortcut.settings))
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Settings")
        .accessibilityValue(Self.settingsAccessibilityValue(updates: settingsBadge, attention: settingsAttention,
                                                            agentProposals: agentProposals,
                                                            agentInboxUnknown: agentInboxUnknown))
        .accessibilityHint("Opens the Settings window")
        .accessibilityIdentifier(Self.settingsRowIdentifier)
    }

    private func row(_ item: SidebarItem) -> some View {
        let attention = hasAttention(item)
        let count = badge(for: item)
        return Label {
            HStack(spacing: 6) {
                Text(item.title)
                if attention {
                    // A symbol, not a colour-only dot, so it reads without colour too.
                    Image(systemName: "exclamationmark.circle.fill")
                        .foregroundStyle(DS.Status.err)
                        .help("Needs attention")
                }
            }
        } icon: {
            Image(systemName: item.systemImage)
        }
        .badge(count)
        .opacity(Self.isDimmed(item, tabsGated: tabsGated) ? DS.Opacity.dimmed : 1)
        .tag(item)
        .accessibilityElement(children: .combine)
        .accessibilityLabel(item.title)
        .accessibilityValue(Self.accessibilityValue(for: item, badge: count,
                                                    attention: attention, tabsGated: tabsGated))
        .accessibilityIdentifier(item.accessibilityIdentifier)
    }
}
