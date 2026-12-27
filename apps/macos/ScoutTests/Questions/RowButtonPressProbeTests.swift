import AppKit
import SwiftUI
import Testing
@testable import Scout

/// TEMPORARY probe (remove with the fix): which of the Questions row button's surroundings makes an
/// assistive press fail on CI with kAXErrorFailure. Round 2: style, value and a hovering parent are not it.
@MainActor
@Suite("Row button press probe", .serialized)
struct RowButtonPressProbeTests {
    private struct Variant: View {
        let id: String
        let removes: Bool
        let scrolls: Bool
        let tapParent: Bool
        let pressed: () -> Void
        @State private var gone = false

        private var button: some View {
            Button {
                pressed()
                if removes { gone = true }
            } label: {
                VStack(alignment: .leading) { Text("Who owns it?"); Text("A passage") }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plainHit)
            .accessibilityLabel("Who owns it?")
            .accessibilityValue("A passage")
            .accessibilityIdentifier(id)
        }

        private var row: some View {
            Group {
                if tapParent {
                    HStack { button; Text("›") }.contentShape(Rectangle()).onTapGesture { pressed() }
                } else {
                    HStack { button; Text("›") }
                }
            }
            .accessibilityElement(children: .contain)
        }

        var body: some View {
            Group {
                if gone {
                    Text("Opened")
                } else if scrolls {
                    ScrollView { LazyVStack { row } }
                } else {
                    row
                }
            }
        }
    }

    @Test func whichSurroundingTakesAPress() async {
        var results: [String] = []
        for removes in [true, false] {
            for scrolls in [true, false] {
                for tapParent in [true, false] {
                    var fired = 0
                    let id = "probe-\(removes ? "removes" : "stays")-\(scrolls ? "scroll" : "flat")-\(tapParent ? "tap" : "notap")"
                    let host = NSHostingView(rootView: Variant(id: id, removes: removes, scrolls: scrolls,
                                                               tapParent: tapParent) { fired += 1 })
                    host.frame = CGRect(x: 0, y: 0, width: 400, height: 200)
                    let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
                    window.isReleasedWhenClosed = false
                    window.contentView = host
                    let ok = await AccessibilityTree.press(id, in: host)
                    results.append("\(id): press=\(ok) fired=\(fired) \(AccessibilityTree.lastPressFailure)")
                    window.contentView = nil
                }
            }
        }
        Issue.record("PROBE\n\(results.joined(separator: "\n"))")
    }
}
