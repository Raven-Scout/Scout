import Foundation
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
