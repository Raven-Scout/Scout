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

    /// The lines of the `## heading` section up to the next `## ` heading or a `***` rule.
    private func section(_ heading: String, in text: String) -> [String] {
        let all = lines(text)
        guard let start = all.firstIndex(where: { $0.hasPrefix(heading) }) else { return [] }
        let rest = all[(start + 1)...]
        let end = rest.firstIndex(where: { $0.hasPrefix("## ") || $0.hasPrefix("# ") || $0 == "***" }) ?? all.endIndex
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
        let edited = MeetingFile.replacing(lines: part.lines, in: Self.template, with: "- One\n- Two")
        let after = lines(edited.text)
        #expect(Array(after[..<part.lines.lowerBound]) == Array(original[..<part.lines.lowerBound]))
        #expect(Array(after[edited.lines.upperBound...]) == Array(original[part.lines.upperBound...]))
        #expect(Array(after[edited.lines]) == ["- One", "- Two"])
        #expect(MeetingFile(text: edited.text).prep[0].body == "- One\n- Two")
    }

    @Test func anEmptyPartTakesTextAfterItsHeading() {
        let part = MeetingFile(text: Self.template).prep[1]
        let edited = MeetingFile.replacing(lines: part.lines, in: Self.template, with: "- Book the room").text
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
        let grown = MeetingFile.replacing(lines: part.lines, in: text, with: "- One\n- Two\n- Three")
        #expect(grown.lines.count == 3)
        let shrunk = MeetingFile.replacing(lines: grown.lines, in: grown.text, with: "x")
        #expect(shrunk.lines.count == 1)
        let file = MeetingFile(text: shrunk.text)
        #expect(file.prep[0].body == "x")
        #expect(file.prep[1].heading == "Next")
        #expect(file.prep[1].body == "- Keep")
        #expect(shrunk.text == "## Prep\n\n### Agenda\nx\n\n### Next\n- Keep\n")
    }

    @Test func notesAreWrittenUnderTheirPlaceholder() {
        let edited = MeetingFile.replacingNotes(in: Self.template, with: "Tomas needs two more days.")
        #expect(section("## Notes", in: edited) == [
            "", "<!-- Write your notes here during or after the meeting -->", "", "Tomas needs two more days.", "",
        ])
        #expect(MeetingFile(text: edited).notes == "Tomas needs two more days.")
        let synthesisStart = { (text: String) in text.range(of: "***\n\n## Synthesis")!.lowerBound }
        #expect(edited[synthesisStart(edited)...] == Self.template[synthesisStart(Self.template)...])
        #expect(edited[..<edited.range(of: "## Notes")!.lowerBound]
            == Self.template[..<Self.template.range(of: "## Notes")!.lowerBound])

        // A second edit replaces the notes, the placeholder stays once.
        let again = MeetingFile.replacingNotes(in: edited, with: "Tomas needs three more days.\nPriya agrees.")
        #expect(section("## Notes", in: again) == [
            "", "<!-- Write your notes here during or after the meeting -->", "",
            "Tomas needs three more days.", "Priya agrees.", "",
        ])
        #expect(MeetingFile(text: again).noteCount == 2)
        // Clearing them leaves the placeholder as the template had it.
        #expect(MeetingFile.replacingNotes(in: again, with: "") == Self.template)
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
        let edited = MeetingFile.replacingNotes(in: withoutNotes, with: "A note")
        #expect(edited.contains("***\n\n## Notes\n\nA note\n\n***\n\n## Synthesis"))
        #expect(edited == withoutNotes.replacingOccurrences(
            of: "***\n\n## Synthesis", with: "***\n\n## Notes\n\nA note\n\n***\n\n## Synthesis"))
        #expect(MeetingFile(text: edited).notes == "A note")
        #expect(MeetingFile(text: edited).synthesis == "Done.")

        let bare = "# Sync\n\n## Prep\n\n### Agenda\n- Scope\n"
        let added = MeetingFile.replacingNotes(in: bare, with: "A note")
        #expect(added == bare + "\n## Notes\n\nA note\n")
        #expect(MeetingFile(text: added).prep[0].body == "- Scope")

        let noNewline = "# Sync\n- Scope"
        #expect(MeetingFile.replacingNotes(in: noNewline, with: "A note") == noNewline + "\n\n## Notes\n\nA note\n")
        #expect(MeetingFile.replacingNotes(in: bare, with: "") == bare)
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

    @Test func aHashInACodeBlockIsNotAHeading() {
        let file = MeetingFile(text: "## Prep\n\n### Agenda\n```sh\n# run this\n```\n\n### Next\n- Keep\n")
        #expect(file.prep.map(\.heading) == ["Agenda", "Next"])
        #expect(file.prep[0].body == "```sh\n# run this\n```")
    }

    @Test func frontmatterAndCRLFStayAsTheyWere() {
        let crlf = Self.template.replacingOccurrences(of: "\n", with: "\r\n")
        let file = MeetingFile(text: crlf)
        #expect(file.title == "Platform standup")
        #expect(file.time == "09:30")
        #expect(file.prep[0].body == "- PROJ-1234 moved to review.\n- Sam shipped the retry fix.")

        let edited = MeetingFile.replacing(lines: file.prep[0].lines, in: crlf, with: "- One\n- Two")
        #expect(edited.text.hasPrefix("---\r\ntype: meeting-occurrence\r\ndate: 2026-12-08\r\n---\r\n"))
        let all = lines(edited.text)
        #expect(all.dropLast().allSatisfy { $0.hasSuffix("\r") })
        #expect(all.last == "")
        #expect(edited.text == crlf.replacingOccurrences(
            of: "- PROJ-1234 moved to review.\r\n- Sam shipped the retry fix.", with: "- One\r\n- Two"))
        #expect(MeetingFile(text: edited.text).prep[0].body == "- One\n- Two")

        let noted = MeetingFile.replacingNotes(in: crlf, with: "A note")
        #expect(noted.contains("-->\r\n\r\nA note\r\n\r\n***\r\n"))
        #expect(lines(noted).dropLast().allSatisfy { $0.hasSuffix("\r") })
        #expect(MeetingFile(text: noted).notes == "A note")
    }
}
