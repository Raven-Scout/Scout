import Combine
import SwiftUI

/// The Changes page as the main window shows it: `ChangesView`, told whether a change to Scout's own code waits on
/// the Health page. Only that one answer follows the run ledger and the engine check (`OwnCodeWaitingWatch`), so a
/// ledger poll or a fresh check redraws the page only when the answer changes, not on every read.
struct ChangesPage: View {
    @StateObject private var watch: OwnCodeWaitingWatch
    var vaultDirectory: URL?
    var openHealth: () -> Void

    init(ledger: RunLedgerService, engineHealth: EngineHealthService, vaultDirectory: URL?,
         openHealth: @escaping () -> Void) {
        _watch = StateObject(wrappedValue: OwnCodeWaitingWatch(ledger: ledger, engineHealth: engineHealth))
        self.vaultDirectory = vaultDirectory
        self.openHealth = openHealth
    }

    var body: some View {
        ChangesView(vaultDirectory: vaultDirectory, ownCodeWaiting: watch.waiting, openHealth: openHealth)
    }
}

/// Whether a change to Scout's own code waits on the Health page, published only when that changes.
@MainActor
final class OwnCodeWaitingWatch: ObservableObject {
    @Published private(set) var waiting = false
    private var subscription: AnyCancellable?

    init(ledger: RunLedgerService, engineHealth: EngineHealthService) {
        waiting = Self.isWaiting(ledger: ledger, engineHealth: engineHealth)
        // A `@Published` publisher fires before the property is set: read both on the next turn of the main queue.
        subscription = ledger.$state.map { _ in () }
            .merge(with: engineHealth.$doctor.map { _ in () })
            .receive(on: DispatchQueue.main)
            .sink { [weak self, weak ledger, weak engineHealth] _ in
                MainActor.assumeIsolated {
                    guard let self, let ledger, let engineHealth else { return }
                    let value = Self.isWaiting(ledger: ledger, engineHealth: engineHealth)
                    if self.waiting != value { self.waiting = value }
                }
            }
    }

    /// `paused` only drops the usage-limit card, which is never about Scout's own code.
    static func isWaiting(ledger: RunLedgerService, engineHealth: EngineHealthService) -> Bool {
        let needs = TodayNeedsYou.healthNeeds(ledger: ledger.ledger, doctor: engineHealth.doctor, paused: false)
        return TodayNeedsYou.ownCodeWaiting(needs)
    }
}
