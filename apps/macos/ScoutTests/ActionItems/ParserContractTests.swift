import Testing
import Foundation
import CryptoKit
@testable import Scout

@Suite("Parser contract — Swift side")
struct ParserContractTests {
    static let bundle = Bundle(for: ActionItemsFixtureAnchor.self)

    /// Must equal the canonical scout-plugin corpus digest (Task M3.3).
    /// If this fails, the two corpus copies have drifted — re-copy from the
    /// plugin, do not edit only one side.
    /// On an intentional corpus change: re-copy the canonical corpus into both
    /// repos, then update this digest to the output of
    /// `shasum -a 256 ScoutTests/Fixtures/parser-corpus.json`.
    static let canonicalSHA256 = "9f5e1b763865ffbcfc492a2ad72667ca98ff2c23ef74bec36d1fb5f687fa2c9d"

    struct Corpus: Decodable {
        let entries: [Entry]
    }

    struct Entry: Decodable {
        struct Fields: Decodable, Equatable {
            let topic: String?
            let parent: String?
            let state: String?
            let action: String?
            let depends: [String]
            let session: String?
            let priority: Int?
            let cycle: String?
        }
        struct Block: Decodable, Equatable {
            let date: String
            let start: String
            let end: String
            let minutes: Int
            let event_id: String?
        }
        struct Plan: Decodable, Equatable {
            let estimate_minutes: Int?
            let raw_minutes: Int?
            let kind: String?
            let block: Block?
            let actual_minutes: Int?
            let actual_date: String?
        }
        struct Expected: Decodable {
            let short_prefix: String?
            let subject: String
            let plain_subject: String
            let body: String
            let due: String?
            let fields: Fields?
            let plan: Plan?
            let comment_authors: [String]?
            let indexed_comments: [IndexedComment]?
        }
        struct IndexedComment: Decodable, Equatable {
            let author: String
            let index: Int
        }
        let name: String
        let line: String
        let sub_lines: [String]?
        let task_count: Int?
        let expected: Expected
    }

    private static func fields(_ f: TaskFields) -> Entry.Fields {
        Entry.Fields(
            topic: f.topic, parent: f.parent, state: f.state?.rawValue, action: f.action,
            depends: f.depends, session: f.session, priority: f.priority, cycle: f.cycle
        )
    }

    private static func plan(_ p: TaskPlan) -> Entry.Plan {
        Entry.Plan(
            estimate_minutes: p.estimateMinutes, raw_minutes: p.rawMinutes, kind: p.kind,
            block: p.block.map {
                Entry.Block(date: $0.date, start: $0.start, end: $0.end, minutes: $0.minutes, event_id: $0.eventID)
            },
            actual_minutes: p.actualMinutes, actual_date: p.actualDate
        )
    }

    private static func corpusURL() throws -> URL {
        guard let url = bundle.url(forResource: "parser-corpus", withExtension: "json")
                ?? bundle.resourceURL?.appendingPathComponent("parser-corpus.json") else {
            Issue.record("parser-corpus.json not in test bundle")
            throw CocoaError(.fileReadNoSuchFile)
        }
        return url
    }

    @Test func corpusMatchesCanonicalChecksum() throws {
        let data = try Data(contentsOf: try Self.corpusURL())
        let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        #expect(digest == Self.canonicalSHA256,
                "Corpus drift: scout-app copy != scout-plugin canonical. Re-copy, don't edit one side.")
    }

    @Test func dueMatchesContract() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        let near = calendar.date(from: DateComponents(year: 2026, month: 6, day: 4))!
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd"
        let entries = try JSONDecoder().decode(Corpus.self, from: Data(contentsOf: Self.corpusURL())).entries
        #expect(!entries.isEmpty)
        for entry in entries {
            let text = "# T\n\n## 🔴 Urgent\n\n" + ([entry.line] + (entry.sub_lines ?? [])).joined(separator: "\n") + "\n"
            let doc = try ActionItemsParser.parse(text: text,
                sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-06-04.md"), sourceBytes: text.utf8.count)
            let task = try #require(doc.sections.flatMap { $0.tasks }.first)
            let due = DueDate.parse(task.body, near: near, calendar: calendar)
            #expect(due.map { formatter.string(from: $0) } == entry.expected.due, "\(entry.name): due")
        }
    }

    @Test func parserMatchesContract() throws {
        let data = try Data(contentsOf: try Self.corpusURL())
        let entries = try JSONDecoder().decode(Corpus.self, from: data).entries
        #expect(!entries.isEmpty)
        let url = URL(fileURLWithPath: "/tmp/action-items-2026-04-20.md")
        for e in entries {
            let text = "# T\n\n## 🔴 Urgent\n\n" + ([e.line] + (e.sub_lines ?? [])).joined(separator: "\n") + "\n"
            let doc: ActionItemsDocument
            do {
                doc = try ActionItemsParser.parse(text: text, sourceURL: url, sourceBytes: text.utf8.count)
            } catch {
                Issue.record("\(e.name): threw \(error)")
                continue
            }
            let tasks = doc.sections.flatMap { $0.tasks }.filter { $0.indentLevel == 0 }
            let expectedCount = e.task_count ?? 1
            guard let t = tasks.first, tasks.count == expectedCount else {
                Issue.record("\(e.name): expected \(expectedCount) top-level task(s), got \(tasks.count)")
                continue
            }
            #expect(t.shortPrefix == e.expected.short_prefix, "\(e.name): short_prefix")
            #expect(t.subject == e.expected.subject, "\(e.name): subject")
            #expect(t.plainSubject == e.expected.plain_subject, "\(e.name): plain_subject")
            #expect(t.body == e.expected.body, "\(e.name): body")
            if let expected = e.expected.fields {
                #expect(Self.fields(t.fields) == expected, "\(e.name): fields")
            }
            if let expected = e.expected.plan {
                #expect(Self.plan(t.plan) == expected, "\(e.name): plan")
            }
            if let authors = e.expected.comment_authors {
                #expect(t.comments.map(\.author) == authors, "\(e.name): comment_authors")
            }
            if let expected = e.expected.indexed_comments {
                let indexed = t.comments.compactMap { c in
                    c.engineIndex.map { Entry.IndexedComment(author: c.author, index: $0) }
                }
                #expect(indexed == expected, "\(e.name): indexed_comments")
            }
        }
    }
}
