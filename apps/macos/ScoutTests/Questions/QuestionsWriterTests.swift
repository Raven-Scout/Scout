import Foundation
import Testing
@testable import Scout

/// A small synthetic vault with an answers inbox and a questions state file.
private struct QuestionsTempVault {
    static let inbox = VaultLayout.answersInbox
    static let state = QuestionsWriter.statePath

    let root: URL

    init() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("questions-writer-\(UUID().uuidString)")
        try write(Self.inbox, "# Answers\n")
        try write(Self.state, #"{"snoozed": {}, "stopped": []}"# + "\n")
    }

    func url(_ rel: String) -> URL { root.appendingPathComponent(rel) }

    func write(_ rel: String, _ text: String) throws {
        let u = url(rel)
        try FileManager.default.createDirectory(at: u.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: u)
    }

    func append(_ rel: String, _ text: String) throws {
        try write(rel, (read(rel) ?? "") + text)
    }

    func read(_ rel: String) -> String? { try? String(contentsOf: url(rel), encoding: .utf8) }
    func bytes(_ rel: String) -> Data? { try? Data(contentsOf: url(rel)) }
}

private let scoutctlURL = URL(fileURLWithPath: "/opt/scout/bin/scoutctl")
private let prefix = ["--vault", "/tmp/questions-writer-vault"]
private let renewal = "Who owns the renewal thread now: Priya or Sam? The issue PROJ-1234 still names Sam, and Slack says Priya took it over."

private func changed(_ paths: [String]) -> ProcessResult {
    let quoted = paths.map { "\"\($0)\"" }.joined(separator: ", ")
    return ProcessResult(exitCode: 0, stdout: Data(#"{"schema_version": 1, "changed": [\#(quoted)]}"#.utf8), stderr: Data())
}

/// The runner the real verbs would be: an answer, a decision or a dismissal appends an inbox
/// entry (a dismissal also stoplists), a snooze writes the state file, a reopen drops the entry.
private func verbRunner(_ vault: QuestionsTempVault) -> LabRecordingRunner {
    LabRecordingRunner { args in
        let verb = args.dropFirst(prefix.count + 1).first ?? "?"
        let id = args.dropFirst(prefix.count + 2).first ?? "?"
        switch verb {
        case "answer", "decide":
            try vault.append(QuestionsTempVault.inbox, "\n## \(id) · \(verb) · 2026-12-15 10:32\n")
            return changed([QuestionsTempVault.inbox])
        case "dismiss":
            try vault.write(QuestionsTempVault.state, #"{"snoozed": {}, "stopped": ["\#(id)"]}"# + "\n")
            try vault.append(QuestionsTempVault.inbox, "\n## \(id) · dismiss · 2026-12-15 10:32\n")
            return changed([QuestionsTempVault.inbox, QuestionsTempVault.state])
        case "snooze":
            try vault.write(QuestionsTempVault.state, #"{"snoozed": {"\#(id)": "2026-12-16"}, "stopped": []}"# + "\n")
            return changed([QuestionsTempVault.state])
        default:
            try vault.write(QuestionsTempVault.inbox, "# Answers\n")
            return changed([QuestionsTempVault.inbox])
        }
    }
}

@MainActor
private struct Harness {
    let vault: QuestionsTempVault
    let listRunner: QuestionsStubRunner
    let service: QuestionsService
    let undo = VaultUndoController()
    let writer: QuestionsWriter

    init(_ vault: QuestionsTempVault, runner: any ProcessRunner, git: (any GitServiceProtocol)? = LabCommitLog(),
         engine: URL? = scoutctlURL, list: Data? = nil) throws {
        self.vault = vault
        listRunner = QuestionsStubRunner([QuestionsTestData.ok(try list ?? QuestionsTestData.fixtureData())])
        service = QuestionsService(scoutctl: { engine }, argumentsPrefix: prefix, runner: listRunner,
                                   vault: vault.root, fileEvents: QuestionsPushedEvents())
        writer = QuestionsWriter(scoutctl: { engine }, argumentsPrefix: prefix, vault: vault.root, runner: runner,
                                 git: git, service: service, undo: undo)
    }

    func listReads() async -> Int { await listRunner.recorded().count }
}

/// The fixture with its first open question's text swapped for `renewal`, so a commit
/// message that quoted the question would show.
private func listWithLongQuestion() throws -> (Data, String) {
    let doc = try QuestionsContractTests.fixture()
    let id = try #require(doc.questions.first { $0.state == .open }).id
    var json = try #require(try JSONSerialization.jsonObject(with: QuestionsTestData.fixtureData()) as? [String: Any])
    var questions = try #require(json["questions"] as? [[String: Any]])
    let index = try #require(questions.firstIndex { $0["id"] as? String == id })
    questions[index]["question"] = renewal
    json["questions"] = questions
    return (try JSONSerialization.data(withJSONObject: json), id)
}

@MainActor
@Suite("QuestionsWriter")
struct QuestionsWriterTests {
    @Test func argumentsForEveryOp() {
        #expect(QuestionsWriter.arguments(for: .answer(id: "q-1", text: "Priya owns it")) ==
                ["questions", "answer", "q-1", "--text", "Priya owns it", "--json"])
        #expect(QuestionsWriter.arguments(for: .decide(id: "q-1")) == ["questions", "decide", "q-1", "--json"])
        #expect(QuestionsWriter.arguments(for: .dismiss(id: "q-1")) == ["questions", "dismiss", "q-1", "--json"])
        #expect(QuestionsWriter.arguments(for: .snooze(id: "q-1")) == ["questions", "snooze", "q-1", "--json"])
        #expect(QuestionsWriter.arguments(for: .snooze(id: "q-1", until: "2026-12-20")) ==
                ["questions", "snooze", "q-1", "--until", "2026-12-20", "--json"])
        #expect(QuestionsWriter.arguments(for: .reopen(id: "q-1")) == ["questions", "reopen", "q-1", "--json"])
    }

    @Test func eachOpRunsItsExactArgumentsInTheVault() async throws {
        let vault = try QuestionsTempVault()
        let runner = verbRunner(vault)
        let h = try Harness(vault, runner: runner)
        let ops: [QuestionOp] = [.answer(id: "q-1", text: "Priya"), .decide(id: "q-2"), .dismiss(id: "q-3"),
                                 .snooze(id: "q-4"), .reopen(id: "q-1")]
        for op in ops {
            guard case .success = await h.writer.run(op) else { Issue.record("\(op) failed"); continue }
        }
        let calls = await runner.calls
        #expect(calls.map(\.arguments) == ops.map { prefix + QuestionsWriter.arguments(for: $0) })
        #expect(calls.allSatisfy { $0.executable == scoutctlURL && $0.workingDirectory == vault.root })
    }

    @Test func anAnswerCommitsExactlyTheChangedFiles() async throws {
        let vault = try QuestionsTempVault()
        let (list, id) = try listWithLongQuestion()
        let git = LabCommitLog()
        let h = try Harness(vault, runner: verbRunner(vault), git: git, list: list)
        await h.service.refresh()

        let result = await h.writer.run(.answer(id: id, text: "Priya, since 3 Dec"))
        let write = try result.get()
        #expect(write.commitFailed == nil)
        #expect(write.change?.urls == [vault.url(QuestionsTempVault.inbox)])
        let commits = await git.commits
        // The subject names the question by id only: repo sync copies a laptop subject to the mirror, and
        // the question may come from a private note.
        #expect(commits == [.init(paths: [QuestionsTempVault.inbox], message: "Answer a question: \(id)")])
        #expect(commits.allSatisfy { !$0.message.contains("renewal") && !$0.message.contains("Priya") })
    }

    /// A run that drops another entry while the verb runs is in the before/after pair: undoing the pair
    /// would bring that entry back, so there is no undo (as the other writers refuse a mixed edit).
    @Test func anotherEntryChangingInTheSameMomentIsNotUndoable() async throws {
        let vault = try QuestionsTempVault()
        let other = "\n## q-0b0b0b0b0b0b · decide · 2026-12-15 09:00\n- file: knowledge-base/work/a.md\n- question: Which one, Alex?\n"
        try vault.append(QuestionsTempVault.inbox, other)
        let git = LabCommitLog()
        let runner = LabRecordingRunner { _ in
            // The run removed its entry between the two snapshots; the verb added its own.
            try vault.write(QuestionsTempVault.inbox, "# Answers\n\n## q-1a1a1a1a1a1a · answer · 2026-12-15 10:32\n")
            return changed([QuestionsTempVault.inbox])
        }
        let h = try Harness(vault, runner: runner, git: git)
        let write = try await h.writer.run(.answer(id: "q-1a1a1a1a1a1a", text: "Priya")).get()
        #expect(write.change == nil)
        #expect(h.undo.latest == nil)
        #expect(h.undo.notice?.contains("Undo isn't available") == true)
        // The write itself landed and is committed.
        #expect(await git.commits.map(\.paths) == [[QuestionsTempVault.inbox]])
    }

    @Test func replacingTheQuestionsOwnEntryIsStillUndoable() async throws {
        let vault = try QuestionsTempVault()
        let other = "\n## q-0b0b0b0b0b0b · decide · 2026-12-15 09:00\n- file: knowledge-base/work/a.md\n- question: Which one, Alex?\n"
        let mine = "\n## q-1a1a1a1a1a1a · decide · 2026-12-15 09:10\n- file: knowledge-base/work/b.md\n- question: Who signs, Sam?\n"
        try vault.append(QuestionsTempVault.inbox, mine + other)
        let runner = LabRecordingRunner { _ in
            try vault.write(QuestionsTempVault.inbox, "# Answers\n"
                + mine.replacingOccurrences(of: "decide · 2026-12-15 09:10", with: "answer · 2026-12-15 10:32")
                + "\n> Priya\n" + other)
            return changed([QuestionsTempVault.inbox])
        }
        let h = try Harness(vault, runner: runner)
        let write = try await h.writer.run(.answer(id: "q-1a1a1a1a1a1a", text: "Priya")).get()
        #expect(write.change != nil)
        #expect(h.undo.latest?.actionName == "Answer Question")
    }

    /// Every verb's subject names the question by id only, never by its words.
    @Test func commitMessagesNameTheVerbAndTheIdOnly() throws {
        let id = "q-3f9a1c2b7d10"
        #expect(QuestionOp.answer(id: id, text: "Priya, since 3 Dec").commitMessage == "Answer a question: \(id)")
        #expect(QuestionOp.decide(id: id).commitMessage == "Let Scout decide: \(id)")
        #expect(QuestionOp.dismiss(id: id).commitMessage == "Dismiss a question: \(id)")
        #expect(QuestionOp.snooze(id: id).commitMessage == "Snooze a question: \(id)")
        #expect(QuestionOp.snooze(id: id, until: "2026-12-20").commitMessage == "Snooze a question: \(id)")
        #expect(QuestionOp.reopen(id: id).commitMessage == "Reopen a question: \(id)")
    }

    @Test func anInboxEditIsItsOwnWhenNoOtherEntryMoves() {
        let other = "## q-0b0b0b0b0b0b · decide · 2026-12-15 09:00\n- file: a.md\n- question: Which one, Alex?\n"
        let mine = "## q-1a1a1a1a1a1a · answer · 2026-12-15 10:32\n- file: b.md\n- question: Who signs, Sam?\n\n> Priya\n"
        func own(_ before: String?, _ after: String?) -> Bool {
            QuestionsWriter.isOwnInboxEdit(of: "q-1a1a1a1a1a1a", before: before.map { Data($0.utf8) },
                                           after: after.map { Data($0.utf8) })
        }
        // Added (also as the file's first entry), replaced, removed; a blank line between sections is free.
        #expect(own(nil, "# Answers\n\n" + mine))
        #expect(own("# Answers\n\n" + other, "# Answers\n\n" + other + "\n" + mine))
        #expect(own("# Answers\n\n" + mine + "\n" + other, "# Answers\n\n" + other))
        #expect(own("# Answers\n\n" + mine + "\n" + other,
                    "# Answers\n\n" + mine.replacingOccurrences(of: "Priya", with: "Sam") + "\n" + other))
        // Another entry gone, added or changed in the same moment.
        #expect(!own("# Answers\n\n" + other, "# Answers\n\n" + mine))
        #expect(!own("# Answers\n", "# Answers\n\n" + other + "\n" + mine))
        #expect(!own("# Answers\n\n" + other,
                     "# Answers\n\n" + other.replacingOccurrences(of: "decide", with: "dismiss") + "\n" + mine))
    }

    @Test func onlyTheInboxAndTheStateAreEverCommitted() async throws {
        let vault = try QuestionsTempVault()
        let git = LabCommitLog()
        // The engine names a note and a path outside the vault besides the inbox, and leaves out the
        // state file it also wrote.
        let runner = LabRecordingRunner { _ in
            try vault.append(QuestionsTempVault.inbox, "\n## q-1 · dismiss · 2026-12-15 10:32\n")
            try vault.write(QuestionsTempVault.state, #"{"snoozed": {}, "stopped": ["q-1"]}"# + "\n")
            try vault.write("knowledge-base/work/x.md", "# x\n")
            return changed([QuestionsTempVault.inbox, "knowledge-base/work/x.md", "../x"])
        }
        let h = try Harness(vault, runner: runner, git: git)
        let write = try await h.writer.run(.dismiss(id: "q-1")).get()
        #expect(await git.commits.map(\.paths) == [[QuestionsTempVault.inbox, QuestionsTempVault.state]])
        #expect(Set(write.change?.urls ?? []) == [vault.url(QuestionsTempVault.inbox), vault.url(QuestionsTempVault.state)])
    }

    @Test func commitPathsAreTheCandidatesOnly() {
        let inbox = QuestionsTempVault.inbox, state = QuestionsTempVault.state
        #expect(QuestionsWriter.commitPaths(reported: [state, inbox], moved: []) == [inbox, state])
        #expect(QuestionsWriter.commitPaths(reported: ["knowledge-base/work/x.md", "../x"], moved: [state]) == [state])
        #expect(QuestionsWriter.commitPaths(reported: [], moved: []).isEmpty)
    }

    @Test func aDismissalCommitsTheInboxAndTheState() async throws {
        let vault = try QuestionsTempVault()
        let git = LabCommitLog()
        let h = try Harness(vault, runner: verbRunner(vault), git: git)
        let write = try await h.writer.run(.dismiss(id: "q-3")).get()
        #expect(await git.commits.map(\.paths) == [[QuestionsTempVault.inbox, QuestionsTempVault.state]])
        #expect(Set(write.change?.urls ?? []) == [vault.url(QuestionsTempVault.inbox), vault.url(QuestionsTempVault.state)])
    }

    @Test func aCommitFailureStillCountsAsWritten() async throws {
        let vault = try QuestionsTempVault()
        let h = try Harness(vault, runner: verbRunner(vault), git: LabFailingGit())
        let write = try await h.writer.run(.answer(id: "q-1", text: "Priya")).get()
        #expect(write.commitFailed == "index.lock exists")
        #expect(write.change != nil)
        #expect(vault.read(QuestionsTempVault.inbox)?.contains("q-1 · answer") == true)
        // Still undoable: the bytes are on disk.
        #expect(h.undo.latest?.actionName == QuestionOp.answer(id: "q-1", text: "Priya").actionName)
    }

    @Test func aGoneQuestionIsAProblemAndTheListReloads() async throws {
        let vault = try QuestionsTempVault()
        let gone = QuestionsTestData.failed(2, "Error: that question is no longer there; reload the list (a run may have settled it)\n")
        let git = LabCommitLog()
        let h = try Harness(vault, runner: QuestionsStubRunner([gone]), git: git)
        let before = vault.bytes(QuestionsTempVault.inbox)

        let result = await h.writer.run(.answer(id: "q-gone", text: "Priya"))
        guard case .failure(let problem) = result else { Issue.record("expected a problem, got \(result)"); return }
        #expect(problem.kind == .notFound)
        #expect(problem.message.contains("no longer there"))
        #expect(problem.retryable == false)
        #expect(await h.listReads() == 1)
        #expect(await git.commits.isEmpty)
        #expect(vault.bytes(QuestionsTempVault.inbox) == before)
        #expect(h.undo.latest == nil)
    }

    @Test func anOldEngineIsAnEnvironmentProblem() async throws {
        let vault = try QuestionsTempVault()
        let old = QuestionsTestData.failed(2, "Usage: scoutctl [OPTIONS] COMMAND [ARGS]...\nError: No such command 'questions'.")
        let h = try Harness(vault, runner: QuestionsStubRunner([old]))
        guard case .failure(let problem) = await h.writer.run(.decide(id: "q-1")) else { Issue.record("expected a problem"); return }
        #expect(problem.kind == .environment)
    }

    @Test func anotherRefusalSaysTheEnginesWords() async throws {
        let vault = try QuestionsTempVault()
        let refused = QuestionsTestData.failed(2, "Error: --until 2026-12-01 is not after today (2026-12-15)\n")
        let h = try Harness(vault, runner: QuestionsStubRunner([refused]))
        guard case .failure(let problem) = await h.writer.run(.snooze(id: "q-1", until: "2026-12-01")) else {
            Issue.record("expected a problem"); return
        }
        #expect(problem.kind == .failed)
        #expect(problem.message == "--until 2026-12-01 is not after today (2026-12-15)")
    }

    @Test func aGatedEngineRunsNothing() async throws {
        let vault = try QuestionsTempVault()
        let runner = verbRunner(vault)
        let h = try Harness(vault, runner: runner, engine: nil)
        guard case .failure(let problem) = await h.writer.run(.decide(id: "q-1")) else { Issue.record("expected a problem"); return }
        #expect(problem.kind == .environment)
        #expect(await runner.calls.isEmpty)
    }

    @Test func anEngineThatCantBeStartedSaysSo() async throws {
        let vault = try QuestionsTempVault()
        let h = try Harness(vault, runner: LabLaunchFailingRunner())
        guard case .failure(let problem) = await h.writer.run(.decide(id: "q-1")) else { Issue.record("expected a problem"); return }
        #expect(problem.kind == .environment)
        #expect(problem.message == EngineLaunchFailure.message)
    }

    @Test func everyWriteRefreshesTheService() async throws {
        let vault = try QuestionsTempVault()
        let h = try Harness(vault, runner: verbRunner(vault))
        _ = await h.writer.run(.snooze(id: "q-4"))
        #expect(await h.listReads() == 1)
        #expect(h.service.availability == .ready)
    }

    @Test func undoRestoresTheInboxBytes() async throws {
        let vault = try QuestionsTempVault()
        let inboxBefore = vault.bytes(QuestionsTempVault.inbox)
        let git = LabCommitLog()
        let h = try Harness(vault, runner: verbRunner(vault), git: git)
        let write = try await h.writer.run(.answer(id: "q-1", text: "Priya")).get()
        #expect(vault.bytes(QuestionsTempVault.inbox) != inboxBefore)
        #expect(h.undo.latest?.actionName == "Answer Question")

        try await h.writer.restore(try #require(write.change), .undo)
        #expect(vault.bytes(QuestionsTempVault.inbox) == inboxBefore)
        #expect(await git.commits.last?.message == "app: undo answer question")
    }

    @Test func theToastsUndoRestoresTheInboxToo() async throws {
        let vault = try QuestionsTempVault()
        let inboxBefore = vault.bytes(QuestionsTempVault.inbox)
        let h = try Harness(vault, runner: verbRunner(vault))
        _ = try await h.writer.run(.decide(id: "q-2")).get()
        h.undo.undoLatest(with: nil)
        await h.undo.lastRun?.value
        #expect(vault.bytes(QuestionsTempVault.inbox) == inboxBefore)
    }
}
