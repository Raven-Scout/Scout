import SwiftUI

/// What an expanded step shows: a body too long for the row, its sub-bullets and
/// context note (as the List card shows them), its links, the session when it
/// differs from the topic's, and Launch Claude.
struct StepDetailView: View {
    /// A body this short already reads in full on the row's second line.
    static let rowLineLength = 80
    /// Lines the detail up with the row's title: leading padding, chevron, gap.
    static let titleInset: CGFloat = 7 + 12 + 4

    let task: ActionTask
    let rootSession: String?
    /// The board's prompt for this step, the same one the inline box sends.
    let prompt: @MainActor () async -> String
    var fullContext: (@MainActor () async -> String)? = nil
    let scoutDirectory: URL

    @State private var launchError: String?

    private var session: String? {
        task.fields.session.flatMap { $0 == rootSession ? nil : $0 }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if task.body.count > Self.rowLineLength {
                InlineMarkdownText(task.body)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            if !task.details.isEmpty {
                TaskDetailsView(details: task.details)
            }
            // Keyed by tag so a re-tagged item drops the old note's cached text.
            TaskContextNoteSection(tag: task.shortPrefix, scoutDirectory: scoutDirectory)
                .id(task.shortPrefix)
            TaskLinksView(links: task.deepLinks)
            HStack(spacing: 12) {
                if let session {
                    SessionLink(session: session)
                }
                if let carried = task.carriedInFrom {
                    Text("Carried in \(carried.formatted(.dateTime.day().month(.abbreviated)))")
                        .textSelection(.enabled)
                }
                Spacer(minLength: 0)
                LaunchClaudeMenu(
                    prompt: fullContext ?? prompt,
                    scoutDirectory: scoutDirectory,
                    style: .split,
                    session: task.fields.session,
                    referencePrompt: prompt,
                    launchError: $launchError
                )
            }
            .font(DS.font(.caption))
            .foregroundStyle(DS.Ink.p3)
            if let launchError {
                Text(launchError)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
                    .textSelection(.enabled)
            }
        }
        .padding(.leading, Self.titleInset)
        .padding(.trailing, 14)
        .padding(.bottom, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
