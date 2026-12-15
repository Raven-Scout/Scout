import Foundation

/// Tests that make a window key and send it keys or copy from it take turns.
/// Suites run in parallel, so two such tests each made their own window key
/// and stole the other's key status mid-test: a Tab went to the wrong window
/// (`DisclosureRowFocusTests` failed beside `FocusContainerWindowTests`).
/// A `LiveAccessibilityTree` read takes a turn too, for the moment it
/// switches accessibility on app-wide: Tab in `FocusContainerWindowTests`
/// stopped reaching its list beside one. Only for the read: a turn held for a
/// whole live test kept that suite past its one-minute limit.
@MainActor
enum KeyWindowGate {
    private struct Holder {
        let caller: String
        let since = ContinuousClock.now
    }

    private struct Waiter {
        let id: UUID
        let caller: String
        let resume: (Result<Void, Error>) -> Void
    }

    struct WaitTimedOut: Error, CustomStringConvertible {
        let description: String
    }

    private static var holder: Holder?
    private static var waiting: [Waiter] = []

    static func run<T>(file: String = #fileID, line: UInt = #line, function: String = #function,
                       _ body: @MainActor () async throws -> T) async rethrows -> T {
        await acquire(file: file, line: line, function: function)
        defer { release() }
        return try await body()
    }

    /// Bounds the queue wait, not the body. Removing expired/cancelled waiters
    /// matters: abandoning a task-group child suspended on the old continuation
    /// would still wait for it, and leaving it queued would lose the next turn.
    static func run<T>(waitingAtMost timeout: Duration,
                       file: String = #fileID, line: UInt = #line, function: String = #function,
                       _ body: @MainActor () async throws -> T) async throws -> T {
        try Task.checkCancellation()
        let caller = "\(file):\(line) \(function)"
        if holder != nil {
            let id = UUID()
            let started = ContinuousClock.now
            let timer = Task { @MainActor in
                try await Task.sleep(until: started + timeout, clock: .continuous)
                let held = holder.map { "\($0.caller), held for \($0.since.duration(to: .now))" } ?? "none"
                remove(id, failingWith: WaitTimedOut(description:
                    "KeyWindowGate wait exceeded \(timeout) for \(caller); waited \(started.duration(to: .now)); "
                    + "holder: \(held); queued: \(waiting.map(\.caller).joined(separator: ", "))"))
            }
            defer { timer.cancel() }
            let result: Result<Void, Error> = await withTaskCancellationHandler {
                await withCheckedContinuation { continuation in
                    waiting.append(Waiter(id: id, caller: caller, resume: { continuation.resume(returning: $0) }))
                }
            } onCancel: {
                Task { @MainActor in remove(id, failingWith: CancellationError()) }
            }
            try result.get()
        } else {
            holder = Holder(caller: caller)
        }
        defer { release() }
        // A release can grant the turn just before cancellation is handled.
        // In that case this caller owns it and must release without running.
        try Task.checkCancellation()
        return try await body()
    }

    private static func remove(_ id: UUID, failingWith error: Error) {
        guard let index = waiting.firstIndex(where: { $0.id == id }) else { return }
        waiting.remove(at: index).resume(.failure(error))
    }

    /// Takes the turn for a holder whose span isn't one closure
    /// (a `LiveAccessibilityTree` read). Not reentrant:
    /// every `acquire()` is paired with exactly one `release()`.
    static func acquire(file: String = #fileID, line: UInt = #line, function: String = #function) async {
        let caller = "\(file):\(line) \(function)"
        if holder != nil {
            await withCheckedContinuation { continuation in
                waiting.append(Waiter(id: UUID(), caller: caller, resume: { _ in continuation.resume() }))
            }
        } else {
            holder = Holder(caller: caller)
        }
    }

    static func release() {
        if waiting.isEmpty {
            holder = nil
        } else {
            let next = waiting.removeFirst()
            holder = Holder(caller: next.caller)
            next.resume(.success(()))
        }
    }
}
