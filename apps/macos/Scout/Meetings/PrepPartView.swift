import SwiftUI

/// One Prep part on the meeting page (the prototype's `.kbsec` under its `.kbl.h3` heading): read, its body
/// drawn as Markdown with a quiet wash under the pointer; edited, its body in a text box (`.secedit`) under the
/// same heading. A double-click on the body, or the accessibility action "Edit", opens the box; a read-only file
/// opens none.
struct PrepPartView: View {
    let heading: String?
    let pieces: [MeetingPage.Piece]
    /// False for a read-only file: no wash, no double-click.
    let editable: Bool
    /// The box is open on this part.
    let editing: Bool
    /// The box's text, as the meeting file editor last took it.
    let boxText: String
    let onBeginEdit: () -> Void
    /// Each change typed: whether the editor took it.
    let onEdit: (String) -> Bool
    /// The box let go of the keys: `byEscape` when Esc did it, so the page takes them.
    let onEndEdit: (_ byEscape: Bool) -> Void
    /// The box took the keys (true) or let them go (false).
    let onFocus: (Bool) -> Void

    @State private var hovered = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let heading {
                PageSectionLabel(heading, wraps: true)
            }
            if editing {
                MeetingTextEditor(style: .part, text: boxText, identifier: MeetingPage.partEditorID,
                                  label: heading.map { "\($0), editing" } ?? "Prep, editing",
                                  focusOnAppear: true, onEdit: onEdit,
                                  onFocus: { has in
                                      onFocus(has)
                                      if !has { onEndEdit(false) }
                                  },
                                  onEscape: { onEndEdit(true) })
                    // `.kbsec.editing { margin: 0 -8px }`: the box reaches 8 past the text on each side.
                    .padding(.horizontal, -8)
            } else {
                read
            }
        }
    }

    @ViewBuilder
    private var read: some View {
        let content = Group {
            if pieces.isEmpty {
                MeetingPlaceholder(editable ? "Nothing here yet. Double-click to write." : "Nothing here yet.")
            } else {
                MeetingPiecesView(pieces: pieces)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        if editable {
            content
                // `.kbsec { padding: 2px 8px; margin: 0 -8px; border-radius: 8px }`, sunk under the pointer.
                .padding(.vertical, 2)
                .padding(.horizontal, 8)
                .background(hovered ? DS.Paper.sunk : .clear, in: RoundedRectangle(cornerRadius: 8))
                .padding(.horizontal, -8)
                .contentShape(Rectangle())
                .onHover { hovered = $0 }
                .onTapGesture(count: 2, perform: onBeginEdit)
                .help("Double-click to edit this section")
                .accessibilityAction(named: "Edit", onBeginEdit)
        } else {
            content
        }
    }
}

/// A body as the meeting page draws it (`MeetingPage.pieces`): Markdown at the page's reading size, and each
/// whole-line HTML comment as a quiet hint.
struct MeetingPiecesView: View {
    let pieces: [MeetingPage.Piece]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(pieces.enumerated()), id: \.offset) { _, piece in
                switch piece {
                case .blocks(let blocks):
                    // The prototype's `.kbl`: 15/1.55, the page's reading size.
                    MarkdownBodyView(blocks: blocks, reading: .page)
                case .hint(let text):
                    MeetingPlaceholder(text)
                }
            }
        }
    }
}

/// The prototype's `.kbl .ph`: italic, the quietest ink, at the reading size.
struct MeetingPlaceholder: View {
    let text: String

    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .dsReading(.headline, lineHeight: 1.55)
            .italic()
            .foregroundStyle(DS.Ink.p3)
            .fixedSize(horizontal: false, vertical: true)
    }
}
