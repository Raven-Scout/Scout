import Testing
import Foundation
@testable import Scout

@Suite("DoctorReport")
struct DoctorReportTests {
    @Test func parsesJsonFromDoctorDashJson() {
        let r = DoctorReport.parse(stdout: Data(#"{"severity": "yellow", "errors": [], "warnings": ["snapshot missing: x"]}"#.utf8),
                                   stderr: Data())
        #expect(r == DoctorReport(severity: .yellow, errors: [], warnings: ["snapshot missing: x"]))
    }

    /// Engines ≤ v0.11.x print `severity:` / `warning:` (and `note:`) lines to
    /// stdout but every `error:` line to **stderr** (`typer.echo(..., err=True)`)
    /// — the fixture splits the streams exactly the way the real engine does.
    @Test func parsesLegacyTextFromOlderEngines() {
        let stdout = "severity: red\nwarning: runner backup present: run-scout.sh.bak.1\nnote: vault is a git repo\n"
        let stderr = "error: launchd: com.scout.schedule-tick not registered\nerror: vault directory missing: /Users/alex/Scout\n"
        let r = DoctorReport.parse(stdout: Data(stdout.utf8), stderr: Data(stderr.utf8))
        #expect(r?.severity == .red)
        #expect(r?.errors == ["launchd: com.scout.schedule-tick not registered", "vault directory missing: /Users/alex/Scout"])
        #expect(r?.warnings == ["runner backup present: run-scout.sh.bak.1"])
    }

    @Test func garbageIsNil() {
        #expect(DoctorReport.parse(stdout: Data("Traceback…".utf8), stderr: Data()) == nil)
    }

    /// A traceback on stderr with no `severity:` line anywhere is still not a report.
    @Test func stderrAloneWithoutSeverityIsNil() {
        #expect(DoctorReport.parse(stdout: Data(), stderr: Data("error: something broke\n".utf8)) == nil)
    }

    // MARK: run_health (P3)

    private final class FixtureAnchor {}

    private static func sharedFixture() throws -> Data {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "doctor-run-health", withExtension: "json"))
        return try Data(contentsOf: url)
    }

    @Test func decodesRunHealthFromSharedFixture() throws {
        let r = DoctorReport.parse(stdout: try Self.sharedFixture(), stderr: Data())
        #expect(r?.severity == .yellow)                       // install severity is independent
        #expect(r?.runHealth?.severity == .red)
        #expect(r?.runHealth?.findings.first?.id == "auth.expired")
        #expect(r?.runHealth?.findings.count == 8)
        #expect(r?.runHealth?.findings.last?.id == "update.last")
        #expect(r?.runHealth?.findings.last?.severity == "note")
        #expect(r?.runHealth?.slots.count == 3)
        #expect(r?.runHealth?.slots.first?.lastFire == "2026-10-09T06:00:58Z")
        #expect(r?.runHealth?.slots[1].lastFire == "2026-10-07T14:00:00Z")
        #expect(r?.runHealth?.slots.last?.lastFire == "2026-10-06T18:30:58Z")
        // A Skip schedule the Mac slept through: its stale finding and its note carry the engine's cause.
        let causes = Dictionary(uniqueKeysWithValues: (r?.runHealth?.findings ?? []).map { ($0.id, $0.cause) })
        #expect(causes["slot.stale:dreaming-evening"] == "asleep_skip")
        #expect(causes["slot.asleep_skipped:dreaming-evening"] == "asleep_skip")
        #expect(causes["slot.stale:morning-briefing"] == .some(nil))
        #expect(causes["auth.expired"] == .some(nil))
        #expect(r?.runHealth?.lastOkAt == "2026-10-07T08:01:00Z")
        #expect(r?.runHealth?.evaluatedAt == "2026-10-11T12:00:00Z")
        #expect(r?.runHealth?.firstActionable?.id == "auth.expired")
        // The failing run's own error line and its log (#445).
        #expect(r?.runHealth?.firstActionable?.detail == "OAuth token has expired")
        #expect(r?.runHealth?.firstActionable?.log == "/Users/alex/Scout/.scout-logs/scout-2026-10-09_06-00.log")
        #expect(r?.runHealth?.firstActionable?.until == nil)
        #expect(r?.runHealth?.findings.last?.detail == nil)
        // Each finding's check, group and action (Health groups step 1); severity follows the group.
        let findings = r?.runHealth?.findings ?? []
        #expect(findings.map(\.group) == ["broken", "waiting", "fix", "guarded", "fyi", "fyi", "fyi", "fyi"])
        #expect(findings.map(\.severity) == ["red", "yellow", "yellow", "note", "note", "note", "note", "note"])
        #expect(findings.allSatisfy { $0.check == HealthPlainWords.kind($0.id) })
        #expect(findings.first?.action == HealthAction(kind: "sign_in"))
        #expect(findings.first { $0.id == "slot.stale:dreaming-evening" }?.action
                == HealthAction(kind: "edit_schedule", target: "dreaming-evening"))
        #expect(findings.first { $0.id == "engine.push_refused" }?.action == nil)
        // The run's engine branch waiting for review names the branch to review.
        #expect(findings.first { $0.id == "engine.review_pending" }?.action
                == HealthAction(kind: "review_engine_branch", target: "fix-typo"))
        // Only the engine says a refused push held words from the notes (its names or vault_content check).
        #expect(causes["engine.push_refused"] == "vault_words")
        // The doctor's own lines as items: a warning's id is its triage id.
        let items = try #require(r?.items)
        #expect(items.map(\.check) == ["privacy.blocked", "privacy.script-raw-kb-read", "install.runner_backup",
                                       "privacy.script-raw-kb-read.internal", "install.vault_edits"])
        #expect(items.map(\.group) == ["guarded", "waiting", "fyi", "fyi", "fyi"])
        #expect(items.map(\.source) == ["warning", "warning", "warning", "warning", "note"])
        // The doctor's note about vault edits upgrades keep offers the drift review.
        #expect(items[4].action == HealthAction(kind: "review_drift") && items[4].review == nil)
        #expect(r?.notes.count == 1 && r?.notes.first == items[4].text)
        #expect(items[2].review?.reviewedAt == RunLedgerTime.parse("2026-10-10T12:00:00Z"))
        #expect(items[0].review?.reviewable == false)
        // Nothing in the fixture is a line run health already reports (spec §4.6.1).
        #expect(items.allSatisfy { $0.coveredBy == nil })
        #expect(r?.openWarnings == r?.warnings)
        // Two KB-reading vault scripts that send nothing are ONE warning with both files (#505, UI audit R1).
        #expect(r?.warnings.count == 3)
        let group = try #require(r?.warningGroups.first)
        #expect(r?.warningGroups.count == 1)
        #expect(group.kind == "privacy.script-raw-kb-read.internal")
        #expect(group.items == ["scripts/link-check.py", "scripts/tag-audit.py"])
        #expect(r?.warnings.contains(group.summary) == true)
        // Every warning ranked by risk, the owner's reviewed one included (UI audit R13).
        let triage = try #require(r?.warningTriage)
        #expect(triage.map(\.risk) == [.high, .high, .medium, .low])
        // The privacy check's blocked-send count is about run protection: never reviewable (#717 review).
        #expect(triage[0].kind == "protection" && !triage[0].reviewable && triage[0].id.hasPrefix("protection."))
        #expect(triage[1].id == "privacy.script-raw-kb-read:scripts/weekly-digest.py" && triage[1].reviewable)
        #expect(triage[1].items == ["scripts/weekly-digest.py"] && triage[1].reviewedAt == nil)
        #expect(triage[1].reason == "it mentions a web or network call, so what it reads may leave the vault")
        #expect(triage[2].reviewedAt == RunLedgerTime.parse("2026-10-10T12:00:00Z"))
        #expect(r?.warnings.contains(triage[2].summary) == false)
        #expect(triage[3].id == group.kind && triage[3].summary == group.summary)
        #expect(triage.allSatisfy { $0.fingerprint.count == 16 })
        #expect(zip(triage, items).allSatisfy { $0.id == $1.id })
        let summary = HealthSummary(doctor: r)
        let install = summary.issues(.warning, from: .install)
        // By the engine's group: the script that could send waits for the owner, what the privacy
        // check stopped is guarded, and the scripts that send nothing are for information.
        #expect(install.map(\.title) == [
            "1 script in your Scout folder reads the knowledge base directly, without Scout's privacy labels",
            triage[0].summary,
            "2 scripts in your Scout folder read the knowledge base directly, but mention no way to send what they read",
        ])
        #expect(install.map(\.group) == [.waiting, .guarded, .fyi])
        #expect(install.map(\.check) == ["privacy.script-raw-kb-read", "privacy.blocked", "privacy.script-raw-kb-read.internal"])
        #expect(install.map(\.risk) == [.high, .high, .low])
        #expect(install[1].review == nil)   // no "Mark reviewed" on a run-protection warning
        #expect(install[0].review == HealthSummary.Review(id: triage[1].id, fingerprint: triage[1].fingerprint))
        #expect(summary.reviewed.map(\.title) == [
            "runner backup present: run-scout.sh.bak.1 (hand-edit detected on prior update)",
        ])
        #expect(summary.reviewed.first?.group == .fyi)
        // The reviewed one counts for nothing: without it there'd be four install warnings.
        #expect(summary.issues(.warning, from: .install).count == 3)
        // Counted: the expired sign-in (broken), the engine branch and the risky script (waiting), the
        // stale briefing (fix).
        #expect(summary.count(.broken) == 1 && summary.count(.waiting) == 2 && summary.count(.fix) == 1)
        // The doctor's note is an FYI card with the drift review's action.
        let note = try #require(summary.issues.first { $0.id == "note.0" })
        #expect(note.group == .fyi && note.action == HealthAction(kind: "review_drift"))
        // The stopped push and the privacy check's block are guarded; never counted in a headline.
        #expect(summary.count(.guarded) == 2)
        #expect(summary.headline.hasPrefix("Scout isn't working: "))
    }

    @Test func triageIsOptionalAndAnEntryItCantReadCostsOnlyThatEntry() throws {
        let old = DoctorReport.parse(stdout: Data(#"{"severity": "yellow", "errors": [], "warnings": ["w"]}"#.utf8), stderr: Data())
        #expect(old?.warningTriage == [])
        let json = #"""
        {"severity": "yellow", "errors": [], "warnings": ["a", "b"], "warning_triage": [
          {"id": "warning.1", "kind": "install", "risk": "purple", "reason": null, "summary": "a", "items": [],
           "fingerprint": "0123456789abcdef", "reviewed_at": null},
          {"id": 7, "summary": "b"}
        ]}
        """#
        let r = try #require(DoctorReport.parse(stdout: Data(json.utf8), stderr: Data()))
        #expect(r.warnings == ["a", "b"])
        #expect(r.warningTriage.map(\.id) == ["warning.1"])
        #expect(r.warningTriage.first?.risk == .medium)   // a risk this build doesn't know is shown, not buried
        #expect(r.warningTriage.first?.reviewable == false)   // a missing `reviewable` never offers a review
    }

    @Test func warningGroupsAreOptionalAndNeverCostTheReport() throws {
        let old = DoctorReport.parse(stdout: Data(#"{"severity": "yellow", "errors": [], "warnings": ["w"]}"#.utf8), stderr: Data())
        #expect(old?.warningGroups == [])
        let odd = #"{"severity": "yellow", "errors": [], "warnings": ["w"], "warning_groups": {"x": 1}}"#
        let r = try #require(DoctorReport.parse(stdout: Data(odd.utf8), stderr: Data()))
        #expect(r.warnings == ["w"] && r.warningGroups == [])
    }

    @Test func decodesAFindingFromAnEngineOlderThanItsErrorLine() {
        let json = #"""
        {"severity": "green", "errors": [], "warnings": [], "run_health": {"severity": "yellow",
         "evaluated_at": "2026-10-11T12:00:00Z", "last_ok_at": null, "slots": [],
         "findings": [{"id": "runs.failing", "severity": "yellow", "since": null, "summary": "s", "fix": "f", "source": "ledger"}]}}
        """#
        let f = DoctorReport.parse(stdout: Data(json.utf8), stderr: Data())?.runHealth?.firstActionable
        #expect(f?.id == "runs.failing")
        #expect(f?.detail == nil && f?.log == nil && f?.until == nil)
    }

    @Test func decodesWithoutRunHealth() {
        let r = DoctorReport.parse(stdout: Data(#"{"severity": "green", "errors": [], "warnings": []}"#.utf8), stderr: Data())
        #expect(r?.severity == .green)
        #expect(r?.runHealth == nil)
    }

    @Test func legacyTextHasNoRunHealth() {
        let r = DoctorReport.parse(stdout: Data("severity: yellow\nwarning: w\n".utf8), stderr: Data())
        #expect(r?.severity == .yellow)
        #expect(r?.runHealth == nil)
    }

    /// A future engine may send a severity this app has never heard of; that must
    /// cost only the run-health block, never the whole install report.
    @Test func unknownRunHealthSeverityKeepsInstallHealth() {
        let json = #"{"severity": "red", "errors": ["e"], "warnings": [], "run_health": {"severity": "purple", "evaluated_at": "x", "last_ok_at": null, "findings": [], "slots": []}}"#
        let r = DoctorReport.parse(stdout: Data(json.utf8), stderr: Data())
        #expect(r?.severity == .red)
        #expect(r?.errors == ["e"])
        #expect(r?.runHealth == nil)
    }

    /// A run_health whose shape changed (an object where an array belongs) costs
    /// only the run-health block; the install report decodes as before.
    @Test func structurallyBrokenRunHealthKeepsInstallHealth() {
        let json = #"{"severity": "yellow", "errors": [], "warnings": ["w"], "run_health": {"severity": "red", "evaluated_at": "2026-10-11T12:00:00Z", "last_ok_at": null, "findings": {}, "slots": []}}"#
        let r = DoctorReport.parse(stdout: Data(json.utf8), stderr: Data())
        #expect(r?.severity == .yellow)
        #expect(r?.errors == [])
        #expect(r?.warnings == ["w"])
        #expect(r?.runHealth == nil)
    }

    @Test func unknownKeysAndNullsAreTolerated() {
        let json = #"{"severity": "green", "errors": [], "warnings": [], "future": 1, "run_health": {"severity": "green", "evaluated_at": "2026-10-11T12:00:00Z", "last_ok_at": null, "new_key": {}, "findings": [{"id": "n", "severity": "note", "since": null, "summary": "s", "fix": "f", "source": "x", "extra": 1}], "slots": [{"key": "k", "type": "t", "last_fire": null, "last_outcome": null}]}}"#
        let r = DoctorReport.parse(stdout: Data(json.utf8), stderr: Data())
        #expect(r?.runHealth?.severity == .green)
        #expect(r?.runHealth?.lastOkAt == nil)
        #expect(r?.runHealth?.slots.first?.lastFire == nil)
        #expect(r?.runHealth?.firstActionable == nil)   // a note is never actionable
    }

    // MARK: Health groups step 1: items, and each finding's check, group and action

    @Test func decodesItemsAndEachFindingsGroupAndAction() throws {
        let json = #"""
        {"severity": "yellow", "errors": [], "warnings": ["w"], "notes": ["n"],
         "run_health": {"severity": "yellow", "evaluated_at": "2026-10-11T12:00:00Z", "last_ok_at": null, "slots": [],
           "findings": [{"id": "delegate.inbox_waiting:alex", "severity": "yellow", "since": null, "summary": "s", "fix": "",
                         "source": "x", "check": "delegate.inbox_waiting", "group": "waiting",
                         "action": {"kind": "review_inbox", "target": "alex"}}]},
         "items": [
           {"id": "warning.w", "check": "install.runner_backup", "group": "fix", "severity": "warning",
            "action": {"kind": "check_again", "target": null}, "text": "w", "items": ["a.sh"], "source": "warning",
            "review": {"reviewable": true, "fingerprint": "0123456789abcdef", "reviewed_at": "2026-10-10T12:00:00Z"}},
           {"id": "note.0", "check": null, "group": "fyi", "severity": "note", "action": null, "text": "n", "items": [],
            "source": "note", "review": null},
           {"id": 7, "text": "unreadable"}
         ]}
        """#
        let r = try #require(DoctorReport.parse(stdout: Data(json.utf8), stderr: Data()))
        let f = try #require(r.runHealth?.findings.first)
        #expect(f.check == "delegate.inbox_waiting" && f.group == "waiting")
        #expect(f.action == HealthAction(kind: "review_inbox", target: "alex"))
        let items = try #require(r.items)
        #expect(items.count == 2)   // an item it can't read costs only that item
        #expect(items[0].check == "install.runner_backup" && items[0].group == "fix" && items[0].items == ["a.sh"])
        #expect(items[0].action == HealthAction(kind: "check_again"))
        #expect(items[0].review?.reviewable == true && items[0].review?.fingerprint == "0123456789abcdef")
        #expect(items[0].review?.reviewedAt == RunLedgerTime.parse("2026-10-10T12:00:00Z"))
        #expect(items[1].source == "note" && items[1].action == nil && items[1].review == nil)
    }

    @Test func anOlderEngineSendsNoItemsGroupsOrActions() throws {
        let json = #"{"severity": "yellow", "errors": [], "warnings": ["w"], "run_health": {"severity": "yellow", "evaluated_at": "x", "last_ok_at": null, "slots": [], "findings": [{"id": "runs.failed_today", "severity": "yellow", "since": null, "summary": "s", "fix": "", "source": "x"}]}}"#
        let r = try #require(DoctorReport.parse(stdout: Data(json.utf8), stderr: Data()))
        #expect(r.items == nil)
        let f = try #require(r.runHealth?.findings.first)
        #expect(f.check == nil && f.group == nil && f.action == nil)
        // A new field of the wrong shape costs only that field.
        let odd = #"{"severity": "yellow", "errors": [], "warnings": [], "items": "x", "run_health": {"severity": "yellow", "evaluated_at": "x", "last_ok_at": null, "slots": [], "findings": [{"id": "a", "severity": "yellow", "since": null, "summary": "s", "fix": "", "source": "x", "group": 3, "action": {"target": "t"}}]}}"#
        let o = try #require(DoctorReport.parse(stdout: Data(odd.utf8), stderr: Data()))
        #expect(o.items == nil)
        #expect(o.runHealth?.findings.first?.group == nil && o.runHealth?.findings.first?.action == nil)
    }
}
