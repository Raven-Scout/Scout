import Foundation

/// Every meeting series the vault holds: the rows of the meetings registry (`knowledge-base/meetings.md`) and the
/// `knowledge-base/<space>/meetings/<slug>/` folders, with each folder's dated files
/// (`YYYY-MM-DD.md`). No engine command lists meetings; the folder shape is the meeting-prep phase's and the
/// layout fixture's `space_paths.meetings`. It reads the filesystem only, so it works before the knowledge-base
/// index is built.
nonisolated struct MeetingsCatalog: Equatable, Sendable {
    /// What a meetings row shows of a dated file, read from it.
    struct Summary: Equatable, Sendable {
        let title: String?
        let time: String?
        let hasSynthesis: Bool
        let noteCount: Int

        init(_ file: MeetingFile) {
            title = file.title
            time = file.time
            hasSynthesis = !file.synthesis.isEmpty
            noteCount = file.noteCount
        }
    }

    /// One dated meeting file.
    struct Meeting: Equatable, Sendable, Identifiable {
        /// Vault-relative, e.g. "knowledge-base/work/meetings/platform-standup/2026-12-08.md".
        let path: String
        let space: String
        let slug: String
        let date: String
        /// Read for today's meetings and each series' newest `readPerSeries`; else nil.
        let summary: Summary?
        var id: String { path }
    }

    struct Series: Equatable, Sendable, Identifiable {
        let slug: String
        let space: String
        /// The registry link's alias, else the home file's `# ` title, else the slug.
        let name: String
        /// The registry row's Calendar match cell; nil for a folder with no registry row.
        let match: String?
        /// Newest first; every dated file counted, only the newest read.
        let meetings: [Meeting]
        var id: String { space + "/" + slug }
    }

    struct RegistryRow: Equatable, Sendable {
        let slug: String
        let name: String
        let space: String
        let match: String?
    }

    static let readPerSeries = 10
    /// Registry order, then folders without a row by name.
    let series: [Series]
    /// Files named `today`, by `**Time:**` (no time last, then by name).
    let today: [Meeting]
    /// Space keys that have a series, in first-seen order.
    let spaces: [String]

    static let empty = MeetingsCatalog(series: [], today: [], spaces: [])

    // A literal pattern, so the force try cannot fail.
    private static let datedFile = try! NSRegularExpression(pattern: #"^\d{4}-\d{2}-\d{2}\.md$"#)
    private static let clockTime = try! NSRegularExpression(pattern: #"^(\d{1,2}):(\d{2})"#)

    /// Blocking file reads: call it off the main actor. A missing knowledge base or registry gives what the
    /// folders give; nothing at all gives `empty`. A cancelled task gets `empty`.
    static func load(scoutDirectory: URL, today: String) -> MeetingsCatalog {
        let registryURL = scoutDirectory.appendingPathComponent(VaultLayout.meetingsRegistry)
        let rows = (try? String(contentsOf: registryURL, encoding: .utf8)).map(registry) ?? []
        var folders = seriesFolders(scoutDirectory: scoutDirectory)
        if Task.isCancelled { return .empty }

        func take(space: String?, slug: String) -> Folder? {
            guard let index = folders.firstIndex(where: { $0.slug == slug && (space == nil || $0.space == space) })
            else { return nil }
            return folders.remove(at: index)
        }

        var series: [Series] = []
        var todays: [(meeting: Meeting, name: String)] = []
        func add(slug: String, space: String, registered: String?, match: String?, folder: Folder?) {
            let name = registered ?? folder.flatMap { homeTitle($0, scoutDirectory: scoutDirectory) } ?? slug
            let meetings = (folder?.dates ?? []).enumerated().map { index, date in
                let path = (folder?.path ?? "") + "/" + date + ".md"
                let read = index < readPerSeries || date == today
                let fileSummary = read ? summary(at: path, scoutDirectory: scoutDirectory) : nil
                return Meeting(path: path, space: space, slug: slug, date: date, summary: fileSummary)
            }
            todays += meetings.filter { $0.date == today }.map { ($0, name) }
            series.append(Series(slug: slug, space: space, name: name, match: match, meetings: meetings))
        }

        for row in rows {
            if Task.isCancelled { return .empty }
            // A row filed under another space than its folder still finds the folder.
            let folder = take(space: row.space, slug: row.slug) ?? take(space: nil, slug: row.slug)
            // A row without an alias is named like a folder: by its home file, else its slug.
            let registered = row.name == row.slug ? nil : row.name
            add(slug: row.slug, space: folder?.space ?? row.space, registered: registered, match: row.match, folder: folder)
        }
        let unregisteredStart = series.count
        for folder in folders {
            if Task.isCancelled { return .empty }
            add(slug: folder.slug, space: folder.space, registered: nil, match: nil, folder: folder)
        }
        series[unregisteredStart...].sort { $0.name.localizedStandardCompare($1.name) == .orderedAscending }

        guard !series.isEmpty else { return .empty }
        var spaces: [String] = []
        for item in series where !spaces.contains(item.space) { spaces.append(item.space) }
        let byTime = todays.sorted { a, b in
            let ta = minutes(a.meeting.summary?.time), tb = minutes(b.meeting.summary?.time)
            if ta != tb { return (ta ?? .max) < (tb ?? .max) }
            return a.name.localizedStandardCompare(b.name) == .orderedAscending
        }.map(\.meeting)
        return MeetingsCatalog(series: series, today: byTime, spaces: spaces)
    }

    /// "## Active Recurring Meetings" rows of `knowledge-base/meetings.md`: Meeting | Space | Calendar match.
    /// The slug is the Meeting cell's first wikilink's last path component (`noteName`), else the cell's text
    /// lowercased with runs of non-alphanumerics as "-"; the name is the link's alias, else its text.
    static func registry(_ text: String) -> [RegistryRow] {
        var inSection = false
        var headers: [String]?
        var rows: [RegistryRow] = []
        for raw in text.split(separator: "\n", omittingEmptySubsequences: false) {
            let line = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if line.hasPrefix("#") {
                if inSection { break }
                inSection = line.drop { $0 == "#" }.trimmingCharacters(in: .whitespaces)
                    .caseInsensitiveCompare("Active Recurring Meetings") == .orderedSame
                continue
            }
            guard inSection, line.count >= 2, line.hasPrefix("|"), line.hasSuffix("|") else { continue }
            // Obsidian escapes a wikilink's alias pipe inside a table cell.
            let cells = splitTableCells(String(line.dropFirst().dropLast()))
                .map { $0.replacingOccurrences(of: "\\|", with: "|").trimmingCharacters(in: .whitespaces) }
            if cells.allSatisfy({ $0.range(of: #"^:?-+:?$"#, options: .regularExpression) != nil }) { continue }
            guard let columns = headers else {
                headers = cells.map { $0.lowercased() }
                continue
            }
            func cell(_ name: String) -> String? {
                guard let index = columns.firstIndex(of: name), index < cells.count else { return nil }
                return cells[index].isEmpty ? nil : cells[index]
            }
            guard let meeting = cell("meeting") else { continue }
            let slug: String, name: String
            if let link = FirstWikilink.first(in: meeting) {
                let target = BriefingBreadcrumb.noteName(link.target)
                slug = target
                name = link.alias.flatMap { $0.isEmpty ? nil : $0 } ?? target
            } else {
                slug = slugified(meeting)
                name = meeting
            }
            guard !slug.isEmpty else { continue }
            rows.append(RegistryRow(slug: slug, name: name, space: cell("space")?.lowercased() ?? "",
                                    match: cell("calendar match")))
        }
        return rows
    }

    /// A prep link ("platform-standup/2026-12-08", with or without ".md") or a vault-relative path to the dated
    /// file's vault-relative path, by the filesystem (one `fileExists` per space); nil when there is no file.
    static func resolve(_ target: String, scoutDirectory: URL) -> String? {
        let fm = FileManager.default
        var link = target.trimmingCharacters(in: .whitespaces)
        if let hash = link.firstIndex(of: "#") { link = String(link[..<hash]) }
        while link.hasPrefix("/") { link.removeFirst() }
        if !link.lowercased().hasSuffix(".md") { link += ".md" }
        let parts = link.split(separator: "/").map(String.init)
        guard parts.count >= 2, !parts.contains(".."), !parts.contains(".") else { return nil }

        if parts.first == VaultLayout.knowledgeBase, isFile(link, scoutDirectory: scoutDirectory) { return link }
        let tail = parts.suffix(2).joined(separator: "/")
        for space in spaceKeys(scoutDirectory: scoutDirectory) {
            let path = meetingsDir(space) + "/" + tail
            if fm.fileExists(atPath: scoutDirectory.appendingPathComponent(path).path) { return path }
        }
        return nil
    }

    /// The date of the dated file before `path` in its folder ("Last meeting"); nil for the first.
    static func lastMeeting(before path: String, scoutDirectory: URL) -> String? {
        let url = scoutDirectory.appendingPathComponent(path)
        let date = url.deletingPathExtension().lastPathComponent
        return datedFiles(in: url.deletingLastPathComponent()).first { $0 < date }
    }

    /// "work" -> "Work", "personal" -> "Personal", "svj" -> "Svj".
    static func spaceLabel(_ key: String) -> String {
        key.prefix(1).uppercased() + key.dropFirst()
    }

    // MARK: - Reading the folders

    private struct Folder {
        let space: String
        let slug: String
        /// Vault-relative folder path.
        let path: String
        /// Dated file names without ".md", newest first.
        let dates: [String]
    }

    private static func meetingsDir(_ space: String) -> String {
        VaultLayout.spaceMeetingsDir.replacingOccurrences(of: "{space}", with: space)
    }

    private static func subfolders(of url: URL) -> [String] {
        let fm = FileManager.default
        let names = (try? fm.contentsOfDirectory(atPath: url.path)) ?? []
        return names.filter { name in
            var isDir: ObjCBool = false
            return !name.hasPrefix(".")
                && fm.fileExists(atPath: url.appendingPathComponent(name).path, isDirectory: &isDir) && isDir.boolValue
        }.sorted()
    }

    /// `knowledge-base/<key>/` folders that hold a meetings folder, by name.
    private static func spaceKeys(scoutDirectory: URL) -> [String] {
        subfolders(of: scoutDirectory.appendingPathComponent(VaultLayout.knowledgeBase)).filter { key in
            var isDir: ObjCBool = false
            let url = scoutDirectory.appendingPathComponent(meetingsDir(key))
            return FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir) && isDir.boolValue
        }
    }

    private static func seriesFolders(scoutDirectory: URL) -> [Folder] {
        spaceKeys(scoutDirectory: scoutDirectory).flatMap { space in
            let dir = meetingsDir(space)
            return subfolders(of: scoutDirectory.appendingPathComponent(dir)).map { slug in
                let path = dir + "/" + slug
                return Folder(space: space, slug: slug, path: path,
                              dates: datedFiles(in: scoutDirectory.appendingPathComponent(path)))
            }
        }
    }

    /// Dated file names in `folder` without ".md", newest first.
    private static func datedFiles(in folder: URL) -> [String] {
        let names = (try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? []
        return names.filter { name in
            datedFile.firstMatch(in: name, range: NSRange(name.startIndex..., in: name)) != nil
        }.map { String($0.dropLast(3)) }.sorted(by: >)
    }

    private static func isFile(_ path: String, scoutDirectory: URL) -> Bool {
        var isDir: ObjCBool = false
        let exists = FileManager.default.fileExists(
            atPath: scoutDirectory.appendingPathComponent(path).path, isDirectory: &isDir
        )
        return exists && !isDir.boolValue
    }

    private static func summary(at path: String, scoutDirectory: URL) -> Summary? {
        guard let text = try? String(contentsOf: scoutDirectory.appendingPathComponent(path), encoding: .utf8)
        else { return nil }
        return Summary(MeetingFile(text: text))
    }

    /// The home file's (`<slug>/<slug>.md`) `# ` title.
    private static func homeTitle(_ folder: Folder, scoutDirectory: URL) -> String? {
        let url = scoutDirectory.appendingPathComponent(folder.path + "/" + folder.slug + ".md")
        guard let text = try? String(contentsOf: url, encoding: .utf8) else { return nil }
        let title = MeetingFile(text: text).title?.trimmingCharacters(in: .whitespaces)
        return title?.isEmpty == false ? title : nil
    }

    /// "9:30" and "09:30" -> 570; nil when the time does not start with H:MM.
    private static func minutes(_ time: String?) -> Int? {
        guard let time,
              let m = clockTime.firstMatch(in: time, range: NSRange(time.startIndex..., in: time)),
              let h = Range(m.range(at: 1), in: time).flatMap({ Int(time[$0]) }),
              let mm = Range(m.range(at: 2), in: time).flatMap({ Int(time[$0]) }) else { return nil }
        return h * 60 + mm
    }

    /// "Release review" -> "release-review".
    private static func slugified(_ text: String) -> String {
        text.lowercased()
            .replacingOccurrences(of: #"[^\p{L}\p{N}]+"#, with: "-", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: "-"))
    }
}
