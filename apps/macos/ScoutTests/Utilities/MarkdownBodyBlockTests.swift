// ScoutTests/Utilities/MarkdownBodyBlockTests.swift
import Testing
@testable import Scout

@Suite("MarkdownBodyBlock")
struct MarkdownBodyBlockTests {
    @Test func splitsProseAndCode() {
        let body = "First para.\n\nSecond para.\n\n```swift\nlet x = 1\n```"
        let blocks = MarkdownBodyBlock.blocks(from: body)
        #expect(blocks == [
            .prose("First para."),
            .prose("Second para."),
            .code(language: "swift", code: "let x = 1"),
        ])
    }
    @Test func proseOnly() {
        #expect(MarkdownBodyBlock.blocks(from: "just text") == [.prose("just text")])
    }

    // MARK: Headings

    @Test func headingsAtEveryLevelEndTheParagraphBeforeThem() {
        let body = "The request.\n## Status\nTwo of four done.\n### Notes ###\n###### Deep"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .prose("The request."),
            .heading(level: 2, text: "Status"),
            .prose("Two of four done."),
            .heading(level: 3, text: "Notes"),
            .heading(level: 6, text: "Deep"),
        ])
    }

    @Test func aHashWithoutASpaceIsNotAHeading() {
        // A tag or a seven-hash run stays prose.
        #expect(MarkdownBodyBlock.blocks(from: "#PROJ is next") == [.prose("#PROJ is next")])
        #expect(MarkdownBodyBlock.blocks(from: "####### seven") == [.prose("####### seven")])
    }

    @Test func aTrailingHashNeedsASpaceToBeAClosingSequence() {
        #expect(MarkdownBodyBlock.blocks(from: "## Learn C#") == [.heading(level: 2, text: "Learn C#")])
    }

    @Test func aHeadingKeepsItsInlineMarkup() {
        #expect(MarkdownBodyBlock.blocks(from: "## Status of [[projects/demo|the demo]]")
                == [.heading(level: 2, text: "Status of [[projects/demo|the demo]]")])
    }

    @Test func headingsInsideCodeStayCode() {
        #expect(MarkdownBodyBlock.blocks(from: "```\n## not a heading\n- [ ] not a task\n```")
                == [.code(language: nil, code: "## not a heading\n- [ ] not a task")])
    }

    // MARK: Task lists

    @Test func consecutiveTaskLinesFormOneList() {
        let body = "## Status\n- [x] Draft the template\n- [ ] Link it from the index\n* [X] Ask Priya"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .heading(level: 2, text: "Status"),
            .tasks([
                MarkdownTask(checked: true, text: "Draft the template"),
                MarkdownTask(checked: false, text: "Link it from the index"),
                MarkdownTask(checked: true, text: "Ask Priya"),
            ]),
        ])
    }

    @Test func nestedTasksCarryTheirDepth() {
        let body = "- [ ] Parent\n  - [x] Child\n    - [ ] Grandchild\n1. [ ] Numbered"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .tasks([
                MarkdownTask(checked: false, text: "Parent", depth: 0),
                MarkdownTask(checked: true, text: "Child", depth: 1),
                MarkdownTask(checked: false, text: "Grandchild", depth: 2),
                MarkdownTask(checked: false, text: "Numbered", depth: 0),
            ]),
        ])
    }

    /// Depth is the rank of the indent within the list, so 2 spaces, 4 spaces
    /// and tabs each nest one level per step.
    @Test(arguments: ["  ", "    ", "\t"])
    func everyIndentStyleNestsOneLevelPerStep(_ step: String) {
        let body = "- [ ] A\n\(step)- [ ] B\n\(step)\(step)- [ ] C"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .tasks([
                MarkdownTask(checked: false, text: "A", depth: 0),
                MarkdownTask(checked: false, text: "B", depth: 1),
                MarkdownTask(checked: false, text: "C", depth: 2),
            ]),
        ])
    }

    /// One branch indents by 2 spaces, the next by 4: each child is one level down.
    @Test func branchesWithDifferentIndentsNestPerParent() {
        let body = "- [ ] A\n  - [ ] A1\n- [ ] B\n    - [ ] B1\n      - [ ] B1a"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .tasks([
                MarkdownTask(checked: false, text: "A", depth: 0),
                MarkdownTask(checked: false, text: "A1", depth: 1),
                MarkdownTask(checked: false, text: "B", depth: 0),
                MarkdownTask(checked: false, text: "B1", depth: 1),
                MarkdownTask(checked: false, text: "B1a", depth: 2),
            ]),
        ])
    }

    @Test func aCheckboxWithNoTextIsNotATask() {
        #expect(MarkdownBodyBlock.blocks(from: "- [ ]   ") == [.prose("- [ ]")])
    }

    @Test func aBlankLineInsideAListKeepsItTogetherAndProseEndsIt() {
        let body = "Intro.\n- [ ] One\n\n- [ ] Two\nAfter the list."
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .prose("Intro."),
            .tasks([MarkdownTask(checked: false, text: "One"), MarkdownTask(checked: false, text: "Two")]),
            .prose("After the list."),
        ])
    }

    @Test func aPlainBulletOrALinkIsAListItemNotATask() {
        #expect(MarkdownBodyBlock.blocks(from: "- plain bullet\n- [a link](https://example.com)")
                == [.list([MarkdownListItem(marker: nil, text: "plain bullet"),
                           MarkdownListItem(marker: nil, text: "[a link](https://example.com)")])])
    }

    @Test func aTaskKeepsAnAliasedWikilinkForTheInlineRenderer() {
        #expect(MarkdownBodyBlock.blocks(from: "- [ ] Read [[knowledge-base/research-queue/progress/item|Progress log]]")
                == [.tasks([MarkdownTask(checked: false, text: "Read [[knowledge-base/research-queue/progress/item|Progress log]]")])])
    }

    /// The card shape the research phase writes: request, status, open sub-tasks, a log link.
    @Test func aResearchCardRendersAsStructuredBlocks() {
        let body = """
        Add a template for architecture decisions.

        ## Status
        Two of four sub-tasks done; the index link is next.
        - [ ] Link the template from the KB index
        - [ ] Backfill the three existing decisions

        [[knowledge-base/research-queue/progress/2026-01-05-decision-template|Progress log]]
        """
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .prose("Add a template for architecture decisions."),
            .heading(level: 2, text: "Status"),
            .prose("Two of four sub-tasks done; the index link is next."),
            .tasks([
                MarkdownTask(checked: false, text: "Link the template from the KB index"),
                MarkdownTask(checked: false, text: "Backfill the three existing decisions"),
            ]),
            .prose("[[knowledge-base/research-queue/progress/2026-01-05-decision-template|Progress log]]"),
        ])
    }

    // MARK: - prefix(_:characters:)

    @Test func prefixKeepsEverythingUnderBudget() {
        let blocks: [MarkdownBodyBlock] = [.heading(level: 2, text: "Status"), .prose("Short.")]
        let shown = MarkdownBodyBlock.prefix(blocks, characters: 100)
        #expect(shown.blocks == blocks)
        #expect(shown.truncated == false)
    }

    @Test func prefixCutsTheOverflowingBlockAndDropsTheRest() {
        let blocks: [MarkdownBodyBlock] = [.prose("abcde"), .prose("fghij"), .prose("klmno")]
        let shown = MarkdownBodyBlock.prefix(blocks, characters: 7)
        #expect(shown.blocks == [.prose("abcde"), .prose("fg…")])
        #expect(shown.truncated)
    }

    @Test func prefixBoundsAHugeSingleParagraph() {
        // One 9,000-character line, as a long-running lane accumulates.
        let shown = MarkdownBodyBlock.prefix([.prose(String(repeating: "x", count: 9_000))], characters: 1_500)
        #expect(shown.blocks.reduce(0) { $0 + $1.characterCount } <= 1_501)   // + the ellipsis
        #expect(shown.truncated)
    }

    @Test func prefixKeepsWholeTasksOnly() {
        let tasks = [MarkdownTask(checked: true, text: "aaaa"), MarkdownTask(checked: false, text: "bbbb")]
        let shown = MarkdownBodyBlock.prefix([.tasks(tasks)], characters: 6)
        #expect(shown.blocks == [.tasks([tasks[0]])])
        #expect(shown.truncated)
    }

    @Test func prefixWithNoRoomDropsTheBlock() {
        let shown = MarkdownBodyBlock.prefix([.prose("abc"), .code(language: nil, code: "x")], characters: 3)
        #expect(shown.blocks == [.prose("abc")])
        #expect(shown.truncated)
    }
}

// MARK: - Quotes, callouts and cleanup (UI audit R5)

@Suite("MarkdownBodyBlock quotes")
struct MarkdownBodyBlockQuoteTests {
    @Test func blockquoteLinesBecomeOneQuoteWithoutMarkers() {
        let body = "Before.\n> First line\n> second line\n>\n> New paragraph\nAfter."
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .prose("Before."),
            .quote(kind: nil, title: nil, text: "First line\nsecond line\n\nNew paragraph"),
            .prose("After."),
        ])
    }

    @Test func aCalloutCarriesItsKindAndTitle() {
        #expect(MarkdownBodyBlock.blocks(from: "> [!warning] Check the window\n> It moved to 09:30.") == [
            .quote(kind: "warning", title: "Check the window", text: "It moved to 09:30."),
        ])
        // No title on the line: the kind, capitalised.
        #expect(MarkdownBodyBlock.blocks(from: "> [!NOTE]-\n> Folded.") == [
            .quote(kind: "note", title: "Note", text: "Folded."),
        ])
    }

    @Test func nestedMarkersArePeeledAndABlankLineEndsTheQuote() {
        #expect(MarkdownBodyBlock.blocks(from: "> > deep\n\n> next") == [
            .quote(kind: nil, title: nil, text: "deep"),
            .quote(kind: nil, title: nil, text: "next"),
        ])
    }

    @Test func aQuoteInsideCodeStaysCode() {
        #expect(MarkdownBodyBlock.blocks(from: "```\n> not a quote\n```") == [.code(language: nil, code: "> not a quote")])
    }

    @Test func aQuoteEndsATaskList() {
        #expect(MarkdownBodyBlock.blocks(from: "- [ ] One\n> Aside") == [
            .tasks([MarkdownTask(checked: false, text: "One")]),
            .quote(kind: nil, title: nil, text: "Aside"),
        ])
    }

    @Test func mathAndStrayBoldAreCleanedInEveryTextBlock() {
        let body = #"""
        ## Ratio \(\ge 2\)
        Keep it **above
        - [ ] Hold \(\le 3\)
        > Note: \(\approx 1\)
        """#
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .heading(level: 2, text: "Ratio ≥ 2"),
            .prose("Keep it above"),
            .tasks([MarkdownTask(checked: false, text: "Hold ≤ 3")]),
            .quote(kind: nil, title: nil, text: "Note: ≈ 1"),
        ])
    }

    @Test func prefixCutsAQuote() {
        let shown = MarkdownBodyBlock.prefix([.quote(kind: "note", title: "Note", text: "abcdefgh")], characters: 7)
        #expect(shown.blocks == [.quote(kind: "note", title: "Note", text: "abc…")])
        #expect(shown.truncated)
    }

    @MainActor
    @Test func calloutLabelsForVoiceOver() {
        #expect(MarkdownBodyView.calloutLabel("warning") == "Warning")
        #expect(MarkdownBodyView.calloutLabel(nil) == "Callout")
        #expect(MarkdownBodyView.accessibilityPrefix(kind: "warning") == "Warning: ")
        #expect(MarkdownBodyView.accessibilityPrefix(kind: nil) == "Quote: ")
    }
}

@Suite("MarkdownBodyBlock lists")
struct MarkdownBodyBlockListTests {
    private func bullet(_ text: String, _ depth: Int = 0) -> MarkdownListItem {
        MarkdownListItem(marker: nil, text: text, depth: depth)
    }

    @Test func aFlatListIsOneBlockOfItems() {
        #expect(MarkdownBodyBlock.blocks(from: "Waiting on:\n- Sam's numbers\n* Priya's review\n+ The demo") == [
            .prose("Waiting on:"),
            .list([bullet("Sam's numbers"), bullet("Priya's review"), bullet("The demo")]),
        ])
    }

    @Test func anOrderedListKeepsItsNumbers() {
        #expect(MarkdownBodyBlock.blocks(from: "1. Draft the RFC\n2) Send it to Priya\n10. Ship") == [
            .list([MarkdownListItem(marker: "1.", text: "Draft the RFC"),
                   MarkdownListItem(marker: "2)", text: "Send it to Priya"),
                   MarkdownListItem(marker: "10.", text: "Ship")]),
        ])
    }

    @Test func aNestedListNestsByIndent() {
        let body = "- Rollout\n  - Staging\n    - Smoke test\n  - Production\n- Follow-up"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .list([bullet("Rollout"), bullet("Staging", 1), bullet("Smoke test", 2), bullet("Production", 1),
                   bullet("Follow-up")]),
        ])
        // Tabs nest too, one level per step.
        #expect(MarkdownBodyBlock.blocks(from: "- Top\n\t1. Under it") == [
            .list([bullet("Top"), MarkdownListItem(marker: "1.", text: "Under it", depth: 1)]),
        ])
    }

    @Test func anItemKeepsItsInlineMarkupForTheRenderer() {
        #expect(MarkdownBodyBlock.blocks(from: "- Ask [[people/priya|Priya]] about **PROJ-1234** in `#ops`") == [
            .list([bullet("Ask [[people/priya|Priya]] about **PROJ-1234** in `#ops`")]),
        ])
    }

    @Test func anIndentedLineContinuesTheItemAboveAndABlankLineKeepsTheListTogether() {
        let body = "- Sam sends the numbers\n  by Thursday\n\n- Priya reviews\n\nAfter the list."
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .list([bullet("Sam sends the numbers by Thursday"), bullet("Priya reviews")]),
            .prose("After the list."),
        ])
    }

    @Test func textThatOnlyLooksLikeAListStaysProse() {
        #expect(MarkdownBodyBlock.blocks(from: "Waiting on Sam - he said Friday.\nIt was -1 degrees, 1.5 hours.")
                == [.prose("Waiting on Sam - he said Friday.\nIt was -1 degrees, 1.5 hours.")])
        #expect(MarkdownBodyBlock.blocks(from: "Before.\n\n---\n\nAfter.")
                == [.prose("Before."), .prose("---"), .prose("After.")])
        #expect(MarkdownBodyBlock.blocks(from: "- - -") == [.prose("- - -")])
        #expect(MarkdownBodyBlock.blocks(from: "* * *") == [.prose("* * *")])
    }

    @Test func aTaskListAndAListAreApartBlocks() {
        #expect(MarkdownBodyBlock.blocks(from: "- [ ] Book the room\n- Bring the slides") == [
            .tasks([MarkdownTask(checked: false, text: "Book the room")]),
            .list([bullet("Bring the slides")]),
        ])
    }

    /// A hard-wrapped paragraph whose next line starts with a year and a full stop stays prose: only `1.`,
    /// `1)` or a bullet starts a list inside a running paragraph. Any number starts one after a blank line.
    @Test func onlyAOneOrABulletInterruptsAParagraph() {
        #expect(MarkdownBodyBlock.blocks(from: "Priya moved the launch to the end of\n2026. We wait for Sam.")
                == [.prose("Priya moved the launch to the end of\n2026. We wait for Sam.")])
        #expect(MarkdownBodyBlock.blocks(from: "Steps:\n1. Draft\n2. Send") == [
            .prose("Steps:"),
            .list([MarkdownListItem(marker: "1.", text: "Draft"), MarkdownListItem(marker: "2.", text: "Send")]),
        ])
        #expect(MarkdownBodyBlock.blocks(from: "Waiting on:\n- Sam") == [.prose("Waiting on:"), .list([bullet("Sam")])])
        #expect(MarkdownBodyBlock.blocks(from: "Before.\n\n3. Third") == [
            .prose("Before."), .list([MarkdownListItem(marker: "3.", text: "Third")]),
        ])
    }

    /// An unindented line right under an item is more of that item's text (a lazy continuation); a heading
    /// there still starts its own block.
    @Test func anUnindentedLineUnderAnItemContinuesIt() {
        #expect(MarkdownBodyBlock.blocks(from: "- Sam sends the numbers\nby Thursday\n- Priya reviews") == [
            .list([bullet("Sam sends the numbers by Thursday"), bullet("Priya reviews")]),
        ])
        #expect(MarkdownBodyBlock.blocks(from: "- Sam\n## Notes") == [
            .list([bullet("Sam")]), .heading(level: 2, text: "Notes"),
        ])
    }

    /// A task indented under a bullet is one level under it, and a bullet after it under the same parent too.
    @Test func aTaskUnderABulletKeepsItsNesting() {
        #expect(MarkdownBodyBlock.blocks(from: "- Rollout\n  - [ ] Book the room\n  - Staging\n- Follow-up") == [
            .list([bullet("Rollout")]),
            .tasks([MarkdownTask(checked: false, text: "Book the room", depth: 1)]),
            .list([bullet("Staging", 1), bullet("Follow-up")]),
        ])
    }

    /// An indented thematic break under an item is not the item's text.
    /// CommonMark would make "Sam sends the numbers" a heading over the indented `---`; the least surprising
    /// reading here is the item, then a rule, then the paragraph after it.
    @Test func anIndentedRuleIsNotAnItemsText() {
        #expect(MarkdownBodyBlock.blocks(from: "- Sam sends the numbers\n  ---\nAfter.")
                == [.list([bullet("Sam sends the numbers")]), .prose("---"), .prose("After.")])
        #expect(MarkdownBodyBlock.blocks(from: "- Sam sends the numbers\n---\nAfter.")
                == [.list([bullet("Sam sends the numbers")]), .prose("---"), .prose("After.")])
    }

    /// A numbered line right under an item interrupts it only as the item's own list goes on, or as a new list
    /// starting at 1: "2026. We wait" under a bullet is more of the bullet's text, as CommonMark reads it.
    @Test func aYearUnderABulletIsMoreOfItsText() {
        #expect(MarkdownBodyBlock.blocks(from: "- Priya moved the launch to the end of\n2026. We wait for Sam.")
                == [.list([bullet("Priya moved the launch to the end of 2026. We wait for Sam.")])])
        #expect(MarkdownBodyBlock.blocks(from: "- Priya moved the launch to\n  2026. We wait.")
                == [.list([bullet("Priya moved the launch to 2026. We wait.")])])
        // A list's own next number, a new list at 1, and any number after a blank line still start items.
        #expect(MarkdownBodyBlock.blocks(from: "1. Book the room\n2. Send the invite")
                == [.list([MarkdownListItem(marker: "1.", text: "Book the room"),
                           MarkdownListItem(marker: "2.", text: "Send the invite")])])
        #expect(MarkdownBodyBlock.blocks(from: "- Book the room\n1. Send the invite")
                == [.list([bullet("Book the room"), MarkdownListItem(marker: "1.", text: "Send the invite")])])
        #expect(MarkdownBodyBlock.blocks(from: "- Book the room\n\n3. Send the invite")
                == [.list([bullet("Book the room"), MarkdownListItem(marker: "3.", text: "Send the invite")])])
    }

    /// "2026. We wait" right under a task is more of the task's text, as under a bullet: a number not at 1
    /// starts no list there. A list at 1, and a number after a blank line, still do.
    @Test func aYearUnderATaskIsMoreOfItsText() {
        #expect(MarkdownBodyBlock.blocks(from: "- [ ] Book the room\n2026. We wait")
                == [.tasks([MarkdownTask(checked: false, text: "Book the room 2026. We wait")])])
        #expect(MarkdownBodyBlock.blocks(from: "- [ ] One\n\n- [ ] Two\n2026. We wait")
                == [.tasks([MarkdownTask(checked: false, text: "One"),
                            MarkdownTask(checked: false, text: "Two 2026. We wait")])])
        #expect(MarkdownBodyBlock.blocks(from: "- [ ] Book the room\n1. Send the invite")
                == [.tasks([MarkdownTask(checked: false, text: "Book the room")]),
                    .list([MarkdownListItem(marker: "1.", text: "Send the invite")])])
        #expect(MarkdownBodyBlock.blocks(from: "- [ ] Book the room\n\n3. Send the invite")
                == [.tasks([MarkdownTask(checked: false, text: "Book the room")]),
                    .list([MarkdownListItem(marker: "3.", text: "Send the invite")])])
    }

    /// Numbered markers line up: the column is as wide as the widest marker of the list.
    @Test func theMarkerColumnFitsTheWidestNumber() {
        let items = (1...10).map { MarkdownListItem(marker: "\($0).", text: "Step \($0)") }
        #expect(MarkdownBodyView.widestMarker(in: items) == "10.")
        #expect(MarkdownBodyView.widestMarker(in: [bullet("Sam")]) == nil)
        #expect(MarkdownBodyView.widestMarker(in: [MarkdownListItem(marker: "2)", text: "Two"), bullet("Sam")]) == "2)")
    }

    @Test func aListIsCutWithinItsBudget() {
        let shown = MarkdownBodyBlock.prefix([.list([bullet("abc"), bullet("def")])], characters: 4)
        #expect(shown.blocks == [.list([bullet("abc")])])
        #expect(shown.truncated)
    }
}

@Suite("MarkdownBodyBlock tables")
struct MarkdownBodyBlockTableTests {
    @Test func aPipeTableIsATable() {
        let body = "| Decision | Owner |\n|---|---|\n| Keep the current supplier | Alex |"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .table(headers: ["Decision", "Owner"], rows: [["Keep the current supplier", "Alex"]]),
        ])
    }

    @Test func aPipeLineWithoutADelimiterIsProse() {
        #expect(MarkdownBodyBlock.blocks(from: "| not a table |") == [.prose("| not a table |")])
        #expect(MarkdownBodyBlock.blocks(from: "| a | b |\n| c | d |") == [.prose("| a | b |\n| c | d |")])
    }

    @Test func anEscapedPipeStaysInItsCell() {
        let body = "| H | I |\n|---|---|\n| a \\| b | c |"
        #expect(MarkdownBodyBlock.blocks(from: body) == [.table(headers: ["H", "I"], rows: [["a | b", "c"]])])
    }

    @Test func aWikilinkAliasPipeIsNotAColumnSeparator() {
        let body = "| Who | Note |\n|---|---|\n| [[people/priya|Priya]] | ok |"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .table(headers: ["Who", "Note"], rows: [["[[people/priya|Priya]]", "ok"]]),
        ])
    }

    @Test func aTableEndsAtTheFirstOtherLine() {
        let body = "| A | B |\n|---|---|\n| 1 | 2 |\n- next"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .table(headers: ["A", "B"], rows: [["1", "2"]]),
            .list([MarkdownListItem(marker: nil, text: "next")]),
        ])
        #expect(MarkdownBodyBlock.blocks(from: "| A |\n|---|\n| 1 |\n\n| 2 |") == [
            .table(headers: ["A"], rows: [["1"]]),
            .prose("| 2 |"),
        ])
    }

    @Test func aHeaderWithNoBodyRowsIsATable() {
        #expect(MarkdownBodyBlock.blocks(from: "| A | B |\n|---|---|") == [.table(headers: ["A", "B"], rows: [])])
    }

    @Test func aRowIsPaddedOrCutToTheHeaderWidth() {
        let body = "| A | B |\n|---|---|\n| 1 |\n| 1 | 2 | 3 |"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .table(headers: ["A", "B"], rows: [["1", ""], ["1", "2"]]),
        ])
    }

    @Test func alignmentColonsInTheDelimiterRowAreAccepted() {
        let body = "| A | B | C |\n|:---|:---:|---:|\n| 1 | 2 | 3 |"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .table(headers: ["A", "B", "C"], rows: [["1", "2", "3"]]),
        ])
    }

    @Test func aDelimiterRowOfAnotherWidthIsNotATable() {
        #expect(MarkdownBodyBlock.blocks(from: "| A | B |\n|---|\n| 1 | 2 |")
            == [.prose("| A | B |\n|---|\n| 1 | 2 |")])
    }

    @Test func aTableRightAfterAParagraphNeedsNoBlankLine() {
        let body = "Decisions so far:\n| A |\n|---|\n| 1 |"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .prose("Decisions so far:"),
            .table(headers: ["A"], rows: [["1"]]),
        ])
    }

    @Test func aTableLineRightUnderAListItemStaysThatItemsText() {
        // Out of scope: a table inside a list item parses as it did before tables (a continuation line).
        let body = "- item\n| A |\n|---|\n| 1 |"
        let blocks = MarkdownBodyBlock.blocks(from: body)
        #expect(!blocks.contains { if case .table = $0 { true } else { false } }, "\(blocks)")
    }

    @Test func aTableAfterABlankLineUnderAListIsATable() {
        let body = "- item\n\n| A |\n|---|\n| 1 |"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .list([MarkdownListItem(marker: nil, text: "item")]),
            .table(headers: ["A"], rows: [["1"]]),
        ])
    }

    @Test func aTableInCRLFTextIsATable() {
        let body = "| A | B |\r\n|---|---|\r\n| 1 | 2 |\r\n"
        #expect(MarkdownBodyBlock.blocks(from: body) == [.table(headers: ["A", "B"], rows: [["1", "2"]])])
    }

    @Test func aTableWithoutOuterPipesIsATable() {
        let body = "a | b\n--- | ---\n1 | 2\n3 | 4"
        #expect(MarkdownBodyBlock.blocks(from: body) == [.table(headers: ["a", "b"], rows: [["1", "2"], ["3", "4"]])])
    }

    @Test func aPipeLineWithoutADelimiterRowStaysProseWithoutOuterPipes() {
        #expect(MarkdownBodyBlock.blocks(from: "Use a | b here\nand then more") == [.prose("Use a | b here\nand then more")])
    }

    @Test func aRuleUnderALineWithAPipeIsStillARule() {
        // Not a table: the delimiter row needs the header's cell count, and two cells without outer pipes.
        #expect(MarkdownBodyBlock.blocks(from: "a | b\n---") == [.prose("a | b\n---")])
        #expect(MarkdownBodyBlock.blocks(from: "| a |\n---") == [.prose("| a |\n---")])
    }

    @Test func aPipeLineInACodeFenceOrAQuoteIsNotATable() {
        let fenced = MarkdownBodyBlock.blocks(from: "```\n| A |\n|---|\n| 1 |\n```")
        #expect(fenced == [.code(language: nil, code: "| A |\n|---|\n| 1 |")])
        let quoted = MarkdownBodyBlock.blocks(from: "> | A |\n> |---|\n> | 1 |")
        #expect(!quoted.contains { if case .table = $0 { true } else { false } }, "\(quoted)")
    }

    @Test func aTaskLineDirectlyAboveATableLeavesTheTableATable() {
        let body = "- [ ] check the numbers\n| A |\n|---|\n| 1 |"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .tasks([MarkdownTask(checked: false, text: "check the numbers")]),
            .table(headers: ["A"], rows: [["1"]]),
        ])
    }

    @Test func aPipeInsideInlineCodeStillSplitsTheCell() {
        // As GitHub reads it: only `\|` keeps a pipe in a cell, backticks or not.
        let body = "| A | B |\n|---|---|\n| `a | b` | c |"
        #expect(MarkdownBodyBlock.blocks(from: body) == [.table(headers: ["A", "B"], rows: [["`a", "b`"]])])
        let escaped = "| A | B |\n|---|---|\n| `a \\| b` | c |"
        #expect(MarkdownBodyBlock.blocks(from: escaped) == [.table(headers: ["A", "B"], rows: [["`a | b`", "c"]])])
    }

    @Test func twoTablesWithABlankLineBetweenAreTwoTables() {
        let body = "| A |\n|---|\n| 1 |\n\n| B |\n|---|\n| 2 |"
        #expect(MarkdownBodyBlock.blocks(from: body) == [
            .table(headers: ["A"], rows: [["1"]]),
            .table(headers: ["B"], rows: [["2"]]),
        ])
    }

    @Test func aRowEndsAtAHeadingAQuoteAListAFenceOrARule() {
        let head = "| A |\n|---|\n| 1 |\n"
        #expect(MarkdownBodyBlock.blocks(from: head + "## A | B") == [
            .table(headers: ["A"], rows: [["1"]]), .heading(level: 2, text: "A | B"),
        ])
        #expect(MarkdownBodyBlock.blocks(from: head + "> a | b") == [
            .table(headers: ["A"], rows: [["1"]]), .quote(kind: nil, title: nil, text: "a | b"),
        ])
        #expect(MarkdownBodyBlock.blocks(from: head + "- x | y") == [
            .table(headers: ["A"], rows: [["1"]]), .list([MarkdownListItem(marker: nil, text: "x | y")]),
        ])
        #expect(MarkdownBodyBlock.blocks(from: head + "- [ ] x | y") == [
            .table(headers: ["A"], rows: [["1"]]), .tasks([MarkdownTask(checked: false, text: "x | y")]),
        ])
        #expect(MarkdownBodyBlock.blocks(from: head + "```sh | x\nls\n```") == [
            .table(headers: ["A"], rows: [["1"]]), .code(language: "sh | x", code: "ls"),
        ])
        #expect(MarkdownBodyBlock.blocks(from: head + "---") == [.table(headers: ["A"], rows: [["1"]]), .prose("---")])
    }
}
