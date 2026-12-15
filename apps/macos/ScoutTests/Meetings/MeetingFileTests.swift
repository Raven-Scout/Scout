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

    // MARK: - Edit sessions

    /// One write through a fresh part session.
    private func writePart(_ index: Int, of text: String, _ body: String) -> String? {
        var edit = MeetingFile.PartEdit(part: MeetingFile(text: text).prep[index], in: text)
        return edit?.write(body, into: text)
    }

    /// A Notes session, nil for a file that cannot take notes.
    private func openNotes(_ text: String) -> MeetingFile.NotesEdit? { MeetingFile.NotesEdit.open(in: text) }

    /// One write through a fresh Notes session.
    private func writeNotes(_ notes: String, in text: String) -> String? {
        guard var edit = openNotes(text) else { return nil }
        return edit.write(notes, into: text)
    }

    /// Every prefix of `note` written in turn through one Notes session, then, with `deleting`, every shorter
    /// prefix back to nothing.
    private func typing(_ note: String, into text: String, deleting: Bool = false) -> String? {
        guard var edit = openNotes(text) else {
            Issue.record("no Notes session for \(text.debugDescription)")
            return nil
        }
        guard !note.isEmpty else { return edit.write("", into: text) }
        var lengths = Array(1...note.count)
        if deleting { lengths += (0..<note.count).reversed() }
        var current = text
        for length in lengths {
            let prefix = String(note.prefix(length))
            guard let next = edit.write(prefix, into: current) else {
                Issue.record("a write of \(prefix.debugDescription) was refused")
                return nil
            }
            current = next
        }
        return current
    }

    @Test func editingAPartChangesOnlyItsLines() throws {
        let original = lines(Self.template)
        let part = MeetingFile(text: Self.template).prep[0]
        let edited = try #require(writePart(0, of: Self.template, "- One\n- Two"))
        let after = lines(edited)
        #expect(Array(after[..<part.lines.lowerBound]) == Array(original[..<part.lines.lowerBound]))
        #expect(Array(after[(part.lines.lowerBound + 2)...]) == Array(original[part.lines.upperBound...]))
        #expect(MeetingFile(text: edited).prep[0].body == "- One\n- Two")
    }

    @Test func anEmptyPartTakesTextAfterItsHeading() throws {
        let edited = try #require(writePart(1, of: Self.template, "- Book the room"))
        let after = lines(edited)
        let heading = after.firstIndex(of: "### Open Action Items from Last Session")!
        #expect(after[heading + 1] == "- Book the room")
        #expect(MeetingFile(text: edited).prep[1].body == "- Book the room")
        #expect(MeetingFile(text: edited).prep.map(\.heading) == MeetingFile(text: Self.template).prep.map(\.heading))
    }

    @Test func theRangeFollowsAGrowingEdit() throws {
        let text = "## Prep\n\n### Agenda\n- One\n\n### Next\n- Keep\n"
        var edit = try #require(MeetingFile.PartEdit(part: MeetingFile(text: text).prep[0], in: text))
        let grownWritten = edit.write("- One\n- Two\n- Three", into: text)
        let grown = try #require(grownWritten)
        #expect(grown == "## Prep\n\n### Agenda\n- One\n- Two\n- Three\n\n### Next\n- Keep\n")
        // A heading typed into the part does not move its bounds while the edit lasts.
        let typedWritten = edit.write("- One\n### Not yet a part\n- Three", into: grown)
        let typed = try #require(typedWritten)
        let shrunkWritten = edit.write("x", into: typed)
        let shrunk = try #require(shrunkWritten)
        #expect(shrunk == "## Prep\n\n### Agenda\nx\n\n### Next\n- Keep\n")
        let file = MeetingFile(text: shrunk)
        #expect(file.prep.map(\.heading) == ["Agenda", "Next"])
        #expect(file.prep[1].body == "- Keep")
    }

    @Test func notesAreWrittenUnderTheirPlaceholder() throws {
        let edited = try #require(writeNotes("Tomas needs two more days.", in: Self.template))
        #expect(section("## Notes", in: edited) == [
            "", "<!-- Write your notes here during or after the meeting -->", "", "Tomas needs two more days.", "",
            "***", "",
        ])
        #expect(MeetingFile(text: edited).notes == "Tomas needs two more days.")
        let synthesisStart = { (text: String) in text.range(of: "***\n\n## Synthesis")!.lowerBound }
        #expect(edited[synthesisStart(edited)...] == Self.template[synthesisStart(Self.template)...])
        #expect(edited[..<edited.range(of: "## Notes")!.lowerBound]
            == Self.template[..<Self.template.range(of: "## Notes")!.lowerBound])

        // A later session replaces the notes, the placeholder stays once.
        let again = try #require(writeNotes("Tomas needs three more days.\nPriya agrees.", in: edited))
        #expect(section("## Notes", in: again) == [
            "", "<!-- Write your notes here during or after the meeting -->", "",
            "Tomas needs three more days.", "Priya agrees.", "", "***", "",
        ])
        #expect(MeetingFile(text: again).noteCount == 2)
        // Clearing them leaves the placeholder as the template had it.
        #expect(writeNotes("", in: again) == Self.template)
    }

    static let placeholder = "<!-- Write your notes here during or after the meeting -->"

    @Test func aFileWithoutNotesGetsThem() throws {
        let withoutNotes = """
            # Sync

            ## Prep

            ### Agenda
            - Scope

            ***

            ## Synthesis

            Done.

            """
        let notes = "## Notes\n\n\(Self.placeholder)\n\nA note\n\n"
        let edited = try #require(writeNotes("A note", in: withoutNotes))
        #expect(edited == withoutNotes.replacingOccurrences(
            of: "***\n\n## Synthesis", with: "***\n\n" + notes + "***\n\n## Synthesis"))
        #expect(MeetingFile(text: edited).notes == "A note")
        #expect(MeetingFile(text: edited).synthesis == "Done.")

        let bare = "# Sync\n\n## Prep\n\n### Agenda\n- Scope\n"
        let added = try #require(writeNotes("A note", in: bare))
        #expect(added == bare + "\n" + notes.dropLast())
        #expect(MeetingFile(text: added).prep[0].body == "- Scope")

        let noNewline = "# Sync\n- Scope"
        #expect(writeNotes("A note", in: noNewline) == noNewline + "\n\n" + notes.dropLast())
        #expect(writeNotes("", in: bare) == bare)

        // The session that added the section keeps writing into it.
        var edit = try #require(openNotes(bare))
        let firstWritten = edit.write("A", into: bare)
        let first = try #require(firstWritten)
        let secondWritten = edit.write("A note", into: first)
        let second = try #require(secondWritten)
        #expect(second == added)
        // A section that appeared since the session opened is not added twice.
        var late = try #require(openNotes(bare))
        let result1 = late.write("B", into: added)
        #expect(result1 == nil)
    }

    @Test func aCommentTypedAsTheFirstNoteStaysANote() throws {
        let text = "# Sync\n\n## Notes\n\n## Synthesis\n"
        let typed = try #require(typing("<!-- x -->", into: text))
        #expect(MeetingFile(text: typed).notes == "<!-- x -->")
        #expect(typed == "# Sync\n\n## Notes\n\n\(Self.placeholder)\n\n<!-- x -->\n\n## Synthesis\n")
        #expect(typed.components(separatedBy: Self.placeholder).count == 2)
        #expect(writeNotes("<!-- x -->", in: text) == typed)
    }

    @Test func typingThenDeletingRestoresTheFile() throws {
        let notesLast = "# Sync\n\n## Notes\n\n\(Self.placeholder)\n\n"
        #expect(typing("abc", into: notesLast, deleting: true) == notesLast)
        for template in Self.templates {
            #expect(typing("a\n---\nb", into: template, deleting: true) == template)
        }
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

    @Test func textAboveTheTitleKeepsTheTextBelowIt() {
        let file = MeetingFile(text: "Moved from Tuesday\n# Weekly\n**Time:** 10:00\n\nAgenda: budget\n\n## Notes")
        #expect(file.title == "Weekly")
        #expect(file.time == "10:00")
        #expect(file.prep.map(\.body) == ["Moved from Tuesday", "Agenda: budget"])
    }

    @Test func aSubheadingInACodeBlockIsNotAHeading() {
        let file = MeetingFile(text: "## Prep\n\n### Agenda\n```sh\n### run this\n***\n```\n\n### Next\n- Keep\n")
        #expect(file.prep.map(\.heading) == ["Agenda", "Next"])
        #expect(file.prep[0].body == "```sh\n### run this\n***\n```")
    }

    @Test func frontmatterAndCRLFStayAsTheyWere() throws {
        let crlf = Self.template.replacingOccurrences(of: "\n", with: "\r\n")
        let file = MeetingFile(text: crlf)
        #expect(file.title == "Platform standup")
        #expect(file.time == "09:30")
        #expect(file.prep[0].body == "- PROJ-1234 moved to review.\n- Sam shipped the retry fix.")

        let edited = try #require(writePart(0, of: crlf, "- One\n- Two"))
        #expect(edited.hasPrefix("---\r\ntype: meeting-occurrence\r\ndate: 2026-12-08\r\n---\r\n"))
        let all = lines(edited)
        #expect(all.dropLast().allSatisfy { $0.hasSuffix("\r") })
        #expect(all.last == "")
        #expect(edited == crlf.replacingOccurrences(
            of: "- PROJ-1234 moved to review.\r\n- Sam shipped the retry fix.", with: "- One\r\n- Two"))
        #expect(MeetingFile(text: edited).prep[0].body == "- One\n- Two")

        let noted = try #require(writeNotes("A note", in: crlf))
        #expect(noted.contains("-->\r\n\r\nA note\r\n\r\n***\r\n"))
        #expect(lines(noted).dropLast().allSatisfy { $0.hasSuffix("\r") })
        #expect(MeetingFile(text: noted).notes == "A note")
    }

    // MARK: - Notes typed as an editor types them

    /// What a person might type into Notes: rules, headings, a comment with text after it, an unclosed fence,
    /// and a `## Synthesis` line (the documented exception, pinned in `aTypedSynthesisHeadingEndsTheNotes`).
    static let typed = [
        "a\n---\nb", "a\n***\nb", "* * *", "#", "# X", "#XI7391", "## X", "<!-- x --> y\nz", "```\ncode",
        "~~~\ncode", "***bold***", "", "## Synthesis\nb",
    ]

    /// The template with LF line ends, with CRLF, and without a final line break.
    static let templates = [
        template, template.replacingOccurrences(of: "\n", with: "\r\n"), String(template.dropLast()),
    ]

    /// The notes as the API reads them back: whitespace-only lines at either end left out, nothing else.
    private func readBack(_ note: String) -> String {
        var all = note.components(separatedBy: "\n")
        while let first = all.first, first.allSatisfy(\.isWhitespace) { all.removeFirst() }
        while let last = all.last, last.allSatisfy(\.isWhitespace) { all.removeLast() }
        return all.joined(separator: "\n")
    }

    /// `after` equals `before` outside `old` (in `before`) and `new` (in `after`), line ends included.
    private func onlyChanged(_ old: Range<Int>, _ new: Range<Int>, before: String, after: String) -> Bool {
        let original = lines(before), edited = lines(after)
        return Array(original[..<old.lowerBound]) == Array(edited[..<new.lowerBound])
            && Array(original[old.upperBound...]) == Array(edited[new.upperBound...])
    }

    private static func hasSynthesisLine(_ note: String) -> Bool {
        note.components(separatedBy: "\n").contains("## Synthesis")
    }

    @Test(arguments: typed.filter { !hasSynthesisLine($0) })
    func aNoteReadsBackAndNothingElseMoves(note: String) throws {
        for template in Self.templates {
            let region = try #require(MeetingFile(text: template).notesLines)
            let written = try #require(writeNotes(note, in: template))
            let file = MeetingFile(text: written)
            let range = try #require(file.notesLines)
            #expect(file.notes == readBack(note), "\(note.debugDescription)")
            #expect(onlyChanged(region, range, before: template, after: written), "\(note.debugDescription)")
        }
    }

    @Test(arguments: typed)
    func typingANoteWritesWhatOneWriteDoes(note: String) {
        for template in Self.templates {
            #expect(typing(note, into: template) == writeNotes(note, in: template), "\(note.debugDescription)")
        }
    }

    @Test(arguments: typed)
    func typingANoteLeavesPrepAndSynthesisAlone(note: String) throws {
        for template in Self.templates {
            let original = MeetingFile(text: template)
            let typed = try #require(typing(note, into: template))
            let file = MeetingFile(text: typed)
            #expect(file.prep == original.prep, "\(note.debugDescription)")
            let synthesis = { (text: String) in
                text[text.range(of: "## Synthesis", options: .backwards)!.lowerBound...]
            }
            #expect(synthesis(typed) == synthesis(template))
            #expect(typed.components(separatedBy: "## Notes").count == 2)
            if !Self.hasSynthesisLine(note) {
                #expect(file.synthesis == original.synthesis)
                #expect(file.others == original.others)
            }
        }
    }

    @Test func aTypedSynthesisHeadingEndsTheNotes() throws {
        // The documented exception: a "## Synthesis" line typed into Notes is the Synthesis heading on the next
        // read. Every byte of the real Synthesis stays; it reads as an extra section.
        for template in Self.templates {
            let typed = try #require(typing("## Synthesis\nb", into: template))
            let file = MeetingFile(text: typed)
            #expect(file.notes == "")
            #expect(file.synthesis == "b")
            #expect(file.others.map(\.heading) == ["Synthesis"])
            #expect(file.others.map(\.body) == ["<!-- Scout fills this after the meeting during consolidation -->"])
        }
    }

    @Test func aWriteAfterTheSeparatorIsAlsoTyped() throws {
        // A Notes section that already holds every kind of line keeps them through another typed note.
        let busy = try #require(writeNotes("## X\n```\n<!-- y -->\n---", in: Self.template))
        let typed = try #require(typing("more", into: busy))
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
            let written = try #require(writeNotes("A note", in: fenced))
            #expect(written.components(separatedBy: "## Notes").count == 2)
            #expect(MeetingFile(text: written).notes == "A note")
            #expect(MeetingFile(text: written).prep.map(\.heading) == original.prep.map(\.heading))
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

    @Test func aStaleSessionIsRefused() throws {
        let file = MeetingFile(text: Self.template)
        // A part that no longer holds what was read is not opened.
        let changed = Self.template.replacingOccurrences(of: "- Sam shipped", with: "- Priya shipped")
        #expect(MeetingFile.PartEdit(part: file.prep[0], in: changed) == nil)

        // Sessions opened on the same text: one grows an earlier part, the later ones are stale.
        var notes = try #require(openNotes(Self.template))
        var empty = try #require(MeetingFile.PartEdit(part: file.prep[1], in: Self.template))
        var later = try #require(MeetingFile.PartEdit(part: file.prep[2], in: Self.template))
        var first = try #require(MeetingFile.PartEdit(part: file.prep[0], in: Self.template))
        let grownWritten = first.write("- One\n- Two\n- Three\n- Four", into: Self.template)
        let grown = try #require(grownWritten)
        let result2 = later.write("x", into: grown)
        #expect(result2 == nil)
        let result3 = empty.write("x", into: grown)
        #expect(result3 == nil)
        let result4 = notes.write("x", into: grown)
        #expect(result4 == nil)
        // A refused write leaves the session as it was.
        let result5 = empty.write("x", into: Self.template)
        #expect(result5 != nil)
        let result6 = notes.write("x", into: Self.template)
        #expect(result6 != nil)
    }

    @Test func aStaleUnheadedPartIsRefused() throws {
        let text = "### A\nx\n\n***\n\nloose text\n\n### B"
        let file = MeetingFile(text: text)
        #expect(file.prep.map(\.heading) == ["A", nil, "B"])
        var loose = try #require(MeetingFile.PartEdit(part: file.prep[1], in: text))
        let clearedWritten = loose.write("", into: text)
        let cleared = try #require(clearedWritten)
        var first = try #require(MeetingFile.PartEdit(part: MeetingFile(text: cleared).prep[0], in: cleared))
        let grownWritten = first.write("x\ny\nz", into: cleared)
        let grown = try #require(grownWritten)
        let result7 = loose.write("again", into: grown)
        #expect(result7 == nil)
        let result8 = loose.write("again", into: cleared)
        #expect(result8 == "### A\nx\n\n***\n\nagain\n\n### B")
    }

    // MARK: - A session is valid for one text

    @Test func twoSessionsOnOneFile() throws {
        let file = MeetingFile(text: Self.template)
        for index in file.prep.indices {
            let body = file.prep[index].body + "\nadd"
            var part = try #require(MeetingFile.PartEdit(part: file.prep[index], in: Self.template))
            var notes = try #require(openNotes(Self.template))
            let notedWritten = notes.write("n1\nn2", into: Self.template)
            let noted = try #require(notedWritten)
            // The part's lines sit above Notes and did not move: the session is stale all the same.
            let stalePart = part.write(body, into: noted)
            #expect(stalePart == nil, "part \(index) after a notes write")
            // A refused session still writes to the text it was opened on.
            let grownWritten = part.write(body, into: Self.template)
            let grown = try #require(grownWritten)
            let staleNotes = notes.write("n1", into: grown)
            #expect(staleNotes == nil, "notes after part \(index) grew")
            // Reopened on the current text, the write lands.
            var reopened = try #require(openNotes(grown))
            let landed = reopened.write("n1", into: grown)
            #expect(landed.map { MeetingFile(text: $0).notes } == "n1")
            #expect(landed.map { MeetingFile(text: $0).prep[index].body } == readBack(body))
        }
    }

    @Test func aFileChangedUnderneathIsRefused() throws {
        let file = MeetingFile(text: Self.template)
        // A run wrote the Synthesis while the editors were open: no edited line moved.
        let synthesized = Self.template.replacingOccurrences(
            of: "<!-- Scout fills this after the meeting during consolidation -->", with: "Decided: ship on Friday.")
        var notes = try #require(openNotes(Self.template))
        var part = try #require(MeetingFile.PartEdit(part: file.prep[0], in: Self.template))
        let staleNotes = notes.write("x", into: synthesized)
        #expect(staleNotes == nil)
        let stalePart = part.write("x", into: synthesized)
        #expect(stalePart == nil)

        // The same characters in other bytes are another text.
        let composed = Self.template + "caf\u{E9}\n", decomposed = Self.template + "cafe\u{301}\n"
        #expect(composed == decomposed)
        var exact = try #require(openNotes(composed))
        let otherBytes = exact.write("x", into: decomposed)
        #expect(otherBytes == nil)
        let sameBytes = exact.write("x", into: composed)
        #expect(sameBytes != nil)
        var exactPart = try #require(MeetingFile.PartEdit(part: MeetingFile(text: composed).prep[0], in: composed))
        let otherPartBytes = exactPart.write("x", into: decomposed)
        #expect(otherPartBytes == nil)
        let samePartBytes = exactPart.write("x", into: composed)
        #expect(samePartBytes != nil)
    }

    @Test func aNoOpWriteKeepsTheSession() throws {
        var notes = try #require(openNotes(Self.template))
        let untouched = notes.write("", into: Self.template)
        #expect(untouched == Self.template)
        let firstWritten = notes.write("a", into: Self.template)
        let first = try #require(firstWritten)
        let again = notes.write("a", into: first)
        #expect(again == first)
        let next = notes.write("ab", into: first)
        #expect(next.map { MeetingFile(text: $0).notes } == "ab")

        let part = MeetingFile(text: Self.template).prep[0]
        var edit = try #require(MeetingFile.PartEdit(part: part, in: Self.template))
        let same = edit.write(part.body, into: Self.template)
        #expect(same == Self.template)
        let editedWritten = edit.write("x", into: Self.template)
        let edited = try #require(editedWritten)
        let sameAgain = edit.write("x", into: edited)
        #expect(sameAgain == edited)
        let back = edit.write(part.body, into: edited)
        #expect(back == Self.template)
    }

    @Test func theStaleRangesOfTheReviewsAreRefused() throws {
        // A repeated rule: the cleared last part's range, after the first part grew by two lines.
        let rules = "## Prep\n### A\na\n***\nL1\n***\nL2\n"
        let lastPart = try #require(MeetingFile(text: rules).prep.last)
        var last = try #require(MeetingFile.PartEdit(part: lastPart, in: rules))
        let clearedWritten = last.write("", into: rules)
        let cleared = try #require(clearedWritten)
        var first = try #require(MeetingFile.PartEdit(part: MeetingFile(text: cleared).prep[0], in: cleared))
        let grownWritten = first.write("a\nG\nG", into: cleared)
        let grown = try #require(grownWritten)
        let staleLast = last.write("NEW", into: grown)
        #expect(staleLast == nil)

        // A duplicated heading: the empty second "A", after "X" grew by two lines.
        let twins = "## Prep\n### X\nx\n### A\na\n### A\n### B\nb\n"
        let parts = MeetingFile(text: twins).prep
        #expect(parts.map(\.heading) == ["X", "A", "A", "B"])
        var second = try #require(MeetingFile.PartEdit(part: parts[2], in: twins))
        var top = try #require(MeetingFile.PartEdit(part: parts[0], in: twins))
        let widerWritten = top.write("x\nG1\nG2", into: twins)
        let wider = try #require(widerWritten)
        let staleSecond = second.write("QQ", into: wider)
        #expect(staleSecond == nil)

        // The template with a comment line in its last part: Notes, after the first part grew by six lines.
        let commented = Self.template.replacingOccurrences(
            of: "- On-call rota\n", with: "- On-call rota\n<!-- from inbox -->\n")
        let opening = MeetingFile(text: commented).prep[0]
        for growth in 1...8 {
            var notes = try #require(openNotes(commented))
            var part = try #require(MeetingFile.PartEdit(part: opening, in: commented))
            let longerWritten = part.write(opening.body + String(repeating: "\nG", count: growth), into: commented)
            let longer = try #require(longerWritten)
            let staleNotes = notes.write("my note", into: longer)
            #expect(staleNotes == nil, "the first part grew by \(growth)")
        }
    }

    // MARK: - Small ones

    @Test func aCRLFFileEndingAtNotesIsRestored() {
        for text in ["x\r\n## Notes", "x\r\n## Notes\r\n\r\n<!-- ph -->", "x\r\n\r\n## Synthesis\r\ns"] {
            #expect(typing("a", into: text, deleting: true) == text, "\(text.debugDescription)")
            #expect(typing("a\nb", into: text, deleting: true) == text, "\(text.debugDescription)")
        }
    }

    @Test func aPlaceholderIsAddedOnlyAboveACommentThatWouldReadAsOne() throws {
        let bare = "# Sync\n\n## Notes\n\n## Synthesis\n"
        // A first line that is not a whole comment line is text on reload: no placeholder.
        for note in ["<!-- x --> y\nz", "<!-- open", "<!-- open\nnever closed", "<!-- x --> y"] {
            let written = try #require(typing(note, into: bare))
            #expect(!written.contains(Self.placeholder), "\(note.debugDescription)")
            #expect(MeetingFile(text: written).notes == note, "\(note.debugDescription)")
        }
        // A comment over several lines would read as the placeholder too.
        let several = try #require(typing("<!--\nmine\n-->\nmore", into: bare))
        #expect(MeetingFile(text: several).notes == "<!--\nmine\n-->\nmore")
        #expect(several.components(separatedBy: Self.placeholder).count == 2)
        // Notes that already start with a comment that is text keep growing without one.
        for text in ["## Notes\n\n<!-- c --> tail\n", "## Notes\n<!-- open\n"] {
            let notes = MeetingFile(text: text).notes
            var edit = try #require(openNotes(text))
            let longerWritten = edit.write(notes + "\nadded", into: text)
            let longer = try #require(longerWritten)
            #expect(!longer.contains(Self.placeholder), "\(text.debugDescription)")
            #expect(MeetingFile(text: longer).notes == notes + "\nadded")
            let back = edit.write(notes, into: longer)
            #expect(back == text)
        }
        // Deleting back to nothing takes the placeholder the session added away again.
        for note in ["<!-- x -->", "<!-- x -->\nreal note", "<!--\nmine\n-->"] {
            #expect(typing(note, into: bare, deleting: true) == bare, "\(note.debugDescription)")
            var edit = try #require(openNotes("## Notes\n\nfirst\n"))
            let commentWritten = edit.write(note, into: "## Notes\n\nfirst\n")
            let comment = try #require(commentWritten)
            #expect(comment.contains(Self.placeholder))
            let empty = edit.write("", into: comment)
            #expect(empty == "## Notes\n", "\(note.debugDescription)")
        }
        // A section the session added goes with its last note.
        let without = "# Sync\n\n## Prep\n\n### Agenda\n- Scope\n"
        #expect(typing("A note", into: without, deleting: true) == without)
    }

    @Test func aFileOpeningWithALoneRuleIsReadOnly() throws {
        // A first line "---" with no second one is a rule. One more "---" anywhere (the copy of the separator a
        // new Notes section gets, or one typed) would turn everything above it into frontmatter.
        for text in ["---\n# T\nfoo\n", "---\n\n## Synthesis\ns\n", "---\n# T\nfoo\n\n## Notes\n\nn\n"] {
            #expect(openNotes(text) == nil, "\(text.debugDescription)")
            for part in MeetingFile(text: text).prep {
                #expect(MeetingFile.PartEdit(part: part, in: text) == nil, "\(text.debugDescription)")
            }
        }
        #expect(MeetingFile(text: "---\n# T\nfoo\n").prep.map(\.body) == ["foo"])
        // Frontmatter that closes is no obstacle.
        #expect(openNotes(Self.template) != nil)
        #expect(MeetingFile.PartEdit(part: MeetingFile(text: Self.template).prep[0], in: Self.template) != nil)

        // A part on the file's first line cannot leave a "---" there.
        let top = "Bring the draft.\n---\nmore\n---\n\n## Notes\n"
        var edit = try #require(MeetingFile.PartEdit(part: MeetingFile(text: top).prep[0], in: top))
        let emptied = edit.write("", into: top)
        #expect(emptied == nil)
        let ruled = edit.write("---\nx", into: top)
        #expect(ruled == nil)
        let fine = edit.write("Bring it.\n---", into: top)
        #expect(fine == "Bring it.\n---\n---\nmore\n---\n\n## Notes\n")
    }

    // MARK: - A header line is shown once

    @Test func aHeaderLineIsShownOnce() {
        let above = MeetingFile(text: "Moved from Tuesday\n# Weekly\n**Time:** 10:00\n\nAgenda: budget\n\n## Notes")
        #expect(above.title == "Weekly")
        #expect(above.time == "10:00")
        #expect(above.prep.map(\.body) == ["Moved from Tuesday", "Agenda: budget"])
        #expect(above.others.isEmpty)

        let time = MeetingFile(text: "text t1\n**Time:** 9 t2")
        #expect(time.time == "9 t2")
        #expect(time.prep.map(\.body) == ["text t1"])

        let title = MeetingFile(text: "### h t1\n# title t2\n## Prep")
        #expect(title.title == "title t2")
        #expect(title.prep.isEmpty)
        #expect(title.others.map(\.body) == ["### h t1"])

        // Between the header lines, and with Prep: each stretch of text is its own part.
        let between = MeetingFile(
            text: "one\n# T\ntwo\n**Attendees:** Alex\nthree\n**Time:** 9\nfour\n## Prep\n### A\na\n")
        #expect(between.attendees == "Alex")
        #expect(between.time == "9")
        #expect(between.others.map(\.body) == ["one", "two", "three", "four"])
        #expect(between.prep.map(\.body) == ["a"])

        // A Time line with no value, and a second one, are not header values: they are text.
        let empty = MeetingFile(text: "# T\n**Time:**\n**Time:** 9\n**Time:** 10\n\n## Notes")
        #expect(empty.time == "9")
        #expect(empty.prep.map(\.body) == ["**Time:**", "**Time:** 10"])
    }

    @Test func aMixedLineEndFileWritesBackItself() {
        var mixed = lines(Self.template)
        for index in mixed.indices.dropLast() where index % 2 == 0 { mixed[index] += "\r" }
        let text = mixed.joined(separator: "\n")
        let file = MeetingFile(text: text)
        #expect(file.prep.count == 4)
        for index in file.prep.indices {
            #expect(writePart(index, of: text, file.prep[index].body) == text)
        }
        #expect(writeNotes(file.notes, in: text) == text)
    }

    @Test func aCommentTypedAmongTheNotesIsANote() {
        let text = Self.template.replacingOccurrences(
            of: "\(Self.placeholder)\n", with: "\(Self.placeholder)\n\nreal\n<!-- mine -->\nmore\n")
        let file = MeetingFile(text: text)
        #expect(file.notes == "real\n<!-- mine -->\nmore")
        #expect(file.noteCount == 3)
        #expect(writeNotes(file.notes, in: text) == text)
    }

    @Test func notesBeforeTheirPlaceholderStayWhereTheyAre() {
        let text = "# Sync\n\n## Notes\n\nfirst\n\n<!-- Write here -->\n\n## Synthesis\n"
        let file = MeetingFile(text: text)
        #expect(file.notes == "first\n\n<!-- Write here -->")
        #expect(writeNotes(file.notes, in: text) == text)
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
        #expect(file.prep.map(\.body) == ["**Time:**"])
        #expect(MeetingFile(text: "## Agenda\n- a\n# Later\n").title == nil)
        #expect(MeetingFile(text: "   # Indented title\n").title == "Indented title")
        #expect(MeetingFile(text: "    # Code, not a title\n").title == nil)
        #expect(MeetingFile(text: "# \u{2014} 2026-12-11\n").title == nil)
        #expect(MeetingFile(text: "# - 2026-12-11\n").title == nil)
        #expect(MeetingFile(text: "# Retro-2026-12-11\n").title == "Retro-2026-12-11")
        #expect(MeetingFile(text: "#  \u{2014}  2026-12-11\n").title == nil)
        #expect(MeetingFile(text: "#  -  2026-12-11\n").title == nil)
        #expect(MeetingFile(text: "# Weekly  \u{2014}  2026-12-11\n").title == "Weekly")
        #expect(MeetingFile(text: "# Weekly \u{2014}2026-12-11\n").title == "Weekly \u{2014}2026-12-11")
    }

    @Test func unknownSectionsAreShown() {
        let text = Self.template + "## Agenda\n- Scope\n\n# Appendix\nraw\n"
        let file = MeetingFile(text: text)
        #expect(file.others.map(\.heading) == ["Agenda", "Appendix"])
        #expect(file.others.map(\.body) == ["- Scope", "raw"])
        #expect(file.synthesis == "")
    }

    @Test func aCommentInSynthesisAfterItsPlaceholderIsShown() {
        let text = Self.template + "- Ship it\n<!-- check with Sam -->\n"
        #expect(MeetingFile(text: text).synthesis == "- Ship it\n<!-- check with Sam -->")
    }

    @Test func aSectionHeadingTypedIntoAPartSplitsIt() throws {
        let edited = try #require(writePart(3, of: Self.template, "- Release plan\n## Risks\n- Late"))
        let file = MeetingFile(text: edited)
        #expect(file.prep.last?.heading == "Suggested Talking Points")
        #expect(file.prep.last?.body == "- Release plan")
        #expect(file.others.map(\.heading) == ["Risks"])
        #expect(file.others.first?.body == "- Late")
    }

    // MARK: - Nothing hidden

    static let coverageFixtures = [
        template,
        template.replacingOccurrences(of: "\n***\n\n## Notes", with: "\nA stray line\n\n***\nAfter a rule\n\n## Notes")
            + "## Agenda\n- Scope\n\n# Appendix\nraw\n",
        "# Kickoff\n\nBring the draft.\n\n## Agenda\n- Scope\n\n## Decisions\n- Ship it\n\n## Notes\n\nreal\n",
        "# Sync\nIntro line\n\n## Prep\n\n### A\n- a\n\n## Notes\n\nn\n\n## Synthesis\n\ns\n\n## Extra\nx\n",
        "<!-- created by hand -->\n# Weekly \u{2014} 2026-12-11\n\nAgenda: budget, hiring\nSecond line\n\n## Notes",
        "Moved from Tuesday\n# Weekly\n**Time:** 10:00\n\nAgenda: budget\n\n## Notes",
        "---\n# T\nfoo\n## Notes",
        "text t1\n# title t2\ntext t3\n## Notes",
        "## Prep\n\n### A\n- a\n\n***\n\n## Notes\n\n***\n\nnot a separator\n\n"
            + "## Synthesis\n\n<!-- x -->\n\ns\n\n***\n",
        "text t1\n**Time:** 9 t2",
        "### h t1\n# title t2\n## Prep",
        "one\n# T\ntwo\n**Attendees:** Alex\nthree\n**Time:** 9\nfour\n## Prep\n### A\na\n\n***\n***\n\n## Notes\n",
        "# T\n**Time:**\n**Time:** 9\n**Time:** 10\n# Again\nx\n\n## Notes\n\n<!-- p -->\nn\n\n---\n"
            + "## Synthesis\ns\n***\n",
        "#  \u{2014}  2026-12-11\ntext\n",
    ]

    // An oracle that reads only what the page reads (the public values), with its own idea of Markdown shapes.

    private static func level(_ line: String) -> Int? {
        let spaces = line.prefix { $0 == " " }.count
        guard spaces <= 3 else { return nil }
        let rest = line.dropFirst(spaces)
        let hashes = rest.prefix { $0 == "#" }.count
        guard (1...6).contains(hashes) else { return nil }
        let after = rest.dropFirst(hashes)
        return after.isEmpty || after.first == " " || after.first == "\t" ? hashes : nil
    }

    private static func name(_ line: String) -> String {
        var name = line.trimmingCharacters(in: .whitespaces).drop { $0 == "#" }.trimmingCharacters(in: .whitespaces)
        if name.allSatisfy({ $0 == "#" }) { return "" }
        let closing = name.reversed().prefix { $0 == "#" }.count
        if closing > 0, name.dropLast(closing).last == " " {
            name = String(name.dropLast(closing)).trimmingCharacters(in: .whitespaces)
        }
        return name
    }

    private static func isRule(_ line: String) -> Bool {
        guard line.prefix(while: { $0 == " " }).count <= 3 else { return false }
        let marks = line.filter { $0 != " " && $0 != "\t" }
        return marks.count >= 3 && Set(marks).count == 1 && "*-_".contains(marks.first!)
    }

    private static func isBlank(_ line: String) -> Bool { line.allSatisfy(\.isWhitespace) }

    /// The whole-line comments directly under the heading at `heading`.
    private static func placeholderLines(_ all: [String], under heading: Int) -> [Int] {
        var index = heading + 1
        while index < all.count, isBlank(all[index]) { index += 1 }
        var found: [Int] = []
        while index < all.count {
            let first = all[index].trimmingCharacters(in: .whitespaces)
            guard first.hasPrefix("<!--") else { break }
            if first.dropFirst(4).contains("-->") {
                guard first.hasSuffix("-->") else { break }
                found.append(index)
                index += 1
                continue
            }
            guard let close = ((index + 1)..<all.count).first(where: { all[$0].contains("-->") }),
                  all[close].trimmingCharacters(in: .whitespaces).hasSuffix("-->") else { break }
            found += Array(index...close)
            index = close + 1
        }
        return found
    }

    private static func isNamed(_ line: String, _ names: [String]) -> Bool {
        level(line) == 2 && names.contains(name(line).lowercased())
    }

    /// The title's text as the page shows it, by a pattern rather than the model's code.
    private static func shownTitle(_ line: String) -> String {
        name(line).replacingOccurrences(
            of: #"(^|\s+)(\x{2014}|-)\s+\d{4}-\d{2}-\d{2}$"#, with: "", options: .regularExpression)
    }

    /// Every non-blank line after the frontmatter is in exactly one of: a prep part's lines, the Notes lines,
    /// the Synthesis, an `others` section; or it is structure: the title, a header value line the model
    /// exposes, a heading of something shown, a rule, the placeholder under `## Notes` or `## Synthesis`.
    private func checkShownOnce(_ text: String, _ label: String) {
        let file = MeetingFile(text: text)
        let all = lines(text).map { $0.hasSuffix("\r") ? String($0.dropLast()) : $0 }
        let bodyStart = all.count - TaskContextNote.splitFrontmatter(text).body.components(separatedBy: "\n").count
        var shown = [[String]](repeating: [], count: all.count)
        for (kind, parts) in [("prep", file.prep), ("other", file.others)] {
            for part in parts {
                guard part.lines.upperBound <= all.count, all[part.lines].joined(separator: "\n") == part.body else {
                    Issue.record("\(label): a part's body is not its lines: \(part)")
                    continue
                }
                for line in part.lines { shown[line].append(kind) }
            }
        }
        if let notes = file.notesLines {
            let held = Array(all[notes]).drop(while: Self.isBlank).reversed().drop(while: Self.isBlank).reversed()
            if held.joined(separator: "\n") != file.notes { Issue.record("\(label): notes are not the Notes lines") }
            for line in notes where !Self.isBlank(all[line]) { shown[line].append("notes") }
        } else if !file.notes.isEmpty {
            Issue.record("\(label): notes without their lines")
        }
        if !file.synthesis.isEmpty {
            // Synthesis has no line range: it is the first run of its lines right under a `## Synthesis`.
            let wanted = file.synthesis.components(separatedBy: "\n")
            let start = (bodyStart..<all.count).first { start in
                start + wanted.count <= all.count && Array(all[start..<(start + wanted.count)]) == wanted
                    && (bodyStart..<start).contains { heading in
                        guard Self.isNamed(all[heading], ["synthesis"]) else { return false }
                        let placeholder = Set(Self.placeholderLines(all, under: heading))
                        return !placeholder.contains(start)
                            && ((heading + 1)..<start).allSatisfy { Self.isBlank(all[$0]) || placeholder.contains($0) }
                    }
            }
            if let start {
                for line in start..<(start + wanted.count) where !Self.isBlank(all[line]) {
                    shown[line].append("synthesis")
                }
            } else {
                Issue.record("\(label): the synthesis is not under its heading")
            }
        }

        let headings = Set((file.prep + file.others).compactMap(\.heading))
        var placeholders = Set<Int>()
        for heading in bodyStart..<all.count where Self.isNamed(all[heading], ["notes", "synthesis"]) {
            placeholders.formUnion(Self.placeholderLines(all, under: heading))
        }
        var titleSeen = false, timeSeen = false, attendeesSeen = false
        for index in bodyStart..<all.count where !Self.isBlank(all[index]) {
            let line = all[index].trimmingCharacters(in: .whitespaces)
            let place = "\(label): line \(index) \(line.debugDescription)"
            func value(_ name: String) -> String? {
                line.hasPrefix(name) ? line.dropFirst(name.count).trimmingCharacters(in: .whitespaces) : nil
            }
            // A header line is the first line that reads as the value the model exposes.
            var isHeader = false
            if !titleSeen, let title = file.title, Self.level(all[index]) == 1, Self.shownTitle(all[index]) == title {
                titleSeen = true
                isHeader = true
            } else if !timeSeen, let time = file.time, value("**Time:**") == time {
                timeSeen = true
                isHeader = true
            } else if !attendeesSeen, let attendees = file.attendees, value("**Attendees:**") == attendees {
                attendeesSeen = true
                isHeader = true
            }
            if shown[index].count > 1 { Issue.record("\(place) is shown twice: \(shown[index])") }
            if isHeader {
                if !shown[index].isEmpty { Issue.record("\(place) is a header line and in \(shown[index])") }
                continue
            }
            guard shown[index].isEmpty else { continue }
            if placeholders.contains(index) { continue }
            if let level = Self.level(all[index]) {
                // A title line with nothing to show but its date.
                let bareTitle = level == 1 && !titleSeen && file.title == nil && Self.shownTitle(all[index]).isEmpty
                if bareTitle { titleSeen = true }
                let known = Self.isNamed(all[index], ["prep", "notes", "synthesis"])
                    || (level <= 3 && headings.contains(Self.name(all[index])))
                if !bareTitle, !known { Issue.record("\(place) is a hidden heading") }
                continue
            }
            if Self.isRule(all[index]) {
                // A rule is structure wherever it shows nowhere, except in front of text a section shows: there
                // it is that section's own.
                let next = ((index + 1)..<all.count).first { !Self.isBlank(all[$0]) }
                if let next, !shown[next].isEmpty, shown[next] != ["prep"] {
                    Issue.record("\(place) is a hidden rule before \(shown[next])")
                }
                continue
            }
            Issue.record("\(place) is hidden")
        }
        if file.title != nil, !titleSeen { Issue.record("\(label): the title is on no line") }
        if file.time != nil, !timeSeen { Issue.record("\(label): the time is on no line") }
        if file.attendees != nil, !attendeesSeen { Issue.record("\(label): the attendees are on no line") }
    }

    /// Whether the file opens with a `---` line that no later one closes.
    private func opensWithALoneRule(_ text: String) -> Bool {
        let all = lines(text).map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        return all.first == "---" && !all.dropFirst().contains("---")
    }

    /// Every non-blank line after the frontmatter is shown by exactly one part, section, Notes or Synthesis, or
    /// is structure of a kind it looks like.
    private func checkRoles(_ text: String, _ label: String) {
        let all = lines(text).map { $0.hasSuffix("\r") ? String($0.dropLast()) : $0 }
        let bodyStart = all.count - TaskContextNote.splitFrontmatter(text).body.components(separatedBy: "\n").count
        let roles = MeetingFile.lineRoles(in: text)
        for index in bodyStart..<all.count where !all[index].allSatisfy(\.isWhitespace) {
            let line = all[index].trimmingCharacters(in: .whitespaces)
            guard roles[index].count == 1, let role = roles[index].first else {
                Issue.record("\(label): line \(index) \(line.debugDescription) has roles \(roles[index])")
                continue
            }
            let marks = line.filter { $0 != " " }
            let isRule = marks.count >= 3 && Set(marks).count == 1 && "*-_".contains(marks.first!)
            let next = all[(index + 1)...].first { !$0.allSatisfy(\.isWhitespace) }
            let ok: Bool
            switch role {
            case .title, .heading: ok = line.hasPrefix("#")
            case .header: ok = line.hasPrefix("**Time:**") || line.hasPrefix("**Attendees:**")
            case .partBreak: ok = isRule
            case .separator: ok = isRule && next?.trimmingCharacters(in: .whitespaces).hasPrefix("#") == true
            case .placeholder: ok = line.hasPrefix("<!--") && line.hasSuffix("-->")
            case .prep, .other, .notes, .synthesis: ok = true
            }
            if !ok { Issue.record("\(label): line \(index) \(line.debugDescription) is not a \(role)") }
        }
    }

    @Test(arguments: coverageFixtures)
    func everyLineIsShownOrStructure(text: String) {
        checkRoles(text, text.debugDescription)
        checkShownOnce(text, text.debugDescription)
        let file = MeetingFile(text: text)
        let expected: String? = opensWithALoneRule(text) ? nil : text
        for index in file.prep.indices { #expect(writePart(index, of: text, file.prep[index].body) == expected) }
        #expect(writeNotes(file.notes, in: text) == expected)
    }

    /// A small deterministic generator (xorshift) over the lines a meeting file is made of.
    private struct Generator {
        var state: UInt64
        mutating func next(_ bound: Int) -> Int {
            state ^= state << 13
            state ^= state >> 7
            state ^= state << 17
            return Int(state % UInt64(bound))
        }
    }

    @Test func generatedFilesHideNothingAndWriteBackThemselves() {
        var generator = Generator(state: 0x5EED_2026_1211)
        for file in 0..<400 {
            var lines: [String] = []
            for token in 0..<(4 + generator.next(24)) {
                switch generator.next(16) {
                case 0, 1: lines.append("text t\(token)")
                case 2: lines.append("# Title t\(token)")
                case 3: lines.append("## Prep")
                case 4: lines.append("### part t\(token)")
                case 5: lines.append("## Notes")
                case 6: lines.append("## Synthesis")
                case 7: lines.append("## Other t\(token)")
                case 8: lines.append(["***", "---", "* * *"][generator.next(3)])
                case 9: lines.append("<!-- c t\(token) -->")
                case 10: lines.append(["```", "~~~", "```sh"][generator.next(3)])
                case 11: lines.append("**Time:** 9 t\(token)")
                case 12: lines.append("**Attendees:** A t\(token)")
                case 13: lines += ["# First t\(token)", "# Second u\(token)"]
                default: lines.append("")
                }
            }
            var text = lines.joined(separator: "\n") + (generator.next(2) == 0 ? "\n" : "")
            if generator.next(4) == 0 { text = text.replacingOccurrences(of: "\n", with: "\r\n") }
            checkRoles(text, "file \(file) \(text.debugDescription)")
            checkShownOnce(text, "file \(file) \(text.debugDescription)")
            let parsed = MeetingFile(text: text)
            let expected: String? = opensWithALoneRule(text) ? nil : text
            for index in parsed.prep.indices {
                #expect(writePart(index, of: text, parsed.prep[index].body) == expected, "file \(file) part \(index)")
            }
            #expect(writeNotes(parsed.notes, in: text) == expected, "file \(file) notes")
        }
    }
}
