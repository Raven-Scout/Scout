import SwiftUI
import AppKit

/// Deep-link chips for Linear tickets, GitHub PRs, and Slack threads.
/// Editorial style: boxed chip with tinted icon + label + subtle arrow.
struct TaskLinksView: View {
    let links: [TaskDeepLink]
    /// The card's header already shows a chip for each of these links (its
    /// refs field is on): these then aren't Tab stops of their own. With
    /// Keyboard navigation on, Tab stopped on each link twice, the second
    /// time here, just under the description, where the hand check saw no
    /// ring (UI audit T4). Off, these are the only chips, and stay stops.
    var headerHasChips = false
    /// The action item page's References: one link row per link (`PageLinkRow`), stacked, instead of
    /// chips in a line.
    var asRows = false
    @Environment(\.openKBNote) private var openKBNote
    /// Rows only: where a cross-ref (`#TAG`) goes. Without it a cross-ref row is inert.
    @Environment(\.revealTaggedTask) private var revealTaggedTask

    /// On a card only links with an external URL open here; in-app refs
    /// (cross-refs) and plain tokens surface as chips in the collapsed header,
    /// not this list. The page's rows (`asRows`) list every link.
    private var openableLinks: [TaskDeepLink] { links.filter { $0.openURL != nil } }

    var body: some View {
        if asRows ? links.isEmpty : openableLinks.isEmpty {
            EmptyView()
        } else if asRows {
            rows
        } else {
            HStack(spacing: 6) {
                ForEach(openableLinks) { link in
                    if case .entity(let target, _) = link, let openKBNote {
                        // In the KB tab, not Obsidian (Raven-Scout/Scout#295).
                        Button {
                            openKBNote(target)
                        } label: {
                            chipBody(for: link, external: false)
                        }
                        .buttonStyle(.plainHit)
                        .dsSkipsTab(headerHasChips)
                        .help("Open \(link.displayLabel) in the Knowledge Base")
                    } else if let url = link.openURL {
                        Button {
                            NSWorkspace.shared.open(url)
                        } label: {
                            chipBody(for: link)
                        }
                        .buttonStyle(.plainHit)
                        .dsSkipsTab(headerHasChips)
                        .help(url.absoluteString)
                    }
                }
            }
        }
    }

    /// Every link, in order, as the prototype's `refLinks` lists them: a note and a cross-ref open in the app,
    /// a PR, ticket or thread outside it, and a plain reference is an inert row.
    private var rows: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(links) { link in
                switch link {
                case .entity(let target, _) where openKBNote != nil:
                    PageLinkRow(title: label(for: link), systemImage: iconName(for: link), opens: .inApp,
                                help: "Open \(link.displayLabel)") { openKBNote?(target) }
                case .crossRef(let tag) where revealTaggedTask != nil:
                    PageLinkRow(title: label(for: link), systemImage: iconName(for: link), opens: .inApp,
                                help: "Open the action item #\(tag)") { revealTaggedTask?(tag) }
                default:
                    if let url = link.openURL {
                        PageLinkRow(title: label(for: link), systemImage: iconName(for: link), opens: .outside,
                                    help: url.absoluteString) { NSWorkspace.shared.open(url) }
                    } else {
                        PageLinkRow(title: label(for: link), systemImage: iconName(for: link), opens: nil,
                                    help: link.displayLabel)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func chipBody(for link: TaskDeepLink, external: Bool = true) -> some View {
        HStack(spacing: 5) {
            Image(systemName: iconName(for: link))
                .font(DS.font(.caption2))
                .foregroundStyle(iconColor(for: link))
            Text(label(for: link))
            Image(systemName: external ? "arrow.up.right" : "arrow.right")
                .font(DS.font(.micro))
                .foregroundStyle(DS.Ink.p4)
        }
        .dsTag()
    }

    private func iconName(for link: TaskDeepLink) -> String {
        switch link {
        case .linear:      return "l.circle"
        case .githubPR:    return "circle.fill"
        case .slackThread: return "number"
        case .entity:      return "doc.text"
        case .crossRef:    return "number.square"
        case .plainRef:    return "tag"
        }
    }

    private func iconColor(for link: TaskDeepLink) -> Color {
        switch link {
        case .linear:      return Color(red: 0.45, green: 0.35, blue: 0.80)
        case .githubPR:    return DS.Ink.p2
        case .slackThread: return Color(red: 0.80, green: 0.40, blue: 0.55)
        case .entity, .crossRef, .plainRef: return DS.Ink.p3
        }
    }

    private func label(for link: TaskDeepLink) -> String {
        switch link {
        case .linear(let id):               return id
        case .githubPR(let repo, let n, _): return "\(repo)#\(n)"
        case .slackThread:                  return "slack thread"
        case .entity, .crossRef, .plainRef: return link.displayLabel
        }
    }
}

