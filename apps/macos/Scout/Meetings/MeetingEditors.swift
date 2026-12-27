import Foundation
import Observation

/// One `MeetingFileEditor` per meeting page on the Daily Briefing's stack, kept outside the page view. Only the
/// page on top is drawn, so a page with a page pushed over it is thrown away and drawn again on Back; its editor
/// stays here, with its unsaved text and its pending save, so Back never builds a second editor that reads the
/// disk while the first one is still saving.
///
/// Keyed by the page's id on the stack (`BriefingStack.pageIDs`): a meeting moved onto its file's path keeps its
/// id, so it keeps its editor. When the id leaves the stack (`keep(pages:)`, on each stack change) the editor's
/// open edit is closed and it is let go of; its text is saved, and if the save fails or meets a run's write the
/// window says so (`problems`), the text staying as a draft. The same meeting opened again while its editor is
/// still saving gets that editor back rather than a second one.
@MainActor @Observable
final class MeetingEditors {
    private var editors: [Int: MeetingFileEditor] = [:]
    /// Editors let go of whose save has not finished, each with its save. An entry leaves when its save does,
    /// or when the same file is opened again (`editor(for:fileURL:make:)`).
    @ObservationIgnored private var leaving: [UUID: Leaving] = [:]
    /// Where a save that failed as its page left is told: the window's write feedback. Set by the page.
    @ObservationIgnored weak var problems: VaultUndoController?

    private struct Leaving {
        let editor: MeetingFileEditor
        let save: Task<Void, Never>
    }

    init() {
        Self.live.removeAll { $0.holder == nil }
        Self.live.append(Weak(holder: self))
    }

    private struct Weak { weak var holder: MeetingEditors? }
    /// Every holder alive: Quit saves what their editors hold first (`flushAll`).
    private static var live: [Weak] = []

    /// Every editor this holder has: its pages' and those still saving as they leave.
    private var all: [MeetingFileEditor] { Array(editors.values) + leaving.values.map(\.editor) }

    /// Some live editor holds text that is not saved yet, or a save under way.
    static var anyNeedsFlush: Bool {
        live.contains { $0.holder?.all.contains(where: \.needsFlush) ?? false }
    }

    /// The editors of `holders` whose text is in the file and not committed yet
    /// (`MeetingFileEditor.hasTextOnDiskUncommitted`), each once.
    static func onDiskUncommitted(in holders: [MeetingEditors]) -> [MeetingFileEditor] {
        holders.flatMap(\.all).filter(\.hasTextOnDiskUncommitted)
    }

    /// Saves what every live holder's editors hold, open edits included, and returns when those saves are done
    /// or after `limit`, whichever is first: Quit then asks only about what is still unsaved.
    static func flushAll(within limit: Duration = .seconds(5)) async {
        await flush(liveHolders, within: limit)
    }

    /// Every holder alive.
    static var liveHolders: [MeetingEditors] { live.compactMap(\.holder) }

    /// `flushAll` for `holders` only.
    static func flush(_ holders: [MeetingEditors], within limit: Duration) async {
        await MeetingFileEditor.flush(holders.flatMap(\.all), within: limit)
    }

    /// The editor the page `page` has, if any.
    func editor(for page: Int) -> MeetingFileEditor? { editors[page] }

    /// The page's editor for `fileURL`: the one it has; else one for that file still saving as it leaves, now
    /// the page's; else one from `make` (which loads it). One the page has for another file is let go of (saved,
    /// never dropped with unsaved text) and replaced.
    func editor(for page: Int, fileURL: URL, make: () -> MeetingFileEditor) -> MeetingFileEditor {
        let url = fileURL.resolvingSymlinksInPath()
        if let kept = editors[page] {
            if kept.fileURL == url { return kept }
            letGo(kept)
        }
        if let (id, back) = leaving.first(where: { $0.value.editor.fileURL == url }) {
            // Its save runs on; it is no longer dropped, nor reported.
            leaving[id] = nil
            editors[page] = back.editor
            return back.editor
        }
        let made = make()
        editors[page] = made
        #if DEBUG
        Self.made.append(Made(editor: made))
        #endif
        return made
    }

    /// After a stack change: each editor whose page is not in `pages` has its edit closed and is let go of. The
    /// returned task ends when their saves have.
    @discardableResult
    func keep(pages: some Sequence<Int>) -> Task<Void, Never> {
        let kept = Set(pages)
        let gone = editors.filter { !kept.contains($0.key) }
        var saves: [Task<Void, Never>] = []
        for (page, editor) in gone {
            editors[page] = nil
            saves.append(letGo(editor))
        }
        return Task { for save in saves { await save.value } }
    }

    /// Closes the edit now (a later page's edit must not be closed by a save that starts late), then saves.
    ///
    /// The save holds this holder until it ends: the view that owned it may be gone by then (a sidebar switch
    /// lets go of every editor as the view leaves), and a save that fails must still be told.
    @discardableResult
    private func letGo(_ editor: MeetingFileEditor) -> Task<Void, Never> {
        editor.endEdit()
        let id = UUID()
        let save = Task { [self] in
            await editor.flush()
            guard self.leaving.removeValue(forKey: id) != nil else { return }
            if editor.isDirty || editor.status == .changedOnDisk {
                self.problems?.problem = Self.notSaved(editor)
            } else if editor.commitFailed, editor.hasUncommittedWrite {
                self.problems?.problem = Self.notCommitted(editor)
            }
        }
        leaving[id] = Leaving(editor: editor, save: save)
        return save
    }

    /// "Your changes to Platform standup were not saved. They are kept as a draft."
    static func notSaved(_ editor: MeetingFileEditor) -> WriteProblem {
        let title = editor.file.title ?? editor.fileURL.deletingPathExtension().lastPathComponent
        return WriteProblem(kind: editor.status == .changedOnDisk ? .stale : .failed,
                            title: "Your changes to \(title) were not saved",
                            message: "They are kept as a draft. Open the meeting again to save them.",
                            retryable: false)
    }

    /// "The change was written, but the git commit failed": the text is in the file, only its commit is missing.
    static func notCommitted(_ editor: MeetingFileEditor) -> WriteProblem {
        let title = editor.file.title ?? editor.fileURL.deletingPathExtension().lastPathComponent
        var details: String?
        if case .failed(let message) = editor.status { details = message }
        return WriteProblem(kind: .committedOnDiskOnly,
                            title: "Your changes to \(title) were saved but not committed",
                            message: "The change was written, but the git commit failed. The file's next commit "
                                + "will include it.",
                            details: details, retryable: false)
    }

    #if DEBUG
    /// Every editor this holder let go of has finished saving. For tests.
    func settled() async {
        while let save = leaving.values.first?.save { await save.value }
    }

    /// How many editors are still saving as they leave. For tests.
    var leavingCount: Int { leaving.count }

    private struct Made { weak var editor: MeetingFileEditor? }
    /// Every editor a holder made, while it lives: tests reach the editor a hosted page made through it.
    private static var made: [Made] = []

    /// The live editor a holder made for `fileURL`, the latest first. For tests.
    static func madeEditor(for fileURL: URL) -> MeetingFileEditor? {
        made.removeAll { $0.editor == nil }
        let url = fileURL.resolvingSymlinksInPath()
        return made.last { $0.editor?.fileURL == url }?.editor
    }
    #endif
}
