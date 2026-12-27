import SwiftUI

/// One file the Scout Digest asks the reader to look at (the prototype's `.dg`): the note's name in the
/// accent with a chevron at the far end, and why it needs attention under it in the reading voice. A row
/// with a note is one button that opens it; a row without one is its text. The rail card clamps the reason
/// to two lines; the digest page shows it whole.
struct DigestFileRow: View {
    let file: DigestContent.FileLine
    /// Nil: the reason shows whole.
    let lineLimit: Int?
    let open: (String) -> Void

    var body: some View {
        if let note = file.note {
            Button { open(note) } label: {
                row(opens: true)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plainHit)
            .help("Open \(file.name)")
            .accessibilityLabel(file.name)
            .accessibilityHint(Self.hint(file.reason))
        } else {
            row(opens: false)
                .accessibilityElement(children: .combine)
        }
    }

    /// What VoiceOver reads after the name: the reason as plain text, its Markdown marks dropped.
    static func hint(_ reason: String) -> String {
        ActionItemsParser.plainSubject(reason)
    }

    private func row(opens: Bool) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(file.name)
                    .font(DS.font(.body, weight: .medium))
                    .foregroundStyle(opens ? DS.Accent.ink : DS.Ink.p1)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 4)
                if opens {
                    Image(systemName: "chevron.right")
                        .font(DS.font(.caption2))
                        .foregroundStyle(DS.Ink.p3)
                        .accessibilityHidden(true)
                }
            }
            if !file.reason.isEmpty {
                InlineMarkdownText(file.reason)
                    .dsReading(.body, lineHeight: 1.4)
                    .foregroundStyle(DS.Ink.p2)
                    .lineLimit(lineLimit)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 8)
    }
}
