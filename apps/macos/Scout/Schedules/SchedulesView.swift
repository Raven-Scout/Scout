import SwiftUI

/// The Schedules page: what Scout is going to run and when, as one list of
/// what is still to come, each schedule one row that opens its editor beside
/// the list. How earlier runs went is the Health page's.
struct SchedulesView: View {
    @EnvironmentObject var service: ScheduleEditService
    @EnvironmentObject var appState: AppState
    @EnvironmentObject var modelSettings: ModelSettingsService
    @EnvironmentObject var vaultUndo: VaultUndoController
    @Environment(\.undoManager) private var undoManager

    @State private var selectedSlotKey: String?
    @State private var newDraftSlot: Slot?

    @State private var staleBannerVisible = false
    @State private var stalenessDetail: String?
    @State private var errorProblem: Problem?
    /// Where a click on a one-off run button has got to (`OneOffRuns`).
    @State private var oneOff: OneOffRuns.Phase = .idle
    /// A load this page asked for is in flight: on opening, Retry, or Reload
    /// now. A schedule the service already holds stays on screen meanwhile;
    /// this only turns a failed load's error into the spinner while the page
    /// tries again. It starts true so a page opened onto a failed load never
    /// draws the old error first.
    @State private var isRefreshing = true
    /// The page's width, for `DetailPaneLayout` (UI audit C6).
    @State private var pageWidth: CGFloat?
    /// The open slot form has unsaved edits: the pane must not close over it.
    @State private var detailIsDirty = false
    /// Unsaved slot-form drafts outlive the form (see `SlotDraftStore`), so
    /// switching slots or leaving the page keeps them. Observed for the
    /// notice when a reload drops edits to a slot that left the schedule.
    @ObservedObject private var drafts = SlotDraftStore.shared

    /// Run health's `slot.*` findings ("hasn't run for 3 days"), by slot
    /// key. Read inside `Observing(appState.runLedgerService)`: `AppState`
    /// re-publishes none of the ledger's changes.
    private var slotWarnings: [String: [RunOutcomeDisplay.SlotWarning]] {
        RunOutcomeDisplay.slotWarnings(appState.runLedgerService.health)
    }

    /// Whether the close button or Esc may hide the detail pane: never over
    /// a new schedule or unsaved edits, which Save or Revert settle first.
    nonisolated static func canCloseDetail(pane: DetailPaneLayout, isNewDraft: Bool, isDirty: Bool) -> Bool {
        guard case .shown(_, closable: true) = pane else { return false }
        return !isNewDraft && !isDirty
    }

    var body: some View {
        // The editor takes room only while a row is open.
        let pane = DetailPaneLayout.layout(pageWidth: pageWidth, hasSelection: detailSlot != nil, hidesWhenEmpty: true)
        HStack(spacing: 0) {
            masterPane
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            if case .shown(let width, _) = pane, let slot = detailSlot {
                Divider()
                SchedulesDetailPane(
                    slot: slot,
                    isNewDraft: detailIsNewDraft,
                    onSave: handleSave,
                    onDelete: handleDelete,
                    onRevertNewDraft: detailIsNewDraft ? { finishNewDraft(key: newDraftSlot?.key); selectedSlotKey = nil } : nil,
                    defaultModel: modelSettings.settings?.default.model,
                    onDirtyChange: { detailIsDirty = $0 },
                    existingKeys: Set(service.slots.map(\.key))
                )
                .frame(width: width)
                .overlay(alignment: .topTrailing) {
                    if Self.canCloseDetail(pane: pane, isNewDraft: detailIsNewDraft, isDirty: detailIsDirty) {
                        DetailPaneCloseButton(help: "Close schedule settings") { selectedSlotKey = nil }
                    }
                }
            }
        }
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { pageWidth = $0 }
        // The next form reports its own state on appear; until then, go by
        // whether that slot has a stored draft.
        .onChange(of: selectedSlotKey) { _, key in
            detailIsDirty = key.map { drafts.hasDraft(for: $0) } ?? false
        }
        .onExitCommand {
            if Self.canCloseDetail(pane: pane, isNewDraft: detailIsNewDraft, isDirty: detailIsDirty) {
                selectedSlotKey = nil
            }
        }
        .background(DS.Paper.base)
        // A Health card's "Edit schedule" opens its schedule (`AppState.openSchedule(slot:)`).
        .onChange(of: appState.pendingScheduleSlot, initial: true) { _, slot in
            guard let slot else { return }
            selectedSlotKey = slot
            appState.pendingScheduleSlot = nil
        }
        .task {
            // A new slot added before leaving the page comes back with it.
            // (ScheduleEditService reconciles stored drafts on every load.)
            if newDraftSlot == nil { newDraftSlot = drafts.pendingNewSlot }
            // The model settings feed only the editor's Model field: fetched
            // beside the schedule, so the list never waits on them.
            async let models: Void = loadModelSettings()
            await refresh()
            await models
        }
    }

    /// The page's load-failed state: plain words, the engine's output under
    /// Details.
    static func loadFailedProblem(_ message: String) -> Problem {
        Problem(severity: .error, title: "Couldn't load the schedule",
                impact: "Scout won't change the schedule until it can read it.",
                fix: "Try again. If it keeps failing, open Settings ▸ Engine and choose Check now.",
                details: message)
    }

    /// The notice for edits a reload dropped because their slot left the
    /// schedule (deleted elsewhere, or an undone add).
    static func droppedEditsText(_ names: [String]) -> String {
        let list = names.joined(separator: ", ")
        return names.count == 1
            ? "Unsaved edits to \(list) were dropped: that schedule no longer exists."
            : "Unsaved edits to \(list) were dropped: those schedules no longer exist."
    }

    // MARK: - Master pane

    /// What the header and the list both go by, read once per draw.
    private struct Moment {
        let now: Date
        let hold: SchedulesAgenda.Hold
        let agenda: SchedulesAgenda
    }

    /// Whether a usage limit is holding the runs. Unknown until the run
    /// history has been read: the page promises no start before then.
    private func hold(now: Date) -> SchedulesAgenda.Hold {
        guard appState.runLedgerService.state != .loading else { return .unknown }
        guard let pause = TodayRunsSection.pause(appState, now: now) else { return .none }
        return .held(until: pause.until)
    }

    private var masterPane: some View {
        // Redrawn when the run history changes (a usage limit, a schedule's
        // warning, a run starting) and each minute (the countdown): `AppState`
        // re-publishes none of those.
        Observing(appState.runLedgerService, appState.sessionLogService, MinuteTick.shared) {
            let now = Date()
            let held = hold(now: now)
            masterPane(Moment(now: now, hold: held,
                              agenda: SchedulesAgenda.compose(slots: service.slots, now: now, hold: held)))
        }
    }

    @ViewBuilder
    private func masterPane(_ moment: Moment) -> some View {
        let isLoaded = service.loadState == .loaded
        VStack(alignment: .leading, spacing: 0) {
            SchedulesHeader(
                subtitle: SchedulesHeader.subtitle(
                    isLoaded: isLoaded,
                    slotCount: service.slots.count,
                    historyLoaded: moment.hold != .unknown,
                    held: SchedulesAgenda.heldSentence(moment.hold, now: moment.now),
                    next: SchedulesAgenda.nextSentence(moment.agenda.next, now: moment.now)),
                onAddSlot: addDraftSlot,
                canAddSlot: isLoaded
            )
            Divider().background(DS.Rule.hard)

            if Self.showsOneOffRuns(loadState: service.loadState) {
                oneOffRuns(moment)
                Divider().background(DS.Rule.soft)
            }
            if staleBannerVisible {
                staleBanner
            }
            if let problem = errorProblem {
                errorBanner(problem)
            }
            if !drafts.droppedSlotNames.isEmpty {
                droppedEditsBanner
            }

            content(moment)
        }
    }

    // MARK: - One-off runs

    /// The one-off run buttons show once the engine can start such a run
    /// (`OneOffRuns.engineCanStartThem`), on a schedule that has loaded.
    static func showsOneOffRuns(loadState: ScheduleLoadState, engineCanStartThem: Bool = OneOffRuns.engineCanStartThem) -> Bool {
        engineCanStartThem && loadState == .loaded
    }

    @ViewBuilder
    private func oneOffRuns(_ moment: Moment) -> some View {
        let running = appState.sessionLogService.runs.first { $0.status == .running }?.displayName
        VStack(alignment: .leading, spacing: 8) {
            OneOffRunBar(
                phase: oneOff,
                blockedReason: OneOffRuns.blockedReason(
                    held: SchedulesAgenda.heldSentence(moment.hold, now: moment.now), runningName: running),
                onStart: startOneOff)
            if let problem = OneOffRuns.failedProblem(oneOff) {
                ProblemView(problem: problem, onDismiss: { oneOff = .idle })
            }
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 10)
    }

    private func startOneOff(_ kind: OneOffRunKind) {
        guard OneOffRuns.engineCanStartThem, !oneOff.holdsTheButtons else { return }
        oneOff = .starting(kind)
        Task {
            let failure = await OneOffRuns.start(
                kind, runner: appState.runner, scoutctl: appState.scoutctlExecutable,
                argumentsPrefix: appState.scoutctlArgumentsPrefix, workingDirectory: appState.scoutDirectory)
            oneOff = failure.map { .failed(kind, details: $0.details, reason: $0.reason) } ?? .started(kind)
            // "Started" is news for a minute, not a standing fact.
            try? await Task.sleep(for: .seconds(60))
            if oneOff == .started(kind) { oneOff = .idle }
        }
    }

    // MARK: - Content

    /// What the master pane shows. A failed load is its own state: showing the
    /// empty state there would offer "Add schedule" on a page that doesn't
    /// know what the schedule holds.
    enum ContentState: Equatable {
        case loading
        case loadFailed(String)
        case empty
        case slots
    }

    /// The spinner is for a schedule that has never loaded. Once one has, the
    /// page shows what the service holds at once, on every visit, while any
    /// refresh runs behind it (`isRefreshing` is ignored then). After a
    /// failed load the page shows the error, or the spinner while it is
    /// trying again.
    static func contentState(
        loadState: ScheduleLoadState,
        isRefreshing: Bool,
        hasVisibleSlots: Bool,
        hasNewDraft: Bool
    ) -> ContentState {
        switch loadState {
        case .notLoaded:
            return .loading
        case .failed(let message):
            return isRefreshing ? .loading : .loadFailed(message)
        case .loaded:
            return !hasVisibleSlots && !hasNewDraft ? .empty : .slots
        }
    }

    @ViewBuilder
    private func content(_ moment: Moment) -> some View {
        switch Self.contentState(
            loadState: service.loadState,
            isRefreshing: isRefreshing,
            hasVisibleSlots: !service.slots.isEmpty,
            hasNewDraft: newDraftSlot != nil
        ) {
        case .loading:
            VStack {
                Spacer()
                ProgressView()
                Spacer()
            }
            .frame(maxWidth: .infinity)
        case .loadFailed(let message):
            loadFailedState(message)
        case .empty:
            emptyState
        case .slots:
            SchedulesList(
                agenda: moment.agenda,
                newDraftSlot: newDraftSlot,
                selectedSlotKey: $selectedSlotKey,
                warnings: slotWarnings,
                unsavedKeys: Self.unsavedKeys(service.slots, drafts: drafts),
                now: moment.now,
                hold: moment.hold,
                onOpenHealth: { appState.requestedSidebar = .health }
            )
        }
    }

    /// The saved schedules holding edits that aren't saved yet, which the
    /// list marks so a closed editor doesn't hide them.
    static func unsavedKeys(_ slots: [Slot], drafts: SlotDraftStore) -> Set<String> {
        Set(slots.map(\.key).filter { drafts.hasDraft(for: $0) })
    }

    @ViewBuilder
    private func loadFailedState(_ message: String) -> some View {
        VStack(spacing: 16) {
            Spacer()
            Image(systemName: "exclamationmark.triangle")
                .font(DS.symbol(36))
                .foregroundStyle(DS.Status.err)
            // scoutctl's own output goes behind Details (UI audit #56).
            ProblemView(problem: Self.loadFailedProblem(message),
                        actions: [.retry { Task { await reloadNow() } }],
                        style: .inline)
                .frame(maxWidth: 460)
            Spacer()
        }
        .frame(maxWidth: .infinity)
    }

    @ViewBuilder
    private var emptyState: some View {
        VStack(spacing: 16) {
            Spacer()
            Image(systemName: "calendar.badge.plus")
                .font(DS.symbol(36))
                .foregroundStyle(DS.Ink.p4)
            Text("No schedules yet")
                .dsFont(.title, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p2)
            Text("A schedule tells Scout when to run by itself, such as a briefing every weekday morning. Add one to get started.")
                .font(DS.font(.body))
                .foregroundStyle(DS.Ink.p3)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 420)
            Button("Add schedule") { addDraftSlot() }
                .buttonStyle(.dsPrimary)
            Spacer()
        }
        .frame(maxWidth: .infinity)
    }

    // MARK: - Banners

    private var staleBanner: some View {
        DSBanner(tone: .warning, title: "The schedule changed outside the app",
                 message: stalenessDetail,
                 actions: [ProblemAction("Reload now") { Task { await reloadNow(); staleBannerVisible = false } }],
                 onDismiss: { staleBannerVisible = false })
            .padding(.horizontal, 24)
            .padding(.vertical, 8)
    }

    private var droppedEditsBanner: some View {
        DSBanner(tone: .warning, title: Self.droppedEditsText(drafts.droppedSlotNames),
                 onDismiss: { drafts.clearDropped() })
            .padding(.horizontal, 24)
            .padding(.vertical, 8)
    }

    /// A failed write: the plain title and what to do, with the engine's own
    /// output (validator stderr, a system error) behind Details (R2).
    private func errorBanner(_ problem: Problem) -> some View {
        ProblemView(problem: problem, onDismiss: { errorProblem = nil })
            .padding(.horizontal, 24)
            .padding(.vertical, 8)
    }

    // MARK: - Derived values

    private var detailSlot: Slot? {
        if let key = selectedSlotKey {
            if let draft = newDraftSlot, draft.key == key { return draft }
            return service.slots.first { $0.key == key }
        }
        return nil
    }

    private var detailIsNewDraft: Bool {
        if let key = selectedSlotKey, let draft = newDraftSlot, draft.key == key {
            return true
        }
        return false
    }

    // MARK: - Static helpers (preserved from Plan 6 — tested in SchedulesViewTests)

    static func nextNewSlotKey(existing: [String]) -> String {
        var n = 1
        while existing.contains("new-slot-\(n)") { n += 1 }
        return "new-slot-\(n)"
    }

    static func makeNewDraftSlot(key: String) -> Slot {
        Slot(
            key: key,
            type: .briefing,
            runner: "run-scout.sh",
            firesAtLocal: "09:00",
            weekdays: ["Mon", "Tue", "Wed", "Thu", "Fri"],
            missedWindowHours: 4,
            onMiss: .fire,
            cooldownMinutes: 60,
            budgetUsd: nil,
            tz: nil,
            runtime: .local
        )
    }

    // MARK: - Actions

    private func addDraftSlot() {
        guard service.loadState == .loaded else { return }
        guard newDraftSlot == nil else {
            selectedSlotKey = newDraftSlot?.key
            return
        }
        let existing = service.slots.map(\.key)
        let key = Self.nextNewSlotKey(existing: existing)
        let draft = Self.makeNewDraftSlot(key: key)
        newDraftSlot = draft
        drafts.pendingNewSlot = draft
        selectedSlotKey = key
    }

    /// Bring the schedule up to date behind whatever the page is showing.
    /// The service loads it at launch and reloads it whenever the file
    /// changes, so on opening this is a check of the file against what was
    /// last loaded: nothing runs when they match, and a schedule that never
    /// loaded or failed to load is loaded now. `force` reloads regardless
    /// (Retry, Reload now), which also takes the file's new date as the
    /// baseline a save is checked against.
    ///
    /// A failure lands in `service.loadState`, which the master pane shows
    /// as the load-failed state (with Retry) instead of a banner.
    private func refresh(force: Bool = false) async {
        isRefreshing = true
        if force {
            try? await service.loadAll()
        } else {
            await service.reloadIfChangedOnDisk()
        }
        isRefreshing = false
    }

    /// Retry and Reload now: read the schedule again whatever the file says,
    /// then the model settings, which a failed first try may have missed.
    private func reloadNow() async {
        await refresh(force: true)
        await loadModelSettings()
    }

    /// Best effort: an engine without `scoutctl model` leaves the settings
    /// nil and the model picker hidden.
    private func loadModelSettings() async {
        try? await modelSettings.load()
    }

    /// `baseline` is the slot as the form last saw it, which the edit was
    /// typed against (not `service.slots` now: a reload may have landed).
    private func handleSave(_ saved: Slot, baseline: Slot) async {
        if detailIsNewDraft {
            await saveNewDraft(saved)
        } else {
            await saveExistingSlot(saved, baseline: baseline)
        }
    }

    /// The new slot is done with (saved or reverted). Cleared in the store
    /// directly, by the key it had when the save started: a save that ends
    /// after the page closed must not leave it behind as an unsaved new slot
    /// that would then fail to save as a duplicate.
    private func finishNewDraft(key: String?) {
        if let key { drafts.finishNewSlot(key: key) }
        newDraftSlot = nil
    }

    private func saveNewDraft(_ slot: Slot) async {
        let draftKey = newDraftSlot?.key
        do {
            let change = try await service.update(actionName: "Add Schedule") { $0 + [slot] }
            clearStaleNotice()
            finishNewDraft(key: draftKey)
            selectedSlotKey = slot.key
            registerUndo(change)
        } catch let written as ScheduleReloadAfterWriteError {
            // The slot is in the file; only the reload failed.
            finishNewDraft(key: draftKey)
            selectedSlotKey = nil
            registerUndo(written.change)
            errorProblem = Self.problem(written, action: "add the schedule")
        } catch let stale as StaleScheduleError {
            staleBannerVisible = true
            stalenessDetail = stale.errorDescription
        } catch {
            errorProblem = Self.problem(error, action: "add the schedule")
        }
    }

    private func clearStaleNotice() {
        staleBannerVisible = false
        stalenessDetail = nil
    }

    /// A save to a schedule that was removed outside the app.
    static func removedSlotProblem(_ key: String) -> Problem {
        Problem(severity: .warning,
                title: "\(DisplayName.slotKey(key)) was removed outside the app",
                impact: "Your edits to it weren't saved: that schedule no longer exists.")
    }

    /// Shared write-problem wording (C10) for the error banner. The details
    /// stay in `Problem.details`, which `ProblemView` shows only behind
    /// "Details", never on a visible line under the title.
    static func problem(_ error: Error, action: String) -> Problem {
        let write = WriteProblem.from(error, action: action)
        return Problem(severity: write.kind == .committedOnDiskOnly ? .warning : .error,
                       title: write.title, impact: write.message, details: write.details)
    }

    private func saveExistingSlot(_ saved: Slot, baseline: Slot) async {
        do {
            registerUndo(try await service.saveSlot(saved, baseline: baseline))
            // The save went through, so a "not saved" notice is settled.
            clearStaleNotice()
        } catch let written as ScheduleReloadAfterWriteError {
            // Saved; the next successful load settles the form's draft.
            registerUndo(written.change)
            errorProblem = Self.problem(written, action: "save the schedule")
        } catch let stale as StaleScheduleError {
            if let key = stale.removedSlot {
                // Nothing to reload into: say so, without "Reload now".
                errorProblem = Self.removedSlotProblem(key)
            } else {
                staleBannerVisible = true
                stalenessDetail = stale.errorDescription
            }
        } catch {
            errorProblem = Self.problem(error, action: "save the schedule")
        }
    }

    private func handleDelete() async {
        guard let key = selectedSlotKey,
              let slot = service.slots.first(where: { $0.key == key }) else { return }
        // The user chose to delete the slot, edits and all: set its draft
        // aside so the reload doesn't report it as dropped, and put it back
        // if the delete fails.
        let setAside = drafts.entry(for: slot.key)
        drafts.discard(for: slot.key)
        do {
            let change = try await service.delete(slotKey: slot.key)
            if selectedSlotKey == slot.key { selectedSlotKey = nil }
            registerUndo(change)
        } catch let written as ScheduleReloadAfterWriteError {
            // The slot is gone from the file; only the reload failed. Its
            // draft stays discarded: putting it back would have the next
            // load report it as dropped.
            if selectedSlotKey == slot.key { selectedSlotKey = nil }
            registerUndo(written.change)
            errorProblem = Self.problem(written, action: "delete the schedule")
        } catch let stale as StaleScheduleError {
            restoreIfStillThere(setAside, key: slot.key)
            staleBannerVisible = true
            stalenessDetail = stale.errorDescription
        } catch {
            restoreIfStillThere(setAside, key: slot.key)
            errorProblem = Self.problem(error, action: "delete the schedule")
        }
    }

    /// Put a set-aside draft back after a delete that wrote nothing. (A
    /// delete that wrote but couldn't reload throws
    /// `ScheduleReloadAfterWriteError` and never gets here; the check is a
    /// backstop in case the slot is gone anyway.)
    private func restoreIfStillThere(_ entry: SlotFormDraft?, key: String) {
        guard service.slots.contains(where: { $0.key == key }) else { return }
        drafts.restore(entry, for: key)
    }

    /// Edit ▸ Undo for a schedule save: restores the schedule file's bytes,
    /// refused if it changed since (C10). The service reloads either way.
    private func registerUndo(_ change: VaultChange?) {
        guard let change else { return }
        let service = service
        vaultUndo.register(
            .restoring(change) { change, direction in try await service.restore(change, direction) },
            with: undoManager
        ) {}
    }
}
