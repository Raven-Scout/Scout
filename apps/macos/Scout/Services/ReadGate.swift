import Foundation

/// The engine reads a poller has running, so its timer tick can skip while one runs (#938): a slow `scoutctl` read
/// never has a second one stacked behind it. A read that has run for `staleAfter` counts as dead (the process runner
/// has no timeout, so a hung engine would otherwise stop the poller for good), and the next tick reads again.
@MainActor
struct ReadGate {
    /// How long a read may run before a tick stops waiting for it: a few of the poller's intervals.
    var staleAfter: TimeInterval
    var now: @MainActor () -> Date = { Date() }
    private var started: [Int: Date] = [:]
    private var nextToken = 0

    init(staleAfter: TimeInterval) {
        self.staleAfter = staleAfter
    }

    /// Three of `interval`: a read slower than that is hung, not slow.
    static func forInterval(_ interval: TimeInterval) -> ReadGate {
        ReadGate(staleAfter: 3 * interval)
    }

    var isReading: Bool { !started.isEmpty }

    /// A read starts; pass the token to `end` when it finishes, however it finishes.
    mutating func begin() -> Int {
        nextToken += 1
        started[nextToken] = now()
        return nextToken
    }

    mutating func end(_ token: Int) {
        started[token] = nil
    }

    /// Whether a timer tick should read: no read is running, or the newest one has run past `staleAfter`.
    func tickMayRead() -> Bool {
        guard let newest = started.values.max() else { return true }
        return now().timeIntervalSince(newest) >= staleAfter
    }
}
