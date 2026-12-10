import SwiftUI

/// The Changes page as the main window shows it: `ChangesView`, told whether a change to Scout's own code waits on
/// the Health page. It watches the run ledger and the engine check, which Health reads that from, so the status
/// line follows them; `ChangesView` itself stays free of both.
struct ChangesPage: View {
    @ObservedObject var ledger: RunLedgerService
    @ObservedObject var engineHealth: EngineHealthService
    var vaultDirectory: URL?
    var openHealth: () -> Void

    var body: some View {
        // `paused` only drops the usage-limit card, which is never about Scout's own code.
        let needs = TodayNeedsYou.healthNeeds(ledger: ledger.ledger, doctor: engineHealth.doctor, paused: false)
        ChangesView(vaultDirectory: vaultDirectory,
                    ownCodeWaiting: TodayNeedsYou.ownCodeWaiting(needs),
                    openHealth: openHealth)
    }
}
