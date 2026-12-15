import SwiftUI
import Testing
import Foundation
@testable import Scout

/// Unit coverage for the window gate (spec §5, Ruling 41): pure static
/// helpers so the decision is testable without rendering a view. Exercised
/// over every `EngineState` case crossed with the Settings selection (never
/// gated) and one other tab (gated exactly when onboarding is kept).
@Suite("MainWindowView.showsOnboarding")
struct MainWindowViewGateTests {
    private let install = EngineInstall(
        root: URL(fileURLWithPath: "/Users/alex/.local/share/scout/engine/0.10.0"),
        scoutctl: URL(fileURLWithPath: "/usr/bin/false"), python: nil, version: "0.10.0", vault: nil)

    private var allStates: [(name: String, state: EngineState)] {
        [
            ("notInstalled", .notInstalled),
            ("managed-bootstrapped", .managed(install, vaultBootstrapped: true)),
            ("managed-not-bootstrapped", .managed(install, vaultBootstrapped: false)),
            ("external", .external(install, .devCheckout)),
            ("broken-with-install", .broken(install, reason: "engine pointer names a missing scoutctl")),
            ("broken-no-install", .broken(nil, reason: "no install found")),
        ]
    }

    @Test("onboarding tracks gatesTabs on every page")
    func gateFollowsGatesTabs() {
        for (name, state) in allStates {
            let kept = AppState.keepsOnboarding(state: state, holdsWindow: false)
            #expect(kept == state.gatesTabs, "unexpected keep for \(name)")
            #expect(
                MainWindowView.showsOnboarding(state: state, onboardingActive: kept) == state.gatesTabs,
                "unexpected gate for \(name)"
            )
        }
    }

    /// A flow that is finishing (vault just created, or Ready showing) holds
    /// the window even once the engine no longer gates the tabs, so the user
    /// sees it through to "Open Scout". Settings stays reachable as its own
    /// window (⌘,), so no page is exempt from the gate (UI audit #10).
    @Test func aFinishingFlowHoldsTheWindowAfterTheGateLifts() {
        for (name, state) in allStates {
            #expect(AppState.keepsOnboarding(state: state, holdsWindow: true), "a finishing flow must be kept for \(name)")
            #expect(MainWindowView.showsOnboarding(state: state, onboardingActive: true), "\(name)")
        }
    }

    /// The app opens on the Daily Briefing. Rendered with the default
    /// `init()`: an engine that gates the tabs shows the setup flow in the
    /// detail pane, not the briefing; an engine that does not shows the
    /// briefing (its status filter and view switch) and no setup flow.
    @MainActor
    @Test func gatedWindowOpeningOnDailyBriefingStillShowsTheGate() async throws {
        let external = EngineState.external(install, .devCheckout)
        for (gated, state) in [(true, EngineState.notInstalled), (false, external)] {
            let tmp = FileManager.default.temporaryDirectory
                .appendingPathComponent("gate-\(UUID().uuidString)")
            try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
            defer { try? FileManager.default.removeItem(at: tmp) }
            var configuration = AppState.Configuration.testing(scoutDirectory: tmp)
            configuration.initialEngineState = state
            let appState = AppState(configuration: configuration)
            #expect(appState.engineGatesTabs == gated)

            let nodes = await AccessibilityTree.nodes(
                of: MainWindowView()
                    .environmentObject(appState)
                    .environmentObject(SmokeVault.inertUpdates()),
                size: CGSize(width: 1280, height: 860))
            let dump = nodes.map(\.description).joined(separator: "\n")

            // The sidebar's selected row is the first page, the Daily Briefing.
            let first = nodes.first { $0.identifier == SidebarItem.actionItems.accessibilityIdentifier }
            #expect(first?.label == "Daily Briefing", "\(dump)")
            let setUp = nodes.contains { $0.label == "Set up Scout" }
            let briefing = nodes.contains { $0.label == "Status" } && nodes.contains { $0.label == "Previous day" }
            #expect(setUp == gated, "gate content mismatch (gated=\(gated)):\n\(dump)")
            #expect(briefing == !gated, "briefing content mismatch (gated=\(gated)):\n\(dump)")
        }
    }

    /// Asking for the Daily Briefing (the Go menu, a notification) closes the pages open over its list;
    /// asking for another page leaves them, so the request number stays.
    @Test func goingToTheBriefingAsksItToShowTheList() {
        #expect(MainWindowView.briefingHomeRequest(after: .actionItems, current: 3) == 4)
        #expect(MainWindowView.briefingHomeRequest(after: .lab, current: 3) == 3)
    }

    @Test func goingToMeetingsAsksItToShowTheList() {
        #expect(MainWindowView.homeRequest(after: .meetings, for: .meetings, current: 2) == 3)
        #expect(MainWindowView.homeRequest(after: .lab, for: .meetings, current: 2) == 2)
    }
}

/// The detail column clears the status bar by what its inherited bottom inset leaves uncovered.
@Suite("MainWindowView.statusBarClearance")
struct StatusBarClearanceTests {
    @Test("no inset inherited: the whole strip")
    func nothingInherited() {
        #expect(MainWindowView.statusBarClearance(bar: 26, inherited: 0) == 26)
    }

    @Test("the inset inherited already covers the strip: nothing more, never a negative padding")
    func alreadyCovered() {
        #expect(MainWindowView.statusBarClearance(bar: 26, inherited: 26) == 0)
        #expect(MainWindowView.statusBarClearance(bar: 26, inherited: 40) == 0)
    }

    @Test("a taller strip at a larger text size")
    func tallerStrip() {
        #expect(MainWindowView.statusBarClearance(bar: 34, inherited: 10) == 24)
    }
}
