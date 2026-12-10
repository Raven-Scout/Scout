import SwiftUI

/// The form for one schedule: when it runs, on which days and on which
/// model, then a closed "More" group for what is rarely changed. Holds a
/// SlotDraft in @State, validates per-field live, and exposes Save, Revert
/// and Delete wired to caller-provided async callbacks. A new schedule also
/// asks for its name and its kind of work, first.
@MainActor
struct SlotEditForm: View {
    let liveSlot: Slot
    let isNewDraft: Bool

    /// The edited slot, and `liveSlot` it was typed against (so the save can
    /// rebase onto a slot a reload changed meanwhile).
    let onSave: (Slot, Slot) async -> Void
    let onDelete: () async -> Void
    let onRevertNewDraft: (() -> Void)?
    /// nil hides the model picker: the engine can't run per-slot models.
    let defaultModel: String?
    /// Told whether the draft differs from `liveSlot`, so the page can refuse
    /// to close the pane over unsaved edits (UI audit C6).
    let onDirtyChange: (Bool) -> Void
    /// Keys of the schedules already saved, so a new schedule can't take one
    /// of their names (UI audit #58). Ignored for an existing schedule.
    let existingKeys: Set<String>
    /// Where unsaved edits outlive this view: the page tears the form down on
    /// every slot switch (`.id(slot.key)`), so `@State` alone would drop them.
    private let drafts: SlotDraftStore

    @State private var draft: SlotDraft
    /// A new schedule's name as typed. The file's own name for it
    /// (`draft.key`) is worked out from this, never typed.
    @State private var name: String
    @State private var showsMore = false
    /// Fields changed both here and in schedule.yaml since the draft was
    /// typed; the form keeps the user's value and says so.
    @State private var conflictingFields: [String]
    @State private var isConfirmingTypeChange = false
    @State private var isConfirmingDelete = false
    @State private var isSaving = false
    /// A delete is in flight: the form is locked, so nothing typed now is
    /// lost to the delete or overwritten when a failed delete puts the
    /// set-aside draft back.
    @State private var isDeleting = false

    init(
        liveSlot: Slot,
        isNewDraft: Bool = false,
        onSave: @escaping (Slot, Slot) async -> Void,
        onDelete: @escaping () async -> Void,
        onRevertNewDraft: (() -> Void)? = nil,
        defaultModel: String? = nil,
        onDirtyChange: @escaping (Bool) -> Void = { _ in },
        existingKeys: Set<String> = [],
        drafts: SlotDraftStore? = nil
    ) {
        self.liveSlot = liveSlot
        self.isNewDraft = isNewDraft
        self.onSave = onSave
        self.onDelete = onDelete
        self.onRevertNewDraft = onRevertNewDraft
        self.defaultModel = defaultModel
        self.onDirtyChange = onDirtyChange
        self.existingKeys = existingKeys
        let drafts = drafts ?? .shared
        self.drafts = drafts
        let initial = Self.initialDraft(live: liveSlot, stashed: drafts.entry(for: liveSlot.key))
        let first = Self.openingDraft(initial.draft, live: liveSlot, isNewDraft: isNewDraft)
        _draft = State(initialValue: first)
        _name = State(initialValue: Self.openingName(first, isNewDraft: isNewDraft))
        _conflictingFields = State(initialValue: initial.conflicts)
    }

    // MARK: - Static helpers

    /// A saved schedule asks before its kind of work changes. A new one has
    /// no kind to change from: picking one is part of adding it.
    nonisolated static func requiresTypeChangeConfirmation(draft: SlotDraft, live: Slot, isNewDraft: Bool = false) -> Bool {
        !isNewDraft && draft.type != live.type
    }

    /// The draft a form opens with. A new schedule starts with no name: the
    /// stand-in it is kept under until its first save is never offered as one.
    nonisolated static func openingDraft(_ draft: SlotDraft, live: Slot, isNewDraft: Bool) -> SlotDraft {
        guard isNewDraft, draft.key == live.key else { return draft }
        var blank = draft
        blank.key = ""
        return blank
    }

    /// What the Name field opens with: nothing, or the name typed before the
    /// form was last closed, as the list will show it.
    nonisolated static func openingName(_ draft: SlotDraft, isNewDraft: Bool) -> String {
        isNewDraft && !draft.key.isEmpty ? DisplayName.humanize(draft.key) : ""
    }

    /// What to say under a new schedule's Name field: nothing wrong while it
    /// is empty (Save says "Enter a name"), else why the name can't be used.
    nonisolated static func nameError(name: String, key: String, takenKeys: Set<String>) -> String? {
        guard !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        guard !key.isEmpty else { return SlotValidationMessage.unusableName }
        return SlotDraft.validateSlotKey(key) ?? SlotDraft.validateNewSlotKey(key, existingKeys: takenKeys)
    }

    /// The line under a usable name: how the list will show it when that
    /// differs from what was typed, and that it can't be changed later.
    nonisolated static func nameHint(name: String, key: String) -> String {
        let fixed = "You can't rename a schedule after you save it."
        let listed = key.isEmpty ? "" : DisplayName.slotKey(key)
        guard !listed.isEmpty, listed != name.trimmingCharacters(in: .whitespacesAndNewlines) else { return fixed }
        return "It will be listed as \(listed). \(fixed)"
    }

    /// The names a schedule's name must not clash with: the saved ones for a
    /// new schedule, none for a saved one (its key is fixed).
    nonisolated static func takenKeys(isNewDraft: Bool, existingKeys: Set<String>, liveKey: String) -> Set<String> {
        isNewDraft ? existingKeys.subtracting([liveKey]) : []
    }

    /// Why Save is off, when a field can't be saved; nil when it can (or
    /// when there's simply nothing to save). Shown under the buttons, since
    /// some fields sit in the closed More group.
    nonisolated static func saveBlockedReason(draft: SlotDraft, live: Slot, isNewDraft: Bool, existingKeys: Set<String>) -> String? {
        draft.firstError(existingKeys: takenKeys(isNewDraft: isNewDraft, existingKeys: existingKeys, liveKey: live.key))
    }

    /// What the form opens with: the slot's unsaved draft if there is one,
    /// rebased onto the slot as it is now, else the slot itself. Pure, so
    /// tests can pin it.
    /// The note over the form when fields changed both here and elsewhere.
    static func conflictNoteText(_ fields: [String]) -> String {
        let named = fields.map { "“\($0)”" }.joined(separator: ", ")
        return "Changed outside the app since you edited this schedule: \(named). The form shows your values: Save keeps them, Revert takes the saved ones."
    }

    static func initialDraft(live: Slot, stashed: SlotFormDraft?) -> (draft: SlotDraft, conflicts: [String]) {
        guard let stashed, stashed.isDirty else { return (SlotDraft(from: live), []) }
        let rebased = stashed.draft.rebased(from: stashed.baseline, onto: live)
        let conflicts = SlotDraft.stickyConflicts(
            previous: stashed.conflicts, new: rebased.conflicts, draft: rebased.draft, live: live)
        return (rebased.draft, conflicts)
    }

    // MARK: - Body

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !conflictingFields.isEmpty {
                conflictNote
            }
            if isNewDraft {
                nameSection
                kindSection
            }
            timeSection
            daysSection
            if let defaultModel {
                modelSection(defaultModel: defaultModel)
            }
            DisclosureGroup("More", isExpanded: $showsMore) { moreSection }.padding(.top, 8)
            actionBar
        }
        .padding(20)
        // Locked while a save or delete runs, so nothing typed now is lost
        // to it (UI audit #58: the save shows its progress on the button).
        .disabled(isDeleting || isSaving)
        .onAppear { onDirtyChange(draft.isDirty(against: liveSlot)) }
        .onChange(of: draft) { _, newDraft in
            // Typing a field back to the file's value settles its conflict.
            conflictingFields = SlotDraft.stickyConflicts(
                previous: conflictingFields, new: [], draft: newDraft, live: liveSlot)
            drafts.update(newDraft, baseline: liveSlot, conflicts: conflictingFields, for: liveSlot.key)
            onDirtyChange(newDraft.isDirty(against: liveSlot))
        }
        .onChange(of: liveSlot) { oldLive, newLive in
            // The slot changed under the form (a save, undo, reload): keep
            // the user's edits, take the new values for everything else.
            let rebased = draft.rebased(from: oldLive, onto: newLive)
            conflictingFields = SlotDraft.stickyConflicts(
                previous: conflictingFields, new: rebased.conflicts, draft: rebased.draft, live: newLive)
            draft = rebased.draft
            drafts.update(rebased.draft, baseline: newLive, conflicts: conflictingFields, for: newLive.key)
            onDirtyChange(rebased.draft.isDirty(against: newLive))
        }
    }

    private var conflictNote: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(DS.Status.warn)
            Text(Self.conflictNoteText(conflictingFields))
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
    }

    // MARK: - Private helpers

    private var takenKeys: Set<String> {
        Self.takenKeys(isNewDraft: isNewDraft, existingKeys: existingKeys, liveKey: liveSlot.key)
    }

    private var saveBlockedReason: String? {
        // A typed name the file can't hold says so, not "Enter a name".
        if isNewDraft, draft.key.isEmpty, let error = Self.nameError(name: name, key: "", takenKeys: []) { return error }
        return Self.saveBlockedReason(draft: draft, live: liveSlot, isNewDraft: isNewDraft, existingKeys: existingKeys)
    }

    /// The time picker's view of `draft.firesAtLocal`. A value the file
    /// holds that isn't a time shows as midnight until the user picks one;
    /// the field's error says so meanwhile.
    private var timeBinding: Binding<Date> {
        Binding(
            get: {
                SlotDraft.date(fromFiresAt: draft.firesAtLocal)
                    ?? SlotDraft.date(fromFiresAt: "00:00") ?? .now
            },
            set: { draft.firesAtLocal = SlotDraft.firesAt(from: $0) }
        )
    }

    private func performSave() async {
        isSaving = true
        defer { isSaving = false }
        await onSave(draft.toSlot(), liveSlot)
    }

    // MARK: - Subviews

    /// A field's heading.
    private func heading(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption, weight: .medium))
            .tracking(1)
            .textCase(.uppercase)
            .foregroundStyle(DS.Ink.p3)
    }

    /// The line of help under a field.
    private func hint(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption2))
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func fieldError(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption2))
            .foregroundStyle(DS.Status.err)
            .fixedSize(horizontal: false, vertical: true)
    }

    /// A new schedule's name, typed as anyone would write it.
    private var nameSection: some View {
        VStack(alignment: .leading, spacing: 4) {
            heading(SlotFieldLabel.name)
            TextField("Evening research", text: Binding(
                get: { name },
                set: { name = $0; draft.key = SlotDraft.key(fromName: $0) }
            ))
            .textFieldStyle(.roundedBorder)
            .accessibilityLabel(SlotFieldLabel.name)
            // Not while saving: the save's own reload puts the new name in
            // `existingKeys` a moment before the form closes.
            if !isSaving, let error = Self.nameError(name: name, key: draft.key, takenKeys: takenKeys) {
                fieldError(error)
            } else {
                hint(Self.nameHint(name: name, key: draft.key))
            }
        }
    }

    /// The kind of work. The script follows it (`SlotDraft.setKind`).
    private var kindSection: some View {
        VStack(alignment: .leading, spacing: 4) {
            heading(SlotFieldLabel.kind)
            AdaptiveSegmentedControl(
                selection: Binding(get: { draft.type }, set: { draft.setKind($0) }),
                options: SlotType.allCases.map { ($0.displayName, $0) },
                accessibilityTitle: SlotFieldLabel.kind
            )
            let what = SchedulesAgenda.what(draft.type)
            if !what.isEmpty {
                hint("\(draft.type.displayName): \(what).")
            }
        }
    }

    private static let weekdayNames = ["Mon": "Monday", "Tue": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday",
                                       "Fri": "Friday", "Sat": "Saturday", "Sun": "Sunday"]

    private var timeSection: some View {
        VStack(alignment: .leading, spacing: 4) {
            heading(SlotFieldLabel.time)
            // A time picker, not "HH:MM" text: it shows the Mac's own clock
            // format and always writes zero-padded 24-hour.
            DatePicker(SlotFieldLabel.time, selection: timeBinding, displayedComponents: .hourAndMinute)
                .labelsHidden()
                .datePickerStyle(.stepperField)
                .accessibilityLabel(SlotFieldLabel.time)
                .fixedSize()
            if let err = SlotDraft.validateFiresAtLocal(draft.firesAtLocal) {
                fieldError(err)
            }
        }
    }

    private var daysSection: some View {
        VStack(alignment: .leading, spacing: 4) {
            heading(SlotFieldLabel.weekdays)
            HStack(spacing: 4) {
                ForEach(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], id: \.self) { day in
                    let isOn = draft.weekdays.contains(day)
                    Button {
                        if isOn { draft.weekdays.remove(day) } else { draft.weekdays.insert(day) }
                    } label: {
                        Text(day)
                            .font(DS.font(.body, weight: .medium))
                            .lineLimit(1)
                            .fixedSize(horizontal: true, vertical: false)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 5)
                            .frame(minWidth: 44)
                            .background(
                                RoundedRectangle(cornerRadius: 7)
                                    .fill(isOn ? DS.Ink.p1 : DS.Paper.raised)
                                    .overlay(RoundedRectangle(cornerRadius: 7).strokeBorder(DS.Rule.soft, lineWidth: 0.5))
                            )
                            .foregroundStyle(isOn ? DS.Paper.base : DS.Ink.p2)
                    }
                    .buttonStyle(.plainHit)
                    .accessibilityLabel(Self.weekdayNames[day] ?? day)
                    .accessibilityValue(isOn ? "On" : "Off")
                    .accessibilityAddTraits(.isToggle)
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel(SlotFieldLabel.weekdays)
            if let err = SlotDraft.validateWeekdays(Array(draft.weekdays)) {
                fieldError(err)
            }
        }
    }

    private func modelSection(defaultModel: String) -> some View {
        let current = ModelChoice(model: draft.model)
        return VStack(alignment: .leading, spacing: 4) {
            heading(SlotFieldLabel.model)
            AdaptiveSegmentedControl(
                selection: Binding(get: { current }, set: { draft.model = $0.model }),
                options: ModelChoice.slotOptions(defaultModel: defaultModel, current: current),
                minSegmentWidth: 64,
                accessibilityTitle: SlotFieldLabel.model
            )
            hint("Cheaper models use less of your plan but can miss things Opus catches. Try one on a light schedule first.")
        }
    }

    /// What is rarely changed, closed until asked for: what happens after
    /// the Mac slept through a run, how late and how soon it may run, the
    /// kind of work and its script, and deleting the schedule.
    @ViewBuilder
    private var moreSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                heading(SlotFieldLabel.ifAsleep)
                EditorialSegmentedControl(
                    selection: $draft.onMiss,
                    options: [
                        (OnMissPolicy.fire.displayName, OnMissPolicy.fire),
                        (OnMissPolicy.skip.displayName, OnMissPolicy.skip),
                        (OnMissPolicy.collapse.displayName, OnMissPolicy.collapse),
                    ],
                    minSegmentWidth: 70
                )
                hint(draft.onMiss.explanation)
            }
            VStack(alignment: .leading, spacing: 4) {
                heading("\(SlotFieldLabel.catchUpWindow) (hours)")
                Stepper(value: $draft.missedWindowHours, in: 1...12) {
                    Text("\(draft.missedWindowHours)")
                }
                .frame(width: 200)
                hint("How late a missed run may still start after the Mac wakes.")
            }
            VStack(alignment: .leading, spacing: 4) {
                heading("\(SlotFieldLabel.waitBetweenRuns) (minutes)")
                Stepper(value: $draft.cooldownMinutes, in: 0...720, step: 15) {
                    Text("\(draft.cooldownMinutes)")
                }
                .frame(width: 200)
                hint("After this schedule runs, it won't run again for at least this long.")
            }
            if !isNewDraft {
                kindSection
            }
            VStack(alignment: .leading, spacing: 4) {
                heading(SlotFieldLabel.script)
                TextField(SlotFieldLabel.script, text: $draft.runner)
                    .accessibilityLabel(SlotFieldLabel.script)
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 240)
                hint("What this schedule starts. It follows the kind of work: leave it as it is unless you know you need another.")
            }
            // No Runtime row: every schedule runs on this Mac, so there is
            // nothing to choose.
            if !isNewDraft {
                Button("Delete schedule") { isConfirmingDelete = true }
                    .buttonStyle(.dsDestructive)
                    .padding(.top, 4)
            }
        }
        .padding(.top, 8)
    }

    @ViewBuilder
    private var actionBar: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Spacer()
                Button("Revert") {
                    if isNewDraft {
                        onRevertNewDraft?()
                    } else {
                        draft = SlotDraft(from: liveSlot)
                        conflictingFields = []
                    }
                }
                .buttonStyle(.dsSecondary)
                .disabled(!isNewDraft && !draft.isDirty(against: liveSlot))
                Button {
                    if Self.requiresTypeChangeConfirmation(draft: draft, live: liveSlot, isNewDraft: isNewDraft) {
                        isConfirmingTypeChange = true
                    } else {
                        Task { await performSave() }
                    }
                } label: {
                    if isSaving {
                        HStack(spacing: 6) {
                            ProgressView().controlSize(.small)
                            Text("Saving…")
                        }
                    } else {
                        Text("Save")
                    }
                }
                .buttonStyle(.dsPrimary)
                .keyboardShortcut(AppShortcut.commit)
                .disabled(isSaving || saveBlockedReason != nil || (!isNewDraft && !draft.isDirty(against: liveSlot)))
                .accessibilityLabel(isSaving ? "Saving" : "Save")
            }
            if !isSaving, let reason = saveBlockedReason {
                // Some fields sit in the closed More group, so say why Save
                // is off rather than leave a dead button.
                Label(reason, systemImage: "exclamationmark.circle")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityLabel("Can't save yet: \(reason)")
            }
        }
        .padding(.top, 8)
        .alert(
            "Change the kind of work?",
            isPresented: $isConfirmingTypeChange,
            actions: {
                Button("Cancel", role: .cancel) { }
                Button("Change") {
                    Task { await performSave() }
                }
            },
            message: {
                Text("This changes which connected tools the run needs, and which schedule goes first when two are due at the same time.")
            }
        )
        .confirmationDialog(
            "Delete \(DisplayName.slotKey(draft.key))?",
            isPresented: $isConfirmingDelete,
            titleVisibility: .visible,
            actions: {
                Button("Delete", role: .destructive) {
                    Task {
                        isDeleting = true
                        defer { isDeleting = false }
                        await onDelete()
                    }
                }
                Button("Cancel", role: .cancel) { }
            },
            message: {
                Text("Scout stops running it. Past runs stay in the run history.")
            }
        )
    }
}
