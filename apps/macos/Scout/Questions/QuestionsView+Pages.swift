import SwiftUI

/// The pages the Questions page opens over its list (`BriefingStack`, as Meetings keeps one): a question's
/// page, and whatever is opened from it, the note the question sits in or a meeting file linked from there.
extension QuestionsView {
    func push(_ route: BriefingRoute) {
        stack.push(route, resolveMeeting: ActionItemsView.meetingResolver(scoutDirectory))
    }

    /// A link on a page here: a meeting file opens its page, anything else the note page, on this stack. A
    /// link to an action item's context note opens as a note too: this page has no day's action items.
    private func openNote(_ target: String) {
        push(BriefingLinkRoute.route(for: target, in: [],
                                     resolveMeeting: ActionItemsView.meetingResolver(scoutDirectory)))
    }

    private var stackPages: BriefingStackPages {
        BriefingStackPages(stack: $stack, scoutDirectory: scoutDirectory, editors: editors,
                           holder: pageSlotHolder, openNote: openNote, openKBNote: openKBNote)
    }

    @ViewBuilder
    func page(for route: BriefingRoute) -> some View {
        let today = ActionItemsDay.stem(for: now(), timeZone: calendar.timeZone)
        let stackPages = self.stackPages
        let crumbs = BriefingBreadcrumb.crumbs(
            stack.path, root: .questions, today: today,
            dayLabel: { BriefingBreadcrumb.meetingDay($0, calendar: calendar, locale: locale) },
            meetingTitle: stackPages.meetingTitle(at:),
            questionTitle: BriefingStackPages.questionTitle(service)
        ) { _ in nil }
        switch route {
        case .question(let id):
            // No day here: the page's action item row opens the context note.
            stackPages.questionPage(id, route: route, crumbs: crumbs, questions: service, write: write,
                                    drafts: drafts, now: now)
        case .note(let target):
            stackPages.notePage(target, crumbs: crumbs)
        case .meeting(let meeting):
            // No Status, as on Meetings: it shows only on a page opened from the Daily Briefing's rail row.
            stackPages.meetingPage(meeting, route: route, today: today, crumbs: crumbs, railRows: [])
        case .item, .digest:
            // Nothing here opens one (`openNote` never gives it): go back rather than show an empty page.
            Color.clear.onAppear { stack.back() }
        }
    }
}
