import SwiftUI

/// The Lab's right pane while no thread is chosen: the newest finding in full, then the next
/// few, each from its thread's newest result (`LabFindings.front`). A Lab with no findings
/// shows one sentence. Before the list has been read it shows nothing.
struct LabFindingsPane: View {
    let front: LabFindingsFront
    /// The newest finding read from its thread's page; nil until that arrives, or when the
    /// page says no more than the list does. The list's sentence shows meanwhile.
    let newestDetail: LabFindingDetail?
    var now: Date = Date()
    /// Opens a thread by its slug.
    let open: (String) -> Void

    var body: some View {
        switch front {
        case .waiting:
            Color.clear
        case .empty(let sentence):
            Text(sentence)
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p3)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
                .padding(28)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        case .findings(let newest, let more):
            ScrollView {
                VStack(alignment: .leading, spacing: 28) {
                    newestSection(newest)
                    if !more.isEmpty {
                        moreSection(more)
                    }
                }
                .frame(maxWidth: 640, alignment: .leading)
                .padding(28)
                .frame(maxWidth: .infinity, alignment: .topLeading)
            }
            .scrollIndicators(.automatic)
        }
    }

    // MARK: - Newest

    private func newestSection(_ finding: LabFinding) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            heading(LabFindings.newestHeading)
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text("\(LabFindings.dayText(finding, now: now)) · \(finding.threadTitle)")
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
                if let verdict = finding.latest.verdict {
                    DSPill(verdict, tone: LabChangeRow.tone(for: verdict))
                }
            }
            if !finding.question.isEmpty {
                labelled(LabFindings.questionLabel) {
                    Text(finding.question)
                        .dsFont(.body, .serif)
                        .foregroundStyle(DS.Ink.p2)
                        .lineSpacing(2)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
                heading(LabFindings.foundLabel)
                    .padding(.top, 4)
            }
            InlineMarkdownText(newestDetail?.text ?? finding.latest.headline)
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p1)
                .lineSpacing(3)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            if let changed = newestDetail?.changed {
                InlineMarkdownText("\(LabFindings.changedLabel): \(changed)")
                    .dsFont(.body, .serif)
                    .foregroundStyle(DS.Ink.p2)
                    .lineSpacing(2)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            Button(LabFindings.readThread) { open(finding.slug) }
                .buttonStyle(.ds(.link, size: .small))
                .accessibilityLabel("\(LabFindings.readThread): \(finding.threadTitle)")
                .accessibilityIdentifier("lab-finding-newest")
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - More

    private func moreSection(_ findings: [LabFinding]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            heading(LabFindings.moreHeading)
            ForEach(findings) { finding in
                Button { open(finding.slug) } label: {
                    HStack(alignment: .firstTextBaseline, spacing: 10) {
                        Text(LabFindings.dayText(finding, now: now))
                            .font(DS.font(.caption, .mono))
                            .foregroundStyle(DS.Ink.p4)
                            .frame(minWidth: 84, alignment: .leading)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(finding.threadTitle)
                                .font(DS.font(.body, weight: .semibold))
                                .foregroundStyle(DS.Ink.p1)
                                .multilineTextAlignment(.leading)
                                .fixedSize(horizontal: false, vertical: true)
                            if !finding.question.isEmpty {
                                Text(finding.question)
                                    .font(DS.font(.label))
                                    .foregroundStyle(DS.Ink.p3)
                                    .multilineTextAlignment(.leading)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            Text(finding.latest.headline)
                                .dsFont(.body, .serif)
                                .foregroundStyle(DS.Ink.p2)
                                .multilineTextAlignment(.leading)
                                .lineSpacing(2)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        Spacer(minLength: 0)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .editorialCard(padding: 12)
                }
                .buttonStyle(.dsCard())
                .accessibilityElement(children: .combine)
                .accessibilityHint("Opens \(finding.threadTitle)")
                .accessibilityIdentifier("lab-finding-\(finding.id)")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func labelled(_ title: String, @ViewBuilder _ content: () -> some View) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            heading(title)
            content()
        }
    }

    private func heading(_ title: String) -> some View {
        Text(title.uppercased())
            .font(DS.font(.caption2, weight: .semibold))
            .foregroundStyle(DS.Ink.p3)
            .accessibilityLabel(title)
            .accessibilityAddTraits(.isHeader)
    }
}
