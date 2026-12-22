import Foundation
import Testing
@testable import Scout

/// `State` drives the Action Items view's placeholder/error chrome, and it
/// hand-rolls `==` because `.failed` wraps a non-Equatable `Error`. These pin
/// that comparison down.
@Suite("ActionItemsDocumentService.State equality")
struct ActionItemsDocumentServiceStateTests {

    private let day = Date(timeIntervalSince1970: 1_781_600_000)
    private let other = Date(timeIntervalSince1970: 1_781_700_000)

    private func document(title: String = "Tuesday") -> ActionItemsDocument {
        ActionItemsDocument(
            date: day, title: title, preamble: [], sections: [],
            sourceURL: URL(fileURLWithPath: "/tmp/2026-06-15.md"), sourceBytes: 10)
    }

    private typealias State = ActionItemsDocumentService.State

    @Test("idle equals idle")
    func idle_equality() {
        #expect(State.idle == State.idle)
    }

    @Test("loading compares on its date")
    func loading_comparesDate() {
        #expect(State.loading(day) == State.loading(day))
        #expect(State.loading(day) != State.loading(other))
    }

    @Test("loaded compares on its document")
    func loaded_comparesDocument() {
        #expect(State.loaded(document()) == State.loaded(document()))
        #expect(State.loaded(document()) != State.loaded(document(title: "Wednesday")))
    }

    @Test("missing compares on both date and expected URL")
    func missing_comparesDateAndURL() {
        let a = URL(fileURLWithPath: "/tmp/a.md")
        let b = URL(fileURLWithPath: "/tmp/b.md")
        #expect(State.missing(date: day, expectedURL: a)
                == State.missing(date: day, expectedURL: a))
        #expect(State.missing(date: day, expectedURL: a)
                != State.missing(date: other, expectedURL: a))
        #expect(State.missing(date: day, expectedURL: a)
                != State.missing(date: day, expectedURL: b))
    }

    @Test("all failures compare equal — the wrapped error isn't Equatable")
    func failed_ignoresUnderlyingError() {
        struct A: Error {}
        struct B: Error {}
        #expect(State.failed(A()) == State.failed(B()))
    }

    @Test("different cases never compare equal")
    func acrossCases_neverEqual() {
        struct A: Error {}
        let states: [State] = [
            .idle,
            .loading(day),
            .loaded(document()),
            .missing(date: day, expectedURL: URL(fileURLWithPath: "/tmp/a.md")),
            .failed(A()),
        ]
        for (i, lhs) in states.enumerated() {
            for (j, rhs) in states.enumerated() where i != j {
                #expect(lhs != rhs, "case \(i) should not equal case \(j)")
            }
        }
    }
}
