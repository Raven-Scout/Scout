import SwiftUI

/// The frame of a page over the Daily Briefing list (the prototype's `.crumbs` row over `.mb`): a breadcrumb
/// row on sunk paper with Back and its keycap, the crumbs and, on an action item page, "k of N" with the
/// previous and next action item at the far end; below it the page's content, which scrolls; and an
/// optional bar pinned at the bottom.
///
/// It sets no minimum height, so the page always fits the window (`pageFitsWindowHeight`).
struct BriefingPageFrame<Content: View, Bar: View>: View {
    let crumbs: [BriefingBreadcrumb.Crumb]
    let pager: BriefingPager.Position?
    let onBack: () -> Void
    let onCrumb: (BriefingBreadcrumb.Crumb.Target) -> Void
    let onPage: (UUID) -> Void
    let content: Content
    let bar: Bar

    init(crumbs: [BriefingBreadcrumb.Crumb], pager: BriefingPager.Position?, onBack: @escaping () -> Void,
         onCrumb: @escaping (BriefingBreadcrumb.Crumb.Target) -> Void, onPage: @escaping (UUID) -> Void,
         @ViewBuilder content: () -> Content, @ViewBuilder bar: () -> Bar) {
        self.crumbs = crumbs
        self.pager = pager
        self.onBack = onBack
        self.onCrumb = onCrumb
        self.onPage = onPage
        self.content = content()
        self.bar = bar()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            breadcrumbRow
            EditorialRule()
            ScrollView {
                content
                    .frame(maxWidth: .infinity, alignment: .topLeading)
            }
            bar
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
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
                Spacer(minLength: 12)
                pagerControls(pager)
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
            Button(crumb.label) { onCrumb(target) }
                .buttonStyle(.dsLink)
                .lineLimit(1)
                .truncationMode(.tail)
                .frame(maxWidth: 420, alignment: .leading)
                .fixedSize(horizontal: true, vertical: false)
        } else if isLast {
            // The page itself: the strongest crumb.
            Text(crumb.label)
                .font(DS.font(.body, weight: .medium))
                .foregroundStyle(DS.Ink.p1)
                .truncationMode(.tail)
                .frame(maxWidth: 420, alignment: .leading)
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

extension BriefingPageFrame where Bar == EmptyView {
    /// A page with nothing pinned at the bottom.
    init(crumbs: [BriefingBreadcrumb.Crumb], pager: BriefingPager.Position?, onBack: @escaping () -> Void,
         onCrumb: @escaping (BriefingBreadcrumb.Crumb.Target) -> Void, onPage: @escaping (UUID) -> Void,
         @ViewBuilder content: () -> Content) {
        self.init(crumbs: crumbs, pager: pager, onBack: onBack, onCrumb: onCrumb, onPage: onPage,
                  content: content, bar: { EmptyView() })
    }
}
