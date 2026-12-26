import Foundation
import SwiftUI
import Testing
@testable import Scout

@MainActor
@Suite("Change cards and detail", .serialized)
struct ChangeDetailTests {
    private static let undoID = "chg-000000000001"    // testing, not governance, not rolled back
    private static let wrongID = "chg-000000000000"   // has a verdict, not marked wrong
    private static let oldID = "chg-000000000006"     // done and already marked wrong

    /// The changes fixture with `verified` set, and some rows shown rolled back.
    private func changesJSON(verified: Bool, rolledBack: [String: String] = [:]) throws -> String {
        var object = try #require(JSONSerialization.jsonObject(with: ChangesContractTests.data("changes")) as? [String: Any])
        object["verified"] = verified
        var rows = try #require(object["changes"] as? [[String: Any]])
        for index in rows.indices {
            guard let id = rows[index]["id"] as? String, let by = rolledBack[id],
                  var test = rows[index]["test"] as? [String: Any] else { continue }
            test["rolled_back_by"] = by
            rows[index]["test"] = test
        }
        object["changes"] = rows
        return String(decoding: try JSONSerialization.data(withJSONObject: object), as: UTF8.self)
    }

    private final class Box: @unchecked Sendable {
        var changes: String
        init(_ changes: String) { self.changes = changes }
    }

    /// Holds an engine answer until the test lets it go.
    private actor Gate {
        private var open = false
        private var waiters: [CheckedContinuation<Void, Never>] = []
        func wait() async { if open { return }; await withCheckedContinuation { waiters.append($0) } }
        func release() { open = true; waiters.forEach { $0.resume() }; waiters = [] }
    }

    private struct Rig {
        let runner: RuleBasedRunner
        let service: ChangesService
        let decisions: ChangesDecisions
        let box: Box
    }

    /// A loaded service and a decisions object on one runner. `box.changes` is what the next refresh reads.
    private func rig(verified: Bool = true, undoStderr: String = "", undoExit: Int32 = 0, gate: Gate? = nil, diff: String = "--- a/x\n+++ b/x\n-old\n+new\n") async throws -> Rig {
        let runner = RuleBasedRunner()
        let box = Box(try changesJSON(verified: verified))
        func fixture(_ name: String) throws -> String { String(decoding: try ChangesContractTests.data(name), as: UTF8.self) }
        LoadedChangesService.oldEngine(runner)
        runner.on(tool: "scoutctl", prefix: ["changes", "digest"], stdout: try fixture("changes-digest"))
        runner.on({ url, args in url.lastPathComponent == "scoutctl" && args.prefix(2) == ["changes", "--json"] }) { _, _, _ in
            ProcessResult(exitCode: 0, stdout: Data(box.changes.utf8), stderr: Data())
        }
        runner.on(tool: "scoutctl", prefix: ["engagement", "--json"], stdout: try fixture("engagement"))
        runner.on({ url, args in url.lastPathComponent == "scoutctl" && args.prefix(2) == ["changes", "undo"] }) { _, _, _ in
            if let gate { await gate.wait() }
            return ProcessResult(exitCode: undoExit, stdout: Data(), stderr: Data(undoStderr.utf8))
        }
        runner.on(tool: "scoutctl", prefix: ["changes", "wrong"])
        runner.on({ url, args in url.lastPathComponent == "scoutctl" && args.prefix(2) == ["changes", "diff"] }) { _, _, _ in
            if let gate { await gate.wait() }
            return ProcessResult(exitCode: 0, stdout: Data(diff.utf8), stderr: Data())
        }
        let exe = URL(fileURLWithPath: "/usr/bin/scoutctl")
        let service = ChangesService(
            scoutctl: { exe }, runner: runner,
            logsDirectory: URL(fileURLWithPath: "/tmp/none-\(UUID().uuidString)"),
            pendingDirectory: URL(fileURLWithPath: "/tmp/none-\(UUID().uuidString)"), fileEvents: NoopFS())
        await service.refresh()
        return Rig(runner: runner, service: service, decisions: ChangesDecisions(runner: runner, scoutctl: { exe }), box: box)
    }

    private func refreshCount(_ runner: RuleBasedRunner) -> Int {
        runner.calls(to: "scoutctl").filter { $0.prefix(2) == ["changes", "--json"] }.count
    }

    private func changeRow(_ id: String, in service: ChangesService) throws -> ChangeRow {
        try #require(service.snapshot?.changes.changes.first { $0.id == id })
    }

    // MARK: - Pure model

    @Test func overlapLine() {
        #expect(DetailModel.overlapLine(ChangeTest(overlap: ["a", "b"])) == "2 changes landed in this window; the effect is shared")
        #expect(DetailModel.overlapLine(ChangeTest(overlap: ["a"])) == "1 change landed in this window; the effect is shared")
        #expect(DetailModel.overlapLine(ChangeTest()) == nil)
    }

    @Test func aGuessedReasonReadsTheSameAsARecordedOne() {
        let guessed = ChangeWhy(type: "pattern", ref: "pattern-288", gloss: "A mistake that kept recurring", inferred: true)
        let known = ChangeWhy(type: "pattern", ref: "pattern-288", gloss: "A mistake that kept recurring", inferred: false)
        #expect(DetailModel.gloss(guessed) == "A mistake that kept recurring")
        #expect(DetailModel.gloss(known) == "A mistake that kept recurring")
    }

    @Test func anEmptyGlossIsLeftOutNeverReplacedByTheReference() {
        let why = ChangeWhy(type: "pattern", ref: "pattern-288", gloss: "  ", inferred: true)
        #expect(DetailModel.gloss(why) == nil)
        #expect(DetailModel.gloss(ChangeWhy()) == nil)
    }

    @Test func aPillOnlyForHelpedHarmfulOrUndone() {
        #expect(VerdictMark.of(ChangeTest(state: "done", verdict: "helped")) == .helped)
        #expect(VerdictMark.of(ChangeTest(state: "done", verdict: "hurt")) == .harmful)
        #expect(VerdictMark.of(ChangeTest(state: "done", verdict: "no clear effect", suspect: true)) == .harmful)
        #expect(VerdictMark.of(ChangeTest(state: "done", verdict: "rolled back")) == .undone)
        // Undone wins: there is nothing left to act on.
        #expect(VerdictMark.of(ChangeTest(state: "done", verdict: "hurt", suspect: true, rolledBackBy: "chg-000000000009")) == .undone)
        // Everything else has no pill at all.
        #expect(VerdictMark.of(ChangeTest(state: "done", verdict: "no clear effect")) == nil)
        #expect(VerdictMark.of(ChangeTest(state: "done", verdict: "can't tell")) == nil)
        #expect(VerdictMark.of(ChangeTest(state: "testing")) == nil)
        #expect(VerdictMark.of(ChangeTest()) == nil)
        #expect(VerdictPill.spokenLabel(ChangeTest(state: "testing")) == nil)
        #expect(VerdictPill.spokenLabel(ChangeTest(state: "done", verdict: "helped")) == "Verdict: Helped")
        #expect(VerdictMark.allCases.map(\.words) == ["Helped", "Looks harmful", "Undone"])
        #expect(VerdictMark.allCases.map { String(describing: $0.tone) } == ["ok", "err", "neutral"])
    }

    // MARK: - The list

    @Test func cardsRunNewestFirst() async throws {
        let service = try await LoadedChangesService.make()
        let rows = ChangeCard.newestFirst(try #require(service.snapshot).changes.changes)
        #expect(rows.map(\.ts) == rows.map(\.ts).sorted(by: >))
        #expect(rows.first?.summary == "A rollback change")
        #expect(rows.last?.summary == "A wishlist-done change")
    }

    // MARK: - Links

    private static func tempVault(_ files: [String]) throws -> URL {
        let vault = FileManager.default.temporaryDirectory.appendingPathComponent("ChangeDetailVault-\(UUID().uuidString)")
        for rel in files {
            let url = vault.appendingPathComponent(rel)
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try "x".write(to: url, atomically: true, encoding: .utf8)
        }
        return vault
    }

    /// Layout v2: the mistake audit is one of Scout's records, outside the knowledge base, so the Knowledge
    /// Base tab can't show it. It opens with the system.
    @Test func patternLinkOpensTheMistakeAuditFileOnLayoutV2() throws {
        let vault = try Self.tempVault(["scout/records/scout-mistake-audit.md"])
        defer { try? FileManager.default.removeItem(at: vault) }
        let why = ChangeWhy(type: "pattern", ref: "pattern-288", gloss: "g", inferred: false)
        let links = DetailModel.links(for: why, vault: vault)
        #expect(links.count == 1)
        guard case .file(let label, let url) = try #require(links.first) else {
            Issue.record("expected a file link"); return
        }
        #expect(label == "Open the mistake audit")
        #expect(url.path == vault.resolvingSymlinksInPath().path + "/scout/records/scout-mistake-audit.md")
        var note: String?, opened: URL?
        links[0].perform(openNote: { note = $0 }, openFile: { opened = $0 })
        #expect(note == nil && opened == url)
    }

    /// Layout v1: the audit is a knowledge-base note, opened in the Knowledge Base tab.
    @Test func patternLinkOpensTheMistakeAuditNoteOnLayoutV1() throws {
        let vault = try Self.tempVault(["knowledge-base/scout-mistake-audit.md"])
        defer { try? FileManager.default.removeItem(at: vault) }
        let why = ChangeWhy(type: "pattern", ref: "pattern-288", gloss: "g", inferred: false)
        let links = DetailModel.links(for: why, vault: vault)
        #expect(links == [.note(label: "Open the mistake audit", path: "knowledge-base/scout-mistake-audit.md")])

        let state = AppState(configuration: .testing(scoutDirectory: vault))
        var opened: URL?
        links[0].perform(openNote: { state.requestOpenKBNote($0) }, openFile: { opened = $0 })
        #expect(state.pendingKBNote == "knowledge-base/scout-mistake-audit.md")
        #expect(opened == nil)
    }

    @Test func patternLinkIsLeftOutWhenTheAuditIsNotThere() throws {
        let vault = try Self.tempVault(["outside.md"])
        defer { try? FileManager.default.removeItem(at: vault) }
        // A link out of the records folder is not the audit.
        try FileManager.default.createDirectory(at: vault.appendingPathComponent("scout/records"), withIntermediateDirectories: true)
        try FileManager.default.createSymbolicLink(
            at: vault.appendingPathComponent("scout/records/scout-mistake-audit.md"),
            withDestinationURL: vault.appendingPathComponent("outside.md"))
        let why = ChangeWhy(type: "pattern", ref: "pattern-288", gloss: "g", inferred: false)
        #expect(DetailModel.links(for: why, vault: vault).isEmpty)
        #expect(DetailModel.links(for: why, vault: nil).isEmpty)
    }

    @Test func wishlistLinkAlsoFindsALayoutV1Entry() throws {
        let vault = try Self.tempVault(["docs/wishlist/red-carry.md"])
        defer { try? FileManager.default.removeItem(at: vault) }
        let url = try #require(DetailModel.wishlistURL(slug: "red-carry", vault: vault))
        #expect(url.path == vault.resolvingSymlinksInPath().path + "/docs/wishlist/red-carry.md")
        #expect(DetailModel.wishlistURL(slug: "missing", vault: vault) == nil)
    }

    @Test func wishlistLinkOnlyForAWellFormedSlugInsideTheVault() throws {
        let vault = FileManager.default.temporaryDirectory.appendingPathComponent("ChangeDetailVault-\(UUID().uuidString)")
        let wishlist = vault.appendingPathComponent("scout/records/wishlist")
        try FileManager.default.createDirectory(at: wishlist, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: vault) }
        try "x".write(to: wishlist.appendingPathComponent("red-carry.md"), atomically: true, encoding: .utf8)
        // A real file outside the wishlist folder, and a link inside it that points there.
        try "secret".write(to: vault.appendingPathComponent("outside.md"), atomically: true, encoding: .utf8)
        try FileManager.default.createSymbolicLink(
            at: wishlist.appendingPathComponent("escape.md"), withDestinationURL: vault.appendingPathComponent("outside.md"))

        func why(_ ref: String) -> ChangeWhy { ChangeWhy(type: "wishlist", ref: ref, gloss: "g", inferred: false) }
        let good = DetailModel.links(for: why("red-carry"), vault: vault)
        #expect(good.count == 1)
        if case .file(_, let url) = try #require(good.first) {
            #expect(url.lastPathComponent == "red-carry.md")
            #expect(url.resolvingSymlinksInPath().path.hasPrefix(vault.resolvingSymlinksInPath().path + "/scout/records/wishlist/"))
        } else {
            Issue.record("expected a file link")
        }
        for bad in ["../outside", "red-carry\n", "Red-Carry", "-red", "", "a/b", "red carry", "escape", "missing",
                    String(repeating: "a", count: 82)] {
            #expect(DetailModel.links(for: why(bad), vault: vault).isEmpty, "\(bad.debugDescription)")
        }
        #expect(DetailModel.links(for: why("red-carry"), vault: nil).isEmpty)
        #expect(DetailModel.links(for: ChangeWhy(type: "owner-ask", ref: "red-carry", gloss: "g", inferred: false), vault: vault).isEmpty)
        #expect(DetailModel.isWishlistSlug(String(repeating: "a", count: 81)))
    }

    // MARK: - Decisions

    @Test func undoAsksThenSendsTheID() async throws {
        let r = try await rig()
        let model = ChangeDetailModel()
        let row = try changeRow(Self.undoID, in: r.service)
        model.askToUndo(row, verified: true, pending: r.decisions.pendingUndos)
        #expect(model.confirmingUndoID == Self.undoID)
        // Asking sent nothing.
        #expect(r.runner.calls(to: "scoutctl").filter { $0.prefix(2) == ["changes", "undo"] }.isEmpty)

        let id = model.confirmUndo(presented: try #require(model.confirmingUndoID))
        await model.performUndo(id: id, decisions: r.decisions, service: r.service)
        let undos = r.runner.calls(to: "scoutctl").filter { $0.prefix(2) == ["changes", "undo"] }
        #expect(undos == [["changes", "undo", Self.undoID, "--surface", "app"]])
        // The service is refreshed once after the decision, which is why this isn't `calls.last`.
        #expect(refreshCount(r.runner) == 2)   // the first load, then the one after the decision
        #expect(model.confirmingUndoID == nil)
    }

    /// I6: SwiftUI may reset the dialog's binding (clearing `confirmingUndoID`) before the Undo action runs.
    /// The id the dialog was presented with still reaches the engine.
    @Test func theUndoReachesTheEngineEvenWhenTheDialogClearedItsBindingFirst() async throws {
        let r = try await rig()
        let model = ChangeDetailModel()
        model.askToUndo(try changeRow(Self.undoID, in: r.service), verified: true, pending: r.decisions.pendingUndos)
        let presented = try #require(model.confirmingUndoID)   // what `presenting:` captured
        model.cancelUndo()                                    // the binding's setter ran first
        #expect(model.confirmingUndoID == nil)
        let id = model.confirmUndo(presented: presented)
        await model.performUndo(id: id, decisions: r.decisions, service: r.service)
        #expect(r.runner.calls(to: "scoutctl").filter { $0.prefix(2) == ["changes", "undo"] }
                == [["changes", "undo", Self.undoID, "--surface", "app"]])
        #expect(r.decisions.pendingUndos == [Self.undoID])
    }

    @Test func cancellingTheQuestionSendsNothing() async throws {
        let r = try await rig()
        let model = ChangeDetailModel()
        model.askToUndo(try changeRow(Self.undoID, in: r.service), verified: true, pending: r.decisions.pendingUndos)
        model.cancelUndo()
        #expect(model.confirmingUndoID == nil)
        #expect(r.runner.calls(to: "scoutctl").filter { $0.prefix(2) == ["changes", "undo"] }.isEmpty)
    }

    @Test func undoIsOffUnlessTheHistoryIsVerified() async throws {
        let r = try await rig(verified: false)
        let model = ChangeDetailModel()
        let row = try changeRow(Self.undoID, in: r.service)
        #expect(!model.canUndo(row, verified: false, pending: r.decisions.pendingUndos))
        model.askToUndo(row, verified: false, pending: r.decisions.pendingUndos)
        #expect(model.confirmingUndoID == nil)
    }

    @Test func undoIsQueuedNotDoneAndStaysOffUntilTheRowShowsRolledBack() async throws {
        let r = try await rig()
        let model = ChangeDetailModel()
        let before = try changeRow(Self.undoID, in: r.service)
        #expect(model.canUndo(before, verified: true, pending: r.decisions.pendingUndos))
        model.askToUndo(before, verified: true, pending: r.decisions.pendingUndos)
        await model.performUndo(id: model.confirmUndo(presented: try #require(model.confirmingUndoID)), decisions: r.decisions, service: r.service)

        #expect(model.message == "Undo queued: the next dreaming run takes back the lines this change made.")
        #expect(!(model.message ?? "").lowercased().contains("undone"))
        #expect(r.decisions.pendingUndos == [Self.undoID])
        // The refresh found the row unchanged, so Undo stays off and the detail says it is queued.
        let after = try changeRow(Self.undoID, in: r.service)
        #expect(!model.canUndo(after, verified: true, pending: r.decisions.pendingUndos))
        let status = DetailModel.rollbackStatus(after, in: try #require(r.service.snapshot).changes.changes, pending: true)
        #expect(status == DetailModel.undoQueuedMessage)

        // A later refresh shows the row rolled back: the pending mark clears and the status reads the outcome.
        r.box.changes = try changesJSON(verified: true, rolledBack: [Self.undoID: "chg-000000000004"])
        await r.service.refresh()
        r.decisions.reconcilePendingUndos(with: r.service)
        #expect(r.decisions.pendingUndos.isEmpty)
        let rolled = try changeRow(Self.undoID, in: r.service)
        #expect(!model.canUndo(rolled, verified: true, pending: r.decisions.pendingUndos))   // ChangeActions: already reverted
        #expect(DetailModel.rollbackStatus(rolled, in: try #require(r.service.snapshot).changes.changes, pending: false)
                == "Rolled back by \u{201C}A rollback change\u{201D}.")
    }

    @Test func aRefusedUndoShowsTheEnginesWordsAndStaysAvailable() async throws {
        let r = try await rig(undoStderr: "scoutctl changes undo: a scheduled run may not make it\n", undoExit: 2)
        let model = ChangeDetailModel()
        let row = try changeRow(Self.undoID, in: r.service)
        model.askToUndo(row, verified: true, pending: r.decisions.pendingUndos)
        await model.performUndo(id: model.confirmUndo(presented: try #require(model.confirmingUndoID)), decisions: r.decisions, service: r.service)
        #expect(model.message == "Scout is running right now. Try again when the run finishes.")
        #expect(r.decisions.pendingUndos.isEmpty)
        #expect(model.canUndo(row, verified: true, pending: r.decisions.pendingUndos))
        #expect(refreshCount(r.runner) == 1)   // nothing changed, nothing re-read
    }

    @Test func markingWrongSendsTheIDAndRefreshesOnce() async throws {
        let r = try await rig()
        let model = ChangeDetailModel()
        let row = try changeRow(Self.wrongID, in: r.service)
        #expect(model.canMarkWrong(row))
        await model.markWrong(row, decisions: r.decisions, service: r.service)
        #expect(r.runner.calls(to: "scoutctl").filter { $0.prefix(2) == ["changes", "wrong"] }
                == [["changes", "wrong", Self.wrongID, "--surface", "app"]])
        #expect(refreshCount(r.runner) == 2)
        #expect(model.message == "Noted: this verdict is marked wrong.")
        // Already marked wrong, or no verdict yet: the button is off.
        #expect(!model.canMarkWrong(try changeRow(Self.oldID, in: r.service)))
        #expect(!model.canMarkWrong(try changeRow(Self.undoID, in: r.service)))
    }

    @Test func theDiffLoadsOnlyOnDemand() async throws {
        let r = try await rig()
        let model = ChangeDetailModel()
        #expect(model.diff == .idle)
        #expect(r.runner.calls(to: "scoutctl").filter { $0.prefix(2) == ["changes", "diff"] }.isEmpty)
        #expect(model.edit == nil)
        await model.loadDiff(for: try changeRow(Self.undoID, in: r.service), decisions: r.decisions)
        #expect(model.diff == .loaded("--- a/x\n+++ b/x\n-old\n+new\n"))
        // The same text, read as counts and marked lines for the sentence and "Technical details".
        let edit = try #require(model.edit)
        #expect(edit.files.map(\.path) == ["x"])
        #expect(edit.added == 1 && edit.removed == 1)
        #expect(r.runner.calls(to: "scoutctl").filter { $0.prefix(2) == ["changes", "diff"] }
                == [["changes", "diff", Self.undoID]])
        // A different change starts clean.
        model.open("chg-000000000002")
        #expect(model.diff == .idle)
        #expect(model.edit == nil)
    }

    @Test func theModelSaysWhichChangeItsDiffBelongsTo() async throws {
        let r = try await rig()
        let model = ChangeDetailModel()
        #expect(!model.isShowing(Self.undoID))
        model.open(Self.undoID)
        await model.loadDiff(for: try changeRow(Self.undoID, in: r.service), decisions: r.decisions)
        #expect(model.isShowing(Self.undoID))
        #expect(model.edit != nil)
        // The model outlives the sheet: until the next change is opened, what it holds is not that change's.
        #expect(!model.isShowing("chg-000000000002"))
        model.open("chg-000000000002")
        #expect(model.isShowing("chg-000000000002"))
        #expect(model.edit == nil)
    }

    @Test func aChangeWithNoDiffHasNoEdit() async throws {
        let r = try await rig(diff: "\n")
        let model = ChangeDetailModel()
        await model.loadDiff(for: try changeRow(Self.undoID, in: r.service), decisions: r.decisions)
        #expect(model.diff == .loaded(""))
        #expect(model.edit == nil)
    }

    // MARK: - Fix round 1

    @Test func aQueuedUndoSurvivesTheDetailModelAndTheTab() async throws {
        let r = try await rig()
        let first = ChangeDetailModel()
        let row = try changeRow(Self.undoID, in: r.service)
        first.askToUndo(row, verified: true, pending: r.decisions.pendingUndos)
        await first.performUndo(id: first.confirmUndo(presented: try #require(first.confirmingUndoID)), decisions: r.decisions, service: r.service)
        // The tab is left and reopened: a fresh model over the same decisions still has Undo off.
        let second = ChangeDetailModel()
        #expect(!second.canUndo(row, verified: true, pending: r.decisions.pendingUndos))
        second.askToUndo(row, verified: true, pending: r.decisions.pendingUndos)
        #expect(second.confirmingUndoID == nil)
    }

    @Test func aDiffThatArrivesAfterSwitchingChangeIsDropped() async throws {
        let gate = Gate()
        let r = try await rig(gate: gate)
        let model = ChangeDetailModel()
        model.open(Self.undoID)
        let a = try changeRow(Self.undoID, in: r.service)
        let load = Task { await model.loadDiff(for: a, decisions: r.decisions) }
        while model.diff != .loading { await Task.yield() }
        model.open(Self.wrongID)   // the owner moved on before the engine answered
        await gate.release()
        await load.value
        #expect(model.diff == .idle)
    }

    @Test func aMessageThatArrivesAfterSwitchingChangeIsDropped() async throws {
        let gate = Gate()
        let r = try await rig(gate: gate)
        let model = ChangeDetailModel()
        model.open(Self.undoID)
        let a = try changeRow(Self.undoID, in: r.service)
        model.askToUndo(a, verified: true, pending: r.decisions.pendingUndos)
        let id = model.confirmUndo(presented: try #require(model.confirmingUndoID))
        let run = Task { await model.performUndo(id: id, decisions: r.decisions, service: r.service) }
        while !model.busy { await Task.yield() }
        model.open(Self.wrongID)
        await gate.release()
        await run.value
        #expect(model.message == nil)
        #expect(r.decisions.pendingUndos == [Self.undoID])   // the decision itself is still remembered
    }

    // MARK: - What is on screen

    @Test func noBareIDsInTheDetail() async throws {
        let r = try await rig()
        let snapshot = try #require(r.service.snapshot)
        for row in snapshot.changes.changes {
            let view = ChangeDetailView(changeID: row.id, vaultDirectory: nil, model: ChangeDetailModel(),
                                        decisions: r.decisions, service: r.service,
                                        openNote: { _ in }, openFile: { _ in }, onClose: {})
            let nodes = await AccessibilityTree.nodes(of: view.frame(width: 700, height: 900), size: CGSize(width: 700, height: 900))
            let shown = nodes.flatMap { [$0.label, $0.value] }.filter { !$0.isEmpty }
            for text in shown {
                #expect(text.range(of: #"^chg-[0-9a-f]{12}$"#, options: .regularExpression) == nil, "bare id: \(text)")
                #expect(!text.contains("chg-"), "id in: \(text)")
                #expect(!text.contains("pattern-"), "reference in: \(text)")
                // The files a change touched are said in plain words, never as paths or file names.
                for raw in [".md", ".py", ".sh", "scripts/", "knowledge-base/", "docs/"] {
                    #expect(!text.contains(raw), "a file name in: \(text)")
                }
                #expect(!text.contains("Not enough days measured"), "the empty line is back: \(text)")
            }
            #expect(shown.contains { $0.contains(row.summary) }, "summary missing for \(row.summary)")
            let text = shown.joined(separator: "\n")
            #expect(text.contains(ChangeDescription.kindLine(row)), "no kind line for \(row.summary): \(text)")
            // The raw edit stays behind a closed section, and nothing asked the engine for it.
            #expect(text.contains(EditDetailsView.title), "no technical details for \(row.summary)")
            #expect(!text.contains(EditDetailsView.caption))
            // A decision is offered only when it applies to this change.
            if ChangeDescription.offersUndo(row) {
                #expect(text.contains("Undo"), "no Undo on \(row.summary)")
            } else {
                #expect(!nodes.contains { $0.label == "Undo" }, "Undo on \(row.summary)")
            }
            #expect(text.contains(ChangeDetailView.disputeLabel) == ChangeDescription.canDispute(row),
                    "dispute on \(row.summary)")
            #expect(text.contains("Close"))
        }
        #expect(r.runner.calls(to: "scoutctl").filter { $0.prefix(2) == ["changes", "diff"] }.isEmpty)
    }

    @Test func anUpdateSaysWhatItIsAndOffersNoDecision() async throws {
        let r = try await rig()
        let row = try #require(r.service.snapshot?.changes.changes.first { $0.kind == "upgrade" })
        let view = ChangeDetailView(changeID: row.id, vaultDirectory: nil, model: ChangeDetailModel(),
                                    decisions: r.decisions, service: r.service,
                                    openNote: { _ in }, openFile: { _ in }, onClose: {})
        let nodes = await AccessibilityTree.nodes(of: view.frame(width: 700, height: 900), size: CGSize(width: 700, height: 900))
        let text = nodes.flatMap { [$0.label, $0.value] }.filter { !$0.isEmpty }.joined(separator: "\n")
        #expect(text.contains("An update of Scout itself."), "\(text)")
        #expect(text.contains("Updates aren't put on trial, and can't be undone from here."), "\(text)")
        #expect(text.contains("Changed 1 file: the script \u{201C}Upgrade\u{201D}."), "\(text)")
        #expect(!nodes.contains { $0.label == "Undo" }, "\(text)")
        #expect(!text.contains(ChangeDetailView.disputeLabel), "\(text)")
        #expect(!text.contains("Not enough days measured"), "\(text)")
    }

    @Test func aChangeThatIsGoneSaysSoAndOffersOnlyClose() async throws {
        let r = try await rig()
        let view = ChangeDetailView(changeID: "chg-00000000ffff", vaultDirectory: nil, model: ChangeDetailModel(),
                                    decisions: r.decisions, service: r.service,
                                    openNote: { _ in }, openFile: { _ in }, onClose: {})
        let nodes = await AccessibilityTree.nodes(of: view.frame(width: 700, height: 900), size: CGSize(width: 700, height: 900))
        let text = nodes.flatMap { [$0.label, $0.value] }.filter { !$0.isEmpty }.joined(separator: "\n")
        #expect(text.contains(ChangeDetailView.missingMessage), "\(text)")
        #expect(text.contains("Close"))
        #expect(!text.contains("Undo") && !text.contains(ChangeDetailView.disputeLabel) && !text.contains(EditDetailsView.title), "\(text)")
    }

    @Test func theDetailShowsTheOverlapAndNoCalibrationLines() async throws {
        let r = try await rig()
        let row = try changeRow(Self.wrongID, in: r.service)   // overlaps two changes; baseline measured
        // The audit link is drawn only when the vault has the file.
        let vault = try Self.tempVault(["scout/records/scout-mistake-audit.md"])
        defer { try? FileManager.default.removeItem(at: vault) }
        let view = ChangeDetailView(changeID: row.id, vaultDirectory: vault, model: ChangeDetailModel(),
                                    decisions: r.decisions, service: r.service,
                                    openNote: { _ in }, openFile: { _ in }, onClose: {})
        let nodes = await AccessibilityTree.nodes(of: view.frame(width: 700, height: 900), size: CGSize(width: 700, height: 900))
        let text = nodes.flatMap { [$0.label, $0.value] }.joined(separator: "\n")
        #expect(text.contains("2 changes landed in this window; the effect is shared"), "\(text)")
        // The fixture records what both undo modes would have done; neither line is drawn.
        #expect(row.test.calibrating && !row.test.wouldHaveDone.isEmpty)
        #expect(!text.contains("would have"), "\(text)")
        #expect(text.contains("Verdict: Undone"), "\(text)")
        #expect(text.contains("Rolled back by \u{201C}A rollback change\u{201D}."), "\(text)")
        #expect(text.contains("Open the mistake audit"), "\(text)")
        #expect(text.contains("A change Scout made to its own instructions, during a dreaming run."), "\(text)")
        #expect(text.contains("Changed 1 file: the main instructions."), "\(text)")
        // "Undone" is a fact, not a judgement: there is nothing to dispute and nothing left to undo.
        #expect(!text.contains(ChangeDetailView.disputeLabel), "\(text)")
        #expect(!nodes.contains { $0.label == "Undo" }, "\(text)")
    }

    @Test func aCardNeverShowsAnIDOrAPlaceholderReason() async throws {
        let service = try await LoadedChangesService.make()
        let snapshot = try #require(service.snapshot)
        let rows = snapshot.changes.changes
        let guessed = try #require(rows.first { $0.why.inferred })   // the null-gloss driver change
        for row in rows {
            let card = ChangeCard(row: row, onOpen: {})
            let nodes = await AccessibilityTree.nodes(of: card.frame(width: 700), size: CGSize(width: 700, height: 200))
            let shown = nodes.flatMap { [$0.label, $0.value] }.filter { !$0.isEmpty }
            for text in shown {
                #expect(!text.contains("chg-"), "id in: \(text)")
                #expect(!text.contains("Reason not recorded") && !text.contains("guessed"), "placeholder in: \(text)")
                #expect(!text.contains("not tested") && !text.contains("testing") && !text.contains("no clear effect"),
                        "a pill with nothing to say in: \(text)")
            }
            #expect(shown.contains { $0.contains(row.summary) })
        }
        // No recorded reason and still on trial: the card says the summary and nothing else.
        #expect(ChangeCard.spokenLabel(guessed) == "A driver change")
        let undone = try #require(rows.first { $0.test.rolledBackBy != nil })
        #expect(ChangeCard.spokenLabel(undone) == "A brain-edit change. A mistake that kept recurring. Verdict: Undone")
        let harmful = try #require(rows.first { $0.test.suspect })
        #expect(ChangeCard.spokenLabel(harmful) == "A wishlist-done change. Red items carried with no reply. Verdict: Looks harmful")
    }

    @Test func theChangesTabShowsThisWeekAndFoldsTheRestAndOpensNone() async throws {
        let service = try await LoadedChangesService.make()
        let decisions = LoadedChangesService.decisions()
        let view = ChangesView().environmentObject(service).environmentObject(decisions)
        let nodes = await AccessibilityTree.nodes(of: view.frame(width: 900, height: 2400), size: CGSize(width: 900, height: 2400))
        let text = nodes.flatMap { [$0.label, $0.value] }.joined(separator: "\n")
        // This week's changes to how Scout works are lines; the harmful one older than that is a Needs you row.
        for summary in ["A rollback change", "A brain-edit change", "A phase change", "A wishlist-done change"] {
            #expect(text.contains(summary), "\(summary) missing")
        }
        // The rest of this week is counted, and the older week is one collapsed line.
        #expect(text.contains("1 fix to its own scripts and checks"), "\(text)")
        #expect(!text.contains("A driver change"), "a counted change drawn before Show")
        #expect(text.contains(ChangesView.historyHeading) && text.contains("1 change"), "\(text)")
        #expect(text.contains("no changes"), "the quiet week between is not said:\n\(text)")
        #expect(!text.contains("chg-"))
        for gone in ["Up next", "shown below", "Calibrating", "Reason not recorded", "guessed from the commit", "would have",
                     "Every change", "Show older changes", "noise", "Noise"] {
            #expect(!text.contains(gone), "\(gone) is still on the page")
        }
    }
}
