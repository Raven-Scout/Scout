import SwiftUI
import AppKit

/// One source/context chip, on a List row and on a Board card. Renders per its
/// targets: an in-app action when the chip has one and this surface handles
/// it, else static text (0 links), a button that opens directly (1 link), or a
/// dropdown listing each target (>1 links).
struct TaskChipView: View {
    let chip: TaskChip

    @Environment(\.openKBNote) private var openKBNote
    @Environment(\.revealTaggedTask) private var revealTaggedTask

    var body: some View {
        if let inApp = inAppAction {
            Button(action: inApp.action) {
                label
            }
            .buttonStyle(.plainHit)
            .help(inApp.help)
            // The system pointer style, not NSCursor push/pop: opening a note
            // switches tabs under the pointer, so a hover-exit never comes.
            .pointerStyle(.link)
        } else {
            linkChip
        }
    }

    private var inAppAction: (action: () -> Void, help: String)? {
        switch chip.inApp {
        case .note(let target)?:
            guard let openKBNote else { return nil }
            return ({ openKBNote(target) }, "Open \(chip.label) in the Knowledge Base")
        case .task(let tag)?:
            guard let revealTaggedTask else { return nil }
            return ({ revealTaggedTask(tag) }, "Show #\(tag)")
        case nil:
            return nil
        }
    }

    @ViewBuilder
    private var linkChip: some View {
        switch chip.links.count {
        case 0:
            label
        case 1:
            Button {
                NSWorkspace.shared.open(chip.links[0].url)
            } label: {
                label
            }
            .buttonStyle(.plainHit)
            .help(chip.links[0].url.absoluteString)
            .keyWindowPointingHand()
        default:
            Menu {
                ForEach(chip.links) { link in
                    Button(link.label) { NSWorkspace.shared.open(link.url) }
                }
            } label: {
                label
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .keyWindowPointingHand()
        }
    }

    private var label: some View {
        HStack(spacing: 4) {
            Image(systemName: glyph)
                .font(DS.font(.micro))
            Text(chip.label)
        }
        .dsTag(.mono)
    }

    private var glyph: String {
        switch chip.glyph {
        case .github:   return "arrow.triangle.pull"
        case .linear:   return "circle.grid.2x2"
        case .slack:    return "bubble.left.and.bubble.right"
        case .carry:    return "calendar"
        case .entity:   return "doc.text"
        case .crossRef: return "number.square"
        case .comments: return "text.bubble"
        case .plain:    return "tag"
        }
    }
}
