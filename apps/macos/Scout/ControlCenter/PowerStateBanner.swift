import SwiftUI

/// On-battery warning banner (a `DSBanner`). Hidden when on AC or unknown — only the
/// `.onBattery` case warrants screen real estate.
///
/// The Control Center no longer draws it: being on battery is said in the
/// status line, and only once a run was missed (`ControlCenterStatus`).
struct PowerStateBanner: View {
    @ObservedObject var service: PowerStateService

    var body: some View {
        if case .onBattery = service.state {
            DSBanner(tone: .warning, title: "On battery",
                     message: "Runs may be missed if the lid closes. Plug in for guaranteed firing.",
                     symbol: "bolt.slash.fill")
                .padding(.bottom, 16)
        }
    }
}
