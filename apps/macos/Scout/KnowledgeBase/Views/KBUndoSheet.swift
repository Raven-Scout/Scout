import SwiftUI

/// Takes back what an entry of "New and changed" did. It first shows each
/// note and what would change in it; nothing is written before Undo.
struct KBUndoSheet: View {
    @StateObject private var model: KBUndoModel
    let onClose: () -> Void
    /// Notes whose lines the owner showed or hid, against how they start
    /// (`KBUndoRequest.showsLinesAtFirst`).
    @State private var flipped: Set<String> = []

    init(model: @autoclosure @escaping () -> KBUndoModel, onClose: @escaping () -> Void) {
        _model = StateObject(wrappedValue: model())
        self.onClose = onClose
    }

    static let title = "Undo these changes?"
    static let promise = "Edits saved later to other parts of a note stay. You can undo the undo."
    /// Git can't tell who typed a line, so this is said every time.
    static let savedAlong = "Anything you typed in these notes while Scout was working on them was saved with its "
        + "changes and goes back too. Check the lines first."

    static let reasonLabel = "Why? (optional)"
    static let reasonHelp = "Scout reads this before it edits your notes. It won't make the same change again unless "
        + "something new supports it, and then it asks you first."

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(Self.title)
                .dsFont(.headline, .serif, weight: .semibold).foregroundStyle(DS.Ink.p1)
                .accessibilityAddTraits(.isHeader)
            Text(verbatim: model.request.sentence)
                .font(DS.font(.body)).foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
            content.frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            reasonField
            buttons
        }
        .padding(20)
        .frame(minWidth: 560, idealWidth: 640, minHeight: 400, idealHeight: 520)
        .task { await model.look() }
    }

    @ViewBuilder
    private var content: some View {
        switch model.state {
        case .looking:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("Checking what this would change…").font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
            }
            .accessibilityElement(children: .combine)
        case .ready(let report): list(report, enabled: true)
        case .undoing(let report): list(report, enabled: false)
        case .done(let notes):
            Text(Self.doneSentence(notes: notes))
                .font(DS.font(.body)).foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
        case .failed(let failure):
            DSBanner(tone: .warning, title: failure == .unclear ? "Check these notes" : "Not undone",
                     message: failure.message, actions: [])
        }
    }

    nonisolated static func doneSentence(notes: Int) -> String {
        notes == 0 ? "These notes were already as they were before."
            : "Done. \(PlainText.count(notes, "note")) went back, and this is listed as a change of its own."
    }

    private func list(_ report: KBUndoReport, enabled: Bool) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if report.files.isEmpty && report.refused.isEmpty {
                    Text("Nothing to undo: these notes already are as they were before.")
                        .font(DS.font(.body)).foregroundStyle(DS.Ink.p2)
                } else if !report.files.isEmpty {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(Self.savedAlong).font(DS.font(.label)).foregroundStyle(DS.Ink.p1)
                            .fixedSize(horizontal: false, vertical: true)
                        Text(Self.promise).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                ForEach(report.files) { file in fileRow(file).disabled(!enabled) }
                if !report.refused.isEmpty {
                    Text("Can't be undone").font(DS.font(.label, weight: .semibold)).foregroundStyle(DS.Ink.p2)
                    ForEach(report.refused) { refused in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: refused.name).font(DS.font(.label, weight: .medium)).foregroundStyle(DS.Ink.p1)
                            Text(verbatim: refused.message).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
                if !report.already.isEmpty && !(report.files.isEmpty && report.refused.isEmpty) {
                    Text("\(PlainText.count(report.already.count, "other note")) already as before.")
                        .font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    @ViewBuilder
    private var reasonField: some View {
        if !request.undoesAnUndo, asksWhy {
            VStack(alignment: .leading, spacing: 4) {
                Text(Self.reasonLabel).font(DS.font(.label, weight: .medium)).foregroundStyle(DS.Ink.p1)
                    .accessibilityHidden(true)
                TextField("", text: $model.reason)
                    .dsField()
                    .disabled(isUndoing)
                    .accessibilityLabel(Self.reasonLabel)
                    .accessibilityHint(Self.reasonHelp)
                Text(Self.reasonHelp).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var request: KBUndoRequest { model.request }

    /// While there is something to undo.
    private var asksWhy: Bool {
        switch model.state {
        case .ready(let report), .undoing(let report): return !report.files.isEmpty
        default: return false
        }
    }

    private func fileRow(_ file: KBUndoReport.File) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle(isOn: Binding(
                get: { !model.leftOut.contains(file.path) },
                set: { model.setIncluded(file.path, $0) })) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(verbatim: file.name).font(DS.font(.label, weight: .medium)).foregroundStyle(DS.Ink.p1)
                    Text(verbatim: file.sentence).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                }
            }
            .toggleStyle(.checkbox)
            if let diff = file.diff, !diff.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    // A button, not a DisclosureGroup: on macOS that one's
                    // words don't react to a click, only its small arrow.
                    let open = flipped.contains(file.path) != model.request.showsLinesAtFirst
                    Button(open ? "Hide the lines" : "Show the lines") {
                        flipped.formSymmetricDifference([file.path])
                    }
                    .buttonStyle(.ds(.link, size: .small))
                    .accessibilityLabel("\(open ? "Hide" : "Show") the lines that change in \(file.name)")
                    if open {
                        ScrollView(.horizontal) {
                            Text(verbatim: file.diffCut ? diff + "\n…" : diff)
                                .font(DS.font(.caption2, .mono)).foregroundStyle(DS.Ink.p1)
                                .textSelection(.enabled)
                                .padding(8)
                        }
                        .background(DS.Paper.sunk)
                        .accessibilityLabel("Lines with a minus go, lines with a plus come back")
                    }
                }
                .padding(.leading, 20)
            }
        }
    }

    @ViewBuilder
    private var buttons: some View {
        HStack(spacing: 10) {
            Button(closeTitle) { onClose() }
                .buttonStyle(.dsSecondary)
                .keyboardShortcut(.cancelAction)
                .disabled(isUndoing)
            Spacer()
            switch model.state {
            case .ready(let report) where !report.files.isEmpty:
                Button("Undo \(PlainText.count(model.chosen.count, "note"))") { Task { await model.undo() } }
                    .buttonStyle(.dsPrimary)
                    .disabled(model.chosen.isEmpty)
            case .undoing:
                Button("Undoing…") {}.buttonStyle(.dsPrimary).disabled(true)
            case .failed(let failure) where failure != .engineTooOld && failure != .firstSave && failure != .unclear:
                Button("Look again") { Task { await model.look() } }.buttonStyle(.dsPrimary)
            default: EmptyView()
            }
        }
    }

    private var isUndoing: Bool { if case .undoing = model.state { return true } else { return false } }

    private var closeTitle: String {
        switch model.state {
        case .done, .failed: return "Close"
        default: return "Cancel"
        }
    }
}
