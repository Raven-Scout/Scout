import AppKit
import Combine
import Foundation

/// The latest progress per step for one installer run. The installer reports
/// from its own actor; the model reads this back on the main actor, both live
/// (via a hop per report) and once, synchronously, when the run returns — so
/// `progress` and `lastError` never depend on whether those hops have run yet.
/// Shared with `AppState`'s engine upgrade, which settles the same way.
nonisolated final class InstallProgressLedger: @unchecked Sendable {
    private let lock = NSLock()
    private var latest: [InstallStep: InstallProgress] = [:]
    func record(_ p: InstallProgress) { lock.withLock { latest[p.step] = p } }
    func latest(_ step: InstallStep) -> InstallProgress? { lock.withLock { latest[step] } }
    var snapshot: [InstallStep: InstallProgress] { lock.withLock { latest } }
}

/// One record of `scoutctl schedule list --json` — only the two fields the
/// first-briefing button needs (`plugin/engine/scout/cli.py`,
/// `cli_schedule_list`).
private nonisolated struct ScheduleSlotSummary: Decodable, Sendable {
    let key: String
    let type: String?
}

/// State machine behind OnboardingView (spec §5): prerequisites → engine
/// (ensureUv, unpack, venv, register with Claude Code) → first look (optional,
/// new Scout folders only) → identity → connectors → vault (`bootstrap auto` + verify; the engine writes the
/// pointer with `managed_by: scout-app`) → ready. Process work runs through
/// the injected runner and the installer actor; every mutation lands here on
/// the main actor.
@MainActor
final class OnboardingViewModel: ObservableObject {
    enum Step: Int, CaseIterable {
        case welcome, prerequisites, engine, firstLook, identity, connectors, vault, ready

        /// The step's name in the step indicator ("Step 3 of 8 · Install the engine").
        var title: String {
            switch self {
            case .welcome: return "Welcome"
            case .prerequisites: return "Check this Mac"
            case .engine: return "Install the engine"
            case .firstLook: return "A first look"
            case .identity: return "About you"
            case .connectors: return "Connectors"
            case .vault: return "Create your Scout folder"
            case .ready: return "Done"
            }
        }
    }

    @Published var step: Step
    @Published var vaultPath: String
    @Published var prerequisites: Prerequisites?
    @Published var progress: [InstallStep: InstallProgress] = [:]
    @Published var identity: BootstrapInput
    @Published var detections: [String: ConnectorDetection] = [:]
    @Published var enabledConnectors: Set<String> = []
    /// Optional "Daily budget (USD)" (Ruling 44). Empty leaves the engine's
    /// default; otherwise it must be a positive decimal and is applied with
    /// `scoutctl budget set --daily-usd` once the vault exists.
    @Published var dailyBudget = ""
    @Published var lastError: String?
    @Published var busy = false
    @Published var doctor: DoctorReport?
    /// Confirmation after "Run your first briefing now" started a session.
    @Published var briefingStatus: String?

    enum FirstLookActivity { case idle, looking, asking }
    /// The tick that lets Scout read this Mac. Nothing is read without it.
    @Published private(set) var firstLookAllowed = FirstLook.readingTickedByDefault
    @Published private(set) var firstLook: FirstLook?
    @Published private(set) var firstLookActivity = FirstLookActivity.idle
    @Published private(set) var firstLookProblem: String?
    /// Whether "Send these to Claude" was ever pressed. A try that failed may still have sent
    /// them, so nothing takes this back.
    @Published private(set) var askedClaudeForBriefing = false
    @Published private var keepsFirstLookChoice: Bool?
    /// "Start my Scout folder with this list": the vault step puts it there first. Scout's runs
    /// send that folder to Claude, so it starts ticked only for a list Claude already wrote from.
    var keepsFirstLook: Bool {
        get { keepsFirstLookChoice ?? (firstLook?.briefing != nil) }
        set { keepsFirstLookChoice = newValue }
    }
    /// Whether this flow has the step. Settled when Welcome is left, not read
    /// from the disk later: creating the Scout folder must not change the count.
    @Published private(set) var offersFirstLook = false
    private var firstLookGeneration = 0
    /// The folder the look already went into, so a Retry doesn't call the engine's "already there" a problem.
    private var firstLookKeptIn: URL?

    /// How often the prerequisites screen re-checks while something on it is
    /// missing, and the later steps re-check a sign-in. Settable so tests poll in milliseconds.
    var prerequisitePollInterval: Duration = .seconds(3)

    let engineState: EngineState
    let layout: EngineLayout
    let release: EngineRelease?
    /// The vault the running app's services were wired to at launch (C8
    /// passes it). When onboarding picks a different one, Ready says to restart.
    let appVault: URL?
    private let runner: any ProcessRunner
    private let checker: PrerequisiteChecker
    /// Async so the app's factory can resolve the `claude` binary off the
    /// main thread (its login-shell fallback can take a full shell startup).
    /// nil when this build carries no engine or Claude Code can't be found.
    private let makeInstaller: (@escaping @Sendable (InstallProgress) -> Void) async -> EngineInstaller?
    private let handoff: @MainActor (String) throws -> Void
    private let openURL: @MainActor (URL) -> Void
    private let onFinished: () -> Void

    /// True once `start()` has finished its first check. Welcome's Continue
    /// waits for it, so a click during the check can't race `start()`
    /// (Ruling 66).
    @Published private(set) var didStart = false

    private var started = false
    private var finishing = false
    private var pollGeneration = 0
    private var signInPollGeneration = 0
    /// "Connect your tools" opened the browser; the next time Scout comes to the front, look again.
    private(set) var awaitingConnectorReturn = false
    private var installGeneration = 0
    /// The installer run whose live progress hops may still land; nil once
    /// that run has settled, so a hop that arrives late is dropped.
    private var liveGeneration: Int?

    /// Where the "About you" name is kept as the comment byline (Settings ▸
    /// General ▸ Your name, UI audit #85). Nil writes nothing (tests).
    private let authorDefaults: UserDefaults?
    private let signInLauncher: any LineProcessLaunching

    /// Why Continue is off on "About you", or nil when nothing is missing.
    var identityHint: String? {
        guard step == .identity, !canContinue, dailyBudgetIsValid else { return nil }
        return "Enter your name and a full email address to continue."
    }

    static let briefingSlotType = "briefing"   // `SlotType.BRIEFING` in plugin/engine/scout/schedule.py

    init(engineState: EngineState, layout: EngineLayout, release: EngineRelease?, runner: any ProcessRunner,
         prerequisites: PrerequisiteChecker,
         makeInstaller: @escaping (@escaping @Sendable (InstallProgress) -> Void) async -> EngineInstaller?,
         handoff: @escaping @MainActor (String) throws -> Void = { try TerminalHandoff.run($0) },
         openURL: @escaping @MainActor (URL) -> Void = { _ = NSWorkspace.shared.open($0) },
         appVault: URL? = nil,
         authorDefaults: UserDefaults? = nil,
         signInLauncher: any LineProcessLaunching = SystemLineProcessLauncher(),
         onFinished: @escaping () -> Void) {
        self.engineState = engineState; self.layout = layout; self.release = release; self.runner = runner
        self.checker = prerequisites; self.makeInstaller = makeInstaller; self.handoff = handoff; self.openURL = openURL
        self.appVault = appVault; self.authorDefaults = authorDefaults; self.onFinished = onFinished
        self.signInLauncher = signInLauncher
        let vault = engineState.install?.vault ?? layout.home.appending(path: "Scout")
        self.vaultPath = vault.path
        self.identity = Self.prefilledIdentity(gitName: nil, gitEmail: nil, vault: vault)
        self.step = .welcome
        self.offersFirstLook = shouldOfferFirstLook
    }

    // MARK: derived

    /// `vaultPath` with a leading `~` expanded against the layout's home (not
    /// the process's), so tests stay inside their temp home.
    var vaultURL: URL {
        let trimmed = vaultPath.trimmingCharacters(in: .whitespaces)
        if trimmed == "~" { return layout.home }
        if trimmed.hasPrefix("~/") { return layout.home.appending(path: String(trimmed.dropFirst(2))) }
        return URL(fileURLWithPath: trimmed)
    }

    var claudePath: URL? { if case .installed(let p, _)? = prerequisites?.claude { return p }; return nil }

    /// Signing in to Claude in the browser once the engine is installed, and the fallback sign-in for scheduled
    /// runs on the Ready step (#894), both through the engine this flow set up.
    private(set) lazy var claudeSignIn = ClaudeSignInService(
        runner: runner, launcher: signInLauncher, environment: [:],
        scoutctl: { [weak self] in self?.engineScoutctl },
        claudePath: { [weak self] in self?.claudePath?.path })

    /// The optional weekly usage count, offered once on the Ready step. Off unless the owner turns it on there.
    private(set) lazy var usageCount = UsageCountService(
        runner: runner, environment: [:], scoutctl: { [weak self] in self?.engineScoutctl })

    /// The engine this onboarding drives: an external engine's own scoutctl,
    /// else the managed venv for the bundled version, else whatever the
    /// located install names.
    var engineScoutctl: URL? {
        if case .external(let install, _) = engineState { return install.scoutctl }
        return release.map { layout.scoutctl(version: $0.engine.version) } ?? engineState.scoutctl
    }

    var canContinue: Bool {
        switch step {
        case .welcome: return didStart && vaultFolderProblem == nil
        case .prerequisites: return prerequisites?.canSetUp == true
        case .engine: return [.unpackEngine, .buildVenv, .registerWithClaudeCode].allSatisfy { isDone($0) }
        case .identity:
            return !identity.userName.trimmingCharacters(in: .whitespaces).isEmpty && identity.userEmail.contains("@")
                && dailyBudgetIsValid && maxBudgetIsValid
        case .firstLook, .connectors: return true
        case .vault: return isDone(.bootstrapVault)
        case .ready: return true
        }
    }

    /// The steps of this flow, in order.
    var steps: [Step] { Step.allCases.filter { $0 != .firstLook || offersFirstLook } }

    /// 1-based position of the current step, for "Step N of M".
    var stepNumber: Int { (steps.firstIndex(of: step) ?? 0) + 1 }

    private func step(offset: Int) -> Step? {
        guard let i = steps.firstIndex(of: step), steps.indices.contains(i + offset) else { return nil }
        return steps[i + offset]
    }

    /// Every connector the user can toggle: what detection reported plus the
    /// shipped registry, so a failed detection still leaves them pickable.
    /// A tool set up elsewhere (GitHub, Telegram) is left out once detection
    /// has said it doesn't work here, unless the user has already ticked it.
    var connectorKeys: [String] {
        Set(detections.keys).union(ConnectorDetection.displayNames.keys)
            .filter { !isHiddenConnector($0) }
            .sorted { (ConnectorDetection.displayNames[$0] ?? $0) < (ConnectorDetection.displayNames[$1] ?? $1) }
    }

    private func isHiddenConnector(_ key: String) -> Bool {
        guard ConnectorDetection.setUpElsewhere.contains(key), !detections.isEmpty, !enabledConnectors.contains(key) else { return false }
        return detections[key]?.status != .connected
    }

    /// Whether to say how GitHub gets on the list.
    var hidesGitHub: Bool { isHiddenConnector("github") }

    /// A Slack member ID is a `U` or `W` and then capitals and digits. A hint, never a gate.
    static func looksLikeSlackMemberID(_ text: String) -> Bool {
        let t = text.trimmingCharacters(in: .whitespaces)
        guard t.count >= 7, let first = t.first, first == "U" || first == "W" else { return false }
        return t.allSatisfy { $0.isASCII && ($0.isUppercase || $0.isNumber) }
    }

    /// Why this folder can't be the Scout folder, in words the user can act on; nil when it can.
    var vaultFolderProblem: String? {
        guard vaultPathIsValid else { return "Use a full path that starts with / or ~, such as ~/Scout." }
        // A folder Scout already uses stays usable: repairing it must not strand the notes in it.
        if let current = engineState.install?.vault, Self.samePath(current, vaultURL) { return nil }
        guard let name = Self.protectedFolder(containing: vaultURL, home: layout.home) else { return nil }
        return "macOS can stop Scout's scheduled runs from reading files in your \(name) folder. Pick a folder outside it, such as ~/Scout."
    }

    /// The home folders macOS keeps background programs out of. The engine's health check knows the same
    /// three (`_MACOS_TCC_PROTECTED_DIRS` in `bootstrap_doctor.py`).
    static let protectedFolders = ["Documents", "Desktop", "Downloads"]

    /// Compared without case, as the Mac's file system does, and with links followed.
    static func protectedFolder(containing url: URL, home: URL) -> String? {
        protectedFolders.first { name in
            let folder = canonicalPath(home.appending(path: name)), path = canonicalPath(url)
            return path == folder || path.hasPrefix(folder + "/")
        }
    }

    private static func samePath(_ a: URL, _ b: URL) -> Bool { canonicalPath(a) == canonicalPath(b) }
    private static func canonicalPath(_ url: URL) -> String {
        url.standardizedFileURL.resolvingSymlinksInPath().path.lowercased()
    }

    /// The vault must be absolute or `~`-prefixed: a relative path would
    /// resolve against whatever the app's working directory happens to be.
    var vaultPathIsValid: Bool { Self.isAcceptableVaultPath(vaultPath) }

    static func isAcceptableVaultPath(_ path: String) -> Bool {
        let t = path.trimmingCharacters(in: .whitespaces)
        return t.hasPrefix("/") || t == "~" || t.hasPrefix("~/")
    }

    /// The install steps of the current step, when it has any.
    private var installSteps: [InstallStep]? {
        switch step {
        case .engine: return [.ensureUv, .unpackEngine, .buildVenv, .registerWithClaudeCode]
        case .vault: return [.bootstrapVault, .verify]
        default: return nil
        }
    }

    /// Offer Install/Retry on Engine and Vault while that step is unfinished
    /// and nothing is running. This covers a failed run and also an Engine
    /// step reached by Back from Identity (onboarding that started at
    /// Identity never ran the install here). A daily-budget warning after a
    /// successful bootstrap leaves Vault finished, so it never offers to
    /// re-run setup.
    var canRetry: Bool { installSteps != nil && !busy && !canContinue }

    /// "Install" when this step's install has never run, else "Retry".
    var retryTitle: String {
        let attempted = lastError != nil || (installSteps ?? []).contains { progress[$0] != nil }
        return attempted ? "Retry" : "Install"
    }

    func retry() async {
        guard canRetry else { return }
        lastError = nil
        switch step {
        case .engine: await installEngine()
        case .vault: await createVault()
        default: break
        }
    }

    var dailyBudgetIsValid: Bool {
        dailyBudget.trimmingCharacters(in: .whitespaces).isEmpty || Self.parseDailyBudget(dailyBudget) != nil
    }

    /// The engine refuses to create the Scout folder with a run limit that isn't a plain number ("5,00", "$5").
    /// Empty is its default.
    var maxBudgetIsValid: Bool {
        identity.maxBudget.trimmingCharacters(in: .whitespaces).isEmpty || Self.parseDailyBudget(identity.maxBudget) != nil
    }

    var needsPrerequisitePolling: Bool {
        guard let p = prerequisites else { return true }
        return !p.canSetUp || p.auth != .signedIn
    }

    var restartNote: String? { appVault.flatMap { Self.restartNote(chosenVault: vaultURL, appVault: $0) } }

    /// A broken engine runs this same flow to repair it, so it says so
    /// instead of greeting the user as if Scout were new (audit #89).
    var isRepair: Bool {
        if case .broken = engineState { return true }
        return false
    }

    var flowTitle: String { isRepair ? "Repair Scout" : "Set up Scout" }

    /// Continue's label. Where moving on changes the Mac (Check this Mac →
    /// installs the engine, Connectors → creates the Scout folder and its
    /// scheduled runs), the button names that instead of "Continue".
    var continueTitle: String { Self.continueTitle(for: step) }

    static func continueTitle(for step: Step) -> String {
        switch step {
        case .prerequisites: return "Install engine"
        case .connectors: return "Create Scout folder"
        default: return "Continue"
        }
    }

    /// Whether Return may trigger Continue. Not on the steps whose Continue
    /// installs or creates something, nor while Retry is offered: those take
    /// a click, so Return in a text field can't set up the Mac by accident.
    var continueTakesReturn: Bool { Self.continueTitle(for: step) == "Continue" && !canRetry }

    /// Set the Scout folder from a folder the user picked, written with `~`
    /// when it's inside the home folder, as the field's placeholder is.
    func chooseVault(_ url: URL) {
        vaultPath = Self.displayPath(url, home: layout.home)
    }

    static func displayPath(_ url: URL, home: URL) -> String {
        let path = url.standardizedFileURL.path, homePath = home.standardizedFileURL.path
        if path == homePath { return "~" }
        if path.hasPrefix(homePath + "/") { return "~" + path.dropFirst(homePath.count) }
        return path
    }

    /// The time zones the Identity step offers, with the current value kept
    /// even when the system doesn't list it (an older or hand-typed name).
    static func timezoneChoices(including current: String) -> [String] {
        var ids = TimeZone.knownTimeZoneIdentifiers
        if !current.isEmpty, !ids.contains(current) { ids.append(current) }
        return ids.sorted()
    }

    /// What the Ready step says about the doctor's check, in plain words
    /// (audit #88): no "green/yellow/red", and the engine's own lines only
    /// behind Details.
    struct ReadySummary: Equatable {
        enum Tone: Equatable { case ok, warn, err }
        let title: String
        let detail: String
        let tone: Tone
        /// The doctor's own lines, for the Details disclosure.
        let details: [String]
    }

    static func readySummary(_ d: DoctorReport) -> ReadySummary {
        // Lines run health already reports (spec §4.6.1) are said once, as the finding.
        let lines = d.openErrors + d.openWarnings
        switch d.severity {
        case .green:
            return ReadySummary(title: "Everything checks out", detail: "Scout's health check found nothing to fix.",
                                tone: .ok, details: lines)
        case .yellow:
            let n = d.openWarnings.count
            // A warning-level check with no warning lines (an older engine,
            // or lines it didn't name): don't print "0 things".
            guard n > 0 else {
                return ReadySummary(title: "Ready, with something to look at later",
                                    detail: "Nothing stops Scout from running. Settings ▸ Engine has the details.",
                                    tone: .warn, details: lines)
            }
            let things = n == 1 ? "1 thing" : "\(n) things"
            return ReadySummary(title: "Ready, with \(things) to look at later",
                                detail: "Nothing stops Scout from running. Settings ▸ Engine lists them.",
                                tone: .warn, details: lines)
        case .red:
            return ReadySummary(title: "Something needs attention before the first run",
                                detail: "Scout is installed, but its health check found a problem. Settings ▸ Engine has the details and a Repair button.",
                                tone: .err, details: lines)
        }
    }

    /// True once this flow has changed the machine in a way the user should
    /// see through to "Open Scout" — an install is running, the vault was
    /// just created, or Ready is showing. The window keeps the flow up while
    /// this holds, even after the engine stops gating the tabs (C8).
    var holdsWindow: Bool { busy || step == .ready || (step == .vault && isDone(.bootstrapVault)) }

    private func isDone(_ s: InstallStep) -> Bool {
        switch progress[s]?.status { case .done?, .skipped?: return true; default: return false }
    }

    /// Where a flow starts. A managed engine whose vault isn't set up skips
    /// to Identity only when it IS the bundled version: the vault step runs
    /// the bundled version's scoutctl, so an older (or newer) install goes
    /// through the Engine step first (Ruling 69 I5).
    static func initialStep(engineState: EngineState, prerequisites: Prerequisites, bundledVersion: String? = nil) -> Step {
        switch engineState {
        case .managed(_, vaultBootstrapped: true), .external: return .ready
        case .managed(let install, vaultBootstrapped: false):
            guard prerequisites.canSetUp else { return .prerequisites }
            if let bundledVersion, install.version != bundledVersion { return .engine }
            return .identity
        case .notInstalled, .broken: return .welcome
        }
    }

    static func prefilledIdentity(gitName: String?, gitEmail: String?, vault: URL) -> BootstrapInput {
        BootstrapInput(vault: vault, userName: gitName ?? "", userEmail: gitEmail ?? "", timezone: TimeZone.current.identifier)
    }

    /// A positive plain decimal ("20", "12.50", ".5"), trimmed; nil for
    /// empty, zero, negative, exponent or anything else.
    static func parseDailyBudget(_ text: String) -> String? {
        let t = text.trimmingCharacters(in: .whitespaces)
        guard !t.isEmpty,
              t.allSatisfy({ $0.isASCII && ($0.isNumber || $0 == ".") }),
              t.filter({ $0 == "." }).count <= 1,
              let value = Double(t), value.isFinite, value > 0 else { return nil }
        return t
    }

    /// Ruling 46: services were wired to `appVault` at launch, so a different
    /// vault chosen here only takes effect after a restart.
    static func restartNote(chosenVault: URL, appVault: URL) -> String? {
        let chosen = chosenVault.standardizedFileURL.path
        return chosen == appVault.standardizedFileURL.path ? nil : "Restart Scout to open \(chosen)"
    }

    // MARK: flow

    /// Runs once per model (the view's `.task` may fire again on re-appear).
    /// The jump to `initialStep` only happens if the user is still on the
    /// step `start()` began from. Welcome's Continue is also disabled until
    /// this finishes. Two independent guards (Ruling 66), so the 1–3 s check
    /// can never snap a user who has moved on back to an earlier step.
    func start() async {
        guard !started else { return }
        started = true
        let entryStep = step
        let checked = await checker.check()
        prerequisites = checked
        let git = await gitIdentity()
        if identity.userName.isEmpty, let name = git.name { identity.userName = name }
        if identity.userEmail.isEmpty, let email = git.email { identity.userEmail = email }
        identity.vault = vaultURL
        var landedOnEngine = false
        if step == entryStep {
            step = Self.initialStep(engineState: engineState, prerequisites: checked, bundledVersion: release?.engine.version)
            landedOnEngine = step == .engine
        }
        didStart = true
        if step == .ready { await refreshDoctor() }
        // Landing on Engine starts the install, as Continue into it does.
        if landedOnEngine { await installEngine() }
    }

    func continueTapped() async {
        guard canContinue, !busy else { return }
        if step == .welcome { offersFirstLook = shouldOfferFirstLook }
        guard let next = step(offset: 1) else { return }
        lastError = nil
        identity.vault = vaultURL
        step = next
        switch next {
        case .prerequisites: await recheckPrerequisites()
        case .engine: await installEngine()
        case .connectors: await detectConnectors()
        case .vault: await createVault()
        case .ready: await refreshDoctor()
        case .welcome, .firstLook, .identity: break
        }
    }

    func back() {
        guard let prev = step(offset: -1) else { return }
        lastError = nil
        step = prev
    }

    /// Left untouched, the usage count's switch is a no. It's stored before the app opens, so Today doesn't ask again.
    func finish() {
        guard usageCount.status?.mayAsk == true else { return onFinished() }
        guard !finishing else { return }
        finishing = true
        Task {
            await usageCount.set(false)
            onFinished()
        }
    }

    static let changeVaultHint = "To use a different folder, choose Change… beside the Scout folder (it goes back to the first step, where you pick the folder)."

    /// The Vault step shows the chosen folder with a Change… button while
    /// the vault isn't created yet and nothing runs.
    var canChangeVault: Bool { step == .vault && !busy && !isDone(.bootstrapVault) }

    /// Change…: back to Welcome, where the vault folder is picked. Forgets
    /// the failed vault attempt so the Vault step starts clean next time.
    func changeVault() {
        guard canChangeVault else { return }
        lastError = nil
        progress[.bootstrapVault] = nil
        progress[.verify] = nil
        step = .welcome
    }

    // MARK: prerequisites

    func recheckPrerequisites() async { prerequisites = await checker.check() }

    /// Re-checks every `prerequisitePollInterval` while Claude Code or git is
    /// missing, or Claude Code is signed out, and this is still the prerequisites step. A newer call
    /// supersedes an older one (the view re-appearing), so loops never stack;
    /// cancellation (the view leaving) ends it at the next sleep.
    func pollPrerequisites() async {
        pollGeneration += 1
        let generation = pollGeneration
        while generation == pollGeneration, step == .prerequisites, needsPrerequisitePolling, !Task.isCancelled {
            do { try await Task.sleep(for: prerequisitePollInterval) } catch { return }
            guard generation == pollGeneration, step == .prerequisites else { return }
            await recheckPrerequisites()
        }
    }

    /// On the first look, Connectors and Ready, notices when someone who was signed out has
    /// signed in, so nothing there needs a "Re-check". Connectors then looks
    /// again, because a signed-out Claude Code lists no tools. A newer call
    /// supersedes an older one, as in `pollPrerequisites`.
    func pollSignIn() async {
        signInPollGeneration += 1
        let generation = signInPollGeneration, startedOn = step
        guard [.firstLook, .connectors, .ready].contains(startedOn), isSignedOut else { return }
        while isSignedOut {
            do { try await Task.sleep(for: prerequisitePollInterval) } catch { return }
            guard generation == signInPollGeneration, step == startedOn else { return }
            await recheckPrerequisites()
        }
        guard startedOn == .connectors else { return }
        while busy {
            do { try await Task.sleep(for: prerequisitePollInterval) } catch { return }
        }
        guard generation == signInPollGeneration, step == .connectors else { return }
        await detectConnectors()
    }

    /// Claude Code said so. An answer Scout couldn't read isn't "signed out".
    var isSignedOut: Bool { prerequisites?.auth == .signedOut }

    func installClaudeCode() { runHandoff(ClaudeCodeCLI.installCommand) }

    /// In Terminal: the only way before the engine is installed, and the way out when the browser sign-in fails.
    func signIn() {
        guard let claudePath else { return }
        runHandoff(ClaudeCodeCLI.loginCommand(claude: claudePath))
    }

    /// Signs in with only a browser window, as Settings does. The engine does it, so without one this is `signIn`.
    /// Afterwards Claude Code itself is asked, whatever the sign-in reported.
    func signInWithBrowser() async {
        guard claudePath != nil else { return }
        guard engineScoutctl != nil else { return signIn() }
        await claudeSignIn.signIn(.login)
        await recheckPrerequisites()
    }

    /// Apple's own installer dialog; the user re-checks once it finishes.
    func installCommandLineTools() async {
        _ = try? await runner.run(executable: URL(fileURLWithPath: "/usr/bin/xcode-select"), arguments: ["--install"], environment: [:], workingDirectory: nil)
    }

    private func runHandoff(_ command: String) {
        do { try handoff(command) } catch { lastError = Self.handoffFailure(command, reason: error.localizedDescription) }
    }

    /// Someone who chose Don't Allow when macOS asked about Terminal can still finish: the button's command, to
    /// paste by hand (the getting-started guide gives the same way out).
    static func handoffFailure(_ command: String, reason: String) -> String {
        """
        Scout couldn't open Terminal: \(reason)
        You can also do this step yourself. Open the Terminal app (press ⌘ and Space, type Terminal, press Return), paste this line and press Return:
        \(command)
        """
    }

    // MARK: engine

    func installEngine() async {
        busy = true
        defer { busy = false }
        await runInstaller(steps: [.ensureUv, .unpackEngine, .buildVenv, .registerWithClaudeCode], mode: .upgrade(vault: vaultURL))
    }

    func createVault() async {
        busy = true
        defer { busy = false }
        identity.vault = vaultURL
        identity.connectors = enabledConnectors
        let budget = Self.parseDailyBudget(dailyBudget)
        let notKept = await keepFirstLook()
        await runInstaller(steps: [.bootstrapVault, .verify], mode: .install(identity))
        // A refused vault (e.g. "it already has other files in it") is fixed
        // by picking another folder, which lives on the first step — say so
        // here, where the error shows (final review minor).
        if case .failed? = progress[.bootstrapVault]?.status {
            appendError(Self.changeVaultHint)
            // `try` marks the folder before it writes anything else, so this also covers a half-written list.
            if FileManager.default.fileExists(atPath: vaultURL.appending(path: ".scout-try.json").path) {
                appendError("Your first look is already saved in \(vaultURL.path). It stays there if you pick another folder, so delete it yourself if you don't want it.")
            }
        }
        // Ruling 44: the daily budget lives in the vault's config, so it is
        // only written once bootstrap created the vault. Its failure is
        // reported but never fails setup.
        if let budget, isDone(.bootstrapVault) { await setDailyBudget(budget) }
        if let notKept, isDone(.bootstrapVault) { appendError(notKept) }
        // The name from "About you" signs the owner's comments, so they
        // aren't signed "user" (UI audit #85). Never over a name set in Settings.
        if isDone(.bootstrapVault), let authorDefaults {
            CommentAuthor.adoptOnboardingName(identity.userName, into: authorDefaults)
        }
    }

    @discardableResult
    private func runInstaller(steps: [InstallStep], mode: InstallMode) async -> Bool {
        lastError = nil
        installGeneration += 1
        let generation = installGeneration
        liveGeneration = generation
        let ledger = InstallProgressLedger()
        let installer = await makeInstaller { [weak self] p in
            ledger.record(p)
            guard let model = self else { return }
            Task { @MainActor in model.applyLiveProgress(ledger, step: p.step, generation: generation) }
        }
        guard let installer else {
            lastError = release == nil
                ? "This build of Scout carries no engine (Debug build without a bundled tarball)."
                : "Claude Code wasn't found, so the engine can't be installed. Choose Back to go to Check this Mac, install it there, then come back and choose Retry."
            return false
        }
        for s in steps { progress[s] = nil }
        let ok = await installer.run(steps: steps, mode: mode)
        // Settle from the ledger: the live hops above may not have run yet.
        // From here on this run's hops are dropped, so a late one can never
        // overwrite the settled state.
        if liveGeneration == generation { liveGeneration = nil }
        let final = ledger.snapshot
        for (s, p) in final { progress[s] = p }
        if !ok {
            let failed = steps.compactMap { final[$0] }.first { if case .failed = $0.status { return true }; return false }
            lastError = failed?.log ?? "Setup stopped before it finished."
        }
        return ok
    }

    private func applyLiveProgress(_ ledger: InstallProgressLedger, step: InstallStep, generation: Int) {
        guard generation == liveGeneration, let latest = ledger.latest(step) else { return }
        progress[step] = latest
    }

    private func setDailyBudget(_ value: String) async {
        guard let scoutctl = engineScoutctl else { return }
        let failure: String?
        do {
            let r = try await runner.run(executable: scoutctl, arguments: ["budget", "set", "--daily-usd", value, "--json"],
                                         environment: ["SCOUT_DATA_DIR": vaultURL.path], workingDirectory: nil)
            failure = r.exitCode == 0 ? nil : Self.oneLine(r.stderr.isEmpty ? r.stdout : r.stderr)
        } catch {
            failure = error.localizedDescription
        }
        guard let failure else { return }
        appendError("Could not set the daily budget to $\(value): \(failure). Setup is otherwise complete. You can set it later in Settings ▸ Runs.")
    }

    // MARK: first look

    /// Only a new Scout folder gets the step: a repair, or a folder that has
    /// Scout in it, already knows more than a first look would show.
    private var shouldOfferFirstLook: Bool {
        guard FirstLook.offeredInSetup, !isRepair else { return false }
        return !FileManager.default.fileExists(atPath: vaultURL.appending(path: "scout-config.yaml").path)
    }

    /// Taking the tick away also forgets what was found, and drops an answer still on its way.
    func allowFirstLook(_ allowed: Bool) {
        firstLookAllowed = allowed
        guard !allowed else { return }
        firstLookGeneration += 1
        firstLook = nil
        firstLookProblem = nil
        firstLookActivity = .idle
        keepsFirstLookChoice = nil
    }

    var canRunFirstLook: Bool { firstLookAllowed && firstLookActivity == .idle }

    /// Reads this Mac and ranks what it finds. The dry run neither calls Claude nor writes anything.
    func runFirstLook() async {
        guard canRunFirstLook else { return }
        let answer = await firstLookAnswer(.looking, arguments: ["--dry-run"], from: nil)
        guard let answer else { return }
        switch answer {
        case .success(let look): firstLook = look
        case .failure(let problem): firstLookProblem = "Scout couldn't look at this Mac: \(problem.text). You can carry on without it."
        }
    }

    var canAskClaudeForBriefing: Bool {
        firstLookAllowed && firstLookActivity == .idle && !isSignedOut && claudePath != nil
            && firstLook?.briefing == nil && firstLook?.snippets.isEmpty == false
    }

    /// The button is the user's yes, and it is for the snippets on screen: the
    /// engine sends those from the saved look and doesn't read the Mac again.
    func askClaudeForBriefing() async {
        guard canAskClaudeForBriefing, let shown = firstLook, let claudePath else { return }
        askedClaudeForBriefing = true
        let answer = await firstLookAnswer(.asking, arguments: ["--no-write", "--claude-bin", claudePath.path], from: shown)
        guard let answer else { return }
        switch answer {
        case .success(var look) where look.briefing != nil:
            look.snippets = shown.snippets
            firstLook = look
        case .success(let look):
            firstLookProblem = "Claude couldn't write it: \(look.claudeSkipped ?? "no reason given"). Your list is still here."
        case .failure(let problem):
            firstLookProblem = "Claude couldn't write it: \(problem.text). Your list is still here."
        }
    }

    /// Puts the look in the folder before setup finishes it; the engine keeps
    /// those files. Returns what to say when it couldn't, which never stops setup.
    private func keepFirstLook() async -> String? {
        let vault = vaultURL
        guard keepsFirstLook, firstLookAllowed, let look = firstLook, !look.top.isEmpty, firstLookKeptIn != vault else { return nil }
        // `--local-only`: keeping the list is not a yes to sending it. A briefing Claude wrote is in the look already.
        switch await runTry(["--local-only"], from: look) {
        case .success(let kept) where kept.writeError == nil && kept.writeRefused == nil:
            firstLookKeptIn = vault
            return nil
        case .success(let kept) where kept.writeRefused == "installed":
            return "Your first look wasn't added, because that folder already has Scout in it."
        case .success(let kept):
            return "Your first look wasn't added to the Scout folder: \(kept.writeError ?? "the folder isn't empty"). Setup is otherwise complete."
        case .failure(let problem):
            return "Your first look wasn't added to the Scout folder: \(problem.text). Setup is otherwise complete."
        }
    }

    private struct FirstLookFailure: Error { let text: String }

    /// nil when the tick was taken away while it ran.
    private func firstLookAnswer(_ activity: FirstLookActivity, arguments: [String], from look: FirstLook?) async -> Result<FirstLook, FirstLookFailure>? {
        firstLookGeneration += 1
        let generation = firstLookGeneration
        firstLookActivity = activity
        firstLookProblem = nil
        let answer = await runTry(arguments, from: look)
        guard generation == firstLookGeneration else { return nil }
        firstLookActivity = .idle
        return answer
    }

    /// `scoutctl try --json`. A saved look goes in a file only this user can read, gone once the call returns.
    private func runTry(_ arguments: [String], from look: FirstLook?) async -> Result<FirstLook, FirstLookFailure> {
        guard let scoutctl = engineScoutctl else { return .failure(FirstLookFailure(text: "the engine isn't installed")) }
        var arguments = ["try", "--json", "--vault", vaultURL.path] + arguments
        var file: URL?
        defer { if let file { try? FileManager.default.removeItem(at: file) } }
        if let look {
            let url = FileManager.default.temporaryDirectory.appending(path: "scout-first-look-\(UUID().uuidString).json")
            file = url
            guard let saved = look.saved,
                  FileManager.default.createFile(atPath: url.path, contents: saved, attributes: [.posixPermissions: 0o600]) else {
                return .failure(FirstLookFailure(text: "couldn't save the list for the engine"))
            }
            arguments += ["--look", url.path]
        }
        do {
            let r = try await runner.run(executable: scoutctl, arguments: arguments,
                                         environment: ["SCOUT_DATA_DIR": vaultURL.path], workingDirectory: nil)
            if let parsed = FirstLook.parse(r.stdout) { return .success(parsed) }
            return .failure(FirstLookFailure(text: Self.oneLine(r.stderr.isEmpty ? r.stdout : r.stderr)))
        } catch {
            return .failure(FirstLookFailure(text: error.localizedDescription))
        }
    }

    // MARK: connectors

    func openConnectorsPage() {
        awaitingConnectorReturn = true
        openURL(ConnectorDetection.connectorsPage)
    }

    /// Back from the browser after "Connect your tools": look again, once.
    func appBecameActive() async {
        guard awaitingConnectorReturn, step == .connectors, !busy else { return }
        awaitingConnectorReturn = false
        await detectConnectors()
    }

    /// Ticks each tool the first time it is seen connected. Looking again never
    /// undoes a choice the user made since.
    func detectConnectors() async {
        guard let scoutctl = engineScoutctl, let claudePath else {
            lastError = "Scout can't check your tools until its engine and Claude Code are installed. You can still tick them yourself."
            return
        }
        busy = true
        defer { busy = false }
        guard let result = try? await runner.run(executable: scoutctl, arguments: ["connectors", "detect", "--json", "--claude-bin", claudePath.path],
                                                 environment: ["SCOUT_DATA_DIR": vaultURL.path], workingDirectory: nil),
              let parsed = ConnectorDetection.parse(result.stdout) else {
            lastError = "Scout couldn't check which tools are connected. You can still tick them yourself, or choose Check again."
            return
        }
        lastError = nil
        let wasConnected = Self.connectedKeys(detections)
        detections = parsed
        enabledConnectors.formUnion(Self.connectedKeys(parsed).subtracting(wasConnected))
    }

    private static func connectedKeys(_ detections: [String: ConnectorDetection]) -> Set<String> {
        Set(detections.filter { $0.value.status == .connected }.map(\.key))
    }

    // MARK: ready

    /// A run started while signed out can't finish, so the button waits. The
    /// fallback sign-in is a sign-in too: with it, runs start without the login.
    var briefingNeedsSignIn: Bool { isSignedOut && claudeSignIn.status?.usesOwnSignIn != true }

    func refreshDoctor() async {
        guard let scoutctl = engineScoutctl else { return }
        if let r = try? await runner.run(executable: scoutctl, arguments: ["bootstrap", "doctor", "--json"],
                                         environment: ["SCOUT_DATA_DIR": vaultURL.path], workingDirectory: nil) {
            doctor = DoctorReport.parse(stdout: r.stdout, stderr: r.stderr)
        }
    }

    /// Fires the schedule's briefing slot (`type == "briefing"`, the engine's
    /// `SlotType.BRIEFING`), falling back to the first slot if none matches.
    func runFirstBriefing() async {
        guard !briefingNeedsSignIn else { return }
        guard let scoutctl = engineScoutctl else { lastError = "No engine to run a briefing with."; return }
        busy = true
        defer { busy = false }
        lastError = nil
        briefingStatus = nil
        let environment = ["SCOUT_DATA_DIR": vaultURL.path]
        guard let list = try? await runner.run(executable: scoutctl, arguments: ["schedule", "list", "--json"], environment: environment, workingDirectory: nil),
              let slots = try? JSONDecoder().decode([ScheduleSlotSummary].self, from: list.stdout),
              let slot = slots.first(where: { $0.type == Self.briefingSlotType }) ?? slots.first else {
            lastError = "Scout's schedule has no briefing in it, so there's nothing to run yet. Open Scout and look under Schedules."
            return
        }
        do {
            let r = try await runner.run(executable: scoutctl, arguments: ["schedule", "fire-now", slot.key], environment: environment, workingDirectory: vaultURL)
            if r.exitCode == 0 {
                briefingStatus = slot.type == Self.briefingSlotType
                    ? "Your first briefing has started. It works in the background and can take a while. Open Scout: your list appears under Action Items when it's done."
                    : "Scout's first run has started. It works in the background and can take a while. Open Scout: Today shows when it's done."
            } else {
                lastError = "Could not start the briefing: \(Self.oneLine(r.stderr.isEmpty ? r.stdout : r.stderr))"
            }
        } catch {
            lastError = "Could not start the briefing: \(error.localizedDescription)"
        }
    }

    // MARK: helpers

    /// Reads `user.name`/`user.email` with the git prerequisites found. Never
    /// runs `/usr/bin/git` when git is `.missing` — without the Command Line
    /// Tools that pops Apple's install dialog (spec §5).
    private func gitIdentity() async -> (name: String?, email: String?) {
        guard case .present(let git)? = prerequisites?.git else { return (nil, nil) }
        func read(_ key: String) async -> String? {
            guard let r = try? await runner.run(executable: git, arguments: ["config", "--global", key], environment: [:], workingDirectory: nil),
                  r.exitCode == 0 else { return nil }
            let s = String(decoding: r.stdout, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
            return s.isEmpty ? nil : s
        }
        return (await read("user.name"), await read("user.email"))
    }

    private func appendError(_ message: String) {
        lastError = [lastError, message].compactMap { $0 }.joined(separator: "\n")
    }

    private static func oneLine(_ data: Data, max: Int = 300) -> String {
        let text = String(decoding: data.prefix(max), as: UTF8.self)
            .replacingOccurrences(of: "\n", with: " ").trimmingCharacters(in: .whitespaces)
        if text.isEmpty { return "no output" }
        return data.count > max ? text + "…" : text
    }
}
