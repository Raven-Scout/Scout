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
    @Test func pageDraftsAreKeptByRouteAndField() {
        let drafts = PageDrafts()
        drafts.set("half", .comment, on: .item(k))
        drafts.set("go", .agentPrompt, on: .item(k))
        #expect(drafts.text(.comment, on: .item(k2)) == "")
        drafts.move(from: .item(k), to: .item(k2))
        #expect(drafts.text(.comment, on: .item(k)) == "")
        #expect(drafts.text(.comment, on: .item(k2)) == "half")
        #expect(drafts.binding(.agentPrompt, on: .item(k2)).wrappedValue == "go")
        drafts.binding(.comment, on: .item(k2)).wrappedValue = ""
        #expect(drafts.text(.comment, on: .item(k2)) == "")
    }

    /// A page that left the stack (Back, a crumb, the list) leaves no draft behind for a later visit.
    @MainActor @Test func draftsOfRoutesNoLongerOnTheStackAreDropped() {
        let drafts = PageDrafts()
        drafts.set("half", .comment, on: .item(k))
        drafts.set("go", .agentPrompt, on: .item(k2))
        drafts.prune(keeping: [.item(k2), .note("people/priya")])
        #expect(drafts.text(.comment, on: .item(k)) == "")
        #expect(drafts.text(.agentPrompt, on: .item(k2)) == "go")
        drafts.prune(keeping: [])
        #expect(drafts.text(.agentPrompt, on: .item(k2)) == "")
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
        stack.push(.item(stale)) { _ in id }
        #expect(stack.path == [.item(fresh)])
        // Keys that find different action items, or nothing, are different pages.
        stack.push(.item(k2)) { $0 == k2 ? UUID() : id }
        #expect(stack.path == [.item(fresh), .item(k2)])
        var unresolved = BriefingStack()
        unresolved.push(.item(fresh))
        unresolved.push(.item(stale)) { _ in nil }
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

    @Test func prepCrumbs() {
        let crumbs = BriefingBreadcrumb.crumbs(
            [.prep(note: "platform-standup/2026-12-08", meeting: "Platform standup")], itemTitle: titles)
        #expect(crumbs.map(\.label) == ["Daily Briefing", "Meetings today", "Platform standup"])
        #expect(crumbs.map(\.target) == [.list, nil, nil])
    }

    /// On an earlier day the crumb names the meetings as the rail's card does.
    @Test func prepCrumbsOnAnEarlierDayFollowTheRail() {
        let crumbs = BriefingBreadcrumb.crumbs(
            [.prep(note: "platform-standup/2026-12-08", meeting: "Platform standup")],
            meetingsTitle: "Meetings on 8 Dec", itemTitle: titles)
        #expect(crumbs.map(\.label) == ["Daily Briefing", "Meetings on 8 Dec", "Platform standup"])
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
}
