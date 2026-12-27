import Foundation
import SwiftUI
import Testing
@testable import Scout

/// The agents' inbox in the app's frame (`AgentInbox`): Today's "Needs you" row, the Settings row, and what
/// the frame says when the inbox can't be read (a failed read, a refused pull, no engine, an untrusted
/// state). Agent ids are invented, apart from the shared engine fixture's.
@MainActor
@Suite("Agents' inbox in the frame")
struct AgentInboxTests {
    // MARK: - Builders

    static func delegate(_ id: String, review: Int? = 0, refused: Bool = false, canReview: Bool = true,
                         hasInbox: Bool = true) -> String {
        let refusal = refused ? #"{"code": "inbox_rewritten", "reason": "The inbox history changed."}"# : "null"
        let review = review.map(String.init) ?? "null"
        let inbox = hasInbox ? #"{"review": \#(review), "refusal": \#(refusal)}"# : "null"
        return #"""
            {"id": "\#(id)", "linked": true, "listed": true, "state_unverified": false, "last_result": "ok",
             "can_sync": true, "can_preview": true, "inbox": \#(inbox), "can_review": \#(canReview)}
            """#
    }

    static func status(_ delegates: [String], inboxState: String = "ok") throws -> DelegateStatus {
        let json = #"""
            {"schema_version": 1, "state": "ok", "owner": true, "skipped": 0, "inbox_state": "\#(inboxState)",
             "delegates": [\#(delegates.joined(separator: ","))]}
            """#
        return try #require(DelegateStatus.parse(Data(json.utf8)))
    }

    static func inbox(_ status: DelegateStatus?, stale: Bool = false, lastError: String? = nil,
                      knows: Bool = true, remembered: AgentInbox.Remembered? = nil) -> AgentInbox {
        AgentInbox.read(status: status, stale: stale, lastError: lastError, knowsDelegates: knows,
                        remembered: remembered)
    }

    /// Today's row for an inbox, as `TodayNeedsYouSection.rows` builds it.
    static func row(_ inbox: AgentInbox) -> TodayNeedsYou.Row? {
        TodayNeedsYou.rows(agentProposals: inbox.badge, agentInboxCheck: inbox.needsYouCheck)
            .first { $0.destination == .agentProposals }
    }

    // MARK: - Today's row

    @Test("no proposals draws no row; one and several are counted, with a Review button")
    func needsYouRowCounts() {
        #expect(TodayNeedsYou.rows(agentProposals: 0).isEmpty)
        let one = TodayNeedsYou.rows(agentProposals: 1)
        #expect(one.map(\.destination) == [.agentProposals])
        #expect(one.first?.sentence == "1 proposal from your agents is waiting for your review")
        #expect(one.first?.button == "Review")
        #expect(one.first?.count == 1)
        let several = TodayNeedsYou.rows(agentProposals: 6)
        #expect(several.first?.sentence == "6 proposals from your agents are waiting for your review")
        #expect(several.first?.count == 6)
        for row in one + several {
            #expect(!row.sentence.hasSuffix("."))
            #expect(!row.sentence.contains("delegate"))
        }
    }

    @Test("the row sits beside the others and never pushes the page past five rows")
    func needsYouRowPlace() {
        let rows = TodayNeedsYou.rows(lab: 2, labProposals: 2, agentProposals: 3)
        #expect(rows.map(\.destination) == [.lab, .agentProposals])
        let crowded = TodayNeedsYou.rows(healthFindings: ["auth.expired"], sessions: 1, lab: 1, labProposals: 1,
                                         changes: 1, engineNeedsAttention: true, agentProposals: 1)
        #expect(crowded.count == TodayNeedsYou.maxRows)
    }

    // MARK: - Reading the inbox

    @Test("the count is every agent's waiting proposals, and Review opens the first agent with some")
    func countsEveryInbox() throws {
        let status = try Self.status([Self.delegate("helper-a", review: 0),
                                      Self.delegate("helper-b", review: 2),
                                      Self.delegate("helper-c", review: 1)])
        let inbox = Self.inbox(status)
        #expect(inbox.waiting == 3 && inbox.badge == 3 && inbox.freshness == .current)
        #expect(inbox.reviewDelegate == "helper-b")
        #expect(!inbox.cannotTell)
        #expect(Self.row(inbox)?.sentence == "3 proposals from your agents are waiting for your review")
    }

    @Test("a vault with no agent inbox shows nothing anywhere")
    func noInboxShowsNothing() throws {
        let unlinked = try Self.status([Self.delegate("helper-a", hasInbox: false)])
        for inbox in [Self.inbox(unlinked), Self.inbox(try Self.status([])),
                      Self.inbox(nil, lastError: "Scout's engine isn't set up yet.", knows: false)] {
            #expect(inbox == AgentInbox.none)
            #expect(inbox.badge == 0 && !inbox.cannotTell)
            #expect(Self.row(inbox) == nil)
        }
    }

    @Test("an agent the app may not review opens no sheet")
    func noReviewableAgent() throws {
        let inbox = Self.inbox(try Self.status([Self.delegate("helper-a", review: 2, canReview: false)]))
        #expect(inbox.waiting == 2 && inbox.reviewDelegate == nil)
    }

    // MARK: - When the inbox can't be read (Review Focus 1)

    @Test("a refused pull keeps the count and says it is the last known one")
    func refusedPullHoldsTheCount() throws {
        let status = try Self.status([Self.delegate("helper-a", review: 2, refused: true)])
        let inbox = Self.inbox(status)
        #expect(inbox.waiting == 2 && inbox.freshness == .checkFailed)
        #expect(inbox.needsYouCheck == .lastKnown && !inbox.cannotTell)
        let sentence = try #require(Self.row(inbox)?.sentence)
        #expect(sentence.hasPrefix("2 proposals from your agents are waiting for your review"))
        #expect(sentence.contains("last check"))
        // The shared engine fixture: one agent with two waiting, another whose last pull was refused.
        let fixture = Self.inbox(try DelegateStatusTests.fixtureStatus())
        #expect(fixture.waiting == 2 && fixture.freshness == .checkFailed)
        #expect(fixture.reviewDelegate == "grok-personal")
    }

    @Test("a refused pull with nothing counted says it can't tell, never that nothing waits")
    func refusedPullWithNoCount() throws {
        let inbox = Self.inbox(try Self.status([Self.delegate("helper-a", review: 0, refused: true)]))
        #expect(inbox.cannotTell)
        let sentence = try #require(Self.row(inbox)?.sentence)
        #expect(sentence.contains("can't tell"))
    }

    @Test("a read that fails after a good one keeps the count it had")
    func failedReadHoldsTheCount() async throws {
        let good = Data(#"""
            {"schema_version": 1, "state": "ok", "owner": true, "skipped": 0, "inbox_state": "ok",
             "delegates": [\#(Self.delegate("helper-a", review: 4))]}
            """#.utf8)
        final class Flag: @unchecked Sendable { var failing = false }
        let flag = Flag()
        let runner = RuleBasedRunner()
        runner.on({ _, args in args.starts(with: ["delegate", "status"]) }) { _, _, _ in
            flag.failing ? ProcessResult(exitCode: 1, stdout: Data(), stderr: Data("Traceback: boom".utf8))
                         : ProcessResult(exitCode: 0, stdout: good, stderr: Data())
        }
        let service = DelegateStatusService(runner: runner, environment: [:],
                                            scoutctl: { URL(fileURLWithPath: "/engine/bin/scoutctl") })
        await service.refresh()
        flag.failing = true
        await service.refresh()
        let inbox = Self.inbox(service.status, stale: service.stale, lastError: service.lastError,
                               knows: service.knowsDelegates)
        #expect(inbox.waiting == 4 && inbox.badge == 4 && inbox.freshness == .checkFailed)
        #expect(Self.row(inbox)?.sentence.hasPrefix("4 proposals") == true)
    }

    @Test("nothing ever read: can't tell for a vault known to have agents, the remembered count otherwise")
    func nothingEverRead() throws {
        let failed = Self.inbox(nil, lastError: "Couldn't read agent copies: boom", knows: true)
        #expect(failed.waiting == nil && failed.cannotTell && failed.badge == 0)
        #expect(Self.row(failed)?.sentence.contains("can't tell") == true)
        // An earlier launch's count, while this launch's first read is still running: shown as it was.
        let earlier = AgentInbox.Remembered(waiting: 4, hasInbox: true)
        let reading = Self.inbox(nil, knows: false, remembered: earlier)
        #expect(reading.badge == 4 && reading.freshness == .notReadYet && !reading.cannotTell)
        #expect(Self.row(reading)?.sentence == "4 proposals from your agents are waiting for your review")
        // ...and once that read fails, marked as the last known count.
        let refused = Self.inbox(nil, lastError: "Scout's engine isn't set up yet.", knows: false, remembered: earlier)
        #expect(refused.badge == 4 && refused.needsYouCheck == .lastKnown)
        // Nothing remembered and the first read not back yet: no row, and no claim either way.
        let unread = Self.inbox(nil, knows: true)
        #expect(unread.waiting == nil && !unread.cannotTell && Self.row(unread) == nil)
    }

    @Test("an inbox state that can't be trusted keeps the remembered count, or can't tell")
    func untrustedState() throws {
        let status = try Self.status([Self.delegate("helper-a", hasInbox: false)], inboxState: "unverified")
        let remembered = Self.inbox(status, remembered: .init(waiting: 2, hasInbox: true))
        #expect(remembered.badge == 2 && remembered.needsYouCheck == .lastKnown && remembered.reviewDelegate == nil)
        let unknown = Self.inbox(status)
        #expect(unknown.cannotTell)
    }

    @Test("can't tell is never remembered over a count that was known")
    func rememberedValues() throws {
        #expect(Self.inbox(nil, lastError: "boom", knows: true).remembered == nil)
        #expect(Self.inbox(nil, knows: false, remembered: .init(waiting: 4, hasInbox: true)).remembered == nil)
        let read = Self.inbox(try Self.status([Self.delegate("helper-a", review: 3)]))
        #expect(read.remembered == .init(waiting: 3, hasInbox: true))
        #expect(AgentInbox.none.remembered == .init(waiting: 0, hasInbox: false))

        let defaults = try #require(UserDefaults(suiteName: "scout.tests.agent-inbox.\(UUID().uuidString)"))
        let vault = URL(fileURLWithPath: "/tmp/example-vault")
        #expect(AgentInbox.loadRemembered(defaults, vault: vault) == nil)
        AgentInbox.saveRemembered(.init(waiting: 3, hasInbox: true), defaults, vault: vault)
        #expect(AgentInbox.loadRemembered(defaults, vault: vault) == .init(waiting: 3, hasInbox: true))
        #expect(AgentInbox.loadRemembered(defaults, vault: URL(fileURLWithPath: "/tmp/another-vault")) == nil)
    }

    @Test("the watched folders are the inbox and its signed record, inside the vault")
    func watchedFolders() {
        let vault = URL(fileURLWithPath: "/tmp/example-vault")
        let folders = AgentInbox.watchedFolders(vault: vault).map(\.path)
        #expect(folders == ["/tmp/example-vault/.scout-inbox/agents", "/tmp/example-vault/.scout-state/delegate-inbox"])
    }

    // MARK: - Settings ▸ Agent copies and the Settings row

    @Test("Agent copies shows a refused pull beside the count, not instead of it")
    func agentCopiesKeepsTheCount() throws {
        let refusal = DelegateStatus.Inbox.Refusal(code: "inbox_rewritten", reason: "The inbox history changed.", at: nil)
        let inbox = DelegateStatus.Inbox(linkedAt: nil, lastPull: nil, refusal: refusal, review: 3,
                                         oldestReview: nil, waiting: nil, untaken: nil)
        let text = try #require(AgentCopiesModel.inboxText(inbox)?.0)
        #expect(text.hasPrefix("Inbox: the last pull was refused."))
        #expect(text.contains("3 proposals from earlier pulls still wait for your review."))
    }

    @Test("the Settings row counts the agents' proposals while any wait, and says when it can't tell")
    func settingsRow() {
        #expect(SidebarView.settingsBadgeCount(updates: 1, agentProposals: 0) == 1)
        #expect(SidebarView.settingsBadgeCount(updates: 1, agentProposals: 3) == 4)
        #expect(SidebarView.settingsBadgeCount(updates: 0, agentProposals: 0) == 0)
        #expect(SidebarView.settingsAccessibilityValue(updates: 1, attention: false, agentProposals: 1)
                == "1 proposal from your agents waiting for review, 1 update available")
        #expect(SidebarView.settingsAccessibilityValue(updates: 0, attention: false, agentProposals: 6)
                == "6 proposals from your agents waiting for review")
        #expect(SidebarView.settingsAccessibilityValue(updates: 0, attention: false, agentInboxUnknown: true)
                == "can't tell whether your agents proposed anything")
    }

    @Test("the Settings row's tooltip names everything its badge counts, where each is, and keeps ⌘,")
    func settingsRowHelp() {
        let both = SidebarView.settingsHelpTitle(updates: 1, agentProposals: 3)
        #expect(both == "Open Settings: 3 proposals from your agents are waiting for review (Engine), and an update is available (Updates)")
        #expect(SidebarView.settingsHelpTitle(updates: 0, agentProposals: 1)
                == "Open Settings: 1 proposal from your agents is waiting for review")
        #expect(SidebarView.settingsHelpTitle(updates: 2, agentProposals: 0) == "Open Settings: 2 updates are available")
        #expect(SidebarView.settingsHelpTitle(updates: 0, agentProposals: 0) == "Open Settings")
        let help = ShortcutLabel.help(both, AppShortcut.settings)
        #expect(help.contains("⌘,"), "\(help)")
    }

    @Test("the sidebar renders with proposals waiting and with the inbox unknown")
    func sidebarRenders() {
        for (proposals, unknown) in [(0, false), (2, false), (0, true)] {
            var selection = SidebarItem.controlCenter
            let binding = Binding(get: { selection }, set: { selection = $0 })
            ViewHost.render(SidebarView(selection: binding, agentProposals: proposals, agentInboxUnknown: unknown),
                            size: CGSize(width: 240, height: 700))
        }
    }

    // MARK: - Sidebar and Go menu order

    @Test("the sidebar puts what Scout does for you first, the Daily Briefing at the top, then Scout itself; the Go menu follows")
    func sidebarOrder() {
        #expect(SidebarItem.groups.flatMap(\.items)
                == [.actionItems, .questions, .meetings, .sessions, .lab, .knowledgeBase,
                    .controlCenter, .health, .schedules, .changes])
        #expect(SidebarItem.groups.map(\.title) == [nil, "Scout itself"])
        // Questions has no key: all nine digits are taken (design D8).
        #expect(SidebarItem.groups.flatMap(\.items).map(\.goShortcutKey)
                == ["1", nil, "2", "3", "4", "5", "6", "7", "8", "9"])
    }
}
