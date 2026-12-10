import Testing
import Foundation
@testable import Scout

/// The meeting file a run writes (`plugin/phases/core/meeting-prep.md`, Step 2), filled in.
@Suite("Meeting file")
struct MeetingFileTests {
    static let template = """
        ---
        type: meeting-occurrence
        date: 2026-12-08
        ---
        # Platform standup \u{2014} 2026-12-08

        **Time:** 09:30
        **Attendees:** Alex, Priya

        ## Prep

        ### Since Last Session (2026-12-01)
        - PROJ-1234 moved to review.
        - Sam shipped the retry fix.

        ### Open Action Items from Last Session

        ### Next Session Notes (from inbox)
        - Ask Sam about the release date.

        ### Suggested Talking Points
        - Release plan
        - On-call rota

        ***

        ## Notes

        <!-- Write your notes here during or after the meeting -->

        ***

        ## Synthesis

        <!-- Scout fills this after the meeting during consolidation -->

        """

    private func lines(_ text: String) -> [String] { text.components(separatedBy: "\n") }

    /// The lines of the `## heading` section up to the next `## ` heading (rules included).
    private func section(_ heading: String, in text: String) -> [String] {
        let all = lines(text)
        guard let start = all.firstIndex(where: { $0.hasPrefix(heading) }) else { return [] }
        let rest = all[(start + 1)...]
        let end = rest.firstIndex(where: { $0.hasPrefix("## ") }) ?? all.endIndex
        return Array(all[(start + 1)..<end])
    }

    @Test func readsThePhaseTemplate() {
        let file = MeetingFile(text: Self.template)
        #expect(file.title == "Platform standup")
        #expect(file.time == "09:30")
        #expect(file.attendees == "Alex, Priya")
        #expect(file.hasPrep)
        #expect(file.prep.map(\.heading) == [
            "Since Last Session (2026-12-01)", "Open Action Items from Last Session",
            "Next Session Notes (from inbox)", "Suggested Talking Points",
        ])
        #expect(file.prep[0].body == "- PROJ-1234 moved to review.\n- Sam shipped the retry fix.")
        #expect(file.notes == "")
        #expect(file.noteCount == 0)
        #expect(file.synthesis == "")
    }

    @Test func aPartStopsAtTheRule() {
        let last = MeetingFile(text: Self.template).prep[3]
        #expect(last.body == "- Release plan\n- On-call rota")
        #expect(!last.body.contains("***"))
        #expect(!last.body.contains("## Notes"))
    }

    @Test func anEmptyPartHasAnEmptyRangeAfterItsHeading() {
        let file = MeetingFile(text: Self.template)
        let heading = lines(Self.template).firstIndex(of: "### Open Action Items from Last Session")!
        #expect(file.prep[1].lines.isEmpty)
        #expect(file.prep[1].lines.lowerBound == heading + 1)
        #expect(file.prep[1].body == "")
    }

    @Test func notesLeaveOutTheirPlaceholder() {
        let text = Self.template.replacingOccurrences(
            of: "<!-- Write your notes here during or after the meeting -->",
            with: "<!-- Write your notes here during or after the meeting -->\nTomas needs two more days.")
        let file = MeetingFile(text: text)
        #expect(file.notes == "Tomas needs two more days.")
        #expect(file.noteCount == 1)
    }

    @Test func aMultiLineCommentIsLeftOut() {
        let file = MeetingFile(text: "# Sync\n\n## Notes\n\n<!--\nfill me\n-->\nreal\n")
        #expect(file.notes == "real")
        #expect(file.noteCount == 1)
    }

    @Test func synthesisKeepsItsTables() {
        let text = Self.template.replacingOccurrences(
            of: "<!-- Scout fills this after the meeting during consolidation -->",
            with: """
                **Completed by Scout:** 2026-12-08 11:00 CET
                **Sources:** Manual notes

                ### Decisions Made
                | Decision | Owner | Also updated in |
                |----------|-------|-----------------|
                | Ship on Friday | Priya | [[platform-decisions]] |
                """)
        let synthesis = MeetingFile(text: text).synthesis
        #expect(synthesis.hasPrefix("**Completed by Scout:**"))
        #expect(synthesis.contains("| Decision | Owner | Also updated in |"))
        #expect(synthesis.hasSuffix("| Ship on Friday | Priya | [[platform-decisions]] |"))
    }

    @Test func aTitleLosesItsDate() {
        #expect(MeetingFile(text: "# Platform standup \u{2014} 2026-12-08\n").title == "Platform standup")
        #expect(MeetingFile(text: "# Platform standup - 2026-12-08\n").title == "Platform standup")
        #expect(MeetingFile(text: "# 1:1 with Priya\n").title == "1:1 with Priya")
        #expect(MeetingFile(text: "## Notes\nreal\n").title == nil)
    }

    @Test func editingAPartChangesOnlyItsLines() {
        let original = lines(Self.template)
        let part = MeetingFile(text: Self.template).prep[0]
        let edited = MeetingFile.replacing(lines: part.lines, in: Self.template, with: "- One\n- Two",
                                              expected: part.body, heading: part.heading)!
        let after = lines(edited.text)
        #expect(Array(after[..<part.lines.lowerBound]) == Array(original[..<part.lines.lowerBound]))
        #expect(Array(after[edited.lines.upperBound...]) == Array(original[part.lines.upperBound...]))
        #expect(Array(after[edited.lines]) == ["- One", "- Two"])
        #expect(MeetingFile(text: edited.text).prep[0].body == "- One\n- Two")
    }

    @Test func anEmptyPartTakesTextAfterItsHeading() {
        let part = MeetingFile(text: Self.template).prep[1]
        let edited = MeetingFile.replacing(lines: part.lines, in: Self.template, with: "- Book the room",
                                              expected: "", heading: part.heading)!.text
        let after = lines(edited)
        let heading = after.firstIndex(of: "### Open Action Items from Last Session")!
        #expect(after[heading + 1] == "- Book the room")
        #expect(MeetingFile(text: edited).prep[1].body == "- Book the room")
        #expect(MeetingFile(text: edited).prep.map(\.heading) == MeetingFile(text: Self.template).prep.map(\.heading))
    }

    @Test func theRangeFollowsAGrowingEdit() {
        let text = "## Prep\n\n### Agenda\n- One\n\n### Next\n- Keep\n"
        let part = MeetingFile(text: text).prep[0]
        #expect(part.lines.count == 1)
        let grown = MeetingFile.replacing(lines: part.lines, in: text, with: "- One\n- Two\n- Three",
                                           expected: "- One", heading: "Agenda")!
        #expect(grown.lines.count == 3)
        let shrunk = MeetingFile.replacing(lines: grown.lines, in: grown.text, with: "x",
                                            expected: "- One\n- Two\n- Three", heading: "Agenda")!
        #expect(shrunk.lines.count == 1)
        let file = MeetingFile(text: shrunk.text)
        #expect(file.prep[0].body == "x")
        #expect(file.prep[1].heading == "Next")
        #expect(file.prep[1].body == "- Keep")
        #expect(shrunk.text == "## Prep\n\n### Agenda\nx\n\n### Next\n- Keep\n")
    }

    @Test func notesAreWrittenUnderTheirPlaceholder() {
        let edited = MeetingFile.replacingNotes(in: Self.template, with: "Tomas needs two more days.").text
        #expect(section("## Notes", in: edited) == [
            "", "<!-- Write your notes here during or after the meeting -->", "", "Tomas needs two more days.", "",
            "***", "",
        ])
        #expect(MeetingFile(text: edited).notes == "Tomas needs two more days.")
        let synthesisStart = { (text: String) in text.range(of: "***\n\n## Synthesis")!.lowerBound }
        #expect(edited[synthesisStart(edited)...] == Self.template[synthesisStart(Self.template)...])
        #expect(edited[..<edited.range(of: "## Notes")!.lowerBound]
            == Self.template[..<Self.template.range(of: "## Notes")!.lowerBound])

        // A second edit replaces the notes, the placeholder stays once.
        let again = MeetingFile.replacingNotes(in: edited, with: "Tomas needs three more days.\nPriya agrees.").text
        #expect(section("## Notes", in: again) == [
            "", "<!-- Write your notes here during or after the meeting -->", "",
            "Tomas needs three more days.", "Priya agrees.", "", "***", "",
        ])
        #expect(MeetingFile(text: again).noteCount == 2)
        // Clearing them leaves the placeholder as the template had it.
        #expect(MeetingFile.replacingNotes(in: again, with: "").text == Self.template)
    }

    @Test func aFileWithoutNotesGetsThem() {
        let withoutNotes = """
            # Sync

            ## Prep

            ### Agenda
            - Scope

            ***

            ## Synthesis

            Done.

            """
        let edited = MeetingFile.replacingNotes(in: withoutNotes, with: "A note").text
        #expect(edited.contains("***\n\n## Notes\n\nA note\n\n***\n\n## Synthesis"))
        #expect(edited == withoutNotes.replacingOccurrences(
            of: "***\n\n## Synthesis", with: "***\n\n## Notes\n\nA note\n\n***\n\n## Synthesis"))
        #expect(MeetingFile(text: edited).notes == "A note")
        #expect(MeetingFile(text: edited).synthesis == "Done.")

        let bare = "# Sync\n\n## Prep\n\n### Agenda\n- Scope\n"
        let added = MeetingFile.replacingNotes(in: bare, with: "A note").text
        #expect(added == bare + "\n## Notes\n\nA note\n")
        #expect(MeetingFile(text: added).prep[0].body == "- Scope")

        let noNewline = "# Sync\n- Scope"
        #expect(MeetingFile.replacingNotes(in: noNewline, with: "A note").text
            == noNewline + "\n\n## Notes\n\nA note\n")
        let unchanged = MeetingFile.replacingNotes(in: bare, with: "")
        #expect(unchanged.text == bare)
        #expect(unchanged.lines == nil)
    }

    @Test func aFileOutsideTheTemplate() {
        let file = MeetingFile(text: "# Kickoff\n\n## Agenda\n- Scope\n\n## Decisions\n- Ship it")
        #expect(file.title == "Kickoff")
        #expect(!file.hasPrep)
        #expect(file.prep.map(\.heading) == ["Agenda", "Decisions"])
        #expect(file.prep.map(\.body) == ["- Scope", "- Ship it"])
        #expect(file.notes == "")
        #expect(file.synthesis == "")
    }

    @Test func linesBeforeTheFirstHeadingAreAnUnheadedPart() {
        let file = MeetingFile(text: "# Kickoff\n**Time:** 10:00\n\nBring the draft.\n\n## Agenda\n- Scope\n")
        #expect(file.time == "10:00")
        #expect(file.prep.map(\.heading) == [nil, "Agenda"])
        #expect(file.prep[0].body == "Bring the draft.")
    }

    @Test func aSubheadingInACodeBlockIsNotAHeading() {
        let file = MeetingFile(text: "## Prep\n\n### Agenda\n```sh\n### run this\n***\n```\n\n### Next\n- Keep\n")
        #expect(file.prep.map(\.heading) == ["Agenda", "Next"])
        #expect(file.prep[0].body == "```sh\n### run this\n***\n```")
    }

    @Test func frontmatterAndCRLFStayAsTheyWere() {
        let crlf = Self.template.replacingOccurrences(of: "\n", with: "\r\n")
        let file = MeetingFile(text: crlf)
        #expect(file.title == "Platform standup")
        #expect(file.time == "09:30")
        #expect(file.prep[0].body == "- PROJ-1234 moved to review.\n- Sam shipped the retry fix.")

        let edited = MeetingFile.replacing(lines: file.prep[0].lines, in: crlf, with: "- One\n- Two",
                                           expected: file.prep[0].body, heading: file.prep[0].heading)!
        #expect(edited.text.hasPrefix("---\r\ntype: meeting-occurrence\r\ndate: 2026-12-08\r\n---\r\n"))
        let all = lines(edited.text)
        #expect(all.dropLast().allSatisfy { $0.hasSuffix("\r") })
        #expect(all.last == "")
        #expect(edited.text == crlf.replacingOccurrences(
            of: "- PROJ-1234 moved to review.\r\n- Sam shipped the retry fix.", with: "- One\r\n- Two"))
        #expect(MeetingFile(text: edited.text).prep[0].body == "- One\n- Two")

        let noted = MeetingFile.replacingNotes(in: crlf, with: "A note").text
        #expect(noted.contains("-->\r\n\r\nA note\r\n\r\n***\r\n"))
        #expect(lines(noted).dropLast().allSatisfy { $0.hasSuffix("\r") })
        #expect(MeetingFile(text: noted).notes == "A note")
    }

    // MARK: - Writes driven as an editor drives them

    /// What a person might type into Notes: rules, headings, a comment with text after it, an unclosed fence.
    static let typed = [
        "a\n---\nb", "a\n***\nb", "* * *", "#", "# X", "#XI7391", "## X", "<!-- x --> y\nz", "```\ncode",
        "~~~\ncode", "***bold***", "",
    ]

    /// The template with LF line ends, with CRLF, and without a final line break.
    static let templates = [
        template, template.replacingOccurrences(of: "\n", with: "\r\n"), String(template.dropLast()),
    ]

    private func trimmedNote(_ note: String) -> String {
        note.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Every prefix of `note` written in turn, each with the range the previous write returned.
    private func typing(_ note: String, into text: String) -> (text: String, lines: Range<Int>?) {
        guard !note.isEmpty else { return MeetingFile.replacingNotes(in: text, with: note) }
        var written = ""
        var state: (text: String, lines: Range<Int>?) = (text, nil)
        for length in 1...note.count {
            let prefix = String(note.prefix(length))
            if let range = state.lines {
                guard let next = MeetingFile.replacingNotes(lines: range, in: state.text, with: prefix,
                                                            expected: written) else {
                    Issue.record("a write of \(prefix.debugDescription) was refused")
                    return state
                }
                state = (next.text, next.lines)
            } else {
                state = MeetingFile.replacingNotes(in: state.text, with: prefix)
            }
            written = prefix
        }
        return state
    }

    /// `after` equals `before` outside `old` (in `before`) and `new` (in `after`), line ends included.
    private func onlyChanged(_ old: Range<Int>, _ new: Range<Int>, before: String, after: String) -> Bool {
        let original = lines(before), edited = lines(after)
        return Array(original[..<old.lowerBound]) == Array(edited[..<new.lowerBound])
            && Array(original[old.upperBound...]) == Array(edited[new.upperBound...])
    }

    @Test(arguments: typed)
    func aNoteReadsBackAndNothingElseMoves(note: String) throws {
        for template in Self.templates {
            let region = try #require(MeetingFile(text: template).notesLines)
            let written = MeetingFile.replacingNotes(in: template, with: note)
            let range = try #require(written.lines)
            let file = MeetingFile(text: written.text)
            #expect(file.notes == trimmedNote(note), "\(note.debugDescription)")
            #expect(file.notesLines == range)
            #expect(onlyChanged(region, range, before: template, after: written.text), "\(note.debugDescription)")
        }
    }

    @Test(arguments: typed)
    func typingANoteWritesWhatOneWriteDoes(note: String) {
        for template in Self.templates {
            let once = MeetingFile.replacingNotes(in: template, with: note)
            let typed = typing(note, into: template)
            #expect(typed.text == once.text, "\(note.debugDescription)")
            #expect(typed.lines == once.lines)
        }
    }

    @Test(arguments: typed)
    func typingANoteLeavesPrepAndSynthesisAlone(note: String) {
        for template in Self.templates {
            let original = MeetingFile(text: template)
            let typed = typing(note, into: template).text
            let file = MeetingFile(text: typed)
            #expect(file.prep == original.prep, "\(note.debugDescription)")
            #expect(file.synthesis == original.synthesis)
            #expect(file.others == original.others)
            let synthesis = { (text: String) in text[text.range(of: "## Synthesis")!.lowerBound...] }
            #expect(synthesis(typed) == synthesis(template))
            #expect(typed.components(separatedBy: "## Notes").count == 2)
        }
    }

    @Test func aWriteAfterTheSeparatorIsAlsoTyped() {
        // A Notes section that already holds every kind of line keeps them through another typed note.
        let busy = MeetingFile.replacingNotes(in: Self.template, with: "## X\n```\n<!-- y -->\n---").text
        let typed = typing("more", into: busy).text
        #expect(MeetingFile(text: typed).notes == "more")
        #expect(MeetingFile(text: typed).synthesis == "")
    }

    @Test func anUnclosedFenceInAPartKeepsTheFile() throws {
        let original = MeetingFile(text: Self.template)
        for (after, part) in [("- On-call rota\n", 3), ("- Sam shipped the retry fix.\n", 0)] {
            let fenced = Self.template.replacingOccurrences(of: after, with: after + "```\n")
            let file = MeetingFile(text: fenced)
            #expect(file.prep.map(\.heading) == original.prep.map(\.heading), "fence in part \(part)")
            #expect(file.prep[part].body.hasSuffix("```"))
            #expect(file.notes == "")
            #expect(file.synthesis == "")
            let notes = try #require(file.notesLines)
            let written = MeetingFile.replacingNotes(in: fenced, with: "A note")
            #expect(written.lines == notes.lowerBound..<(notes.lowerBound + 3))
            #expect(written.text.components(separatedBy: "## Notes").count == 2)
            #expect(MeetingFile(text: written.text).notes == "A note")
            #expect(MeetingFile(text: written.text).prep.map(\.heading) == original.prep.map(\.heading))
        }
    }

    @Test func aShellBlockInAPartStaysOnePart() {
        let block = "```sh\n# comment\n## not a heading\n### nor this\n***\necho hi\n```"
        let text = Self.template.replacingOccurrences(of: "- On-call rota\n", with: "- On-call rota\n" + block + "\n")
        let file = MeetingFile(text: text)
        #expect(file.prep.map(\.heading) == MeetingFile(text: Self.template).prep.map(\.heading))
        #expect(file.prep[3].body == "- Release plan\n- On-call rota\n" + block)
        #expect(file.others.isEmpty)
        #expect(file.title == "Platform standup")
    }

    @Test func aFenceThatNeverClosesIsText() {
        let file = MeetingFile(text: "# Sync\n\n## Synthesis\n\n```\n### Decisions\n- Ship it\n")
        #expect(file.synthesis == "```\n### Decisions\n- Ship it")
        let closed = MeetingFile(text: "## Prep\n\n### A\n````\n```\n### B\n````\n### C\n- c\n")
        #expect(closed.prep.map(\.heading) == ["A", "C"])
        let open = MeetingFile(text: "## Prep\n\n### A\n```\n### B\n- b\n\n## Notes\n\n```\nn\n")
        #expect(open.prep.map(\.heading) == ["A", "B"])
        #expect(open.notes == "```\nn")
    }

    @Test func aStaleRangeIsRefused() throws {
        let file = MeetingFile(text: Self.template)
        let part = file.prep[0]
        #expect(MeetingFile.replacing(lines: part.lines, in: Self.template, with: "x", expected: "- Other",
                                      heading: part.heading) == nil)
        let all = lines(Self.template).count
        #expect(MeetingFile.replacing(lines: all..<(all + 1), in: Self.template, with: "x", expected: "",
                                      heading: nil) == nil)

        let grown = try #require(MeetingFile.replacing(lines: part.lines, in: Self.template,
                                                       with: "- One\n- Two\n- Three\n- Four", expected: part.body,
                                                       heading: part.heading))
        #expect(MeetingFile.replacing(lines: file.prep[2].lines, in: grown.text, with: "x",
                                      expected: file.prep[2].body, heading: file.prep[2].heading) == nil)
        // An empty part's range after an earlier part grew: nothing to compare, its heading is not above it.
        #expect(MeetingFile.replacing(lines: file.prep[1].lines, in: grown.text, with: "x", expected: "",
                                      heading: file.prep[1].heading) == nil)
        #expect(MeetingFile.replacing(lines: file.prep[1].lines, in: Self.template, with: "x", expected: "",
                                      heading: file.prep[1].heading) != nil)
        let notes = try #require(file.notesLines)
        #expect(MeetingFile.replacingNotes(lines: notes, in: grown.text, with: "x", expected: "") == nil)
        #expect(MeetingFile.replacingNotes(lines: notes, in: Self.template, with: "x", expected: "y") == nil)
        #expect(MeetingFile.replacingNotes(lines: all..<all, in: Self.template, with: "x", expected: "") == nil)
    }

    @Test func aMixedLineEndFileWritesBackItself() {
        var mixed = lines(Self.template)
        for index in mixed.indices.dropLast() where index % 2 == 0 { mixed[index] += "\r" }
        let text = mixed.joined(separator: "\n")
        let file = MeetingFile(text: text)
        #expect(file.prep.count == 4)
        for part in file.prep {
            #expect(MeetingFile.replacing(lines: part.lines, in: text, with: part.body, expected: part.body,
                                          heading: part.heading)?.text
                == text)
        }
        #expect(MeetingFile.replacingNotes(in: text, with: file.notes).text == text)
    }

    @Test func aCommentTypedAmongTheNotesIsANote() {
        let text = Self.template.replacingOccurrences(
            of: "<!-- Write your notes here during or after the meeting -->\n",
            with: "<!-- Write your notes here during or after the meeting -->\n\nreal\n<!-- mine -->\nmore\n")
        let file = MeetingFile(text: text)
        #expect(file.notes == "real\n<!-- mine -->\nmore")
        #expect(file.noteCount == 3)
        #expect(MeetingFile.replacingNotes(in: text, with: file.notes).text == text)
    }

    @Test func notesBeforeTheirPlaceholderStayWhereTheyAre() {
        let text = "# Sync\n\n## Notes\n\nfirst\n\n<!-- Write here -->\n\n## Synthesis\n"
        let file = MeetingFile(text: text)
        #expect(file.notes == "first\n\n<!-- Write here -->")
        #expect(MeetingFile.replacingNotes(in: text, with: file.notes).text == text)
    }

    @Test func aRuleTypedLastBeforeSynthesisIsTheSeparator() {
        // The documented ambiguity: with no separator of its own, a last-line rule reads as one.
        let file = MeetingFile(text: "## Notes\n\na\n---\n\n## Synthesis\n")
        #expect(file.notes == "a")
    }

    @Test func headingsAndHeaderValues() {
        let file = MeetingFile(text: "#  \n**Time:**\n**Attendees:**  Alex \n\n  ## Notes ##\n\nreal\n")
        #expect(file.title == nil)
        #expect(file.time == nil)
        #expect(file.attendees == "Alex")
        #expect(file.notes == "real")
        #expect(MeetingFile(text: "## Agenda\n- a\n# Later\n").title == nil)
        #expect(MeetingFile(text: "   # Indented title\n").title == "Indented title")
        #expect(MeetingFile(text: "    # Code, not a title\n").title == nil)
    }

    @Test func unknownSectionsAreShown() {
        let text = Self.template + "## Agenda\n- Scope\n\n# Appendix\nraw\n"
        let file = MeetingFile(text: text)
        #expect(file.others.map(\.heading) == ["Agenda", "Appendix"])
        #expect(file.others.map(\.body) == ["- Scope", "raw"])
        #expect(file.synthesis == "")
    }

    @Test func aSectionHeadingTypedIntoAPartSplitsIt() throws {
        let part = MeetingFile(text: Self.template).prep[3]
        let edited = try #require(MeetingFile.replacing(lines: part.lines, in: Self.template,
                                                        with: "- Release plan\n## Risks\n- Late", expected: part.body,
                                                        heading: part.heading))
        let file = MeetingFile(text: edited.text)
        #expect(file.prep.last?.heading == "Suggested Talking Points")
        #expect(file.prep.last?.body == "- Release plan")
        #expect(file.others.map(\.heading) == ["Risks"])
        #expect(file.others.first?.body == "- Late")
    }

    static let coverageFixtures = [
        template,
        template.replacingOccurrences(of: "\n***\n\n## Notes", with: "\nA stray line\n\n***\nAfter a rule\n\n## Notes")
            + "## Agenda\n- Scope\n\n# Appendix\nraw\n",
        "# Kickoff\n\nBring the draft.\n\n## Agenda\n- Scope\n\n## Decisions\n- Ship it\n\n## Notes\n\nreal\n",
        "# Sync\nIntro line\n\n## Prep\n\n### A\n- a\n\n## Notes\n\nn\n\n## Synthesis\n\ns\n\n## Extra\nx\n",
    ]

    @Test(arguments: coverageFixtures)
    func everyLineIsShownOrStructure(text: String) {
        let file = MeetingFile(text: text)
        var shown = Set<String>()
        for body in file.prep.map(\.body) + file.others.map(\.body) + [file.notes, file.synthesis] {
            shown.formUnion(body.components(separatedBy: "\n"))
        }
        let headings = Set(file.prep.compactMap(\.heading) + file.others.compactMap(\.heading)
            + ["Prep", "Notes", "Synthesis"])
        let bodyStart = text.hasPrefix("---") ? lines(text).dropFirst().firstIndex(of: "---")! + 1 : 0
        for line in lines(text)[bodyStart...] where !line.allSatisfy(\.isWhitespace) {
            let heading = line.drop { $0 == "#" }.trimmingCharacters(in: .whitespaces)
            let covered = shown.contains(line)
                || (line.hasPrefix("#") && headings.contains(heading))
                || (line.hasPrefix("# ") && file.title.map { heading.hasPrefix($0) } == true)
                || line.hasPrefix("**Time:**") || line.hasPrefix("**Attendees:**")
                || line == "***"
                || (line.hasPrefix("<!--") && line.hasSuffix("-->"))
            #expect(covered, "\(line.debugDescription) is not shown")
        }
    }
}
