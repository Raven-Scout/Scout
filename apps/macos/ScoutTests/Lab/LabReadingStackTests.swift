import Testing
import Foundation
@testable import Scout

@Suite("Lab reading stack")
struct LabReadingStackTests {
    private static let drift = LabReadingPage.thread("summary-drift")
    private static let alex = LabReadingPage.note("knowledge-base/people/alex.md")
    private static let topic = LabReadingPage.note("knowledge-base/topics/drift.md")

    private static func stack(_ pages: [LabReadingPage], base: String? = nil) -> LabReadingStack {
        var stack = LabReadingStack()
        for page in pages { stack.open(page, base: base) }
        return stack
    }

    // MARK: - Stack

    @Test func openThenBackRestoresTheEarlierPages() {
        var stack = Self.stack([Self.drift, Self.alex])
        #expect(stack.pages == [Self.drift, Self.alex])
        #expect(stack.top == Self.alex)
        stack.back()
        #expect(stack.pages == [Self.drift])
        #expect(stack.top == Self.drift)
    }

    @Test func backOnAnEmptyStackDoesNothing() {
        var stack = LabReadingStack()
        stack.back()
        #expect(stack.pages.isEmpty)
        #expect(stack.top == nil)
    }

    @Test func openingTheBaseThreadEmptiesTheStack() {
        var stack = Self.stack([Self.alex, Self.topic], base: "summary-drift")
        stack.open(Self.drift, base: "summary-drift")
        #expect(stack.pages.isEmpty)
    }

    @Test func overTheFindingsAThreadIsPushedLikeAnyPage() {
        let stack = Self.stack([Self.alex, Self.drift], base: nil)
        #expect(stack.pages == [Self.alex, Self.drift])
    }

    @Test func openingAPageInTheStackReturnsToIt() {
        var stack = Self.stack([Self.drift, Self.alex, Self.topic])
        stack.open(Self.drift, base: nil)
        #expect(stack.pages == [Self.drift])
    }

    @Test func openingThePageOnTopChangesNothing() {
        var stack = Self.stack([Self.drift, Self.alex])
        let before = stack
        stack.open(Self.alex, base: nil)
        #expect(stack == before)
    }

    @Test func clearDropsEveryPage() {
        var stack = Self.stack([Self.drift, Self.alex])
        stack.clear()
        #expect(stack.pages.isEmpty)
    }

    // MARK: - Routes

    private static func route(_ target: String, state: KnowledgeBaseService.State = .loaded,
                              found: String?) -> LabLinkRoute {
        LabLinkRoute.route(target, state: state) { _ in found }
    }

    @Test func aThreadsFrontPageOpensTheThread() {
        #expect(Self.route("summary-drift", found: "knowledge-base/lab/summary-drift/summary-drift.md")
                == .page(Self.drift))
    }

    @Test(arguments: [
        "knowledge-base/lab/summary-drift/timeline.md",
        "knowledge-base/lab/summary-drift/experiments/e1/e1.md",
        "knowledge-base/lab/lab.md",
        "knowledge-base/topics/topics.md",
        "knowledge-base/projects/lab/summary-drift/summary-drift.md",
        "lab/summary-drift/summary-drift.md",
        "knowledge-base/lab/summary-drift/summary-drift.yaml",
    ])
    func anyOtherPathOpensAsANote(path: String) {
        #expect(LabLinkRoute.threadSlug(ofPath: path) == nil)
        #expect(Self.route("target", found: path) == .page(.note(path)))
    }

    @Test(arguments: [KnowledgeBaseService.State.idle, .loading])
    func anIndexNotBuiltYetWaits(state: KnowledgeBaseService.State) {
        #expect(Self.route("alex", state: state, found: nil) == .wait)
    }

    @Test(arguments: [
        KnowledgeBaseService.State.loaded,
        .failed("unreadable"),
        .missing(URL(fileURLWithPath: "/nowhere")),
    ])
    func aTargetWithNoNoteIsMissingAsAsked(state: KnowledgeBaseService.State) {
        #expect(Self.route("Ghost#Role", state: state, found: nil) == .missing("Ghost#Role"))
    }

    @Test func aRealIndexResolvesFullPathsAndHeadings() {
        let index = KBIndex(
            stemPaths: ["alex": ["knowledge-base/people/alex.md"],
                        "summary-drift": ["knowledge-base/lab/summary-drift/summary-drift.md"]],
            outByFile: [:], textByFile: [:], typeByFile: [:], vaultNames: [])
        func route(_ target: String) -> LabLinkRoute {
            LabLinkRoute.route(target, state: .loaded) { index.resolve($0) }
        }
        #expect(route("knowledge-base/people/alex.md") == .page(Self.alex))
        #expect(route("alex#Role") == .page(Self.alex))
        #expect(route("knowledge-base/lab/summary-drift/summary-drift.md") == .page(Self.drift))
        #expect(route("summary-drift#Findings") == .page(Self.drift))
    }
}
