import Testing
import Foundation
@testable import Scout

/// `lab-list.json`, `lab-list-detached.json`, `lab-thread.json` and `lab-uses.json` are written
/// by the engine (`scoutctl lab list --json` / `lab show --json` / `lab uses --json`, pinned by
/// `plugin/engine/tests/unit/test_lab_contract.py`).The test target bundles them from
/// `plugin/engine/tests/fixtures/contract/`, so these pins break if either side moves.
@Suite("Lab contract")
struct LabContractTests {
    private static func fixture(_ name: String) throws -> Data {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: name, withExtension: "json"))
        return try Data(contentsOf: url)
    }

    /// The list fixture with its top-level or first-row JSON edited by `edit`.
    private static func editedList(_ edit: (inout [String: Any]) -> Void) throws -> Data {
        var doc = try #require(JSONSerialization.jsonObject(with: fixture("lab-list")) as? [String: Any])
        edit(&doc)
        return try JSONSerialization.data(withJSONObject: doc)
    }

    @Test func listFixtureDecodes() throws {
        let list = try LabDecode.list(Self.fixture("lab-list"))
        #expect(list.schemaVersion == 1)
        #expect(list.threads.count == 1)
        #expect(list.needsYou == LabNeedsYou(proposals: 0, closeProposals: 0))

        let row = try #require(list.threads.first)
        #expect(row.slug == "summary-drift")
        #expect(row.path == "knowledge-base/lab/summary-drift/summary-drift.md")
        #expect(row.title == "Keeping cached summaries honest")
        #expect(row.status == "active")
        #expect(row.visibility == "normal")
        // `raised_7d` is the one key whose snake_case is not a plain word split.
        #expect(row.counts == LabCounts(open: 2, answered: 1, dropped: 1, raised7d: 2))
        #expect(row.unansweredComments == 1)
        #expect(row.experiments.planned == ["E2"])
        #expect(row.experiments.running.isEmpty)
        #expect(row.experiments.runningDetail.isEmpty)
        #expect(row.lastRun == "2026-11-21T01:11")
        #expect(row.problems == 0)
        #expect(row.checkpointBytes == 0)
        #expect(row.proposesClose == false)
        #expect(row.error == nil)
        #expect(row.scoutReplies.count == 2)
        #expect(row.scoutReplies.first == LabReplyRef(target: "Q3", stamp: "2026-11-21 01:11"))

        // The list is a partial reader: its latest is the research run, not a private study.
        #expect(row.latest == LabLatest(kind: "run", id: "2026-11-21T01:11",
                                        headline: "the length rule disagrees with a manual check on most rewrites; the section-hash check is untested.",
                                        verdict: nil, date: "2026-11-21T01:11"))
        #expect(row.inProgress == 2)
        #expect(row.standingAsOf == "2026-11-21T09:00")
        #expect(row.resultsSinceStanding == 1)  // T1; the 01:11 run came before the 09:00 stamp
    }

    @Test func detachedFixtureDecodesRunningDetail() throws {
        let list = try LabDecode.list(Self.fixture("lab-list-detached"))
        let experiments = try #require(list.threads.first).experiments
        #expect(experiments.running == ["E2"])
        #expect(experiments.runningDetail.count == 1)
        let detail = try #require(experiments.runningDetail.first)
        #expect(detail == LabRunningDetail(eid: "E2", detached: true, elapsed: "1h05m",
                                           deadline: "12h00m", finished: false))
    }

    @Test func threadFixtureDecodes() throws {
        let thread = try LabDecode.thread(Self.fixture("lab-thread"))
        #expect(thread.schemaVersion == 1)
        #expect(thread.slug == "summary-drift")
        #expect(thread.status == "active")
        #expect(thread.visibility == "normal")
        #expect(thread.understanding.hasPrefix("Changed length is a weak guide"))
        #expect(thread.privateExperiments == 0)
        #expect(thread.unansweredComments == 1)

        #expect(thread.open.map(\.qid) == ["Q3", "Q5"])
        #expect(thread.answered.map(\.qid) == ["Q1", "Q2"])
        #expect(thread.answered[1].status == "dropped")
        #expect(thread.answered[0].note?.hasPrefix("no: it missed rewrites") == true)
        #expect(thread.open[0].note == nil)
        #expect(thread.open[0].when == "raised 2026-11-20")

        // Q3's comments: alex with one Scout reply, then a bare alex comment.
        let q3Comments = thread.open[0].comments
        #expect(q3Comments.count == 2)
        let first = try #require(q3Comments.first)
        #expect(first.author == "alex")
        #expect(first.isScout == false)
        #expect(first.stamp == nil)
        #expect(first.replies.count == 1)
        #expect(first.replies[0].author == "scout")
        #expect(first.replies[0].isScout)
        #expect(first.replies[0].stamp == "2026-11-21 01:11")
        #expect(q3Comments[1].replies.isEmpty)
        // The thread-level steer, with its own Scout reply.
        #expect(thread.comments.count == 1)
        #expect(thread.comments[0].replies.first?.isScout == true)

        #expect(thread.experiments.map(\.eid) == ["E2", "E1"])
        let e2 = try #require(thread.experiments.first { $0.eid == "E2" })
        #expect(e2.status == "planned")
        #expect(e2.target == "summary-drift-E2-section-hash")
        #expect(e2.note == nil)
        #expect(e2.frontmatter?.notBefore == "2026-11-21T13:00")
        #expect(e2.frontmatter?.costCapUsd == 1.0)
        #expect(e2.frontmatter?.questions == ["Q3"])
        #expect(e2.frontmatter?.timeoutHours == nil)
        #expect(e2.frontmatter?.models == nil)

        #expect(thread.evidence.count == 2)
        #expect(thread.evidence[0] == LabEvidence(target: "summary-drift-notes",
                                                  why: "why changed length is a weak staleness signal", line: 42,
                                                  title: "Why length misleads", asOf: "2026-11-19",
                                                  path: "knowledge-base/topics/summary-drift-notes.md"))
        #expect(thread.evidence[1].asOf == nil)
        #expect(thread.privateEvidence == 0)
        #expect(thread.timeline.count == 2)
        #expect(thread.timeline[0].tag == "research run")
        #expect(thread.timeline[0].stamp == "2026-11-21 01:11")
        #expect(thread.timeline[0].bullets.count == 5)
        #expect(thread.problems.isEmpty)

        let standing = try #require(thread.standing)
        #expect(standing.asOf == "2026-11-21T09:00")
        #expect(standing.resultsSince == 2)  // T4 and T1; the 01:11 run came before the stamp
        #expect(standing.text.hasPrefix("Changed length alone is a weak staleness signal."))
        #expect(thread.feed.first?.id == "T4")
        #expect(thread.feed.first?.key == "study:T4")
        #expect(thread.feed.first?.verdict == "PASS")
        #expect(thread.feed.map(\.kind) == ["study", "run", "study", "experiment", "question"])
        #expect(thread.feed[1].ref == nil)
        #expect(thread.feed[1].refs == [LabNoteRef(path: "knowledge-base/topics/regeneration-cost-notes.md",
                                                   title: "What a refresh costs")])
        #expect(thread.inProgress.map(\.id) == ["T2", "T3"])
        #expect(thread.inProgress[0].since == "2026-11-21")
        #expect(thread.privateResults == 0)
    }

    /// The new keys came without a schema bump: documents from an older engine decode
    /// with empty defaults.
    @Test func aDocumentFromAnOlderEngineDecodesWithDefaults() throws {
        let listData = try Self.editedList { doc in
            var threads = doc["threads"] as! [[String: Any]]
            for key in ["latest", "in_progress", "standing_as_of", "results_since_standing"] {
                threads[0].removeValue(forKey: key)
            }
            doc["threads"] = threads
        }
        let row = try #require(LabDecode.list(listData).threads.first)
        #expect(row.latest == nil)
        #expect(row.inProgress == 0)
        #expect(row.standingAsOf == nil)
        #expect(row.resultsSinceStanding == nil)
        #expect(row.slug == "summary-drift")

        var thread = try #require(JSONSerialization.jsonObject(with: Self.fixture("lab-thread")) as? [String: Any])
        for key in ["standing", "feed", "in_progress", "private_results"] {
            thread.removeValue(forKey: key)
        }
        let doc = try LabDecode.thread(JSONSerialization.data(withJSONObject: thread))
        #expect(doc.standing == nil)
        #expect(doc.feed == [])
        #expect(doc.inProgress == [])
        #expect(doc.privateResults == 0)
        #expect(doc.slug == "summary-drift")
    }

    /// The note links came without a schema bump too.
    @Test func aThreadWithoutLinksDecodesWithDefaults() throws {
        var thread = try #require(JSONSerialization.jsonObject(with: Self.fixture("lab-thread")) as? [String: Any])
        thread.removeValue(forKey: "private_evidence")
        thread["feed"] = (thread["feed"] as! [[String: Any]]).map { $0.filter { $0.key != "refs" } }
        thread["evidence"] = (thread["evidence"] as! [[String: Any]]).map {
            $0.filter { !["title", "as_of", "path"].contains($0.key) }
        }
        let doc = try LabDecode.thread(JSONSerialization.data(withJSONObject: thread))
        #expect(doc.feed.count == 5)
        #expect(doc.feed.allSatisfy { $0.refs == nil })
        #expect(doc.evidence[0] == LabEvidence(target: "summary-drift-notes",
                                               why: "why changed length is a weak staleness signal", line: 42))
        #expect(doc.privateEvidence == 0)

        thread["private_evidence"] = 2
        #expect(try LabDecode.thread(JSONSerialization.data(withJSONObject: thread)).privateEvidence == 2)
    }

    /// `path: null` is the engine saying the name leads to no one note; no `path` is an engine
    /// that never looked, whose names the app still tries.
    @Test func aSourceIsGuessedOnlyWhenTheEngineSaysNothing() throws {
        func row(_ path: String) throws -> LabEvidence {
            try JSONDecoder().decode(LabEvidence.self, from: Data(#"{"target":"a","why":"","line":1\#(path)}"#.utf8))
        }
        #expect(try row("").link == "a")
        #expect(try row(#","path":null"#).link == nil)
        #expect(try row(#","path":"knowledge-base/a.md""#).link == "knowledge-base/a.md")
        #expect(LabEvidence(target: "a", why: "", line: 1).link == "a")
    }

    @Test func usesFixtureDecodes() throws {
        let uses = try LabDecode.uses(Self.fixture("lab-uses"))
        let use = LabUse(slug: "summary-drift", title: "Keeping cached summaries honest")
        #expect(uses.notes == [
            "knowledge-base/topics/regeneration-cost-notes.md": [use],
            "knowledge-base/topics/summary-drift-notes.md": [use],
        ])
        #expect(throws: LabDecodeError.unsupportedSchema(2)) {
            try LabDecode.uses(Data(#"{"schema_version":2,"notes":{}}"#.utf8))
        }
    }

    /// `switches` is what the walkthrough's Experiments step is worded from. The expected
    /// values are read from the fixture's own JSON, never assumed.
    @Test func listFixtureDecodesSwitches() throws {
        let raw = try #require(JSONSerialization.jsonObject(with: Self.fixture("lab-list")) as? [String: Any])
        let json = try #require(raw["switches"] as? [String: Any])
        let switches = try #require(LabDecode.list(Self.fixture("lab-list")).switches)
        #expect(switches.experiments == (try #require(json["experiments"] as? Bool)))
        #expect(switches.detached == (try #require(json["detached"] as? Bool)))
        #expect(switches.weights == (try #require(json["weights"] as? Bool)))
        #expect(switches.gpu == (try #require(json["gpu"] as? Bool)))
    }

    /// An engine that doesn't send `switches` still decodes, with no switches.
    @Test func aListWithoutSwitchesDecodesNil() throws {
        let data = try Self.editedList { $0.removeValue(forKey: "switches") }
        let list = try LabDecode.list(data)
        #expect(list.switches == nil)
        #expect(list.threads.first?.slug == "summary-drift")
    }

    /// A malformed `switches` block reads as no switches; it never fails the whole list.
    @Test func aListWithMalformedSwitchesDecodesNil() throws {
        let data = try Self.editedList { $0["switches"] = ["experiments": "yes"] }
        let list = try LabDecode.list(data)
        #expect(list.switches == nil)
        #expect(list.threads.first?.slug == "summary-drift")
    }

    @Test func unknownSchemaIsRefused() throws {
        let data = try Self.editedList { $0["schema_version"] = 2 }
        #expect(throws: LabDecodeError.unsupportedSchema(2)) { try LabDecode.list(data) }

        var thread = try #require(JSONSerialization.jsonObject(with: Self.fixture("lab-thread")) as? [String: Any])
        thread["schema_version"] = 2
        let threadData = try JSONSerialization.data(withJSONObject: thread)
        #expect(throws: LabDecodeError.unsupportedSchema(2)) { try LabDecode.thread(threadData) }
    }

    @Test func unknownKeysAreIgnored() throws {
        let data = try Self.editedList { doc in
            var threads = doc["threads"] as! [[String: Any]]
            threads[0]["a_future_field"] = ["nested": true]
            doc["threads"] = threads
            doc["another_future_field"] = 7
        }
        let list = try LabDecode.list(data)
        #expect(list.threads.first?.slug == "summary-drift")
    }

    /// A hand-edited experiment note with a wrongly typed field loses that field, not the
    /// whole `lab show` (spec §9: the app's parser is tolerant).
    @Test func aWronglyTypedFrontmatterFieldIsDropped() throws {
        var thread = try #require(JSONSerialization.jsonObject(with: Self.fixture("lab-thread")) as? [String: Any])
        var experiments = try #require(thread["experiments"] as? [[String: Any]])
        let index = try #require(experiments.firstIndex { $0["eid"] as? String == "E2" })
        var frontmatter = try #require(experiments[index]["frontmatter"] as? [String: Any])
        frontmatter["cost_cap_usd"] = "1"
        frontmatter["questions"] = "Q3"
        experiments[index]["frontmatter"] = frontmatter
        thread["experiments"] = experiments
        let data = try JSONSerialization.data(withJSONObject: thread)

        let doc = try LabDecode.thread(data)
        let e2 = try #require(doc.experiments.first { $0.eid == "E2" })
        #expect(e2.frontmatter?.costCapUsd == nil)
        #expect(e2.frontmatter?.questions == nil)
        // The fields that were fine still read.
        #expect(e2.frontmatter?.notBefore == "2026-11-21T13:00")
    }

    /// `proposes_close` was added without a schema bump: a row from an engine that doesn't
    /// send it still decodes, as not proposing to close. A key that was always there is
    /// still required.
    @Test func aRowWithoutProposesCloseDecodesAsFalse() throws {
        let data = try Self.editedList { doc in
            var threads = doc["threads"] as! [[String: Any]]
            threads[0].removeValue(forKey: "proposes_close")
            doc["threads"] = threads
        }
        let row = try #require(LabDecode.list(data).threads.first)
        #expect(row.proposesClose == false)
        #expect(row.slug == "summary-drift")

        let missingSlug = try Self.editedList { doc in
            var threads = doc["threads"] as! [[String: Any]]
            threads[0].removeValue(forKey: "slug")
            doc["threads"] = threads
        }
        #expect(throws: DecodingError.self) { try LabDecode.list(missingSlug) }

        let proposing = try Self.editedList { doc in
            var threads = doc["threads"] as! [[String: Any]]
            threads[0]["proposes_close"] = true
            doc["threads"] = threads
        }
        #expect(try LabDecode.list(proposing).threads.first?.proposesClose == true)
    }

    @Test func aRowWithAnErrorAndNoLastRunDecodes() throws {
        let data = try Self.editedList { doc in
            var threads = doc["threads"] as! [[String: Any]]
            threads[0]["error"] = "frontmatter is not valid YAML"
            threads[0]["last_run"] = NSNull()
            doc["threads"] = threads
        }
        let row = try #require(LabDecode.list(data).threads.first)
        #expect(row.error == "frontmatter is not valid YAML")
        #expect(row.lastRun == nil)
    }
}
