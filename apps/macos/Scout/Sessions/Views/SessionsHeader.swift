import SwiftUI

/// The page's title and, under it, how many sessions need you, are working
/// and are waiting. Nothing else: no search, filters or view switch, because
/// the page lists only those sessions. When the list on screen is old, the
/// line also says when it was last read.
struct SessionsHeader: View {
    /// "2 need you · 3 working", or nil when the page lists nothing or
    /// hasn't read the list yet.
    let summary: String?
    /// Read inside a `TimelineView`: `lastRefreshAt` is deliberately not
    /// published, so the line ticks without re-rendering the page.
    let service: SessionIndexService

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text("Sessions")
                .dsFont(.display, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
                .lineLimit(1)
                .fixedSize()
                .glossaryHelp(.session)
            TimelineView(.periodic(from: .now, by: 10)) { context in
                let stale = SessionsFormat.staleNote(
                    lastReadAt: service.lastRefreshAt ?? service.index?.generatedAt, now: context.date)
                if let line = Self.line(summary: summary, staleNote: stale) {
                    Text(line)
                        .font(DS.font(.label))
                        .foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 24)
        .padding(.vertical, 16)
    }

    /// The counts, then the age of an old list. nil when there is neither.
    nonisolated static func line(summary: String?, staleNote: String?) -> String? {
        let parts = [summary, staleNote].compactMap { $0 }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    /// A long project name is shortened in the middle, so a pill that holds
    /// it can't widen its row past the page; the full name is in the tooltip.
    nonisolated static func menuTitle(_ name: String, limit: Int = 22) -> String {
        guard name.count > limit, limit > 1 else { return name }
        let head = (limit - 1) / 2 + (limit - 1) % 2
        let tail = (limit - 1) / 2
        return String(name.prefix(head)) + "…" + String(name.suffix(tail))
    }
}
