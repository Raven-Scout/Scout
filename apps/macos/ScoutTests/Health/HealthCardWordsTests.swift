import Foundation
import SwiftUI
import Testing
@testable import Scout

/// Stand-ins for the Health cards' words.
private enum W {
    static let locale = Locale(identifier: "en_US")
    static let now = date("2026-11-16T15:30:00Z")
    /// Engine text no card may show: a command, a path, a setting and a raw time.
    static let engineSummary = "ENGINE-SUMMARY run `scoutctl example fix --yes` and read .scout-logs/example.log at 2026-11-16T10:30:00Z"
    static let engineFix = "ENGINE-FIX add {glob: \"example/**\", bytes: null} to scout-config.yaml"

    static func date(_ iso: String) -> Date { RunLedgerTime.parse(iso)! }

    static var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "America/New_York")!
        return calendar
    }

    static func context(runs: [RunLedgerEntry] = [], mode: ClaudeSignIn.Status.Mode? = nil,
                        group: HealthGroup = .waiting) -> HealthPlainWords.Context {
        .init(runs: runs, mode: mode, group: group, now: now, calendar: calendar, locale: locale)
    }

    static func finding(_ id: String, _ severity: String = "yellow", summary: String = engineSummary,
                        since: String? = nil, until: String? = nil, cause: String? = nil) -> RunHealth.Finding {
        .init(id: id, severity: severity, since: since, summary: summary, fix: engineFix, source: "ledger",
              detail: "ENGINE-DETAIL exit 1", log: ".scout-logs/example.log", until: until, cause: cause)
    }

    static func run(_ slot: String = "morning-briefing", outcome: String = "ok", failureClass: String? = "ok",
                    finished: String) -> RunLedgerEntry {
        RunLedgerEntry(slot: slot, startedAt: date(finished).addingTimeInterval(-240), finishedAt: date(finished),
                       outcome: outcome, failureClass: failureClass)
    }

    static func issue(_ title: String = engineSummary, id: String = "warning.0", items: [String] = [],
                      risk: DoctorReport.Risk? = nil, review: HealthSummary.Review? = nil) -> HealthSummary.Issue {
        .init(id: id, severity: .warning, source: .install, title: title, fix: engineFix, items: items, risk: risk,
              riskReason: risk == nil ? nil : "it could send what it reads", review: review)
    }

    static func ledger(_ findings: [RunHealth.Finding], runs: [RunLedgerEntry] = []) -> RunLedger {
        RunLedger(runs: runs, health: RunHealth(severity: .yellow, evaluatedAt: "2026-11-16T15:30:00Z",
                                                lastOkAt: nil, findings: findings, slots: []))
    }

    static let greenDoctor = DoctorReport(severity: .green, errors: [], warnings: [])

    /// Everything a card shows closed.
    static func shown(_ words: HealthCardWords) -> String { [words.title, words.line ?? ""].joined(separator: "\n") }

    /// What a person would have to decode: no card shows any of it closed.
    static let engineWords = ["ENGINE", "scoutctl", "`", ".scout-", "{glob", ".yaml", ".md", ".json", "sandbox", "Sandbox",
                              "broker", "vault", "kb-lint", "doctor", "2026-", "T10:30", " risk", "PID ", "UTC"]

    static func isPlain(_ text: String) -> Bool {
        engineWords.allSatisfy { !text.contains($0) } && !text.contains("{n}") && !text.contains("{name}")
    }
}

@Suite("Health card words")
struct HealthCardWordsTests {
    /// Every red or yellow finding the engine raises today, by its id.
    static let findingIDs = [
        "auth.expired", "auth.login_ending", "auth.token_unreadable", "auth.token_expiring",
        "connectors.unavailable", "connectors.off_by_token", "agent_runtime.signed_out",
        "runs.failing", "runs.failed_today", "runs.hollow_ok", "runs.paused", "runs.recurring", "session.no_progress",
        "runs.budget_check_failed", "vault.merge_unfinished", "vault.git_damaged", "triggers.failing:slack",
        "schedule.unreadable", "lock.skips", "lease.unavailable", "lane.silent:scout", "lane.dark:research", "config.unreadable",
        "gates.probe_unsafe", "gates.not_loaded", "sandbox.failed", "runs.unsandboxed", "runs.broker_unavailable",
        "run.integrity_restored", "run.integrity_unchecked",
        "agent_runtime.denied_calls", "agent_runtime.fallback", "agent_runtime.refused",
        "changes.shallow_vault", "changes.unbrokered_attribution", "broker.queue_unsafe", "broker.queue_failed",
        "brain.drift", "engine.review_pending", "engine.push_refused", "engine.dirty", "engine.off_release",
        "update.failed", "update.held", "update.sidecars",
        "delegate.inbox_state", "delegate.inbox_failed", "delegate.inbox_stalled", "delegate.inbox_waiting",
        "delegate.inbox_untaken", "delegate.inbox_batches", "delegate.inbox_stray", "delegate.state_unverified", "delegate.state_unreadable",
        "delegate.sync_failed", "delegate.sync_stalled",
        "slot.stale:morning-briefing", "slot.never_fired:morning-briefing", "slot.fired_silent:morning-briefing",
        "slot.start_failed:morning-briefing", "scheduler.stalled",
    ]

    static let fallbackTitles: Set<String> = [
        "Something in Scout's setup needs a look", "Something in Scout's setup is broken",
        "Something happened that clears by itself", "A clean-up job is waiting",
    ]

    @Test(arguments: HealthCardWordsTests.findingIDs)
    func everyFindingTheEngineRaisesHasItsOwnPlainWords(id: String) {
        for mode in [nil, .token, .login] as [ClaudeSignIn.Status.Mode?] {
            let words = HealthPlainWords.words(for: W.finding(id, since: "2026-11-16T10:30:00Z"),
                                               context: W.context(mode: mode))
            #expect(!Self.fallbackTitles.contains(words.title), "\(id) has no plain form")
            #expect(W.isPlain(W.shown(words)), "\(id): \(W.shown(words))")
            #expect(words.line != nil, "\(id) doesn't say what to do")
            #expect(!words.title.hasSuffix("."))
        }
    }

    /// A row in either table is plain however it is filled.
    @Test func noRowHoldsEngineWords() {
        for (id, form) in HealthPlainWords.findings.merging(HealthPlainWords.issues, uniquingKeysWith: { a, _ in a }) {
            for count in [nil, 1, 4, 250] as [Int?] {
                let words = HealthPlainWords.fill(form, count: count, findingID: "x")
                #expect(W.isPlain(W.shown(words)), "\(id): \(W.shown(words))")
            }
            // A title that counts says something when the engine gave no count.
            #expect(!form.title.contains("{n}") || (form.one != nil && form.uncounted != nil), "\(id)")
        }
    }

    /// Whatever the group table folds away, a table here words.
    @Test func everyGroupedKindIsWorded() {
        let dynamic: Set<String> = ["runs.paused", "runs.recurring", "slot.fired_silent"]
        for kind in HealthGroup.table.keys {
            #expect(dynamic.contains(kind) || HealthPlainWords.findings[kind] != nil || HealthPlainWords.issues[kind] != nil,
                    "\(kind) is grouped but has no plain form")
        }
    }

    // MARK: An id with no plain form

    @Test func anUnknownFindingReadsAsItsGroupsGenericSentence() {
        let unknown = HealthPlainWords.words(for: W.finding("something.new"), context: W.context())
        #expect(unknown == HealthCardWords(title: "Something in Scout's setup needs a look",
                                           line: "Claude can find out what it is.",
                                           action: .fixWithClaude(findingID: "something.new")))
        let broken = HealthPlainWords.words(for: W.finding("something.new", "red"), context: W.context())
        #expect(broken.title == "Something in Scout's setup is broken")
        // A schedule finding of a kind this build doesn't know: not the engine's sentence either.
        let slot = HealthPlainWords.words(for: W.finding("slot.mystery:morning-briefing"), context: W.context())
        #expect(slot.title == "Something in Scout's setup needs a look")
        // The other groups have their own.
        #expect(HealthPlainWords.words(for: W.finding("something.new"), context: W.context(group: .fyi)).title
                == "Something happened that clears by itself")
        #expect(HealthPlainWords.words(for: W.finding("something.new"), context: W.context(group: .fix)).title
                == "A clean-up job is waiting")
        #expect(HealthPlainWords.words(for: W.finding("something.new"), context: W.context(group: .guarded))
                == HealthCardWords(title: "Scout's safety checks stopped something", line: "Nothing got out. Nothing to do."))
        #expect(HealthPlainWords.words(for: W.finding("something.new"), context: W.context(group: .broken)).title
                == "Something in Scout's setup is broken")
        // A note no table words: its own sentence is under Technical details, never the title (§4.2).
        #expect(HealthPlainWords.words(for: W.finding("lease.mystery", "note", summary: "A `lease` is held."),
                                       context: W.context(group: .fyi)).title == HealthPlainWords.noteTitle)
    }

    @Test func anUnknownEngineWarningReadsAsAGenericSentenceWithNoButton() {
        for kind in [nil, "warning.69242de3f041", "protection.90742a4d3a52"] as [String?] {
            let words = HealthPlainWords.words(for: W.issue(), kind: kind, context: W.context())
            #expect(words == HealthCardWords(title: "Something in Scout's setup needs a look",
                                             line: "What Scout found is under Technical details."))
        }
        let error = HealthSummary.Issue(id: "error.0", severity: .problem, source: .install, title: W.engineSummary)
        #expect(HealthPlainWords.words(for: error, kind: nil, context: W.context()).title == "Something in Scout's setup is broken")
    }

    @Test(arguments: ["something.new", "slot.mystery:morning-briefing", "engine.review_pending", "runs.paused",
                      "runs.recurring", "scheduler.stalled", "auth.expired"])
    func theEnginesSentenceIsNeverOnTheClosedCard(id: String) {
        for group in HealthGroup.allCases {
            let words = HealthPlainWords.words(for: HealthPanelModel.Card.finding(W.finding(id)), context: W.context(group: group))
            #expect(W.isPlain(W.shown(words)), "\(W.shown(words))")
        }
        let issue = HealthPlainWords.words(for: HealthPanelModel.Card.issue(W.issue(), kind: nil), context: W.context())
        #expect(W.isPlain(W.shown(issue)))
    }

    // MARK: Counts

    @Test func aCountedTitleAgreesWithItsCount() {
        func title(_ summary: String) -> String {
            HealthPlainWords.words(for: W.finding("engine.review_pending", summary: summary), context: W.context()).title
        }
        #expect(title("1 engine branch a run made waits for your review: scout/example (1 commit, +5 lines).")
                == "Scout wants to change its own code: 1 change is waiting for your review")
        #expect(title("3 engine branches a run made wait for your review: scout/a (1 commit, +5 lines).")
                == "Scout wants to change its own code: 3 changes are waiting for your review")
        #expect(title("engine branches wait") == "Scout wants to change its own code, and the change is waiting for your review")
    }

    @Test(arguments: [
        ("2 engine pushes a run asked for in the last 7 days were refused", 2),
        ("privacy: 15 blocked outbound checks or denied reads in the last 7 days", 15),
        ("1 engine branch a run made waits for your review: scout/example (1 commit)", 1),
        ("morning-briefing fired at 2026-11-16T10:30:00Z but no run outcome was recorded.", nil),
        ("Scout can't run: 2 failed runs since the last success", nil),
        ("action items: action-items-2026-11-16.md is past its hard limit", nil),
        ("", nil),
    ] as [(String, Int?)])
    func aCountIsReadOnlyFromTheStartOfTheSentence(text: String, count: Int?) {
        #expect(HealthPlainWords.leadingCount(text) == count)
    }

    @Test func bigCountsAreRoundedForReading() {
        #expect(HealthPlainWords.readable(7) == "7")
        #expect(HealthPlainWords.readable(100) == "100")
        #expect(HealthPlainWords.readable(114) == "about 110")
        #expect(HealthPlainWords.readable(1234) == "about 1200")
    }

    // MARK: Times and schedule names

    @Test func aPauseNamesItsEndInLocalTime() {
        let paused = HealthPlainWords.words(for: W.finding("runs.paused", until: "2026-11-17T12:00:00Z"), context: W.context())
        // 12:00 UTC the next day is 7:00 in the morning in New York.
        #expect(paused.title.hasPrefix("Runs are paused until tomorrow at 7:00"))
        #expect(paused.title.hasSuffix("by a Claude usage limit"))
        #expect(paused.line == "Nothing to do. They start again by themselves.")
        #expect(paused.action == HealthCardAction.none)

        let open = HealthPlainWords.words(for: W.finding("runs.paused"), context: W.context())
        #expect(open.title == "Runs are paused by a Claude usage limit")
        let over = HealthPlainWords.words(for: W.finding("runs.paused", until: "2026-11-16T12:00:00Z"), context: W.context())
        #expect(over.title == "A Claude usage limit paused the runs, and it has now reset")
        #expect(over.line == "Nothing to do. The next scheduled run picks up.")
    }

    @Test func aScheduleIsNamedAndItsTimeIsLocal() {
        let silent = HealthPlainWords.words(for: W.finding("slot.fired_silent:morning-briefing", since: "2026-11-16T10:30:00Z"),
                                            context: W.context(group: .fyi))
        // 10:30 UTC is 5:30 in the morning in New York.
        #expect(silent.title.hasPrefix("Morning briefing ran today at 5:30"))
        #expect(silent.title.hasSuffix(", but didn't record how it finished"))
        #expect(!silent.title.contains("morning-briefing"))
        #expect(silent.line == HealthPlainWords.unrecordedLine && silent.action == HealthCardAction.none)
        #expect(HealthPlainWords.words(for: W.finding("slot.fired_silent:morning-briefing"), context: W.context()).title
                == "Morning briefing ran, but didn't record how it finished")

        let stale = HealthPlainWords.words(for: W.finding("slot.stale:dreaming-evening", since: "2026-11-16T10:30:00Z"),
                                           context: W.context())
        #expect(stale.title == "Evening dreaming hasn't run for 5 hours")
        #expect(stale.action == .checkAgain)
        #expect(stale.line == "Make sure this Mac is awake at its scheduled time, then check again.")
        // A Skip schedule whose runs the engine dropped because the Mac was asleep: the hint is Skip's own,
        // known by the engine's cause, never by its wording (the shared fixture holds the real finding).
        let asleep = HealthPlainWords.words(
            for: W.finding("slot.stale:dreaming-evening", since: "2026-11-16T10:30:00Z", cause: "asleep_skip"),
            context: W.context())
        #expect(asleep.title == "Evening dreaming hasn't run for 5 hours")
        #expect(asleep.line == RunOutcomeDisplay.skipAsleepFix)
        #expect(asleep.line?.contains("Run late") == true)
        let never = HealthPlainWords.words(for: W.finding("slot.never_fired:dreaming-evening"), context: W.context())
        #expect(never.title == "Evening dreaming hasn't run yet" && never.action == .checkAgain)

        let stalled = HealthPlainWords.words(for: W.finding("scheduler.stalled", "red", since: "2026-11-16T10:30:00Z"),
                                             context: W.context())
        #expect(stalled.title == "Scout's scheduler hasn't run for 5 hours")
        #expect(stalled.action == .fixWithClaude(findingID: "scheduler.stalled"))
        #expect(HealthPlainWords.words(for: W.finding("scheduler.stalled", "red"), context: W.context()).title
                == "Scout's scheduler has never run")
    }

    // MARK: Failures that keep coming back

    static let limitRuns = [
        W.run(outcome: "failed", failureClass: "rate_limited", finished: "2026-11-15T09:00:00Z"),
        W.run(finished: "2026-11-15T13:00:00Z"),
        W.run(outcome: "failed", failureClass: "rate_limited", finished: "2026-11-16T09:00:00Z"),
        W.run(finished: "2026-11-16T13:00:00Z"),
    ]

    @Test func failuresAUsageLimitCausedNeedNothing() {
        let finding = W.finding("runs.recurring")
        let words = HealthPlainWords.words(for: finding, context: W.context(runs: Self.limitRuns, group: .fyi))
        #expect(words.title == "A Claude usage limit stopped 2 runs in the last two days")
        #expect(words.line?.hasPrefix("Nothing to do.") == true && words.action == HealthCardAction.none)
        #expect(HealthPanelModel.group(for: .finding(finding), runs: Self.limitRuns, now: W.now) == .fyi)
    }

    @Test func failuresWithAnyOtherCauseNeedALook() {
        let finding = W.finding("runs.recurring")
        var runs = Self.limitRuns
        runs[0] = W.run(outcome: "failed", failureClass: "network", finished: "2026-11-15T09:00:00Z")
        let words = HealthPlainWords.words(for: finding, context: W.context(runs: runs))
        #expect(words.title == "2 runs failed in the last two days, with finished runs in between")
        #expect(words.action == .fixWithClaude(findingID: "runs.recurring"))
        #expect(HealthPanelModel.group(for: .finding(finding), runs: runs, now: W.now) == .fix)
        // What the run history can't show isn't called harmless.
        #expect(HealthPanelModel.group(for: .finding(finding), runs: [], now: W.now) == .fix)
        // An engine that groups it is believed.
        let grouped = RunHealth.Finding(id: "runs.recurring", severity: "yellow", since: nil, summary: "s", fix: "",
                                        source: "ledger", group: "fyi")
        #expect(HealthPanelModel.group(for: .finding(grouped), runs: runs, now: W.now) == .fyi)
        #expect(HealthPlainWords.words(for: finding, context: W.context()).title
                == "Some runs failed in the last two days, with finished runs in between")
    }

    @Test func onlyFailuresBeforeTheLastFinishedRunInTwoDaysCount() {
        let runs = Self.limitRuns + [
            W.run(outcome: "failed", failureClass: "network", finished: "2026-11-16T14:00:00Z"),          // after the last finished run
            W.run(outcome: "failed", failureClass: "network", finished: "2026-11-13T09:00:00Z"),          // older than two days
            W.run(outcome: "skipped_budget", failureClass: "budget", finished: "2026-11-16T10:00:00Z"),   // a skip
        ]
        #expect(HealthPlainWords.recurringFailures(runs, now: W.now).count == 2)
        #expect(HealthPlainWords.recurringIsUsageLimit(runs, now: W.now))
        // No finished run in the window: nothing to count.
        #expect(HealthPlainWords.recurringFailures([runs[0], runs[2]], now: W.now).isEmpty)
        #expect(!HealthPlainWords.recurringIsUsageLimit([], now: W.now))
    }

    // MARK: Signing in

    @Test func aSignInOffersTheSignInThatFixesIt() {
        let expired = W.finding("auth.expired", "red")
        let login = HealthPlainWords.words(for: expired, context: W.context())
        #expect(login.title == ClaudeSignIn.cannotSignInTitle && login.action == .signIn(.login))
        #expect(HealthPlainWords.words(for: expired, context: W.context(mode: .token)).action == .signIn(.token))

        let token = HealthPlainWords.words(for: W.finding("connectors.off_by_token"), context: W.context(mode: .token))
        #expect(token.action == .useClaudeLogin)
        let outside = HealthPlainWords.words(for: W.finding("connectors.off_by_token"), context: W.context())
        #expect(outside.action == .fixWithClaude(findingID: "connectors.off_by_token"))
        #expect(HealthPlainWords.words(for: W.finding("connectors.unavailable", "red"), context: W.context()).action
                == .signIn(.login))
    }

    @Test func aFailingStreakIsWordedByWhatStoppedTheNewestRun() {
        let failing = W.finding("runs.failing", "red")
        let expired = [W.run(outcome: "failed", failureClass: "oauth_expired", finished: "2026-11-16T13:00:00Z")]
        #expect(HealthPlainWords.words(for: failing, context: W.context(runs: expired)).action == .signIn(.login))

        let race = [W.run(outcome: "failed", failureClass: "auth_race", finished: "2026-11-16T13:00:00Z")]
        let raced = HealthPlainWords.words(for: failing, context: W.context(runs: race))
        #expect(raced.title == ClaudeSignIn.cannotSignInTitle && raced.action == HealthCardAction.none)
        #expect(W.isPlain(W.shown(raced)))

        // An account Claude refuses: "Fix with Claude" would need the Claude it can't use.
        let refused = [W.run(outcome: "failed", failureClass: "no_access", finished: "2026-11-16T13:00:00Z")]
        let noAccess = HealthPlainWords.words(for: failing, context: W.context(runs: refused))
        #expect(noAccess.title == "Your Claude account can't use Claude Code" && noAccess.action == HealthCardAction.none)
        #expect(noAccess.line?.contains("paid Claude plan") == true)
        #expect(W.isPlain(W.shown(noAccess)))

        let network = [W.run(outcome: "failed", failureClass: "network", finished: "2026-11-16T13:00:00Z")]
        let other = HealthPlainWords.words(for: failing, context: W.context(runs: network))
        #expect(other.title == "Scheduled runs keep failing")
        #expect(other.action == .fixWithClaude(findingID: "runs.failing"))
    }

    // MARK: The engine's own warnings

    @Test(arguments: [
        ("protection.90742a4d3a52", "privacy: 15 blocked outbound checks or denied reads in the last 7 days (.scout-logs/kb-reads.jsonl) — a run reached for a shared surface", "doctor.privacy-blocked"),
        ("protection.90742a4d3a52", "privacy: 2 commits in the last 7 days were made while the privacy check could not run (.scout-logs/kb-reads.jsonl)", "doctor.privacy-unchecked"),
        ("protection.90742a4d3a52", "run sandbox: unavailable on this machine", "doctor.protection"),
        ("warning.69242de3f041", "action items: action-items-2026-11-16.md is past its hard limit — 90.0 KB is over the hard limit of 60 KB", "doctor.action-items-size"),
        ("warning.69242de3f041", "action items: [#PROJ-1234] open twice with different text (daily file and/or backlog.md, fit 2026-11-16)", "doctor.action-items-duplicates"),
        ("warning.69242de3f041", "kb-lint: action-items/backlog.md has a 200 KB size budget (your kb_lint.budgets or kb_budgets)", "doctor.kb-lint"),
        ("warning.69242de3f041", "the Scout folder keeps no history: it isn't a git repository, most likely because git was missing", "doctor.no-history"),
        ("warning.69242de3f041", "runner backup present: run-scout.sh.bak.1 (hand-edit detected)", "doctor.leftover-backup"),
        ("privacy.script-raw-kb-read:scripts/weekly-digest.py", "anything", "privacy.script-raw-kb-read"),
        ("privacy.script-raw-kb-read.internal", "anything", "privacy.script-raw-kb-read.internal"),
        ("warning.69242de3f041", "kb-lint: the kb_lint config can't be read", "warning.69242de3f041"),
        ("warning.69242de3f041", "something this build has never seen", "warning.69242de3f041"),
    ] as [(String, String, String)])
    func anEngineWarningIsKnownByItsKindOrItsOpeningWords(engineID: String, text: String, kind: String) {
        #expect(HealthPlainWords.issueKind(engineID: engineID, text: text) == kind)
    }

    @Test func aWarningTheEngineGaveNoIdIsKnownOnlyByItsOpeningWords() {
        #expect(HealthPlainWords.issueKind(engineID: nil, text: "plain") == nil)
        #expect(HealthPlainWords.issueKind(engineID: nil, text: "Privacy: 1 blocked outbound check or denied read in the last 7 days")
                == "doctor.privacy-blocked")
    }

    @Test func theEnginesOwnWarningsReadPlainly() {
        func words(_ kind: String, _ title: String = W.engineSummary, items: [String] = []) -> HealthCardWords {
            HealthPlainWords.words(for: W.issue(title, items: items), kind: kind, context: W.context())
        }
        #expect(words("doctor.action-items-size").title == "Today's action list is bigger than Scout is built for")
        #expect(words("doctor.kb-lint").line == HealthPlainWords.nothingToday)
        #expect(words("doctor.privacy-blocked", "privacy: 15 blocked outbound checks or denied reads in the last 7 days").title
                == "Scout's privacy check stopped 15 attempts to share private notes in the last week")
        #expect(words("doctor.privacy-blocked", "privacy: 1 blocked outbound check or denied read in the last 7 days").title
                == "Scout's privacy check stopped 1 attempt to share private notes in the last week")
        #expect(words("doctor.privacy-blocked").title
                == "Scout's privacy check stopped attempts to share private notes in the last week")
        #expect(words("doctor.protection").action == .openSettings)
        // A group of files counts its files.
        #expect(words("privacy.script-raw-kb-read", items: ["scripts/a.py", "scripts/b.py"]).title
                == "2 helper scripts read your notes without Scout's privacy labels")
        #expect(words("privacy.script-raw-kb-read.internal", items: ["scripts/a.py"]).title
                == "1 helper script reads your notes directly, but has no way to send what it reads")
        for kind in HealthPlainWords.issues.keys {
            #expect(W.isPlain(W.shown(words(kind))), "\(kind)")
        }
    }

    @Test func recognizedWarningsAreGroupedByTheirKind() {
        let doctor = DoctorReport(severity: .yellow, errors: [], warnings: [
            "privacy: 4 blocked outbound checks or denied reads in the last 7 days (.scout-logs/kb-reads.jsonl)",
            "action items: action-items-2026-11-16.md is past its hard limit — 90.0 KB is over the hard limit of 60 KB",
            "kb-lint: action-items/backlog.md has a 200 KB size budget (your kb_lint.budgets or kb_budgets)",
            "something this build has never seen",
        ])
        let model = HealthPanelModel(ledger: W.ledger([]), doctor: doctor, now: W.now)
        let ids = Dictionary(uniqueKeysWithValues: model.cardGroups.map { ($0.group, $0.cards.map(\.id)) })
        // The action list, and the warning no table knows.
        #expect(ids[.waiting] == ["issue:warning.1", "issue:warning.3"])
        #expect(ids[.fix] == ["issue:warning.2"])
        #expect(ids[.guarded] == ["issue:warning.0"])
    }

    /// Why runs on the tool set for them are skipped: the reason the engine gives, in words, and never
    /// a guess. Each reason a local model's run can be skipped for is listed.
    @Test(arguments: [
        ("endpoint_unavailable", "Scout couldn't reach the model on this Mac", "Nothing was sent to another model."),
        ("model_not_local", "the model set for them may not run on this Mac", "Scout didn't send it your notes"),
        ("local_target_changed", "names another local model or server than the one you agreed to", "weren't sent to it"),
        ("local_settings_conflict", "Claude Code's own settings name another model or server", "Scout didn't start"),
        ("provider_not_consented", "you haven't agreed to let the AI tool set for them read your notes", "weren't sent to it"),
        ("local_unresolved", "Scout couldn't tell which AI model is set for them", "Scout didn't use Claude Code instead"),
        ("sandbox_not_enforced", "write protection wasn't on", "only runs with it"),
        ("mode_needs_connectors", "they may need your claude.ai connectors", "back to Claude Code"),
    ])
    func aRefusedToolSaysWhy(cause: String, title: String, line: String) {
        let words = HealthPlainWords.words(for: W.finding("agent_runtime.refused", "red", cause: cause), context: W.context())
        #expect(words.title.hasPrefix("Runs are being skipped because "))
        #expect(words.title.contains(title), "\(words.title)")
        #expect(words.line?.contains(line) == true, "\(words.line ?? "")")
        #expect(!W.shown(words).contains("keeps your notes private"))
        #expect(W.isPlain(W.shown(words)), "\(W.shown(words))")
    }

    /// "Couldn't confirm that tool keeps your notes private" is said for the reasons that are about that,
    /// and for no other: not for a reason without words, nor when an older engine gives none.
    @Test func aRefusedToolIsCalledUnprovenOnlyWhenThatIsWhy() {
        func shown(_ cause: String?) -> String {
            W.shown(HealthPlainWords.words(for: W.finding("agent_runtime.refused", "red", cause: cause), context: W.context()))
        }
        let unproven = ["tier_too_low", "vault_agent_config", "restrict_tools_unenforceable", "local_only_unenforced"]
        for cause in unproven { #expect(shown(cause).contains("keeps your notes private"), "\(cause)") }
        for cause in [nil, "check_failed", "version_unverified", "signed_out", "a_code_from_a_newer_engine"] {
            #expect(shown(cause) == "Runs are being skipped because Scout won't use the AI tool set for them\nClaude can find out why.")
        }
    }

    /// "They contained words from your notes" only when the engine says so (its cause), never from
    /// the finding's id alone.
    @Test func aRefusedPushMentionsYourNotesOnlyWhenTheEngineSaysSo() {
        let summary = "1 engine push a run asked for in the last 7 days was refused (by check: names 1)."
        let plain = HealthPlainWords.words(for: W.finding("engine.push_refused", "note", summary: summary),
                                           context: W.context(group: .guarded))
        #expect(plain.title == "Scout stopped 1 change to its own code from leaving your Mac")
        #expect(plain.line == "Nothing was sent. Nothing to do.")
        let words = HealthPlainWords.words(for: W.finding("engine.push_refused", "note", summary: summary,
                                                          cause: HealthPlainWords.vaultWordsCause),
                                           context: W.context(group: .guarded))
        #expect(words.title == plain.title)
        #expect(words.line == "They contained words from your notes. Nothing was sent. Nothing to do.")

        // The repeat rule's waiting card, the same way.
        func waiting(_ cause: String?) -> HealthCardWords {
            let f = RunHealth.Finding(id: "engine.push_refused", severity: "yellow", since: nil, summary: summary, fix: "",
                                      source: "state", cause: cause, check: "engine.push_refused", group: "waiting")
            return HealthPlainWords.words(for: f, context: W.context())
        }
        #expect(!waiting(nil).title.contains("your notes"))
        #expect(waiting("vault_words").title == "A run keeps trying to send Scout's code with words from your notes")
        #expect(waiting(nil).action == .fixWithClaude(findingID: "engine.push_refused"))
    }

    /// An engine line no table words yet never becomes a title (spec §4.2): each group has its own
    /// generic words, and the engine's sentence is under Technical details.
    @Test func aLineNoTableWordsHasAGenericTitleByGroup() {
        let note = W.finding("example.status", "note")
        let fyi = HealthPlainWords.words(for: note, context: W.context(group: .fyi))
        #expect(fyi.title == HealthPlainWords.noteTitle)
        #expect(fyi.line == "What it says is under Technical details. Nothing to do.")
        #expect(HealthCardDetails(card: .finding(note)).parts.map(\.summary) == [W.engineSummary])
        for group in HealthGroup.allCases {
            let titles = [
                HealthPlainWords.words(for: note, context: W.context(group: group)).title,
                HealthPlainWords.words(for: W.finding("example.problem", "red"), context: W.context(group: group)).title,
                HealthPlainWords.words(for: .issue(HealthSummary.Issue(id: "note.0", severity: .note, source: .install,
                                                                         title: W.engineSummary), kind: nil),
                                       context: W.context(group: group)).title,
            ]
            for title in titles { #expect(!title.contains("ENGINE-SUMMARY"), "\(group): \(title)") }
        }
        // The note about a Skip schedule the Mac slept through keeps the app's own words.
        let asleep = W.finding("slot.asleep_skipped:dreaming-evening", "note", cause: RunOutcomeDisplay.asleepSkipCause)
        #expect(HealthPlainWords.words(for: asleep, context: W.context(group: .fyi)).title
                == "Evening dreaming skipped a run: the Mac was asleep or off at its time, and it's set to Skip.")
    }

    /// "Sync now" is the mirror sync: it pulls no suggestions in. The engine sends `investigate` for an
    /// inbox that failed or stalled, and `sync_delegate` only for the mirror.
    @Test func onlyTheMirrorOffersSyncNow() {
        func card(_ id: String, _ action: HealthAction) -> HealthCardAction {
            let kind = HealthPlainWords.kind(id)
            let f = RunHealth.Finding(id: id, severity: "yellow", since: nil, summary: "s", fix: "", source: "state",
                                      check: kind, group: "waiting", action: action)
            return HealthPlainWords.words(for: HealthPanelModel.Card.finding(f), context: W.context()).action
        }
        for id in ["delegate.inbox_failed:alex", "delegate.inbox_stalled:alex"] {
            #expect(card(id, HealthAction(kind: "investigate")) == .fixWithClaude(findingID: id))
        }
        for id in ["delegate.sync_failed:alex", "delegate.sync_stalled:alex"] {
            #expect(card(id, HealthAction(kind: "sync_delegate", target: "alex")) == .syncDelegate(key: "alex"))
        }
        // A doctor line about an inbox (check `delegate.inbox`) keeps its own button too.
        let issue = HealthSummary.Issue(id: "warning.0", severity: .warning, source: .install,
                                        title: "delegate inbox alex: the last pull failed",
                                        action: HealthAction(kind: "investigate"))
        #expect(HealthPlainWords.words(for: .issue(issue, kind: nil), context: W.context()).action
                != .syncDelegate(key: "alex"))
    }
}

@Suite("Health cards about one event")
struct HealthCardMergeTests {
    @Test func aWaitingCodeChangeAndStoppedAttemptsAreOneCard() throws {
        let waiting = W.finding("engine.review_pending",
                                summary: "1 engine branch a run made waits for your review: scout/example (1 commit, +5 lines).")
        let stopped = W.finding("engine.push_refused", "red",
                                summary: "2 engine pushes a run asked for in the last 7 days were refused or failed (by check: names 2).")
        let model = HealthPanelModel(ledger: W.ledger([stopped, waiting]), doctor: W.greenDoctor, now: W.now)
        #expect(model.cardGroups.map(\.group) == [.waiting])
        let card = try #require(model.cardGroups.first?.cards.first)
        #expect(model.cardGroups.first?.cards.count == 1)
        #expect(card.id == "merged:ownCode")
        #expect(card.parts.map(\.id) == ["finding:engine.push_refused", "finding:engine.review_pending"])
        // One card, counted once on every surface.
        #expect(model.verdict.sentence == "1 thing waits for you")

        let words = HealthPlainWords.words(for: card, context: W.context())
        #expect(words.title == "Scout wants to change its own code: 1 change is waiting for your review")
        #expect(words.line == "Nothing changes until you say yes. 2 other attempts were stopped before anything was sent.")
        #expect(words.action == .fixWithClaude(findingID: "engine.review_pending"))

        // Either alone stays a card of its own.
        let alone = HealthPanelModel(ledger: W.ledger([stopped]), doctor: W.greenDoctor, now: W.now)
        #expect(alone.cardGroups.first?.cards.map(\.id) == ["finding:engine.push_refused"])
    }

    @Test func runsThatDidNotRecordHowTheyEndedAreOneCard() throws {
        let a = W.finding("slot.fired_silent:dreaming-evening", since: "2026-11-15T23:31:00Z")
        let b = W.finding("slot.fired_silent:evening-consolidation", since: "2026-11-16T00:01:00Z")
        let model = HealthPanelModel(ledger: W.ledger([a, b]), doctor: W.greenDoctor, now: W.now)
        #expect(model.cardGroups.map(\.group) == [.fyi])
        let card = try #require(model.cardGroups.first?.cards.first)
        #expect(card.id == "merged:unrecorded" && model.cardGroups.first?.cards.count == 1)
        let words = HealthPlainWords.words(for: card, context: W.context(group: .fyi))
        #expect(words.title == "Evening dreaming and Evening consolidation ran, but didn't record how they finished")
        #expect(words.line == HealthPlainWords.unrecordedLine && words.action == HealthCardAction.none)

        let c = W.finding("slot.fired_silent:morning-briefing")
        let three = HealthPlainWords.words(for: HealthPanelModel.Card.merged(.unrecorded, [.finding(a), .finding(b), .finding(c)]),
                                           context: W.context(group: .fyi))
        #expect(three.title == "3 scheduled runs ran, but didn't record how they finished")

        // One that is broken until the owner acts is never joined to one that isn't.
        let red = W.finding("slot.fired_silent:dreaming-evening", "red")
        let split = HealthPanelModel(ledger: W.ledger([red, b]), doctor: W.greenDoctor, now: W.now)
        #expect(split.cardGroups.map(\.group) == [.broken, .fyi])
        #expect(split.cardGroups.flatMap(\.cards).allSatisfy { $0.parts.count == 1 })
    }

    @Test func aPauseTakesInTheRunsTheSameLimitStopped() {
        let paused = W.finding("runs.paused", until: "2026-11-17T12:00:00Z")
        let recurring = W.finding("runs.recurring")
        let runs = HealthCardWordsTests.limitRuns
        let words = HealthPlainWords.words(for: HealthPanelModel.Card.merged(.pause, [.finding(paused), .finding(recurring)]),
                                           context: W.context(runs: runs, group: .fyi))
        #expect(words.title.hasPrefix("Runs are paused until tomorrow at 7:00"))
        #expect(words.line == "Nothing to do. They start again by themselves. The same limit stopped 2 earlier runs.")
        #expect(words.action == HealthCardAction.none)

        // Failures with another cause stay their own card, a quick fix.
        var mixed = runs
        mixed[0] = W.run(outcome: "failed", failureClass: "timeout", finished: "2026-11-15T09:00:00Z")
        let model = HealthPanelModel(ledger: W.ledger([paused, recurring], runs: mixed), doctor: W.greenDoctor, now: W.now)
        #expect(model.cardGroups.map(\.group) == [.fix, .fyi])
        #expect(model.cardGroups.flatMap(\.cards).map(\.id) == ["finding:runs.recurring", "finding:runs.paused"])
    }

    @Test func helperScriptsAreOneCardWhateverTheirRisk() {
        let risky = W.issue(id: "warning.0", items: ["scripts/a.py"], risk: .high,
                            review: .init(id: "privacy.script-raw-kb-read:scripts/a.py", fingerprint: "f1"))
        let quiet = W.issue(id: "warning.1", items: ["scripts/b.py", "scripts/c.py"], risk: .low,
                            review: .init(id: "privacy.script-raw-kb-read.internal", fingerprint: "f2"))
        let cards: [HealthPanelModel.Card] = [
            .issue(W.issue(id: "warning.2"), kind: "doctor.kb-lint"),
            .issue(risky, kind: "privacy.script-raw-kb-read"),
            .issue(quiet, kind: "privacy.script-raw-kb-read.internal"),
        ]
        let merged = HealthPanelModel.merged(cards)
        // Joined at the place of the first; the other card keeps its own.
        #expect(merged.map(\.id) == ["issue:warning.2", "merged:scripts"])
        let words = HealthPlainWords.words(for: merged[1], context: W.context(group: .fix))
        #expect(words.title == "3 helper scripts read your notes without Scout's privacy labels")
        #expect(words.line == HealthPlainWords.nothingToday)

        // Each is still marked reviewed on its own, inside the details.
        let details = HealthCardDetails(card: merged[1])
        #expect(details.review == nil)
        #expect(details.parts.compactMap(\.review?.fingerprint) == ["f1", "f2"])
    }

    @Test func unrelatedCardsAreLeftAlone() {
        let cards: [HealthPanelModel.Card] = [
            .finding(W.finding("runs.paused")), .finding(W.finding("slot.fired_silent:morning-briefing")),
            .finding(W.finding("engine.review_pending")), .issue(W.issue(), kind: "privacy.script-raw-kb-read"),
            .issue(W.issue(id: "warning.1"), kind: nil),
        ]
        #expect(HealthPanelModel.merged(cards) == cards)
        #expect(HealthPanelModel.merged([]).isEmpty)
    }
}

@Suite("Health card technical details")
struct HealthCardDetailsTests {
    @Test func aFindingsEngineWordsAreAllBehindTheDisclosure() {
        let finding = W.finding("engine.review_pending")
        let card = HealthPanelModel.Card.finding(finding)
        let details = HealthCardDetails(card: card)
        #expect(details.parts == [.init(id: "finding:engine.review_pending", summary: W.engineSummary, fix: W.engineFix,
                                        detail: "ENGINE-DETAIL exit 1", log: ".scout-logs/example.log",
                                        engineID: "engine.review_pending", findingID: "engine.review_pending")])
        #expect(details.findingID == "engine.review_pending" && details.review == nil)

        let words = HealthPlainWords.words(for: card, context: W.context())
        let copied = details.copyText(words: words)
        #expect(copied.hasPrefix(words.title))
        for piece in [W.engineSummary, "Scout's own fix: \(W.engineFix)", "ENGINE-DETAIL exit 1",
                      "Log: .scout-logs/example.log", "Check: engine.review_pending"] {
            #expect(copied.contains(piece), "\(piece)")
        }
    }

    @Test func anEngineWarningKeepsItsRiskFilesAndReview() {
        let review = HealthSummary.Review(id: "privacy.script-raw-kb-read:scripts/a.py", fingerprint: "f1")
        let issue = W.issue(items: ["scripts/a.py"], risk: .high, review: review)
        let details = HealthCardDetails(card: .issue(issue, kind: "privacy.script-raw-kb-read"))
        let part = details.parts[0]
        #expect(part.risk == "High risk: it could send what it reads.")
        #expect(part.files == ["scripts/a.py"] && part.fix == W.engineFix)
        #expect(part.engineID == review.id && part.findingID == nil)
        #expect(details.review == review && details.findingID == nil)
        let words = HealthPlainWords.words(for: issue, kind: "privacy.script-raw-kb-read", context: W.context(group: .fix))
        // The risk is said only inside the details.
        #expect(!W.shown(words).localizedCaseInsensitiveContains("risk"))
        #expect(details.copyText(words: words).contains("High risk: it could send what it reads."))
        #expect(details.copyText(words: words).contains("Files:\nscripts/a.py"))
    }

    @Test func aKindTheAppNamedItselfIsNotShownAsTheEnginesId() {
        let named = HealthCardDetails(card: .issue(W.issue(), kind: "doctor.kb-lint"))
        #expect(named.parts[0].engineID == nil)
        let ranked = HealthCardDetails(card: .issue(W.issue(), kind: "protection.90742a4d3a52"))
        #expect(ranked.parts[0].engineID == "protection.90742a4d3a52")
        #expect(HealthCardDetails.riskLine(W.issue()) == nil)
        #expect(HealthCardDetails.riskLine(.init(id: "w", severity: .warning, source: .install, title: "t", risk: .medium))
                == "Medium risk.")
    }
}

/// Renders the card closed, in every group and for every kind of card.
@MainActor
@Suite("View smoke — Health cards", .serialized)
struct HealthCardViewSmokeTests {
    @Test func everyKindOfCardRenders() {
        let review = HealthSummary.Review(id: "privacy.script-raw-kb-read:scripts/a.py", fingerprint: "f1")
        let cards: [HealthPanelModel.Card] = [
            .finding(W.finding("auth.expired", "red")),
            .finding(W.finding("runs.paused", until: "2026-11-17T12:00:00Z")),
            .finding(W.finding("slot.stale:morning-briefing", since: "2026-11-16T10:30:00Z")),
            .finding(W.finding("something.new")),
            .issue(W.issue(items: ["scripts/a.py"], risk: .high, review: review), kind: "privacy.script-raw-kb-read"),
            .issue(W.issue(id: "warning.1"), kind: nil),
            .merged(.unrecorded, [.finding(W.finding("slot.fired_silent:morning-briefing")),
                                  .finding(W.finding("slot.fired_silent:dreaming-evening"))]),
        ]
        for group in HealthGroup.allCases {
            ViewHost.render(
                VStack {
                    ForEach(cards) { card in
                        HealthCardView(card: card, group: group, checkAgain: {}, setReviewed: { _, _ in nil })
                    }
                },
                size: CGSize(width: 800, height: 1400))
        }
    }
}
