import AppKit
import SwiftUI
import Testing
@testable import Scout

/// A kept draft (`CommentDraftStore`) while the file changes, from the keys to
/// the writer: the same card, page services and recorder as the tests of
/// comments that move.
extension CommentShiftTests {
    // MARK: - Driving a kept draft

    /// Opens or closes the card: what a click on its title does.
    private func toggleCard(of fixture: Fixture) async throws {
        fixture.opener.toggle(try #require(fixture.task))
        try await settle(600)
    }

    /// The comment boxes on screen, whether or not one has the keys.
    private func boxes(in window: NSWindow) -> [NSTextView] {
        func found(_ view: NSView) -> [NSTextView] {
            if let text = view as? NSTextView, text.isEditable, !text.isFieldEditor { return [text] }
            return view.subviews.flatMap(found)
        }
        return window.contentView.map(found) ?? []
    }

    private func texts(in window: NSWindow) -> [String] { boxes(in: window).map(\.string) }

    /// Types at the end of the only box on screen.
    private func type(_ text: String, in window: NSWindow) async throws {
        let box = try #require(boxes(in: window).first, "no comment box is open")
        window.makeFirstResponder(box)
        box.setSelectedRange(NSRange(location: box.string.utf16.count, length: 0))
        WindowEvents.type(text, in: window)
        try await settle()
    }

    /// A new comment begun on the fixture's item, as its box would keep it.
    private func begin(_ text: String, on fixture: Fixture) throws -> CommentDraftID {
        let task = try #require(fixture.task)
        let key = CommentComposerView.draftKey(task, Self.day)
        fixture.drafts.update(text, for: key, task: task)
        return key
    }

    // MARK: - In the List

    @Test("a comment typed, its card closed and opened again, is sent as typed",
          arguments: ["QZX7", nil])
    func aKeptCommentIsSent(tag: String?) async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: tag, comments: ["alex: first"])
            _ = try begin("Ping", on: fixture)
            let window = try await open(fixture)
            defer { window.close() }
            try await type(" Sam", in: window)

            try await toggleCard(of: fixture)
            try #require(boxes(in: window).isEmpty, "the card didn't close")
            #expect(fixture.drafts.unsavedTaskNames == ["Draft the demo outline"])
            try await toggleCard(of: fixture)
            #expect(texts(in: window) == ["Ping Sam"])

            try await type("!", in: window)
            try await save(in: window)
            try await wait(forCall: 1, of: fixture)
            let call = try #require(await fixture.runner.calls.first, "Send sent nothing: \(fixture.writes)")
            #expect(call.arguments.contains("Ping Sam!"), "\(call.arguments)")
            #expect(try await WindowEvents.wait { self.boxes(in: window).isEmpty }, "the sent comment's box stayed open")
            #expect(fixture.drafts.unsavedTaskNames.isEmpty)
        }
    }

    @Test("an edit kept over a closed card is saved to its own comment, also when a run put one above it",
          arguments: ["QZX7", nil])
    func aKeptEditReachesItsComment(tag: String?) async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: tag, comments: ["alex: first"])
            let window = try await open(fixture)
            defer { window.close() }
            let typed = try await edit(in: window)
            try await toggleCard(of: fixture)
            try #require(boxes(in: window).isEmpty, "the card didn't close")

            try fixture.rewrite(["scout: added by a run", "alex: first"])
            await fixture.docs.reparseCurrent()
            try await toggleCard(of: fixture)
            #expect(texts(in: window) == [typed])
            // And once more under the editor that was built on the kept text.
            try fixture.rewrite(["scout: one more", "scout: added by a run", "alex: first"])
            await fixture.docs.reparseCurrent()
            try await settle()
            #expect(texts(in: window) == [typed])

            try await type("?", in: window)
            try await save(in: window)
            try await wait(forCall: 1, of: fixture)
            let call = try #require(await fixture.runner.calls.first, "Save sent nothing: \(fixture.writes)")
            let index = try #require(call.arguments.firstIndex(of: "--index"))
            #expect(call.arguments[index + 1] == "3", "Save went to another comment")
            #expect(call.arguments.last == typed + "?")
            #expect(try await WindowEvents.wait { self.boxes(in: window).isEmpty }, "the saved comment's editor stayed open")
            #expect(fixture.drafts.unsavedTaskNames.isEmpty)
        }
    }

    @Test("an item finished with its comment box open: the text is there after closing and opening the card, and can be sent")
    func finishedWithItsBoxOpen() async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: "QZX7", comments: ["alex: first"])
            _ = try begin("Ping", on: fixture)
            let window = try await open(fixture)
            defer { window.close() }
            try await type(" Sam", in: window)

            try fixture.rewrite(["alex: first"], done: true)
            await fixture.docs.reparseCurrent()
            try await settle()
            #expect(texts(in: window) == ["Ping Sam"])
            try await toggleCard(of: fixture)
            try #require(boxes(in: window).isEmpty, "the card didn't close")
            // Another run's write, with the card closed.
            try fixture.rewrite(["alex: first", "scout: filed"], done: true)
            await fixture.docs.reparseCurrent()
            #expect(fixture.drafts.unsavedTaskNames == ["Draft the demo outline"])
            try await toggleCard(of: fixture)
            #expect(texts(in: window) == ["Ping Sam"])

            try await type("!", in: window)
            try await save(in: window)
            try await wait(forCall: 1, of: fixture)
            let call = try #require(await fixture.runner.calls.first, "Send sent nothing: \(fixture.writes)")
            #expect(call.arguments.contains("Ping Sam!"), "\(call.arguments)")
        }
    }

    @Test("an item that left the file with its comment box open: the draft goes with the box, and the quit prompt doesn't name it")
    func leftTheFileWithItsBoxOpen() async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: "QZX7", comments: [])
            let key = try begin("Ping", on: fixture)
            let window = try await open(fixture)
            defer { window.close() }
            #expect(fixture.drafts.unsavedTaskNames == ["Draft the demo outline"])

            try "# Action items\n\n## 🔴 Urgent\n\n- [ ] **Another item**\n"
                .write(to: fixture.dayFile, atomically: true, encoding: .utf8)
            await fixture.docs.reparseCurrent()
            #expect(try await WindowEvents.wait { fixture.drafts.text(for: key) == nil }, "the draft outlived its box")
            #expect(boxes(in: window).isEmpty)
            #expect(fixture.drafts.unsavedTaskNames.isEmpty)
        }
    }

    @Test("an edit whose comment is gone stays while it is on screen, and is not there when the card opens again",
          arguments: [[], ["alex: first, reworded"], ["alex: first", "alex: first"]])
    func anEditWhoseCommentIsGone(after: [String]) async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: "QZX7", comments: ["alex: first"])
            let window = try await open(fixture)
            defer { window.close() }
            let typed = try await edit(in: window)
            #expect(try await WindowEvents.wait { fixture.drafts.unsavedTaskNames == ["Draft the demo outline"] })

            try fixture.rewrite(after)
            await fixture.docs.reparseCurrent()
            try await settle()
            #expect(texts(in: window) == [typed], "the typed text is gone")
            #expect(!WindowEvents.commit(in: window), "Save is still on")
            // Keep Editing goes back to the box, where the text can be copied.
            #expect(fixture.drafts.unsavedTaskNames == ["Draft the demo outline"])

            try await toggleCard(of: fixture)
            #expect(boxes(in: window).isEmpty)
            #expect(try await WindowEvents.wait { fixture.drafts.unsavedTaskNames.isEmpty })
            try await toggleCard(of: fixture)
            #expect(boxes(in: window).isEmpty, "an edit of nothing opened again")
            #expect(await fixture.runner.calls.isEmpty)
        }
    }

    @Test("a card closed and opened again during a Save shows the edit being saved, doesn't save it twice, and closes it when it lands")
    func reopenedDuringASave() async throws {
        try await KeyWindowGate.run {
            let git = SlowGit()
            defer { git.finish() }
            let fixture = try await Fixture(tag: "QZX7", comments: ["alex: first", "sam: second"], git: git)
            let window = try await open(fixture)
            defer { window.close() }
            let typed = try await edit(in: window)
            fixture.runner.onCall = { [url = fixture.dayFile] _ in
                try? Self.dayText(tag: "QZX7", ["alex: \(typed)", "sam: second"])
                    .write(to: url, atomically: true, encoding: .utf8)
            }
            try await save(in: window)
            try #require(try await WindowEvents.wait { git.hasStarted }, "nothing was committed: \(fixture.writes)")

            try await toggleCard(of: fixture)
            try await toggleCard(of: fixture)
            #expect(texts(in: window) == [typed])
            window.makeFirstResponder(boxes(in: window).first)
            try await settle()
            #expect(!WindowEvents.commit(in: window), "Save is on while the first one is under way")
            let height = fixture.cardHeight
            // The page reads the saved text before the save is done.
            await fixture.docs.reparseCurrent()
            try await settle()
            #expect(texts(in: window) == [typed])
            #expect(fixture.cardHeight == height, "the old comment got a row of its own")

            git.finish()
            #expect(try await WindowEvents.wait(upTo: 20_000) { self.boxes(in: window).isEmpty },
                    "the saved comment's editor stayed open: \(fixture.writes)")
            #expect(await fixture.runner.calls.count == 1)
            #expect(fixture.drafts.unsavedTaskNames.isEmpty)
        }
    }

    @Test("a comment kept on a closed card whose item then gets its tag is there when the card opens, and is sent")
    func taggedWhileClosed() async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: nil, comments: ["alex: first"])
            _ = try begin("Ping", on: fixture)
            let window = try await open(fixture)
            defer { window.close() }
            try await type(" Sam", in: window)
            try await toggleCard(of: fixture)
            try #require(boxes(in: window).isEmpty, "the card didn't close")

            try fixture.rewrite(["alex: first"], newTag: "QZX7")
            await fixture.docs.reparseCurrent()
            try #require(fixture.task?.shortPrefix == "QZX7")
            #expect(fixture.drafts.unsavedTaskNames == ["Draft the demo outline"])
            try await toggleCard(of: fixture)
            #expect(texts(in: window) == ["Ping Sam"])

            try await type("!", in: window)
            try await save(in: window)
            try await wait(forCall: 1, of: fixture)
            let call = try #require(await fixture.runner.calls.first, "Send sent nothing: \(fixture.writes)")
            #expect(call.arguments.contains("Ping Sam!") && call.arguments.contains("QZX7"), "\(call.arguments)")
            #expect(try await WindowEvents.wait { self.boxes(in: window).isEmpty })
            #expect(fixture.drafts.unsavedTaskNames.isEmpty)
        }
    }

    @Test("typing on while a comment is being sent: the box stays open with the text when the comment lands")
    func typingOnDuringASend() async throws {
        try await KeyWindowGate.run {
            let git = SlowGit()
            defer { git.finish() }
            let fixture = try await Fixture(tag: "QZX7", comments: ["alex: first"], git: git)
            _ = try begin("Ping", on: fixture)
            let window = try await open(fixture)
            defer { window.close() }
            try await type(" Sam", in: window)
            try await save(in: window)
            try #require(try await WindowEvents.wait { git.hasStarted }, "nothing was committed: \(fixture.writes)")
            try await type(" and Alex", in: window)

            git.finish()
            try #require(try await WindowEvents.wait(upTo: 20_000) { fixture.writes.last?.hasSuffix("done") == true })
            try await settle()
            #expect(texts(in: window) == ["Ping Sam and Alex"])
            #expect(fixture.drafts.unsavedTaskNames == ["Draft the demo outline"])
        }
    }

    // MARK: - In the Board's details panel

    private func openPanel(on fixture: Fixture) async throws -> (BoardPanel, NSWindow) {
        let panel = BoardPanel()
        let task = try #require(fixture.task)
        panel.item = OpenBoardItem(taskID: task.id, in: fixture.board)
        let window = try await open(PanelProbe(fixture: fixture, panel: panel),
                                    size: CGSize(width: BoardItemSheet.width, height: 600))
        return (panel, window)
    }

    @Test("a comment begun in the List is in the panel's box, the panel counts it as unsaved, and the quit prompt counts it once")
    func aDraftFromTheListInThePanel() async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: "QZX7", comments: [])
            _ = try begin("Ping", on: fixture)
            let (panel, window) = try await openPanel(on: fixture)
            defer { window.close() }
            #expect(texts(in: window) == ["Ping"])
            #expect(try await WindowEvents.wait { panel.hasDraft }, "Esc would close the panel over the comment")
            #expect(panel.staysBecause != nil)
            try await type(" Sam", in: window)
            #expect(AppDelegate.unsavedDraftsMessage(notes: [], slots: [], comments: fixture.drafts.unsavedTaskNames)
                    == "1 action item has an unsent comment (Draft the demo outline). Quitting discards them.")
        }
    }

    @Test("finished under the panel's open box: a tagged item's comment is there in its next panel, an untagged one's goes with the box",
          arguments: ["QZX7", nil])
    func finishedUnderThePanel(tag: String?) async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: tag, comments: [])
            _ = try begin("Ping", on: fixture)
            let (panel, window) = try await openPanel(on: fixture)
            defer { window.close() }
            try #require(try await WindowEvents.wait { panel.hasDraft })

            try fixture.rewrite([], done: true)
            await fixture.docs.reparseCurrent()
            panel.follow(in: fixture.board)
            try await settle()
            #expect(texts(in: window) == ["Ping"], "the box on screen was emptied")
            #expect(panel.isGone == (tag == nil))

            panel.item = nil
            #expect(try await WindowEvents.wait { self.boxes(in: window).isEmpty })
            try await settle()
            #expect(fixture.drafts.unsavedTaskNames == (tag == nil ? [] : ["Draft the demo outline"]))

            let task = try #require(fixture.task)
            panel.item = OpenBoardItem(taskID: task.id, in: fixture.board)
            try await settle(600)
            #expect(texts(in: window) == (tag == nil ? [] : ["Ping"]))
        }
    }
}
