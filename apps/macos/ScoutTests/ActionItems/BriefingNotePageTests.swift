import AppKit
import SwiftUI
import Testing
import WebKit
@testable import Scout

/// Uses the same key-window gate, accessibility tree and reader probe as the neighbouring window tests.
@MainActor
enum BriefingNoteWindow {
    static var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }

    static func open<V: View>(_ view: V) async throws -> NSWindow {
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1100, height: 800),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = NSHostingView(rootView: view
            .environment(\.calendar, calendar).environment(\.locale, Locale(identifier: "en_US"))
            .frame(width: 1100, height: 800))
        window.makeKeyAndOrderFront(nil)
        try await Task.sleep(for: .milliseconds(400))
        return window
    }

    static func page(_ target: String, vault: SmokeVault) -> some View {
        BriefingNotePage(target: target, scoutDirectory: vault.root, crumbs: [], onBack: {}, onCrumb: { _ in },
                         openNote: { _ in }, openInKnowledgeBase: { _ in }, loadsIndex: false)
            .environmentObject(vault.state.knowledgeBaseService)
    }

    static func nodes(_ window: NSWindow, containing text: String) async throws -> [AccessibilityTree.Node] {
        var nodes: [AccessibilityTree.Node] = []
        for _ in 0..<50 {  // up to 5 s: the page reads its note off the main actor
            nodes = await AccessibilityTree.nodes(in: try #require(window.contentView))
            if nodes.shows(text) { break }
            try await Task.sleep(for: .milliseconds(100))
        }
        return nodes
    }

    static func click(_ label: String, in window: NSWindow) async throws {
        let nodes = try await Self.nodes(window, containing: label)
        let node = try #require(nodes.first { ($0.role == "AXButton" || $0.role == "AXLink") && $0.label.hasPrefix(label) })
        try #require(node.frame != .zero)
        WindowEvents.click(window.convertPoint(fromScreen: NSPoint(x: node.frame.midX, y: node.frame.midY)), in: window)
        try await Task.sleep(for: .milliseconds(400))
    }

    static func assertReadOnlyNote(_ window: NSWindow, text: String) async throws {
        #expect(await KBMapLifecycleTests.readerText(in: window, containing: text))
        let nodes = try await Self.nodes(window, containing: "Open in Obsidian")
        #expect(nodes.shows("Open in Obsidian"))
        #expect(!nodes.shows("Open in Knowledge Base"))
        func webs(_ view: NSView) -> [WKWebView] {
            (view as? WKWebView).map { [$0] } ?? view.subviews.flatMap(webs)
        }
        let root = try #require(window.contentView)
        let web = try #require(webs(root).first)
        let readOnly = try await web.evaluateJavaScript("document.body.classList.contains('read-only')")
        #expect(readOnly as? Bool == true)
    }
}

@MainActor
@Suite("Briefing note page", .serialized)
struct BriefingNotePageTests {
    @Test func missingNoteSaysNotFound() async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        await vault.state.knowledgeBaseService.reparseAndWait()
        try await KeyWindowGate.run {
            let window = try await BriefingNoteWindow.open(BriefingNoteWindow.page("missing", vault: vault))
            defer { window.close() }
            let nodes = try await BriefingNoteWindow.nodes(window, containing: "This note was not found.")
            #expect(nodes.shows("This note was not found."))
            #expect(nodes.shows("Open in Obsidian"))
            #expect(!nodes.shows("This note could not be read."))
        }
    }

    @Test func existingUnreadableNoteIsNotMissing() async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        // Index the names without readable text, so this tests read errors rather than cached recovery.
        for path in ["XI7391.md", "knowledge-base/people/alex.md"] {
            try Data([0xff, 0xfe, 0xff]).write(to: vault.root.appendingPathComponent(path))
        }
        await vault.state.knowledgeBaseService.reparseAndWait()
        try await KeyWindowGate.run {
            for path in ["XI7391.md", "knowledge-base/people/alex.md"] {
                try Data([0xff, 0xfe, 0xff]).write(to: vault.root.appendingPathComponent(path))
                let window = try await BriefingNoteWindow.open(BriefingNoteWindow.page(path, vault: vault))
                let nodes = try await BriefingNoteWindow.nodes(window, containing: "This note could not be read.")
                #expect(nodes.shows("This note could not be read."))
                #expect(!nodes.shows("This note was not found."))
                #expect(nodes.shows("Open in Obsidian"))
                window.close()
            }
        }
    }

    @Test func escapingPathsAreRefused() async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        try await KeyWindowGate.run {
            let outside = vault.root.deletingLastPathComponent().appendingPathComponent(UUID().uuidString + ".md")
            defer { try? FileManager.default.removeItem(at: outside) }
            try "Private text".write(to: outside, atomically: true, encoding: .utf8)
            try FileManager.default.createSymbolicLink(at: vault.root.appendingPathComponent("XI7391.md"),
                                                      withDestinationURL: outside)
            for target in ["../outside.md", outside.path, "XI7391"] {
                let window = try await BriefingNoteWindow.open(BriefingNoteWindow.page(target, vault: vault))
                let nodes = try await BriefingNoteWindow.nodes(window, containing: "This note cannot be opened.")
                #expect(nodes.shows("This note cannot be opened."))
                #expect(!nodes.shows("Private text"))
                #expect(!nodes.shows("Open in Obsidian"))
                #expect(!nodes.shows("Open in Knowledge Base"))
                window.close()
            }
        }
    }

    @Test func unindexedNoteUsesModificationDate() async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        try await KeyWindowGate.run {
            let url = vault.root.appendingPathComponent("XI7391.md")
            try "---\nupdated: 2020-01-01\ntype: person\n---\nWaiting on Sam".write(to: url, atomically: true, encoding: .utf8)
            let modified = BriefingNoteWindow.calendar.date(from: DateComponents(year: 2026, month: 12, day: 8))!
            try FileManager.default.setAttributes([.modificationDate: modified], ofItemAtPath: url.path)
            let window = try await BriefingNoteWindow.open(BriefingNoteWindow.page("XI7391", vault: vault))
            defer { window.close() }
            let nodes = try await BriefingNoteWindow.nodes(window, containing: "December 8, 2026")
            #expect(nodes.shows("Updated"))
            #expect(nodes.shows("December 8, 2026"))
            #expect(!nodes.shows("Kind"))
            #expect(!nodes.shows("person note"))
        }
    }

    @Test func indexedNoteUsesIndexFacts() async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        try "---\ntype: person\nupdated: 2026-12-08\n---\nAlex".write(
            to: vault.root.appendingPathComponent("knowledge-base/people/alex.md"), atomically: true, encoding: .utf8)
        // Outside the window gate: a reparse took most of a minute on CI's runner, with every window test waiting.
        await vault.state.knowledgeBaseService.reparseAndWait()
        try await KeyWindowGate.run {
            let window = try await BriefingNoteWindow.open(BriefingNoteWindow.page("people/alex", vault: vault))
            defer { window.close() }
            let nodes = try await BriefingNoteWindow.nodes(window, containing: "Open in Knowledge Base")
            #expect(nodes.shows("Kind"))
            #expect(nodes.shows("Person"))
            #expect(nodes.shows("December 8, 2026"))
            #expect(nodes.shows("Open in Knowledge Base"))
        }
    }

    @Test func unindexedNoteDoesNotWaitForIndex() async throws {
        let vault = try SmokeVault()
        defer { vault.tearDown() }
        try await KeyWindowGate.run {
            try "Waiting on Sam".write(to: vault.root.appendingPathComponent("XI7391.md"), atomically: true, encoding: .utf8)
            #expect(vault.state.knowledgeBaseService.state == .idle)
            let window = try await BriefingNoteWindow.open(BriefingNoteWindow.page("XI7391", vault: vault))
            defer { window.close() }
            try await BriefingNoteWindow.assertReadOnlyNote(window, text: "Waiting on Sam")
            #expect(vault.state.knowledgeBaseService.state == .idle)
        }
    }
}
