import AppKit
import SwiftUI
import Testing
@testable import Scout

/// TEMPORARY probe (remove with the fix): which of the Questions row button's traits makes an assistive
/// press fail on CI with kAXErrorFailure. Each variant records its outcome; the test fails only to print them.
@MainActor
@Suite("Row button press probe", .serialized)
struct RowButtonPressProbeTests {
    private struct Variant: View {
        let id: String
        let plain: Bool
        let value: Bool
        let hover: Bool
        let pressed: () -> Void
        @State private var hovered = false

        var body: some View {
            let button = Button(action: pressed) {
                VStack(alignment: .leading) { Text("Who owns it?"); Text("A passage") }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
            }
            return Group {
                if plain {
                    button.buttonStyle(.plainHit)
                } else {
                    button.buttonStyle(.dsCard(cornerRadius: 12))
                }
            }
            .accessibilityLabel("Who owns it?")
            .accessibilityValue(value ? "A passage" : "")
            .accessibilityIdentifier(id)
            .help("Open")
            .padding(4)
            .background(hover && hovered ? Color.gray : Color.clear)
            .onHover { if hover { hovered = $0 } }
        }
    }

    @Test func whichVariantTakesAPress() async {
        var results: [String] = []
        for plain in [true, false] {
            for value in [true, false] {
                for hover in [true, false] {
                    var fired = false
                    let id = "probe-\(plain ? "plain" : "card")-\(value ? "value" : "novalue")-\(hover ? "hover" : "nohover")"
                    let host = NSHostingView(rootView: Variant(id: id, plain: plain, value: value, hover: hover) { fired = true })
                    host.frame = CGRect(x: 0, y: 0, width: 400, height: 120)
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
