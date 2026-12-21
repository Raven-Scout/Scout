import AppKit
import Combine
import SwiftUI
import Testing
@testable import Scout

/// A page over the Daily Briefing list, read from the rendered tree: its breadcrumb and pager, the list
/// hidden from VoiceOver under it, and an action item that has left the day file.
@MainActor
@Suite("Briefing pages render", .serialized)
struct BriefingPageRenderTests {
    private nonisolated static let day = "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Book the room\n"
    /// Gregorian in the machine's zone: the day files are named in it (`ActionItemsDay`).
    private static let calendar: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = .current
        return c
    }()
    private static let replyToPriya = ActionItemKey(tag: "XI7391", subject: "Reply to Priya", place: 0)

    /// `today`: the day the file is written for; a test that also shows that day passes the same date as `now`.
    private func vault(_ text: String = day, alsoYesterday: Bool = false,
                       today: Date = ActionItemsDay.today()) async throws -> SmokeVault {
        let vault = try SmokeVault()
        var days = [today]
        if alsoYesterday { days.append(Self.yesterday) }
        for day in days {
            try text.write(to: vault.state.actionItemsDirectory
                .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: day)).md"),
                           atomically: true, encoding: .utf8)
        }
        await vault.state.actionItemsDocumentService.load(date: today)
        return vault
    }

    private func view(_ vault: SmokeVault, route: BriefingRoute?, writes: ActionItemWrites? = nil,
                      startingOn: Date? = nil, now: Date? = nil) -> some View {
        ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                        actionItemsDirectory: vault.state.actionItemsDirectory,
                        startingOn: startingOn, startingRoute: route, writes: writes,
                        now: { now ?? ActionItemsDay.today() })
            .environment(\.locale, Locale(identifier: "en_US"))
            .environment(\.calendar, Self.calendar)
            .environmentObject(vault.state.actionItemsDocumentService)
            .environmentObject(vault.state.actionItemsWriterBox)
            .environmentObject(vault.state.actionItemsEnvState)
            .environmentObject(vault.state.displayProfileService)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
            .environmentObject(vault.state.knowledgeBaseWriterBox)
    }

    private func nodes(_ vault: SmokeVault, route: BriefingRoute?, startingOn: Date? = nil,
                       now: Date? = nil) async -> [AccessibilityTree.Node] {
        await AccessibilityTree.nodes(of: view(vault, route: route, startingOn: startingOn, now: now),
                                      size: CGSize(width: 1280, height: 860))
    }

    /// The page's tree once `condition` holds: for a page that finds its note off the main actor.
    private func nodes(_ vault: SmokeVault, route: BriefingRoute,
                       until condition: @escaping ([AccessibilityTree.Node]) -> Bool) async
        -> [AccessibilityTree.Node] {
        let tree = await LiveAccessibilityTree(view(vault, route: route, startingOn: nil, now: nil),
                                               size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        return await tree.nodes(until: condition, timeout: .seconds(10))
    }

    // MARK: The action item page

    /// Today's file with one open action item that has a context note, and one done.
    private static let pageDay =
        "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n\n## ✅ Done\n- [x] [#IOTA] Book the room\n"
    private static let bookTheRoom = ActionItemKey(tag: "IOTA", subject: "Book the room", place: 0)
    private static let yesterday = Calendar.current.date(byAdding: .day, value: -1, to: ActionItemsDay.today())!

    private func pageVault(alsoYesterday: Bool = false) async throws -> SmokeVault {
        let vault = try await vault(Self.pageDay, alsoYesterday: alsoYesterday)
        let context = vault.root.appendingPathComponent("action-items/context")
        try FileManager.default.createDirectory(at: context, withIntermediateDirectories: true)
        try "---\nupdated: 2026-12-08\n---\nWaiting on [[people/sam]] for the numbers.\n"
            .write(to: context.appendingPathComponent("XI7391.md"), atomically: true, encoding: .utf8)
        return vault
    }

    /// A button by its title: the label is the title, or starts with it and a keycap.
    private func button(_ title: String, in nodes: [AccessibilityTree.Node]) -> AccessibilityTree.Node? {
        nodes.first { $0.role == "AXButton" && ($0.label == title || $0.label.hasPrefix(title + " ")) }
    }

    @Test func todaysItemPageCanBeActedOn() async throws {
        let vault = try await pageVault(); defer { vault.tearDown() }
        // The context note is read off the main actor: wait for it, not a fixed time (CI's runner is slow).
        let nodes = await nodes(vault, route: .item(Self.replyToPriya),
                                until: { $0.shows("linked in the context note") && $0.shows("updated December 8, 2026") })
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(button("Done", in: nodes)?.isEnabled == true, "\(dump)")
        // The twin of the earlier day's: today's page has its comment box, in the same harness.
        #expect(nodes.contains { $0.role == "AXTextArea" }, "today's page has no comment box:\n\(dump)")
        #expect(button("Snooze", in: nodes)?.isEnabled == true, "\(dump)")
        #expect(button("Start an agent session", in: nodes) == nil, "\(dump)")
        #expect(!nodes.contains { $0.label == "Launch in Claude" }, "\(dump)")
        #expect(nodes.contains { $0.role == "AXButton" && $0.label.contains("Copy") }, "\(dump)")
        for text in ["Context note", "action-items/context/XI7391.md", "updated December 8, 2026", "Waiting on",
                     "Linked notes", "sam", "linked in the context note", "Details", "Priority"] {
            #expect(nodes.shows(text), "\(text) missing:\n\(dump)")
        }
        #expect(!nodes.shows("Read only"), "\(dump)")
    }

    @Test func anEarlierDaysItemPageIsReadOnly() async throws {
        let vault = try await pageVault(alsoYesterday: true); defer { vault.tearDown() }
        await vault.state.actionItemsDocumentService.load(date: Self.yesterday)
        let nodes = await nodes(vault, route: .item(Self.replyToPriya), startingOn: Self.yesterday)
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("Read only: this is "), "\(dump)")
        #expect(button("Open on today", in: nodes) != nil, "\(dump)")
        #expect(button("Done", in: nodes) == nil, "an earlier day offers Done:\n\(dump)")
        #expect(button("Snooze", in: nodes) == nil, "an earlier day offers Snooze:\n\(dump)")
        // Copy stays after the read-only line.
        #expect(nodes.contains { $0.role == "AXButton" && $0.label.contains("Copy") }, "no Copy:\n\(dump)")
        #expect(!nodes.contains { $0.label == "Launch in Claude" }, "\(dump)")
        #expect(button("Start an agent session", in: nodes) == nil, "\(dump)")
        // The prototype has no comment box on an earlier day.
        #expect(!nodes.contains { $0.role == "AXTextArea" }, "an earlier day offers a comment box:\n\(dump)")
    }

    /// An action item with every kind of reference, a named workstream and a `/scout-plan` estimate, and a
    /// done one with its time logged.
    private static let richDay = """
        # Day

        ## 🔴 Urgent
        - [ ] [#XI7391] Reply to Priya
          - Topic: #BBBB
          - Refs: [[people/priya]] · #IOTA · #NTX · the demo
          - estimate: 45m
        - [ ] [#IOTA] Book the room

        ## ✅ Done
        - [x] Send the notes
          - actual: 1h (2026-12-08)

        """

    private func richVault() async throws -> SmokeVault {
        let vault = try await vault(Self.richDay)
        try "# Topics\n\n## [#BBBB] Billing cleanup\n"
            .write(to: vault.state.actionItemsDirectory.appendingPathComponent("topics.md"),
                   atomically: true, encoding: .utf8)
        return vault
    }

    /// The prototype's `refLinks`: a note and a cross-ref open in the app (a button each), a plain reference
    /// is an inert row (text, no button).
    @Test func referencesListEveryKind() async throws {
        let vault = try await richVault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .item(Self.replyToPriya))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("References"), "\(dump)")
        for title in ["priya", "#IOTA", "#NTX"] {
            #expect(nodes.contains { $0.role == "AXButton" && $0.label.hasPrefix(title) }, "no \(title) row:\n\(dump)")
        }
        #expect(nodes.shows("the demo"), "no plain reference row:\n\(dump)")
        #expect(!nodes.contains { $0.role == "AXButton" && $0.label.hasPrefix("the demo") },
                "a plain reference is a button:\n\(dump)")
    }

    /// The workstream by its name from `topics.md`, in the header and the Details; the `/scout-plan` chip as
    /// the card shows it.
    @Test func theWorkstreamByNameAndThePlanChip() async throws {
        let vault = try await richVault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .item(Self.replyToPriya),
                                until: { $0.shows("Workstream Billing cleanup") && $0.shows("45m") })
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("Workstream Billing cleanup"), "no workstream chip:\n\(dump)")
        #expect(nodes.shows("Billing cleanup"), "\(dump)")
        #expect(!nodes.shows("#BBBB"), "the workstream shows as its tag:\n\(dump)")
        #expect(nodes.shows("45m"), "no plan chip:\n\(dump)")

        let done = await self.nodes(vault, route: .item(ActionItemKey(tag: nil, subject: "Send the notes", place: 0, done: true)),
                                    until: { $0.shows("Done · 1h") })
        let doneDump = done.map(\.description).joined(separator: "\n")
        #expect(done.shows("Done · 1h"), "no done-with-actual chip:\n\(doneDump)")
    }

    @Test func aDoneItemPageOffersReopen() async throws {
        let vault = try await pageVault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .item(Self.bookTheRoom))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(button("Reopen", in: nodes)?.isEnabled == true, "\(dump)")
        #expect(button("Done", in: nodes) == nil, "\(dump)")
        // The bar marks it with the row's stamp, as the prototype does.
        #expect(nodes.shows("DONE"), "no DONE stamp in the bar:\n\(dump)")
    }

    @Test func noContextNoteSaysSo() async throws {
        let vault = try await pageVault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .item(Self.bookTheRoom),
                                until: { $0.shows("This action item has no context note yet.") })
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("This action item has no context note yet."), "\(dump)")
        #expect(!nodes.shows("Linked notes"), "\(dump)")
    }

    /// The day rule is read at render time from the clock the view is given: the same page on the same
    /// day is read only once the clock says it is the next day (review focus 2).
    @Test func theBarFollowsTheClock() async throws {
        let vault = try await pageVault(); defer { vault.tearDown() }
        let today = ActionItemsDay.today()
        let tomorrow = Calendar.current.date(byAdding: .day, value: 1, to: today)!
        let now = await nodes(vault, route: .item(Self.replyToPriya), startingOn: today, now: today)
        #expect(button("Done", in: now) != nil, "\(now.map(\.description).joined(separator: "\n"))")
        let later = await nodes(vault, route: .item(Self.replyToPriya), startingOn: today, now: tomorrow)
        let dump = later.map(\.description).joined(separator: "\n")
        #expect(later.shows("Read only: this is "), "\(dump)")
        #expect(button("Done", in: later) == nil, "\(dump)")
    }

    // MARK: The note page

    /// The day file plus `knowledge-base/people/priya.md`, indexed.
    private func noteVault() async throws -> SmokeVault {
        let vault = try await vault()
        try "---\ntype: person\nupdated: 2026-12-08\n---\nPriya owns the tracing job. See [[people/sam]].\n"
            .write(to: vault.root.appendingPathComponent("knowledge-base/people/priya.md"),
                   atomically: true, encoding: .utf8)
        await vault.state.knowledgeBaseService.reparseAndWait()
        return vault
    }

    /// A link row by its title: VoiceOver reads the title, then its sublabel after a comma.
    private func linkRow(_ title: String, in nodes: [AccessibilityTree.Node]) -> AccessibilityTree.Node? {
        nodes.first { $0.role == "AXButton" && ($0.label == title || $0.label.hasPrefix(title + ",")) }
    }

    @Test func aKnownNoteShowsItsPage() async throws {
        let vault = try await noteVault(); defer { vault.tearDown() }
        // The page reads its note off the main actor: on a slow machine the first frame still says "Reading".
        let nodes = await nodes(vault, route: .note("people/priya")) { $0.contains { $0.label == "Note" } }
        let dump = nodes.map(\.description).joined(separator: "\n")
        let crumbs = nodes.filter { $0.role == "AXStaticText" || $0.role == "AXButton" }
            .map { $0.label.isEmpty ? $0.value : $0.label }
        let daily = try #require(crumbs.firstIndex(of: "Daily Briefing"), "\(dump)")
        #expect(crumbs[daily...].contains("priya"), "\(dump)")
        for title in ["Open in Knowledge Base", "Open in Obsidian"] {
            #expect(linkRow(title, in: nodes) != nil, "\(title) missing:\n\(dump)")
        }
        for text in ["knowledge-base/people/priya.md", "updated December 8, 2026", "person note", "Details"] {
            #expect(nodes.shows(text), "\(text) missing:\n\(dump)")
        }
        #expect(nodes.contains { $0.label == "Note" }, "no rendered note:\n\(dump)")
        #expect(!nodes.shows("This note was not found."), "\(dump)")
    }

    @Test func anUnknownNoteFallsBackToObsidian() async throws {
        let vault = try await noteVault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .note("people/nobody")) { $0.shows("This note was not found.") }
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("This note was not found."), "\(dump)")
        #expect(button("Open in Obsidian", in: nodes) != nil, "\(dump)")
        #expect(linkRow("Open in Knowledge Base", in: nodes) == nil, "\(dump)")
        #expect(!nodes.contains { $0.label == "Note" }, "\(dump)")
    }

    /// Today's meeting: its crumbs say so. The body is the note page until the meeting page lands.
    @Test func aPrepNoteShowsItsPage() async throws {
        // One clock for the file, the view and the link, so midnight cannot fall between them.
        let now = ActionItemsDay.today()
        let today = ActionItemsDay.stem(for: now)
        let vault = try await vault(today: now); defer { vault.tearDown() }
        // A real meeting file, where the meeting-prep phase writes it: the route is resolved to its path.
        let path = "knowledge-base/work/meetings/platform-standup/\(today).md"
        let file = vault.root.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(),
                                                withIntermediateDirectories: true)
        try "---\ntype: meeting\nupdated: 2026-12-08\n---\nAsk Alex about PROJ-1234.\n"
            .write(to: file, atomically: true, encoding: .utf8)
        await vault.state.knowledgeBaseService.reparseAndWait()
        let ref = MeetingRef(target: "platform-standup/\(today)", name: "Platform standup", time: "09:30",
                             status: "upcoming")
        // The file is found off the main actor: read until the page shows it.
        let tree = await LiveAccessibilityTree(view(vault, route: .meeting(ref), startingOn: now, now: now),
                                               size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        let nodes = await tree.nodes(until: { $0.shows("Ask Alex about PROJ-1234.") }, timeout: .seconds(10))
        let dump = nodes.map(\.description).joined(separator: "\n")
        let crumbs = nodes.filter { $0.role == "AXStaticText" || $0.role == "AXButton" }
            .map { $0.label.isEmpty ? $0.value : $0.label }
        let daily = try #require(crumbs.firstIndex(of: "Daily Briefing"), "\(dump)")
        let meetings = try #require(crumbs[daily...].firstIndex(of: "Meetings today"), "\(dump)")
        #expect(crumbs[meetings...].contains("Platform standup"), "\(dump)")
        // The header names the meeting, as its crumb does, not the note's file name.
        #expect(nodes.contains { $0.role == "AXHeading" && $0.label == "Platform standup" }, "\(dump)")
        #expect(linkRow("Open in Knowledge Base", in: nodes) != nil, "\(dump)")
        // A file without the template's sections: its text is one Prep part.
        #expect(nodes.shows("Ask Alex about PROJ-1234."), "no meeting text:\n\(dump)")
        #expect(nodes.shows(path), "the meeting file's path is not shown:\n\(dump)")
        // The route was resolved to the file's path on the way in, and the page opens on that path.
        #expect(nodes.contains { $0.identifier == MeetingPage.headingIdentifier(path) },
                "the page is not on the resolved path:\n\(dump)")
        #expect(!nodes.shows("No meeting file matches"), "\(dump)")
    }

    // MARK: The rail's meeting rows

    /// A day whose Meetings table has a row with a prep link, one with an empty Prep cell and no file, and one
    /// with an empty Prep cell whose file the name and the day find.
    private func meetingRowsVault(now: Date) async throws -> SmokeVault {
        let today = ActionItemsDay.stem(for: now)
        let vault = try await vault("""
            # Day

            ## 🔴 Urgent
            - [ ] [#XI7391] Reply to Priya

            ## 📅 Meetings

            | Time | Meeting | Prep | Status |
            |------|---------|------|--------|
            | 09:30 | Platform standup | [[platform-standup/\(today)|prep]] | upcoming |
            | 11:00 | Client check-in |  | tentative |
            | 15:00 | Design review |  | confirmed |

            """, today: now)
        for slug in ["platform-standup", "design-review"] {
            let file = vault.root.appendingPathComponent("knowledge-base/work/meetings/\(slug)/\(today).md")
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            try "# \(slug)\n\nAsk Alex about PROJ-1234.\n".write(to: file, atomically: true, encoding: .utf8)
        }
        await vault.state.knowledgeBaseService.reparseAndWait()
        return vault
    }

    /// The rail's rows once the files have been looked for (the space chip shows).
    private func railNodes(_ vault: SmokeVault, now: Date) async -> [AccessibilityTree.Node] {
        let tree = await LiveAccessibilityTree(view(vault, route: nil, startingOn: now, now: now),
                                               size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        return await tree.nodes(until: { nodes in
            nodes.contains { $0.role == "AXButton" && $0.label.hasPrefix("Design review") && $0.value == "Work, confirmed" }
        }, timeout: .seconds(10))
    }

    @Test func aMeetingRowIsOneButton() async throws {
        let now = ActionItemsDay.today()
        let vault = try await meetingRowsVault(now: now); defer { vault.tearDown() }
        let nodes = await railNodes(vault, now: now)
        let dump = nodes.map(\.description).joined(separator: "\n")
        let label = BriefingRail.MeetingsCard.rowLabel(
            MeetingRow(id: 0, time: "09:30", name: "Platform standup", prepNote: "x", status: "upcoming"))
        #expect(nodes.contains { $0.role == "AXButton" && $0.label == label }, "no row button:\n\(dump)")
        #expect(!nodes.contains { $0.label.hasPrefix("Prep for ") }, "the Prep button is still there:\n\(dump)")
        // A row found by its name shows Prep as a linked row does: its button is the same one element.
        // One element per row: the Prep text and the chip are inside the button, not buttons of their own.
        #expect(!nodes.contains { $0.role == "AXButton" && ($0.label == "Prep" || $0.label == "Space Work") },
                "\(dump)")
    }

    @Test func aRowWithoutPrepIsNotAButton() async throws {
        let now = ActionItemsDay.today()
        let vault = try await meetingRowsVault(now: now); defer { vault.tearDown() }
        let nodes = await railNodes(vault, now: now)
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("No prep file"), "\(dump)")
        #expect(nodes.shows("Client check-in"), "\(dump)")
        #expect(!nodes.contains { $0.role == "AXButton" && $0.label.hasPrefix("Client check-in") }, "\(dump)")
        // No Prep link, but the name and the day find its file: that row opens it.
        #expect(nodes.contains { $0.role == "AXButton" && $0.label == "Design review, 15:00, open the meeting" },
                "\(dump)")
    }

    /// Each table's rows count from 0: a file found for the first table's first row is not the second table's.
    @Test func aSecondTablesRowDoesNotOpenTheFirstTablesFile() async throws {
        let now = ActionItemsDay.today()
        let today = ActionItemsDay.stem(for: now)
        let vault = try await vault("""
            # Day

            ## 🔴 Urgent
            - [ ] [#XI7391] Reply to Priya

            ## 📅 Meetings

            | Time | Meeting | Prep | Status |
            |------|---------|------|--------|
            | 09:00 | Design review |  | confirmed |

            | Time | Meeting | Prep | Status |
            |------|---------|------|--------|
            | 11:00 | Client check-in |  | tentative |

            """, today: now)
        defer { vault.tearDown() }
        let file = vault.root.appendingPathComponent("knowledge-base/work/meetings/design-review/\(today).md")
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try "# Design review\n".write(to: file, atomically: true, encoding: .utf8)
        await vault.state.knowledgeBaseService.reparseAndWait()
        let tree = await LiveAccessibilityTree(view(vault, route: nil, startingOn: now, now: now),
                                               size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        let nodes = await tree.nodes(until: { nodes in
            nodes.contains { $0.role == "AXButton" && $0.label.hasPrefix("Design review") && $0.value == "Work, confirmed" }
        }, timeout: .seconds(10))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.contains { $0.role == "AXButton" && $0.label == "Design review, 09:00, open the meeting" }, "\(dump)")
        #expect(!nodes.contains { $0.role == "AXButton" && $0.label.hasPrefix("Client check-in") }, "\(dump)")
        #expect(nodes.shows("No prep file"), "\(dump)")
    }

    /// A meeting file written after the day file: the Knowledge Base index changes and the row opens it.
    @Test func aMeetingFileWrittenLaterOpensItsRow() async throws {
        let now = ActionItemsDay.today()
        let today = ActionItemsDay.stem(for: now)
        let vault = try await vault("""
            # Day

            ## 🔴 Urgent
            - [ ] [#XI7391] Reply to Priya

            ## 📅 Meetings

            | Time | Meeting | Prep | Status |
            |------|---------|------|--------|
            | 09:00 | Design review |  | confirmed |

            """, today: now)
        defer { vault.tearDown() }
        let dir = vault.root.appendingPathComponent("knowledge-base/work/meetings/design-review")
        try FileManager.default.createDirectory(at: dir.deletingLastPathComponent(), withIntermediateDirectories: true)
        await vault.state.knowledgeBaseService.reparseAndWait()
        let tree = await LiveAccessibilityTree(view(vault, route: nil, startingOn: now, now: now),
                                               size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        let label = "Design review, 09:00, open the meeting"
        let before = await tree.nodes(until: { $0.shows("No prep file") }, timeout: .seconds(10))
        let beforeDump = before.map(\.description).joined(separator: "\n")
        try #require(before.shows("No prep file"), "\(beforeDump)")
        #expect(!before.contains { $0.role == "AXButton" && $0.label == label }, "\(beforeDump)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try "# Design review\n".write(to: dir.appendingPathComponent("\(today).md"), atomically: true, encoding: .utf8)
        await vault.state.knowledgeBaseService.reparseAndWait()
        let after = await tree.nodes(until: { nodes in nodes.contains { $0.role == "AXButton" && $0.label == label } },
                                     timeout: .seconds(10))
        #expect(after.contains { $0.role == "AXButton" && $0.label == label },
                "\(after.map(\.description).joined(separator: "\n"))")
    }

    @Test func aRowShowsItsSpace() async throws {
        let now = ActionItemsDay.today()
        let vault = try await meetingRowsVault(now: now); defer { vault.tearDown() }
        let nodes = await railNodes(vault, now: now)
        let dump = nodes.map(\.description).joined(separator: "\n")
        let standup = nodes.first { $0.role == "AXButton" && $0.label.hasPrefix("Platform standup") }
        #expect(standup?.value == "Work, upcoming", "\(dump)")
    }

    /// A meeting of another day: its name, then its day in the reader's locale, as the prototype's trail.
    @Test func anEarlierMeetingIsNamedByItsDay() async throws {
        let now = ActionItemsDay.today()
        let vault = try await vault(today: now); defer { vault.tearDown() }
        let yesterday = try #require(Self.calendar.date(byAdding: .day, value: -1, to: now))
        let day = ActionItemsDay.stem(for: yesterday)
        let ref = MeetingRef(target: "platform-standup/\(day)", name: "Platform standup", time: "09:30",
                             status: "done")
        let nodes = await nodes(vault, route: .meeting(ref), startingOn: now, now: now)
        let dump = nodes.map(\.description).joined(separator: "\n")
        let crumbs = nodes.filter { $0.role == "AXStaticText" || $0.role == "AXButton" }
            .map { $0.label.isEmpty ? $0.value : $0.label }
        let daily = try #require(crumbs.firstIndex(of: "Daily Briefing"), "\(dump)")
        let name = try #require(crumbs[daily...].firstIndex(of: "Platform standup"), "\(dump)")
        let label = BriefingBreadcrumb.meetingDay(day, calendar: Self.calendar, locale: Locale(identifier: "en_US"))
        #expect(label != day, "the day was not formatted")
        #expect(crumbs[name...].contains(label), "\(dump)")
        #expect(!crumbs.contains("Meetings today"), "\(dump)")
    }

    /// A link to the context note of an action item the day lacks: context notes are outside the knowledge
    /// base's index, so the note page offers Obsidian.
    @Test func aContextNoteLinkToAnUnknownTagFallsBack() async throws {
        let vault = try await noteVault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .note("action-items/context/NTX")) {
            $0.shows("This note was not found.")
        }
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("This note was not found."), "\(dump)")
        #expect(button("Open in Obsidian", in: nodes) != nil, "\(dump)")
    }

    @Test func aVaultWithoutAKnowledgeBaseFallsBack() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        try FileManager.default.removeItem(at: vault.root.appendingPathComponent("knowledge-base"))
        await vault.state.knowledgeBaseService.reparseAndWait()
        if case .missing = vault.state.knowledgeBaseService.state {} else {
            Issue.record("the service is \(vault.state.knowledgeBaseService.state), not missing")
        }
        let nodes = await nodes(vault, route: .note("people/priya")) {
            $0.shows("This note was not found.")
        }
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("This note was not found."), "\(dump)")
        #expect(button("Open in Obsidian", in: nodes) != nil, "\(dump)")
        #expect(!nodes.contains { $0.label == "Note" }, "\(dump)")
    }

    /// The index is not built yet: the page waits rather than say the note is missing. The page is hosted
    /// with its index load held back, so the first scan cannot land during the read.
    @Test func aLoadingIndexWaits() async throws {
        let vault = try await noteVault(); defer { vault.tearDown() }
        let fresh = KnowledgeBaseService(scoutDirectory: vault.root, fileEvents: NoopFS())
        #expect(fresh.state == .idle)
        // The unresolved target is not readable at the vault root, so index resolution is still needed.
        let page = notePage(vault, fresh, loadsIndex: false)
        let live = await LiveAccessibilityTree(page)
        defer { live.close() }
        let nodes = await live.nodes { $0.contains { $0.role == "AXBusyIndicator" } }
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.contains { $0.role == "AXBusyIndicator" }, "\(dump)")
        #expect(!nodes.shows("This note was not found."), "\(dump)")
        #expect(!nodes.contains { $0.label == "Note" }, "\(dump)")
    }

    /// The page as `ActionItemsView` mounts it (`loadsIndex` on), over `service`.
    private func notePage(_ vault: SmokeVault, _ service: KnowledgeBaseService, target: String = "people/priya",
                          loadsIndex: Bool = true) -> some View {
        BriefingNotePage(target: target, scoutDirectory: vault.root,
                         crumbs: [.init(label: "Daily Briefing", target: .list),
                                  .init(label: BriefingBreadcrumb.noteName(target), target: nil)],
                         onBack: {}, onCrumb: { _ in }, openNote: { _ in }, openInKnowledgeBase: { _ in },
                         loadsIndex: loadsIndex)
            .environment(\.locale, Locale(identifier: "en_US"))
            .environment(\.calendar, Self.calendar)
            .environmentObject(service)
    }

    /// The production path: a service nobody has loaded yet, and the page asking for the index itself.
    @Test func theFirstNoteOpenedLoadsTheIndex() async throws {
        let vault = try await noteVault(); defer { vault.tearDown() }
        let fresh = KnowledgeBaseService(scoutDirectory: vault.root, fileEvents: NoopFS())
        #expect(fresh.state == .idle)
        let live = await LiveAccessibilityTree(notePage(vault, fresh))
        defer { live.close() }
        let nodes = await live.nodes { $0.contains { $0.label == "Note" } }
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(fresh.state == .loaded)
        #expect(nodes.contains { $0.label == "Note" }, "the page never showed the note:\n\(dump)")
        #expect(nodes.shows("updated December 8, 2026"), "\(dump)")
    }

    /// The file cannot be read once indexed: the page shows the index's copy rather than an empty column.
    @Test func anUnreadableFileShowsTheIndexedText() async throws {
        let vault = try await noteVault(); defer { vault.tearDown() }
        let file = vault.root.appendingPathComponent("knowledge-base/people/priya.md")
        try FileManager.default.setAttributes([.posixPermissions: 0], ofItemAtPath: file.path)
        defer { try? FileManager.default.setAttributes([.posixPermissions: 0o644], ofItemAtPath: file.path) }
        // The index as it was before the file turned unreadable: a load here would scan it again.
        try await KeyWindowGate.run {
            let window = try await BriefingNoteWindow.open(notePage(vault, vault.state.knowledgeBaseService, loadsIndex: false))
            defer { window.close() }
            #expect(await KBMapLifecycleTests.readerText(in: window, containing: "Priya owns the tracing job."))
            let nodes = try await BriefingNoteWindow.nodes(window, containing: "Open in Knowledge Base")
            let dump = nodes.map(\.description).joined(separator: "\n")
            #expect(nodes.contains { $0.label == "Note" }, "no rendered note:\n\(dump)")
            #expect(linkRow("Open in Knowledge Base", in: nodes) != nil, "\(dump)")
            #expect(linkRow("Open in Obsidian", in: nodes) != nil, "\(dump)")
            #expect(!nodes.shows("This note could not be read."), "\(dump)")
        }
    }

    /// Indexed by name, then removed without cached text: not found, with an Obsidian escape hatch.
    @Test func aNoteNobodyCanReadFallsBack() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let file = vault.root.appendingPathComponent("knowledge-base/people/priya.md")
        try "Priya owns the tracing job.\n".write(to: file, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0], ofItemAtPath: file.path)
        defer { try? FileManager.default.setAttributes([.posixPermissions: 0o644], ofItemAtPath: file.path) }
        await vault.state.knowledgeBaseService.reparseAndWait()
        try #require(vault.state.knowledgeBaseService.resolveWikilink("people/priya") != nil,
                     "the index does not list the unreadable note")
        try #require(vault.state.knowledgeBaseService.index.textByFile["knowledge-base/people/priya.md"] == nil)
        try FileManager.default.removeItem(at: file)
        // Read live until the page has settled: under a parallel run the read can still be in flight.
        let live = await LiveAccessibilityTree(view(vault, route: .note("people/priya")))
        defer { live.close() }
        let nodes = await live.nodes(until: { !$0.contains { $0.role == "AXBusyIndicator" }
                                              && $0.shows("This note was not found.") },
                                     timeout: .seconds(30))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("This note was not found."), "\(dump)")
        #expect(button("Open in Obsidian", in: nodes) != nil, "\(dump)")
        #expect(!nodes.contains { $0.label == "Note" }, "\(dump)")
    }

    /// In a short window the note box keeps its minimum height (the column scrolls), and in a tall one it
    /// fills the column.
    @Test func theNoteBoxNeverCollapses() async throws {
        let vault = try await noteVault(); defer { vault.tearDown() }
        let service = vault.state.knowledgeBaseService
        // The page reads its note off the main actor, so wait for the box: CI's runner is slower than the first frame.
        func page(height: CGFloat) async -> [AccessibilityTree.Node] {
            let tree = await LiveAccessibilityTree(notePage(vault, service), size: CGSize(width: 1280, height: height))
            defer { tree.close() }
            return await tree.nodes(until: { $0.contains { $0.label == "Note" } }, timeout: .seconds(10))
        }
        let short = await page(height: 260)
        let shortNote = try #require(short.first { $0.label == "Note" },
                                     "\(short.map(\.description).joined(separator: "\n"))")
        #expect(shortNote.frame.height >= BriefingNotePage.minNoteHeight - 1, "\(shortNote.frame)")
        let tall = await page(height: 860)
        let tallNote = try #require(tall.first { $0.label == "Note" })
        #expect(tallNote.frame.height > 400, "the box does not fill the column: \(tallNote.frame)")
    }

    // MARK: The two columns at the narrowest page

    /// The narrowest page the window allows: its minimum width less the widest sidebar (240).
    private static let minPageWidth = MainWindowSize.minWidth - 240

    /// The side column is the prototype's 270, not the list's rail; the main column keeps at least 440 at the
    /// narrowest page, beside it (nothing stacks).
    @Test func theColumnsFitTheNarrowestPage() async throws {
        #expect(BriefingPageColumns<EmptyView, EmptyView>.sideWidth == 270)
        // The prototype's `.dcol { gap: 20px }`, on the item page and the digest page alike.
        #expect(BriefingPageColumns<EmptyView, EmptyView>.mainSpacing == 20)
        #expect(BriefingPageColumns<EmptyView, EmptyView>.mainWidth(pageWidth: Self.minPageWidth) >= 440)
        let vault = try await pageVault(); defer { vault.tearDown() }
        let nodes = await AccessibilityTree.nodes(of: view(vault, route: .item(Self.replyToPriya)),
                                                  size: CGSize(width: Self.minPageWidth, height: 860))
        let dump = nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
        let back = try #require(nodes.first { $0.role == "AXButton" && $0.label == "Back" }, "\(dump)")
        try #require(back.frame != .zero, "no frames in this read")
        let pageLeft = back.frame.minX - 32
        // Each column is a scroll area: the main one at the page's left inset, the side one under Details.
        let details = try #require(nodes.first { $0.role == "AXHeading" && $0.label == "Details" }, "\(dump)")
        let side = try #require(nodes.first { $0.role == "AXScrollArea" && abs($0.frame.minX - details.frame.minX) < 1 },
                                "\(dump)")
        let main = try #require(nodes.first { $0.role == "AXScrollArea" && abs($0.frame.minX - (pageLeft + 40)) < 1 },
                                "\(dump)")
        #expect(abs(side.frame.width - 270) <= 1, "the side column is \(side.frame.width) wide:\n\(dump)")
        #expect(main.frame.width >= 440, "the main column is \(main.frame.width) wide:\n\(dump)")
        #expect(side.frame.maxX <= pageLeft + Self.minPageWidth - 40 + 1, "the side column runs off:\n\(dump)")
    }

    /// The note page at the narrowest page: its note box beside the side column, at least 440 wide and as
    /// tall as its minimum.
    @Test func theNotePageFitsTheNarrowestPage() async throws {
        let vault = try await noteVault(); defer { vault.tearDown() }
        let tree = await LiveAccessibilityTree(view(vault, route: .note("people/priya")),
                                               size: CGSize(width: Self.minPageWidth, height: MainWindowSize.minHeight))
        defer { tree.close() }
        let nodes = await tree.nodes(until: { $0.contains { $0.label == "Note" } }, timeout: .seconds(10))
        let dump = nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
        let note = try #require(nodes.first { $0.label == "Note" }, "\(dump)")
        #expect(note.frame.width >= 440, "the note box is \(note.frame.width) wide:\n\(dump)")
        #expect(note.frame.height >= BriefingNotePage.minNoteHeight - 1, "\(note.frame)")
    }

    // MARK: The digest page

    /// A day whose digest has a summary, five files to review and a KB growth line.
    private static let digestDay = """
        # Day

        ## 🔴 Urgent
        - [ ] [#XI7391] Reply to Priya

        ## 📋 Scout Digest — Dec 9 (14:05)

        **Scout ran 2 sessions today** (briefing, consolidation). Here is what needs your attention:

        ### Files to Review
        - **[[projects/platform-auth]]** — Alex moved the PROJ-1234 launch
        - **[[projects/the-demo]]** — the demo date is set
        - **[[projects/launch-plan]]** — Priya asked for a second review
        - **[[projects/tracing-job]]** — Sam took over the tracing job
        - **[[projects/billing-cleanup]]** — a risk flagged on the invoices

        ### KB Growth Today
        - 116 entities

        """
    private static let digestFiles = ["platform-auth", "the-demo", "launch-plan", "tracing-job", "billing-cleanup"]

    @Test func theRailCardShowsThreeRowsAndALinkToTheDigest() async throws {
        let vault = try await vault(Self.digestDay); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: nil)
        let dump = nodes.map(\.description).joined(separator: "\n")
        for name in Self.digestFiles.prefix(3) {
            #expect(nodes.shows(name), "\(name) missing from the card:\n\(dump)")
        }
        for name in Self.digestFiles.dropFirst(3) {
            #expect(!nodes.shows(name), "\(name) on the card:\n\(dump)")
        }
        #expect(nodes.contains { $0.role == "AXButton" && $0.label == "Full digest (5)" }, "\(dump)")
        #expect(nodes.contains { $0.role == "AXButton" && $0.label == "All runs in Health" }, "\(dump)")
        #expect(!nodes.shows("Show all"), "\(dump)")
        #expect(!nodes.shows("116 entities"), "the growth lines stay on the page:\n\(dump)")
    }

    @Test func theRailsFirstRowsAreButtonsToTheNotePage() async throws {
        let vault = try await vault(Self.digestDay); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: nil)
        let dump = nodes.map(\.description).joined(separator: "\n")
        for name in Self.digestFiles.prefix(3) {
            #expect(nodes.contains { $0.role == "AXButton" && $0.label == name }, "\(name) is no button:\n\(dump)")
        }
    }

    @Test func theDigestPageShowsEveryRow() async throws {
        let vault = try await vault(Self.digestDay); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .digest)
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.contains { $0.role == "AXButton" && $0.label == "Daily Briefing" }, "no root crumb:\n\(dump)")
        // Once as the last crumb, once as the page's title.
        let named = nodes.filter { $0.label == "Scout Digest" || $0.value == "Scout Digest" }
        #expect(named.count >= 2, "the crumb or the title is missing:\n\(dump)")
        for name in Self.digestFiles {
            #expect(nodes.contains { $0.role == "AXButton" && $0.label == name }, "\(name) missing:\n\(dump)")
        }
        for text in ["Scout ran 2 sessions today", "Files to Review", "Knowledge base growth", "116 entities",
                     "Health", "Changes"] {
            #expect(nodes.shows(text), "\(text) missing:\n\(dump)")
        }
        #expect(!nodes.shows("Reply to Priya"), "the list shows under the page:\n\(dump)")
    }

    /// The digest page draws from the sections of the body pass that draws it, never from the rail's copy
    /// refreshed a turn later: no "no Scout Digest" frame on first load, no old digest after a rewrite.
    @Test func theDigestPageReadsTheSectionsItIsDrawnWith() throws {
        func parse(_ text: String) throws -> [ActionSection] {
            try ActionItemsParser.parse(text: text, sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-09.md"),
                                        sourceBytes: text.utf8.count).sections
        }
        let unread = DigestPageInput(sections: nil)
        #expect(!unread.loaded && unread.content == nil)
        let full = DigestPageInput(sections: try parse(Self.digestDay))
        #expect(full.loaded)
        #expect(full.content?.files.map(\.name) == Self.digestFiles)
        // As the rail card reads it.
        #expect(full.time == BriefingRail.Content(sections: try parse(Self.digestDay)).digestTime)
        let none = DigestPageInput(sections: try parse(Self.day))
        #expect(none.loaded && none.content == nil && none.time == nil)
    }

    @Test func aFileRowsHintIsPlainText() {
        #expect(DigestFileRow.hint("**Alex** moved the `PROJ-1234` launch, see [[people/sam|Sam]]")
                == "Alex moved the PROJ-1234 launch, see people/sam")
    }

    @Test func aDigestWithoutHeadingsShowsItsLinesAsWritten() async throws {
        let day = "# Day\n\n## 📋 Scout Digest — Dec 9 (14:05)\n\n- Ran the briefing for Alex\n- Two notes merged\n"
        let vault = try await vault(day); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .digest)
        let dump = nodes.map(\.description).joined(separator: "\n")
        for text in ["Ran the briefing for Alex", "Two notes merged"] {
            #expect(nodes.shows(text), "\(text) missing:\n\(dump)")
        }
        #expect(!nodes.shows("Files to Review"), "\(dump)")
    }

    @Test func aDayWithoutADigestSaysSo() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .digest)
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("This day's file has no Scout Digest."), "\(dump)")
        #expect(nodes.contains { $0.role == "AXButton" && $0.label == "Back" }, "\(dump)")
    }

    // MARK: The breadcrumb in a narrow window

    /// About the narrowest page the window allows (`MainWindowSize.minWidth`) beside the sidebar.
    private static let narrowWidth: CGFloat = 850
    private static let longTitle = Array(repeating: "Walk Sam through the rollout checklist", count: 6)
        .joined(separator: " and ")

    private func frameNodes(_ crumbs: [BriefingBreadcrumb.Crumb], pager: BriefingPager.Position?) async
        -> [AccessibilityTree.Node] {
        let frame = BriefingPageFrame(crumbs: crumbs, pager: pager, onBack: {}, onCrumb: { _ in },
                                      onPage: { _ in }) { Text("Body") }
        return await AccessibilityTree.nodes(of: frame, size: CGSize(width: Self.narrowWidth, height: 400))
    }

    /// The page's right edge, from Back's frame and the row's 32 pt inset.
    private func rightEdge(_ nodes: [AccessibilityTree.Node]) throws -> CGFloat {
        let back = try #require(nodes.first { $0.role == "AXButton" && $0.label == "Back" })
        try #require(back.frame != .zero, "no frames in this read")
        return back.frame.minX - 32 + Self.narrowWidth
    }

    @Test func aLongTitleTruncatesBeforeThePager() async throws {
        let crumbs = [BriefingBreadcrumb.Crumb(label: "Daily Briefing", target: .list),
                      .init(label: "Urgent", target: nil), .init(label: Self.longTitle, target: nil)]
        let pager = BriefingPager.Position(index: 0, count: 2, previous: nil, next: UUID())
        let nodes = await frameNodes(crumbs, pager: pager)
        let dump = nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
        let edge = try rightEdge(nodes)
        let next = try #require(nodes.first { $0.label == "Next action item" }, "\(dump)")
        #expect(next.frame.maxX <= edge + 1, "the pager is pushed past the window's edge:\n\(dump)")
    }

    /// An action item, then a note, then another note: two long link crumbs ask for more than the row has.
    @Test func longLinkCrumbsTruncateBeforeTheCurrentPage() async throws {
        let crumbs = [BriefingBreadcrumb.Crumb(label: "Daily Briefing", target: .list),
                      .init(label: "Urgent", target: nil), .init(label: Self.longTitle, target: .depth(0)),
                      .init(label: "Rollout " + Self.longTitle, target: .depth(1)),
                      .init(label: "sam", target: nil)]
        let nodes = await frameNodes(crumbs, pager: nil)
        let dump = nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
        let edge = try rightEdge(nodes)
        let sam = try #require(nodes.first { $0.label == "sam" || $0.value == "sam" }, "\(dump)")
        #expect(sam.frame.width > 0 && sam.frame.maxX <= edge + 1, "the current page is pushed off:\n\(dump)")
    }

    @Test func anItemPageShowsItsBreadcrumb() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .item(Self.replyToPriya))
        let dump = nodes.map(\.description).joined(separator: "\n")
        for text in ["Back", "Daily Briefing", "Urgent", "Reply to Priya", "1 of 2"] {
            #expect(nodes.shows(text), "\(text) missing:\n\(dump)")
        }
        #expect(nodes.first { $0.label == "Previous action item" }?.isEnabled == false, "\(dump)")
        #expect(nodes.first { $0.label == "Next action item" }?.isEnabled == true, "\(dump)")
    }

    /// The pager walks the List's rows: on a page opened from a Board card that order means nothing.
    @Test func anItemPageOverTheBoardHasNoPager() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        vault.state.displayProfileService.currentView = .board
        defer { vault.state.displayProfileService.currentView = .list }
        let nodes = await nodes(vault, route: .item(Self.replyToPriya))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("Reply to Priya"), "\(dump)")
        #expect(!nodes.shows("1 of 2"), "a page over the Board shows the List's pager:\n\(dump)")
        #expect(!nodes.contains { $0.label == "Next action item" }, "\(dump)")
    }

    @Test func aPageHidesTheListFromVoiceOver() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let listed = await nodes(vault, route: nil)
        let listedDump = listed.map(\.description).joined(separator: "\n")
        // The list alone shows both, so their absence under a page is the page's doing.
        #expect(listed.shows("Book the room"), "\(listedDump)")
        #expect(listed.contains { $0.role == "AXTextField" }, "\(listedDump)")

        let nodes = await nodes(vault, route: .item(Self.replyToPriya))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(!nodes.shows("Book the room"), "the list under the page reached VoiceOver:\n\(dump)")
        #expect(!nodes.contains { $0.role == "AXTextField" }, "the header's search reached VoiceOver:\n\(dump)")
    }

    @Test func aGoneActionItemSaysSo() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let gone = ActionItemKey(tag: "NTX", subject: "Ship the demo", place: 0)
        let nodes = await nodes(vault, route: .item(gone))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("#NTX is not in today's file."), "\(dump)")
        #expect(nodes.shows("Back"), "\(dump)")
        #expect(!nodes.shows("of 2"), "a gone action item has no place in the list:\n\(dump)")
    }

    /// The write path's context holds closures that read the page's state. Once the page is gone, nothing
    /// may keep the write path alive (review of Task 2: a closure capturing the view holds the `@State`
    /// box that holds the write path).
    @Test func theWritePathGoesWithItsPage() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        weak var watched: ActionItemWrites?
        do {
            let writes = ActionItemWrites()
            watched = writes
            let host = NSHostingView(rootView: view(vault, route: nil, writes: writes))
            host.frame = CGRect(x: 0, y: 0, width: 1280, height: 860)
            let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.contentView = host
            host.layoutSubtreeIfNeeded()
            try await Task.sleep(for: .milliseconds(400))
            #expect(writes.context != nil, "the page never wired its write path")
            window.contentView = nil
            window.close()
        }
        for _ in 0..<20 where watched != nil {
            try await Task.sleep(for: .milliseconds(100))
        }
        #expect(watched == nil, "the write path outlived its page")
    }

    /// What the window bumps when something asks for the Daily Briefing.
    @MainActor
    private final class Home: ObservableObject {
        @Published var request = 0
    }

    /// The Daily Briefing with its home request driven from outside, as `MainWindowView` passes it.
    private struct HomeProbe<Page: View>: View {
        @ObservedObject var home: Home
        let page: (Int) -> Page
        var body: some View { page(home.request) }
    }

    @Test func aHomeRequestClosesThePages() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let home = Home()
        let probe = HomeProbe(home: home) { request in
            ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                            actionItemsDirectory: vault.state.actionItemsDirectory,
                            startingRoute: .item(Self.replyToPriya), homeRequest: request)
                .environmentObject(vault.state.actionItemsDocumentService)
                .environmentObject(vault.state.actionItemsWriterBox)
                .environmentObject(vault.state.actionItemsEnvState)
                .environmentObject(vault.state.displayProfileService)
                .environmentObject(vault.state.vaultUndo)
                .environmentObject(vault.state.knowledgeBaseService)
        }
        let live = await LiveAccessibilityTree(probe)
        defer { live.close() }
        let onPage = await live.nodes { $0.shows("1 of 2") }
        try #require(onPage.shows("1 of 2") && !onPage.shows("Book the room"),
                     "the page never showed:\n\(onPage.map(\.description).joined(separator: "\n"))")
        home.request += 1
        let listed = await live.nodes { $0.shows("Book the room") }
        let dump = listed.map(\.description).joined(separator: "\n")
        #expect(listed.shows("Book the room"), "the list never came back:\n\(dump)")
        #expect(!listed.contains { $0.label == "Previous action item" }, "the page is still up:\n\(dump)")
    }
}
