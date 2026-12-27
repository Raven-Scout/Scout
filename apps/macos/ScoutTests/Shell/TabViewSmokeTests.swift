import AppKit
import SwiftUI
import Testing
@testable import Scout

/// Renders each destination tab against a populated temp vault. These are the
/// views the app only ever built when a user clicked into the tab — a trap in
/// any of their body builders previously shipped undetected.
@MainActor
@Suite("View smoke — tabs", .serialized)
struct TabViewSmokeTests {

    // MARK: - Action Items

    @Test("the action items tab renders a populated day")
    func actionItemsRenders() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        await vault.state.actionItemsDocumentService.load(date: Self.fixtureDay)
        // Without this the test silently renders the missing-day chrome —
        // the same render as `actionItemsRendersMissingDay` — and the
        // populated list is never evaluated.
        guard case .loaded = vault.state.actionItemsDocumentService.state else {
            Issue.record("fixture day did not load: \(vault.state.actionItemsDocumentService.state)")
            return
        }

        // Without this the test passes on the *missing-day* chrome whenever the
        // fixture filename drifts from `ActionItemsDocumentService.url(for:)`,
        // which is exactly what it is meant to catch. `sections` must be
        // non-empty too: a loaded-but-empty document renders the same chrome.
        let state = vault.state.actionItemsDocumentService.state
        guard case .loaded(let document) = state else {
            Issue.record("expected .loaded after load(date:), got \(state)")
            return
        }
        #expect(!document.sections.isEmpty)

        ViewHost.render(
            ActionItemsView(
                scoutDirectory: vault.state.scoutDirectory,
                actionItemsDirectory: vault.state.actionItemsDirectory)
                .environmentObject(vault.state.actionItemsDocumentService)
                .environmentObject(vault.state.actionItemsWriterBox)
                .environmentObject(vault.state.actionItemsEnvState)
                .environmentObject(vault.state.displayProfileService)
                .environmentObject(vault.state.vaultUndo)
                .environmentObject(vault.state.knowledgeBaseService))
    }

    /// Reads the rendered page: an earlier day shows the banner and its rows' Done is off while their agent
    /// session stays on; today shows neither, and a row's "Mark done" is disabled only on the earlier day.
    @Test("an earlier day shows the banner and no writable Done; today shows neither")
    func earlierDayShowsBannerAndNoWriteControls() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let today = ActionItemsDay.today()
        let yesterday = Calendar.current.date(byAdding: .day, value: -1, to: today)!
        let body = "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Review the tracing job for Priya\n\n"
            + "## ✅ Recently Completed\n- [x] [#IOTA] Book the room\n"
        for day in [today, yesterday] {
            try body.write(to: vault.state.actionItemsDirectory
                .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: day)).md"),
                           atomically: true, encoding: .utf8)
        }

        for (day, isEarlier) in [(yesterday, true), (today, false)] {
            await vault.state.actionItemsDocumentService.load(date: day)
            let nodes = await AccessibilityTree.nodes(
                of: ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                                    actionItemsDirectory: vault.state.actionItemsDirectory,
                                    startingOn: day)
                    .environmentObject(vault.state.actionItemsDocumentService)
                    .environmentObject(vault.state.actionItemsWriterBox)
                    .environmentObject(vault.state.actionItemsEnvState)
                    .environmentObject(vault.state.displayProfileService)
                    .environmentObject(vault.state.vaultUndo)
                    .environmentObject(vault.state.knowledgeBaseService),
                size: CGSize(width: 1280, height: 860))
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(nodes.contains { $0.value.contains("Review the tracing job") }, "row missing:\n\(dump)")
            let banner = nodes.contains { $0.label.contains(EarlierDayBanner.body)
                || $0.value.contains(EarlierDayBanner.body) }
            let goToToday = nodes.contains { $0.label == "Go to today" }
            #expect(banner == isEarlier, "banner (earlier=\(isEarlier)):\n\(dump)")
            #expect(goToToday == isEarlier, "Go to today (earlier=\(isEarlier)):\n\(dump)")
            // VoiceOver hears which action item a row's button acts on.
            let markDone = nodes.first { $0.label == "Mark done: Review the tracing job for Priya" }
            #expect(markDone != nil, "Mark done missing:\n\(dump)")
            #expect(markDone?.isEnabled == !isEarlier, "Mark done (earlier=\(isEarlier)):\n\(dump)")
            // The agent writes nothing to the day file: it stays on on an earlier day. A done action item
            // has none.
            let agent = nodes.filter { $0.label == "Start an agent session" }
            #expect(agent.count == 1, "only the open action item has one:\n\(dump)")
            #expect(agent.first?.isEnabled == true, "the agent button stays on (earlier=\(isEarlier)):\n\(dump)")
            #expect(nodes.contains { $0.label == "Open action item: Review the tracing job for Priya" }, "the row's Open is missing:\n\(dump)")
            #expect(ActionItemsView.writesEnabled(.okResult, displayed: day, today: today) == !isEarlier)
        }
    }

    /// A heading the contract does not define, holding only bullets, is not dropped: it sits in one folded
    /// block at the end of the page. So does a standard section holding only notes (Run notes). On an
    /// earlier day the block names "this day's" file.
    @Test("a section outside the contract shows in the folded block")
    func extraSectionShowsInTheFoldedBlock() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let today = ActionItemsDay.today()
        let yesterday = Calendar.current.date(byAdding: .day, value: -1, to: today)!
        let body = "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Review the tracing job for Priya\n\n"
            + "## 📎 Vendor follow-ups\n- Ask Alex about the PROJ-1234 quote\n\n"
            + "## 🪵 Run notes & connector availability\n- Mail answered slowly this morning\n"
        for day in [today, yesterday] {
            try body.write(to: vault.state.actionItemsDirectory
                .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: day)).md"),
                           atomically: true, encoding: .utf8)
        }
        for (day, title) in [(today, "Also in today's file"), (yesterday, "Also in this day's file")] {
            await vault.state.actionItemsDocumentService.load(date: day)
            // The block is laid out after the rows: read the live page until it's there (CI's runner is slow).
            let tree = await LiveAccessibilityTree(
                ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                                actionItemsDirectory: vault.state.actionItemsDirectory,
                                startingOn: day)
                    .environmentObject(vault.state.actionItemsDocumentService)
                    .environmentObject(vault.state.actionItemsWriterBox)
                    .environmentObject(vault.state.actionItemsEnvState)
                    .environmentObject(vault.state.displayProfileService)
                    .environmentObject(vault.state.vaultUndo)
                    .environmentObject(vault.state.knowledgeBaseService),
                size: CGSize(width: 1280, height: 860))
            let nodes = await tree.nodes(until: { nodes in
                nodes.contains { $0.label.contains(title) || $0.value.contains(title) }
            }, timeout: .seconds(10))
            tree.close()
            let dump = nodes.map(\.description).joined(separator: "\n")
            func has(_ text: String) -> Bool {
                nodes.contains { $0.label.contains(text) || $0.value.contains(text) }
            }
            #expect(has(title), "block title missing:\n\(dump)")
            #expect(has("2 sections"), "count missing:\n\(dump)")
            #expect(has("sections without action items"), "caption missing:\n\(dump)")
            #expect(!has("Ask Alex about the PROJ-1234 quote"), "block should start folded:\n\(dump)")
            #expect(!has("Mail answered slowly"), "block should start folded:\n\(dump)")
        }
    }

    @Test("the action items tab renders its missing-day state")
    func actionItemsRendersMissingDay() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        // A day with no file on disk — the empty/missing chrome.
        await vault.state.actionItemsDocumentService.load(
            date: Date(timeIntervalSince1970: 1_600_000_000))

        ViewHost.render(
            ActionItemsView(
                scoutDirectory: vault.state.scoutDirectory,
                actionItemsDirectory: vault.state.actionItemsDirectory)
                .environmentObject(vault.state.actionItemsDocumentService)
                .environmentObject(vault.state.actionItemsWriterBox)
                .environmentObject(vault.state.actionItemsEnvState)
                .environmentObject(vault.state.displayProfileService)
                .environmentObject(vault.state.vaultUndo)
                .environmentObject(vault.state.knowledgeBaseService))
    }

    // MARK: - Changes

    @Test("the changes tab renders a loaded snapshot")
    func changesRenders() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let service = try await LoadedChangesService.make()
        // Without this the test renders the loading chrome and the digest card is never evaluated.
        guard case .loaded = service.state else {
            Issue.record("changes fixtures did not load: \(service.state)")
            return
        }

        ViewHost.render(
            ChangesView()
                .environmentObject(service)
                .environmentObject(LoadedChangesService.decisions())
                .environmentObject(vault.state.vaultUndo))
    }

    // MARK: - Meetings

    @Test("the meetings page renders on an empty vault with the heading Meetings")
    func meetingsRenders() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let nodes = await AccessibilityTree.nodes(
            of: MeetingsView(scoutDirectory: vault.state.scoutDirectory, homeRequest: 0)
                .environmentObject(vault.state.knowledgeBaseService)
                .environmentObject(vault.state.knowledgeBaseWriterBox)
                .environmentObject(vault.state.vaultUndo),
            size: CGSize(width: 1280, height: 860))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.contains { $0.label == "Meetings" || $0.value == "Meetings" }, "heading missing:\n\(dump)")
    }

    // MARK: - Lab

    /// Before its first read: the loading state, as the tab opens at launch.
    @Test("the lab tab renders")
    func labRenders() throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        ViewHost.render(
            LabListView()
                .environmentObject(vault.state.labService)
                .environmentObject(vault.state)
                .environmentObject(vault.state.vaultUndo))
    }

    // MARK: - Knowledge Base

    @Test("the knowledge base tab renders a loaded tree")
    func knowledgeBaseRenders() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        vault.state.knowledgeBaseService.load()
        await vault.state.knowledgeBaseService.reparseAndWait()

        ViewHost.render(
            KnowledgeBaseView()
                .environmentObject(vault.state.knowledgeBaseService)
                .environmentObject(vault.state.knowledgeBaseWriterBox)
                .environmentObject(vault.state.vaultUndo))
    }

    // MARK: - Schedules

    @Test("the schedules tab renders")
    func schedulesRenders() throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        ViewHost.render(
            SchedulesView()
                .environmentObject(vault.state.scheduleEditService)
                .environmentObject(vault.state.modelSettingsService)
                .environmentObject(vault.state.vaultUndo)
                .environmentObject(vault.state))
    }

    // MARK: - Control Center

    @Test("the control center renders")
    func controlCenterRenders() throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        ViewHost.render(ControlCenterView().environmentObject(vault.state))
    }

    // MARK: - helpers

    /// The day the fixture action-items file is written for.
    private static var fixtureDay: Date {
        var comps = DateComponents()
        comps.year = 2026; comps.month = 6; comps.day = 15
        comps.hour = 12
        return Calendar(identifier: .gregorian).date(from: comps)!
    }
}
