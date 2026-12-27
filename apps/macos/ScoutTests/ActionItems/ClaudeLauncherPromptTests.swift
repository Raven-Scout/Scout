import SwiftUI
import Testing
import Foundation
@testable import Scout

@Suite("ClaudeLauncher — prompt builder")
struct ClaudeLauncherPromptTests {
    @Test func subjectOnly() {
        let task = makeTask(plainSubject: "Reply to Priya's RFC")
        #expect(ClaudeLauncher.prompt(for: task) == """
        Help me make progress on this action item:

        Reply to Priya's RFC
        """)
    }

    @Test func includesBodyWhenPresent() {
        let task = makeTask(
            plainSubject: "Cut release",
            body: "Blocking the mobile team — they want the tag by EOD."
        )
        #expect(ClaudeLauncher.prompt(for: task).contains(
            "Blocking the mobile team — they want the tag by EOD."
        ))
    }

    @Test func includesPriorComments() {
        let task = makeTask(
            plainSubject: "Investigate pager storm",
            comments: [
                TaskComment(author: "alex", timestamp: "2026-04-20 10:00 AM ET",
                            text: "Saw three alerts in ten minutes."),
                TaskComment(author: "priya", timestamp: "",
                            text: "Probably related to the queue drain we shipped."),
            ]
        )
        let out = ClaudeLauncher.prompt(for: task)
        #expect(out.contains("Prior comments:"))
        #expect(out.contains("- alex (2026-04-20 10:00 AM ET): Saw three alerts in ten minutes."))
        #expect(out.contains("- priya: Probably related to the queue drain we shipped."))
    }

    @Test func includesDeepLinks() {
        let task = makeTask(
            plainSubject: "Land PROJ-123",
            deepLinks: [
                .linear(id: "PROJ-123"),
                .githubPR(
                    repo: "acme/app",
                    number: 42,
                    rawURL: URL(string: "https://github.com/acme/app/pull/42")!
                ),
            ]
        )
        let out = ClaudeLauncher.prompt(for: task)
        #expect(out.contains("Links:"))
        #expect(out.contains("- PR acme/app#42: https://github.com/acme/app/pull/42"))
        // Linear URL depends on user's workspace — just assert the label line exists.
        #expect(out.contains("- Linear PROJ-123:"))
    }

    @Test func skipsEmptySections() {
        let task = makeTask(plainSubject: "Bare task")
        let out = ClaudeLauncher.prompt(for: task)
        #expect(!out.contains("Prior comments:"))
        #expect(!out.contains("Links:"))
    }

    @Test func conciseIncludesOnlySubjectAndBody() {
        let task = makeTask(
            plainSubject: "Prepare release notes",
            body: "Summarize the fixes.",
            comments: [TaskComment(author: "alex", timestamp: "", text: "Include metrics.")],
            deepLinks: [.linear(id: "PROJ-123")]
        )
        let out = ClaudeLauncher.prompt(for: task, format: .concise)
        #expect(out == "Prepare release notes\nSummarize the fixes.")
    }

    @Test func markdownChecklistIncludesStatusContextAndLinks() {
        let task = makeTask(
            plainSubject: "Land PROJ-123",
            body: "Confirm the rollout plan.",
            deepLinks: [
                .githubPR(
                    repo: "example-org/app",
                    number: 42,
                    rawURL: URL(string: "https://github.com/example-org/app/pull/42")!
                ),
            ]
        )
        let out = ClaudeLauncher.prompt(for: task, format: .markdownChecklist)
        #expect(out.contains("- [ ] Land PROJ-123"))
        #expect(out.contains("  Confirm the rollout plan."))
        #expect(out.contains("[PR example-org/app#42](https://github.com/example-org/app/pull/42)"))
    }

    @Test func bulkFullContextHasOneHeadingPerTask() {
        let tasks = [makeTask(plainSubject: "First"), makeTask(plainSubject: "Second")]
        let out = ClaudeLauncher.prompt(for: tasks, format: .fullContext)
        #expect(out.hasPrefix("Help me make progress on these 2 action items:"))
        #expect(out.contains("## 1. First"))
        #expect(out.contains("## 2. Second"))
    }

    @Test func emptyBulkCopyIsEmpty() {
        #expect(ClaudeLauncher.prompt(for: [], format: .fullContext).isEmpty)
    }

    @Test func fullContextIncludesDetailsBeforeCommentsAndLinks() throws {
        let task = makeTask(
            plainSubject: "Order the roadmap items",
            comments: [TaskComment(author: "alex", timestamp: "", text: "Agreed.")],
            deepLinks: [.linear(id: "PROJ-1234")],
            details: [
                TaskDetail(depth: 0, text: "Due Tuesday; never left Todo."),
                TaskDetail(depth: 1, text: "The customer opens this tracker on Tuesday."),
                TaskDetail(depth: 0, text: "Run this\n```\nmake test\n```"),
            ]
        )
        let out = ClaudeLauncher.prompt(for: task)
        #expect(out.contains("""
        Order the roadmap items

        Context:
        - Due Tuesday; never left Todo.
          - The customer opens this tracker on Tuesday.
        - Run this
          ```
          make test
          ```
        """))
        let context = try #require(out.range(of: "Context:"))
        let comments = try #require(out.range(of: "Prior comments:"))
        let links = try #require(out.range(of: "Links:"))
        #expect(context.lowerBound < comments.lowerBound)
        #expect(comments.lowerBound < links.lowerBound)
    }

    @Test func fullContextUnchangedWithoutDetails() {
        let task = makeTask(plainSubject: "Cut release", body: "Tag by EOD.")
        #expect(ClaudeLauncher.prompt(for: task) == """
        Help me make progress on this action item:

        Cut release

        Tag by EOD.
        """)
    }

    @Test func conciseFallsBackToFirstDetail() {
        let task = makeTask(
            plainSubject: "Order the roadmap items",
            details: [TaskDetail(depth: 0, text: "Due Tuesday."), TaskDetail(depth: 0, text: "More.")]
        )
        #expect(ClaudeLauncher.prompt(for: task, format: .concise) == "Order the roadmap items\nDue Tuesday.")
    }

    @Test func checklistNestsDetailsUnderTheItem() {
        let task = makeTask(
            plainSubject: "Order the roadmap items",
            details: [TaskDetail(depth: 0, text: "Due Tuesday."), TaskDetail(depth: 1, text: "Customer review.")]
        )
        #expect(ClaudeLauncher.prompt(for: task, format: .markdownChecklist) == """
        - [ ] Order the roadmap items
          - Due Tuesday.
            - Customer review.
        """)
    }

    @Test func fullContextPlacesNoteAfterDetailsBeforeComments() throws {
        let task = makeTask(
            plainSubject: "Order the roadmap items",
            comments: [TaskComment(author: "alex", timestamp: "", text: "Agreed.")],
            deepLinks: [.linear(id: "PROJ-1234")],
            details: [TaskDetail(depth: 0, text: "Due Tuesday.")]
        )
        let out = ClaudeLauncher.prompt(for: task, contextNote: "Waiting on Priya.\n\n- Ticket never left Todo.")
        #expect(out.contains("Context note:\nWaiting on Priya.\n\n- Ticket never left Todo."))
        let details = try #require(out.range(of: "Context:\n"))
        let note = try #require(out.range(of: "Context note:"))
        let comments = try #require(out.range(of: "Prior comments:"))
        let links = try #require(out.range(of: "Links:"))
        #expect(details.lowerBound < note.lowerBound)
        #expect(note.lowerBound < comments.lowerBound)
        #expect(comments.lowerBound < links.lowerBound)
    }

    @Test func nilOrBlankNoteLeavesPromptUnchanged() {
        let task = makeTask(plainSubject: "Cut release", body: "Tag by EOD.",
                            details: [TaskDetail(depth: 0, text: "Mobile team waits.")])
        let baseline = ClaudeLauncher.prompt(for: task)
        #expect(ClaudeLauncher.prompt(for: task, contextNote: nil) == baseline)
        #expect(ClaudeLauncher.prompt(for: task, contextNote: "  \n") == baseline)
        #expect(!baseline.contains("Context note:"))
    }

    @Test func conciseAndChecklistIgnoreTheNote() {
        let task = makeTask(plainSubject: "Order the items", body: "Due Tuesday.")
        #expect(ClaudeLauncher.prompt(for: task, format: .concise, contextNote: "long note")
                == ClaudeLauncher.prompt(for: task, format: .concise))
        #expect(ClaudeLauncher.prompt(for: task, format: .markdownChecklist, contextNote: "long note")
                == ClaudeLauncher.prompt(for: task, format: .markdownChecklist))
    }

    @Test func multiTaskMapsNotesPerTask() {
        let a = makeTask(plainSubject: "First item")
        let b = makeTask(plainSubject: "Second item")
        let out = ClaudeLauncher.prompt(for: [a, b], format: .fullContext, contextNotes: [b.id: "Only for B."])
        let first = out.components(separatedBy: "\n\n---\n\n")
        #expect(first.count == 2)
        #expect(!first[0].contains("Context note:"))
        #expect(first[1].contains("Context note:\nOnly for B."))
    }

    @Test func completedReferenceIncludesOnlyOpenableLinksInOrder() {
        let task = makeTask(
            plainSubject: "Review the draft", body: "Do not paste this.",
            comments: [TaskComment(author: "alex", timestamp: "", text: "Or this.")],
            deepLinks: [
                .githubPR(repo: "example-org/app", number: 42,
                          rawURL: URL(string: "https://github.com/example-org/app/pull/42")!),
                .crossRef(tag: "IOTA"), .plainRef(text: "the demo"),
                .entity(path: "action-items/context/XI7391", label: "context"),
                .entity(path: "knowledge-base/work/people/priya", label: nil),
                .slackThread(URL(string: "https://acme-co.slack.com/archives/C0123456789/p1700000000000000")!)
            ],
            details: [TaskDetail(depth: 0, text: "Or the details.")], tag: "XI7391", done: true)
        let path = "action-items/archive/action-items-2026-12-11.md"
        #expect(ClaudeLauncher.referencePrompt(for: task, dayFile: path, hasContextNote: true) == """
        Help me make progress on this action item: [#XI7391] Review the draft (completed)

        Read these in this vault before you start:
        - The action item: action-items/archive/action-items-2026-12-11.md, the line tagged [#XI7391]
        - Its context note: action-items/context/XI7391.md
        - PR example-org/app#42: https://github.com/example-org/app/pull/42
        - \(TaskDeepLink.entity(path: "knowledge-base/work/people/priya", label: nil).displayLabel): knowledge-base/work/people/priya.md
        - Slack thread: https://acme-co.slack.com/archives/C0123456789/p1700000000000000
        """)
        #expect(!ClaudeLauncher.referencePrompt(for: task, dayFile: path, hasContextNote: true).contains("obsidian:"))
    }

    @Test func referenceWithoutNoteOrKnownDay() {
        let task = makeTask(plainSubject: "Book the room", tag: "IOTA")
        #expect(ClaudeLauncher.referencePrompt(for: task, dayFile: nil, hasContextNote: false) == """
        Help me make progress on this action item: [#IOTA] Book the room

        Read these in this vault before you start:
        - The action item: today's file in action-items/, the line tagged [#IOTA]
        """)
    }

    @Test func untaggedReferenceFallsBackToFullContext() {
        let task = makeTask(plainSubject: "Reply to Sam", body: "Send the draft.",
                            details: [TaskDetail(depth: 0, text: "Ask Priya first.")])
        #expect(ClaudeLauncher.referencePrompt(for: task, dayFile: nil, hasContextNote: false)
                == ClaudeLauncher.prompt(for: task, format: .fullContext))
    }

    @MainActor
    @Test func onlyVaultLaunchersUseReferencesAndCopyStaysPortable() async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        let folder = vault.root.appendingPathComponent(VaultLayout.contextNotesDir)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try "Ask Priya first.".write(to: folder.appendingPathComponent("IOTA.md"), atomically: true, encoding: .utf8)
        let task = makeTask(plainSubject: "Reply to Sam", body: "Send the draft.", tag: "IOTA")
        let path = "action-items/action-items-2026-12-12.md"
        let menu = LaunchClaudeMenu(task: task, scoutDirectory: vault.root, dayFile: path, launchError: .constant(nil))
        let full = """
        Help me make progress on this action item:

        Reply to Sam

        Send the draft.

        Context note:
        Ask Priya first.
        """
        for choice in ["chat", "cowork", "cli", "code", "session"] {
            let launcher = await AgentLauncher(choice, directory: vault.root, cli: .auto, session: nil)
            let prompt = try await menu.prompt(launcher.usesReferences)
            if choice == "chat" {
                #expect(prompt == full)
            } else {
                #expect(prompt == ClaudeLauncher.referencePrompt(for: task, dayFile: path, hasContextNote: true))
            }
        }
        let alias = vault.root.appendingPathComponent("alias")
        try FileManager.default.createSymbolicLink(at: alias, withDestinationURL: vault.root)
        let id = "0f8fad5b-d9cb-469f-a165-70867728950e"
        let local = await AgentLauncher("session", directory: vault.root, cli: .auto, session: id,
                                        folderFor: { _ in alias })
        #expect(local.route == .resume(id: id, folder: alias))
        #expect(try await menu.prompt(local.usesReferences)
                == ClaudeLauncher.referencePrompt(for: task, dayFile: path, hasContextNote: true))
        let other = await AgentLauncher("session", directory: vault.root, cli: .auto, session: id,
                                        folderFor: { _ in folder })
        #expect(other.route == .resume(id: id, folder: folder))
        #expect(try await menu.prompt(other.usesReferences) == full)
        let cloud = await AgentLauncher("session", directory: vault.root, cli: .auto,
                                        session: "https://claude.ai/code/session_0123")
        #expect(try await menu.prompt(cloud.usesReferences) == full)
        #expect(ClaudeLauncher.prompt(for: task, format: .fullContext, contextNote: "Ask Priya first.") == full)
        #expect(ClaudeLauncher.prompt(for: task, format: .concise, contextNote: "Ask Priya first.")
                == "Reply to Sam\nSend the draft.")
        #expect(ClaudeLauncher.prompt(for: task, format: .markdownChecklist, contextNote: "Ask Priya first.")
                == "- [ ] Reply to Sam\n  Send the draft.")
    }

    private func makeTask(
        plainSubject: String,
        body: String = "",
        comments: [TaskComment] = [],
        deepLinks: [TaskDeepLink] = [],
        details: [TaskDetail] = [],
        tag: String? = nil, done: Bool = false
    ) -> ActionTask {
        ActionTask(
            id: UUID(),
            lineNumber: 1,
            done: done,
            subject: plainSubject,
            plainSubject: plainSubject,
            body: body,
            comments: comments,
            deepLinks: deepLinks,
            details: details,
            snoozedUntil: nil,
            carriedInFrom: nil,
            shortPrefix: tag
        )
    }
}
