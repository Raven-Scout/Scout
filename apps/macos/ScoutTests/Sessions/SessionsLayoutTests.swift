import Foundation
import Testing
@testable import Scout

/// The lookups the page and the sidebar badge share: which sessions count,
/// what a project is called, who started whom.
@Suite("SessionsLayout")
struct SessionsLayoutTests {
    private let home = "/Users/alex"

    private func ids(_ sessions: [AgentSession]) -> [String] { sessions.map(\.id) }

    // MARK: What counts

    @Test func scoutsOwnRunsAndArchivedSessionsAreNeverListed() throws {
        let index = try SessionsFixture.index()
        let unlisted = index.sessions.filter { !SessionsLayout.isListed($0) }
        #expect(Set(ids(unlisted)) == ["local_SR", "local_D"])
    }

    @Test func theBadgeCountsOnlyListedSessionsThatNeedYou() throws {
        #expect(SessionsLayout.needsYouCount(in: try SessionsFixture.index()) == 1)
        let needs: [String: Any] = ["state": "needs_you"]
        // One of Scout's own runs and an archived session never raise the badge.
        let more = try SessionsFixture.index(patching: ["local_SR": needs, "local_D": needs, "local_U": needs])
        #expect(SessionsLayout.needsYouCount(in: more) == 2)
    }

    // MARK: Ordering

    @Test func sessionsThatTieOnEverythingButIdKeepAStableOrder() throws {
        var twin = try SessionsFixture.rawSession("local_Q")
        twin["id"] = "local_P"  // sorts before "local_Q"
        let index = try SessionsFixture.index(patching: [:], addingSessions: [twin])
        let a = try #require(SessionsFixture.session("local_P", in: index))
        let b = try #require(SessionsFixture.session("local_Q", in: index))
        #expect(SessionsLayout.recencyOrder(a, b))
        #expect(!SessionsLayout.recencyOrder(b, a))
        #expect(!SessionsLayout.recencyOrder(a, a))
        let newer = try #require(SessionsFixture.session("local_R", in: index))
        #expect(SessionsLayout.recencyOrder(newer, a) && !SessionsLayout.recencyOrder(a, newer))
    }

    // MARK: Who started whom

    @Test func parentAndChildrenResolveThroughTheIndex() throws {
        let index = try SessionsFixture.index()
        let child = try #require(SessionsFixture.session("local_C", in: index))
        let parent = try #require(SessionsFixture.session("local_A", in: index))
        #expect(SessionsLayout.parent(of: child, in: index)?.id == "local_A")
        #expect(ids(SessionsLayout.children(of: parent, in: index)) == ["local_C"])
        #expect(SessionsLayout.parent(of: parent, in: index) == nil)
    }

    // MARK: Project names

    @Test func anUnknownProjectKeyFallsBackToItsBasename() throws {
        let index = try SessionsFixture.index()
        #expect(SessionsLayout.projectName(for: "/Users/alex/code/zed", in: index) == "zed")
        #expect(SessionsLayout.projectName(for: "/Users/alex/code/example-repo", in: index) == "Example Repo")
    }

    @Test func aProjectNamedOnlyBySessionsStillGetsItsFolderName() throws {
        let index = try SessionsFixture.index()
        #expect(SessionsLayout.projectNames(in: index, home: home)["/Users/alex/code/other-repo"] == "other-repo")
    }

    @Test func uniqueNamesReadAsWritten() {
        let names = DisplayName.projectNames(
            [("/Users/alex/code/example-repo", "Example Repo"), ("/Users/alex/Scout", "Scout")], home: home)
        #expect(names == ["/Users/alex/code/example-repo": "Example Repo", "/Users/alex/Scout": "Scout"])
    }

    @Test func sameNamedFoldersGetTheShortestPathThatDiffers() {
        let names = DisplayName.projectNames(
            [("/Users/alex/Scout", "Scout"), ("/Users/alex/code/Scout", "Scout")], home: home)
        #expect(names["/Users/alex/Scout"] == "Scout (~/Scout)")
        #expect(names["/Users/alex/code/Scout"] == "Scout (code/Scout)")
    }

    @Test func aDifferentFolderNameIsEnough() {
        let names = DisplayName.projectNames(
            [("/Users/alex/code/scout-plugin", "Scout"), ("/Users/alex/Scout", "scout")], home: home)
        // Names compare without case, so these two clash too.
        #expect(names["/Users/alex/code/scout-plugin"] == "Scout (scout-plugin)")
        #expect(names["/Users/alex/Scout"] == "scout (Scout)")
    }

    @Test func pathsOutsideHomeAndRepeatedKeysAreHandled() {
        let names = DisplayName.projectNames(
            [("/srv/a/app", "App"), ("/srv/b/app", "App"), ("/srv/a/app", "Ignored"), ("cloud-group", "App")],
            home: home)
        #expect(names["/srv/a/app"] == "App (a/app)")
        #expect(names["/srv/b/app"] == "App (b/app)")
        #expect(names["cloud-group"] == "App (cloud-group)")
        #expect(Set(names.values).count == 3)
    }

    @Test func trailingSlashesDontCountAndTheFallbackNeverShowsTheHomePath() {
        let names = DisplayName.projectNames(
            [("/Users/alex/Scout/", "Scout"), ("/Users/alex/code/Scout", "Scout")], home: home + "/")
        #expect(names["/Users/alex/Scout/"] == "Scout (~/Scout)")
        #expect(names["/Users/alex/code/Scout"] == "Scout (code/Scout)")
        // Two spellings of one folder can't be told apart: both show its
        // whole path, from `~`, never `/Users/…`.
        let same = DisplayName.projectNames(
            [("/Users/alex/a/Scout", "Scout"), ("/Users/alex/a/Scout/", "Scout")], home: home)
        #expect(same["/Users/alex/a/Scout"] == "Scout (~/a/Scout)")
        #expect(same["/Users/alex/a/Scout/"] == "Scout (~/a/Scout)")
        #expect(!same.values.contains { $0.contains(home) })
    }

    @Test func rowsAndThePaneTellTwoSameNamedProjectsApart() throws {
        var second = try SessionsFixture.rawSession("local_W")
        second["id"] = "local_W2"
        second["project_key"] = "/Users/alex/code/Scout"
        second["cwd"] = "/Users/alex/code/Scout"
        second["origin_cwd"] = "/Users/alex/code/Scout"
        second["cli_session_id"] = "aaaaaaaa-0000-0000-0000-000000000099"
        let index = try SessionsFixture.index(
            patching: [:],
            addingProjects: [["key": "/Users/alex/code/Scout", "name": "Scout", "group_id": NSNull(),
                              "counts": ["waiting": 1]]],
            addingSessions: [second])
        #expect(SessionsLayout.projectName(for: "/Users/alex/code/Scout", in: index, home: home) == "Scout (code/Scout)")
        #expect(SessionsLayout.projectName(for: "/Users/alex/Scout", in: index, home: home) == "Scout (~/Scout)")
        let row = try #require(SessionsPage(index: index, home: home).waiting.first { $0.id == "local_W2" })
        #expect(row.projectName == "Scout (code/Scout)")
    }
}
