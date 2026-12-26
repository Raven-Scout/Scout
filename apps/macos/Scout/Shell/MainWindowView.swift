import SwiftUI

struct MainWindowView: View {
    @State private var selection: SidebarItem
    /// Bumped when something asks for the Daily Briefing, so it closes the pages open over its list.
    @State private var briefingHome = 0
    /// The same for Meetings.
    @State private var meetingsHome = 0
    /// The same for Questions.
    @State private var questionsHome = 0
    /// The status bar's height, as drawn (taller at larger text sizes).
    @State private var statusBarHeight = StatusBarView.minHeight
    /// The bottom safe area the detail column inherits from the split view (`statusBarClearance`).
    @State private var inheritedBottomInset: CGFloat = 0
    @EnvironmentObject var appState: AppState
    @EnvironmentObject var updates: UpdateService
    @Environment(\.openWindow) private var openWindow
    @Environment(\.openSettings) private var openSettings

    /// The page the app opens on.
    nonisolated static let defaultPage: SidebarItem = .actionItems

    /// Told each bottom inset the detail column inherits, for the window test that pins it at 0 on macOS 26.
    private let inheritedInsetProbe: ((CGFloat) -> Void)?

    /// The app's own screens a Health card's button opens (spec §4.6.1). Update and repair only
    /// where the app manages the engine; elsewhere the card offers Claude instead.
    private var healthHandlers: HealthCardHandlers {
        let managed = appState.engineHealth.state.isManaged
        let upgrade: (() -> Void)? = managed ? { [appState] in Task { await appState.runEngineUpgrade() } } : nil
        return HealthCardHandlers(
            reviewInbox: { [appState] key in appState.agentInboxReview = AgentInboxReview(id: key) },
            runEngineUpgrade: upgrade,
            repairEngine: upgrade,
            editSchedule: { [appState] slot in appState.openSchedule(slot: slot) },
            openSettingsAt: { anchor in HelpActions.showSettings(openSettings, at: anchor) },
            syncDelegate: { [appState] key in await appState.delegateStatus.sync(key) })
    }

    /// `initialSelection` lets the layout tests render the whole window on
    /// any page; the app always opens on the Daily Briefing.
    init(initialSelection: SidebarItem = MainWindowView.defaultPage,
         inheritedInsetProbe: ((CGFloat) -> Void)? = nil) {
        _selection = State(initialValue: initialSelection)
        self.inheritedInsetProbe = inheritedInsetProbe
    }

    /// What the detail column adds at its bottom so its pages end above the status bar: the strip's height
    /// less the bottom inset the column already inherits, never below zero.
    nonisolated static func statusBarClearance(bar: CGFloat, inherited: CGFloat) -> CGFloat {
        max(0, bar - inherited)
    }

    private var showsSetup: Bool {
        Self.showsOnboarding(gatesTabs: appState.engineGatesTabs, onboardingActive: appState.onboarding != nil)
    }

    private var statusClearance: CGFloat {
        Self.statusBarClearance(bar: statusBarHeight, inherited: inheritedBottomInset)
    }

    var body: some View {
        // The NavigationSplitView must be the root view of the window — not
        // wrapped in a VStack. On macOS 26, embedding it in an intermediate
        // container makes the root NSHostingView absorb the theme frame's
        // safe-area corner insets directly; toggling the sidebar then fires a
        // KVO-driven `invalidateSafeAreaCornerInsets()` →
        // `setNeedsUpdateConstraints:` mid-layout, which AppKit asserts on
        // (issue #9). The status bar is delivered as a bottom safe-area inset
        // instead, which keeps the split view on the native titlebar/sidebar
        // layout path while rendering the same persistent bottom strip.
        NavigationSplitView {
            SidebarView(selection: $selection,
                        sessionsBadge: appState.sessionsNeedsYouCount,
                        changesBadge: appState.changesNeedsYouCount,
                        labBadge: appState.labBadge,
                        questionsBadge: appState.questionsBadge,
                        settingsBadge: updates.availableCount,
                        agentProposals: appState.agentInbox.badge,
                        agentInboxUnknown: appState.agentInbox.cannotTell,
                        settingsAttention: appState.engineNeedsAttention,
                        healthAttention: appState.runHealthNeedsAttention,
                        tabsGated: appState.engineGatesTabs)
                .navigationSplitViewColumnWidth(min: 200, ideal: 220, max: 240)
        } detail: {
            Group {
                if showsSetup {
                    if let onboarding = appState.onboarding {
                        // Identity per flow, so a new flow's `.task` runs `start()`.
                        OnboardingView(model: onboarding).id(ObjectIdentifier(onboarding))
                    } else {
                        // The gate's model lands one main-queue hop after the
                        // engine state changes.
                        ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                } else {
                    detail
                        // A question's page opens on the Daily Briefing's stack too, not only on Questions'.
                        .environment(\.questionsService, appState.questionsService)
                        .environment(\.questionsWriter, appState.questionsWriter)
                        .modifier(AskBar(scoutDirectory: appState.scoutDirectory,
                                         isLocalOnly: { [privacy = appState.knowledgeBasePrivacy] in
                                             await privacy.isLocalOnly($0)
                                         }))
                        // Keep the entire Ask group, including its background, above the status strip.
                        .padding(.bottom, statusClearance)
                }
            }
            // Every page, onboarding included: a new version is worth
            // seeing wherever you are (Settings ▸ Updates has the detail).
            .safeAreaInset(edge: .top, spacing: 0) {
                AppUpdateBanner(updates: updates)
            }
            // The status bar is the split view's bottom inset, but the detail column is hosted in its own
            // view and is not told (its bottom safe area reads 0 on macOS 26): a page's pinned bar ended under
            // the strip at the minimum window. So the column clears it itself, by whatever the inset it
            // inherits leaves uncovered. Only setup still scrolls under the strip.
            .safeAreaPadding(.bottom, showsSetup ? statusClearance : 0)
            .onGeometryChange(for: CGFloat.self, of: { $0.safeAreaInsets.bottom }) { inset in
                inheritedBottomInset = inset
                inheritedInsetProbe?(inset)
            }
            // Nothing in the column, the page or the banner above it, may set
            // its minimum height: either made the split view taller than the
            // window, and the top of both columns slid under the title bar
            // (`pageFitsWindowHeight`). After the banner's inset, so it counts.
            .pageFitsWindowHeight()
            .background(PaperBackdrop())
            .environmentObject(appState.vaultUndo)
            .overlay(alignment: .bottomTrailing) {
                // An overlay is outside the column's safe-area padding: it clears the status bar the same way.
                WriteFeedbackOverlay(controller: appState.vaultUndo)
                    .padding(.bottom, showsSetup ? 0 : AskBar.height)
                    .padding(.bottom, statusClearance)
            }
            .sheet(isPresented: upgradeSheetPresented) {
                EngineUpgradeSheet(
                    progress: appState.engineUpgradeProgress ?? [:],
                    error: appState.engineUpgradeError,
                    targetVersion: appState.engineRelease?.engine.version ?? "",
                    isRepair: appState.engineUpgradeIsRepair,
                    isRunning: appState.isUpgradingEngine,
                    retry: { Task { await appState.runEngineUpgrade() } },
                    dismiss: { appState.dismissEngineUpgrade() })
            }
            // A sign-in from the health banner, the Health page, a failed run or the notification (#894).
            .sheet(isPresented: $appState.showsClaudeSignIn) {
                ClaudeSignInSheet(service: appState.claudeSignIn, flow: appState.claudeSignInFlow,
                                  close: { appState.showsClaudeSignIn = false })
            }
            // What the owner's agents proposed, from Today's "Needs you" (until now only Settings ▸ Engine).
            .sheet(item: $appState.agentInboxReview, onDismiss: { appState.agentInboxReviewClosed() }) { target in
                InboxReviewSheet(service: appState.inboxReview, delegate: target.id,
                                 onClose: { appState.agentInboxReview = nil })
            }
            .environment(\.signInToClaude, StableAction { [appState] (flow: ClaudeSignIn.Flow) in
                appState.requestClaudeSignIn(flow)
            })
            .environment(\.claudeSignInMode, appState.claudeSignInMode)
            .environment(\.useClaudeLogin, StableAction { [appState] (_: Void) in
                appState.confirmsUseClaudeLogin = true
            })
            .confirmationDialog(ClaudeSignIn.signOutQuestion, isPresented: $appState.confirmsUseClaudeLogin) {
                Button(ClaudeSignIn.signOutTitle) { Task { await appState.claudeSignIn.signOut() } }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text(ClaudeSignIn.signOutConfirmation)
            }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            StatusBarView()
                .onGeometryChange(for: CGFloat.self, of: { $0.size.height }) { statusBarHeight = $0 }
        }
        .onAppear {
            // So a notification click can reopen this window once it's closed (card C3).
            if appState.openMainWindow == nil {
                appState.openMainWindow = { [openWindow] in openWindow(id: "main") }
            }
        }
        .onChange(of: appState.requestedSidebar) { _, requested in
            guard let requested else { return }
            requestHome(requested)
            selection = requested
            appState.requestedSidebar = nil
        }
        .onAppear {
            // The Go menu can reopen a closed window with a page already
            // requested; `onChange` doesn't fire for a value set before appear.
            if let requested = appState.requestedSidebar {
                requestHome(requested)
                selection = requested
                appState.requestedSidebar = nil
            }
        }
    }

    private var upgradeSheetPresented: Binding<Bool> {
        Binding(get: { appState.engineUpgradeProgress != nil },
                set: { if !$0 { appState.dismissEngineUpgrade() } })
    }

    /// Pure gate decision (spec §5, Ruling 41): the detail pane shows the
    /// onboarding flow whenever the engine can't back the tabs — or while a
    /// flow `AppState` keeps is still finishing. Settings stays reachable as
    /// its own window (⌘,, UI audit #10), which offers the same flow in a
    /// sheet. Static + pure so it can be unit-tested over every `EngineState`
    /// without a view.
    nonisolated static func showsOnboarding(state: EngineState, onboardingActive: Bool) -> Bool {
        showsOnboarding(gatesTabs: state.gatesTabs, onboardingActive: onboardingActive)
    }

    /// The same decision from `AppState.engineGatesTabs`, which the window
    /// observes instead of every engine health change.
    nonisolated static func showsOnboarding(gatesTabs: Bool, onboardingActive: Bool) -> Bool {
        gatesTabs || onboardingActive
    }

    /// A request for the Daily Briefing (the Go menu, a notification) asks it to show its list, closing
    /// any page open over it; a request for another page leaves the number as it is.
    nonisolated static func briefingHomeRequest(after request: SidebarItem, current: Int) -> Int {
        homeRequest(after: request, for: .actionItems, current: current)
    }

    /// The number a page watches: one more when `request` is that page, else as it was.
    nonisolated static func homeRequest(after request: SidebarItem, for page: SidebarItem, current: Int) -> Int {
        request == page ? current + 1 : current
    }

    private func requestHome(_ requested: SidebarItem) {
        briefingHome = Self.briefingHomeRequest(after: requested, current: briefingHome)
        meetingsHome = Self.homeRequest(after: requested, for: .meetings, current: meetingsHome)
        questionsHome = Self.homeRequest(after: requested, for: .questions, current: questionsHome)
    }

    @ViewBuilder
    private var detail: some View {
        switch selection {
        case .controlCenter:
            ControlCenterView()
        case .health:
            HealthView(openSettings: { HelpActions.showEngineSettings(openSettings) },
                       logsDirectory: appState.scoutDirectory.appendingPathComponent(".scout-logs"),
                       handlers: healthHandlers)
                .environmentObject(appState.runLedgerService)
                .environmentObject(appState.engineHealth)
        case .sessions:
            SessionsView()
                .environmentObject(appState.sessionIndexService)
        case .actionItems:
            ActionItemsView(
                scoutDirectory: appState.scoutDirectory,
                actionItemsDirectory: appState.actionItemsDirectory,
                homeRequest: briefingHome,
                openPage: { [appState] in appState.requestedSidebar = $0 }
            )
            .environmentObject(appState.actionItemsDocumentService)
            .environmentObject(appState.actionItemsWriterBox)
            .environmentObject(appState.actionItemsEnvState)
            .environment(\.openKBNote, StableAction { [appState] in appState.requestOpenKBNote($0) })
            .environmentObject(appState.displayProfileService)
            .environmentObject(appState.knowledgeBaseService)
            .environmentObject(appState.knowledgeBaseWriterBox)
        case .questions:
            QuestionsView(scoutDirectory: appState.scoutDirectory,
                          write: QuestionsView.write(through: appState.questionsWriter),
                          homeRequest: questionsHome)
                .environmentObject(appState.questionsService)
                .environment(\.openKBNote, StableAction { [appState] in appState.requestOpenKBNote($0) })
                .environmentObject(appState.knowledgeBaseService)
                .environmentObject(appState.knowledgeBaseWriterBox)
        case .meetings:
            MeetingsView(scoutDirectory: appState.scoutDirectory, homeRequest: meetingsHome)
                .environmentObject(appState.actionItemsDocumentService)
                .environmentObject(appState.actionItemsWriterBox)
                .environmentObject(appState.actionItemsEnvState)
                .environmentObject(appState.displayProfileService)
                .environment(\.openKBNote, StableAction { [appState] in appState.requestOpenKBNote($0) })
                .environmentObject(appState.knowledgeBaseService)
                .environmentObject(appState.knowledgeBaseWriterBox)
        case .schedules:
            SchedulesView()
                .environmentObject(appState.scheduleEditService)
                .environmentObject(appState.modelSettingsService)
        case .changes:
            ChangesPage(ledger: appState.runLedgerService, engineHealth: appState.engineHealth,
                        vaultDirectory: appState.scoutDirectory,
                        openHealth: { [appState] in appState.requestedSidebar = .health })
                .environmentObject(appState.changesService)
                .environmentObject(appState.changesDecisions)
                .environment(\.openKBNote, StableAction { [appState] in appState.requestOpenKBNote($0) })
        case .lab:
            LabListView()
                .environmentObject(appState.labService)
                .environment(\.openKBNote, StableAction { [appState] in appState.requestOpenKBNote($0) })
        case .knowledgeBase:
            KnowledgeBaseView(pendingNote: $appState.pendingKBNote, privacy: appState.knowledgeBasePrivacy,
                              openLab: { [appState] in appState.requestedSidebar = .lab })
                .environmentObject(appState.knowledgeBaseService)
                .environmentObject(appState.knowledgeBaseWriterBox)
                .modifier(KnowledgeBaseAskContext(service: appState.knowledgeBaseService))
        }
    }
}

/// The main window's pages, in sidebar order: first what Scout does for the
/// owner (Today, the list, Claude sessions, and the two places Scout's
/// knowledge lives), then the pages about Scout itself. The case order is
/// the sidebar's and the Go menu's (`SidebarItem.groups`). Settings isn't a
/// page: it is the ⌘, window (UI audit #10), which the sidebar's Settings
/// row opens.
/// `nonisolated`: a plain value the pure dimming rule (`SidebarView.isDimmed`)
/// compares off the main actor.
nonisolated enum SidebarItem: Hashable, CaseIterable {
    case actionItems, questions, meetings, sessions, lab, knowledgeBase, controlCenter, health, schedules, changes

    /// The sidebar's first group: the pages about the user's work.
    static let workPages: [SidebarItem] = [.actionItems, .questions, .meetings, .sessions, .lab, .knowledgeBase]
    /// The sidebar's second group: the pages about Scout itself.
    static let systemPages: [SidebarItem] = [.controlCenter, .health, .schedules, .changes]
}
