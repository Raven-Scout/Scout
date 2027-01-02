import Foundation
import Testing
@testable import Scout

/// Settings ▸ Agent copies ▸ Review (#550 V4b3): the `scoutctl inbox review … --json` contract, the words the
/// confirmations use, and the only commands the sheet runs.
///
/// `inbox-review.json` is the engine's generated
/// `plugin/engine/tests/fixtures/contract/inbox-review.json`, bundled (root CLAUDE.md): one document with each command's
/// output under its own key. When it is regenerated, update the pins in `decodesTheSharedFixture`. Research from
/// agents (Settings ▸ Research from agents) reads `research-review.json`, made and laid out the same way.
@Suite("Inbox review")
@MainActor
struct InboxReviewTests {
    private final class FixtureAnchor {}

    static func fixture(_ name: String = "inbox-review") throws -> [String: Any] {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: name, withExtension: "json"))
        return try #require(try JSONSerialization.jsonObject(with: try Data(contentsOf: url)) as? [String: Any])
    }

    /// One command's output, as scoutctl prints it.
    static func part(_ key: String, of name: String = "inbox-review") throws -> Data {
        let value = try #require(try fixture(name)[key])
        return try JSONSerialization.data(withJSONObject: value, options: [.sortedKeys])
    }

    static func text(_ key: String, of name: String = "inbox-review") throws -> String {
        String(decoding: try part(key, of: name), as: UTF8.self)
    }

    static let observation = "01M7SQZHT000000000000000AB"
    static let promoted = "01M7ST8SJ000000000000000JK"
    static let kept = "01M7SSPFM000000000000000GH"

    // MARK: - The contract

    @Test func aWaitingDocumentCanBeAccepted() throws {
        func item(status: String) throws -> InboxReview.Item {
            let json = """
            [{"delegate": "grok-personal", "ulid": "\(Self.observation)", "kind": "document", "status": "\(status)",
              "proposed": "2026-11-19T11:10:00Z", "made_at": "2026-11-19T11:10:00Z", "text": "# Garden plan",
              "about": "Garden plan (revision 2)", "look_alikes": []}]
            """
            return try #require(InboxReview.items(Data(json.utf8))?.first)
        }
        let waiting = try item(status: "waiting")
        #expect(waiting.canAccept && waiting.about == "Garden plan (revision 2)")
        #expect(try !item(status: "accepted").canAccept)
        #expect(InboxConfirmView.detail(.accept(waiting)).contains("this one replaces it"))
    }

    @Test func decodesTheSharedFixture() throws {
        let items = try #require(InboxReview.items(try Self.part("review")))
        #expect(items.map(\.ulid) == [Self.observation, "01M7SRHVR000000000000000CD", "01M7SS45P000000000000000EF"])
        let obs = items[0], comment = items[1], limited = items[2]
        #expect(obs.kind == "observation" && obs.status == "waiting" && obs.delegate == "grok-personal")
        #expect(obs.text.contains(#"next\u{00A0}p"#))   // the engine shows the no-break space
        #expect(obs.lookAlikes == ["p\u{0430}yment"])
        #expect(obs.about == "Parts: supplier" && obs.source == "https://example.com/supplier-update")
        #expect(obs.canAccept && obs.sha256 == nil && obs.audience == nil)
        #expect(comment.kind == "comment" && comment.status == "held" && comment.tag == "AB12" && comment.canAccept)
        #expect(limited.kind == "op" && limited.status == "limited" && limited.op == "mark-done" && !limited.canAccept)

        let accept = try #require(InboxReview.decision(try Self.part("accept")))
        #expect(accept.outcome == "accepted" && accept.ulid == Self.kept)
        #expect(accept.notes.contains { $0.contains("can't be promoted or reverted") })

        let accepted = try #require(InboxReview.accepted(try Self.part("accepted")))
        #expect(accepted.map(\.ulid) == [Self.kept, Self.promoted])
        #expect(!accepted[0].promoted && accepted[0].promotedTo == nil)
        #expect(accepted[1].promoted && accepted[1].promotedTo == ["grok-personal", "duet", "research-bot"])

        let preview = try #require(InboxReview.preview(try Self.part("promote_preview")))
        #expect(preview.ulid == Self.promoted && preview.status == "accepted")
        #expect(preview.audience == ["grok-personal", "duet", "research-bot"])
        #expect(preview.sha256 == "73722d42c9f11bfedced4d69482169a58ae7c2b40380f8a85dfe8c2898a026f7")
        #expect(preview.text.contains("> The team meeting moved to Thursdays."))
        #expect(preview.about == nil && preview.source == nil)   // its title is Scout's neutral one, not the agent's

        #expect(try #require(InboxReview.decision(try Self.part("promote"))).outcome == "promoted")
        let back = try #require(InboxReview.preview(try Self.part("unpromote_preview")))
        #expect(back.status == "promoted" && back.audience == preview.audience)

        let refusal = try #require(InboxReview.refusal(try Self.part("refusal")))
        #expect(refusal.code == "already_promoted" && refusal.message == "refused: \(Self.promoted) is promoted already")
        #expect(InboxReview.decision(try Self.part("refusal")) == nil)
    }

    @Test func aPreviewWithoutAHashOrAudienceIsNotOne() throws {
        #expect(InboxReview.preview(try JSONSerialization.data(withJSONObject:
            try #require(try Self.fixture()["review"] as? [[String: Any]])[0])) == nil)
    }

    @Test func idsAndHashesAreCheckedBeforeTheyReachScoutctl() {
        #expect(InboxReview.isULID(Self.observation))
        for bad in ["", "01M7SQZHT000000000000000A", "01M7SQZHT000000000000000ABI", "81M7SQZHT000000000000000AB",
                    "01m7sqzht000000000000000ab", Self.observation + "\n", "--confirm"] {
            #expect(!InboxReview.isULID(bad), "\(bad)")
        }
        #expect(InboxReview.isSHA256(String(repeating: "a", count: 64)))
        #expect(!InboxReview.isSHA256(String(repeating: "A", count: 64)) && !InboxReview.isSHA256("abc"))
    }

    // MARK: - The words

    @Test func theConfirmationsNameWhoItConcerns() throws {
        let obs = try #require(InboxReview.items(try Self.part("review")))[0]
        #expect(InboxReview.header(obs) == "FROM AGENT delegate-grok-personal · observation · waiting")
        #expect(InboxReview.acceptButton(obs) == "Accept from delegate-grok-personal")
        #expect(InboxConfirmView.title(.accept(obs)) == "Accept this text from delegate-grok-personal?")
        #expect(InboxConfirmView.detail(.accept(obs)).contains("private"))
        let preview = try #require(InboxReview.preview(try Self.part("promote_preview")))
        #expect(InboxReview.promoteButton(preview) == "Promote to delegate-grok-personal, delegate-duet, delegate-research-bot")
        #expect(InboxConfirmView.detail(.promote(preview)).contains("An agent added later won't"))
        let back = try #require(InboxReview.preview(try Self.part("unpromote_preview")))
        #expect(InboxReview.unpromoteButton(back)
                == "Make private again: hide from delegate-grok-personal, delegate-duet, delegate-research-bot")
        let comment = try #require(InboxReview.items(try Self.part("review")))[1]
        #expect(InboxReview.header(comment) == "FROM AGENT delegate-grok-personal · comment add-comment [#AB12] 2026-11-19 · held")
        #expect(InboxConfirmView.detail(.accept(comment)).contains("never as yours"))
    }

    @Test func aPromoteNoOneWouldSeeOffersNoButton() throws {
        var obj = try #require(try Self.fixture()["promote_preview"] as? [String: Any])
        obj["audience"] = [String]()
        let preview = try #require(InboxReview.preview(try JSONSerialization.data(withJSONObject: obj)))
        #expect(InboxReview.promoteButton(preview) == nil && InboxConfirmView.button(.promote(preview)) == nil)
        #expect(InboxConfirmView.detail(.promote(preview)).contains("no one to promote it to"))
    }

    @Test func acceptedNotesReadInPlainWords() throws {
        let accepted = try #require(InboxReview.accepted(try Self.part("accepted")))
        #expect(InboxReviewSheet.acceptedState(accepted[0]) == "Accepted on 2026-11-19; private, seen by no agent.")
        #expect(InboxReviewSheet.acceptedState(accepted[1])
                == "Accepted on 2026-11-19; promoted to delegate-grok-personal, delegate-duet, delegate-research-bot.")
    }

    // MARK: - The service

    nonisolated private static let exe = URL(fileURLWithPath: "/engine/bin/scoutctl")

    private func runner() throws -> RuleBasedRunner {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "--accepted"], stdout: try Self.text("accepted"))
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "--delegate"], stdout: try Self.text("review"))
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "accept"], stdout: try Self.text("accept"))
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "reject"],
                  stdout: #"{"ok": true, "delegate": "grok-personal", "ulid": "01M7SQZHT000000000000000AB", "outcome": "rejected", "notes": []}"#)
        runner.on({ _, args in args.starts(with: ["inbox", "review", "promote"]) && args.contains("--preview") }) { _, _, _ in
            ProcessResult(exitCode: 0, stdout: try Self.part("promote_preview"), stderr: Data())
        }
        runner.on({ _, args in args.starts(with: ["inbox", "review", "unpromote"]) && args.contains("--preview") }) { _, _, _ in
            ProcessResult(exitCode: 0, stdout: try Self.part("unpromote_preview"), stderr: Data())
        }
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "promote"], stdout: try Self.text("promote"))
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "unpromote"],
                  stdout: #"{"ok": true, "delegate": "grok-personal", "ulid": "01M7ST8SJ000000000000000JK", "outcome": "unpromoted", "notes": []}"#)
        return runner
    }

    private func service(_ runner: RuleBasedRunner, exe: URL? = InboxReviewTests.exe) -> InboxReviewService {
        InboxReviewService(runner: runner, environment: ["SCOUT_DATA_DIR": "/v"], scoutctl: { exe })
    }

    private static let reads = [["inbox", "review", "--delegate", "grok-personal", "--json"],
                                ["inbox", "review", "--accepted", "--delegate", "grok-personal", "--json"]]

    @Test func openingOnlyReads() async throws {
        let runner = try runner()
        let svc = service(runner)
        await svc.open("grok-personal")
        #expect(runner.calls(to: "scoutctl") == Self.reads)
        #expect(runner.calls.first?.environment["SCOUT_DATA_DIR"] == "/v")
        #expect(svc.items.count == 3 && svc.accepted.count == 2 && svc.message == nil && svc.work == nil)
    }

    @Test func acceptPassesTheULIDTwiceAndSaysItStaysPrivate() async throws {
        let runner = try runner()
        let svc = service(runner)
        await svc.open("grok-personal")
        await svc.accept(svc.items[0])
        #expect(runner.calls(to: "scoutctl").dropFirst(2).first
                == ["inbox", "review", "accept", Self.observation, "--confirm", Self.observation, "--json"])
        #expect(svc.message?.contains(InboxReview.acceptedObservationNote) == true && !svc.failed)
    }

    @Test func anOpOverTheLimitIsNeverAccepted() async throws {
        let runner = try runner()
        let svc = service(runner)
        await svc.open("grok-personal")
        await svc.accept(svc.items[2])
        #expect(runner.calls(to: "scoutctl") == Self.reads)
        await svc.reject(svc.items[2])
        #expect(runner.calls(to: "scoutctl").dropFirst(2).first
                == ["inbox", "review", "reject", "01M7SS45P000000000000000EF", "--json"])
    }

    @Test func promoteSendsBackThePreviewsHashAndNamesExactlyItsAudience() async throws {
        let runner = try runner()
        let svc = service(runner)
        await svc.open("grok-personal")
        let preview = try #require(await svc.previewPromote(svc.accepted[1]))
        #expect(runner.calls(to: "scoutctl").last == ["inbox", "review", "promote", Self.promoted, "--preview", "--json"])
        #expect(runner.calls(to: "scoutctl").count == 3)   // a preview doesn't reload
        await svc.promote(preview)
        #expect(runner.calls(to: "scoutctl")[3] == [
            "inbox", "review", "promote", Self.promoted, "--to", "grok-personal,duet,research-bot",
            "--previewed", "73722d42c9f11bfedced4d69482169a58ae7c2b40380f8a85dfe8c2898a026f7",
            "--confirm", Self.promoted, "--json",
        ])
        #expect(svc.message?.contains("Visible to grok-personal, duet, research-bot") == true)
    }

    @Test func unpromoteSendsBackThePreviewsHash() async throws {
        let runner = try runner()
        let svc = service(runner)
        await svc.open("grok-personal")
        let back = try #require(await svc.previewUnpromote(svc.accepted[1]))
        await svc.unpromote(back)
        #expect(runner.calls(to: "scoutctl")[3] == ["inbox", "review", "unpromote", Self.promoted, "--previewed",
                                                    "cc6a23aab355eb4970fb149fae99ac2f5b46483ca1ef54879bd06f097b2a9cf0",
                                                    "--json"])
        #expect(svc.message?.hasPrefix("Private again") == true)
    }

    @Test func aRefusalIsShownInTheEnginesWords() async throws {
        let runner = RuleBasedRunner()
        let refusal = try Self.text("refusal")
        runner.on({ _, args in args.contains("--preview") }) { _, _, _ in
            ProcessResult(exitCode: 2, stdout: Data(refusal.utf8), stderr: Data())
        }
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "--accepted"], stdout: try Self.text("accepted"))
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "--delegate"], stdout: try Self.text("review"))
        let svc = service(runner)
        await svc.open("grok-personal")
        #expect(await svc.previewPromote(svc.accepted[0]) == nil)
        #expect(svc.failed && svc.message == "refused: \(Self.promoted) is promoted already")
    }

    @Test func nothingRunsForAnItemOrIdTheEngineDidNotList() async throws {
        let runner = try runner()
        let svc = service(runner)
        await svc.open("Not An Id")
        #expect(runner.calls.isEmpty)
        await svc.open("grok-personal")
        var forged = try #require(try Self.fixture()["review"] as? [[String: Any]])[0]
        forged["ulid"] = "01M7SQZHT000000000000000ZZ"
        let item = try JSONDecoder().decode(InboxReview.Item.self, from: JSONSerialization.data(withJSONObject: forged))
        await svc.accept(item)
        await svc.reject(item)
        #expect(runner.calls(to: "scoutctl") == Self.reads)
    }

    @Test func aPreviewThatNamesNoOneIsRefusedWithAMessage() async throws {
        let runner = try runner()
        let svc = service(runner)
        await svc.open("grok-personal")
        var obj = try #require(try Self.fixture()["promote_preview"] as? [String: Any])
        obj["audience"] = ["author"]   // reserved: never a delegate id
        let preview = try JSONDecoder().decode(InboxReview.Item.self, from: JSONSerialization.data(withJSONObject: obj))
        await svc.promote(preview)
        #expect(runner.calls(to: "scoutctl") == Self.reads)
        #expect(svc.failed && svc.message?.hasPrefix("Nothing was promoted") == true)
        #expect(!DelegateStatus.isDelegateID("author") && DelegateStatus.isDelegateID("co-author"))
    }

    @Test func noEngineRunsNothing() async {
        let runner = RuleBasedRunner()
        let svc = service(runner, exe: nil)
        await svc.open("grok-personal")
        #expect(runner.calls.isEmpty && svc.failed && svc.message == "Scout's engine isn't set up yet.")
    }

    // MARK: - Research from agents

    static let first = String(repeating: "a", count: 32)
    static let broken = String(repeating: "c", count: 32)
    static let rejectable = String(repeating: "d", count: 32)

    /// The fixture's waiting research, then another note under the id its `reject` answers for.
    static func researchList(adding id: String? = nil) throws -> String {
        var notes = try #require(try fixture("research-review")["research"] as? [[String: Any]])
        if let id {
            var extra = notes[1]
            extra["note_id"] = id
            extra["path"] = "knowledge-base/from-agents/agnes/2026-12-15-\(id).md"
            notes.append(extra)
        }
        return String(decoding: try JSONSerialization.data(withJSONObject: notes), as: UTF8.self)
    }

    private func researchRunner(list: String? = nil, accept: String? = nil, exit: Int32 = 0) throws -> RuleBasedRunner {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "research"],
                  stdout: try list ?? Self.researchList(adding: Self.rejectable))
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "research-accept"],
                  stdout: try accept ?? Self.text("accept", of: "research-review"), exit: exit)
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "research-reject"],
                  stdout: try Self.text("reject", of: "research-review"))
        return runner
    }

    /// The listed note with `id`, with other values for the fields in `changes`.
    static func note(_ id: String, _ changes: [String: Any] = [:]) throws -> InboxReview.Research {
        let notes = try #require(try fixture("research-review")["research"] as? [[String: Any]])
        let raw = (notes.first { $0["note_id"] as? String == id } ?? notes[0].merging(["note_id": id]) { _, new in new })
            .merging(changes) { _, new in new }
        return try JSONDecoder().decode(InboxReview.Research.self, from: JSONSerialization.data(withJSONObject: raw))
    }

    private static let researchRead = ["inbox", "review", "research", "--json"]

    @Test func decodesTheSharedResearchFixture() throws {
        let notes = try #require(InboxReview.researchList(try Self.part("research", of: "research-review")))
        #expect(notes.map(\.noteID) == [Self.first, String(repeating: "b", count: 32), Self.broken])   // the engine's order
        #expect(notes[0].title == #"How solar\u{00A0}tariffs work"#)   // the engine shows the no-break space
        #expect(notes[0].agentName == "Research helper" && notes[0].createdAt == "2026-12-15T11:30:00Z")
        #expect(notes[0].agnesRun == "https://agnes.example.com/runs/1")
        #expect(notes.map(\.sha256) == [   // the hash of each note's bytes, which accept passes back
            "23dd178bd12497cc3884fbe3f483447eaa4e3b5d195db58ab8edc15f0ed52ffd",
            "95b7eb46fe8a70271756a1e60708f0b2526c59b4bbf56e7d872b2552dfaca38f",
            "b63d7ccc1e58235b92980f3bbeba98a49fc9e3ec526a543f1b1734795f54e2de",
        ])
        #expect(notes[0].text.hasPrefix("# How solar") && notes[0].text.hasSuffix("(<https://example.com/tariffs>)"))
        #expect(notes[2].title == "2026-12-15-\(Self.broken).md" && notes[2].text.contains("title: Broken"))
        #expect(notes[2].agentName.isEmpty && notes[2].createdAt.isEmpty && notes[2].agnesRun.isEmpty)

        let accept = try #require(InboxReview.researchDecision(try Self.part("accept", of: "research-review")))
        #expect(accept.outcome == "accepted" && accept.noteID == Self.first && accept.commit != nil)
        #expect(accept.path == "knowledge-base/from-agents/agnes/2026-12-15-how-solar-tariffs-work.md")
        let reject = try #require(InboxReview.researchDecision(try Self.part("reject", of: "research-review")))
        #expect(reject.outcome == "rejected" && reject.noteID == Self.rejectable)
        #expect(InboxReview.refusal(try Self.part("refusal", of: "research-review"))?.code == "note_unreadable")
        #expect(InboxReview.researchDecision(try Self.part("refusal", of: "research-review")) == nil)
    }

    @Test func researchWithoutItsHashIsNotReadable() throws {
        var notes = try #require(try Self.fixture("research-review")["research"] as? [[String: Any]])
        notes[1]["sha256"] = nil
        #expect(InboxReview.researchList(try JSONSerialization.data(withJSONObject: notes)) == nil)
    }

    @Test func aResearchIDIsThirtyTwoHexCharacters() {
        #expect(InboxReview.isResearchID("0123456789abcdef0123456789abcdef"))
        for bad in ["", String(repeating: "a", count: 31), String(repeating: "a", count: 33),
                    String(repeating: "A", count: 32), String(repeating: "g", count: 32), Self.first + "\n",
                    "--confirm", Self.observation] {
            #expect(!InboxReview.isResearchID(bad), "\(bad)")
        }
    }

    @Test func loadingResearchOnlyReads() async throws {
        let runner = try researchRunner()
        let svc = service(runner)
        await svc.loadResearch()
        #expect(runner.calls(to: "scoutctl") == [Self.researchRead])
        #expect(runner.calls.first?.environment["SCOUT_DATA_DIR"] == "/v")
        #expect(svc.research.count == 4 && svc.researchMessage == nil && !svc.researchFailed)
        #expect(svc.researchReadError == nil && svc.work == nil)
        #expect(svc.items.isEmpty && svc.delegate == nil && svc.message == nil)
    }

    @Test func acceptingResearchPassesTheIDTwiceAndTheHashOfWhatWasShown() async throws {
        let runner = try researchRunner()
        let svc = service(runner)
        await svc.loadResearch()
        let shown = try #require(svc.research.first)
        #expect(await svc.acceptResearch(shown) == .decided)
        #expect(runner.calls(to: "scoutctl") == [
            Self.researchRead,
            ["inbox", "review", "research-accept", Self.first, "--confirm", Self.first, "--previewed", shown.sha256, "--json"],
            Self.researchRead,
        ])
        #expect(svc.researchMessage == "Accepted. Scheduled runs can read it from now on." && !svc.researchFailed)
        #expect(svc.work == nil)
    }

    /// The note was read again while it was open: the hash is still that of the text the owner read, and the engine
    /// says the note changed.
    @Test func aNoteThatChangedMeanwhileIsRefusedInTheEnginesWords() async throws {
        let refusal = #"{"ok": false, "code": "note_changed", "message": "refused: the note changed since you read it"}"#
        let runner = try researchRunner(accept: refusal, exit: 2)
        let svc = service(runner)
        await svc.loadResearch()
        let shown = try Self.note(Self.first, ["sha256": String(repeating: "e", count: 64), "text": "What it said before."])
        #expect(!svc.research.contains(shown))
        #expect(await svc.acceptResearch(shown) == .refused(code: "note_changed"))
        #expect(runner.calls(to: "scoutctl").dropFirst().first == [
            "inbox", "review", "research-accept", Self.first, "--confirm", Self.first,
            "--previewed", String(repeating: "e", count: 64), "--json",
        ])
        #expect(svc.researchFailed && svc.researchMessage == "refused: the note changed since you read it")
        #expect(runner.calls(to: "scoutctl").last == Self.researchRead)
    }

    @Test func aMalformedHashRunsNothing() async throws {
        let runner = try researchRunner()
        let svc = service(runner)
        await svc.loadResearch()
        for bad in ["", "abc", String(repeating: "A", count: 64), String(repeating: "a", count: 64) + "\n", "--json"] {
            #expect(await svc.acceptResearch(try Self.note(Self.first, ["sha256": bad])) == .failed, "\(bad)")
        }
        #expect(runner.calls(to: "scoutctl") == [Self.researchRead])
        #expect(svc.researchFailed && svc.researchMessage?.hasPrefix("Nothing was accepted") == true)
    }

    /// The engine lists a note whose file it can't read with no hash, and says in its text what to check.
    @Test func aNoteTheEngineCouldNotReadSaysSoOnAccept() async throws {
        let runner = try researchRunner()
        let svc = service(runner)
        await svc.loadResearch()
        #expect(await svc.acceptResearch(try Self.note(Self.first, ["sha256": ""])) == .failed)
        #expect(runner.calls(to: "scoutctl") == [Self.researchRead])
        #expect(svc.researchFailed && svc.researchMessage?.contains("Scout can't read this note") == true)
    }

    @Test func rejectingResearchSaysSoWithoutTheGitCommand() async throws {
        let runner = try researchRunner()
        let svc = service(runner)
        await svc.loadResearch()
        #expect(await svc.rejectResearch(Self.rejectable) == .decided)
        #expect(runner.calls(to: "scoutctl") == [
            Self.researchRead, ["inbox", "review", "research-reject", Self.rejectable, "--json"], Self.researchRead,
        ])
        #expect(svc.researchMessage == "Rejected. The note is out of the vault; git history keeps it.")
        #expect(!svc.researchFailed)
    }

    @Test func aRefusedAcceptKeepsTheNoteAndTheEnginesWords() async throws {
        let runner = try researchRunner(accept: try Self.text("refusal", of: "research-review"), exit: 2)
        let svc = service(runner)
        await svc.loadResearch()
        #expect(await svc.acceptResearch(try Self.note(Self.broken)) == .refused(code: "note_unreadable"))
        let refusal = try #require(InboxReview.refusal(try Self.part("refusal", of: "research-review")))
        #expect(svc.researchFailed && svc.researchMessage == refusal.message)
        #expect(runner.calls(to: "scoutctl").last == Self.researchRead)   // read again, and the words are still there
        #expect(svc.research.contains { $0.noteID == Self.broken } && svc.researchReadError == nil)
        #expect(svc.message == nil && !svc.failed)   // never in a delegate's sheet
        await svc.loadResearch()
        #expect(svc.researchMessage == nil && !svc.researchFailed)
    }

    @Test func aDecisionAboutSomethingElseIsAFailure() async throws {
        let other = try researchRunner()   // `accept` answers for the first note only
        let svc = service(other)
        await svc.loadResearch()
        #expect(await svc.acceptResearch(try Self.note(Self.broken)) == .failed)
        #expect(svc.researchFailed && svc.researchMessage != nil)
        let rejected = #"{"ok": true, "outcome": "rejected", "note_id": "\#(Self.first)", "path": "p", "notes": []}"#
        let wrong = service(try researchRunner(accept: rejected))
        await wrong.loadResearch()
        #expect(await wrong.acceptResearch(try Self.note(Self.first)) == .failed)
        #expect(wrong.researchFailed)
    }

    @Test func nothingRunsForResearchTheEngineDidNotList() async throws {
        let runner = try researchRunner()
        let svc = service(runner)
        #expect(await svc.acceptResearch(try Self.note(Self.first)) == .failed)   // nothing listed yet
        await svc.loadResearch()
        for id in [String(repeating: "e", count: 32), "--confirm", "", Self.first + "\n"] {
            #expect(await svc.acceptResearch(try Self.note(id)) == .failed)
            #expect(await svc.rejectResearch(id) == .failed)
        }
        #expect(runner.calls(to: "scoutctl") == [Self.researchRead])
    }

    /// An id the engine listed but that isn't one never becomes an argument.
    @Test func aListedIDThatIsNotOneRunsNothing() async throws {
        let runner = try researchRunner(list: try Self.researchList(adding: "--help"))
        let svc = service(runner)
        await svc.loadResearch()
        #expect(svc.research.last?.noteID == "--help")
        #expect(await svc.rejectResearch("--help") == .failed)
        #expect(await svc.acceptResearch(try #require(svc.research.last)) == .failed)
        #expect(svc.researchFailed && svc.researchMessage?.hasPrefix("Nothing was accepted") == true)
        #expect(runner.calls(to: "scoutctl") == [Self.researchRead])
    }

    @Test func aFailedRereadKeepsTheLastListAndSaysSo() async throws {
        let runner = RuleBasedRunner()
        var reads = 0
        let list = try Self.researchList()
        runner.on({ _, args in args == Self.researchRead }) { _, _, _ in
            reads += 1
            return reads == 1 ? ProcessResult(exitCode: 0, stdout: Data(list.utf8), stderr: Data())
                : ProcessResult(exitCode: 1, stdout: Data(), stderr: Data("Traceback: boom".utf8))
        }
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "research-accept"],
                  stdout: try Self.text("accept", of: "research-review"))
        let svc = service(runner)
        await svc.loadResearch()
        #expect(await svc.acceptResearch(try Self.note(Self.first)) == .decided)
        #expect(svc.research.count == 3 && svc.researchReadError != nil)
        #expect(svc.researchMessage?.hasPrefix("Accepted.") == true && !svc.researchFailed)
        await svc.loadResearch()
        #expect(svc.research.count == 3 && svc.researchFailed && svc.researchMessage == svc.researchReadError)
        #expect(svc.researchMessage?.contains("boom") == false)
    }

    @Test func aListThatCannotBeReadSaysWhy() async throws {
        let old = RuleBasedRunner()
        old.on(tool: "scoutctl", stderr: "Error: No such command 'research'.", exit: 2)
        let tooOld = service(old)
        await tooOld.loadResearch()
        #expect(tooOld.researchReadError == "This engine is too old to show research from agents. Update the engine to see it.")

        let refusing = service(try researchRunner(list: try Self.text("refusal", of: "research-review")))
        await refusing.loadResearch()
        #expect(refusing.researchReadError?.hasPrefix("refused: ") == true && refusing.researchFailed)

        let none = RuleBasedRunner()
        let noEngine = service(none, exe: nil)
        await noEngine.loadResearch()
        #expect(none.calls.isEmpty && noEngine.researchReadError == "Scout's engine isn't set up yet.")

        let garbled = RuleBasedRunner()
        garbled.on(tool: "scoutctl", stdout: "not json", exit: 1)
        let unreadable = service(garbled)
        await unreadable.loadResearch()
        #expect(unreadable.researchReadError
                == "Couldn't read the research from agents. Run scoutctl inbox review research in Terminal to see why.")
        #expect(noEngine.message == nil)
    }

    @Test func aDelegatesMessageNeverShowsInTheResearchSheet() async throws {
        let runner = try researchRunner()
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "--accepted"], stdout: try Self.text("accepted"))
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "--delegate"], stdout: try Self.text("review"))
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "accept"], stdout: try Self.text("refusal"), exit: 2)
        let svc = service(runner)
        await svc.loadResearch()
        await svc.open("grok-personal")
        await svc.accept(svc.items[0])
        let refusal = svc.message
        #expect(svc.failed && refusal != nil)
        #expect(svc.researchMessage == nil && !svc.researchFailed)
        await svc.acceptResearch(try Self.note(Self.first))
        #expect(svc.message == refusal && svc.failed)
        #expect(svc.researchMessage?.hasPrefix("Accepted.") == true)
    }

    /// The card reads the list on its own, so an agent's sheet opened meanwhile must wait for that read, not come
    /// up empty; and only one inbox step runs at a time.
    @Test func anInboxOpenedWhileResearchIsReadLoadsAfterIt() async throws {
        let runner = RuleBasedRunner()
        let (gate, release) = AsyncStream<Void>.makeStream()
        let list = try Self.researchList()
        runner.on({ _, args in args == Self.researchRead }) { _, _, _ in
            for await _ in gate {}
            return ProcessResult(exitCode: 0, stdout: Data(list.utf8), stderr: Data())
        }
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "--accepted"], stdout: try Self.text("accepted"))
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "--delegate"], stdout: try Self.text("review"))
        let svc = service(runner)
        let reading = Task { await svc.loadResearch() }
        while runner.calls.isEmpty { await Task.yield() }
        let opening = Task { await svc.open("grok-personal") }
        for _ in 0..<20 { await Task.yield() }
        #expect(svc.work == .loadingResearch && runner.calls.count == 1)
        release.finish()
        await reading.value
        await opening.value
        #expect(runner.calls(to: "scoutctl") == [Self.researchRead] + Self.reads)
        #expect(svc.items.count == 3 && svc.research.count == 3 && svc.work == nil)
    }

    /// A runner whose `at`-th read of the research list waits for `gate`, and whose accept answers `accept`.
    private func gatedResearch(at: Int, _ gate: AsyncStream<Void>, accept: String? = nil, exit: Int32 = 0,
                               gateAccept: Bool = false) throws -> RuleBasedRunner {
        let runner = RuleBasedRunner()
        let list = try Self.researchList()
        var reads = 0
        runner.on({ _, args in args == Self.researchRead }) { _, _, _ in
            reads += 1
            if reads == at { for await _ in gate {} }
            return ProcessResult(exitCode: 0, stdout: Data(list.utf8), stderr: Data())
        }
        let answer = try accept ?? Self.text("accept", of: "research-review")
        runner.on({ _, args in args.starts(with: ["inbox", "review", "research-accept"]) }) { _, _, _ in
            if gateAccept { for await _ in gate {} }
            return ProcessResult(exitCode: exit, stdout: Data(answer.utf8), stderr: Data())
        }
        return runner
    }

    /// Accept pressed while the list is read again waits for that read, then runs: it is never dropped unsaid.
    @Test func aDecisionWaitsForARunningRead() async throws {
        let (gate, release) = AsyncStream<Void>.makeStream()
        let runner = try gatedResearch(at: 2, gate)
        let svc = service(runner)
        await svc.loadResearch()
        let shown = try #require(svc.research.first)
        let reading = Task { await svc.loadResearch() }
        while runner.calls.count < 2 { await Task.yield() }
        let accepting = Task { await svc.acceptResearch(shown) }
        for _ in 0..<20 { await Task.yield() }
        #expect(svc.work == .loadingResearch && runner.calls.count == 2)
        release.finish()
        await reading.value
        #expect(await accepting.value == .decided)
        #expect(runner.calls(to: "scoutctl") == [
            Self.researchRead, Self.researchRead,
            ["inbox", "review", "research-accept", Self.first, "--confirm", Self.first, "--previewed", shown.sha256, "--json"],
            Self.researchRead,
        ])
        #expect(svc.researchMessage?.hasPrefix("Accepted.") == true)
    }

    /// A read asked for while a decision runs waits for it and reads nothing more: the decision read the list
    /// again already, and its words stay.
    @Test func aReadThatWaitedBehindADecisionKeepsItsWords() async throws {
        let (gate, release) = AsyncStream<Void>.makeStream()
        let refusal = #"{"ok": false, "code": "dirty", "message": "refused: the note has edits not committed yet"}"#
        let runner = try gatedResearch(at: 0, gate, accept: refusal, exit: 2, gateAccept: true)
        let svc = service(runner)
        await svc.loadResearch()
        let accepting = Task { await svc.acceptResearch(try Self.note(Self.first)) }
        while runner.calls.count < 2 { await Task.yield() }
        let reading = Task { await svc.loadResearch() }
        for _ in 0..<20 { await Task.yield() }
        release.finish()
        #expect(try await accepting.value == .refused(code: "dirty"))
        await reading.value
        #expect(runner.calls(to: "scoutctl").filter { $0 == Self.researchRead }.count == 2)
        #expect(svc.researchFailed && svc.researchMessage == "refused: the note has edits not committed yet")
        #expect(svc.work == nil)
    }

    /// Settings left and opened again during a slow read: the first read's view is gone, so nobody is told that it
    /// failed, and the second, which waited behind it, reads the list itself.
    @Test func aReadBehindOneWhoseViewWentAwayReportsItsFailure() async throws {
        let (gate, release) = AsyncStream<Void>.makeStream()
        let runner = RuleBasedRunner()
        runner.on({ _, args in args == Self.researchRead }) { _, _, _ in
            await Task.detached { for await _ in gate {} }.value   // as with the real runner, a cancel doesn't stop it
            return ProcessResult(exitCode: 2, stdout: Data(), stderr: Data("Error: No such command 'research'.".utf8))
        }
        let svc = service(runner)
        let gone = Task { await svc.loadResearch() }
        while runner.calls.isEmpty { await Task.yield() }
        gone.cancel()
        let reading = Task { await svc.loadResearch() }
        for _ in 0..<20 { await Task.yield() }
        release.finish()
        await gone.value
        await reading.value
        #expect(runner.calls(to: "scoutctl") == [Self.researchRead, Self.researchRead])
        #expect(svc.researchReadError?.hasPrefix("This engine is too old") == true && svc.researchFailed)
        #expect(svc.work == nil)
    }

    /// Accept pressed while a read runs that finds the note gone (decided in Terminal): nothing runs, and it says so.
    @Test func aDecisionOnANoteThatIsGoneSaysSo() async throws {
        let (gate, release) = AsyncStream<Void>.makeStream()
        let runner = RuleBasedRunner()
        var reads = 0
        let list = try Self.researchList()
        runner.on({ _, args in args == Self.researchRead }) { _, _, _ in
            reads += 1
            if reads == 2 { for await _ in gate {} }
            return ProcessResult(exitCode: 0, stdout: Data((reads == 1 ? list : "[]").utf8), stderr: Data())
        }
        let svc = service(runner)
        await svc.loadResearch()
        let shown = try #require(svc.research.first)
        let reading = Task { await svc.loadResearch() }
        while runner.calls.count < 2 { await Task.yield() }
        let accepting = Task { await svc.acceptResearch(shown) }
        for _ in 0..<20 { await Task.yield() }
        release.finish()
        await reading.value
        #expect(await accepting.value == .failed)
        #expect(svc.researchFailed && svc.researchMessage == "Nothing was accepted: this note isn't waiting for you any more.")
        #expect(await svc.rejectResearch(shown.noteID) == .failed)
        #expect(svc.researchMessage == "Nothing was rejected: this note isn't waiting for you any more.")
        #expect(runner.calls(to: "scoutctl") == [Self.researchRead, Self.researchRead])
    }

    /// Accept pressed twice before the buttons redraw: the note is decided once, and the second press leaves the
    /// first one's words alone.
    @Test func aSecondPressKeepsWhatTheFirstOneSaid() async throws {
        let (gate, release) = AsyncStream<Void>.makeStream()
        let runner = RuleBasedRunner()
        var decided = false
        let list = try Self.researchList()
        let answer = try Self.text("accept", of: "research-review")
        runner.on({ _, args in args == Self.researchRead }) { _, _, _ in
            ProcessResult(exitCode: 0, stdout: Data((decided ? "[]" : list).utf8), stderr: Data())
        }
        runner.on({ _, args in args.starts(with: ["inbox", "review", "research-accept"]) }) { _, _, _ in
            for await _ in gate {}
            decided = true
            return ProcessResult(exitCode: 0, stdout: Data(answer.utf8), stderr: Data())
        }
        let svc = service(runner)
        await svc.loadResearch()
        let shown = try #require(svc.research.first)
        let first = Task { await svc.acceptResearch(shown) }
        while runner.calls.count < 2 { await Task.yield() }
        let second = Task { await svc.acceptResearch(shown) }
        for _ in 0..<20 { await Task.yield() }
        release.finish()
        #expect(await first.value == .decided)
        #expect(await second.value == .failed)
        #expect(runner.calls(to: "scoutctl").count == 3)
        #expect(svc.researchMessage?.hasPrefix("Accepted.") == true && !svc.researchFailed)
    }

    /// Research is no proposal: it never counts in the agents' inbox, which Today and the sidebar badge show.
    @Test func waitingResearchNeverCountsInTheAgentsInbox() async throws {
        let vault = FileManager.default.temporaryDirectory.appendingPathComponent("research-inbox-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: vault) }
        let runner = RuleBasedRunner()
        let list = try Self.researchList()
        let status = #"{"schema_version": 1, "state": "ok", "owner": true, "skipped": 0, "inbox_state": "ok", "delegates": ["#
            + AgentInboxTests.delegate("alpha", review: 2) + "]}"
        runner.on({ _, args in args == Self.researchRead }) { _, _, _ in
            ProcessResult(exitCode: 0, stdout: Data(list.utf8), stderr: Data())
        }
        runner.on({ _, args in args.starts(with: ["delegate", "status"]) }) { _, _, _ in
            ProcessResult(exitCode: 0, stdout: Data(status.utf8), stderr: Data())
        }
        let state = AppState(configuration: .testing(scoutDirectory: vault, runner: runner))
        await state.inboxReview.loadResearch()
        await state.delegateStatus.refresh()
        #expect(state.inboxReview.research.count == 3)
        #expect(state.agentInbox.waiting == 2 && state.agentInbox.badge == 2)
    }

    /// The sheet adds no inbox write path beyond review's. Every `scoutctl inbox` command goes through
    /// `InboxReviewService.runInbox`, whose `Command` allows review's own steps and research's three only:
    /// an `"inbox"` literal anywhere else in the app fails, and none of pull, apply, revert or sync appears in the
    /// service as a command.
    @Test func theAppNeverPullsAppliesRevertsOrSyncsAnInbox() throws {
        #expect(InboxReviewService.Command.allCases.map(\.rawValue)
                == ["review", "accept", "reject", "promote", "unpromote", "research", "research-accept", "research-reject"])
        let source = URL(fileURLWithPath: #filePath)   // …/apps/macos/ScoutTests/Engine/InboxReviewTests.swift
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Scout")
        let files = try #require(FileManager.default.enumerator(at: source, includingPropertiesForKeys: nil))
            .compactMap { $0 as? URL }.filter { $0.pathExtension == "swift" }
        #expect(files.count > 20)
        var inService = 0
        for file in files {
            let text = try String(contentsOf: file, encoding: .utf8)
            let count = text.components(separatedBy: #""inbox""#).count - 1
            if file.lastPathComponent == "InboxReviewService.swift" {
                inService = count
                for word in [#""pull""#, #""apply""#, #""revert""#, #""sync""#, "case pull", "case apply", "case revert",
                             "case sync"] {
                    #expect(!text.contains(word), "InboxReviewService.swift mentions \(word)")
                }
            } else {
                #expect(count == 0, "\(file.lastPathComponent) has an \"inbox\" literal outside InboxReviewService")
            }
            guard ["InboxReview.swift", "InboxReviewService.swift", "InboxReviewSheet.swift", "ResearchReviewSheet.swift"]
                .contains(file.lastPathComponent) else { continue }
            for word in ["FileManager", "contentsOf", "delegate-inbox/state", ".textSelection", "AttributedString",
                         "LocalizedString", "LocalizationValue", "markdown:", "Link("] {
                #expect(!text.contains(word), "\(file.lastPathComponent) mentions \(word)")
            }
            // `Text(.init(title))` renders a title's Markdown without naming the type that does it.
            #expect(!text.contains(#/\(\s*\.init\(/#), "\(file.lastPathComponent) hides a type behind .init(")
            guard file.lastPathComponent == "ResearchReviewSheet.swift" else { continue }
            var texts = 0
            for match in text.matches(of: #/\bText\(\s*([^\n]*)/#) {
                texts += 1
                let argument = match.1   // the app's own words are a `Self.` constant or a literal with nothing put in
                #expect(argument.starts(with: #/verbatim:|Self\.[a-z]+\)|"[^"\\]*"\)/#), "Text(\(argument) isn't verbatim")
            }
            #expect(texts > 10)
        }
        #expect(inService == 1)   // runInbox's argv, and nothing else
    }
}
