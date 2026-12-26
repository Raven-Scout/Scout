import Combine
import Foundation

enum KBWriterError: Error, Equatable {
    case emptyName
    case alreadyExists(String)
    case notFound(String)
    case writeFailed(String)
    /// The file changed on disk since the editor loaded it (a scout-plugin
    /// session or another editor wrote it). Surfaced rather than clobbered so
    /// the user can reload and reconcile.
    case conflict(file: String)
    case outsideKnowledgeBase(String)
    /// The file operation succeeded but the scoped git commit didn't (e.g.
    /// `.git/index.lock` contention while a plugin session runs). Surfaced so
    /// the user knows the change is on disk but uncommitted — a later plugin
    /// sync could otherwise clobber or resurrect it silently.
    case commitFailed(String)
    /// The path is a Lab page (or the Lab folder): the Knowledge Base never
    /// changes those, the Lab tab does (`KBLabPages`).
    case labPage(String)

    /// User-facing alert message.
    var userMessage: String {
        switch self {
        case .emptyName: return "The name can't be empty."
        case .alreadyExists(let n): return "A file named \(n) already exists."
        case .notFound(let n): return "\(n) no longer exists."
        case .writeFailed(let m): return m
        case .conflict(let f): return "\(f) changed on disk."
        case .outsideKnowledgeBase(let n): return "\(n) is outside the knowledge base."
        case .commitFailed(let m): return "The change was written, but the git commit failed: \(m)"
        case .labPage(let n): return "\(n) is in the Lab. \(KBLabPages.notice)"
        }
    }

    /// User-facing message for any error a writer call can throw.
    static func message(for error: Error) -> String {
        (error as? KBWriterError)?.userMessage ?? error.localizedDescription
    }
}

/// Serializes knowledge-base file saves (a comment to Scout, a small fix in
/// place) and git-commits each one scoped to the touched path. Notes are
/// created, renamed and deleted in Obsidian, not here.
///
/// Every entry point refuses a path in the Lab (`knowledge-base/lab/`), before
/// touching anything: Lab pages are changed from the Lab tab (`KBLabPages`).
///
/// Unlike a single-field rewrite (`GuardedFileWrite`'s re-apply-on-conflict
/// strategy), the KB editor saves the
/// *whole* file. Re-applying a full-document overwrite onto a concurrently
/// changed file would silently clobber the other writer — so `save` uses a
/// baseline-mtime guard that *fails* on conflict instead of merging.
actor KnowledgeBaseFileWriter {
    private let scoutDirectory: URL
    private let gitService: GitServiceProtocol?
    private var tail: Task<Void, Never>?

    init(scoutDirectory: URL, gitService: GitServiceProtocol?) {
        // Resolve symlinks so the in-KB guard and repo-relative paths match the
        // tree's symlink-resolved file URLs (see KnowledgeBaseService.init).
        self.scoutDirectory = scoutDirectory.resolvingSymlinksInPath()
        self.gitService = gitService
    }

    /// Overwrite `fileURL` with `contents`, but only if what's on disk still
    /// matches `baselineContents` (the text captured when the editor loaded
    /// it). Comparing content — not mtime — stays correct on filesystems with
    /// coarse timestamp granularity. A `nil` baseline means "the file didn't
    /// exist (or wasn't readable) at load". Commits the single path on success.
    ///
    /// Returns the bytes before and after for undo (nil for an unchanged save).
    /// A `.commitFailed` error still means the file was written; the change
    /// is then not undoable from the app.
    ///
    /// `missingIsConflict`: a file gone from disk under a non-nil baseline is a
    /// `.conflict` (a run deleted it), not a write that brings it back.
    ///
    /// `commits` false: the file is written with the same checks and not
    /// committed; the caller commits it later with `commit(fileURL:label:)`
    /// (a meeting page writes as you type and commits once per edit).
    @discardableResult
    func save(
        fileURL: URL,
        contents: String,
        baselineContents: String?,
        label: String,
        missingIsConflict: Bool = false,
        commits: Bool = true
    ) async throws -> VaultChange? {
        try ensureWritable(fileURL)
        let previous = tail
        let task = Task { [scoutDirectory, gitService] in
            _ = await previous?.value
            return try await Self.performSave(
                fileURL: fileURL, contents: contents, baselineContents: baselineContents,
                label: label, missingIsConflict: missingIsConflict,
                scoutDirectory: scoutDirectory, gitService: commits ? gitService : nil)
        }
        tail = Task { _ = try? await task.value }
        return try await task.value
    }

    /// Commits `fileURL`, scoped to that path, with the message `save` gives
    /// it ("app: edit <label>"): what earlier saves with `commits: false`
    /// wrote. Only when the file still holds exactly `written`, byte for byte,
    /// checked on the writer's queue just before the commit: a file someone
    /// else wrote since (a run, Obsidian) is theirs to commit, so it is left
    /// as it is and the answer is false. Nothing changed since the last commit
    /// makes no commit. A git failure throws `.commitFailed`.
    @discardableResult
    func commit(fileURL: URL, label: String, written: String) async throws -> Bool {
        try ensureWritable(fileURL)
        let previous = tail
        let task = Task { [scoutDirectory, gitService] in
            _ = await previous?.value
            // `bytes(_:match:)` also takes a file that keeps its byte order mark, which a save puts back.
            // Accepted (review m1): `git commit -- path` reads the working tree again after this check, so a run
            // that writes in between (tens of ms, about 1 s with lock retries) has its bytes in this commit.
            guard let disk = try? Data(contentsOf: fileURL), Self.bytes(disk, match: written) else { return false }
            let rel = Self.relativePathInRepo(fileURL: fileURL, repo: scoutDirectory)
            try await Self.commitOrThrow(gitService, paths: [rel], message: "app: edit \(label)")
            return true
        }
        tail = Task { _ = try? await task.value }
        return try await task.value
    }

    /// Undo or redo a change this writer made, in its serial queue. Only
    /// paths inside the knowledge base are ever restored.
    func restore(_ change: VaultChange, _ direction: UndoDirection) async throws {
        for url in change.urls { try ensureWritable(url) }
        let previous = tail
        let task = Task { [scoutDirectory, gitService] in
            _ = await previous?.value
            try await change.apply(direction, git: gitService, repo: scoutDirectory)
        }
        tail = Task { _ = try? await task.value }
        try await task.value
    }

    // MARK: - Guard

    /// Inside the knowledge base, and not in the Lab.
    private func ensureWritable(_ url: URL) throws {
        try ensureInsideKB(url)
        try ensureNotLab(url)
    }

    /// Refuse the Lab folder and everything in it (`KBLabPages`).
    private func ensureNotLab(_ url: URL) throws {
        if KBLabPages.contains(url, scoutDirectory: scoutDirectory) {
            throw KBWriterError.labPage(url.lastPathComponent)
        }
    }

    /// Reject any path that resolves outside `scoutDirectory/knowledge-base` —
    /// defense against a crafted selection escaping the KB root.
    private func ensureInsideKB(_ url: URL) throws {
        let kbRoot = scoutDirectory.appendingPathComponent(VaultLayout.knowledgeBase)
            .resolvingSymlinksInPath().path + "/"
        let resolved = url.resolvingSymlinksInPath().path + "/"
        guard resolved.hasPrefix(kbRoot) else {
            throw KBWriterError.outsideKnowledgeBase(url.lastPathComponent)
        }
    }

    // MARK: - perform (off-actor)

    private static func performSave(
        fileURL: URL, contents: String, baselineContents: String?, label: String,
        missingIsConflict: Bool = false,
        scoutDirectory: URL, gitService: GitServiceProtocol?
    ) async throws -> VaultChange? {
        // Conflict check: the bytes on disk must still be exactly what the
        // editor loaded. Bytes, not `String`s: `String ==` treats NFC and NFD
        // spellings of the same text as equal. A nil baseline on an existing
        // file means the caller couldn't read it at load, and a file that
        // can't be read now is not "missing": both are conflicts.
        let onDisk: Data?
        do { onDisk = try FileSnapshot.capture(fileURL).data }
        catch { throw KBWriterError.conflict(file: fileURL.lastPathComponent) }
        if let onDisk, !Self.bytes(onDisk, match: baselineContents) {
            throw KBWriterError.conflict(file: fileURL.lastPathComponent)
        }
        if onDisk == nil, baselineContents != nil, missingIsConflict {
            throw KBWriterError.conflict(file: fileURL.lastPathComponent)
        }
        // Keep a UTF-8 byte-order mark the file had: the editor's text was
        // decoded without it.
        var written = Data(contents.utf8)
        if let onDisk, onDisk.starts(with: Self.utf8BOM), !written.starts(with: Self.utf8BOM) {
            written = Self.utf8BOM + written
        }
        do {
            try VaultWrite.replace(fileURL, expecting: onDisk, with: written)
        } catch VaultWriteError.stale {
            throw KBWriterError.conflict(file: fileURL.lastPathComponent)
        } catch {
            throw KBWriterError.writeFailed(error.localizedDescription)
        }
        let rel = relativePathInRepo(fileURL: fileURL, repo: scoutDirectory)
        try await commitOrThrow(gitService, paths: [rel], message: "app: edit \(label)")
        return VaultChange(actionName: "Edit Note",
                           before: [FileSnapshot(url: fileURL, data: onDisk)],
                           after: [FileSnapshot(url: fileURL, data: written)])
    }

    /// Commit the given paths, converting a git failure into `.commitFailed`
    /// instead of discarding it — the file op already succeeded, so callers
    /// treat this error as "written but uncommitted" and tell the user.
    private static func commitOrThrow(
        _ gitService: GitServiceProtocol?, paths: [String], message: String
    ) async throws {
        guard let gitService else { return }
        do { try await gitService.commitPaths(paths, message: message) }
        catch { throw KBWriterError.commitFailed(error.localizedDescription) }
    }

    // MARK: - pure helpers

    static let utf8BOM = Data([0xEF, 0xBB, 0xBF])

    /// Whether `disk` holds exactly the text the editor loaded. Byte-exact
    /// (`String ==` would equate NFC and NFD spellings), except for a UTF-8
    /// byte-order mark: decoding drops it, so a note starting with one would
    /// otherwise never match its own text and could never be saved.
    static func bytes(_ disk: Data, match baseline: String?) -> Bool {
        guard let baseline else { return false }
        let text = Data(baseline.utf8)
        return disk == text || (disk.starts(with: utf8BOM) && disk.dropFirst(utf8BOM.count) == text)
    }

    static func relativePathInRepo(fileURL: URL, repo: URL) -> String {
        let full = fileURL.resolvingSymlinksInPath().path
        let prefix = repo.resolvingSymlinksInPath().path + "/"
        return full.hasPrefix(prefix) ? String(full.dropFirst(prefix.count)) : fileURL.lastPathComponent
    }
}

/// Actors can't be `@EnvironmentObject`; wrap for SwiftUI injection.
final class KnowledgeBaseWriterBox: ObservableObject {
    let writer: KnowledgeBaseFileWriter
    init(writer: KnowledgeBaseFileWriter) { self.writer = writer }
}
