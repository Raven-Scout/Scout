import Foundation

/// The Lab's pages (`knowledge-base/lab/`) are read-only in the Knowledge
/// Base. The Lab tab changes them, through the engine (`LabWriter`).
///
/// Why: research runs act only on owner comments the engine has a record of,
/// and that record can't see a deletion. A comment deleted by editing the page
/// could be pasted back by a run and read as the owner's again; renaming a
/// thread's page would quietly unverify every comment on it. So the Knowledge
/// Base reads, maps, searches and follows links into Lab pages, but never
/// edits, drafts, deletes, renames or rewrites links in them.
///
/// `KnowledgeBaseFileWriter` is the choke point (every KB write goes through
/// it and refuses a Lab path); `KBDraftStore` keeps no draft for one; the
/// editor shows `notice` instead of its edit controls.
nonisolated enum KBLabPages {
    /// The Lab's folder, relative to the Scout folder.
    static let folder = "knowledge-base/lab"

    /// What the editor says on a Lab page.
    static let notice = "Lab pages are changed from the Lab tab."

    /// Whether `relativePath` (relative to the Scout folder, as the tree and
    /// the index have it) is the Lab folder or inside it. Case-insensitive:
    /// the Mac's disk is, so `knowledge-base/LAB/x.md` is the same file.
    static func contains(relativePath: String) -> Bool {
        var path = relativePath.lowercased()
        while path.hasPrefix("./") { path.removeFirst(2) }
        while path.hasSuffix("/") { path.removeLast() }
        return path == folder || path.hasPrefix(folder + "/")
    }

    /// Whether `url` is the Lab folder or inside it, inside `scoutDirectory`.
    /// Symlinks are resolved both on the whole path and on its folder (a
    /// rename's destination doesn't exist yet), and either landing in the Lab
    /// counts: a note that is a symlink into the Lab is a Lab page too.
    static func contains(_ url: URL, scoutDirectory: URL) -> Bool {
        let root = scoutDirectory.resolvingSymlinksInPath().standardizedFileURL.path
        let whole = url.resolvingSymlinksInPath().standardizedFileURL.path
        let viaFolder = url.deletingLastPathComponent().resolvingSymlinksInPath().standardizedFileURL
            .appendingPathComponent(url.lastPathComponent).path
        return [whole, viaFolder, url.standardizedFileURL.path].contains { path in
            relative(path, to: root).map { contains(relativePath: $0) } ?? false
        }
    }

    /// Whether `url` lies in some Scout folder's Lab: a `knowledge-base/lab`
    /// pair anywhere in its path. For callers that don't know the Scout
    /// folder (the app-wide draft store); a folder that happens to nest
    /// another `knowledge-base/lab` inside the vault is read-only there too.
    static func looksLikeLabPath(_ url: URL) -> Bool {
        let parts = url.standardizedFileURL.pathComponents.map { $0.lowercased() }
        guard parts.count >= 2 else { return false }
        for i in 0..<(parts.count - 1) where parts[i] == "knowledge-base" && parts[i + 1] == "lab" {
            return true
        }
        return false
    }

    private static func relative(_ path: String, to root: String) -> String? {
        let prefix = root.hasSuffix("/") ? root : root + "/"
        guard path.lowercased().hasPrefix(prefix.lowercased()) else { return nil }
        return String(path.dropFirst(prefix.count))
    }
}
