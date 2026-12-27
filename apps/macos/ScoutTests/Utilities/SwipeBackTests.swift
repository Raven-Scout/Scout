import AppKit
import Testing
import WebKit
@testable import Scout

/// The rule for when a trackpad scroll starts the Back swipe on a page.
struct SwipeBackTests {
    private func starts(enabled: Bool = true, began: Bool = true, precise: Bool = true, deltaX: CGFloat = 6,
                        deltaY: CGFloat = 1, inside: Bool = true, canScrollBack: Bool = false) -> Bool {
        SwipeBackView.startsSwipe(enabled: enabled, began: began, precise: precise, deltaX: deltaX, deltaY: deltaY,
                                  inside: inside, canScrollBack: canScrollBack)
    }

    @Test func aHorizontalTrackpadSwipeTowardBackStartsIt() {
        #expect(starts())
    }

    @Test func onlyTheFinalBackPageNavigates() {
        #expect(!SwipeBackView.completesBack(amount: 0.15, isComplete: false))
        #expect(!SwipeBackView.completesBack(amount: 1, isComplete: false))
        #expect(!SwipeBackView.completesBack(amount: 0, isComplete: true))
        #expect(!SwipeBackView.completesBack(amount: -1, isComplete: true))
        #expect(SwipeBackView.completesBack(amount: 1, isComplete: true))
    }

    @MainActor
    @Test func editorsAndWebContentKeepTheirSwipes() {
        let text = NSTextView()
        #expect(SwipeBackView.reservesSwipe(text))
        text.isEditable = false
        #expect(!SwipeBackView.reservesSwipe(text))
        text.isFieldEditor = true
        #expect(SwipeBackView.reservesSwipe(text))
        let web = WKWebView(frame: .zero, configuration: WKWebViewConfiguration())
        let child = NSView()
        web.addSubview(child)
        #expect(SwipeBackView.reservesSwipe(child))
    }

    @Test func itFollowsTheSystemSettingAndTheGestureShape() {
        #expect(!starts(enabled: false), "Swipe between pages is off in System Settings")
        #expect(!starts(began: false), "only the start of a gesture begins a swipe")
        #expect(!starts(precise: false), "a mouse wheel is not a swipe")
        #expect(!starts(deltaX: -6), "the other direction is not Back")
        #expect(!starts(deltaX: 3, deltaY: 8), "a mostly vertical scroll scrolls")
        #expect(!starts(inside: false), "a swipe outside the page is not its Back")
        #expect(!starts(canScrollBack: true), "a wide table scrolled sideways scrolls back first")
    }
}
