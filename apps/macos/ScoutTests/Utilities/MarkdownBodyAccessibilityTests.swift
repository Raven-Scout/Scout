// ScoutTests/Utilities/MarkdownBodyAccessibilityTests.swift
import SwiftUI
import Testing
@testable import Scout

/// What VoiceOver reads for a quote or callout in a card body (UI audit R5):
/// the kind first, then the title and the body, read from the real
/// accessibility tree. On macOS 27 a combined label took nothing from the
/// selectable texts, so a callout read "Warning: " alone; the label is now
/// spelled out, and read once.
@MainActor
@Suite("MarkdownBodyView accessibility", .serialized)
struct MarkdownBodyAccessibilityTests {
    private func nodes(_ blocks: [MarkdownBodyBlock]) async -> [AccessibilityTree.Node] {
        await AccessibilityTree.nodes(of: MarkdownBodyView(blocks: blocks).frame(width: 600))
    }

    @Test("a callout reads its kind, its title and its body")
    func calloutReadsTitleAndBody() async {
        let all = await nodes([.quote(kind: "warning", title: "Check the window", text: "It moved to the afternoon.")])
        let node = all.first { $0.label.contains("Check the window") }
        #expect(node != nil, "\(all)")
        #expect(node?.label.hasPrefix("Warning: ") == true, "\(all)")
        #expect(node?.label.contains("It moved to the afternoon.") == true, "\(all)")
        #expect(node?.value.contains("It moved to the afternoon.") == false, "the body is read twice: \(all)")
    }

    @Test("a plain quote reads \"Quote\" and then its text")
    func quoteReadsItsText() async {
        let all = await nodes([.quote(kind: nil, title: nil, text: "Ship it on Friday.")])
        let node = all.first { $0.label.contains("Ship it on Friday.") }
        #expect(node != nil, "\(all)")
        #expect(node?.label.hasPrefix("Quote: ") == true, "\(all)")
        #expect(node?.value.contains("Ship it on Friday.") == false, "the text is read twice: \(all)")
    }

    // Its "Done"/"Not done" value isn't asserted: the tree reads no value
    // from a combined row of selectable text on macOS 26, before this fix
    // as after it.
    @Test("a task row is labelled with its text, as it shows")
    func taskRowReadsItsText() async {
        let all = await nodes([.tasks([MarkdownTask(checked: false, text: "Send the **draft**"),
                                       MarkdownTask(checked: true, text: "Book the room")])])
        #expect(all.contains { $0.label == "Send the draft" }, "\(all)")
        #expect(all.contains { $0.label == "Book the room" }, "\(all)")
        #expect(!all.contains { $0.label.contains("**") }, "the label carries markdown: \(all)")
    }

    @Test("the label reads the text as it shows, without its markdown")
    func labelDropsMarkdown() {
        #expect(MarkdownBodyView.accessibilityLabel(kind: "tip", title: "**Do** this", text: "See [[alex]] _today_.")
                == "Tip: Do this, See alex today.")
        #expect(MarkdownBodyView.accessibilityLabel(kind: nil, title: nil, text: "Ship it.") == "Quote: Ship it.")
        #expect(MarkdownBodyView.accessibilityLabel(kind: "note", title: "Only a title", text: "") == "Note: Only a title")
    }

    @Test("a list item reads its text, a wikilink's name in it, and no raw marker")
    func aListItemReadsItsText() async {
        let all = await nodes([.list([
            MarkdownListItem(marker: nil, text: "Ask [[people/priya|Priya]] for the numbers"),
            MarkdownListItem(marker: "2.", text: "Ship it", depth: 1),
        ])]).map(\.label)
        #expect(all.contains { $0.contains("Ask") && $0.contains("Priya") && $0.contains("for the numbers") }, "\(all)")
        #expect(!all.contains { $0.contains("- Ask") || $0.contains("[[") }, "\(all)")
        #expect(all.contains { $0.contains("2.") && $0.contains("Ship it") }, "\(all)")
    }
}
