import Foundation
import Observation

/// One `MeetingFileEditor` per meeting page on the Daily Briefing's stack, kept outside the page view. Only the
/// page on top is drawn, so a page with a page pushed over it is thrown away and drawn again on Back; its editor
/// stays here, with its unsaved text and its pending save, so Back never builds a second editor that reads the
/// disk while the first one is still saving.
///
/// Keyed by the page's id on the stack (`BriefingStack.pageIDs`): a meeting moved onto its file's path keeps its
/// id, so it keeps its editor. When the id leaves the stack (`keep(pages:)`, on each stack change) the editor's
/// open edit is closed, its text saved, and only then is it dropped.
@MainActor @Observable
final class MeetingEditors {
    private var editors: [Int: MeetingFileEditor] = [:]
    /// Saves of editors this holder let go of, for `settled()`.
    @ObservationIgnored private var leaving: [Task<Void, Never>] = []

    /// The editor the page `page` has, if any.
    func editor(for page: Int) -> MeetingFileEditor? { editors[page] }

    /// The page's editor for `fileURL`: the one it has, else one from `make` (which loads it). One the page has
    /// for another file is saved, never dropped with unsaved text, and replaced.
    func editor(for page: Int, fileURL: URL, make: () -> MeetingFileEditor) -> MeetingFileEditor {
        if let kept = editors[page] {
            if kept.fileURL == fileURL.resolvingSymlinksInPath() { return kept }
            save(kept)
        }
        let made = make()
        editors[page] = made
        return made
    }

    /// After a stack change: each editor whose page is not in `pages` has its edit closed and its text saved,
    /// then is dropped. The returned task ends when they are.
    @discardableResult
    func keep(pages: some Sequence<Int>) -> Task<Void, Never> {
        let kept = Set(pages)
        let gone = editors.filter { !kept.contains($0.key) }
        return Task {
            for (page, editor) in gone {
                await flushed(editor)
                if editors[page] === editor { editors[page] = nil }
            }
        }
    }

    private func save(_ editor: MeetingFileEditor) {
        leaving.append(Task { await flushed(editor) })
    }

    private func flushed(_ editor: MeetingFileEditor) async {
        editor.endEdit()
        await editor.flush()
    }

    /// Every editor this holder let go of has saved. For tests.
    func settled() async {
        while let task = leaving.first {
            await task.value
            leaving.removeFirst()
        }
    }
}
