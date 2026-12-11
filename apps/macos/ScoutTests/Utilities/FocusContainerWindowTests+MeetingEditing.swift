import AppKit
import SwiftUI
import Testing
@testable import Scout

/// How an edit on the meeting page starts, moves and ends, with real keys and clicks into one in-process window:
/// a double-click, the "Edit" action and Return on the page's cursor open a part; opening another part moves the
/// box; a click elsewhere closes it; each edit is one undo step with no toast; a composition is not text until
/// it ends; a page shown again reads what changed on disk while it was away. A temporary vault only.
extension FocusContainerWindowTests {
    /// A mouse click through the application, as the window server delivers one: event monitors see it, which
    /// `WindowEvents.click` (straight to the window) skips. `count` 2 is the second click of a double-click.
    private func appClick(_ point: NSPoint, count: Int = 1, in window: NSWindow) {
        func event(_ type: NSEvent.EventType) -> NSEvent? {
            NSEvent.mouseEvent(with: type, location: point, modifierFlags: [],
                               timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
                               context: nil, eventNumber: 0, clickCount: count,
                               pressure: type == .leftMouseDown ? 1 : 0)
        }
        guard let down = event(.leftMouseDown), let up = event(.leftMouseUp) else { return }
        // A view that tracks the mouse waits for the mouse-up in a loop of its own: it is queued first.
        NSApp.postEvent(up, atStart: false)
        NSApp.sendEvent(down)
        if let queued = NSApp.nextEvent(matching: .leftMouseUp, until: .distantPast, inMode: .default, dequeue: true) {
            NSApp.sendEvent(queued)
        }
    }

    /// The window point at the middle of `node`, `dy` points down from it.
    private func point(of node: AccessibilityTree.Node, dy: CGFloat = 0, in window: NSWindow) -> NSPoint {
        window.convertPoint(fromScreen: NSPoint(x: node.frame.midX, y: node.frame.midY - dy))
    }

    /// The open part's box, when it has the keys.
    private func keyedBox(_ setup: MeetingSetup) -> NSTextView? {
        guard let box = setup.window.firstResponder as? NSTextView,
              box.accessibilityIdentifier() == MeetingPage.partEditorID else { return nil }
        return box
    }

    @Test("a double-click on another part while one is open moves the box there, with the keys, and saves the first")
    func openingAnotherPartMovesTheBox() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting(idle: .seconds(600), startsEditingPart: 1)
            defer { setup.close() }
            try #require(try await openPart(in: setup), "the part's text area never took the keys")
            WindowEvents.type("- Book the room", in: setup.window)
            try await settle()
            // A double-click on another part: its first click must not fold this box before the second lands.
            let tree = try await nodes(setup)
            let other = try #require(tree.first { $0.label == "Release plan" || $0.value == "Release plan" },
                                     "no Release plan:\n\(dump(tree))")
            let at = point(of: other, in: setup.window)
            appClick(at, count: 1, in: setup.window)
            appClick(at, count: 2, in: setup.window)
            let moved = try await eventually { keyedBox(setup)?.accessibilityLabel() == "Suggested Talking Points, editing" }
            #expect(moved, "the keys are on \(String(describing: keyedBox(setup)?.accessibilityLabel()))")
            // Past a double-click's interval, when a late report from the first box would have closed this one.
            try await settle(Int(NSEvent.doubleClickInterval * 1000) + 400)
            let after = try await nodes(setup)
            #expect(keyedBox(setup)?.accessibilityLabel() == "Suggested Talking Points, editing",
                    "the box closed:\n\(dump(after))")
            let saved = try await eventually { MeetingFile(text: setup.disk()).prep[1].body == "- Book the room" }
            #expect(saved, "the first part was not saved:\n\(setup.disk())")
        }
    }

    @Test("the part under the page's cursor shows its pencil, and a click on it opens the part's box")
    func thePencilOpensAPart() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting()
            defer { setup.close() }
            let keys = try await eventually { setup.window.firstResponder is DSFocusSinkView }
            try #require(keys, "the page never took the keys")
            for _ in 0..<4 { WindowEvents.press(WindowEvents.down, in: setup.window) }
            let part = try await nodes(setup) { $0.element(MeetingPage.partEditButtonID) != nil }
            // The part is a real element with its identifier (it carries the action "Edit").
            #expect(part.element(MeetingPage.partIdentifier(3)) != nil, "no element for the part:\n\(dump(part))")
            try #require(part.element(MeetingPage.partEditButtonID) != nil, "no pencil:\n\(dump(part))")
            try #require(try await clickNode(in: setup.window) { $0.identifier == MeetingPage.partEditButtonID },
                         "the pencil could not be clicked")
            let open = try await eventually { keyedBox(setup)?.accessibilityLabel() == "Suggested Talking Points, editing" }
            let tree = try await nodes(setup)
            #expect(open, "no box:\n\(dump(tree))")
        }
    }

    @Test("a double-click on a part opens its box, whatever text is under the pointer")
    func aDoubleClickOpensAPart() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting()
            defer { setup.close() }
            let read = try await nodes(setup) { $0.shows("Release plan") }
            // On the Markdown itself, which selects a word on a double-click.
            let text = try #require(read.first { $0.label == "Release plan" || $0.value == "Release plan" },
                                    "no Release plan:\n\(dump(read))")
            let at = point(of: text, in: setup.window)
            appClick(at, count: 1, in: setup.window)
            appClick(at, count: 2, in: setup.window)
            let open = try await eventually { keyedBox(setup)?.accessibilityLabel() == "Suggested Talking Points, editing" }
            let tree = try await nodes(setup)
            #expect(open, "no box:\n\(dump(tree))")
        }
    }

    @Test("↓ puts the page's cursor on the first part, and Return opens it")
    func returnOnTheCursorOpensAPart() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting()
            defer { setup.close() }
            let keys = try await eventually { setup.window.firstResponder is DSFocusSinkView }
            try #require(keys, "the page never took the keys")
            WindowEvents.press(WindowEvents.down, in: setup.window)
            try await settle()
            WindowEvents.press(("\r", 36), in: setup.window)
            let open = try await eventually {
                keyedBox(setup)?.accessibilityLabel() == "Since Last Session (2026-12-01), editing"
            }
            let tree = try await nodes(setup)
            #expect(open, "no box:\n\(dump(tree))")
        }
    }

    @Test("a click elsewhere on the page closes the open box and saves it")
    func aClickElsewhereEndsTheEdit() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting(idle: .seconds(600), startsEditingPart: 1)
            defer { setup.close() }
            try #require(try await openPart(in: setup), "the part's text area never took the keys")
            WindowEvents.type("- Book the room", in: setup.window)
            try await settle()
            let tree = try await nodes(setup)
            // Below the side column's Details, where nothing is.
            let details = try #require(tree.first { $0.label == "Details" || $0.value == "Details" }, "\(dump(tree))")
            appClick(point(of: details, dy: 300, in: setup.window), in: setup.window)
            let closed = try await nodes(setup) { $0.element(MeetingPage.partEditorID) == nil }
            #expect(closed.element(MeetingPage.partEditorID) == nil, "the box is still open:\n\(dump(closed))")
            let saved = try await eventually { MeetingFile(text: setup.disk()).prep[1].body == "- Book the room" }
            #expect(saved, "the edit was not saved:\n\(setup.disk())")
        }
    }

    @Test("an edit is one undo step with no toast, however many times it saved, and Undo puts the text back")
    func anEditIsOneUndoStep() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting(startsEditingPart: 1)
            defer { setup.close() }
            try #require(try await openPart(in: setup), "the part's text area never took the keys")
            WindowEvents.type("- Book", in: setup.window)
            _ = try await eventually { MeetingFile(text: setup.disk()).prep[1].body == "- Book" }
            WindowEvents.type(" the room", in: setup.window)
            let saved = try await eventually { MeetingFile(text: setup.disk()).prep[1].body == "- Book the room" }
            try #require(saved, "the file has:\n\(setup.disk())")
            let commits = await setup.git.messages
            #expect(commits.count >= 2, "it saved once: \(commits)")
            WindowEvents.press(Self.escape, in: setup.window)
            let undo = try #require(setup.window.undoManager)
            let registered = try await eventually { undo.canUndo }
            try #require(registered, "the edit registered no undo step")
            #expect(setup.vault.state.vaultUndo.latest == nil, "a typed edit offered the Undo toast")
            undo.undo()
            let restored = try await eventually { MeetingFile(text: setup.disk()).prep[1].body.isEmpty }
            #expect(restored, "Undo did not put the text back:\n\(setup.disk())")
            #expect(!undo.canUndo, "the edit was more than one undo step")
        }
    }

    @Test("nothing is saved while an input method composes; what it commits is")
    func aCompositionIsNotTextUntilItEnds() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting()
            defer { setup.close() }
            let box = try #require(try await focusTextArea(MeetingPage.notesEditorID, in: setup), "no Notes area")
            let none = NSRange(location: NSNotFound, length: 0)
            box.setMarkedText("\u{304B}", selectedRange: NSRange(location: 1, length: 0), replacementRange: none)
            try await settle(400)
            #expect(MeetingFile(text: setup.disk()).notes.isEmpty, "the composition was saved:\n\(setup.disk())")
            box.insertText("\u{304B}", replacementRange: none)
            let saved = try await eventually { MeetingFile(text: setup.disk()).notes == "\u{304B}" }
            #expect(saved, "the committed text was not saved:\n\(setup.disk())")
            #expect(box.string == "\u{304B}")
        }
    }

    @Test("Tab types a tab in the Notes")
    func tabIsTextInTheNotes() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting()
            defer { setup.close() }
            try #require(try await focusTextArea(MeetingPage.notesEditorID, in: setup) != nil, "no Notes area")
            WindowEvents.type("a", in: setup.window)
            WindowEvents.press(WindowEvents.tab, in: setup.window)
            WindowEvents.type("b", in: setup.window)
            let saved = try await eventually { MeetingFile(text: setup.disk()).notes == "a\tb" }
            #expect(saved, "the notes are:\n\(setup.disk())")
        }
    }

    @Test("the text areas: read by VoiceOver, no smart insert, spelling checked in the Notes only")
    func theTextAreasSettings() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting(startsEditingPart: 1)
            defer { setup.close() }
            try #require(try await openPart(in: setup), "the part's text area never took the keys")
            let part = try #require(keyedBox(setup))
            #expect(part.isAccessibilityEnabled())
            #expect(!part.smartInsertDeleteEnabled)
            #expect(!part.isContinuousSpellCheckingEnabled)
            let notes = try #require(try await focusTextArea(MeetingPage.notesEditorID, in: setup), "no Notes area")
            #expect(notes.isAccessibilityEnabled())
            #expect(!notes.smartInsertDeleteEnabled)
            #expect(notes.isContinuousSpellCheckingEnabled)
        }
    }

    @Test("Back to a meeting page shows what a run wrote while a page was over it")
    func backShowsAChangeMadeWhileAway() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting()
            defer { setup.close() }
            NotificationCenter.default.post(name: MeetingPage.opensNoteForTests, object: "people/priya")
            let over = try await nodes(setup) { !$0.shows("Suggested Talking Points") }
            try #require(!over.shows("Suggested Talking Points"), "no page over the meeting:\n\(dump(over))")
            try Data(MeetingFileTests.template.replacingOccurrences(of: "- Release plan", with: "- Release plan moved")
                .utf8).write(to: setup.url)
            try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: 120)],
                                                  ofItemAtPath: setup.url.path)
            try #require(try await clickButton("Back", in: setup.window), "no Back")
            let back = try await nodes(setup) { $0.shows("Release plan moved") }
            #expect(back.shows("Release plan moved"), "the page shows the file as it was:\n\(dump(back))")
        }
    }

    @Test("Back to a meeting page whose unsaved text met a run's write shows the banner")
    func backShowsTheBannerOverUnsavedText() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting(idle: .seconds(600))
            defer { setup.close() }
            try #require(try await focusTextArea(MeetingPage.notesEditorID, in: setup) != nil, "no Notes area")
            WindowEvents.type("Sam", in: setup.window)
            try await settle()
            try Data(MeetingFileTests.template.replacingOccurrences(of: "- Release plan", with: "- Release plan moved")
                .utf8).write(to: setup.url)
            try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: 120)],
                                                  ofItemAtPath: setup.url.path)
            NotificationCenter.default.post(name: MeetingPage.opensNoteForTests, object: "people/priya")
            _ = try await nodes(setup) { !$0.shows("Suggested Talking Points") }
            try #require(try await clickButton("Back", in: setup.window), "no Back")
            let back = try await nodes(setup) { $0.contains { $0.role == "AXButton" && $0.label.hasPrefix("Reload") } }
            #expect(back.contains { $0.role == "AXButton" && $0.label.hasPrefix("Reload") }, "no banner:\n\(dump(back))")
            #expect(setup.disk().contains("- Release plan moved"), "the run's write was saved over")
        }
    }
}
