import AppKit
import Foundation
import SwiftUI
import Testing
@testable import Scout

/// `VaultUndoController` bridges async vault writes to the window's
/// synchronous `UndoManager` (C10).
@Suite("Vault undo controller")
@MainActor
struct VaultUndoControllerTests {
    /// Counts what the step's closures did, and can be told to fail.
    @MainActor
    final class Probe {
        var log: [String] = []
        var failUndo = false
        var refreshes = 0
        func step(_ name: String = "Mark Done") -> UndoStep {
            UndoStep(
                actionName: name,
                undo: { [self] in
                    if failUndo { throw VaultWriteError.undoStale(file: "action-items-2026-04-20.md") }
                    log.append("undo")
                },
                redo: { [self] in log.append("redo") }
            )
        }
    }

    /// An undo manager outside any run loop event: groups are opened by hand.
    private func manager() -> UndoManager {
        let m = UndoManager()
        m.groupsByEvent = false
        return m
    }

    private func register(_ c: VaultUndoController, _ p: Probe, _ m: UndoManager, name: String = "Mark Done") {
        m.beginUndoGrouping()
        c.register(p.step(name), with: m) { p.refreshes += 1 }
        m.endUndoGrouping()
    }

    @Test func registeringNamesTheEditMenuItem() {
        let c = VaultUndoController(), p = Probe(), m = manager()
        register(c, p, m)
        #expect(m.canUndo)
        #expect(m.undoActionName == "Mark Done")
        #expect(c.latest?.actionName == "Mark Done")
    }

    @Test func undoRunsTheStepThenRedoRunsItAgain() async {
        let c = VaultUndoController(), p = Probe(), m = manager()
        register(c, p, m)

        m.undo()
        await c.lastRun?.value
        #expect(p.log == ["undo"])
        #expect(m.canRedo)
        #expect(m.redoActionName == "Mark Done")

        m.redo()
        await c.lastRun?.value
        #expect(p.log == ["undo", "redo"])
        #expect(m.canUndo)
        #expect(p.refreshes == 2)
    }

    @Test func aRefusedUndoReportsAProblemAndLeavesNothingToRedo() async {
        let c = VaultUndoController(), p = Probe(), m = manager()
        p.failUndo = true
        register(c, p, m)

        m.undo()
        await c.lastRun?.value
        #expect(p.log.isEmpty)
        #expect(c.problem?.kind == .undoStale)
        #expect(c.problem?.title == "Couldn't undo mark done")
        // The optimistic redo entry is withdrawn: the stacks no longer
        // describe the file.
        #expect(!m.canRedo)
        // The page still reloads, so it shows the real file.
        #expect(p.refreshes == 1)
    }

    @Test func toastUndoGoesThroughTheManagerWhenItIsOnTop() async {
        let c = VaultUndoController(), p = Probe(), m = manager()
        register(c, p, m)

        c.undoLatest(with: m)
        await c.lastRun?.value
        #expect(p.log == ["undo"])
        #expect(m.canRedo)
        #expect(c.latest == nil)
    }

    @Test func toastUndoOfAnOlderActionReversesJustThatOne() async {
        let c = VaultUndoController(), first = Probe(), second = Probe(), m = manager()
        register(c, first, m, name: "Snooze")
        let older = c.latest
        register(c, second, m, name: "Approve")
        #expect(c.latest != older)

        c.undoLatest(with: m)   // the toast shows the newest: Approve
        await c.lastRun?.value
        #expect(second.log == ["undo"])
        #expect(first.log.isEmpty)
    }

    @Test func aSilentRegistrationKeepsTheEarlierToastAndItsUndo() async {
        let c = VaultUndoController(), first = Probe(), typed = Probe(), m = manager()
        register(c, first, m, name: "Snooze")
        let toast = c.latest
        m.beginUndoGrouping()
        c.register(typed.step("Edit Notes"), with: m, offersToast: false) { typed.refreshes += 1 }
        m.endUndoGrouping()
        // The toast still offers the earlier action; Edit ▸ Undo offers the silent one.
        #expect(c.latest == toast)
        #expect(m.undoActionName == "Edit Notes")
        // The toast's Undo reverses just its own action, not the newer one on top of the stack.
        c.undoLatest(with: m)
        await c.lastRun?.value
        #expect(first.log == ["undo"])
        #expect(typed.log.isEmpty)
        #expect(m.canUndo, "the silent step was taken off the stack")
        #expect(m.undoActionName == "Edit Notes")
    }

    @Test func registeringWithoutSayingOffersTheToast() {
        let c = VaultUndoController(), p = Probe(), m = manager()
        m.beginUndoGrouping()
        c.register(p.step("Approve"), with: m) { p.refreshes += 1 }
        m.endUndoGrouping()
        #expect(c.latest?.actionName == "Approve")
    }

    @Test func toastUndoWorksWithoutAnUndoManager() async {
        let c = VaultUndoController(), p = Probe()
        c.register(p.step(), with: nil) { p.refreshes += 1 }
        c.undoLatest(with: nil)
        await c.lastRun?.value
        #expect(p.log == ["undo"])
    }

    /// Pages register with `@Environment(\.undoManager)`; Edit ▸ Undo uses the
    /// window's manager. They must be the same object, or ⌘Z never sees the
    /// app's entries.
    @Test func theEnvironmentUndoManagerIsTheWindows() {
        final class Box { var manager: UndoManager? }
        struct Probe: View {
            let box: Box
            @Environment(\.undoManager) private var undoManager
            var body: some View {
                box.manager = undoManager
                return Text("x")
            }
        }
        let box = Box()
        let host = NSHostingView(rootView: Probe(box: box))
        host.frame = CGRect(x: 0, y: 0, width: 200, height: 100)
        let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: true)
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        _ = host.fittingSize
        #expect(box.manager != nil)
        #expect(box.manager === window.undoManager)
    }

    @Test func feedbackOverlayRendersToastAndProblem() {
        let c = VaultUndoController(), p = Probe()
        c.register(p.step("Mark Done"), with: nil) {}
        c.problem = WriteProblem.from(VaultWriteError.undoStale(file: "p.md"), action: "undo approve")
        ViewHost.render(WriteFeedbackOverlay(controller: c), size: CGSize(width: 600, height: 300))
        #expect(WriteFeedbackOverlay.doneLine(for: "Mark Done") == "Marked done")
    }

    @Test func scheduleWritesSaySchedule() {
        #expect(WriteFeedbackOverlay.doneLine(for: "Add Schedule") == "Schedule added")
        #expect(WriteFeedbackOverlay.doneLine(for: "Edit Schedule") == "Schedule saved")
        #expect(WriteFeedbackOverlay.doneLine(for: "Delete Schedule") == "Schedule deleted")
    }

    /// Every Lab owner verb has its own line: the toast never echoes "Approve Thread".
    @Test func labWritesSayWhatHappened() {
        let ops: [LabOp] = [
            .approve(slug: "t"), .reject(slug: "t", reason: nil), .pause(slug: "t"), .resume(slug: "t"),
            .close(slug: "t", reason: nil), .reopen(slug: "t"), .comment(slug: "t", on: .thread, text: "x"),
            .veto(slug: "t", eid: "E1"), .stop(slug: "t", eid: "E1"),
        ]
        #expect(ops.map { WriteFeedbackOverlay.doneLine(for: $0.actionName) } == [
            "Thread approved", "Thread rejected", "Thread paused", "Thread resumed",
            "Thread closed", "Thread reopened", "Comment added", "Experiment vetoed", "Stop requested",
        ])
        #expect(VaultUndoController.notice(for: LabOp.comment(slug: "t", on: .thread, text: "a\nb").actionName,
                                           .multiLineText)
                == "Comment added. Undo isn't available for multi-line comments.")
    }

    /// Every question verb has its own line too.
    @Test func questionWritesSayWhatHappened() {
        let ops: [QuestionOp] = [.answer(id: "q", text: "x"), .decide(id: "q"), .dismiss(id: "q"),
                                 .snooze(id: "q"), .reopen(id: "q")]
        #expect(ops.map { WriteFeedbackOverlay.doneLine(for: $0.actionName) } == [
            "Answer saved", "Left to Scout", "Question dismissed", "Question snoozed", "Question reopened",
        ])
        #expect(VaultUndoController.notice(for: QuestionOp.answer(id: "q", text: "x").actionName, .mixedEdit)
                .hasPrefix("Answer saved. Undo isn't available"))
    }

    @Test func undoStaysAvailableAfterManyLaterActions() async {
        // The first action's token must stay alive while its menu entry does.
        let c = VaultUndoController(), m = manager()
        let probes = (0..<10).map { _ in Probe() }
        for p in probes { register(c, p, m) }
        for _ in probes {
            m.undo()
            await c.lastRun?.value
        }
        #expect(probes.allSatisfy { $0.log == ["undo"] })
    }

    @Test func entriesPastTheLimitAreRemovedNotLeftDead() async {
        let c = VaultUndoController(), m = manager()
        let probes = (0...VaultUndoController.liveLimit).map { _ in Probe() }
        for p in probes { register(c, p, m) }
        for _ in probes {
            guard m.canUndo else { break }
            m.undo()
            await c.lastRun?.value
        }
        let ran = probes.indices.filter { !probes[$0].log.isEmpty }
        let missed = probes.indices.filter { probes[$0].log.isEmpty }
        #expect(missed == [0], "ran \(ran.count), missed \(missed)")
        #expect(probes.dropFirst().allSatisfy { $0.log == ["undo"] })
        #expect(!m.canUndo)
    }

    /// Review item 8, the rule: the window has one undo stack (text and vault
    /// changes, newest first, as in Finder), except a Knowledge Base text
    /// view, whose typing history is its own, so ⌘Z while typing there stops there.
    @Test func theKBTextViewKeepsItsOwnTypingHistory() {
        let editor = KBSourceEditor(text: .constant("note"))
        let coordinator = editor.makeCoordinator()
        let window = NSWindow(contentRect: .init(x: 0, y: 0, width: 100, height: 100), styleMask: [.titled], backing: .buffered, defer: true)
        let tv = NSTextView()
        window.contentView = tv
        #expect(coordinator.undoManager(for: tv) === coordinator.textUndo)
        #expect(coordinator.textUndo !== window.undoManager)
    }
}
