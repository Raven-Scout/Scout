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

    /// Only links with an external URL open here; in-app refs (cross-refs) and
    /// plain tokens surface as chips in the collapsed header, not this list.
    private var openableLinks: [TaskDeepLink] { links.filter { $0.openURL != nil } }

    var body: some View {
        if openableLinks.isEmpty {
            EmptyView()
        } else if asRows {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(openableLinks) { link in
                    if case .entity(let target, _) = link, let openKBNote {
                        PageLinkRow(title: label(for: link), systemImage: iconName(for: link), external: false,
                                    help: "Open \(link.displayLabel)") { openKBNote(target) }
                    } else if let url = link.openURL {
                        PageLinkRow(title: label(for: link), systemImage: iconName(for: link), external: true,
                                    help: url.absoluteString) { NSWorkspace.shared.open(url) }
                    }
                }
            }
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

/// One link on a page's side column (the prototype's `.lnk`): an icon, the name with an optional line under
/// it, and an arrow that says whether it opens in the app (›) or outside it (↗).
struct PageLinkRow: View {
    let title: String
    let systemImage: String
    var sublabel: String? = nil
    let external: Bool
    let help: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: systemImage)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Accent.ink)
                    .frame(width: 14)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 1) {
                    Text(title)
                        .font(DS.font(.body))
                        .foregroundStyle(DS.Ink.p1)
                        .lineLimit(1)
                        .truncationMode(.tail)
                    if let sublabel {
                        Text(sublabel)
                            .font(DS.font(.caption))
                            .foregroundStyle(DS.Ink.p3)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 4)
                Image(systemName: external ? "arrow.up.right" : "chevron.right")
                    .font(DS.font(.caption2))
                    .foregroundStyle(DS.Ink.p3)
                    .accessibilityHidden(true)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .editorialCard(padding: 0, cornerRadius: 8)
        }
        .buttonStyle(.dsCard(cornerRadius: 8))
        .help(help)
    }
}
