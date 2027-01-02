import AppKit
import Foundation
import SwiftUI
import Testing
@testable import Scout

/// Every page follows a change to its own data while it is on screen.
///
/// `AppState` re-publishes no child service's changes: each view observes the
/// services it shows (`Observing`, its own `@EnvironmentObject`s) or a derived
/// `AppState` value (badges, dots, the window gate). The failure mode of that
/// narrowing is a page that renders right once and then stops updating, which
/// a fresh render can't catch. So each test keeps the real window hosted
/// (`MainWindowView` wires every page the way the app does), changes the data
/// the page reads through its real service, and reads the page again.
///
/// CI runs this suite in its own step (`app-ci.yml`), not beside the rest:
/// hosting full main windows is heavy main-thread work, and the window-focus
/// suites that settle for a few hundred ms missed beside it on the hosted
/// runner.
@MainActor
@Suite("Pages follow their own data live", .serialized)
struct PageLiveUpdateTests {

    // MARK: - Shell (AppState's derived values)

    @Test("the sidebar's Lab badge follows the lab list")
    func labBadge() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(vault.window(.controlCenter)); defer { tree.close() }
        let row = SidebarItem.lab.accessibilityIdentifier
        let before = await tree.nodes { $0.element(row) != nil }
        #expect(before.element(row) != nil)

        vault.script.lab = true
        await vault.state.labService.refresh()
        let count = LabListModel.badge(vault.state.labService.list, seen: vault.state.labSeen)
        try #require(count > 0, "the lab fixture must hold something that needs you")
        let badge = SidebarItem.lab.badgeDescription(count)
        #expect(before.element(row)?.value.contains(badge) == false)

        let after = await tree.nodes { $0.element(row)?.value.contains(badge) == true }
        #expect(after.element(row)?.value.contains(badge) == true, "\(after.element(row).map(\.description) ?? "no row")")
    }

    @Test("the sidebar's Changes badge follows the changes map")
    func changesBadge() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(vault.window(.controlCenter)); defer { tree.close() }
        let row = SidebarItem.changes.accessibilityIdentifier
        let before = await tree.nodes { $0.element(row) != nil }
        #expect(before.element(row) != nil)

        vault.script.changes = true
        await vault.state.changesService.refresh()
        let count = ChangesView.needsYouCount(vault.state.changesService.state)
        try #require(count > 0, "the changes fixture must hold something that needs you")
        let badge = SidebarItem.changes.badgeDescription(count)
        #expect(before.element(row)?.value.contains(badge) == false)

        let after = await tree.nodes { $0.element(row)?.value.contains(badge) == true }
        #expect(after.element(row)?.value.contains(badge) == true, "\(after.element(row).map(\.description) ?? "no row")")
    }

    @Test("the sidebar's Health dot follows the run ledger")
    func healthDot() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(vault.window(.controlCenter)); defer { tree.close() }
        let row = SidebarItem.health.accessibilityIdentifier
        let before = await tree.nodes { $0.element(row) != nil }
        #expect(before.element(row)?.value.contains("needs attention") == false)

        vault.script.ledger = try LiveVault.fixture("run-ledger")
        await vault.state.runLedgerService.refresh()
        #expect(vault.state.runLedgerService.needsAttention, "the fixture's run health is red")

        let after = await tree.nodes { $0.element(row)?.value.contains("needs attention") == true }
        #expect(after.element(row)?.value.contains("needs attention") == true, "\(after.element(row).map(\.description) ?? "no row")")
    }

    @Test("an engine check that finds no engine gates the pages and marks Settings")
    func engineHealthGate() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(vault.window(.controlCenter)); defer { tree.close() }
        let settings = SidebarView.settingsRowIdentifier
        let page = SidebarItem.schedules.accessibilityIdentifier
        let gated = "unavailable until Scout is set up"
        let before = await tree.nodes { $0.element(page) != nil }
        #expect(before.element(page)?.value.contains(gated) == false)

        // `.testing(...)`'s engine layout is an empty temp home: `.notInstalled`.
        await vault.state.engineHealth.refresh()
        #expect(vault.state.engineHealth.state == .notInstalled)

        let after = await tree.nodes {
            $0.element(page)?.value.contains(gated) == true
                && $0.element(settings)?.value.contains("needs attention") == true
        }
        #expect(after.element(page)?.value.contains(gated) == true, "\(after.element(page).map(\.description) ?? "no row")")
        #expect(after.element(settings)?.value.contains("needs attention") == true,
                "\(after.element(settings).map(\.description) ?? "no row")")
    }

    // MARK: - Pages

    @Test("Control Center's status line gives no verdict until the ledger is read, then says the problem")
    func controlCenterStatusLineProblem() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(vault.window(.controlCenter)); defer { tree.close() }
        let loading = ControlCenterStatus.loadingSentence
        let before = await tree.nodes { $0.shows(loading) }
        #expect(before.shows(loading))

        vault.script.ledger = try LiveVault.fixture("run-ledger")
        await vault.state.runLedgerService.refresh()
        let status = ControlCenterStatusLine.status(vault.state)
        try #require(status.level == .problem, "the fixture's run health is red: \(status.sentence)")
        #expect(status.needsAction)

        let after = await tree.nodes { $0.shows(status.sentence) }
        #expect(after.shows(status.sentence), "no \"\(status.sentence)\" on screen")
        #expect(!after.shows(loading))
    }

    @Test("Health's usage line follows the usage summary")
    func healthUsageLine() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(vault.window(.health)); defer { tree.close() }

        vault.script.usage = try LiveVault.fixture("usage-summary")
        await vault.state.scoutUsageService.refresh()
        let summary = try #require(vault.state.scoutUsageService.summary)
        // Today and this week together: the status bar shows only today's short figure.
        let line = HealthMachinerySections.usageLine(summary, error: nil)

        let after = await tree.nodes { $0.shows(line) }
        #expect(after.shows(line), "no \"\(line)\" on screen")
    }

    @Test("Control Center's status line follows the run list and run health")
    func controlCenterStatusLineAllWell() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(vault.window(.controlCenter)); defer { tree.close() }
        let loading = ControlCenterStatus.loadingSentence
        let before = await tree.nodes { $0.shows(loading) }
        #expect(before.shows(loading))

        try vault.writeTodayRunLog()
        _ = try await vault.state.sessionLogService.loadInitial()
        vault.script.ledger = LiveVault.healthyLedger
        await vault.state.runLedgerService.refresh()
        let status = ControlCenterStatusLine.status(vault.state)
        try #require(status.level == .ok, "a finished run and green run health: \(status.sentence)")

        let after = await tree.nodes { $0.shows(status.sentence) }
        #expect(after.shows(status.sentence), "no \"\(status.sentence)\" on screen")
        #expect(!after.shows(loading))
    }

    @Test("Health's history, once the ledger loads, says no run is on record without calling it a failure")
    func healthHistoryNoRunDay() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(vault.window(.health)); defer { tree.close() }
        // No run in the whole window: the days before today can't be told from days before Scout
        // ran at all, so they read as nothing on record, not as days nothing got through on.
        let failure = RunHistory.sentence(RunHistory.Counts(), isToday: false, dayCount: 1)

        vault.script.ledger = LiveVault.healthyLedger
        await vault.state.runLedgerService.refresh()

        let after = await tree.nodes { $0.shows("No runs on record.") }
        #expect(after.shows("No runs on record."), "no \"No runs on record.\" on screen")
        #expect(!after.shows(failure))
        #expect(after.shows(HealthView.everyRunButton))
    }

    @Test("Today shows no run list, usage or connector card, only a link to Health")
    func todayHasNoMachinery() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        // Usage that the old usage card would have drawn.
        vault.script.usage = try LiveVault.fixture("usage-summary")
        await vault.state.scoutUsageService.refresh()
        let tree = await LiveAccessibilityTree(vault.window(.controlCenter)); defer { tree.close() }

        let link = ControlCenterView.healthLinkTitle
        let page = await tree.nodes { $0.shows(link) }
        #expect(page.shows(link), "no \"\(link)\" on screen")
        // The runs list (its empty state and its search), the usage card and the connector grid.
        #expect(!page.shows(SessionsListView.emptyText))
        #expect(!page.shows(SessionsListView.searchPrompt))
        #expect(!page.shows("tokens in + out"))
        #expect(!page.shows("CONNECTOR HEALTH"))
    }

    @Test("Today shows the day's spend against the budget, and offers to raise it for a run skipped over it")
    func todayBudget() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(vault.window(.controlCenter)); defer { tree.close() }
        let raise = TodayBudget.raiseTitle(10)
        let before = await tree.nodes { $0.shows(ControlCenterView.healthLinkTitle) }
        #expect(!before.shows("daily budget"))

        // The usage fixture: $3.35 today on a $6 budget, and a full 5-hour window.
        vault.script.usage = try LiveVault.usageForToday()
        await vault.state.scoutUsageService.refresh()
        let line = try #require(TodayBudget.spendLine(vault.state))
        #expect(line == "Spent today: about $3.35 of your $6 daily budget")
        let spent = await tree.nodes { $0.shows(line) }
        #expect(spent.shows(line), "no \"\(line)\" on screen")
        #expect(!spent.shows(raise), "nothing was skipped yet")

        vault.script.ledger = try LiveVault.ledgerWithOverBudgetSkip()
        await vault.state.runLedgerService.refresh()
        let after = await tree.nodes { $0.shows(raise) }
        #expect(after.shows(raise), "no \"\(raise)\" on screen")
        #expect(after.shows(TodayBudget.settingsTitle))
    }

    @Test("Today's Needs you section isn't drawn until something waits, then names the page that takes it")
    func todayNeedsYou() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(vault.window(.controlCenter)); defer { tree.close() }
        let button = TodayNeedsYou.Destination.lab.button
        let before = await tree.nodes { $0.shows(ControlCenterView.healthLinkTitle) }
        #expect(TodayNeedsYouSection.rows(vault.state).first { $0.destination == .lab } == nil)
        #expect(!before.shows(button))

        vault.script.lab = true
        await vault.state.labService.refresh()
        let row = try #require(TodayNeedsYouSection.rows(vault.state).first { $0.destination == .lab },
                               "the lab fixture must hold something that needs you")
        #expect(row.count > 0)

        let after = await tree.nodes { $0.shows(row.sentence) }
        #expect(after.shows(row.sentence), "no \"\(row.sentence)\" on screen")
        #expect(after.shows(button))
    }

    @Test("Today shows the focus lines of today's action items")
    func todayFocus() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let line = "Sign the vendor contract."
        let text = "# Action items\n\n## 💡 Today's Focus\n\n1. \(line)\n\n## 🟡 To do\n\n- [ ] Book the flight\n"
        try text.write(to: vault.state.actionItemsDocumentService.url(for: Date()), atomically: true, encoding: .utf8)
        let tree = await LiveAccessibilityTree(vault.window(.controlCenter)); defer { tree.close() }

        let nodes = await tree.nodes { $0.shows(line) }
        #expect(nodes.shows(line), "no \"\(line)\" on screen")
        #expect(!nodes.shows(TodayBriefing.loadingText))
    }

    @Test("Health shows the run ledger once it loads")
    func healthPageLedger() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(vault.window(.health)); defer { tree.close() }
        // The page's own first read fails (the runner has no ledger yet).
        let before = await tree.nodes { $0.shows("Try again") }
        #expect(before.shows("Try again"))

        vault.script.ledger = try LiveVault.fixture("run-ledger")
        await vault.state.runLedgerService.refresh()
        // The run totals come from the ledger alone, so they don't move when the engine's own check answers.
        let summary = HealthPanelModel(ledger: vault.state.runLedgerService.ledger,
                                       doctor: vault.state.engineHealth.doctor).summary

        let after = await tree.nodes { $0.shows(summary) }
        #expect(after.shows(summary), "no \"\(summary)\" on screen")
    }

    @Test("Schedules shows a slot added to the schedule")
    func schedulesEdit() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let service = vault.state.scheduleEditService
        vault.script.slots = LiveVault.slotList(["morning-briefing"])
        let tree = await LiveAccessibilityTree(vault.window(.schedules)); defer { tree.close() }
        try await service.loadAll()
        // The name the list draws.
        let morning = try #require(service.slots.first { $0.key == "morning-briefing" }).displayName
        let first = await tree.nodes { $0.shows(morning) }
        #expect(first.shows(morning),
                "no \"\(morning)\" on screen:\n\(first.map(\.description).joined(separator: "\n").prefix(4000))")

        vault.script.slots = LiveVault.slotList(["morning-briefing", "evening-dreaming"])
        try await service.loadAll()
        let evening = try #require(service.slots.first { $0.key == "evening-dreaming" }).displayName
        #expect(!first.shows(evening))

        let after = await tree.nodes { $0.shows(evening) }
        #expect(after.shows(evening), "no \"\(evening)\" on screen")
    }

    @Test("Schedules shows a slot's run-health warning, wide and narrow", arguments: [2600.0, 1280.0])
    func schedulesSlotWarning(_ width: Double) async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let ledger = try LiveVault.ledgerWithSlotFinding("slot.never_fired:weekly-research")
        let health = try RunLedger.parse(Data(ledger.utf8)).get().health
        let (key, warnings) = try #require(RunOutcomeDisplay.slotWarnings(health).first,
                                           "the fixture must carry a slot finding")
        let warning = try #require(warnings.first).text
        vault.script.slots = LiveVault.slotList([key])
        let tree = await LiveAccessibilityTree(vault.window(.schedules),
                                               size: CGSize(width: width, height: 900))
        defer { tree.close() }
        try await vault.state.scheduleEditService.loadAll()
        let name = try #require(vault.state.scheduleEditService.slots.first).displayName
        let before = await tree.nodes { $0.shows(name) }
        #expect(before.shows(name))
        #expect(before.element("schedules-row-\(key)") != nil, "no row for \(key) at \(width) pt")
        #expect(!before.shows(warning))

        vault.script.ledger = ledger
        await vault.state.runLedgerService.refresh()

        let after = await tree.nodes { $0.shows(warning) }
        #expect(after.shows(warning), "no \"\(warning)\" on screen")
    }

    @Test("Action Items shows a task added to today's file")
    func actionItemsParse() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let service = vault.state.actionItemsDocumentService
        try vault.writeActionItems(tasks: ["Reply to Priya about the RFC"])
        let tree = await LiveAccessibilityTree(vault.window(.actionItems)); defer { tree.close() }
        await service.load(date: Date())
        // The page opens short: To Do is one folded line carrying its count,
        // so the count is what shows the file was read again.
        let first = await tree.nodes { $0.shows("TO DO, 1") }
        #expect(first.shows("TO DO, 1"))
        #expect(!first.shows("TO DO, 2"))

        try vault.writeActionItems(tasks: ["Reply to Priya about the RFC", "Water the office plants"])
        await service.load(date: Date())

        let after = await tree.nodes { $0.shows("TO DO, 2") }
        #expect(after.shows("TO DO, 2"))
    }

    @Test("Knowledge Base shows a note added to the vault")
    func knowledgeBaseChange() async throws {
        let vault = try LiveVault(); defer { vault.tearDown() }
        let kb = vault.state.knowledgeBaseService
        try vault.writeNote("alpha-runbook")
        let tree = await LiveAccessibilityTree(vault.window(.knowledgeBase)); defer { tree.close() }
        kb.load()
        await kb.reparseAndWait()
        let first = await tree.nodes { $0.shows("alpha-runbook") }
        #expect(first.shows("alpha-runbook"))
        #expect(!first.shows("zebra-runbook"))

        try vault.writeNote("zebra-runbook")
        await kb.reparseAndWait()
        #expect(kb.tree.contains { $0.displayName == "zebra-runbook" })

        let after = await tree.nodes { $0.shows("zebra-runbook") }
        #expect(after.shows("zebra-runbook"))
    }
}

/// Answers the engine's commands from values a test swaps mid-test, so a page
/// can be shown one state and then the next through its real service.
/// A `nil` answer fails to launch, the way a missing engine does.
private final class LiveScript: @unchecked Sendable {
    private let lock = NSLock()
    private var _ledger: String?
    private var _usage: String?
    private var _slots = "[]"
    private var _changes = false
    private var _lab = false

    var ledger: String? { get { lock.withLock { _ledger } } set { lock.withLock { _ledger = newValue } } }
    var usage: String? { get { lock.withLock { _usage } } set { lock.withLock { _usage = newValue } } }
    var slots: String { get { lock.withLock { _slots } } set { lock.withLock { _slots = newValue } } }
    /// Whether `scoutctl changes snapshot` answers with the contract
    /// fixtures, or fails like an engine without them.
    var changes: Bool { get { lock.withLock { _changes } } set { lock.withLock { _changes = newValue } } }
    /// Whether `scoutctl lab list` answers with the contract fixture.
    var lab: Bool { get { lock.withLock { _lab } } set { lock.withLock { _lab = newValue } } }

    static func answer(_ stdout: String?) throws -> ProcessResult {
        guard let stdout else {
            throw NSError(domain: NSPOSIXErrorDomain, code: 2, userInfo: [NSLocalizedDescriptionKey: "no engine yet"])
        }
        return ProcessResult(exitCode: 0, stdout: Data(stdout.utf8), stderr: Data())
    }
}

/// A small vault plus an `AppState` whose engine answers from a `LiveScript`.
/// Names and content are invented (see the app's CLAUDE.md on fixtures).
@MainActor
private struct LiveVault {
    let root: URL
    let state: AppState
    let updates: UpdateService
    let script: LiveScript

    init() throws {
        root = FileManager.default.temporaryDirectory
            .appendingPathComponent("live-vault-\(UUID().uuidString)")
            .resolvingSymlinksInPath()
        for sub in ["action-items", "knowledge-base", ".scout-logs", ".scout-state", ".scout-cache"] {
            try FileManager.default.createDirectory(at: root.appendingPathComponent(sub),
                                                    withIntermediateDirectories: true)
        }
        let runner = RuleBasedRunner()
        let script = LiveScript()
        self.script = script
        func command(_ prefix: [String]) -> (URL, [String]) -> Bool {
            { url, args in url.lastPathComponent == "false" && Array(args.prefix(prefix.count)) == prefix }
        }
        runner.on(command(["runs"])) { _, _, _ in try LiveScript.answer(script.ledger) }
        runner.on(command(["budget", "usage"])) { _, _, _ in try LiveScript.answer(script.usage) }
        runner.on(command(["schedule", "list"])) { _, _, _ in try LiveScript.answer(script.slots) }
        // The Changes and Lab tabs run the found engine's own scoutctl (`/s`
        // below, maybe after an interpreter prefix), not the `false` stand-in,
        // so these match the command words anywhere in the arguments.
        func words(_ seq: [String]) -> (URL, [String]) -> Bool {
            { _, args in
                guard args.count >= seq.count else { return false }
                return (0...(args.count - seq.count)).contains { Array(args[$0..<$0 + seq.count]) == seq }
            }
        }
        // The Changes tab's one read, `changes snapshot`: the three contract
        // documents under one object, as the engine writes it.
        let snapshot = LoadedChangesService.snapshotJSON(changes: try Self.fixture("changes"),
                                                         engagement: try Self.fixture("engagement"),
                                                         digest: try Self.fixture("changes-digest"))
        runner.on(words(["changes", "snapshot"])) { _, _, _ in try LiveScript.answer(script.changes ? snapshot : nil) }
        let labList = try Self.fixture("lab-list")
        runner.on(words(["lab", "list"])) { _, _, _ in try LiveScript.answer(script.lab ? labList : nil) }
        var configuration = AppState.Configuration.testing(scoutDirectory: root, runner: runner)
        // An engine that backs the pages until a test's own check says otherwise.
        let install = EngineInstall(root: URL(fileURLWithPath: "/e"), scoutctl: URL(fileURLWithPath: "/s"),
                                    python: nil, version: "0.10.0", vault: nil)
        configuration.initialEngineState = .external(install, .devCheckout)
        state = AppState(configuration: configuration)
        updates = SmokeVault.inertUpdates()
    }

    func window(_ page: SidebarItem) -> some View {
        MainWindowView(initialSelection: page)
            .environmentObject(state)
            .environmentObject(updates)
    }

    func tearDown() { try? FileManager.default.removeItem(at: root) }

    static func fixture(_ name: String) throws -> String {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: name, withExtension: "json"))
        return try String(contentsOf: url, encoding: .utf8)
    }

    static func slotList(_ keys: [String]) -> String {
        let rows = keys.map { key in
            #"{"key":"\#(key)","type":"briefing","runner":"run-scout.sh","fires_at_local":"07:00","weekdays":["Mon","Tue","Wed","Thu","Fri"],"missed_window_hours":4,"on_miss":"fire","cooldown_minutes":60,"budget_usd":null,"tz":null,"runtime":"local"}"#
        }
        return "[" + rows.joined(separator: ",") + "]"
    }

    func writeActionItems(tasks: [String]) throws {
        let body = "# Action items\n\n## 🟡 To do\n" + tasks.map { "- [ ] \($0)\n" }.joined()
        try body.write(to: state.actionItemsDocumentService.url(for: Date()), atomically: true, encoding: .utf8)
    }

    /// A finished run of up to a minute whose log the session-log parser reads
    /// (the same shape as `SmokeVault`'s), held inside the host's today at any
    /// hour: it ends five minutes into the day, or now while the day is younger
    /// than that, and never starts before midnight. "A minute before now" fell
    /// on yesterday in the first minute of every day, and the Today tile
    /// rightly counted no run (CI at 00:00:10Z).
    func writeTodayRunLog() throws {
        let now = Date()
        let midnight = Calendar.current.startOfDay(for: now)
        let finished = min(midnight.addingTimeInterval(5 * 60), now)
        let started = max(midnight, finished.addingTimeInterval(-60))
        let stamp = DateFormatter()
        stamp.locale = Locale(identifier: "en_US_POSIX")
        stamp.dateFormat = "EEE MMM d HH:mm:ss zzz yyyy"
        let name = DateFormatter()
        name.locale = Locale(identifier: "en_US_POSIX")
        name.dateFormat = "yyyy-MM-dd_HH-mm"
        let log = """
        === SCOUT run starting at \(stamp.string(from: started)) ===
        Reading action items…
        === SCOUT run finished at \(stamp.string(from: finished)) (exit 0) ===

        """
        try log.write(to: root.appendingPathComponent(".scout-logs/scout-\(name.string(from: started)).log"),
                      atomically: true, encoding: .utf8)
    }

    /// A ledger with no rows and green run health: nothing wrong, nothing paused.
    static let healthyLedger = """
    {"schema_version": 1, "truncated": false, "runs": [],
     "health": {"severity": "green", "evaluated_at": "2026-11-16T12:00:00Z", "last_ok_at": null,
                "findings": [], "slots": []}}
    """

    /// The ledger fixture plus one `slot.*` finding (the contract fixture has
    /// none): the kind of finding the Schedules page shows under its slot.
    static func ledgerWithSlotFinding(_ id: String) throws -> String {
        var json = try #require(JSONSerialization.jsonObject(with: Data(fixture("run-ledger").utf8)) as? [String: Any])
        var health = try #require(json["health"] as? [String: Any])
        var findings = try #require(health["findings"] as? [[String: Any]])
        findings.append(["id": id, "severity": "yellow", "source": "ledger", "summary": "weekly-research hasn't run yet.",
                         "fix": "Check its schedule in Schedules.",
                         "detail": NSNull(), "log": NSNull(), "since": NSNull(), "until": NSNull()])
        health["findings"] = findings
        json["health"] = health
        return String(decoding: try JSONSerialization.data(withJSONObject: json), as: UTF8.self)
    }

    /// The ledger fixture's over-budget skip, moved to an hour ago, as the only run.
    static func ledgerWithOverBudgetSkip() throws -> String {
        var json = try #require(JSONSerialization.jsonObject(with: Data(fixture("run-ledger").utf8)) as? [String: Any])
        let runs = try #require(json["runs"] as? [[String: Any]])
        var skip = try #require(runs.first { $0["skip_reason"] as? String == "cost_cap" })
        let at = ISO8601DateFormatter().string(from: Date().addingTimeInterval(-3600))
        skip["started_at"] = at
        skip["finished_at"] = at
        json["runs"] = [skip]
        return String(decoding: try JSONSerialization.data(withJSONObject: json), as: UTF8.self)
    }

    /// The usage fixture with its "today" moved to the host's today, so the
    /// Now strip counts it as current.
    static func usageForToday() throws -> String {
        var json = try #require(JSONSerialization.jsonObject(with: Data(fixture("usage-summary").utf8)) as? [String: Any])
        var today = try #require(json["today"] as? [String: Any])
        let iso = ISO8601DateFormatter()
        iso.timeZone = .current
        let start = Calendar.current.startOfDay(for: Date())
        today["start"] = iso.string(from: start)
        today["end"] = iso.string(from: try #require(Calendar.current.date(byAdding: .day, value: 1, to: start)))
        json["today"] = today
        return String(decoding: try JSONSerialization.data(withJSONObject: json), as: UTF8.self)
    }

    func writeNote(_ name: String) throws {
        try "---\ntype: topic\n---\n# \(name)\nA note.\n"
            .write(to: root.appendingPathComponent("knowledge-base/\(name).md"), atomically: true, encoding: .utf8)
    }
}
