import AppKit
import Combine
import Foundation

/// A child process the app talks to while it runs: its stdout as lines, and lines sent to its stdin.
nonisolated protocol LineProcess: AnyObject, Sendable {
    /// stdout, one line at a time, ending when the process closes it.
    var lines: AsyncStream<String> { get }
    func send(_ line: String)
    /// SIGTERM: the engine stops the `claude` it started, says "cancelled" and exits.
    func terminate()
    func exitCode() async -> Int32
}

nonisolated protocol LineProcessLaunching: Sendable {
    @MainActor
    func launch(executable: URL, arguments: [String], environment: [String: String]) throws -> any LineProcess
}

/// The production launcher: `Process` with three pipes. stderr is drained and dropped: the engine
/// writes nothing the card shows there, and nothing it writes is kept.
nonisolated struct SystemLineProcessLauncher: LineProcessLaunching {
    @MainActor
    func launch(executable: URL, arguments: [String], environment: [String: String]) throws -> any LineProcess {
        try SystemLineProcess(executable: executable, arguments: arguments, environment: environment)
    }
}

nonisolated final class SystemLineProcess: LineProcess, @unchecked Sendable {
    let lines: AsyncStream<String>
    private let process = Process()
    private let input = Pipe()
    private let output = Pipe()
    private let errors = Pipe()
    private let lock = NSLock()
    private var buffer = Data()
    private var exited: Int32?
    private var waiters: [CheckedContinuation<Int32, Never>] = []

    init(executable: URL, arguments: [String], environment: [String: String]) throws {
        var continuation: AsyncStream<String>.Continuation!
        lines = AsyncStream { continuation = $0 }
        let sink = continuation!
        process.executableURL = executable
        process.arguments = arguments
        var env = ProcessInfo.processInfo.environment
        for (k, v) in environment { env[k] = v }
        process.environment = env
        process.standardInput = input
        process.standardOutput = output
        process.standardError = errors
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard let self else { return }
            if data.isEmpty {
                handle.readabilityHandler = nil
                if let rest = self.takeRest() { sink.yield(rest) }
                sink.finish()
                return
            }
            for line in self.takeLines(data) { sink.yield(line) }
        }
        errors.fileHandleForReading.readabilityHandler = { handle in
            if handle.availableData.isEmpty { handle.readabilityHandler = nil }
        }
        process.terminationHandler = { [weak self] p in self?.finish(p.terminationStatus) }
        do { try process.run() } catch { throw ProcessLaunchError(executable: executable, underlying: error) }
    }

    private func takeLines(_ data: Data) -> [String] {
        lock.lock(); defer { lock.unlock() }
        buffer.append(data)
        var out: [String] = []
        while let nl = buffer.firstIndex(of: 0x0A) {
            out.append(String(decoding: buffer[buffer.startIndex..<nl], as: UTF8.self))
            buffer.removeSubrange(buffer.startIndex...nl)
        }
        return out
    }

    private func takeRest() -> String? {
        lock.lock(); defer { lock.unlock() }
        guard !buffer.isEmpty else { return nil }
        defer { buffer.removeAll() }
        return String(decoding: buffer, as: UTF8.self)
    }

    private func finish(_ status: Int32) {
        lock.lock()
        exited = status
        let pending = waiters
        waiters = []
        lock.unlock()
        pending.forEach { $0.resume(returning: status) }
    }

    func send(_ line: String) {
        guard let data = (line + "\n").data(using: .utf8) else { return }
        try? input.fileHandleForWriting.write(contentsOf: data)
    }

    func terminate() { if process.isRunning { process.terminate() } }

    func exitCode() async -> Int32 {
        await withCheckedContinuation { cont in
            lock.lock()
            if let exited { lock.unlock(); cont.resume(returning: exited); return }
            waiters.append(cont)
            lock.unlock()
        }
    }
}

/// Signing scheduled runs in to Claude (#894): the Settings cards, the setup step, and the
/// recovery buttons on the health banner, the Health page and a failed run all drive this one service.
///
/// It runs only `scoutctl auth status | sign-in | login | verify | clear --json`. "Sign in to Claude
/// again" (`login`) has the engine run `claude auth login` on a terminal of its own and read the login
/// back; the fallback sign-in (`sign-in`) has it run `claude setup-token` on a terminal of its own, checks the new sign-in with one short Claude call,
/// and stores it in the keychain item scheduled runs read. The secret never reaches the app: nothing
/// here reads the keychain, and no line the engine prints carries it.
///
/// Every `scoutctl auth` command in the app goes through `Command`; `ClaudeSignInTests` fails on the
/// quoted word auth anywhere else.
@MainActor
final class ClaudeSignInService: ObservableObject {
    /// The `scoutctl auth` subcommands the app may run, and no others.
    nonisolated enum Command: String, Sendable, CaseIterable {
        case status, signIn = "sign-in", login, verify, clear

        var arguments: [String] { ["auth", rawValue, "--json"] }
    }

    nonisolated enum Phase: Equatable, Sendable {
        case idle
        case reading
        /// The browser sign-in is under way.
        case signingIn(SignInStep)
        case checking
        case signingOut
    }

    nonisolated enum SignInStep: Equatable, Sendable {
        case starting
        case waitingForBrowser
        case verifying
    }

    /// The end of the last sign-in, check or sign-out, for the card's result line.
    nonisolated enum Result: Equatable, Sendable {
        /// The fallback sign-in was stored.
        case signedIn
        /// "Sign in to Claude again" finished: the login as the engine read it back.
        case signedInAgain(ClaudeSignIn.Outcome)
        case checked
        case signedOut
        case failed(Problem)
    }

    @Published private(set) var status: ClaudeSignIn.Status?
    @Published private(set) var phase: Phase = .idle
    @Published private(set) var result: Result?
    /// What the last successful sign-in or check counted of the user's claude.ai connectors; nil when it didn't count.
    @Published private(set) var connectors: ClaudeSignIn.Connectors?
    /// Why the status couldn't be read, in plain words; the card still offers the button.
    @Published private(set) var readError: String?
    /// The sign-in page, once the engine has seen it: a fallback for a browser that didn't open.
    @Published private(set) var signInPage: URL?
    /// The page may show a code to type in.
    @Published private(set) var asksForCode = false
    /// Which sign-in runs now, or ran last: each panel shows only its own progress and result.
    @Published private(set) var flow: ClaudeSignIn.Flow?

    var isBusy: Bool { phase != .idle && phase != .reading }
    var isSigningIn: Bool { if case .signingIn = phase { return true }; return false }
    /// The engine says the stored sign-in is close to its end (or past it).
    var needsRenewal: Bool { status?.usesOwnSignIn == true && status?.expiring == true }

    private let runner: any ProcessRunner
    private let launcher: any LineProcessLaunching
    private let environment: [String: String]
    private let scoutctl: @MainActor () -> URL?
    private let claudePath: @MainActor () async -> String?
    private var running: (any LineProcess)?
    private var stopRequest: StopRequest?
    private var loginWatch: Task<Void, Never>?
    private var wakeObserver: NSObjectProtocol?

    init(runner: any ProcessRunner, launcher: any LineProcessLaunching = SystemLineProcessLauncher(),
         environment: [String: String], scoutctl: @escaping @MainActor () -> URL?,
         claudePath: @escaping @MainActor () async -> String? = { nil }) {
        self.runner = runner
        self.launcher = launcher
        self.environment = environment
        self.scoutctl = scoutctl
        self.claudePath = claudePath
    }

    /// Re-read `scoutctl auth status --json`. Read-only: what the card runs on its own.
    func refresh() async {
        guard !isBusy else { return }
        guard let exe = scoutctl() else { readError = "Scout's engine isn't set up yet."; return }
        phase = .reading
        defer { if phase == .reading { phase = .idle } }
        do {
            // Exit 1 means "expiring" or "a problem", with the status still printed.
            let out = try await runner.run(executable: exe, arguments: Command.status.arguments,
                                           environment: environment, workingDirectory: nil)
            if let parsed = ClaudeSignIn.parseStatus(out.stdout) {
                status = parsed
                readError = nil
            } else {
                readError = Self.unreadable(out)
            }
        } catch {
            readError = EngineLaunchFailure.explain(error)
        }
    }

    /// Take a new status. `sign-in`, `verify` and `clear` documents carry no login block (only `status`
    /// and `login` read it): keep the last one read rather than show "couldn't check".
    private func adopt(_ new: ClaudeSignIn.Status) {
        var new = new
        if new.login == nil, let known = status?.login { new.login = known }
        status = new
    }

    /// Keep the status (and with it the login's end date) current: now, every `every`, and on wake
    /// (spec §6.1). A read that fails keeps the last status. Once; later calls do nothing.
    func startLoginWatch(every interval: Duration = .seconds(6 * 3600)) {
        guard loginWatch == nil else { return }
        loginWatch = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refresh()
                try? await Task.sleep(for: interval)
            }
        }
        wakeObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in await self?.refresh() }
        }
    }

    /// Forget the last result, so a new request starts clean instead of showing an old "Signed in".
    /// Does nothing while something is running.
    func clearResult() {
        guard !isBusy else { return }
        result = nil
    }

    /// The whole sign-in: the engine opens the browser, and once the user approves, checks and stores the
    /// new sign-in (`.token`), or reads the renewed login back (`.login`). Returns when it has finished,
    /// failed or been cancelled.
    ///
    /// When the calling task is cancelled (the sheet closed), the engine is told to stop and this keeps
    /// reading until it says how it ended: a stop that came after the check passed still stores the new
    /// sign-in, and the result says so.
    func signIn(_ flow: ClaudeSignIn.Flow = .token) async {
        guard !isBusy else { return }
        self.flow = flow
        guard let exe = scoutctl() else {
            result = .failed(Problem(severity: .error, title: "Scout's engine isn't set up yet",
                                     fix: "Finish setting up Scout, then try again."))
            return
        }
        phase = .signingIn(.starting)
        result = nil
        signInPage = nil
        asksForCode = false
        // Set before the first await, so a Cancel pressed while Scout looks for Claude Code is kept.
        let stop = StopRequest()
        stopRequest = stop
        defer {
            running = nil
            stopRequest = nil
            phase = .idle
            asksForCode = false
        }
        let command: Command = flow == .login ? .login : .signIn
        var args = command.arguments
        if let claude = await claudePath(), !claude.isEmpty { args += ["--claude-bin", claude] }
        if stop.value || Task.isCancelled {
            result = .failed(problem(ClaudeSignIn.Outcome(ok: false, reason: "cancelled",
                                                          message: "Stopped before the sign-in began.",
                                                          status: nil), flow: flow))
            return
        }
        let process: any LineProcess
        do {
            process = try launcher.launch(executable: exe, arguments: args, environment: environment)
        } catch {
            result = .failed(Problem(severity: .error, title: "Sign-in couldn't start",
                                     fix: "Update Scout's engine in Settings ▸ Engine, then try again.",
                                     details: EngineLaunchFailure.explain(error)))
            return
        }
        running = process
        let reading = Task { @MainActor [weak self] in
            await self?.read(process, stop: stop, command: command) ?? false
        }
        let stoppedWithoutAWord = await withTaskCancellationHandler {
            await reading.value
        } onCancel: {
            stop.set()
            process.terminate()
        }
        if stoppedWithoutAWord {
            // The engine ended without its last line: say what we know, then read what is stored.
            phase = .idle
            await refresh()
        }
    }

    /// Reads the engine's lines into the published state; true when a stop the app asked for ended it
    /// without a result line.
    private func read(_ process: any LineProcess, stop: StopRequest, command: Command) async -> Bool {
        let flow: ClaudeSignIn.Flow = command == .login ? .login : .token
        var outcome: ClaudeSignIn.Outcome?
        for await line in process.lines {
            guard let event = ClaudeSignIn.parseEvent(Data(line.utf8)) else { continue }
            switch event {
            case .started: phase = .signingIn(.starting)
            case .waitingForBrowser(let url):
                phase = .signingIn(.waitingForBrowser)
                if let url { signInPage = url }
            case .codePrompt: asksForCode = true
            case .verifying:
                phase = .signingIn(.verifying)
                asksForCode = false
            case .done(let o): outcome = o
            }
        }
        let code = await process.exitCode()
        if let outcome {
            if let s = outcome.status { adopt(s) }
            connectors = outcome.ok ? outcome.connectors : nil
            if flow == .login, ClaudeSignIn.renewedLogin(outcome) {
                result = .signedInAgain(outcome)
            } else if outcome.ok {
                result = .signedIn
            } else {
                result = .failed(problem(outcome, flow: flow))
            }
            return false
        }
        if stop.value {
            result = .failed(problem(ClaudeSignIn.Outcome(ok: false, reason: "cancelled",
                                                          message: "Stopped by Scout (exit \(code)).",
                                                          status: nil), flow: flow))
            return true
        }
        result = .failed(Problem(severity: .error, title: "Sign-in didn't finish",
                                 impact: "Scout's engine stopped without saying how the sign-in went.",
                                 fix: "Update Scout's engine in Settings ▸ Engine, then try again.",
                                 details: "scoutctl auth \(command.rawValue) exited \(code)"))
        return false
    }

    /// Type the code the sign-in page shows. It goes to the engine, which hands it to Claude Code; the
    /// app keeps no copy.
    func submitCode(_ code: String) {
        let trimmed = code.trimmingCharacters(in: .whitespacesAndNewlines)
        guard isSigningIn, !trimmed.isEmpty, !trimmed.contains("\n") else { return }
        running?.send(trimmed)
        asksForCode = false
    }

    /// Stop a sign-in under way. A stop before the new sign-in passed its check changes nothing; one
    /// after it still stores the new sign-in (the engine finishes the store), and the result says so.
    func cancel() {
        stopRequest?.set()
        running?.terminate()
    }

    /// One short Claude call the way scheduled runs sign in now. Its result belongs to the fallback card.
    func check() async {
        guard !isBusy, let exe = scoutctl() else { return }
        flow = .token
        phase = .checking
        defer { phase = .idle }
        result = nil
        do {
            var args = Command.verify.arguments
            if let claude = await claudePath(), !claude.isEmpty { args += ["--claude-bin", claude] }
            let out = try await runner.run(executable: exe, arguments: args, environment: environment, workingDirectory: nil)
            guard let check = ClaudeSignIn.parseCheck(out.stdout) else {
                result = .failed(Problem(severity: .error, title: "Scout couldn't check the sign-in",
                                         fix: "Update Scout's engine in Settings ▸ Engine, then try again.",
                                         details: Self.unreadable(out)))
                return
            }
            if let s = check.status { adopt(s) }
            connectors = check.ok ? check.connectors : nil
            result = check.ok ? .checked : .failed(Self.problem(check))
        } catch {
            result = .failed(Problem(severity: .error, title: "Scout couldn't check the sign-in",
                                     details: EngineLaunchFailure.explain(error)))
        }
    }

    /// "Use my Claude login instead": remove the stored sign-in (`scoutctl auth clear`).
    func signOut() async {
        guard !isBusy, let exe = scoutctl() else { return }
        flow = .token
        phase = .signingOut
        defer { phase = .idle }
        result = nil
        do {
            let out = try await runner.run(executable: exe, arguments: Command.clear.arguments,
                                           environment: environment, workingDirectory: nil)
            guard let signOut = ClaudeSignIn.parseSignOut(out.stdout) else {
                result = .failed(Problem(severity: .error, title: "Scout couldn't remove the sign-in",
                                         details: Self.unreadable(out)))
                return
            }
            if let s = signOut.status { adopt(s) }
            if signOut.busy {
                result = .failed(Problem(severity: .warning, title: "A sign-in is under way",
                                         fix: "Finish or cancel the sign-in, then try again.",
                                         details: signOut.error))
            } else if signOut.lockFailed {
                let text = ClaudeSignIn.lockFailedText
                result = .failed(Problem(severity: .error, title: text.title, fix: text.fix, details: signOut.error))
            } else if signOut.removed {
                // The sign-in is gone even when its record couldn't be removed: runs use the login now.
                result = .signedOut
            } else if let error = signOut.error {
                result = .failed(Problem(severity: .error, title: "Scout couldn't remove the sign-in",
                                         fix: "Make sure your Mac's keychain is unlocked, then try again.",
                                         details: error))
            } else {
                result = .signedOut
            }
        } catch {
            result = .failed(Problem(severity: .error, title: "Scout couldn't remove the sign-in",
                                     details: EngineLaunchFailure.explain(error)))
        }
    }

    // MARK: -

    nonisolated static func problem(_ outcome: ClaudeSignIn.Outcome) -> Problem {
        let text = ClaudeSignIn.failureText(outcome.reason, checkReason: outcome.checkReason)
        return Problem(severity: outcome.reason == "cancelled" ? .info : .error, title: text.title,
                       fix: text.fix, details: outcome.message)
    }

    /// A failed "Sign in to Claude again". Details carry the engine's sentence and, when doing it by hand
    /// could help, the Terminal command: the only place the app names Terminal for the login.
    nonisolated static func loginProblem(_ outcome: ClaudeSignIn.Outcome) -> Problem {
        let text = ClaudeSignIn.loginFailureText(outcome)
        var details = outcome.message
        if ClaudeSignIn.loginTerminalReasons.contains(outcome.reason) {
            details += (details.isEmpty ? "" : "\n") + ClaudeSignIn.loginTerminalHint
        }
        return Problem(severity: outcome.reason == "cancelled" ? .info : .error, title: text.title,
                       fix: text.fix, details: details.isEmpty ? nil : details)
    }

    private func problem(_ outcome: ClaudeSignIn.Outcome, flow: ClaudeSignIn.Flow) -> Problem {
        flow == .login ? Self.loginProblem(outcome) : Self.problem(outcome)
    }

    nonisolated static func problem(_ check: ClaudeSignIn.Check) -> Problem {
        let title: String
        let fix: String
        switch check.reason {
        case "rejected":
            title = "Claude didn't accept the sign-in scheduled runs use"
            fix = "Choose \(ClaudeSignIn.fallbackButtonTitle) to sign in again."
        case "network", "timed_out":
            title = "Scout couldn't reach Claude"
            fix = "Check your internet connection, then try again."
        default:
            title = "The sign-in check didn't work"
            fix = "Try again; if it keeps happening, copy the details for support."
        }
        return Problem(severity: .error, title: title, fix: fix, details: check.message)
    }

    /// Why a `scoutctl auth` document couldn't be read: an engine from before #894, or an error.
    nonisolated static func unreadable(_ result: ProcessResult) -> String {
        let err = String(decoding: result.stderr, as: UTF8.self)
        if err.contains("No such command") || (try? JSONSerialization.jsonObject(with: result.stdout)) != nil {
            return "This engine is too old for sign-in from the app. Update the engine in Settings ▸ Engine."
        }
        return "Couldn't read how scheduled runs sign in: \(RunProtectionService.firstLine(result.stderr))"
    }
}

/// Whether the app asked the running sign-in to stop: set from the Cancel button or from the task
/// cancellation handler, which runs off the main actor.
nonisolated final class StopRequest: @unchecked Sendable {
    private let lock = NSLock()
    private var stopped = false

    var value: Bool { lock.withLock { stopped } }
    func set() { lock.withLock { stopped = true } }
}
