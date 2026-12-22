import AppKit
import SwiftUI
import Testing
@testable import Scout

@MainActor
@Suite("Ask Claude on the current page")
struct AskContextTests {
    @Test func vaultRequiresTextAndAddsNothing() {
        let context = AskContext.vault
        #expect(context.chip == nil)
        #expect(context.placeholder == "Ask Claude about anything in your vault")
        #expect(!context.canSend(" \n "))
        #expect(context.prompt("") == nil)
        #expect(context.canSend("Find the draft"))
        #expect(context.prompt("  Find the draft\n") == "Find the draft")
        #expect(context.session == nil)
    }

    @Test func actionItemAllowsAnEmptyQuestionAndKeepsTheQuestionFirst() {
        let task = RowAgentTestProbe.tasks[0]
        let day = "action-items/archive/action-items-2026-12-11.md"
        let context = AskContext.actionItem(task: task, dayFile: day)
        #expect(context.chip == "#XI7391")
        #expect(context.placeholder == "Ask or tell Claude what to do with this action item")
        #expect(context.canSend(" \n"))
        let reference = ClaudeLauncher.referencePrompt(for: task, dayFile: day, hasContextNote: true)
        #expect(context.prompt("", hasContextNote: true) == reference)
        #expect(context.prompt("  Draft a reply  ", hasContextNote: true) == "Draft a reply\n\n" + ClaudeLauncher.asContext(reference))
        #expect(ClaudeLauncher.asContext(reference).hasPrefix("This is about the action item: [#XI7391] "))
        #expect(context.prompt("Review", usesReferences: false, contextNote: "Waiting on Alex.")
                == "Review\n\n" + ClaudeLauncher.asContext(ClaudeLauncher.prompt(for: task, contextNote: "Waiting on Alex.")))
    }

    @Test func meetingRequiresTextAndPointsToItsFile() {
        let context = AskContext.meeting(title: "Platform standup",
                                         path: "knowledge-base/work/meetings/platform-standup/2026-12-12.md")
        #expect(context.chip == "Platform standup")
        #expect(context.placeholder == "Ask Claude about this meeting")
        #expect(!context.canSend(""))
        #expect(context.prompt("  ") == nil)
        #expect(context.canSend("Prepare"))
        #expect(context.prompt("Prepare") == """
        Prepare

        About: knowledge-base/work/meetings/platform-standup/2026-12-12.md
        Read this file in this vault before you start.
        """)
        #expect(context.session == nil)
    }

    @Test func noteRequiresTextAndPointsToItsFile() {
        let context = AskContext.note(title: "The demo", path: "knowledge-base/projects/the-demo.md")
        #expect(context.chip == "The demo")
        #expect(context.placeholder == "Ask Claude about this note")
        #expect(!context.canSend("\t"))
        #expect(context.prompt("") == nil)
        #expect(context.canSend("Summarize"))
        #expect(context.prompt("Summarize") == """
        Summarize

        About: knowledge-base/projects/the-demo.md
        Read this file in this vault before you start.
        """)
        #expect(context.session == nil)
    }

    @Test func chatIncludesBoundedMeetingAndNoteTextFromTheVault() async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        let path = "knowledge-base/work/meetings/platform-standup/2026-12-12.md"
        let url = vault.root.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        let meeting = AskContext.meeting(title: "Platform standup", path: path)
        let note = AskContext.note(title: "Notes", path: path)
        try "Priya covers.".write(to: url, atomically: true, encoding: .utf8)
        for context in [meeting, note] {
            let prompt = await context.launchPrompt("Review", scoutDirectory: vault.root, usesReferences: false,
                                                    isLocalOnly: { _ in false })
            #expect(prompt == "Review\n\nAbout: \(path)\nPriya covers.")
        }
        let long = String(repeating: "a", count: 16_000)
        try (long + "omitted").write(to: url, atomically: true, encoding: .utf8)
        let cut = await note.launchPrompt("Review", scoutDirectory: vault.root, usesReferences: false,
                                                    isLocalOnly: { _ in false })
        #expect(cut == "Review\n\nAbout: \(path)\n\(long)\n[File truncated after 16000 characters.]")
        let refused = AskContext.note(title: "Notes", path: "../outside.md")
        let missing = await refused.launchPrompt("Review", scoutDirectory: vault.root, usesReferences: false,
                                                    isLocalOnly: { _ in false })
        #expect(missing == "Review\n\nAbout: ../outside.md\n[File contents unavailable.]")
    }

    @Test func chatNamesALocalOnlyFileWithoutItsText() async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        let path = "knowledge-base/work/trading/plan.md"
        let url = vault.root.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try "Sell PROJ-1234 at noon.".write(to: url, atomically: true, encoding: .utf8)
        for context in [AskContext.note(title: "Plan", path: path), .meeting(title: "Plan", path: path)] {
            var asked: [String] = []
            let chat = await context.launchPrompt("Review", scoutDirectory: vault.root, usesReferences: false,
                                                  isLocalOnly: { asked.append($0); return true })
            #expect(chat == "Review\n\nAbout: \(path)\n\(AskContext.localOnlyNotice)")
            #expect(asked == [path])
            // A session on this Mac reads the file itself, so nothing is asked and the prompt names it.
            let code = await context.launchPrompt("Review", scoutDirectory: vault.root, usesReferences: true,
                                                  isLocalOnly: { _ in Issue.record("asked"); return true })
            #expect(code == "Review\n\nAbout: \(path)\nRead this file in this vault before you start.")
        }
    }

    @Test func draftKeysFollowTheFileOrTheTagAndDay() {
        let task = RowAgentTestProbe.tasks[0]
        let first = AskContext.actionItem(task: task, dayFile: "action-items/action-items-2026-12-11.md")
        let next = AskContext.actionItem(task: task, dayFile: "action-items/action-items-2026-12-12.md")
        #expect(first.draftKey != next.draftKey)
        #expect(first.draftKey != AskContext.vault.draftKey)
        let note = AskContext.note(title: "Notes", path: "IOTA.md")
        #expect(note.draftKey == AskContext.note(title: "Updated", path: "IOTA.md").draftKey)
        #expect(note.draftKey != AskContext.note(title: "Notes", path: "XI7391.md").draftKey)
    }

    @Test func sessionChoiceNeedsAnActionableSession() {
        let task = RowAgentTestProbe.tasks[0]
        var fields = TaskFields.empty
        #expect(AskContext.actionItem(task: task, dayFile: nil).session == nil)
        fields.session = "unknown"
        #expect(AskContext.actionItem(task: task.replacingFields(fields), dayFile: nil).session == nil)
        fields.session = "https://claude.ai/code/session_0123"
        let context = AskContext.actionItem(task: task.replacingFields(fields), dayFile: nil)
        #expect(context.session == fields.session)
        #expect(AgentLauncher.choice("session", offersSession: true) == "session")
        #expect(AgentLauncher.choice("session", offersSession: false) == "code")
        #expect(AgentLauncher.choice("chat", offersSession: false) == "chat")
    }
}

@MainActor
@Suite("Ask bar in the main window", .serialized)
struct AskBarTests {
    @Test(arguments: [SidebarItem.actionItems, .meetings, .sessions])
    func oneAskBarOnEveryPage(_ page: SidebarItem) async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        let view = MainWindowView(initialSelection: page)
            .environmentObject(vault.state)
            .environmentObject(vault.updates)
            .environment(\.calendar, BriefingNoteWindow.calendar)
            .environment(\.locale, Locale(identifier: "en_US"))
        let nodes = await AccessibilityTree.nodes(of: view, size: CGSize(width: 1280, height: 860))
        #expect(nodes.filter { $0.identifier == "ask-bar" }.count == 1)
        let bar = try #require(nodes.element("ask-bar"))
        let field = try #require(nodes.first { $0.role == "AXTextField" && $0.label == "Ask Claude" })
        let picker = try #require(nodes.first { $0.role == "AXPopUpButton" && $0.label == "Where to start the session" })
        let ask = try #require(nodes.element("ask-send"))
        #expect(ask.label == "Ask" && !ask.isEnabled)
        let status = try #require(nodes.element("status-bar"))
        #expect(abs(bar.frame.height - 48) <= 1)
        #expect(abs(bar.frame.minY - status.frame.maxY) <= 0.5)
        for control in [field, picker, ask] {
            #expect(control.frame.minY >= status.frame.maxY - 0.5)
            #expect(control.frame.maxY <= bar.frame.maxY + 0.5)
        }
        #expect(field.frame.midX < picker.frame.midX && picker.frame.midX < ask.frame.midX)
    }

    @Test func actionItemPageHasOnlyTheAskBarForItsTag() async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        let page = SmokeFixtures.page(RowAgentTestProbe.tasks[0], scoutDirectory: vault.root)
            .modifier(AskBar(scoutDirectory: vault.root))
            .environment(\.calendar, BriefingNoteWindow.calendar)
            .environment(\.locale, Locale(identifier: "en_US"))
        let nodes = await AccessibilityTree.nodes(of: page, size: CGSize(width: 1100, height: 800))
        #expect(!nodes.contains { $0.role == "AXButton" && $0.label.hasPrefix("Start an agent session") })
        #expect(!nodes.contains { $0.label == "Launch in Claude" })
        #expect(nodes.filter { $0.identifier == "ask-bar" }.count == 1)
        let copy = try #require(nodes.first { $0.label == "Copy action-item context" })
        let bar = try #require(nodes.element("ask-bar"))
        #expect(copy.frame.minY >= bar.frame.maxY - 0.5)
        // The header can show the same tag. Require the chip inside the Ask bar itself.
        #expect(nodes.contains {
            ($0.label == "#XI7391" || $0.value == "#XI7391") && $0.frame != .zero && bar.frame.contains($0.frame)
        })
    }

    @Test(arguments: ["session", "code"])
    func emptyAskUsesTheOpenActionItemsSessionAndLoadedFile(_ choice: String) async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        let state = vault.state
        let day = SmokeFixtures.day
        let file = state.actionItemsDocumentService.url(for: day)
        let session = "https://claude.ai/code/session_0123"
        try "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n  - Session: \(session)\n"
            .write(to: file, atomically: true, encoding: .utf8)
        await state.actionItemsDocumentService.load(date: day)
        let suite = "scout.tests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let key = "briefingAgentLauncher"
        defaults.set(choice, forKey: key)
        var prompts: [String] = []
        let route = BriefingRoute.item(ActionItemKey(tag: "XI7391", subject: "Reply to Priya"))
        let page = ActionItemsView(scoutDirectory: vault.root, actionItemsDirectory: state.actionItemsDirectory,
                                   startingOn: day, startingRoute: route, now: { day })
            .environmentObject(state.actionItemsDocumentService)
            .environmentObject(state.actionItemsWriterBox)
            .environmentObject(state.actionItemsEnvState)
            .environmentObject(state.displayProfileService)
            .environmentObject(state.vaultUndo)
            .environmentObject(state.knowledgeBaseService)
            .environmentObject(state.knowledgeBaseWriterBox)
            .modifier(AskBar(scoutDirectory: vault.root))
            .defaultAppStorage(defaults)
            .environment(\.askLauncher, { _, prompt in
                #expect(choice == "code")
                prompts.append(prompt)
            })
            .environment(\.promptSender, { prompt, selected, root, _ in
                #expect(choice == "session")
                #expect(selected == .open(URL(string: session)!))
                #expect(root == vault.root)
                prompts.append(prompt)
                return "Sent to Claude"
            })
        // This press goes through accessibility. No keyboard events or shared launcher defaults
        // need a turn in the key-window queue.
        let host = NSHostingView(rootView: page
            .environment(\.calendar, BriefingNoteWindow.calendar)
            .environment(\.locale, Locale(identifier: "en_US")))
        host.frame = CGRect(x: 0, y: 0, width: 1100, height: 800)
        let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        defer { window.contentView = nil }
        let nodes = try await BriefingNoteWindow.nodes(window, containing: AgentLauncher.label(for: choice))
        let ask = try #require(nodes.element("ask-send"))
        #expect(ask.isEnabled)
        try #require(await AccessibilityTree.press("ask-send", in: host))
        for _ in 0..<20 where prompts.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        let task = RowAgentTestProbe.tasks[0]
        let path = "\(VaultLayout.actionItemsDir)/\(file.lastPathComponent)"
        let expected = choice == "session" ? ClaudeLauncher.prompt(for: task)
            : ClaudeLauncher.referencePrompt(for: task, dayFile: path, hasContextNote: false)
        #expect(prompts == [expected])
    }

    @Test func askOnANoteRetriesTheDraftAndEscapeReturnsTheKeys() async throws {
        try await KeyWindowGate.run {
            let vault = try SmokeVault()
            defer { vault.tearDown() }
            let suite = "scout.tests.\(UUID().uuidString)"
            let defaults = try #require(UserDefaults(suiteName: suite))
            defer { defaults.removePersistentDomain(forName: suite) }
            let key = "briefingAgentLauncher"
            defaults.set("session", forKey: key)
            var prompts: [String] = []
            var appearances = 0
            let view = BriefingNoteWindow.page("knowledge-base/people/alex.md", vault: vault)
                .onAppear { appearances += 1 }
                .modifier(AskBar(scoutDirectory: vault.root))
                .defaultAppStorage(defaults)
                .environment(\.askLauncher, { target, prompt in
                    guard case .claudeDesktop(.code(let folder)) = target else {
                        Issue.record("A note with the session choice should open Claude Code")
                        return
                    }
                    #expect(folder == vault.root)
                    prompts.append(prompt)
                    if prompts.count == 1 { throw ClaudeLauncher.LaunchError.urlBuildFailed }
                })
                .environment(\.promptSender, { _, _, _, _ in
                    Issue.record("A note cannot resume a session")
                    return ""
                })
            let window = try await BriefingNoteWindow.open(view)
            defer { window.close() }
            let host = try #require(window.contentView)
            // The page takes the keys once it is laid out: waited for, up to 5 s on CI's runner.
            for _ in 0..<50 where !(window.firstResponder is DSFocusSinkView) { try await Task.sleep(for: .milliseconds(100)) }
            let page = try #require(window.firstResponder as? DSFocusSinkView)
            let event = try #require(NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: .command,
                                                      timestamp: ProcessInfo.processInfo.systemUptime,
                                                      windowNumber: window.windowNumber, context: nil,
                                                      characters: "k", charactersIgnoringModifiers: "k",
                                                      isARepeat: false, keyCode: 40))
            _ = window.performKeyEquivalent(with: event)
            // ⌘K focuses the field a turn or more later; on CI's loaded runner, several. Up to 5 s.
            for _ in 0..<50 where !(window.firstResponder is NSText) { try await Task.sleep(for: .milliseconds(100)) }
            try #require(window.firstResponder is NSText)
            WindowEvents.type("summarize", in: window)
            WindowEvents.press(("\r", UInt16(36)), in: window)
            let error = ClaudeLauncher.LaunchError.urlBuildFailed.localizedDescription
            let failed = try await BriefingNoteWindow.nodes(window, containing: error)
            #expect(failed.shows(error))
            let failedBar = try #require(failed.element("ask-bar"))
            #expect(abs(failedBar.frame.height - 48) <= 1)
            #expect(failed.first { $0.label == "Ask Claude" }?.value == "summarize")
            try #require(await AccessibilityTree.press("ask-send", in: host))
            let sent = try await BriefingNoteWindow.nodes(window, containing: "Sent to Claude")
            let expected = "summarize\n\nAbout: knowledge-base/people/alex.md\nRead this file in this vault before you start."
            #expect(prompts == [expected, expected])
            #expect(sent.shows("Sent to Claude"))
            let sentBar = try #require(sent.element("ask-bar"))
            #expect(abs(sentBar.frame.height - 48) <= 1)
            #expect(sent.element("ask-send")?.isEnabled == false)
            #expect(sent.first { $0.label == "Ask Claude" }?.value == "")
            #expect(defaults.string(forKey: key) == "session")
            _ = window.performKeyEquivalent(with: event)
            // ⌘K focuses the field a turn or more later; on CI's loaded runner, several. Up to 5 s.
            for _ in 0..<50 where !(window.firstResponder is NSText) { try await Task.sleep(for: .milliseconds(100)) }
            try #require(window.firstResponder is NSText)
            WindowEvents.press(("\u{1b}", UInt16(53)), in: window)
            try await Task.sleep(for: .milliseconds(200))
            #expect(appearances == 1)
            #expect(window.firstResponder === page)
        }
    }
}
