import SwiftUI
import AppKit

/// Settings ▸ Engine's "Set up…" / "Repair…" (Ruling 41): the same flow the
/// window's gate shows, in a sheet with a Close button. Closing only hides
/// it — the flow (and any install it is running) carries on in `AppState`.
struct OnboardingSheet: View {
    @ObservedObject var model: OnboardingViewModel
    let close: () -> Void

    var body: some View {
        OnboardingView(model: model)
            .overlay(alignment: .topTrailing) {
                Button("Close", action: close)
                    .keyboardShortcut(.cancelAction)
                    .buttonStyle(.ds(.secondary, size: .small))
                    .padding(16)
            }
            .frame(width: 720, height: 600)
    }
}

/// First-launch setup (spec §5). Thin: every decision lives in
/// `OnboardingViewModel`; this file only lays out the current step.
struct OnboardingView: View {
    @ObservedObject var model: OnboardingViewModel
    @State private var showsLimits = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            stepIndicator.padding(.bottom, 20)
            ScrollView { content.frame(maxWidth: 640, alignment: .leading).frame(maxWidth: .infinity, alignment: .leading) }
            if let err = model.lastError {
                Text(err).font(DS.font(.label)).foregroundStyle(DS.Status.err).textSelection(.enabled).padding(.top, 10)
            }
            footer
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
        .task { await model.start() }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(model.flowTitle).dsFont(.hero, .serif, weight: .medium).foregroundStyle(DS.Ink.p1)
                .accessibilityAddTraits(.isHeader)
            Text(subtitle).font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
        }.padding(.bottom, 14)
    }

    private var subtitle: String {
        switch model.step {
        case .welcome:
            return model.isRepair
                ? "Scout's engine isn't working, so setup runs again to repair it."
                : "Scout sets up everything it needs. You bring a paid Claude plan."
        case .prerequisites: return "Scout needs these on your Mac. Each one has a button if it's missing."
        case .engine: return "Installing the Scout engine."
        case .firstLook: return "See what Scout can already find on this Mac, before you connect any tools."
        case .identity: return "Your name and email go in Scout's commit messages and notes."
        case .connectors: return "Scout reads the tools you've connected to Claude. Untick any it shouldn't read."
        case .vault: return "Creating your Scout folder and scheduling the runs."
        case .ready: return "Scout is set up."
        }
    }

    /// "Step 3 of 8 · Install the engine" over the bar, so the steps have
    /// names and a count (audit #89).
    private var stepIndicator: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Step \(model.stepNumber) of \(model.steps.count) · \(model.step.title)")
                .font(DS.font(.caption, weight: .medium)).foregroundStyle(DS.Ink.p3)
            HStack(spacing: 6) {
                ForEach(model.steps, id: \.rawValue) { s in
                    Capsule().fill(s.rawValue <= model.step.rawValue ? DS.Accent.fill : DS.Paper.sunk).frame(height: 4)
                        .help(s.title)
                }
            }
            .accessibilityHidden(true)
        }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder private var content: some View {
        switch model.step {
        case .welcome: welcome
        case .prerequisites: prerequisites
        case .engine: progressList([.ensureUv, .unpackEngine, .buildVenv, .registerWithClaudeCode])
        case .firstLook: FirstLookStep(model: model)
        case .identity: identity
        case .connectors: connectors
        case .vault: vault
        case .ready: ready
        }
    }

    /// The chosen folder sits beside the progress, with Change… back to the
    /// step that picks it — a refused vault is fixed there.
    private var vault: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Text("Scout folder").font(DS.font(.label, weight: .medium)).foregroundStyle(DS.Ink.p2)
                Text(model.vaultURL.path).font(DS.font(.caption, .mono)).foregroundStyle(DS.Ink.p1).lineLimit(1).truncationMode(.middle)
                if model.canChangeVault {
                    Button("Change…") { model.changeVault() }
                        .buttonStyle(.ds(.link, size: .small))
                }
            }
            progressList([.bootstrapVault, .verify])
            helpText("macOS may say that a background item was added. That's Scout's schedule: leave it on, or Scout can't start its runs.")
        }
    }

    private var welcome: some View {
        VStack(alignment: .leading, spacing: 12) {
            bullet("Scout reads your work tools on a schedule and writes a short list of what needs your attention each day.")
            bullet("It keeps everything, your action items and notes, in the Scout folder below, on this Mac.")
            bullet("On its own, it only reads your tools and can send you a short summary in Slack. It changes something in them, such as a ticket or your calendar, only when you ask it to.")
            bullet("What Scout reads is sent to Claude, through your own Claude account, so Claude can work on it.")
            bullet("You need a paid Claude plan. The free plan doesn't include Claude Code, which Scout runs on.")
            DisclosureGroup("What gets installed?") {
                VStack(alignment: .leading, spacing: 6) {
                    bullet("The Scout engine, a Claude Code plugin, in ~/.local/share/scout.")
                    bullet("Its own copy of Python, and uv, the free program that sets it up. Any Python you already have isn't touched.")
                    bullet("A schedule, so macOS can start Scout's runs even when the app is closed.")
                    bullet("Commands for Claude Code that start with /scout-. You don't need them to use the app.")
                }
                .padding(.top, 4)
            }
            .font(DS.font(.body))
            HStack(alignment: .bottom, spacing: 8) {
                field("Scout folder", text: $model.vaultPath, placeholder: "~/Scout")
                Button("Choose…", action: chooseFolder)
                    .buttonStyle(.dsSecondary)
                    .help("Pick the folder Scout keeps your action items and notes in")
            }
            .glossaryHelp(.scoutFolder)
            if let problem = model.vaultFolderProblem {
                Text(problem).font(DS.font(.caption)).foregroundStyle(DS.Status.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var prerequisites: some View {
        let p = model.prerequisites
        let claudeOK = p?.canInstallEngine == true
        let signedIn = p?.auth == .signedIn
        let gitOK = p.map { $0.git != .missing } ?? false
        return VStack(alignment: .leading, spacing: 10) {
            prereqRow("Claude Code", ok: claudeOK, detail: claudeDetail(p?.claude),
                      actionTitle: claudeOK ? nil : "Install in Terminal…", action: installClaudeCode)
            prereqRow("Signed in to Claude", ok: signedIn,
                      detail: p == nil ? "Checking…" : signedIn ? signedInDetail(p) : "Scheduled runs need a signed-in Claude Code. You can finish setup first.",
                      actionTitle: signedIn || !claudeOK ? nil : "Sign in…", action: signIn)
            prereqRow("Apple's developer tools", ok: gitOK,
                      detail: p == nil ? "Checking…" : gitOK ? "Installed" : "Free from Apple. Scout uses the git in them to keep a history of your notes. Press Install, then follow Apple's window. It can take a while, and this list notices when it's done. On a work Mac, you may need your IT team to install them.",
                      actionTitle: gitOK || p == nil ? nil : "Install…", action: installCommandLineTools)
            Button("Re-check", action: recheck)
                .buttonStyle(.ds(.secondary, size: .small))
        }
        // One loop per appearance: the model supersedes an older poll, stops
        // when the step changes, and SwiftUI cancels it when this disappears.
        .task { await model.pollPrerequisites() }
    }

    /// The folder picker behind the Scout folder field (audit #90). The
    /// field stays for typing a path; this is the usual Mac way to pick one.
    private func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        panel.prompt = "Use This Folder"
        panel.message = "Choose a new, empty folder for Scout's action items and notes, or make one with New Folder. Scout adds its own files, so don't pick a folder you already use, such as Documents."
        panel.directoryURL = model.vaultURL.deletingLastPathComponent()
        if panel.runModal() == .OK, let url = panel.url { model.chooseVault(url) }
    }

    private func installClaudeCode() { model.installClaudeCode() }
    private func signIn() { model.signIn() }
    private func installCommandLineTools() { Task { await model.installCommandLineTools() } }
    private func recheck() { Task { await model.recheckPrerequisites() } }

    private func claudeDetail(_ status: ClaudeStatus?) -> String {
        switch status {
        case .installed(_, let version)?: return "Installed" + (version.map { " (\($0))" } ?? "")
        case .missing?: return "Not found. Install it in Terminal, then re-check."
        case nil: return "Checking…"
        }
    }

    private func signedInDetail(_ p: Prerequisites?) -> String {
        p?.noPaidPlanSeen == true
            ? "Signed in. Scout couldn't see a paid plan on this account, and its runs need one."
            : "Signed in"
    }

    private var identity: some View {
        VStack(alignment: .leading, spacing: 12) {
            field("Your name", text: $model.identity.userName, placeholder: "Alex")
            field("Email", text: $model.identity.userEmail, placeholder: "alex@example.com")
            if let hint = model.identityHint { helpText(hint) }
            timezonePicker
            VStack(alignment: .leading, spacing: 6) {
                field("What to call Scout", text: $model.identity.instanceName, placeholder: "Scout")
                helpText("The name your assistant goes by in its notes and messages. Most people leave it as Scout.")
            }
            spendingLimits
        }
    }

    /// A picker, not free text: a mistyped zone name would quietly schedule
    /// every run at the wrong hour (audit #90).
    private var timezonePicker: some View {
        VStack(alignment: .leading, spacing: 6) {
            fieldLabel("Time zone")
            Picker("Time zone", selection: $model.identity.timezone) {
                ForEach(OnboardingViewModel.timezoneChoices(including: model.identity.timezone), id: \.self) { id in
                    Text(id.replacingOccurrences(of: "_", with: " ")).tag(id)
                }
            }
            .labelsHidden()
            .pickerStyle(.menu)
            .fixedSize()
            .accessibilityLabel("Time zone")
        }
    }

    /// The two budget numbers, named as Settings ▸ Runs names them, on
    /// the step that asks about you rather than among the connectors (#90).
    /// Folded away, since the defaults suit most people; a value that blocks
    /// Continue always shows.
    private var spendingLimits: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Spending limits").font(DS.font(.headline, weight: .medium)).foregroundStyle(DS.Ink.p1)
                .padding(.top, 6)
                .accessibilityAddTraits(.isHeader)
            helpText("These aren't a bill. The dollar amounts are Scout's estimate of how much of your Claude plan its runs use, so it can stop before using too much. The limits it starts with suit most people. You can change them now, or later in Settings ▸ Runs.")
            DisclosureGroup("Change limits", isExpanded: Binding(get: { showsLimits || !model.dailyBudgetIsValid || !model.maxBudgetIsValid },
                                                                 set: { showsLimits = $0 })) {
                limitFields.padding(.top, 6)
            }
            .font(DS.font(.body))
        }
    }

    private var limitFields: some View {
        VStack(alignment: .leading, spacing: 10) {
            field("Limit per run (USD)", text: $model.identity.maxBudget, placeholder: "5.00")
            if model.maxBudgetIsValid {
                helpText("The most one scheduled run may spend before Claude Code stops it.")
            } else {
                Text("Enter a positive amount like 5 or 7.50, or leave it empty.").font(DS.font(.caption)).foregroundStyle(DS.Status.warn)
            }
            field("Daily budget (USD, optional)", text: $model.dailyBudget, placeholder: "Scout's default")
            if model.dailyBudgetIsValid {
                helpText("What the scheduled runs may spend in a day. With a low number, one run can use up the share for the next few hours, and Scout skips the runs in between.")
            } else {
                Text("Enter a positive amount like 20 or 12.50, or leave it empty.").font(DS.font(.caption)).foregroundStyle(DS.Status.warn)
            }
        }
    }

    private var connectors: some View {
        VStack(alignment: .leading, spacing: 10) {
            if model.isSignedOut {
                SetupSignInRow(model: model, text: "Sign in to Claude first. Until you do, Scout can't see the tools you've connected.")
            }
            ForEach(model.connectorKeys, id: \.self) { key in
                Toggle(isOn: connectorBinding(key)) {
                    HStack(spacing: 8) {
                        Text(ConnectorDetection.displayNames[key] ?? key).font(DS.font(.body, weight: .medium)).foregroundStyle(DS.Ink.p1)
                        let status = model.detections[key]?.status
                        Text(status?.label ?? "Not checked").font(DS.font(.caption)).foregroundStyle(status == .connected ? DS.Status.ok : DS.Ink.p3)
                    }
                }
                .toggleStyle(.checkbox)
            }
            if model.enabledConnectors.contains("slack") { slackMemberID }
            if model.enabledConnectors.contains("github") {
                field("GitHub username", text: $model.identity.githubUsername, placeholder: "alex")
                field("GitHub repos to watch (comma-separated)", text: $model.identity.githubRepos, placeholder: "example-org/app,example-org/api")
            }
            if model.hidesGitHub {
                helpText("GitHub shows up here once its command-line tool, gh, is signed in on this Mac.")
            }
            if model.readsNoTool {
                Text("With no tool ticked, Scout has nothing to read, and its briefings will be close to empty. You can also turn tools on later, in Settings ▸ General.")
                    .font(DS.font(.caption)).foregroundStyle(DS.Status.warn).fixedSize(horizontal: false, vertical: true)
            }
            helpText("Missing one? Connect your tools opens Claude's settings in your browser. Turn on the ones you use, then come back: Scout looks again. If your Claude account is your company's, whoever manages it may have to allow a tool first.")
            HStack(spacing: 8) {
                Button("Connect your tools…") { model.openConnectorsPage() }
                    .buttonStyle(.ds(.secondary, size: .small))
                    .accessibilityHint("Opens Claude's connector settings in your browser.")
                Button("Check again") { Task { await model.detectConnectors() } }
                    .buttonStyle(.ds(.secondary, size: .small)).disabled(model.busy)
            }
        }
        .task { await model.pollSignIn() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await model.appBecameActive() }
        }
    }

    private var slackMemberID: some View {
        VStack(alignment: .leading, spacing: 6) {
            field("Slack member ID", text: $model.identity.userSlackID, placeholder: "U0123456789")
            helpText("In Slack, open your profile, press ⋮, then Copy member ID.")
            let id = model.identity.userSlackID.trimmingCharacters(in: .whitespaces)
            if id.isEmpty {
                Text("Without it, Scout can't look for your mentions, and its daily Slack message may not reach you.")
                    .font(DS.font(.caption)).foregroundStyle(DS.Status.warn).fixedSize(horizontal: false, vertical: true)
            } else if !OnboardingViewModel.looksLikeSlackMemberID(id) {
                Text("That doesn't look like a member ID. It starts with U or W, then capital letters and numbers.")
                    .font(DS.font(.caption)).foregroundStyle(DS.Status.warn).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func connectorBinding(_ key: String) -> Binding<Bool> {
        Binding(get: { model.enabledConnectors.contains(key) },
                set: { on in if on { model.enabledConnectors.insert(key) } else { model.enabledConnectors.remove(key) } })
    }

    private var ready: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let note = model.restartNote {
                Text(note).font(DS.font(.body, weight: .medium)).foregroundStyle(DS.Status.warn)
            }
            if let d = model.doctor { readySummary(OnboardingViewModel.readySummary(d)) }
            // The fallback sign-in below also unlocks the button, and it's an object of its own to watch.
            Observing(model.claudeSignIn) { firstBriefing }
            // Scheduled runs use your Claude login. The long-lived sign-in is only a fallback: runs get no
            // claude.ai connectors with it (#894, spec §6.5).
            // Folded away: someone new to Scout who sets it up loses every connector.
            DisclosureGroup("Fallback sign-in (no connectors)") {
                VStack(alignment: .leading, spacing: 8) {
                    helpText("Most people don't need this. Scheduled runs use your Claude login. Set up the fallback only if you can't keep that login signed in.")
                    SettingsCard { ClaudeSignInPanel(service: model.claudeSignIn) }
                }
                .padding(.top, 6)
            }
            .font(DS.font(.body))
            .padding(.top, 8)
        }
        // The panel asked for this when it was always open; the briefing button still needs the answer.
        .task { if model.claudeSignIn.status == nil && model.claudeSignIn.phase == .idle { await model.claudeSignIn.refresh() } }
        .task { await model.pollSignIn() }
    }

    @ViewBuilder private var firstBriefing: some View {
        if model.briefingNeedsSignIn {
            SetupSignInRow(model: model, text: "Sign in to Claude first. Scout can't run a briefing until you do.")
        }
        Button("Run your first briefing now") { Task { await model.runFirstBriefing() } }
            .buttonStyle(.ds(model.briefingComesFirst ? .primary : .secondary))
            .keyboardShortcut(model.briefingComesFirst ? .defaultAction : nil)
            .disabled(model.busy || model.briefingNeedsSignIn)
        if let status = model.briefingStatus { Text(status).font(DS.font(.label)).foregroundStyle(DS.Status.ok) }
    }

    /// The health check in plain words; the engine's own lines sit behind
    /// Details, selectable for a bug report (audit #88).
    private func readySummary(_ summary: OnboardingViewModel.ReadySummary) -> some View {
        let color: Color = switch summary.tone { case .ok: DS.Status.ok; case .warn: DS.Status.warn; case .err: DS.Status.err }
        let symbol = switch summary.tone {
        case .ok: "checkmark.circle.fill"; case .warn: "exclamationmark.triangle.fill"; case .err: "xmark.octagon.fill"
        }
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Image(systemName: symbol).foregroundStyle(color).accessibilityHidden(true)
                Text(summary.title).font(DS.font(.body, weight: .semibold)).foregroundStyle(color)
            }
            helpText(summary.detail)
            if !summary.details.isEmpty {
                DisclosureGroup("Details") {
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(summary.details, id: \.self) { line in
                            Text(line).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .textSelection(.enabled)
                    .padding(.top, 4)
                }
                .font(DS.font(.label))
            }
        }
        .accessibilityElement(children: .contain)
    }

    private func progressList(_ steps: [InstallStep]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(steps, id: \.rawValue) { s in
                InstallStepRow(title: s.title, progress: model.progress[s])
            }
            if model.canRetry {
                // While a step can be retried, Continue is off, so Retry is
                // the one thing this screen is for. No Return: it installs.
                Button(model.retryTitle, action: retry)
                    .buttonStyle(.dsPrimary)
            }
        }
    }

    private func retry() { Task { await model.retry() } }

    private var footer: some View {
        HStack {
            if model.step != .welcome && model.step != .ready {
                Button("Back") { model.back() }.buttonStyle(.dsSecondary).disabled(model.busy)
            }
            Spacer()
            // A real primary button that looks disabled when it is (audit
            // #87). Return triggers it only where it just moves on: where
            // Continue installs the engine or creates the Scout folder, it
            // says so and takes a click, so Return in a text field can't.
            if model.step == .ready {
                Button("Open Scout") { model.finish() }
                    .buttonStyle(.ds(model.briefingComesFirst ? .secondary : .primary))
                    .keyboardShortcut(model.briefingComesFirst ? nil : .defaultAction)
            } else {
                Button(model.busy ? "Working…" : model.continueTitle) { Task { await model.continueTapped() } }
                    .buttonStyle(.dsPrimary)
                    .keyboardShortcut(model.continueTakesReturn ? .defaultAction : nil)
                    .disabled(!model.canContinue || model.busy)
            }
        }.padding(.top, 16)
    }

    // MARK: atoms

    private func bullet(_ text: String) -> some View { Text("• " + text).font(DS.font(.body)).foregroundStyle(DS.Ink.p2) }

    private func fieldLabel(_ label: String) -> some View {
        Text(label.uppercased()).font(DS.font(.caption, weight: .medium)).tracking(0.06 * DS.scaled(DS.TextStyle.caption.pointSize)).foregroundStyle(DS.Ink.p4)
            .accessibilityHidden(true)
    }

    private func helpText(_ text: String) -> some View {
        Text(text).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3).fixedSize(horizontal: false, vertical: true)
    }

    private func field(_ label: String, text: Binding<String>, placeholder: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            fieldLabel(label)
            TextField(placeholder, text: text)
                .accessibilityLabel(label)
                .dsField()
        }
    }

    private func prereqRow(_ title: String, ok: Bool, detail: String, actionTitle: String?, action: @escaping () -> Void) -> some View {
        HStack(alignment: .top, spacing: 10) {
            InstallStepStatusIcon(status: ok ? .done : .pending)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(DS.font(.body, weight: .medium)).foregroundStyle(DS.Ink.p1)
                Text(detail).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
            }
            Spacer()
            if let actionTitle {
                Button(actionTitle, action: action).buttonStyle(.ds(.secondary, size: .small))
            }
        }
    }
}

// MARK: - Install progress atoms (shared with EngineUpgradeSheet)

nonisolated extension StepStatus {
    var isFailed: Bool { if case .failed = self { return true }; return false }

    /// The word VoiceOver reads for the step's icon.
    var spokenStatus: String {
        switch self {
        case .pending: return "Not started"
        case .running: return "In progress"
        case .done: return "Done"
        case .skipped: return "Not needed"
        case .failed: return "Failed"
        }
    }
}

/// A step's state as a symbol, with a spinner while it runs, instead of the
/// old ○ ✓ ✗ text glyphs (audit #89).
struct InstallStepStatusIcon: View {
    let status: StepStatus?

    var body: some View {
        Group {
            switch status ?? .pending {
            case .running:
                ProgressView().controlSize(.small).scaleEffect(0.8)
            case .done:
                Image(systemName: "checkmark.circle.fill").foregroundStyle(DS.Status.ok)
            case .skipped:
                Image(systemName: "minus.circle").foregroundStyle(DS.Status.ok)
            case .failed:
                Image(systemName: "xmark.octagon.fill").foregroundStyle(DS.Status.err)
            case .pending:
                Image(systemName: "circle").foregroundStyle(DS.Ink.p4)
            }
        }
        .font(DS.font(.body))
        .frame(width: 16, height: 16)
        .accessibilityElement()
        .accessibilityLabel((status ?? .pending).spokenStatus)
    }
}

/// One install step: its status, its name, and its log under it.
struct InstallStepRow: View {
    let title: String
    let progress: InstallProgress?

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            InstallStepStatusIcon(status: progress?.status)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(DS.font(.body, weight: .medium)).foregroundStyle(DS.Ink.p1)
                if let log = progress?.log, !log.isEmpty {
                    InstallStepLog(log: log, failed: progress?.status.isFailed == true)
                }
            }
        }
        // Spelled out rather than taken from the combined texts: on macOS 27
        // selectable text (the log) adds nothing to a combined label, so a
        // failed step would read "Failed, <step>" without its log (#1024).
        .accessibilityElement(children: .combine)
        .accessibilityLabel(Self.accessibilityLabel(title: title, status: progress?.status, log: progress?.log))
    }

    /// What VoiceOver reads for a step: its status, its name, then its log
    /// as it shows, in the order a combined row read them on macOS 26.
    nonisolated static func accessibilityLabel(title: String, status: StepStatus?, log: String?) -> String {
        var parts = [(status ?? .pending).spokenStatus, title]
        if let log, !log.isEmpty { parts.append(log) }
        return parts.joined(separator: ", ")
    }
}

/// A step's log: three lines while it runs, all of it (selectable, with
/// Copy) once it failed, since that's when someone needs to read it.
struct InstallStepLog: View {
    let log: String
    let failed: Bool
    @State private var copied = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(log).font(DS.font(.caption, .mono)).foregroundStyle(failed ? DS.Status.err : DS.Ink.p3)
                .lineLimit(failed ? nil : 3)
                .fixedSize(horizontal: false, vertical: failed)
                .textSelection(.enabled)
            if failed {
                Button(copied ? "Copied" : "Copy details") {
                    let pb = NSPasteboard.general
                    pb.clearContents()
                    pb.setString(log, forType: .string)
                    copied = true
                }
                .buttonStyle(.ds(.link, size: .small))
            }
        }
    }
}
