import SwiftUI

/// The frame of a page over the Daily Briefing list (the prototype's `.crumbs` row over `.mb`): a breadcrumb
/// row on sunk paper with Back and its keycap, the crumbs and, on an action item page, "k of N" with the
/// previous and next action item at the far end; below it an optional header that stays put (the
/// prototype's `.mh`), the page's content, which scrolls, and an optional bar pinned at the bottom.
///
/// It sets no minimum height, so the page always fits the window (`pageFitsWindowHeight`).
struct BriefingPageFrame<Header: View, Content: View, Bar: View>: View {
    let crumbs: [BriefingBreadcrumb.Crumb]
    let pager: BriefingPager.Position?
    let onBack: () -> Void
    let onCrumb: (BriefingBreadcrumb.Crumb.Target) -> Void
    let onPage: (UUID) -> Void
    let header: Header
    let content: Content
    let bar: Bar
    /// False when the content lays out its own scrolling (`BriefingPageColumns`): it then fills the space
    /// between the header and the bar.
    let scrollsContent: Bool

    init(crumbs: [BriefingBreadcrumb.Crumb], pager: BriefingPager.Position?, onBack: @escaping () -> Void,
         onCrumb: @escaping (BriefingBreadcrumb.Crumb.Target) -> Void, onPage: @escaping (UUID) -> Void,
         scrollsContent: Bool = true, @ViewBuilder header: () -> Header, @ViewBuilder content: () -> Content,
         @ViewBuilder bar: () -> Bar) {
        self.crumbs = crumbs
        self.pager = pager
        self.onBack = onBack
        self.onCrumb = onCrumb
        self.onPage = onPage
        self.header = header()
        self.content = content()
        self.bar = bar()
        self.scrollsContent = scrollsContent
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            breadcrumbRow
            EditorialRule()
            header
            if scrollsContent {
                ThinScrollView {
                    content
                        .frame(maxWidth: .infinity, alignment: .topLeading)
                }
            } else {
                content
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
            bar
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        // The trackpad's two-finger swipe goes Back, as Esc and the Back button do.
        .swipeBack(onBack)
    }

    // MARK: - Breadcrumb row

    private var breadcrumbRow: some View {
        HStack(spacing: 8) {
            backButton
                .padding(.trailing, 6)
            ForEach(Array(crumbs.enumerated()), id: \.offset) { index, crumb in
                if index > 0 { separator }
                crumbView(crumb, isLast: index == crumbs.count - 1)
            }
            if let pager {
                // Below the crumbs' own priority: the crumbs take their width first, the gap the rest.
                Spacer(minLength: 12)
                    .layoutPriority(-2)
                pagerControls(pager)
                    .fixedSize()
            }
        }
        .font(DS.font(.body))
        .foregroundStyle(DS.Ink.p3)
        .lineLimit(1)
        .padding(.horizontal, 32)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DS.Paper.sunk)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Breadcrumb")
    }

    private var backButton: some View {
        Button(action: onBack) {
            HStack(spacing: 4) {
                Image(systemName: "chevron.left")
                    .font(DS.font(.caption2, weight: .semibold))
                Text("Back")
                Text(ShortcutLabel.text(AppShortcut.back))
                    .font(DS.font(.caption2, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p3)
                    .padding(.horizontal, 4)
                    .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(DS.Rule.hard, lineWidth: 0.5))
                    .padding(.leading, 2)
                    .accessibilityHidden(true)
            }
        }
        .buttonStyle(.ds(.secondary, size: .small))
        // Its natural width, always: the crumbs give way, never the "Esc" keycap.
        .fixedSize()
        .accessibilityLabel("Back")
        .help(ShortcutLabel.help("Back", AppShortcut.back))
    }

    private var separator: some View {
        Text("›")
            .foregroundStyle(DS.Ink.p3)
            .accessibilityHidden(true)
    }

    @ViewBuilder
    private func crumbView(_ crumb: BriefingBreadcrumb.Crumb, isLast: Bool) -> some View {
        if let target = crumb.target {
            // Gives way like the current page's crumb: a long title truncates rather than push the pager
            // past the window's edge.
            CrumbWidth(cap: 420) {
                Button(crumb.label) { onCrumb(target) }
                    .buttonStyle(.dsLink)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
            .layoutPriority(-1)
        } else if isLast {
            // The page itself: the strongest crumb.
            CrumbWidth(cap: 420) {
                Text(crumb.label)
                    .font(DS.font(.body, weight: .medium))
                    .foregroundStyle(DS.Ink.p1)
                    .truncationMode(.tail)
            }
            .layoutPriority(-1)
        } else {
            Text(crumb.label)
        }
    }

    private func pagerControls(_ pager: BriefingPager.Position) -> some View {
        HStack(spacing: 6) {
            Text("\(pager.index + 1) of \(pager.count)")
                .monospacedDigit()
                .fixedSize()
            pageButton("chevron.left", label: "Previous action item", to: pager.previous)
            pageButton("chevron.right", label: "Next action item", to: pager.next)
        }
    }

    private func pageButton(_ symbol: String, label: String, to id: UUID?) -> some View {
        Button {
            if let id { onPage(id) }
        } label: {
            Image(systemName: symbol)
                .font(DS.font(.caption2, weight: .semibold))
        }
        .buttonStyle(.ds(.secondary, size: .small))
        .disabled(id == nil)
        .accessibilityLabel(label)
        .help(label)
    }
}

/// A crumb at its own width, at most `cap`, and narrower when the row is short: a `frame(maxWidth:)` took
/// the whole cap for a short crumb, and opened a wide gap after "Daily Briefing".
private struct CrumbWidth: Layout {
    let cap: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) -> CGSize {
        guard let crumb = subviews.first else { return .zero }
        let width = min(crumb.sizeThatFits(.unspecified).width, cap, proposal.width ?? .infinity)
        return crumb.sizeThatFits(ProposedViewSize(width: width, height: proposal.height))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) {
        subviews.first?.place(at: bounds.origin, proposal: ProposedViewSize(bounds.size))
    }
}

extension BriefingPageFrame where Header == EmptyView, Bar == EmptyView {
    /// A page with all its content scrolling and nothing pinned at the bottom.
    init(crumbs: [BriefingBreadcrumb.Crumb], pager: BriefingPager.Position?, onBack: @escaping () -> Void,
         onCrumb: @escaping (BriefingBreadcrumb.Crumb.Target) -> Void, onPage: @escaping (UUID) -> Void,
         @ViewBuilder content: () -> Content) {
        self.init(crumbs: crumbs, pager: pager, onBack: onBack, onCrumb: onCrumb, onPage: onPage,
                  header: { EmptyView() }, content: content, bar: { EmptyView() })
    }
}
