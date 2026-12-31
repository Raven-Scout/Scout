import Testing
import Foundation
@testable import Scout

/// Set by clean-mac-install.yml: the release to install first, as a folder holding `scout-engine-<version>.tar.gz`.
nonisolated private enum CleanMac {
    static let olderEngine = ProcessInfo.processInfo.environment["SCOUT_CLEAN_MAC_OLDER_ENGINE"] ?? ""
}

/// A real first install, then a real engine upgrade, on a Mac that has never had Scout (#357).
///
/// Everything else in this folder runs against a temp home and a scripted Claude Code. This installs for real: uv
/// from github.com, the bundled engine, its venv, the plugin through the real `claude`, `~/Scout` and the launchd
/// jobs. So it runs only on GitHub's throwaway Macs, in clean-mac-install.yml, and `refusal` stops it on any other.
///
/// It is not the whole of #357: a person still has to click through setup, sign in and read the first briefing.
@Suite("Clean Mac install", .serialized, .enabled(if: !CleanMac.olderEngine.isEmpty, "runs in clean-mac-install.yml only"))
struct CleanMacInstallTests {
    let layout = EngineLayout.live
    var vault: URL { layout.home.appending(path: "Scout") }

    /// Why this Mac may not be used, or nil. The upgrade would replace a real person's Scout.
    func refusal() -> String? {
        let env = ProcessInfo.processInfo.environment
        if env["GITHUB_ACTIONS"] != "true" || env["RUNNER_ENVIRONMENT"] != "github-hosted" { return "not one of GitHub's own Macs" }
        for path in [vault, layout.shareDir, layout.stateDir] where FileManager.default.fileExists(atPath: path.path) {
            return "Scout is already on this Mac: \(path.path)"
        }
        return nil
    }

    nonisolated final class Steps: @unchecked Sendable {
        private let lock = NSLock()
        private var lines: [String] = []
        func add(_ progress: InstallProgress) {
            if case .running = progress.status { return }
            lock.withLock { lines.append("\(progress.step.rawValue): \(progress.status)") }
        }
        var text: String { lock.withLock { lines.joined(separator: "\n") } }
    }

    func run(_ executable: String, _ arguments: [String]) async throws -> ProcessResult {
        try await SystemProcessRunner().run(executable: URL(fileURLWithPath: executable), arguments: arguments,
                                            environment: [:], workingDirectory: nil)
    }

    /// What must hold after an install and after an upgrade alike.
    func checkInstalled(_ version: String) async throws {
        let pointer = try #require(EnginePointer.load(from: layout.pointerURL), "no engine.json")
        #expect(pointer.managedBy == "scout-app")
        #expect(pointer.version == version)
        #expect(pointer.vault == vault.path)
        #expect(pointer.engineRoot == layout.engineRoot(version: version).path)

        // Claude Code must keep the link, not where it leads: an upgrade moves only the link.
        #expect(ClaudePluginsRegistry.scoutMarketplace(pluginsDir: layout.claudePluginsDir)?.source
            == .directory(path: layout.currentEngineLink.path))
        #expect(layout.currentEngineLink.resolvingSymlinksInPath().lastPathComponent == version)
        let plugin = try #require(ClaudePluginsRegistry.scoutPlugin(pluginsDir: layout.claudePluginsDir))
        #expect(plugin.version == version)
        #expect(FileManager.default.fileExists(atPath: plugin.installPath + "/.claude-plugin/plugin.json"))

        for label in ["com.scout.schedule-tick", "com.scout.heartbeat"] {
            let job = try await run("/bin/launchctl", ["print", "gui/\(getuid())/\(label)"])
            #expect(job.exitCode == 0, "launchd doesn't know \(label)")
        }
        let shim = try await run(layout.shimURL.path, ["version"])
        #expect(String(decoding: shim.stdout, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines) == version)
        let git = try await run("/usr/bin/git", ["-C", vault.path, "status", "--porcelain"])
        #expect(git.exitCode == 0, "the Scout folder is not a git repository")
    }

    @Test("a first install works, and a newer app upgrades it", .timeLimit(.minutes(15)))
    func installThenUpgrade() async throws {
        if let why = refusal() {
            Issue.record("refused: \(why)")
            return
        }
        let bundled = try EngineRelease.load()
        let tarball = try #require(try FileManager.default.contentsOfDirectory(atPath: CleanMac.olderEngine)
            .first { $0.hasPrefix("scout-engine-") && $0.hasSuffix(".tar.gz") }, "no older engine")
        let older = String(tarball.dropFirst("scout-engine-".count).dropLast(".tar.gz".count))
        let claude = try #require(ClaudeLauncher.resolveClaudePath(override: ""), "Claude Code isn't on this Mac")

        let steps = Steps()
        func installer(_ version: String, _ tarballURL: URL?) -> EngineInstaller {
            let release = EngineRelease(schemaVersion: bundled.schemaVersion, version: version, engine: .init(version: version),
                                        uv: bundled.uv)
            // No system candidates: a new Mac has no uv, so the pinned download is what gets tried.
            let uv = UvInstaller(release: bundled.uv, layout: layout, downloader: URLSessionDownloader(),
                                 runner: SystemProcessRunner(), systemCandidates: [])
            return EngineInstaller(layout: layout, release: release, tarballURL: tarballURL, runner: SystemProcessRunner(),
                                   uv: uv, claude: URL(fileURLWithPath: claude), progress: { steps.add($0) })
        }

        let input = BootstrapInput(vault: vault, userName: "Alex", userEmail: "alex@example.com", timezone: "Europe/Prague")
        let olderURL = URL(fileURLWithPath: CleanMac.olderEngine).appending(path: tarball)
        let installed = await installer(older, olderURL).run(steps: InstallStep.allCases, mode: .install(input))
        try #require(installed, "install of \(older):\n\(steps.text)")
        try await checkInstalled(older)

        // Something of the owner's, which an upgrade must leave alone.
        let note = vault.appending(path: "knowledge-base/clean-mac-check.md")
        try "# My own note\n".write(to: note, atomically: true, encoding: .utf8)

        let upgrader = EngineUpgrader(layout: layout, release: bundled)
        let before = EngineLocator(layout: layout).locate()
        #expect(upgrader.needsUpgrade(state: before))
        let upgraded = await installer(bundled.engine.version, bundled.bundledTarballURL())
            .run(steps: EngineUpgrader.upgradeSteps, mode: .upgrade(vault: vault))
        try #require(upgraded, "upgrade to \(bundled.engine.version):\n\(steps.text)")
        try await checkInstalled(bundled.engine.version)
        let after = EngineLocator(layout: layout).locate()
        #expect(!upgrader.needsUpgrade(state: after))
        #expect(!upgrader.hasUnfinishedSwitch(state: after))
        #expect(try String(contentsOf: note, encoding: .utf8) == "# My own note\n")
    }
}
