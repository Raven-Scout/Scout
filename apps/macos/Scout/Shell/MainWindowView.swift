import SwiftUI

struct MainWindowView: View {
    @State private var selection: SidebarItem
    @EnvironmentObject var appState: AppState
    @EnvironmentObject var updates: UpdateService
    @Environment(\.openWindow) private var openWindow
    @Environment(\.openSettings) private var openSettings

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
    /// any page; the app always opens on Control Center.
    init(initialSelection: SidebarItem = .controlCenter) {
        _selection = State(initialValue: initialSelection)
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
                        settingsBadge: updates.availableCount,
                        agentProposals: appState.agentInbox.badge,
                        agentInboxUnknown: appState.agentInbox.cannotTell,
                        settingsAttention: appState.engineNeedsAttention,
                        healthAttention: appState.runHealthNeedsAttention,
                        tabsGated: appState.engineGatesTabs)
                .navigationSplitViewColumnWidth(min: 200, ideal: 220, max: 240)
        } detail: {
            Group {
                if Self.showsOnboarding(gatesTabs: appState.engineGatesTabs,
                                        onboardingActive: appState.onboarding != nil) {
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
                }
            }
            // Every page, onboarding included: a new version is worth
            // seeing wherever you are (Settings ▸ Updates has the detail).
            .safeAreaInset(edge: .top, spacing: 0) {
                AppUpdateBanner(updates: updates)
            }
            // Nothing in the column, the page or the banner above it, may set
            // its minimum height: either made the split view taller than the
            // window, and the top of both columns slid under the title bar
            // (`pageFitsWindowHeight`). After the banner's inset, so it counts.
            .pageFitsWindowHeight()
            .background(PaperBackdrop())
            .environmentObject(appState.vaultUndo)
            .overlay(alignment: .bottomTrailing) {
                WriteFeedbackOverlay(controller: appState.vaultUndo)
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
        }
        .onAppear {
            // So a notification click can reopen this window once it's closed (card C3).
            if appState.openMainWindow == nil {
                appState.openMainWindow = { [openWindow] in openWindow(id: "main") }
            }
        }
        .onChange(of: appState.requestedSidebar) { _, requested in
            guard let requested else { return }
            selection = requested
            appState.requestedSidebar = nil
        }
        .onAppear {
            // The Go menu can reopen a closed window with a page already
            // requested; `onChange` doesn't fire for a value set before appear.
            if let requested = appState.requestedSidebar {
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
                actionItemsDirectory: appState.actionItemsDirectory
            )
            .environmentObject(appState.actionItemsDocumentService)
            .environmentObject(appState.actionItemsWriterBox)
            .environmentObject(appState.actionItemsEnvState)
            .environment(\.openKBNote, StableAction { [appState] in appState.requestOpenKBNote($0) })
            .environmentObject(appState.displayProfileService)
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
            LabListView(privacy: appState.knowledgeBasePrivacy)
                .environmentObject(appState.labService)
                .environmentObject(appState.knowledgeBaseService)
                .environmentObject(appState.knowledgeBaseWriterBox)
        case .knowledgeBase:
            // A note names the Lab threads that use it, so the page follows the Lab's reads.
            Observing(appState.labService) {
                KnowledgeBaseView(pendingNote: $appState.pendingKBNote,
                                  pendingConnections: $appState.pendingKBConnections,
                                  pendingTag: $appState.pendingKBTag,
                                  privacy: appState.knowledgeBasePrivacy,
                                  openLab: { [appState] in appState.requestedSidebar = .lab },
                                  labUses: appState.labService.uses,
                                  openLabThread: { [appState] in appState.requestOpenLabThread($0) })
            }
                .environmentObject(appState.knowledgeBaseService)
                .environmentObject(appState.knowledgeBaseWriterBox)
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
    case controlCenter, actionItems, sessions, knowledgeBase, lab, health, schedules, changes
}
