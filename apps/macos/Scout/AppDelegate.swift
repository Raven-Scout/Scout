import AppKit
import UserNotifications

final class AppDelegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    /// Opens a run by id; `ScoutApp` points it at `AppState.openRun(id:)`.
    /// Static because the delegate adaptor builds this object itself.
    @MainActor static var openRun: ((Run.ID) -> Void)?
    /// Fires a schedule from a notification's "Run again"; `ScoutApp` points
    /// it at `AppState.retryFromNotification(slotKey:)`.
    @MainActor static var retrySlot: ((String) -> Void)?
    /// Brings up Sparkle's alert for the update a clicked "Scout X is ready"
    /// notification announced; `ScoutApp` points it at `UpdateService`.
    @MainActor static var showAppUpdate: (() -> Void)?
    /// Opens the "Sign in to Claude again" sheet from the "Claude sign-in ends" notice; `ScoutApp` points
    /// it at `AppState.requestClaudeSignIn(.login)`.
    @MainActor static var signInToClaude: (() -> Void)?
    /// Fronts the main window, creating it if it was never opened or was
    /// closed; `ScoutApp` points it at `AppState.showMainWindow()`.
    @MainActor static var showMainWindow: (() -> Void)?
    /// Whether the main window is on screen now. A seam for tests; the app
    /// asks AppKit.
    @MainActor static var isMainWindowVisible: () -> Bool = {
        NSApp.windows.contains { AppState.isMainWindow($0) && $0.isVisible && !$0.isMiniaturized }
    }

    /// A Dock-icon click, or a second launch of the running app. "Start in
    /// menu bar" launches the main `Window` scene `.suppressed`, and SwiftUI
    /// never creates a suppressed scene's window on reopen, so the click
    /// showed nothing and the Dock was a dead end. Open it here whenever the
    /// main window isn't on screen. AppKit's `hasVisibleWindows` is no guide:
    /// the menu-bar panel counts as a visible window.
    func applicationShouldHandleReopen(_: NSApplication, hasVisibleWindows _: Bool) -> Bool {
        guard !Self.isMainWindowVisible() else { return true }
        Self.showMainWindow?()
        return false
    }

    func applicationDidFinishLaunching(_: Notification) {
        UNUserNotificationCenter.current().delegate = self
        NotificationService.registerCategories()
        UNUserNotificationCenter.current().requestAuthorization(
            options: [.alert, .sound, .badge]
        ) { _, _ in }
        // "Start in menu bar" is handled by the main Window scene's
        // .defaultLaunchBehavior(.suppressed) in ScoutApp — no window is
        // created, so there is nothing to hide here. A Dock click opens it:
        // see `applicationShouldHandleReopen`.
    }

    func applicationShouldTerminateAfterLastWindowClosed(_: NSApplication) -> Bool {
        // Keep the app alive so the menu-bar extra stays present after the
        // main window is closed.
        false
    }

    /// Unsaved meeting text (`KBDraftStore`: what a meeting page's editor
    /// could not save) and slot-form drafts (`SlotDraftStore`) live in
    /// memory, so quitting would lose them. Knowledge-base notes keep no
    /// drafts: a fix saves itself as it is finished. Ask
    /// first. A meeting page saves as you type: what its editors hold is
    /// saved first (bounded), and only what is still unsaved after that (a
    /// change on disk, a failed write) is asked about.
    @MainActor
    func applicationShouldTerminate(_ app: NSApplication) -> NSApplication.TerminateReply {
        guard MeetingEditors.anyNeedsFlush else { return askAboutUnsaved(Self.leftUnsaved()) }
        Task { @MainActor in
            let left = await Self.leftUnsavedAfterFlushing()
            app.reply(toApplicationShouldTerminate: askAboutUnsaved(left) == .terminateNow)
        }
        return .terminateLater
    }

    /// What Quit asks about: unsaved notes and schedules, which quitting discards, and meeting files whose text
    /// is written but whose commit is not made yet, which quitting leaves for the file's next commit.
    struct Unsaved: Equatable {
        var notes: [String]
        var slots: [String]
        var uncommitted: [String]
        var isEmpty: Bool { notes.isEmpty && slots.isEmpty && uncommitted.isEmpty }
    }

    /// Quit's path when a meeting editor holds something: the save and commit of every editor of `holders`
    /// (every live holder: `MeetingEditors.liveHolders`) first, for up to `limit`, then what is left.
    @MainActor
    static func leftUnsavedAfterFlushing(holders: [MeetingEditors]? = nil, drafts: KBDraftStore? = nil,
                                         slots: SlotDraftStore? = nil,
                                         within limit: Duration = .seconds(5)) async -> Unsaved {
        let holders = holders ?? MeetingEditors.liveHolders
        await MeetingEditors.flush(holders, within: limit)
        return leftUnsaved(holders: holders, drafts: drafts, slots: slots)
    }

    /// What is left for Quit to ask about, the meeting files from `holders` (every live holder) only. A meeting
    /// file whose text is in the file, its commit still to come, is listed as kept, never as discarded.
    @MainActor
    static func leftUnsaved(holders: [MeetingEditors]? = nil, drafts: KBDraftStore? = nil,
                            slots: SlotDraftStore? = nil) -> Unsaved {
        let onDisk = MeetingEditors.onDiskUncommitted(in: holders ?? MeetingEditors.liveHolders)
        return Unsaved(notes: (drafts ?? .shared).unsavedFileNames(excluding: onDisk.map(\.fileURL)),
                       slots: (slots ?? .shared).unsavedSlotNames,
                       uncommitted: onDisk.map { $0.file.title ?? $0.fileURL.lastPathComponent })
    }

    @MainActor
    private func askAboutUnsaved(_ left: Unsaved) -> NSApplication.TerminateReply {
        guard !left.isEmpty else { return .terminateNow }
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = left.notes.isEmpty && left.slots.isEmpty
            ? "Some changes are not committed yet" : "You have unsaved changes"
        alert.informativeText = Self.quitMessage(left)
        alert.addButton(withTitle: "Keep Editing")   // first = default, Return
        alert.addButton(withTitle: "Quit Anyway")
        return alert.runModal() == .alertSecondButtonReturn ? .terminateNow : .terminateCancel
    }

    /// The Quit alert's text: what quitting discards, then what it leaves uncommitted.
    static func quitMessage(_ left: Unsaved) -> String {
        var sentences: [String] = []
        if !left.notes.isEmpty || !left.slots.isEmpty {
            sentences.append(unsavedDraftsMessage(notes: left.notes, slots: left.slots))
        }
        if !left.uncommitted.isEmpty {
            let shown = left.uncommitted.prefix(5).joined(separator: ", ")
            let more = left.uncommitted.count > 5 ? " and \(left.uncommitted.count - 5) more" : ""
            let what = left.uncommitted.count == 1 ? "1 meeting file is" : "\(left.uncommitted.count) meeting files are"
            sentences.append("\(what) saved but not committed to git yet (\(shown)\(more)). "
                             + "Quitting keeps the text; the file's next commit includes it.")
        }
        return sentences.joined(separator: " ")
    }

    static func unsavedDraftsMessage(_ names: [String]) -> String {
        unsavedDraftsMessage(notes: names, slots: [])
    }

    static func unsavedDraftsMessage(notes: [String], slots: [String]) -> String {
        var parts: [String] = []
        if !notes.isEmpty {
            parts.append(listed(notes, one: "knowledge-base note has", many: "knowledge-base notes have"))
        }
        if !slots.isEmpty {
            parts.append(listed(slots, one: "schedule has", many: "schedules have"))
        }
        return parts.joined(separator: ", and ") + ". Quitting discards them."
    }

    private static func listed(_ names: [String], one: String, many: String) -> String {
        let shown = names.prefix(5).joined(separator: ", ")
        let more = names.count > 5 ? " and \(names.count - 5) more" : ""
        return "\(names.count) \(names.count == 1 ? one : many) unsaved edits (\(shown)\(more))"
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler(NotificationService.presentationOptions(for: notification.request.content.userInfo))
    }

    /// Clicking a run notification opens that run in the Control Center;
    /// its "Run again" fires the run's own schedule. Clicking the update
    /// notification brings up Sparkle's alert for that update.
    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        switch Self.click(actionIdentifier: response.actionIdentifier,
                          userInfo: response.notification.request.content.userInfo) {
        case .showAppUpdate: Self.showAppUpdate?()
        case .openRun(let id): Self.openRun?(id)
        case .retrySlot(let slot): Self.retrySlot?(slot)
        case .signInToClaude: Self.signInToClaude?()
        case .nothing: break
        }
        completionHandler()
    }

    /// What a click on one of Scout's notifications does. The update
    /// notification is checked first: it is the one that carries
    /// `AppUpdateNotifier.versionKey`.
    enum NotificationClick: Equatable {
        case showAppUpdate
        case openRun(Run.ID)
        case retrySlot(String)
        /// The "Claude sign-in ends" notice: open the "Sign in to Claude again" sheet.
        case signInToClaude
        case nothing
    }

    nonisolated static func click(actionIdentifier: String,
                                  userInfo: [AnyHashable: Any]) -> NotificationClick {
        switch actionIdentifier {
        case UNNotificationDefaultActionIdentifier:
            if AppUpdateNotifier.isAppUpdate(userInfo) { return .showAppUpdate }
            if ClaudeLoginNotifier.isLoginNotice(userInfo) { return .signInToClaude }
            if let id = NotificationService.runID(from: userInfo) { return .openRun(id) }
            return .nothing
        case NotificationService.retryActionID:
            return NotificationService.slotKey(from: userInfo).map { .retrySlot($0) } ?? .nothing
        case ClaudeLoginNotifier.actionID:
            return .signInToClaude
        default:
            return .nothing
        }
    }
}
