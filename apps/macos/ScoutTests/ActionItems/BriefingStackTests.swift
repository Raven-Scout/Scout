import Foundation
import SwiftUI
import Testing
@testable import Scout

/// The pages opened over the Daily Briefing list, and the breadcrumb that names them.
@Suite("Briefing stack")
struct BriefingStackTests {
    private let k = ActionItemKey(tag: "XI7391", subject: "Reply to Priya")
    private let k2 = ActionItemKey(tag: "IOTA", subject: "Book the room")

    private func titles(_ key: ActionItemKey) -> (section: String, title: String)? {
        key == k ? ("To Do", "Reply to Priya") : nil
    }

    /// The drawn page (`topID`) is new for each page opened or paged to; following the same action item
    /// under a new key keeps it, so the page is not drawn again.
    @Test func aPageKeepsItsIdentityOnlyWhenItFollowsTheSameActionItem() {
        var stack = BriefingStack()
        stack.push(.item(k))
        let first = stack.topID
        stack.replaceTop(.item(k2), samePage: true)
        #expect(stack.topID == first)
        stack.replaceTop(.item(k))
        #expect(stack.topID != first)
        let paged = stack.topID
        stack.push(.digest)
        #expect(stack.topID != paged)
        stack.back()
        #expect(stack.topID == paged)
        stack.popToList()
        #expect(stack.topID == nil)
    }

    /// Drafts on a page outlive it, follow its key, and go once emptied.
    @MainActor
    @Test func commentDraftsFollowThePageRoute() {
        let drafts = PageDrafts()
        drafts.set("half", .comment, on: .item(k))
        #expect(drafts.text(.comment, on: .item(k2)) == "")
        drafts.move(from: .item(k), to: .item(k2))
        #expect(drafts.text(.comment, on: .item(k)) == "")
        #expect(drafts.binding(.comment, on: .item(k2)).wrappedValue == "half")
        drafts.binding(.comment, on: .item(k2)).wrappedValue = ""
        #expect(drafts.text(.comment, on: .item(k2)) == "")
    }

    /// A page that left the stack (Back, a crumb, the list) leaves no draft behind for a later visit.
    @MainActor @Test func draftsOfRoutesNoLongerOnTheStackAreDropped() {
        let drafts = PageDrafts()
        drafts.set("half", .comment, on: .item(k))
        drafts.set("go", .comment, on: .item(k2))
        drafts.prune(keeping: [.item(k2), .note("people/priya")])
        #expect(drafts.text(.comment, on: .item(k)) == "")
        #expect(drafts.text(.comment, on: .item(k2)) == "go")
        drafts.prune(keeping: [])
        #expect(drafts.text(.comment, on: .item(k2)) == "")
    }

    @Test func pushOpensAPageOverTheList() {
        var stack = BriefingStack()
        #expect(stack.top == nil)
        stack.push(.digest)
        #expect(stack.path == [.digest])
        #expect(stack.top == .digest)
    }

    @Test func pushingTheTopAgainDoesNothing() {
        var stack = BriefingStack()
        stack.push(.item(k))
        stack.push(.item(k))
        #expect(stack.path == [.item(k)])
    }

    /// Keys compare by value, counts included, so a key made before a reparse differs from a fresh one for
    /// the same action item. Push compares what the keys find, so the page never opens over itself.
    @Test func pushingAStaleKeyForTheTopDoesNothing() {
        let id = UUID()
        let fresh = ActionItemKey(tag: nil, subject: "Follow up with Sam", place: 0, namesakes: 1)
        let stale = ActionItemKey(tag: nil, subject: "Follow up with Sam", place: 0, namesakes: 2)
        #expect(fresh != stale)
        var stack = BriefingStack()
        stack.push(.item(fresh))
        stack.push(.item(stale), resolve: { _ in id })
        #expect(stack.path == [.item(fresh)])
        // Keys that find different action items, or nothing, are different pages.
        stack.push(.item(k2), resolve: { $0 == k2 ? UUID() : id })
        #expect(stack.path == [.item(fresh), .item(k2)])
        var unresolved = BriefingStack()
        unresolved.push(.item(fresh))
        unresolved.push(.item(stale), resolve: { _ in nil })
        #expect(unresolved.path == [.item(fresh), .item(stale)])
    }

    @Test func backPopsOneAndTheLastBackShowsTheList() {
        var stack = BriefingStack()
        stack.push(.item(k))
        stack.push(.note("people/priya"))
        stack.back()
        #expect(stack.path == [.item(k)])
        stack.back()
        #expect(stack.path.isEmpty)
        #expect(stack.top == nil)
        stack.back()
        #expect(stack.path.isEmpty)
    }

    @Test func backToADepthKeepsWhatIsBelow() {
        var stack = BriefingStack()
        stack.push(.item(k))
        stack.push(.note("a"))
        stack.push(.note("b"))
        stack.back(to: 0)
        #expect(stack.path == [.item(k)])
        stack.push(.note("a"))
        stack.popToList()
        #expect(stack.path.isEmpty)
    }

    @Test func replaceTopSwapsOnlyTheTop() {
        var stack = BriefingStack()
        stack.push(.item(k))
        stack.replaceTop(.item(k2))
        #expect(stack.path == [.item(k2)])
        var empty = BriefingStack()
        empty.replaceTop(.digest)
        #expect(empty.path == [.digest])
    }

    @Test func itemCrumbs() {
        let crumbs = BriefingBreadcrumb.crumbs([.item(k)], itemTitle: titles)
        #expect(crumbs.map(\.label) == ["Daily Briefing", "To Do", "Reply to Priya"])
        #expect(crumbs.map(\.target) == [.list, nil, nil])
    }

    @Test func noteOverItemCrumbs() {
        let crumbs = BriefingBreadcrumb.crumbs([.item(k), .note("people/priya")], itemTitle: titles)
        #expect(crumbs.map(\.label) == ["Daily Briefing", "To Do", "Reply to Priya", "priya"])
        #expect(crumbs.map(\.target) == [.list, nil, .depth(0), nil])
    }

    @Test func digestCrumbs() {
        let crumbs = BriefingBreadcrumb.crumbs([.digest], itemTitle: titles)
        #expect(crumbs.map(\.label) == ["Daily Briefing", "Scout Digest"])
        #expect(crumbs.map(\.target) == [.list, nil])
    }

    // MARK: A meeting's crumbs: the prototype's `crumbs()`

    private let standup = MeetingRef(target: "platform-standup/2026-12-08", name: "Platform standup",
                                     time: "09:30", status: "upcoming")
    private let earlierStandup = MeetingRef(target: "platform-standup/2026-12-07", name: "Platform standup",
                                            time: "09:30", status: "done")

    private func meetingCrumbs(_ path: [BriefingRoute],
                               root: BriefingBreadcrumb.Root = .dailyBriefing) -> [BriefingBreadcrumb.Crumb] {
        BriefingBreadcrumb.crumbs(path, root: root, today: "2026-12-08", dayLabel: { _ in "Mon 7 Dec" },
                                  itemTitle: titles)
    }

    @Test func meetingFromTheBriefingToday() {
        let crumbs = meetingCrumbs([.meeting(standup)])
        #expect(crumbs.map(\.label) == ["Daily Briefing", "Meetings today", "Platform standup"])
        #expect(crumbs.map(\.target) == [.list, nil, nil])
    }

    @Test func meetingFromTheBriefingOnAnEarlierDay() {
        let crumbs = meetingCrumbs([.meeting(earlierStandup)])
        #expect(crumbs.map(\.label) == ["Daily Briefing", "Platform standup", "Mon 7 Dec"])
        #expect(crumbs.map(\.target) == [.list, nil, nil])
    }

    @Test func meetingFromTheMeetingsPageToday() {
        let crumbs = meetingCrumbs([.meeting(standup)], root: .meetings)
        #expect(crumbs.map(\.label) == ["Meetings", "Platform standup", "Today"])
        #expect(crumbs.map(\.target) == [.list, nil, nil])
    }

    @Test func meetingFromTheMeetingsPageOnAnEarlierDay() {
        let crumbs = meetingCrumbs([.meeting(earlierStandup)], root: .meetings)
        #expect(crumbs.map(\.label) == ["Meetings", "Platform standup", "Mon 7 Dec"])
        #expect(crumbs.map(\.target) == [.list, nil, nil])
    }

    @Test func noteOverAMeeting() {
        let crumbs = meetingCrumbs([.meeting(standup), .note("people/priya")], root: .meetings)
        #expect(crumbs.map(\.label) == ["Meetings", "Platform standup", "Today", "priya"])
        #expect(crumbs.map(\.target) == [.list, nil, .depth(0), nil])
    }

    /// A meeting opened from a link on another page adds only its name, a link while a page is over it.
    @Test func aMeetingOverANoteAddsItsName() {
        let crumbs = meetingCrumbs([.note("people/priya"), .meeting(earlierStandup), .note("people/sam")])
        #expect(crumbs.map(\.label) == ["Daily Briefing", "priya", "Platform standup", "sam"])
        #expect(crumbs.map(\.target) == [.list, .depth(0), .depth(1), nil])
    }

    /// A prep link that names no dated file has no day: its crumb is its name, as a note's is.
    @Test func anUndatedMeetingIsNamedOnly() {
        let undated = MeetingRef(target: "notes/kickoff", name: "Kickoff", time: nil, status: nil)
        #expect(meetingCrumbs([.meeting(undated)]).map(\.label) == ["Daily Briefing", "Kickoff"])
        #expect(meetingCrumbs([.meeting(undated)], root: .meetings).map(\.label) == ["Meetings", "Kickoff"])
    }

    @Test func theRootsAreNamed() {
        #expect(BriefingBreadcrumb.Root.dailyBriefing.label == "Daily Briefing")
        #expect(BriefingBreadcrumb.Root.meetings.label == "Meetings")
    }

    /// The day follows the reader's locale; the calendar's zone, not the machine's, names the day.
    @MainActor @Test func aMeetingDayIsShortAndLocal() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "Europe/Prague"))
        #expect(BriefingBreadcrumb.meetingDay("2026-12-07", calendar: calendar, locale: Locale(identifier: "en_US"))
                == "Mon, Dec 7")
        #expect(BriefingBreadcrumb.meetingDay("2026-12-07", calendar: calendar, locale: Locale(identifier: "en_GB"))
                == "Mon 7 Dec")
        #expect(BriefingBreadcrumb.meetingDay("not-a-day", calendar: calendar, locale: Locale(identifier: "en_US"))
                == "not-a-day")
    }

    @Test func aMeetingRefReadsItsDate() {
        func date(_ target: String) -> String? {
            MeetingRef(target: target, name: "x", time: nil, status: nil).date
        }
        #expect(date("platform-standup/2026-12-08") == "2026-12-08")
        #expect(date("notes/kickoff") == nil)
        #expect(date("knowledge-base/work/meetings/platform-standup/2026-12-08.md") == "2026-12-08")
        #expect(date("platform-standup/2026-12-08.MD|prep") == "2026-12-08")
        #expect(date("platform-standup/2026-12-08#Notes") == "2026-12-08")
        #expect(date("platform-standup/2026-1-08") == nil)
        #expect(date("platform-standup/2026-13-45") == nil, "an impossible date")
        #expect(date("platform-standup/2026-02-30") == nil, "an impossible date")
        #expect(date("platform-standup/2027-02-29") == nil, "not a leap year")
        #expect(date("platform-standup/2028-02-29") == "2028-02-29")
    }

    @Test func aRailRowWithPrepHasARef() throws {
        let row = MeetingRow(id: 0, time: "09:30", name: "**Platform** standup",
                             prepNote: "platform-standup/2026-12-08", status: "upcoming")
        let ref = try #require(MeetingRef(row: row))
        #expect(ref.target == "platform-standup/2026-12-08")
        #expect(ref.name == "Platform standup")
        #expect(ref.time == "09:30")
        #expect(ref.status == "upcoming")
        #expect(ref.date == "2026-12-08")
    }

    @Test func aRowWithoutPrepHasNoRef() {
        let row = MeetingRow(id: 0, time: "09:30", name: "Platform standup", prepNote: nil, status: "upcoming")
        #expect(MeetingRef(row: row) == nil)
    }

    /// A run that rewrites the day's file while a meeting page is open changes the rail row's Status (and
    /// maybe its time); the page stays the same page, with its drafts.
    @MainActor @Test func aRailRowWhoseStatusChangesKeepsTheOpenMeetingPage() throws {
        let before = MeetingRow(id: 0, time: "09:30", name: "Platform standup",
                                prepNote: "platform-standup/2026-12-08", status: "upcoming")
        let after = MeetingRow(id: 0, time: "09:45", name: "Platform standup",
                               prepNote: "platform-standup/2026-12-08", status: "done")
        let open = BriefingRoute.meeting(try #require(MeetingRef(row: before)))
        let rewritten = BriefingRoute.meeting(try #require(MeetingRef(row: after)))
        var stack = BriefingStack()
        stack.push(open)
        let page = stack.topID
        stack.push(rewritten)
        #expect(stack.topID == page)
        #expect(stack.path.count == 1)
        let drafts = PageDrafts()
        drafts.set("half", .comment, on: open)
        drafts.prune(keeping: stack.path)
        #expect(drafts.text(.comment, on: rewritten) == "half")
        // Another meeting file is another page.
        stack.push(.meeting(earlierStandup))
        #expect(stack.topID != page)
    }

    /// Without a today, no meeting is today's: a dated meeting is named, then its day, from either root.
    @Test func crumbsWithoutATodayNameTheDay() {
        let fromBriefing = BriefingBreadcrumb.crumbs([.meeting(standup)], today: nil, dayLabel: { _ in "Tue 8 Dec" },
                                                     itemTitle: titles)
        #expect(fromBriefing.map(\.label) == ["Daily Briefing", "Platform standup", "Tue 8 Dec"])
        #expect(fromBriefing.map(\.target) == [.list, nil, nil])
        let fromMeetings = BriefingBreadcrumb.crumbs([.meeting(standup)], root: .meetings, today: nil,
                                                     dayLabel: { _ in "Tue 8 Dec" }, itemTitle: titles)
        #expect(fromMeetings.map(\.label) == ["Meetings", "Platform standup", "Tue 8 Dec"])
    }

    // MARK: One meeting file, one route

    /// A vault with `knowledge-base/work/meetings/platform-standup/2026-12-08.md`, removed when the test ends.
    private final class MeetingVault {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("briefing-stack-\(UUID().uuidString)", isDirectory: true)
        static let path = "knowledge-base/work/meetings/platform-standup/2026-12-08.md"

        /// `written`: false leaves the meetings folder empty, as before a run writes the day's file.
        init(written: Bool = true) throws {
            let file = root.appendingPathComponent(Self.path)
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            if written { try write() }
        }

        func write() throws {
            try "# Platform standup\n".write(to: root.appendingPathComponent(Self.path), atomically: true,
                                              encoding: .utf8)
        }

        deinit { try? FileManager.default.removeItem(at: root) }

        func resolve(_ target: String) -> String? { MeetingsCatalog.resolve(target, scoutDirectory: root) }
    }

    /// Every form of a link to one meeting file is one route, the file's vault-relative path, so one file is
    /// never two pages (two editors, two drafts) on the stack.
    @Test func everyFormOfALinkToAMeetingFileIsOneRoute() throws {
        let vault = try MeetingVault()
        let forms = ["platform-standup/2026-12-08", "platform-standup/2026-12-08|prep",
                     "work/meetings/platform-standup/2026-12-08", MeetingVault.path]
        let routes = forms.map {
            BriefingRoute.meeting(MeetingRef(target: $0, name: "Platform standup", time: nil, status: nil))
                .resolvingMeeting(vault.resolve)
        }
        for route in routes {
            guard case .meeting(let ref) = route else {
                Issue.record("\(route) is not a meeting")
                continue
            }
            #expect(ref.target == MeetingVault.path)
            #expect(ref.date == "2026-12-08")
        }
        #expect(Set(routes).count == 1)
        var stack = BriefingStack()
        for form in forms {
            stack.push(.meeting(MeetingRef(target: form, name: "Platform standup", time: nil, status: nil)),
                       resolveMeeting: vault.resolve)
        }
        #expect(stack.path.count == 1)
    }

    /// The rail's Prep link and a link inside a note to the same file open one page.
    @Test func aRailRowAndALinkToOneFileAreOneRoute() throws {
        let vault = try MeetingVault()
        let row = MeetingRow(id: 0, time: "09:30", name: "Platform standup",
                             prepNote: "platform-standup/2026-12-08", status: "upcoming")
        let fromRail = BriefingRoute.meeting(try #require(MeetingRef(row: row))).resolvingMeeting(vault.resolve)
        let fromLink = BriefingLinkRoute.route(for: "work/meetings/platform-standup/2026-12-08.md", in: [],
                                               resolveMeeting: vault.resolve).resolvingMeeting(vault.resolve)
        #expect(fromRail == fromLink)
        var stack = BriefingStack()
        stack.push(.meeting(try #require(MeetingRef(row: row))), resolveMeeting: vault.resolve)
        let page = stack.topID
        stack.push(fromLink, resolveMeeting: vault.resolve)
        #expect(stack.path.count == 1)
        #expect(stack.topID == page)
    }

    /// A meeting file not written yet keeps its link, without the alias, the heading and ".md".
    @Test func aMissingMeetingFileKeepsTheStrippedLink() throws {
        let vault = try MeetingVault()
        for form in ["platform-standup/2026-12-09.md|prep", "platform-standup/2026-12-09#Notes",
                     " platform-standup/2026-12-09 "] {
            let route = BriefingRoute.meeting(MeetingRef(target: form, name: "Platform standup", time: nil,
                                                         status: nil)).resolvingMeeting(vault.resolve)
            #expect(route == .meeting(MeetingRef(target: "platform-standup/2026-12-09", name: "x", time: nil,
                                                 status: nil)), "\(form)")
            if case .meeting(let ref) = route {
                #expect(ref.target == "platform-standup/2026-12-09", "\(form)")
                #expect(ref.date == "2026-12-09")
            }
        }
    }

    /// Only a dated meeting target is stripped: any other Prep target (a heading anchor, a URL) stays as written.
    @Test func anUndatedTargetStaysAsWritten() {
        for target in ["notes/kickoff#Agenda", "https://example.com/doc.md", "notes/kickoff.md|prep"] {
            let route = BriefingRoute.meeting(MeetingRef(target: target, name: "Kickoff", time: nil, status: nil))
                .resolvingMeeting { _ in nil }
            guard case .meeting(let ref) = route else { continue }
            #expect(ref.target == target)
        }
    }

    /// Links not written yet that differ only in case are one route (the catalog matches names that way).
    @Test func unresolvedLinksDifferingInCaseAreOneRoute() {
        let lower = BriefingRoute.meeting(MeetingRef(target: "platform-standup/2026-12-09", name: "a", time: nil,
                                                     status: nil))
        let upper = BriefingRoute.meeting(MeetingRef(target: "Platform-Standup/2026-12-09", name: "b", time: nil,
                                                     status: nil))
        #expect(lower == upper)
        #expect(Set([lower, upper]).count == 1)
        var stack = BriefingStack()
        stack.push(lower)
        stack.push(.note("people/priya"))
        stack.push(upper)
        #expect(stack.path == [lower])
    }

    /// A meeting opened before a run wrote its file, opened again (by the rail or by a link) once the file is
    /// there: one page, the same id, its target now the file's path.
    @Test func aMeetingOpenedBeforeItsFileIsTheSamePageAfter() throws {
        let vault = try MeetingVault(written: false)
        let row = MeetingRow(id: 0, time: "09:30", name: "Platform standup",
                             prepNote: "platform-standup/2026-12-08", status: "upcoming")
        let reopenings: [(String, BriefingRoute)] = [
            ("rail", .meeting(try #require(MeetingRef(row: row)))),
            ("link", .meeting(MeetingRef(target: "platform-standup/2026-12-08|prep", name: "x", time: nil,
                                         status: nil))),
        ]
        for (way, again) in reopenings {
            try? FileManager.default.removeItem(at: vault.root.appendingPathComponent(MeetingVault.path))
            var stack = BriefingStack()
            stack.push(.meeting(try #require(MeetingRef(row: row))), resolveMeeting: vault.resolve)
            let page = stack.topID
            guard case .meeting(let before)? = stack.top else { Issue.record("\(way): not a meeting"); continue }
            #expect(before.target == "platform-standup/2026-12-08", "\(way)")
            stack.push(.note("people/priya"))
            try vault.write()
            var asked = 0
            let route: BriefingRoute = way == "link"
                ? BriefingLinkRoute.route(for: "platform-standup/2026-12-08|prep", in: [],
                                          resolveMeeting: vault.resolve)
                : again
            stack.push(route, resolveMeeting: { asked += 1; return vault.resolve($0) })
            #expect(stack.path.count == 1, "\(way)")
            #expect(stack.topID == page, "\(way)")
            guard case .meeting(let after)? = stack.top else { Issue.record("\(way): not a meeting"); continue }
            #expect(after.target == MeetingVault.path, "\(way)")
            #expect(after.isResolved, "\(way)")
            #expect(after.name == "Platform standup", "\(way): the open page keeps its name")
            // The rail's row is resolved once, then the one unresolved entry; a link came resolved.
            #expect(asked == (way == "link" ? 1 : 2), "\(way)")
        }
    }

    /// The page re-normalises its own route when its file appears: the same page, the file's path.
    @Test func aMeetingIsRenormalisedInPlace() {
        var stack = BriefingStack()
        stack.push(.meeting(standup))
        stack.push(.note("people/priya"))
        let ids = stack.pageIDs
        stack.renormalise(meetingAt: 0, to: "knowledge-base/work/meetings/platform-standup/2026-12-08.md")
        #expect(stack.pageIDs == ids)
        guard case .meeting(let ref) = stack.path[0] else {
            Issue.record("not a meeting")
            return
        }
        #expect(ref.target == "knowledge-base/work/meetings/platform-standup/2026-12-08.md")
        #expect(ref.isResolved)
        #expect(ref.name == "Platform standup")
        // Not a meeting, or no such depth: nothing changes.
        let before = stack
        stack.renormalise(meetingAt: 1, to: "x")
        stack.renormalise(meetingAt: 5, to: "x")
        #expect(stack == before)
    }

    /// What the page does on a stack change (`ActionItemsView.stackChanged`): a push that goes back to a
    /// meeting drops the pages above it with their drafts, and the page slot's holder takes the keys; a page
    /// re-normalised in place keeps its drafts and its keys.
    @MainActor @Test func goingBackToAMeetingDropsThePagesAboveWithTheirDrafts() {
        let drafts = PageDrafts()
        var stack = BriefingStack()
        stack.push(.meeting(standup))
        drafts.set("agenda", .comment, on: .meeting(standup))
        stack.push(.item(k))
        drafts.set("half", .comment, on: .item(k))
        var old = stack
        stack.push(.meeting(standup))
        drafts.follow(from: old, to: stack)
        #expect(BriefingStack.handsKeysToHolder(from: old, to: stack))
        #expect(drafts.text(.comment, on: .item(k)) == "")
        #expect(drafts.text(.comment, on: .meeting(standup)) == "agenda")
        old = stack
        let path = "knowledge-base/work/meetings/platform-standup/2026-12-08.md"
        stack.renormalise(meetingAt: 0, to: path)
        drafts.follow(from: old, to: stack)
        #expect(!BriefingStack.handsKeysToHolder(from: old, to: stack))
        #expect(drafts.text(.comment, on: .meeting(MeetingRef(target: path, name: "", time: nil, status: nil)))
                == "agenda")
    }

    /// Opening a meeting already on the stack goes back to its page rather than stacking it again; other
    /// pages stack as before (an action item may appear twice, as a browser's history does).
    @Test func aMeetingAlreadyOnTheStackIsGoneBackTo() {
        var stack = BriefingStack()
        stack.push(.meeting(standup))
        let page = stack.topID
        stack.push(.note("people/priya"))
        stack.push(.item(k))
        stack.push(.meeting(MeetingRef(target: "platform-standup/2026-12-08", name: "platform-standup",
                                       time: nil, status: nil)))
        #expect(stack.path == [.meeting(standup)])
        #expect(stack.topID == page)
        stack.push(.item(k))
        stack.push(.item(k2))
        stack.push(.item(k))
        #expect(stack.path == [.meeting(standup), .item(k), .item(k2), .item(k)])
    }

    @Test func noteNames() {
        #expect(BriefingBreadcrumb.noteName("people/priya#Role") == "priya")
        #expect(BriefingBreadcrumb.noteName("Platform auth.md") == "Platform auth")
        #expect(BriefingBreadcrumb.noteName("people/sam") == "sam")
    }

    /// As the prototype: "k of N" and Previous / Next only on an action item page opened from the list.
    @Test func thePagerShowsOnlyOnAnActionItemOverTheList() {
        var stack = BriefingStack()
        #expect(!stack.showsPager)
        stack.push(.item(k))
        #expect(stack.showsPager)
        stack.push(.note("people/priya"))
        #expect(!stack.showsPager)
        stack.push(.item(k2))
        #expect(!stack.showsPager, "an action item opened from a note")
        stack.popToList()
        stack.push(.digest)
        #expect(!stack.showsPager)
    }

    /// A meeting opened from a link is named by its slug until its page has read the file; then by the title.
    @Test func aMeetingCrumbTakesTheFilesTitleOnceRead() {
        let link = MeetingRef(target: "knowledge-base/work/meetings/platform-standup/2026-12-08.md",
                              name: "platform-standup", time: nil, status: nil, isResolved: true)
        let path: [BriefingRoute] = [.note("people/priya"), .meeting(link)]
        let before = BriefingBreadcrumb.crumbs(path, itemTitle: { _ in nil })
        #expect(before.last?.label == "platform-standup")
        let after = BriefingBreadcrumb.crumbs(path, meetingTitle: { $0 == 1 ? "Platform standup" : nil },
                                              itemTitle: { _ in nil })
        #expect(after.map(\.label) == ["Daily Briefing", "priya", "Platform standup"])
        // First on the stack, before its day.
        let first = BriefingBreadcrumb.crumbs([.meeting(link)], root: .meetings, today: "2026-12-09",
                                              meetingTitle: { _ in "Platform standup" }, itemTitle: { _ in nil })
        #expect(first.map(\.label) == ["Meetings", "Platform standup", "2026-12-08"])
    }

    // MARK: A question's page

    private let asked = "Who owns the renewal thread now: Priya or Sam?"

    private func questionCrumbs(_ path: [BriefingRoute], root: BriefingBreadcrumb.Root) -> [BriefingBreadcrumb.Crumb] {
        BriefingBreadcrumb.crumbs(path, root: root,
                                  questionTitle: { $0 == "q-8a9c4992a411" ? asked : nil }, itemTitle: titles)
    }

    @Test func aQuestionPushedTwiceIsOnePage() {
        var stack = BriefingStack()
        stack.push(.question("q-8a9c4992a411"))
        let page = stack.topID
        stack.push(.question("q-8a9c4992a411"))
        #expect(stack.path == [.question("q-8a9c4992a411")])
        #expect(stack.topID == page)
        // Another question is another page.
        stack.push(.question("q-bcc10157958b"))
        #expect(stack.path.count == 2)
        #expect(stack.topID != page)
        #expect(!stack.showsPager)
    }

    @Test func aQuestionFromTheQuestionsPageSitsUnderQuestions() {
        let crumbs = questionCrumbs([.question("q-8a9c4992a411")], root: .questions)
        #expect(crumbs.map(\.label) == ["Questions", asked])
        #expect(crumbs.map(\.target) == [.list, nil])
    }

    @Test func aQuestionFromTheDailyBriefingSitsUnderScoutIsAsking() {
        let crumbs = questionCrumbs([.question("q-8a9c4992a411")], root: .dailyBriefing)
        #expect(crumbs.map(\.label) == ["Daily Briefing", "Scout is asking", asked])
        #expect(crumbs.map(\.target) == [.list, nil, nil])
    }

    @Test func aNoteOpenedFromAQuestionMakesTheQuestionALink() {
        let path: [BriefingRoute] = [.question("q-8a9c4992a411"),
                                     .note("knowledge-base/work/projects/client-renewals.md")]
        let fromQuestions = questionCrumbs(path, root: .questions)
        #expect(fromQuestions.map(\.label) == ["Questions", asked, "client-renewals"])
        #expect(fromQuestions.map(\.target) == [.list, .depth(0), nil])
        let fromBriefing = questionCrumbs(path, root: .dailyBriefing)
        #expect(fromBriefing.map(\.label) == ["Daily Briefing", "Scout is asking", asked, "client-renewals"])
        #expect(fromBriefing.map(\.target) == [.list, nil, .depth(0), nil])
    }

    /// "Scout is asking" says where the first page came from: a question reached from another page has none.
    @Test func aQuestionDeeperOnTheStackHasNoBlockCrumb() {
        let crumbs = questionCrumbs([.digest, .question("q-8a9c4992a411")], root: .dailyBriefing)
        #expect(crumbs.map(\.label) == ["Daily Briefing", "Scout Digest", asked])
    }

    @Test func aQuestionTheListNoLongerHoldsIsNamedQuestion() {
        let crumbs = questionCrumbs([.question("q-000000000000")], root: .questions)
        #expect(crumbs.map(\.label) == ["Questions", "Question"])
    }
}
