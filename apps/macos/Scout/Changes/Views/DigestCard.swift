import SwiftUI

/// "What Scout is working on": the week's digest, pinned at the top of the Changes tab (spec §10).
///
/// The engine assembles it deterministically (no model call), so this view only lays the sections
/// out. A change shows its one-sentence summary, never its `chg-…` id; empty sections are left out.
struct DigestCard: View {
    let digest: ChangesDigest
    /// How many changes are on trial (`testingCount(rows:listed:)`). The digest lists only the few that
    /// end soonest, so the heading counts from the change list.
    let testingCount: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text("What Scout is working on")
                    .dsFont(.body, .serif, weight: .semibold)
                    .foregroundStyle(DS.Ink.p1)
                if let week = Self.weekLabel(digest.weekOf) {
                    Text(week)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                }
            }
            engagement
            if Self.isQuiet(digest, testingCount: testingCount) {
                Text("Nothing to report yet this week.")
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p2)
            }
            if testingCount > 0 {
                section(Self.testingTitle(testingCount)) {
                    ForEach(digest.testing) { item in
                        row(item.summary, trailing: Self.daysLeft(item.daysLeft))
                    }
                    if let note = Self.testingNote(count: testingCount, listed: digest.testing.count) {
                        Text(note)
                            .font(DS.font(.caption))
                            .foregroundStyle(DS.Ink.p3)
                    }
                }
            }
            if !digest.shipped.isEmpty {
                section("Just shipped (\(digest.shipped.count))") {
                    ForEach(digest.shipped) { item in row(item.summary) }
                }
            }
            if !digest.learned.isEmpty {
                section("What it learned") {
                    ForEach(digest.learned) { item in learnedRow(item) }
                }
            }
        }
        .editorialCard()
        .accessibilityElement(children: .contain)
        .accessibilityLabel("What Scout is working on")
    }

    // MARK: - Pieces

    private var engagement: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(Self.engagementLine(digest.engagement, noise: digest.noise))
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                let spark = Self.sparkline(digest.days.map(\.engagement))
                if !spark.isEmpty {
                    Text(spark)
                        .font(DS.font(.label, .mono))
                        .foregroundStyle(DS.Ink.p2)
                        .accessibilityLabel("Engagement by day, \(digest.days.count) days")
                }
                Text("feedback \(digest.engagement.feedback) · sessions that used Scout \(digest.engagement.reliance)")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
            }
        }
    }

    private func section<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(DS.font(.label, weight: .semibold))
                .foregroundStyle(DS.Ink.p1)
            content()
        }
    }

    private func row(_ text: String, trailing: String? = nil) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text("•").foregroundStyle(DS.Ink.p3).accessibilityHidden(true)
            Text(text)
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
            if let trailing {
                Text("— \(trailing)")
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func learnedRow(_ item: DigestLearned) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text("•").foregroundStyle(DS.Ink.p3).accessibilityHidden(true)
            Text(item.summary)
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
            if let mark = Self.mark(item) {
                DSPill(mark.words, tone: mark.tone)
            }
        }
    }

    // MARK: - Words (pure, so they are unit-tested)

    /// "Your engagement: 41 this week (up 12% vs last), noise 6 (down 2)".
    nonisolated static func engagementLine(_ engagement: DigestEngagement, noise: DigestNoise) -> String {
        let versus: String
        if let pct = engagement.changePct {
            let rounded = Int(pct.rounded())
            if rounded > 0 { versus = "up \(rounded)% vs last" }
            else if rounded < 0 { versus = "down \(-rounded)% vs last" }
            else { versus = "the same as last week" }
        } else {
            versus = "nothing from last week to compare"
        }
        let delta = noise.thisWeek - noise.lastWeek
        let noiseMove = delta > 0 ? "up \(delta)" : delta < 0 ? "down \(-delta)" : "no change"
        return "Your engagement: \(engagement.thisWeek) this week (\(versus)), noise \(noise.thisWeek) (\(noiseMove))"
    }

    /// The changes on trial: the same rule the engine uses to pick the ones it lists.
    nonisolated static func onTrial(_ rows: [ChangeRow]) -> [ChangeRow] {
        rows.filter { $0.test.state == "testing" }
    }

    /// How many changes are on trial: the rows on trial in the change list, and never fewer than the
    /// digest itself lists.
    nonisolated static func testingCount(rows: [ChangeRow], listed: Int) -> Int {
        max(onTrial(rows).count, listed)
    }

    nonisolated static func testingTitle(_ count: Int) -> String {
        "Testing now (\(count))"
    }

    /// Said under the listed rows when more are on trial than the digest lists; nil otherwise.
    nonisolated static func testingNote(count: Int, listed: Int) -> String? {
        guard listed > 0, count > listed else { return nil }
        return listed == 1 ? "Only the one ending soonest is listed." : "Only the \(listed) ending soonest are listed."
    }

    /// The pill on a finished test: helped, looks harmful or undone; nil for anything else.
    nonisolated static func mark(_ item: DigestLearned) -> VerdictMark? {
        VerdictMark.of(verdict: item.verdict, suspect: item.suspect, undone: false)
    }

    nonisolated static func daysLeft(_ days: Int) -> String {
        "\(days) day\(days == 1 ? "" : "s") left"
    }

    /// One block per day, scaled to the busiest day.
    nonisolated static func sparkline(_ values: [Int]) -> String {
        let blocks = Array("▁▂▃▄▅▆▇█")
        guard let top = values.max(), top > 0 else { return String(repeating: blocks[0], count: values.count) }
        return String(values.map { blocks[Int((Double(max($0, 0)) / Double(top) * 7).rounded())] })
    }

    /// "Week of Nov 16" from the Monday's `YYYY-MM-DD`; nil when the engine sent none.
    nonisolated static func weekLabel(_ weekOf: String) -> String? {
        guard !weekOf.isEmpty else { return nil }
        let parser = DateFormatter()
        parser.locale = Locale(identifier: "en_US_POSIX")
        parser.dateFormat = "yyyy-MM-dd"
        guard let date = parser.date(from: weekOf) else { return "Week of \(weekOf)" }
        return "Week of " + date.formatted(.dateTime.month(.abbreviated).day())
    }

    /// Nothing for the card to list, and nothing waiting in the cards under it either.
    nonisolated static func isQuiet(_ digest: ChangesDigest, testingCount: Int) -> Bool {
        testingCount == 0 && digest.shipped.isEmpty && digest.learned.isEmpty
            && digest.needsOK == 0 && (digest.bypassed ?? 0) == 0
    }
}
