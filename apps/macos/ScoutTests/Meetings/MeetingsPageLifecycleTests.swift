import AppKit
import Combine
import SwiftUI
import Testing
@testable import Scout

/// What a hosted test moves under a page: whether it shows, and its `homeRequest`.
@MainActor
private final class HostSwitch: ObservableObject {
    @Published var shown = true
    @Published var homeRequest = 0
}

/// Counts the Meetings page's catalog reads.
@MainActor
private final class LoadCounter {
    var count = 0
}

/// `content` while the switch shows it, nothing after: removing it is the page going, as on a sidebar switch.
private struct Switched<Content: View>: View {
    @ObservedObject var host: HostSwitch
    @ViewBuilder let content: (Int) -> Content

    var body: some View {
        if host.shown { content(host.homeRequest) } else { Color.clear }
    }
}

/// The Meetings page and the Daily Briefing over their lifetime in a host: what a page holds is saved when the
/// view goes, the list under a page is not read again until it shows, and the space switch follows the vault.
/// Temporary vaults only; today fixed at 2026-12-08 (UTC).
@MainActor
@Suite("Meetings page lifecycle", .serialized)
struct MeetingsPageLifecycleTests {
    private static let calendar: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "UTC")!
        return c
    }()

    /// Noon on 2026-12-08, UTC.
    private static let now = Date(timeIntervalSince1970: 1_796_731_200)
    private static let standup = "knowledge-base/work/meetings/platform-standup/2026-12-08.md"
    private static let priya = "knowledge-base/personal/meetings/priya-1-1/2026-12-08.md"
    private static let ref = MeetingRef(target: standup, name: "Platform standup", time: "09:30", status: nil)

    private static let registry = """
        # Meetings

        ## Active Recurring Meetings

        | Meeting | Space | Calendar match |
        |---------|-------|----------------|
        | [[platform-standup\\|Platform standup]] | work | platform standup |
        | [[board-call]] | svj | board call |
        """

    private func write(_ text: String, to path: String, in vault: SmokeVault) throws {
        let url = vault.root.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: url)
    }

    /// The registry, today's platform-standup meeting (the template file) and, with `priya`, today's Priya 1:1.
    private func vault(priya: Bool = false) async throws -> SmokeVault {
        let vault = try SmokeVault()
        try write(Self.registry, to: "knowledge-base/meetings.md", in: vault)
        try write(MeetingFileTests.template, to: Self.standup, in: vault)
        if priya { try write(MeetingFileTests.template, to: Self.priya, in: vault) }
        await vault.state.knowledgeBaseService.reparseAndWait()
        return vault
    }

    private func dump(_ nodes: [AccessibilityTree.Node]) -> String { nodes.map(\.description).joined(separator: "\n") }

    /// The editor the meeting page's holder made for `path`, once it has read its file.
    private func pageEditor(_ vault: SmokeVault, _ path: String) async throws -> MeetingFileEditor {
        let url = vault.root.appendingPathComponent(path)
        for _ in 0..<100 {
            if let editor = MeetingEditors.madeEditor(for: url), editor.status != .loading { return editor }
            try await Task.sleep(for: .milliseconds(50))
        }
        return try #require(MeetingEditors.madeEditor(for: url), "the page made no editor")
    }

    /// The window's write problem, once there is one (3 s at most).
    private func reportedProblem(_ vault: SmokeVault) async throws -> WriteProblem? {
        for _ in 0..<60 where vault.state.vaultUndo.problem == nil {
            try await Task.sleep(for: .milliseconds(50))
        }
        return vault.state.vaultUndo.problem
    }

    private func meetings(_ vault: SmokeVault, route: BriefingRoute?, homeRequest: Int, space: String? = nil,
                          counter: LoadCounter? = nil) -> some View {
        MeetingsView(scoutDirectory: vault.state.scoutDirectory, startingRoute: route, homeRequest: homeRequest,
                     now: { Self.now }, space: space) { directory, today in
            counter?.count += 1
            return await MeetingsCatalog.load(scoutDirectory: directory, today: today)
        }
        .environment(\.locale, Locale(identifier: "en_US"))
        .environment(\.calendar, Self.calendar)
        // No idle save: only the page going saves.
        .environment(\.meetingPageSeams, MeetingPageSeams(saveIdle: .seconds(3600)))
        .environmentObject(vault.state.vaultUndo)
        .environmentObject(vault.state.knowledgeBaseService)
        .environmentObject(vault.state.knowledgeBaseWriterBox)
    }

    private func briefing(_ vault: SmokeVault) -> some View {
        ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                        actionItemsDirectory: vault.state.actionItemsDirectory,
                        startingOn: Self.now, startingRoute: .meeting(Self.ref), now: { Self.now })
            .environment(\.locale, Locale(identifier: "en_US"))
            .environment(\.calendar, Self.calendar)
            .environment(\.meetingPageSeams, MeetingPageSeams(saveIdle: .seconds(3600)))
            .environmentObject(vault.state.actionItemsDocumentService)
            .environmentObject(vault.state.actionItemsWriterBox)
            .environmentObject(vault.state.actionItemsEnvState)
            .environmentObject(vault.state.displayProfileService)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
            .environmentObject(vault.state.knowledgeBaseWriterBox)
    }

    /// Types into the page's editor (not through keys), has a run rewrite the file under the text, removes the
    /// view, and returns what the window was told.
    ///
    /// The page's own `onDisappear` saves too (`MeetingPage.closeAndSave`), so a save that lands says nothing
    /// about the view's `stackGone`; only the holder tells the window of a save that fails, and only once its
    /// editors are let go of. That is what this reads.
    private func typeThenRemove<V: View>(_ vault: SmokeVault, _ view: (HostSwitch) -> V) async throws
        -> WriteProblem? {
        let host = HostSwitch()
        let tree = await LiveAccessibilityTree(view(host), size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        let page = await tree.nodes(until: { $0.shows("Suggested Talking Points") }, timeout: .seconds(10))
        try #require(page.shows("Suggested Talking Points"), "the meeting page did not open:\n\(dump(page))")
        let editor = try await pageEditor(vault, Self.standup)
        #expect(editor.beginNotesEdit())
        #expect(editor.type("Sam needs two more days."))
        #expect(editor.isDirty)
        let url = vault.root.appendingPathComponent(Self.standup)
        try Data((MeetingFileTests.template + "\nA run's line.\n").utf8).write(to: url)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: 60)],
                                              ofItemAtPath: url.path)
        #expect(vault.state.vaultUndo.problem == nil)
        host.shown = false
        await tree.nodes(until: { !$0.shows("Suggested Talking Points") }, timeout: .seconds(5))
        return try await reportedProblem(vault)
    }

    @Test func theMeetingsPageGoingTellsOfAFailedSave() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let problem = try await typeThenRemove(vault) { host in
            Switched(host: host) { request in meetings(vault, route: .meeting(Self.ref), homeRequest: request) }
        }
        #expect(problem?.title.hasSuffix("were not saved") == true, "the failed save was not told: \(String(describing: problem))")
    }

    @Test func theDailyBriefingGoingTellsOfAFailedSave() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        try "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n".write(
            to: vault.state.actionItemsDirectory.appendingPathComponent("action-items-2026-12-08.md"),
            atomically: true, encoding: .utf8)
        await vault.state.actionItemsDocumentService.load(date: Self.now)
        let problem = try await typeThenRemove(vault) { host in
            Switched(host: host) { _ in briefing(vault) }
        }
        #expect(problem?.title.hasSuffix("were not saved") == true, "the failed save was not told: \(String(describing: problem))")
    }

    /// A scan of the index while a page is open does not read the list under it; Back reads it once, and a
    /// meeting created meanwhile shows.
    @Test func theListUnderAPageIsReadOnceItShowsAgain() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let counter = LoadCounter()
        let host = HostSwitch()
        let tree = await LiveAccessibilityTree(
            Switched(host: host) { request in
                meetings(vault, route: .meeting(Self.ref), homeRequest: request, counter: counter)
            }, size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        let page = await tree.nodes(until: { $0.shows("Suggested Talking Points") }, timeout: .seconds(10))
        try #require(page.shows("Suggested Talking Points"), "\(dump(page))")
        for _ in 0..<40 where counter.count == 0 { try await Task.sleep(for: .milliseconds(50)) }
        let opened = counter.count
        #expect(opened == 1, "reads as the page opened: \(opened)")
        let generation = vault.state.knowledgeBaseService.indexGeneration
        try write(MeetingFileTests.template, to: Self.priya, in: vault)
        await vault.state.knowledgeBaseService.reparseAndWait()
        #expect(vault.state.knowledgeBaseService.indexGeneration != generation, "the scan did not move the index")
        try await Task.sleep(for: .milliseconds(500))
        #expect(counter.count == opened, "the list under the page was read on a scan")
        host.homeRequest += 1
        let rowID = MeetingsView.rowIdentifier(.today, path: Self.priya)
        let list = await tree.nodes(until: { $0.element(rowID) != nil }, timeout: .seconds(10))
        #expect(list.element(rowID) != nil, "the meeting created under the page is missing:\n\(dump(list))")
        try await Task.sleep(for: .milliseconds(500))
        #expect(counter.count == opened + 1, "reads after Back: \(counter.count - opened)")
    }

    /// The picked space leaves the vault: a reload puts the switch back on All.
    @Test func aSpaceGoneFromTheVaultPutsTheSwitchOnAll() async throws {
        let vault = try await vault(priya: true); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(meetings(vault, route: nil, homeRequest: 0, space: "personal"),
                                               size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        func segment(_ title: String, in nodes: [AccessibilityTree.Node]) -> AccessibilityTree.Node? {
            nodes.first { $0.role == "AXButton" && $0.label == title }
        }
        let before = await tree.nodes(until: { segment("Personal", in: $0)?.isSelected == true }, timeout: .seconds(10))
        try #require(segment("Personal", in: before)?.isSelected == true, "\(dump(before))")
        try FileManager.default.removeItem(at: vault.root.appendingPathComponent("knowledge-base/personal"))
        await vault.state.knowledgeBaseService.reparseAndWait()
        let after = await tree.nodes(until: { segment("Personal", in: $0) == nil }, timeout: .seconds(10))
        let dump = dump(after)
        #expect(segment("Personal", in: after) == nil, "\(dump)")
        #expect(segment("All", in: after)?.isSelected == true, "the switch is not on All:\n\(dump)")
    }
}
