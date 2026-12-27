import Foundation

/// Where Scout keeps things in a vault (layout v2, ADR 0011). The engine owns the layout and publishes it as
/// `scoutctl vault layout --json`; until the app reads that command (the app redesign epic), these constants
/// are pinned to its contract fixture by `VaultLayoutContractTests`, so they can't drift from the engine.
/// Every path is vault-relative. A constant is here because the app uses it: add one with its pin when a new
/// path is needed, and remove it when its last reader goes.
nonisolated enum VaultLayout {
    // Scout's system
    static let brainDir = "scout/brain"
    static let scriptsDir = "scout/scripts"

    // Scout's records of its own runs
    static let recordsDir = "scout/records"
    static let wishlistDir = "scout/records/wishlist"
    static let mistakeAudit = "scout/records/scout-mistake-audit.md"

    // What Scout knows
    static let knowledgeBase = "knowledge-base"
    static let peopleIndex = "knowledge-base/people.md"
    /// The meetings registry: every series Scout tracks. Pinned to `meetings_registry` in the layout fixture.
    static let meetingsRegistry = "knowledge-base/meetings.md"
    static let reviewQueue = "knowledge-base/review-queue.md"
    /// The Lab's folder. Scout-wide: it is in no space (`reservedSpaceKeys` has its name).
    static let labDir = "knowledge-base/lab"
    /// The space a new vault files notes in by default. The app doesn't read the registry yet, so the Projects
    /// hub link points at this space's index and the tree lists this space first.
    static let defaultSpace = "work"
    static let defaultProjectsIndex = "knowledge-base/work/projects/projects.md"
    /// A space's meetings folder; "{space}" is the space key. Pinned to `space_paths.meetings` in the layout fixture.
    static let spaceMeetingsDir = "knowledge-base/{space}/meetings"
    /// The folders a space keeps its notes in, `knowledge-base/<space>/<kind>/`.
    static let spaceKinds: Set<String> = ["projects", "topics", "sources", "meetings", "people", "organizations"]
    /// Knowledge-base folder names that are never a space: the Scout-wide folders and the v1 folder names.
    /// The user-input folder's name is one of them (`inboxDir`, below: see the note there on the literal).
    static let reservedSpaceKeys: Set<String> = [
        "people", "organizations", "ontology", "decisions-log", "review-queue", "research-queue",
        "recurring-tasks", "from-agents", "lab", "projects", "topics", "sources", "meetings", inboxDir,
    ]

    // Generated and user input
    static let actionItemsDir = "action-items"
    static let actionItemsArchiveDir = "action-items/archive"
    static let contextNotesDir = "action-items/context"
    static let inbox = "inbox/inbox.md"
    /// The answers inbox: the owner's answers to Scout's questions, written by `scoutctl questions`.
    static let answersInbox = "inbox/answers.md"
    /// The user-input folder, derived from the inbox path: InboxReviewTests allows the bare folder word as a string
    /// literal only in InboxReviewService.
    static let inboxDir = String(inbox.split(separator: "/")[0])

    /// Where the same things were on layout v1, for a vault that hasn't moved and for commits made before the
    /// move (`_V1_PATHS` in the engine's `scout/layout.py`; the contract fixture is a v2 vault, so these have no pin).
    enum V1 {
        static let scriptsDir = "scripts"
        static let wishlistDir = "docs/wishlist"
        static let mistakeAudit = "knowledge-base/scout-mistake-audit.md"
    }

    // MARK: - What a vault has on disk

    /// 2 when `scout/brain/` exists and either holds a real `SKILL.md` or there is no real `SKILL.md` at the
    /// vault root, else 1: the engine's `layout.layout_version`. The disk decides, never the config.
    static func version(of vault: URL, fileManager: FileManager = .default) -> Int {
        func kind(_ url: URL) -> FileAttributeType? {
            (try? fileManager.attributesOfItem(atPath: url.path))?[.type] as? FileAttributeType
        }
        let brain = vault.appendingPathComponent(brainDir)
        guard kind(brain) == .typeDirectory else { return 1 }
        if kind(brain.appendingPathComponent("SKILL.md")) == .typeRegular { return 2 }
        return kind(vault.appendingPathComponent("SKILL.md")) == .typeRegular ? 1 : 2
    }

    /// The spaces a vault has, as the app can tell from disk: on layout v2, each folder at the top of the
    /// knowledge base that isn't a reserved name and holds at least one of the per-space folders. Lowercased.
    /// Empty on layout v1. A registered space with no notes yet has none of those folders and isn't listed.
    static func spaces(of vault: URL, fileManager: FileManager = .default) -> Set<String> {
        guard version(of: vault, fileManager: fileManager) == 2 else { return [] }
        let kb = vault.appendingPathComponent(knowledgeBase)
        let names = (try? fileManager.contentsOfDirectory(atPath: kb.path)) ?? []
        var found = Set<String>()
        for name in names where !name.hasPrefix(".") && !reservedSpaceKeys.contains(name.lowercased()) {
            let folder = kb.appendingPathComponent(name)
            let holdsAKind = spaceKinds.contains { kind in
                var isDir: ObjCBool = false
                return fileManager.fileExists(atPath: folder.appendingPathComponent(kind).path, isDirectory: &isDir)
                    && isDir.boolValue
            }
            if holdsAKind { found.insert(name.lowercased()) }
        }
        return found
    }
}
