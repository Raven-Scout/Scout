import SwiftUI
import Testing
@testable import Scout

/// What VoiceOver reads for an install step. A step's row combines its status
/// icon, its name and its log, and the log is selectable text: on macOS 27
/// selectable text adds nothing to a combined label (#1024), so the label is
/// spelled out.
@MainActor
@Suite("Onboarding install steps: what VoiceOver reads", .serialized)
struct OnboardingAccessibilityTests {

    @Test("a step reads its status, its name, then its log")
    func labelOrder() {
        let title = "Set up your Scout folder"
        #expect(InstallStepRow.accessibilityLabel(title: title, status: .done, log: nil) == "Done, \(title)")
        #expect(InstallStepRow.accessibilityLabel(title: title, status: nil, log: "") == "Not started, \(title)")
        #expect(InstallStepRow.accessibilityLabel(title: title, status: .failed("refused"), log: "install needs --user-name")
                == "Failed, \(title), install needs --user-name")
    }

    @Test("a failed step's row reads its log, not only its status and name")
    func failedStepReadsItsLog() async {
        let title = InstallStep.bootstrapVault.title
        let row = InstallStepRow(title: title, progress: InstallProgress(
            step: .bootstrapVault, status: .failed("refused"), log: "install needs --user-name"))
        let nodes = await AccessibilityTree.nodes(of: row.frame(width: 500), size: CGSize(width: 500, height: 200))
        let element = nodes.first { $0.label.hasPrefix("Failed, \(title)") }
        #expect(element?.label == "Failed, \(title), install needs --user-name", "\(nodes)")
        #expect(element?.value.contains("install needs --user-name") != true, "the log is read twice: \(nodes)")
    }
}
