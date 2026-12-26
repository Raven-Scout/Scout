import SwiftUI

/// Settings ▸ Research from agents: the research notes an agent in Agnes saved into the vault, which no scheduled
/// run can read until the owner accepts them. One row with how many wait, and a Review button that opens
/// `ResearchReviewSheet`.
///
/// It needs no agent copy, so it isn't part of that card. It shows while a note waits, and asks for nothing: no
/// badge and no Today row, because leaving a note alone is fine. The list is read when Settings shows this section
/// and when the sheet opens, closes or is refreshed, never on its own.
struct ResearchReviewSection: View {
    @ObservedObject var service: InboxReviewService
    let vault: URL

    @State private var reviewing = false

    static let intro = "An agent in Agnes wrote these notes and nobody has checked them. Scout's scheduled runs "
        + "can't read one until you accept it."

    var body: some View {
        // A VStack, not a Group: a Group with nothing in it hands `.task` to no view, so the first read never ran.
        VStack(alignment: .leading, spacing: 0) {
            if Self.isShown(waiting: service.research.count, readError: service.researchReadError,
                            hasFolder: Self.hasFolder(vault), reviewing: reviewing) {
                card
            }
        }
        .task { await service.loadResearch() }
        .sheet(isPresented: $reviewing, onDismiss: { Task { await service.loadResearch() } }) {
            ResearchReviewSheet(service: service, onClose: { reviewing = false })
        }
    }

    /// A list that can't be read shows only in a vault research has come home to: most vaults never have any.
    /// The card stays while its sheet is open, even after the last note is decided.
    static func isShown(waiting: Int, readError: String?, hasFolder: @autoclosure () -> Bool, reviewing: Bool) -> Bool {
        reviewing || (readError == nil ? waiting > 0 : hasFolder())
    }

    /// Whether `vault` has the folder research comes home to (`FOLDER` in the engine's `repo_research.py`).
    static func hasFolder(_ vault: URL) -> Bool {
        var isDirectory: ObjCBool = false
        let folder = vault.appendingPathComponent("knowledge-base/from-agents/agnes", isDirectory: true)
        return FileManager.default.fileExists(atPath: folder.path, isDirectory: &isDirectory) && isDirectory.boolValue
    }

    private var card: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("RESEARCH FROM AGENTS")
                .font(DS.font(.caption2, weight: .medium))
                .tracking(0.08 * 10)
                .foregroundStyle(DS.Ink.p4)
                .padding(.horizontal, 4)
            SettingsCard {
                SettingsRow(title: "Research from agents", help: service.researchReadError ?? Self.intro) {
                    HStack(spacing: 10) {
                        if !service.research.isEmpty {
                            Text("\(service.research.count) waiting")
                                .font(DS.font(.label, weight: .medium))
                                .foregroundStyle(DS.Ink.p2)
                        }
                        Button("Review") { reviewing = true }
                            .buttonStyle(.ds(.secondary, size: .small))
                            .accessibilityHint("Shows the notes that wait. Nothing changes until you accept or reject one.")
                    }
                }
            }
        }
        .padding(.bottom, 22)
    }
}
