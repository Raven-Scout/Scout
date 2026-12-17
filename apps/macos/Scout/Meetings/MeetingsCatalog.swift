import Foundation

/// Every meeting series the vault holds: the rows of the meetings registry (`knowledge-base/meetings.md`) and the
/// `knowledge-base/<space>/meetings/<slug>/` folders, with each folder's dated files
/// (`YYYY-MM-DD.md`). No engine command lists meetings; the folder shape is the meeting-prep phase's and the
/// layout fixture's `space_paths.meetings`. It reads the filesystem only, so it works before the knowledge-base
/// index is built. Symbolic links are never followed: a linked space, series folder or dated file is skipped.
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
        /// The registry row's Calendar match cell; nil when the row has none or there is no row
        /// (`isRegistered` tells the two apart).
        let match: String?
        /// Whether a registry row names this series.
        let isRegistered: Bool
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
    /// Files named `today`, by `**Time:**` (no or unreadable time last, then by name).
    let today: [Meeting]
    /// Space keys that have a series, in first-seen order.
    let spaces: [String]

    static let empty = MeetingsCatalog(series: [], today: [], spaces: [])

    // Literal patterns, so the force tries cannot fail.
    private static let datedName = try! NSRegularExpression(pattern: #"^(\d{4})-(\d{2})-(\d{2})$"#)
    private static let clockTime = try! NSRegularExpression(
        pattern: #"^(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*([AaPp])\.?[Mm]\.?)?(?![\d:])"#
    )

    /// Reads the catalog on a detached task, never on the caller's actor. Nil when the calling task is cancelled
    /// (before, during or after the read), so a cancelled load is never taken for "no meetings".
    static func load(scoutDirectory: URL, today: String) async -> MeetingsCatalog? {
        let work = Task.detached(priority: .userInitiated) { scan(scoutDirectory: scoutDirectory, today: today) }
        let result = await withTaskCancellationHandler { await work.value } onCancel: { work.cancel() }
        return Task.isCancelled ? nil : result
    }

    /// The synchronous core of `load`: blocking file reads, for `load` and tests. A missing knowledge base or
    /// registry gives what the folders give; nothing at all gives `empty`. Nil when the task is cancelled.
    static func scan(scoutDirectory: URL, today: String) -> MeetingsCatalog? {
        let rows = registryRows(scoutDirectory: scoutDirectory)
        guard var folders = seriesFolders(scoutDirectory: scoutDirectory) else { return nil }

        func take(space: String?, slug: String) -> Folder? {
            guard let index = folders.firstIndex(where: { $0.slug == slug && (space == nil || $0.space == space) })
            else { return nil }
            return folders.remove(at: index)
        }

        var series: [Series] = []
        var todays: [(meeting: Meeting, name: String)] = []
        func add(slug: String, space: String, registered: String?, row: RegistryRow?, folder: Folder?) {
            let name = registered ?? folder.flatMap { homeTitle($0, scoutDirectory: scoutDirectory) } ?? slug
            let meetings = (folder?.dates ?? []).enumerated().map { index, date in
                let path = (folder?.path ?? "") + "/" + date + ".md"
                // A cancelled scan stops reading; the loops below return nil.
                let read = !Task.isCancelled && (index < readPerSeries || date == today)
                let fileSummary = read ? summary(at: path, scoutDirectory: scoutDirectory) : nil
                return Meeting(path: path, space: space, slug: slug, date: date, summary: fileSummary)
            }
            todays += meetings.filter { $0.date == today }.map { ($0, name) }
            series.append(Series(slug: slug, space: space, name: name, match: row?.match,
                                 isRegistered: row != nil, meetings: meetings))
        }

        for row in rows {
            if Task.isCancelled { return nil }
            // A row filed under another space than its folder still finds the folder.
            let folder = take(space: row.space, slug: row.slug) ?? take(space: nil, slug: row.slug)
            let space = folder?.space ?? row.space
            // A second row for the same series adds nothing: the first one names it.
            if series.contains(where: { $0.space == space && $0.slug == row.slug }) { continue }
            // A row without an alias is named like a folder: by its home file, else its slug.
            let registered = row.name == row.slug ? nil : row.name
            add(slug: row.slug, space: space, registered: registered, row: row, folder: folder)
        }
        let unregisteredStart = series.count
        for folder in folders {
            if Task.isCancelled { return nil }
            add(slug: folder.slug, space: folder.space, registered: nil, row: nil, folder: folder)
        }
        series[unregisteredStart...].sort { $0.name.localizedStandardCompare($1.name) == .orderedAscending }

        if Task.isCancelled { return nil }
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

    /// The meetings registry's rows; none when it is missing or unreadable.
    static func registryRows(scoutDirectory: URL) -> [RegistryRow] {
        let url = scoutDirectory.appendingPathComponent(VaultLayout.meetingsRegistry)
        return (try? String(contentsOf: url, encoding: .utf8)).map(registry) ?? []
    }

    /// The slug of the registry row whose name (its link's alias, else its text) is `name`, case ignored; nil
    /// when no row has that name.
    static func registrySlug(named name: String, in rows: [RegistryRow]) -> String? {
        let wanted = name.trimmingCharacters(in: .whitespaces)
        guard !wanted.isEmpty else { return nil }
        return rows.first { $0.name.caseInsensitiveCompare(wanted) == .orderedSame }?.slug
    }

    /// "## Active Recurring Meetings" rows of `knowledge-base/meetings.md`: Meeting | Space | Calendar match.
    /// The slug is the Meeting cell's first wikilink's last path component (`noteName`), else the cell's text
    /// lowercased with runs of non-alphanumerics as "-"; the name is the link's alias, else its text. A row with
    /// an empty or missing Space cell is filed under `VaultLayout.defaultSpace`.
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
            rows.append(RegistryRow(slug: slug, name: name,
                                    space: cell("space")?.lowercased() ?? VaultLayout.defaultSpace,
                                    match: cell("calendar match")))
        }
        return rows
    }

    /// A prep link's target ("platform-standup/2026-12-08", with or without ".md", a `#heading` or a `|alias`), a
    /// knowledge-base-relative `<space>/meetings/<slug>/<YYYY-MM-DD>` (the form the engine cites) or a
    /// vault-relative `knowledge-base/<space>/meetings/<slug>/<YYYY-MM-DD>.md` path to that dated file's
    /// vault-relative path, built from the names on disk (case as there). Pass a wikilink's target, not its raw
    /// `[[...]]` text. Anything else is nil: another shape, a `:` (a URL), `.` or `..`, a date that is not a
    /// real calendar date, a missing file, or a symbolic link on the way. A slug in several spaces, given
    /// without a space, resolves to the alphabetically first space that has the file.
    static func resolve(_ target: String, scoutDirectory: URL) -> String? {
        guard let parts = linkParts(target) else { return nil }
        if parts.count == 2 {
            for space in spaceKeys(scoutDirectory: scoutDirectory) ?? [] {
                if let path = datedFilePath(space: space, slug: parts[0], date: parts[1], scoutDirectory: scoutDirectory) {
                    return path
                }
            }
            return nil
        }
        // The knowledge-base-relative form is the vault-relative one without its first component.
        let prefix = VaultLayout.spaceMeetingsDir.split(separator: "/").map(String.init).first ?? ""
        let full = parts.count == VaultLayout.spaceMeetingsDir.split(separator: "/").count + 1 ? [prefix] + parts : parts
        guard let shaped = shapedPath(full) else { return nil }
        return datedFilePath(space: shaped.space, slug: shaped.slug, date: shaped.date, scoutDirectory: scoutDirectory)
    }

    /// The date of the dated file before `path` in its folder ("Last meeting"); nil for the first, and for a path
    /// `resolve` would not give.
    static func lastMeeting(before path: String, scoutDirectory: URL) -> String? {
        guard let parts = linkParts(path), let shaped = shapedPath(parts),
              let real = datedFilePath(space: shaped.space, slug: shaped.slug, date: shaped.date,
                                       scoutDirectory: scoutDirectory)
        else { return nil }
        let folder = scoutDirectory.appendingPathComponent(real).deletingLastPathComponent()
        return datedFiles(in: folder)?.first { $0 < shaped.date }
    }

    /// "work" -> "Work", "personal" -> "Personal", "svj" -> "Svj".
    static func spaceLabel(_ key: String) -> String {
        key.prefix(1).uppercased() + key.dropFirst()
    }

    // MARK: - Paths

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

    /// A target's path components, its `|alias`, `#heading` and trailing ".md" stripped; nil for a URL, an
    /// absolute path, or an empty, `.` or `..` component.
    private static func linkParts(_ target: String) -> [String]? {
        var link = target.trimmingCharacters(in: .whitespaces)
        if let bar = link.firstIndex(of: "|") { link = String(link[..<bar]) }
        if let hash = link.firstIndex(of: "#") { link = String(link[..<hash]) }
        link = link.trimmingCharacters(in: .whitespaces)
        if link.lowercased().hasSuffix(".md") { link = String(link.dropLast(3)) }
        guard !link.contains(":"), !link.contains("\\"), !link.hasPrefix("/") else { return nil }
        let parts = link.split(separator: "/", omittingEmptySubsequences: false).map(String.init)
        guard parts.allSatisfy({ !$0.isEmpty && $0 != "." && $0 != ".." }) else { return nil }
        return parts
    }

    /// The space, slug and date of components shaped `spaceMeetingsDir` + slug + date.
    private static func shapedPath(_ parts: [String]) -> (space: String, slug: String, date: String)? {
        let template = VaultLayout.spaceMeetingsDir.split(separator: "/").map(String.init)
        guard parts.count == template.count + 2 else { return nil }
        var space: String?
        for (part, expected) in zip(parts, template) {
            if expected == "{space}" { space = part } else if part.caseInsensitiveCompare(expected) != .orderedSame { return nil }
        }
        guard let space else { return nil }
        return (space, parts[parts.count - 2], parts[parts.count - 1])
    }

    /// `knowledge-base/<space>/meetings/<slug>/<date>.md` with the names as on disk, when every folder on the way
    /// and the file are real (not links) and the date is a real calendar date.
    private static func datedFilePath(space: String, slug: String, date: String, scoutDirectory: URL) -> String? {
        guard isDate(date), !slug.contains("."), !slug.contains("/"),
              let realSpace = spaceKeys(scoutDirectory: scoutDirectory)?
                .first(where: { $0.caseInsensitiveCompare(space) == .orderedSame })
        else { return nil }
        let dir = meetingsDir(realSpace)
        guard let realSlug = entries(in: scoutDirectory.appendingPathComponent(dir), directories: true)?
                .first(where: { $0.caseInsensitiveCompare(slug) == .orderedSame }),
              datedFiles(in: scoutDirectory.appendingPathComponent(dir + "/" + realSlug))?.contains(date) == true
        else { return nil }
        return dir + "/" + realSlug + "/" + date + ".md"
    }

    // MARK: - Reading the folders

    /// Names in `url` that are directories (or regular files), never hidden, never symbolic links; sorted.
    /// Nil when the task is cancelled.
    private static func entries(in url: URL, directories: Bool) -> [String]? {
        let keys: [URLResourceKey] = [.isSymbolicLinkKey, .isDirectoryKey, .isRegularFileKey]
        let items = (try? FileManager.default.contentsOfDirectory(
            at: url, includingPropertiesForKeys: keys, options: [.skipsHiddenFiles]
        )) ?? []
        var names: [String] = []
        for item in items {
            if Task.isCancelled { return nil }
            guard let values = try? item.resourceValues(forKeys: Set(keys)),
                  values.isSymbolicLink != true,
                  directories ? values.isDirectory == true : values.isRegularFile == true
            else { continue }
            names.append(item.lastPathComponent)
        }
        return names.sorted()
    }

    /// `knowledge-base/<key>/` folders that hold a meetings folder, by name. Nil when the task is cancelled.
    private static func spaceKeys(scoutDirectory: URL) -> [String]? {
        guard let keys = entries(in: scoutDirectory.appendingPathComponent(VaultLayout.knowledgeBase), directories: true)
        else { return nil }
        var spaces: [String] = []
        for key in keys {
            let meetings = scoutDirectory.appendingPathComponent(meetingsDir(key))
            guard let values = try? meetings.resourceValues(forKeys: [.isSymbolicLinkKey, .isDirectoryKey]),
                  values.isSymbolicLink != true, values.isDirectory == true else { continue }
            spaces.append(key)
        }
        return spaces
    }

    /// Every series folder of every space. Nil when the task is cancelled.
    private static func seriesFolders(scoutDirectory: URL) -> [Folder]? {
        guard let spaces = spaceKeys(scoutDirectory: scoutDirectory) else { return nil }
        var folders: [Folder] = []
        for space in spaces {
            let dir = meetingsDir(space)
            guard let slugs = entries(in: scoutDirectory.appendingPathComponent(dir), directories: true) else { return nil }
            for slug in slugs {
                let path = dir + "/" + slug
                guard let dates = datedFiles(in: scoutDirectory.appendingPathComponent(path)) else { return nil }
                folders.append(Folder(space: space, slug: slug, path: path, dates: dates))
            }
        }
        return folders
    }

    /// Dated file names in `folder` without ".md", newest first: regular files (not links, not folders) whose
    /// name is a real calendar date. Nil when the task is cancelled.
    private static func datedFiles(in folder: URL) -> [String]? {
        guard let names = entries(in: folder, directories: false) else { return nil }
        return names.filter { $0.hasSuffix(".md") }.map { String($0.dropLast(3)) }.filter(isDate).sorted(by: >)
    }

    /// "2026-12-08" is a date; "2026-99-99" and "2026-02-30" are not.
    private static func isDate(_ text: String) -> Bool {
        guard let m = datedName.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)) else { return false }
        let numbers = (1...3).compactMap { Range(m.range(at: $0), in: text).flatMap { Int(text[$0]) } }
        guard numbers.count == 3 else { return false }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return DateComponents(calendar: calendar, year: numbers[0], month: numbers[1], day: numbers[2]).isValidDate
    }

    private static func summary(at path: String, scoutDirectory: URL) -> Summary? {
        guard let text = try? String(contentsOf: scoutDirectory.appendingPathComponent(path), encoding: .utf8)
        else { return nil }
        return Summary(MeetingFile(text: text))
    }

    /// The home file's (`<slug>/<slug>.md`) `# ` title, when the home file is a regular file.
    private static func homeTitle(_ folder: Folder, scoutDirectory: URL) -> String? {
        let url = scoutDirectory.appendingPathComponent(folder.path + "/" + folder.slug + ".md")
        guard let values = try? url.resourceValues(forKeys: [.isSymbolicLinkKey, .isRegularFileKey]),
              values.isSymbolicLink != true, values.isRegularFile == true,
              let text = try? String(contentsOf: url, encoding: .utf8) else { return nil }
        let title = MeetingFile(text: text).title?.trimmingCharacters(in: .whitespaces)
        return title?.isEmpty == false ? title : nil
    }

    /// Minutes after midnight, seconds ignored: "9:30", "09:30" and "9:30:00" -> 570, "2:30 PM" -> 870, "12:00 AM" -> 0. Nil for no time or
    /// one out of range ("24:00", "99:99", "13:00 PM").
    private static func minutes(_ time: String?) -> Int? {
        guard let time = time?.trimmingCharacters(in: .whitespaces),
              let m = clockTime.firstMatch(in: time, range: NSRange(time.startIndex..., in: time)),
              let hour = Range(m.range(at: 1), in: time).flatMap({ Int(time[$0]) }),
              let minute = Range(m.range(at: 2), in: time).flatMap({ Int(time[$0]) }),
              minute < 60,
              Range(m.range(at: 3), in: time).flatMap({ Int(time[$0]) }).map({ $0 < 60 }) ?? true
        else { return nil }
        guard let marker = Range(m.range(at: 4), in: time).map({ time[$0].lowercased() }) else {
            return hour < 24 ? hour * 60 + minute : nil
        }
        guard (1...12).contains(hour) else { return nil }
        return (hour % 12 + (marker == "p" ? 12 : 0)) * 60 + minute
    }

    /// "Release review" -> "release-review".
    static func slugified(_ text: String) -> String {
        text.lowercased()
            .replacingOccurrences(of: #"[^\p{L}\p{N}]+"#, with: "-", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: "-"))
    }
}
