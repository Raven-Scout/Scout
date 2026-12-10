import Foundation
import Testing
@testable import Scout

/// What `scoutctl kb delta --since <n>h --reader owner --json --repo <vault>`
/// prints, in the engine's shape (`Commit.to_json` in
/// `plugin/engine/scout/kb/delta.py`; each `label` is `Label.to_json`), with
/// invented saves and notes. If these key names drift from the engine's,
/// "New and changed" comes up empty.
private let deltaJSON = """
[
  {
    "sha": "2222222222222222222222222222222222222222",
    "subject": "dreaming [21:40]: linked the demo notes to the people on them",
    "author": "Scout Bot",
    "paths": [
      {
        "path": "knowledge-base/people/sam.md",
        "label": {
          "path": "knowledge-base/people/sam.md",
          "visibility": "private",
          "visibility_source": "frontmatter",
          "federation_scope": ["person:priya@example.com"],
          "federation_scope_declared": "none",
          "federation_source": "reserved",
          "ceiling": "none",
          "local_only": false,
          "shared_file": false,
          "warnings": []
        }
      },
      {
        "path": "knowledge-base/session-log/week-one.md",
        "label": {
          "path": "knowledge-base/session-log/week-one.md",
          "visibility": "normal",
          "visibility_source": "default",
          "federation_scope": "none",
          "federation_scope_declared": "none",
          "federation_source": "reserved",
          "ceiling": "none",
          "local_only": false,
          "shared_file": false,
          "warnings": []
        }
      }
    ],
    "diff": null,
    "shallow_boundary": false,
    "date": "2031-03-04T21:40:12-05:00"
  },
  {
    "sha": "1111111111111111111111111111111111111111",
    "subject": "dreaming [21:04]: tidied the demo notes",
    "author": "Scout Bot",
    "paths": [
      {
        "path": "knowledge-base/projects/the-demo/the-demo.md",
        "label": {
          "path": "knowledge-base/projects/the-demo/the-demo.md",
          "visibility": "normal",
          "visibility_source": "default",
          "federation_scope": "none",
          "federation_scope_declared": "none",
          "federation_source": "reserved",
          "ceiling": "none",
          "local_only": false,
          "shared_file": false,
          "warnings": []
        }
      },
      {
        "path": "action-items/action-items-2031-03-04.md",
        "label": {
          "path": "action-items/action-items-2031-03-04.md",
          "visibility": "normal",
          "visibility_source": "default",
          "federation_scope": "none",
          "federation_scope_declared": "none",
          "federation_source": "reserved",
          "ceiling": "none",
          "local_only": false,
          "shared_file": false,
          "warnings": []
        }
      }
    ],
    "diff": null,
    "shallow_boundary": false,
    "date": "2031-03-04T21:04:55-05:00"
  }
]
"""

/// The rules behind the Knowledge Base page's "New and changed": which
/// saves belong to one entry, which notes an entry lists, what is marked
/// new, how far back the page asks, and the words it uses.
@Suite("KB new and changed: the rules")
struct KBChangesTests {
    private static let utc: Calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }()
    private static let english = Locale(identifier: "en_US")

    /// A moment on 2031-03-04 (a Tuesday), UTC.
    private static func at(_ hour: Int, _ minute: Int = 0, day: Int = 4) -> Date {
        utc.date(from: DateComponents(year: 2031, month: 3, day: day, hour: hour, minute: minute))!
    }

    private static func stamp(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.string(from: date)
    }

    private static func save(_ sha: String, _ subject: String, _ date: Date?, _ paths: [String],
                             privatePaths: Set<String> = []) -> KBDeltaCommit {
        KBDeltaCommit(
            sha: sha, subject: subject,
            paths: paths.map {
                .init(path: $0, label: KBPrivacyLabel(
                    path: $0, visibility: privatePaths.contains($0) ? "private" : "normal",
                    localOnly: false, denied: nil))
            },
            date: date.map(stamp))
    }

    private static let demo = "knowledge-base/projects/the-demo/the-demo.md"
    private static let alex = "knowledge-base/people/alex.md"
    private static let sam = "knowledge-base/people/sam.md"
    private static let log = "knowledge-base/session-log/week-one.md"

    private static func entry(_ id: String, newest: Date, oldest: Date? = nil, notes: [String] = [KBChangesTests.demo],
                              records: [String] = [], saves: Int = 1) -> KBChangeEntry {
        KBChangeEntry(id: id, source: .run(.dreaming), newest: newest, oldest: oldest ?? newest,
                      sentence: "Tidied the demo notes", saves: saves,
                      notes: notes.map { .init(path: $0, isPrivate: false) },
                      records: records.map { .init(path: $0, isPrivate: false) })
    }

    // MARK: - The engine's answer

    @Test("the engine's list decodes, and its saves become one entry with its notes")
    func decodesTheEnginesShape() throws {
        let commits = try KBDeltaCommit.decodeList(Data(deltaJSON.utf8))
        #expect(commits.map(\.sha) == ["2222222222222222222222222222222222222222",
                                       "1111111111111111111111111111111111111111"])
        #expect(commits[0].date == "2031-03-04T21:40:12-05:00")
        #expect(commits[1].paths.map(\.path) == [Self.demo, "action-items/action-items-2031-03-04.md"])

        let entries = KBChanges.entries(from: commits)
        let entry = try #require(entries.first)
        #expect(entries.count == 1)
        #expect(entry.source == .run(.dreaming))
        #expect(entry.saves == 2)
        #expect(entry.sentence == "Linked the demo notes to the people on them")
        // Newest save's notes first; the file outside the knowledge base is not listed.
        #expect(entry.notes.map(\.path) == [Self.sam, Self.demo])
        #expect(entry.notes.map(\.isPrivate) == [true, false])
        #expect(entry.records.map(\.path) == [Self.log])
        // The offset is read: 21:40 at -05:00 is 02:40 the next day, UTC.
        #expect(entry.newest == Self.utc.date(from: DateComponents(year: 2031, month: 3, day: 5, hour: 2,
                                                                   minute: 40, second: 12)))
    }

    @Test("an answer that isn't the list fails to decode")
    func rejectsAnotherShape() {
        #expect(throws: (any Error).self) { try KBDeltaCommit.decodeList(Data(#"{"refused": "no"}"#.utf8)) }
    }

    // MARK: - Who made a save

    @Test("a save's description splits into the session's name and its sentence")
    func splitsTheDescription() {
        func check(_ subject: String, _ prefix: String?, _ sentence: String, at location: SourceLocation = #_sourceLocation) {
            let split = KBChangeSource.split(subject: subject)
            #expect(split.prefix == prefix, sourceLocation: location)
            #expect(split.sentence == sentence, sourceLocation: location)
        }
        check("dreaming [21:04]: tidied the notes", "dreaming", "tidied the notes")
        check("scout: fixed a link", "scout", "fixed a link")
        check("weekend briefing [08:0x]: the week ahead", "weekend briefing", "the week ahead")
        // Not a session's name: capitals, or no colon at all.
        check("Merge branch 'side': notes", nil, "Merge branch 'side': notes")
        check("tidied the notes", nil, "tidied the notes")
    }

    @Test("who made a save is read from its description, and named in plain words")
    func namesTheSource() {
        #expect(KBChangeSource.of(subject: "dreaming [21:04]: tidied") == .run(.dreaming))
        #expect(KBChangeSource.of(subject: "research [01:10]: read three papers") == .run(.research))
        #expect(KBChangeSource.of(subject: "work [10:10]: drafted the plan") == .workSession)
        #expect(KBChangeSource.of(subject: "scout: fixed a link") == .session)
        #expect(KBChangeSource.of(subject: "app: edit alex") == .app)
        #expect(KBChangeSource.of(subject: "something else entirely") == .other)

        var all = CommitFamily.allCases.map { KBChangeSource.run($0) }
        all += [.workSession, .session, .app, .other]
        for source in all {
            #expect(!source.label.isEmpty)
            // Words for a person: no colon, bracket or all-lowercase key.
            #expect(!source.label.contains(":") && !source.label.contains("["))
            #expect(source.label.first?.isUppercase == true)
        }
    }

    @Test("the sentence drops the session's name and markup, and starts with a capital")
    func sentenceIsPlain() {
        #expect(KBChanges.sentence("dreaming [21:04]: tidied the `demo` notes") == "Tidied the demo notes")
        // A first word that is a name with a hyphen keeps its case.
        #expect(KBChanges.sentence("scout: the-demo brought up to date") == "the-demo brought up to date")
        #expect(KBChanges.sentence("Notes moved") == "Notes moved")
    }

    // MARK: - One entry for a run or session

    @Test("saves by one run close together are one entry; a later run, or someone else, is another")
    func groupsBySession() throws {
        let commits = [
            Self.save("e", "dreaming [22:0x]: a second pass", Self.at(22, 30), [Self.alex]),
            Self.save("d", "scout: fixed a link", Self.at(19, 30), [Self.alex]),
            Self.save("c", "dreaming [19:4x]: wrote up the meeting", Self.at(19, 45), [Self.demo]),
            Self.save("b", "dreaming [19:1x]: read the meeting", Self.at(19, 10), [Self.alex]),
            Self.save("a", "dreaming [18:3x]: started", Self.at(18, 30), [Self.demo]),
        ]
        let entries = KBChanges.entries(from: commits)
        // Newest first. The conversation's save sits inside the run's span
        // and is still its own entry.
        #expect(entries.map(\.id) == ["e", "c", "d"])
        let run = try #require(entries.first { $0.id == "c" })
        #expect(run.saves == 3)
        #expect(run.oldest == Self.at(18, 30))
        #expect(run.newest == Self.at(19, 45))
        #expect(run.sentence == "Wrote up the meeting")
        // Each note once, the newest save's first.
        #expect(run.notes.map(\.path) == [Self.demo, Self.alex])
        // 19:45 to 22:30 is more than the gap: a different run.
        #expect(entries[0].saves == 1)
        #expect(entries[2].source == .session)
    }

    @Test("the order the engine lists saves in doesn't change the entries")
    func orderDoesNotMatter() {
        let commits = [
            Self.save("a", "dreaming [18:3x]: started", Self.at(18, 30), [Self.demo]),
            Self.save("c", "dreaming [19:4x]: wrote up the meeting", Self.at(19, 45), [Self.demo]),
            Self.save("b", "dreaming [19:1x]: read the meeting", Self.at(19, 10), [Self.alex]),
        ]
        #expect(KBChanges.entries(from: commits) == KBChanges.entries(from: commits.reversed()))
    }

    @Test("a save outside the knowledge base, or with no time, is left out")
    func leavesOutWhatCannotBeListed() {
        let commits = [
            Self.save("a", "scout: tidied the list", Self.at(9), ["action-items/action-items-2031-03-04.md"]),
            Self.save("b", "scout: no time on this one", nil, [Self.demo]),
            KBDeltaCommit(sha: "c", subject: "scout: a time that isn't one",
                          paths: [.init(path: Self.demo, label: nil)], date: "yesterday"),
        ]
        #expect(KBChanges.entries(from: commits).isEmpty)
    }

    @Test("a note is private when any of the saves labels it private")
    func privateIfEverPrivate() throws {
        let commits = [
            Self.save("b", "scout: second", Self.at(10), [Self.sam]),
            Self.save("a", "scout: first", Self.at(9, 30), [Self.sam], privatePaths: [Self.sam]),
        ]
        let entry = try #require(KBChanges.entries(from: commits).first)
        #expect(entry.notes == [.init(path: Self.sam, isPrivate: true)])
        #expect(entry.notes.first?.name == "sam")
    }

    // MARK: - Layout v2

    @Test("on layout v2 a note in a space is one of the owner's notes, not one of Scout's own")
    func notesInASpace() {
        let demo = "knowledge-base/work/projects/the-demo/the-demo.md"
        let minutes = "knowledge-base/svj/meetings/board/2031-03-04.md"
        let queue = "knowledge-base/review-queue/2031-03.md"
        let commits = [Self.save("a", "dreaming [19:1x]: wrote up the meeting", Self.at(19, 10), [demo, minutes, queue])]
        let entry = KBChanges.entries(from: commits, spaces: ["work", "svj"])[0]
        #expect(entry.notes.map(\.path) == [demo, minutes])
        #expect(entry.records.map(\.path) == [queue])
        // Read with the layout v1 rules, every one of them was hidden as Scout's own.
        #expect(KBChanges.entries(from: commits)[0].notes.isEmpty)
    }

    // MARK: - Scout's own records

    @Test("an entry that only touched Scout's records is hidden until asked for")
    func recordsOnlyEntriesAreHidden() {
        let entries = KBChanges.entries(from: [
            Self.save("b", "dreaming [21:04]: tidied", Self.at(21), [Self.demo, Self.log]),
            Self.save("a", "consolidation [17:00]: logged the day", Self.at(17), [Self.log, "knowledge-base/scratch.md"]),
        ])
        #expect(entries.count == 2)
        #expect(KBChanges.visible(entries, showingRecords: false).map(\.id) == ["b"])
        #expect(KBChanges.visible(entries, showingRecords: true).map(\.id) == ["b", "a"])
        // A loose note at the top of the knowledge base is one of the records.
        #expect(entries[1].notes.isEmpty)
        #expect(entries[1].records.map(\.path) == [Self.log, "knowledge-base/scratch.md"])
        // Asked for, an entry lists its records after its notes.
        #expect(KBChanges.listed(entries[0], showingRecords: false).map(\.path) == [Self.demo])
        #expect(KBChanges.listed(entries[0], showingRecords: true).map(\.path) == [Self.demo, Self.log])
        // Records never count as changed notes.
        #expect(KBChanges.noteCount(entries) == 1)
    }

    // MARK: - New since the last look

    @Test("what is newer than the last look is new; on a first look nothing is marked")
    func marksWhatIsNewer() {
        let entry = Self.entry("a", newest: Self.at(12))
        #expect(!KBChanges.isNew(entry, since: nil))
        #expect(KBChanges.isNew(entry, since: Self.at(11)))
        #expect(!KBChanges.isNew(entry, since: Self.at(12)))
        #expect(!KBChanges.isNew(entry, since: Self.at(13)))
    }

    @Test("the page asks for two days, or back to the last look, never more than a week")
    func howFarBack() {
        let now = Self.at(12)
        #expect(KBChanges.windowHours(lastLooked: nil, now: now) == 48)
        #expect(KBChanges.windowHours(lastLooked: now.addingTimeInterval(-3 * 3600), now: now) == 48)
        // Back past the last look, with an hour to spare.
        #expect(KBChanges.windowHours(lastLooked: now.addingTimeInterval(-100 * 3600), now: now) == 101)
        #expect(KBChanges.windowHours(lastLooked: now.addingTimeInterval(-30 * 24 * 3600), now: now) == 168)
        #expect(KBChanges.sinceArgument(hours: 48) == "48h")
    }

    // MARK: - Words

    @Test("the line under the heading counts notes, and says since when")
    func summaryLine() {
        let now = Self.at(12)
        let entries = [
            Self.entry("b", newest: Self.at(11), notes: [Self.demo, Self.alex]),
            Self.entry("a", newest: Self.at(8), notes: [Self.demo, Self.sam]),
        ]
        func line(_ lastLooked: Date?, hours: Int = 48) -> String {
            KBChanges.summary(entries: entries, lastLooked: lastLooked, windowHours: hours, now: now,
                              calendar: Self.utc, locale: Self.english)
        }
        // A note two entries touched is one note.
        #expect(line(nil) == "3 notes changed in the last 2 days.")
        #expect(line(nil, hours: 24) == "3 notes changed in the last day.")
        #expect(line(Self.at(9)).hasPrefix("2 notes changed since you last looked (Today "))
        #expect(line(Self.at(11, 30)).hasPrefix("Nothing new since you last looked (Today "))
        #expect(line(Self.at(9, day: 3)).hasPrefix("3 notes changed since you last looked (Yesterday "))
        #expect(KBChanges.summary(entries: [Self.entry("a", newest: Self.at(11), notes: [Self.demo])],
                                  lastLooked: nil, windowHours: 48, now: now)
                == "1 note changed in the last 2 days.")
    }

    @Test("an empty list says so in one sentence")
    func emptySentence() {
        #expect(KBChanges.emptySentence(windowHours: 48, hiddenRecordEntries: 0)
                == "Scout hasn't changed any notes in the last 2 days.")
        #expect(KBChanges.emptySentence(windowHours: 24, hiddenRecordEntries: 0)
                == "Scout hasn't changed any notes in the last day.")
        #expect(KBChanges.emptySentence(windowHours: 120, hiddenRecordEntries: 2)
                == "Scout changed only its own records in the last 5 days, and none of your notes.")
    }

    @Test("times are said in the reader's own day and clock, never as a raw timestamp")
    func momentWords() {
        let now = Self.at(12)
        func moment(_ date: Date) -> String {
            KBChanges.moment(date, now: now, calendar: Self.utc, locale: Self.english)
        }
        #expect(moment(Self.at(9, 6)).hasPrefix("Today 9:06"))
        #expect(moment(Self.at(22, 4, day: 3)).hasPrefix("Yesterday 10:04"))
        // Two to six days back: the weekday. 2031-03-01 is a Saturday.
        #expect(moment(Self.at(8, 15, day: 1)).hasPrefix("Saturday 8:15"))
        // Further back: the date.
        let february = Self.utc.date(from: DateComponents(year: 2031, month: 2, day: 20, hour: 8, minute: 15))!
        #expect(moment(february).hasPrefix("Feb 20, 8:15"))
        for text in [moment(Self.at(9, 6)), moment(february)] {
            #expect(!text.contains("T0") && !text.contains("Z") && !text.contains("UTC") && !text.contains("+00"))
        }
    }

    @Test("an entry says when: one moment, or the span its saves cover")
    func whenWords() {
        let now = Self.at(12)
        func when(_ entry: KBChangeEntry) -> String {
            KBChanges.when(entry, now: now, calendar: Self.utc, locale: Self.english)
        }
        let single = when(Self.entry("a", newest: Self.at(9, 6)))
        #expect(single.hasPrefix("Today 9:06") && !single.contains(" to "))
        // Saves a minute or two apart read as one moment.
        #expect(!when(Self.entry("a", newest: Self.at(9, 6), oldest: Self.at(9, 4), saves: 2)).contains(" to "))
        let sameDay = when(Self.entry("a", newest: Self.at(9, 35), oldest: Self.at(8, 50), saves: 3))
        #expect(sameDay.hasPrefix("Today 8:50") && sameDay.contains(" to 9:35"))
        #expect(!sameDay.contains("to Today"))
        let twoDays = when(Self.entry("a", newest: Self.at(10, 10), oldest: Self.at(23, 11, day: 3), saves: 4))
        #expect(twoDays.hasPrefix("Yesterday 11:11") && twoDays.contains(" to Today 10:10"))
    }

    // MARK: - Notes that can be opened

    @Test("a listed note opens only if the page still has it")
    func holdsANote() {
        func file(_ rel: String) -> KBNode {
            KBNode(kind: .file, url: URL(fileURLWithPath: "/vault/\(rel)"), relativePath: rel,
                   name: (rel as NSString).lastPathComponent, ext: "md", children: [])
        }
        func dir(_ rel: String, _ children: [KBNode]) -> KBNode {
            KBNode(kind: .directory, url: URL(fileURLWithPath: "/vault/\(rel)"), relativePath: rel,
                   name: (rel as NSString).lastPathComponent, ext: "", children: children)
        }
        let tree = [
            dir("knowledge-base/people", [file(Self.alex)]),
            dir("knowledge-base/projects", [dir("knowledge-base/projects/the-demo", [file(Self.demo)])]),
            file("knowledge-base/scratch.md"),
        ]
        #expect(KBChanges.holds(Self.alex, in: tree))
        #expect(KBChanges.holds(Self.demo, in: tree))
        #expect(KBChanges.holds("knowledge-base/scratch.md", in: tree))
        // Deleted since, never a note, or a folder.
        #expect(!KBChanges.holds(Self.sam, in: tree))
        #expect(!KBChanges.holds("knowledge-base/people", in: tree))
        #expect(!KBChanges.holds("knowledge-base/peoples/alex.md", in: tree))
        #expect(!KBChanges.holds(Self.alex, in: []))
    }

    @Test("a note row names the folders the note sits in")
    func foldersOfANote() {
        #expect(KBChangesView.folders(of: Self.demo) == "projects / the-demo")
        #expect(KBChangesView.folders(of: Self.alex) == "people")
        #expect(KBChangesView.folders(of: "knowledge-base/scratch.md") == "")
    }
}
