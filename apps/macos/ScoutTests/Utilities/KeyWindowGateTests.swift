import Foundation
import Testing

@MainActor
@Suite("Key window gate deadlines", .serialized)
struct KeyWindowGateTests {
    @Test func aTimedOutWaiterNeverRunsOrKeepsTheTurn() async throws {
        var entered = false
        try await KeyWindowGate.run {
            do {
                try await KeyWindowGate.run(waitingAtMost: .milliseconds(20)) { entered = true }
                Issue.record("a queued waiter ignored its deadline")
            } catch let error as KeyWindowGate.WaitTimedOut {
                #expect(error.description.contains("aTimedOutWaiterNeverRunsOrKeepsTheTurn"))
                #expect(error.description.contains("holder:"))
                #expect(error.description.contains("queued:"))
            }
            #expect(!entered)
        }
        // An expired continuation must be removed, or release hands the turn
        // to a caller that has already left and this next caller hangs.
        await KeyWindowGate.run { entered = true }
        #expect(entered)
    }

    @Test func cancellingAQueuedWaiterRemovesIt() async throws {
        var entered = false
        try await KeyWindowGate.run {
            let waiter = Task { @MainActor in
                try await KeyWindowGate.run(waitingAtMost: .seconds(5)) { entered = true }
            }
            try await Task.sleep(for: .milliseconds(20))
            waiter.cancel()
            do {
                try await waiter.value
                Issue.record("a cancelled waiter returned successfully")
            } catch is CancellationError {
                // Cancellation must finish while this test still holds the turn.
            }
            #expect(!entered)
        }
        await KeyWindowGate.run { entered = true }
        #expect(entered)
    }
}
