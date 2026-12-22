import SwiftUI

/// The pane beside the Schedules list: one schedule's name over its
/// `SlotEditForm`. Shown only while a row is open; the page (`SchedulesView`)
/// decides which schedule, a new unsaved one included.
struct SchedulesDetailPane: View {
    let slot: Slot
    let isNewDraft: Bool
    /// The edited slot, and the slot the edit was typed against.
    let onSave: (Slot, Slot) async -> Void
    let onDelete: () async -> Void
    let onRevertNewDraft: (() -> Void)?
    /// The model slots without their own run on; nil hides the model picker
    /// (an engine before per-slot models).
    var defaultModel: String? = nil
    /// Whether the open form has unsaved edits (see `SlotEditForm`).
    var onDirtyChange: (Bool) -> Void = { _ in }
    /// Keys already in the schedule, so a new one can't reuse a name.
    var existingKeys: Set<String> = []

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(isNewDraft ? SchedulesListRow.newScheduleName : slot.displayName)
                .font(DS.font(.headline, weight: .semibold))
                .foregroundStyle(DS.Ink.p1)
                .lineLimit(2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.leading, 20)
                // Room for the pane's close button.
                .padding(.trailing, 44)
                .padding(.vertical, 14)
                .accessibilityAddTraits(.isHeader)
            Divider().background(DS.Rule.soft)
            ScrollView {
                SlotEditForm(
                    liveSlot: slot,
                    isNewDraft: isNewDraft,
                    onSave: onSave,
                    onDelete: onDelete,
                    onRevertNewDraft: onRevertNewDraft,
                    defaultModel: defaultModel,
                    onDirtyChange: onDirtyChange,
                    existingKeys: existingKeys
                )
                // A form per schedule: its draft is kept in `SlotDraftStore`
                // across the switch.
                .id(slot.key)
            }
        }
    }
}
