import SwiftUI

/// The Questions page (design D8, the prototype's `#questions` and `renderQ`): under the header, the kind
/// and space filters, then Open (grouped by kind), Snoozed and "Answered, waiting for the next run", as
/// `QuestionsListModel.sections` lays them out. Everything it shows comes from `scoutctl questions` through
/// `QuestionsService`; every write goes through `write`, which the window points at `QuestionsWriter`.
///
/// One answer box is open on the page at a time. A failed write lands in the window's
/// `VaultUndoController.problem`, which `WriteFeedbackOverlay` shows, as the Lab's writes do.
struct QuestionsView: View {
    typealias Write = @MainActor (QuestionOp, UndoManager?) async -> Result<QuestionWrite, WriteProblem>

    @EnvironmentObject private var service: QuestionsService
    @EnvironmentObject private var undo: VaultUndoController
    @Environment(\.undoManager) private var undoManager

    private let write: Write
    /// Clicking a card's body: the question's own page (Task 7's route); nothing until then.
    private let onOpen: (String) -> Void
    private let now: () -> Date

    @State private var kind: String?
    @State private var space: String?
    /// The question whose answer box is open.
    @State private var answering: String?
    @State private var draft: String
    /// Questions with a write running: their buttons are off.
    @State private var busy: Set<String> = []

    /// - Parameters:
    ///   - answering, draft: the box open at first, and its text (tests start with one open).
    init(write: @escaping Write, onOpen: @escaping (String) -> Void = { _ in }, now: @escaping () -> Date = Date.init,
         answering: String? = nil, draft: String = "") {
        self.write = write
        self.onOpen = onOpen
        self.now = now
        _answering = State(initialValue: answering)
        _draft = State(initialValue: draft)
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            content
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
        // A re-read that no longer lists the question being answered (a run settled it, or it was answered
        // elsewhere) closes its box and drops the draft.
        .onChange(of: service.document) { _, document in
            if let id = answering, !QuestionsListModel.isOpen(id, in: document) {
                answering = nil
                draft = ""
            }
        }
    }

    // MARK: - Header

    private var header: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(QuestionsListModel.title)
                .dsFont(.display, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
                .fixedSize()
                .accessibilityAddTraits(.isHeader)
            Text(QuestionsListModel.subtitle)
                .dsFont(.label)
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
            if service.availability == .ready || service.document != nil {
                filters
                    .padding(.top, 10)
            }
        }
        // The prototype's `.head { padding: 22px 32px 14px }`.
        .padding(.top, 22)
        .padding(.bottom, 14)
        .padding(.horizontal, 32)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DS.Paper.base)
        .overlay(alignment: .bottom) { EditorialRule() }
    }

    private var filters: some View {
        let spaces = service.document.map(QuestionsListModel.spaces(in:)) ?? []
        return HStack(spacing: 12) {
            EditorialSegmentedControl(selection: $kind, options: QuestionsListModel.kindOptions,
                                      accessibilityLabel: "Kind")
                .fixedSize()
            if spaces.count >= 2 {
                EditorialSegmentedControl(
                    selection: $space,
                    options: [(label: "All spaces", value: Optional<String>.none)]
                        + spaces.map { (label: MeetingsCatalog.spaceLabel($0), value: Optional($0)) },
                    accessibilityLabel: "Space")
                    .fixedSize()
            }
            Spacer(minLength: 0)
        }
    }

    /// The space the list shows: the one picked while the questions still sit in it.
    private func shownSpace(_ document: QuestionsDocument) -> String? {
        guard let space, QuestionsListModel.spaces(in: document).contains(space) else { return nil }
        return space
    }

    // MARK: - Content

    @ViewBuilder
    private var content: some View {
        switch service.availability {
        case .engineTooOld:
            message(icon: "arrow.up.circle", QuestionsListModel.engineTooOld)
        case .engineUnavailable:
            message(icon: "hourglass", QuestionsListModel.engineUnavailable)
        case .loading where service.document == nil:
            ProgressView().frame(maxWidth: .infinity).padding(.top, 40)
            Spacer(minLength: 0)
        case .failed(let m) where service.document == nil:
            DSBanner(tone: .error, title: QuestionsListModel.failed(m), actions: [retry])
                .padding(.horizontal, 32)
                .padding(.top, 20)
            Spacer(minLength: 0)
        default:
            ThinScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    // A failed re-read over the last good list, which stays.
                    if case .failed(let m) = service.availability {
                        DSBanner(tone: .warning, title: QuestionsListModel.failed(m), actions: [retry])
                    }
                    if let document = service.document {
                        ForEach(QuestionsListModel.sections(document: document, kind: kind,
                                                            space: shownSpace(document))) { section in
                            sectionView(section, document: document)
                        }
                    }
                }
                .padding(.horizontal, 32)
                .padding(.top, 20)
                .padding(.bottom, 40)
                .frame(maxWidth: .infinity, alignment: .topLeading)
            }
        }
    }

    private var retry: ProblemAction {
        .retry { [service] in Task { await service.refresh() } }
    }

    private func message(icon: String, _ text: String) -> some View {
        VStack(spacing: 12) {
            Image(systemName: icon)
                .font(DS.symbol(22))
                .foregroundStyle(DS.Ink.p3)
                .accessibilityHidden(true)
            Text(text)
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p2)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .padding(.top, 40)
    }

    private func sectionView(_ section: QuestionsListModel.Section, document: QuestionsDocument) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            // The prototype's `h2.sh`: an uppercase label with its count.
            SectionHeading(title: section.title, count: "\(section.count)", isHeader: true)
                .padding(.bottom, 8)
            if let empty = section.emptyLine {
                Text(empty)
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 18)
                    .padding(.vertical, 14)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            VStack(alignment: .leading, spacing: 16) {
                ForEach(section.groups) { group in
                    VStack(alignment: .leading, spacing: 12) {
                        if let title = group.title {
                            Text(title)
                                .font(DS.font(.caption, weight: .semibold))
                                .foregroundStyle(DS.Ink.p3)
                                .accessibilityAddTraits(.isHeader)
                        }
                        ForEach(group.questions) { question in
                            card(question, in: section.kind, document: document)
                        }
                    }
                }
            }
        }
    }

    private func card(_ question: Question, in kind: QuestionsListModel.SectionKind,
                      document: QuestionsDocument) -> some View {
        let look: QuestionCard.Look = switch kind {
        case .open: .open
        case .snoozed: .snoozed
        case .waiting: .waiting
        }
        return QuestionCard(
            question: question, look: look, document: document,
            answering: answering == question.id, draft: $draft, busy: busy.contains(question.id),
            onOpen: onOpen,
            onWriteAnswer: {
                if answering != question.id { draft = "" }
                answering = question.id
            },
            onSend: { perform(.answer(id: question.id, text: $0)) },
            onCancel: { answering = nil },
            onReopen: { perform(.reopen(id: question.id)) },
            today: now())
    }

    // MARK: - Writes

    private func perform(_ op: QuestionOp) {
        guard !busy.contains(op.id) else { return }
        busy.insert(op.id)
        Task {
            let result = await write(op, undoManager)
            busy.remove(op.id)
            switch result {
            case .failure(let problem):
                // The draft stays, so the answer can be sent again.
                undo.problem = problem
            case .success(let done):
                if case .answer = op, answering == op.id {
                    answering = nil
                    draft = ""
                }
                if let failed = done.commitFailed { undo.problem = LabActions.commitProblem(failed) }
            }
        }
    }
}
