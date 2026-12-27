import Combine
import Foundation

/// One open KB file's editor state: what the user has typed, and what it was
/// typed against. Kept whole so a restored draft saves with the same conflict
/// guard it would have had if the user had never navigated away.
struct KBDraft: Equatable {
    /// The editor's current text.
    var text: String
    /// The text as last loaded or saved; `text != originalText` means unsaved.
    var originalText: String
    /// Disk contents the conflict guard compares against (nil = the file was
    /// missing at load).
    var baselineContents: String?
    /// Disk mtime at load, the cheap trigger for external-change detection.
    var baselineDate: Date?

    var isDirty: Bool { text != originalText }

    /// A clean draft of what's on disk.
    static func fromDisk(_ text: String?, date: Date?) -> KBDraft {
        KBDraft(text: text ?? "", originalText: text ?? "",
                baselineContents: text, baselineDate: date)
    }
}

/// Unsaved meeting-file text, held for the app's lifetime: a meeting page's
/// editor (`MeetingFileEditor`) puts here what it could not save (a change on
/// disk, a failed write), so leaving the page never discards it and reopening
/// the file restores it. Only dirty drafts are kept. (The Knowledge Base
/// editor keeps none: a fix saves itself as it is finished.)
///
/// In memory only: `AppDelegate` asks before quitting while any remain.
/// Observable: it publishes only when a file gains or loses a draft, not on
/// every keystroke into one.
@MainActor
final class KBDraftStore: ObservableObject {
    /// The store the app's single `KnowledgeBaseService` uses, and the one
    /// `AppDelegate` checks before quitting.
    static let shared = KBDraftStore()

    private var drafts: [String: KBDraft] = [:]
    /// The files with a draft, by standardized path.
    @Published private(set) var draftedPaths: Set<String> = []

    private static func key(_ url: URL) -> String { url.standardizedFileURL.path }

    /// The Scout folders whose Lab pages take no draft: each
    /// `KnowledgeBaseService` registers its own (`protectLab(of:)`).
    private var labVaults: [URL] = []

    /// Keep no draft for the Lab pages of the vault at `scoutDirectory`.
    func protectLab(of scoutDirectory: URL) {
        let dir = scoutDirectory.standardizedFileURL
        if !labVaults.contains(dir) { labVaults.append(dir) }
    }

    /// Whether `url` can hold a draft at all. A Lab page can't: the
    /// Knowledge Base never edits one. The editor asks the same question
    /// (`KBLabPages.contains(_:scoutDirectory:)`) and shows such a page
    /// read-only, so no typed edit ever reaches this refusal.
    func acceptsDrafts(for url: URL) -> Bool {
        !labVaults.contains { KBLabPages.contains(url, scoutDirectory: $0) }
    }

    /// Record `draft` for `url`; a clean draft removes any entry. A Lab
    /// page's draft is refused (`acceptsDrafts`). Checked when a file first
    /// gains a draft, not on every keystroke into one.
    func update(_ draft: KBDraft, for url: URL) {
        let key = Self.key(url)
        if draft.isDirty && drafts[key] == nil && !acceptsDrafts(for: url) { return }
        drafts[key] = draft.isDirty ? draft : nil
        syncPaths()
    }

    func draft(for url: URL) -> KBDraft? { drafts[Self.key(url)] }

    /// Drop the draft, e.g. after the user chose to reload or deleted the file.
    func discard(for url: URL) {
        drafts[Self.key(url)] = nil
        syncPaths()
    }

    /// Carry a draft over a rename.
    func move(from old: URL, to new: URL) {
        guard let draft = drafts.removeValue(forKey: Self.key(old)) else { return }
        if acceptsDrafts(for: new) { drafts[Self.key(new)] = draft }
        syncPaths()
    }

    private func syncPaths() {
        let keys = Set(drafts.keys)
        if keys != draftedPaths { draftedPaths = keys }
    }

    /// File names with unsaved drafts, sorted, for the quit prompt.
    var unsavedFileNames: [String] { unsavedFileNames(excluding: []) }

    /// `unsavedFileNames` without the drafts of `urls`: Quit lists a meeting file whose text is already in the
    /// file, its commit still to come, as kept rather than discarded.
    func unsavedFileNames(excluding urls: [URL]) -> [String] {
        let skipped = Set(urls.map(Self.key))
        return drafts.keys.filter { !skipped.contains($0) }.map { ($0 as NSString).lastPathComponent }.sorted()
    }

    var hasUnsavedDrafts: Bool { !drafts.isEmpty }

    /// The drafted files as paths relative to `scoutDirectory`, the tree's ids.
    func relativePaths(in scoutDirectory: URL) -> Set<String> {
        Set(draftedPaths.map {
            KnowledgeBaseService.relativePath(of: URL(fileURLWithPath: $0), in: scoutDirectory)
        })
    }

    /// The drafted paths the tree still has a file for, so a note moved or
    /// deleted outside the app can't leave a dot on a folder it left.
    static func shownDraftPaths(_ drafted: Set<String>, tree: [KBNode]) -> Set<String> {
        guard !drafted.isEmpty else { return [] }
        return drafted.intersection(tree.flatMap(\.allFiles).map(\.relativePath))
    }

    /// Whether any of `paths` (relative) lies inside `folder` (relative).
    nonisolated static func containsDraft(under folder: String, in paths: Set<String>) -> Bool {
        let prefix = folder + "/"
        return paths.contains { $0.hasPrefix(prefix) }
    }
}
