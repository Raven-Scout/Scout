import AppKit
import ApplicationServices
import SwiftUI
import Testing
@testable import Scout

/// Reads the accessibility tree SwiftUI builds for a view, as VoiceOver
/// reads it, so tests can assert labels, values, selected state and
/// identifiers.
///
/// The tree is read through the `AXUIElement` API that VoiceOver itself
/// uses. A call into the app's own process is answered in process, through
/// the entry point AppKit answers assistive clients with, on the calling
/// thread, so reads run on the main actor: run from another thread, SwiftUI's
/// accessibility code ran there, and on CI it deadlocked with the main
/// thread (SwiftUI's update lock against AppKit's view hierarchy lock).
/// The `accessibility…` methods, and even
/// `accessibilityAttributeValue(_:)`, can disagree with what an assistive
/// client is told: a menu button's `AXDescription` read in process was its
/// symbol's name ("go down") where VoiceOver got our label, and in process a
/// combined element's texts came back as separate children. A test reading
/// the methods could pass on a name VoiceOver never reads.
///
/// SwiftUI only builds that tree when an assistive client asks for it, so a
/// plain `NSHostingView` reports one empty group. Setting the
/// `AXEnhancedUserInterface` attribute on the app — what assistive tools set
/// to switch an app's accessibility on (`AXManualAccessibility` is the
/// Chromium-style twin, set too) — makes it build the tree for hosting views.
@MainActor
enum AccessibilityTree {

    struct Node: CustomStringConvertible {
        let role: String
        /// What VoiceOver names the element: its `AXDescription`, or its
        /// `AXTitle` when that is empty (a menu named by its label's title).
        let label: String
        let value: String
        let identifier: String
        let isSelected: Bool
        /// False for a disabled control (`.disabled(true)`); true when the element does not say.
        var isEnabled: Bool = true
        /// Where the element is, in AppKit screen coordinates (origin at the bottom left of the main screen);
        /// `.zero` when it does not say. Compare frames of one read with each other, never with a fixed point.
        var frame: CGRect = .zero

        var description: String {
            "\(role) label=\"\(label)\" value=\"\(value)\" id=\"\(identifier)\" selected=\(isSelected)"
                + (isEnabled ? "" : " disabled")
        }
    }

    // A process-wide async serial gate (FIFO), used from the main actor only.
    private static var gateHeld = false
    private static var gateWaiters: [CheckedContinuation<Void, Never>] = []

    private static func acquireGate() async {
        if !gateHeld { gateHeld = true; return }
        await withCheckedContinuation { gateWaiters.append($0) }
    }

    private static func releaseGate() {
        if gateWaiters.isEmpty { gateHeld = false } else { gateWaiters.removeFirst().resume() }
    }

    private static let attributes = ["AXEnhancedUserInterface", "AXManualAccessibility"]
        .map { NSAccessibility.Attribute(rawValue: $0) }

    /// How many readers want the tree built. The switch is app-wide and suites
    /// run side by side, so one reader finishing must not turn it off under
    /// another: one-shot reads queue on the gate above, but a
    /// `LiveAccessibilityTree` read switches it on beside them.
    private static var readers = 0

    fileprivate static func switchOn() {
        readers += 1
        if readers == 1 { for attribute in attributes { NSApp.accessibilitySetValue(true, forAttribute: attribute) } }
    }

    fileprivate static func switchOff() {
        readers = max(0, readers - 1)
        if readers == 0 { for attribute in attributes { NSApp.accessibilitySetValue(false, forAttribute: attribute) } }
    }

    /// A window for a reader to host its view in, findable by an assistive
    /// client through its identifier.
    fileprivate static func makeWindow(for host: NSView) -> NSWindow {
        let window = NSWindow(contentRect: host.frame, styleMask: [.titled, .resizable],
                              backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        window.setAccessibilityIdentifier("AccessibilityTree-\(UUID().uuidString)")
        return window
    }

    /// Every element under `view`, depth first.
    ///
    /// `async` because inside the running test-host app SwiftUI picks up the
    /// switch, and fills a new hosting view's tree, on a later main-run-loop
    /// turn. Awaiting yields the main actor without re-entering the run loop
    /// (which crashes the host). The switch is turned off again before
    /// returning, so other suites run with the host as they always did.
    static func nodes<V: View>(of view: V, size: CGSize = CGSize(width: 900, height: 700)) async -> [Node] {
        // The switch is app-wide, so concurrent one-shot readers queue: one
        // caller's disable must never land in the middle of another caller's
        // read. The switch itself is counted, because a `LiveAccessibilityTree`
        // read switches it on without taking this gate.
        await acquireGate()
        defer { releaseGate() }
        switchOn()
        defer { switchOff() }
        try? await Task.sleep(for: .milliseconds(300))
        let host = NSHostingView(rootView: view)
        host.frame = CGRect(origin: .zero, size: size)
        let window = makeWindow(for: host)
        // Ordered in for every read at once (see `read`), behind every other
        // window and never key.
        window.orderBack(nil)
        defer { window.orderOut(nil); window.contentView = nil }
        host.layoutSubtreeIfNeeded()
        host.display()
        var out: [Node]?
        let clock = ContinuousClock()
        // Give the tree a few turns to fill in (a List's rows come after its
        // container); stop once two reads in a row agree.
        var previous = -1
        for _ in 0..<15 {
            let started = clock.now
            out = read(window)
            let took = clock.now - started
            let count = out?.count ?? -1
            if count > 1 && count == previous { break }
            previous = count
            // A read holds the main actor for every element, and other
            // suites share it: on a loaded CI runner back-to-back
            // reads starved them past their time limits. As a
            // `LiveAccessibilityTree` does, leave it idle three quarters of
            // the time.
            try? await Task.sleep(for: max(.milliseconds(100), took * 3))
            host.layoutSubtreeIfNeeded()
            host.display()
        }
        return out ?? unreachable()
    }

    /// Every element in the window that shows `host`, a view a window test already shows: read in place, so
    /// what the test did to that window (clicks, keys) is what the read sees.
    static func nodes(in host: NSView) async -> [Node] {
        await acquireGate()
        defer { releaseGate() }
        switchOn()
        defer { switchOff() }
        try? await Task.sleep(for: .milliseconds(300))
        host.layoutSubtreeIfNeeded()
        host.display()
        guard let window = identified(host.window) else { return unreachable() }
        return read(window) ?? unreachable()
    }

    /// Presses the element with `identifier` in the window that shows `host`, as VoiceOver's press does (no
    /// pointer event). False when no such element offers a press.
    static func press(_ identifier: String, in host: NSView) async -> Bool {
        await acquireGate()
        defer { releaseGate() }
        switchOn()
        defer { switchOff() }
        try? await Task.sleep(for: .milliseconds(300))
        host.layoutSubtreeIfNeeded()
        host.display()
        lastPressFailure = ""
        guard let window = identified(host.window) else { lastPressFailure = "no window"; return false }
        // A client lists only windows that are ordered in, as `read` says: a host that is not shown is,
        // for the press alone.
        let orderedIn = !window.isVisible
        if orderedIn { window.orderBack(nil) }
        defer { if orderedIn { window.orderOut(nil) } }
        guard let root = remoteWindow(window.accessibilityIdentifier()) else {
            lastPressFailure = "the client lists no window \(window.accessibilityIdentifier()) (ordered in: \(orderedIn))"
            return false
        }
        // From the window's children at depth 0, as `read` walks: from the window itself a press reached one
        // level less than a read.
        guard let element = ((copy(root, kAXChildrenAttribute) as? [AXUIElement]) ?? [])
            .lazy.compactMap({ find(identifier, under: $0, depth: 0) }).first else {
            lastPressFailure = "no element \(identifier) under the window (ordered in: \(orderedIn))"
            return false
        }
        let result = AXUIElementPerformAction(element, kAXPressAction as CFString)
        if result != .success {
            var names: CFArray?
            AXUIElementCopyActionNames(element, &names)
            lastPressFailure = "AXPress on \(identifier) returned \(result.rawValue); role "
                + "\(copy(element, kAXRoleAttribute) as? String ?? "?"), actions \((names as? [String]) ?? [])"
        }
        return result == .success
    }

    /// Why the last `press` returned false, for a test's message ("" after one that worked).
    static var lastPressFailure = ""

    /// `window`, findable by an assistive client: one a test made has no identifier yet.
    private static func identified(_ window: NSWindow?) -> NSWindow? {
        guard let window else { return nil }
        if window.accessibilityIdentifier().isEmpty {
            window.setAccessibilityIdentifier("AccessibilityTree-\(UUID().uuidString)")
        }
        return window
    }

    private static func find(_ identifier: String, under element: AXUIElement, depth: Int) -> AXUIElement? {
        guard depth < 40 else { return nil }
        if copy(element, kAXIdentifierAttribute) as? String == identifier { return element }
        for child in (copy(element, kAXChildrenAttribute) as? [AXUIElement]) ?? [] {
            if let found = find(identifier, under: child, depth: depth + 1) { return found }
        }
        return nil
    }

    /// A read that can't reach its window is a test issue: never answered
    /// from the in-process methods instead.
    fileprivate static func unreachable() -> [Node] {
        // A locked screen does this to every read: the app logs "Not vending
        // elements because elementWindow(0) is lower than shield(2001)".
        Issue.record("AccessibilityTree couldn't reach its window through the AXUIElement API (is the screen locked?)")
        return []
    }

    /// Reads `window`'s content as an assistive client does; nil when the
    /// client lists no window with its identifier (yet). A client only lists
    /// windows that are ordered in, so the window is, for the read alone:
    /// behind every other window, never key, so it covers no other test's
    /// window. On the main actor, where the app answers every assistive
    /// request (see the type's comment).
    fileprivate static func read(_ window: NSWindow) -> [Node]? {
        let id = window.accessibilityIdentifier()
        let orderedIn = !window.isVisible
        if orderedIn { window.orderBack(nil) }
        defer { if orderedIn { window.orderOut(nil) } }
        return remoteNodes(windowIdentifier: id)
    }

    /// The window's content as `AXUIElement` reads it, depth first, without
    /// the window's own title bar; nil when no window has the identifier.
    private static func remoteNodes(windowIdentifier: String) -> [Node]? {
        guard let window = remoteWindow(windowIdentifier) else { return nil }
        let windowTitle = copy(window, kAXTitleAttribute) as? String
        let chrome: Set<String> = [kAXCloseButtonSubrole, kAXMinimizeButtonSubrole,
                                   kAXZoomButtonSubrole, kAXFullScreenButtonSubrole]
        var out: [Node] = []
        for child in (copy(window, kAXChildrenAttribute) as? [AXUIElement]) ?? [] {
            if let subrole = copy(child, kAXSubroleAttribute) as? String, chrome.contains(subrole) { continue }
            if copy(child, kAXRoleAttribute) as? String == kAXStaticTextRole,
               let windowTitle, !windowTitle.isEmpty,
               copy(child, kAXValueAttribute) as? String == windowTitle { continue }
            walk(child, into: &out, depth: 0)
        }
        return out
    }

    /// The window with `identifier`, as an assistive client lists it. A popover's window is not one of the
    /// app's windows there: it is an `AXPopover` under the window it opened from, so that is looked for next.
    private static func remoteWindow(_ identifier: String) -> AXUIElement? {
        let app = AXUIElementCreateApplication(getpid())
        let windows = (copy(app, kAXWindowsAttribute) as? [AXUIElement]) ?? []
        if let window = windows.first(where: { copy($0, kAXIdentifierAttribute) as? String == identifier }) {
            return window
        }
        let children = (copy(app, kAXChildrenAttribute) as? [AXUIElement]) ?? []
        for root in windows + children {
            if let element = find(identifier, under: root, depth: 0) { return element }
        }
        return nil
    }

    /// An element's frame from its `AXPosition` and `AXSize`, which are in screen coordinates with the origin at
    /// the main screen's top left, turned into AppKit's, whose origin is its bottom left.
    private static func frame(of element: AXUIElement) -> CGRect {
        var origin = CGPoint.zero, size = CGSize.zero
        guard let position = copy(element, kAXPositionAttribute), CFGetTypeID(position) == AXValueGetTypeID(),
              AXValueGetValue(position as! AXValue, .cgPoint, &origin),
              let extent = copy(element, kAXSizeAttribute), CFGetTypeID(extent) == AXValueGetTypeID(),
              AXValueGetValue(extent as! AXValue, .cgSize, &size) else { return .zero }
        let top = NSScreen.screens.first?.frame.maxY ?? 0
        return CGRect(x: origin.x, y: top - origin.y - size.height, width: size.width, height: size.height)
    }

    private static func walk(_ element: AXUIElement, into out: inout [Node], depth: Int) {
        guard depth < 40 else { return }
        let names = [kAXRoleAttribute, kAXDescriptionAttribute, kAXTitleAttribute, kAXValueAttribute,
                     kAXIdentifierAttribute, kAXSelectedAttribute, kAXChildrenAttribute, kAXEnabledAttribute]
        var raw: CFArray?
        guard AXUIElementCopyMultipleAttributeValues(element, names as CFArray, [], &raw) == .success,
              let values = raw as? [AnyObject], values.count == names.count else { return }
        // A missing attribute comes back as an AXValue holding its error.
        func at(_ i: Int) -> AnyObject? {
            let v = values[i]
            if CFGetTypeID(v) == AXValueGetTypeID(), AXValueGetType(v as! AXValue) == .axError { return nil }
            return v
        }
        func text(_ v: AnyObject?) -> String {
            switch v {
            case let s as String: return s
            case let n as NSNumber: return n.stringValue
            case nil: return ""
            case let other?: return "\(other)"
            }
        }
        // An element with no description is named by its title, as
        // VoiceOver names it.
        var label = text(at(1))
        if label.isEmpty { label = text(at(2)) }
        out.append(Node(role: text(at(0)), label: label, value: text(at(3)), identifier: text(at(4)),
                        isSelected: (at(5) as? NSNumber)?.boolValue ?? false,
                        isEnabled: (at(7) as? NSNumber)?.boolValue ?? true, frame: frame(of: element)))
        for child in (at(6) as? [AXUIElement]) ?? [] {
            walk(child, into: &out, depth: depth + 1)
        }
    }

    private static func copy(_ element: AXUIElement, _ attribute: String) -> AnyObject? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, attribute as CFString, &value) == .success else { return nil }
        return value
    }
}

/// A view kept hosted across reads, so a test can change the data under a
/// page and see whether the page shows it — `AccessibilityTree.nodes(of:)`
/// builds a fresh host per read, which proves a page renders a state but not
/// that it follows a change.
///
/// Accessibility is switched on, and a `KeyWindowGate` turn held, only while
/// a read runs, never for the whole test: with the switch on beside it, Tab
/// in `FocusContainerWindowTests` stopped reaching its list, and holding the
/// turn for a whole live test kept that suite's tests waiting past their
/// one-minute limit on CI.
@MainActor
final class LiveAccessibilityTree {
    private let window: NSWindow
    private let host: NSView
    private static let readGap: Duration = .milliseconds(400)
    /// How many times a read's own duration the main actor stays free after it.
    private static let idleShare = 3
    /// How long SwiftUI gets to fill the tree in after the switch comes on.
    private static let settle: Duration = .milliseconds(300)

    init<V: View>(_ view: V, size: CGSize = CGSize(width: 1280, height: 860)) async {
        let host = NSHostingView(rootView: view)
        host.frame = CGRect(origin: .zero, size: size)
        self.window = AccessibilityTree.makeWindow(for: host)
        self.host = host
    }

    /// Reads the tree until `condition` holds, for up to `timeout`, yielding
    /// the main actor between reads so SwiftUI applies pending changes.
    /// Returns the last read either way; the caller checks it.
    ///
    /// A read walks the whole window's tree, every element answered on the
    /// main actor, so reads are spaced apart by at least `readGap` and
    /// by `idleShare` times as long as the last read took: other suites share
    /// the main actor, and one with a wall-clock wait
    /// (`DebouncedFileEventsTests`, whose debouncer is main-actor isolated)
    /// starved behind reads every 100 ms, and again behind reads every 400 ms
    /// on a slow CI runner where one read took most of the gap. Keeping the
    /// main actor idle three quarters of the time holds however slow a read
    /// gets. The first read waits too, for the change to land.
    @discardableResult
    func nodes(until condition: ([AccessibilityTree.Node]) -> Bool = { _ in true },
               timeout: Duration = .seconds(15)) async -> [AccessibilityTree.Node] {
        let clock = ContinuousClock()
        let deadline = clock.now + timeout
        var out: [AccessibilityTree.Node]?
        var lastRead: Duration = .zero
        repeat {
            try? await Task.sleep(for: max(Self.readGap, lastRead * Self.idleShare))
            await KeyWindowGate.acquire()
            AccessibilityTree.switchOn()
            try? await Task.sleep(for: Self.settle)
            let started = clock.now
            host.layoutSubtreeIfNeeded()
            host.display()
            out = AccessibilityTree.read(window)
            lastRead = clock.now - started
            AccessibilityTree.switchOff()
            KeyWindowGate.release()
            if let out, out.count > 1 && condition(out) { return out }
        } while clock.now < deadline
        return out ?? AccessibilityTree.unreachable()
    }

    func close() {
        window.contentView = nil
    }
}

extension Array where Element == AccessibilityTree.Node {
    /// Whether any element's label or value contains `text`.
    func shows(_ text: String) -> Bool {
        contains { $0.label.contains(text) || $0.value.contains(text) }
    }

    /// The element with this accessibility identifier.
    func element(_ identifier: String) -> AccessibilityTree.Node? {
        first { $0.identifier == identifier }
    }
}
