import SwiftUI

/// A lab thread's comments, on the thread, a question or an experiment, with
/// replies indented under the comment they answer. The byline matches Action
/// Items' `CommentListView`: `>` for Scout, `//` for the owner, `·` for anyone
/// else, then the author and the stamp in mono. An owner comment Scout hasn't
/// answered says when Scout will answer it, for the thread's status (ruling R6), so a
/// steer never seems to vanish.
///
/// `CommentListView` is typed to `TaskComment` and stays untouched (ruling P3-f).
struct LabCommentList: View {
    let comments: [LabComment]
    /// The thread's status, which decides the waiting line (`LabThreadModel.waitingLine`).
    let status: String

    var body: some View {
        if comments.isEmpty {
            EmptyView()
        } else {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(Array(comments.enumerated()), id: \.offset) { _, c in
                    LabCommentRow(comment: c, status: status)
                }
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(DS.Paper.sunk.opacity(0.6))
            .overlay(alignment: .leading) {
                Rectangle().fill(DS.Rule.hard).frame(width: 2)
            }
            .clipShape(RoundedRectangle(cornerRadius: 6))
        }
    }
}

/// One comment, its waiting note, and its replies below it, indented.
private struct LabCommentRow: View {
    let comment: LabComment
    let status: String

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .top, spacing: 8) {
                Text(LabCommentList.markGlyph(for: comment))
                    .font(DS.font(.caption, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p4)
                    .padding(.top, 2)
                    .frame(width: 14, alignment: .leading)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(comment.author)
                            .font(DS.font(.label, weight: .medium))
                            .foregroundStyle(comment.isScout ? DS.Accent.ink : DS.Ink.p2)
                        if let stamp = comment.stamp, !stamp.isEmpty {
                            Text(stamp)
                                .font(DS.font(.caption, .mono))
                                .foregroundStyle(DS.Ink.p4)
                        }
                    }
                    InlineMarkdownText(comment.text)
                        .dsFont(.body, .serif)
                        .foregroundStyle(DS.Ink.p3)
                        .lineSpacing(2)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                    if let waiting = LabThreadModel.waitingNote(comment, status: status) {
                        Text(waiting)
                            .font(DS.font(.caption))
                            .italic()
                            .foregroundStyle(DS.Ink.p4)
                    }
                }
            }
            if !comment.replies.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(Array(comment.replies.enumerated()), id: \.offset) { _, reply in
                        LabCommentRow(comment: reply, status: status)
                    }
                }
                .padding(.leading, 22)
            }
        }
    }

}

extension LabCommentList {
    /// The marks `CommentListView` draws. Scout is `LabComment.isScout`, the same rule
    /// the author's ink, the waiting note and the reply count use.
    static func markGlyph(for comment: LabComment) -> String {
        if comment.isScout { return ">" }
        if CommentAuthor.isOwn(commentAuthor: comment.author, userName: CommentAuthor.configuredName()) { return "//" }
        return "·"
    }
}
