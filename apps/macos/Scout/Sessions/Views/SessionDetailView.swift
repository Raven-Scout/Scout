import AppKit
import SwiftUI

/// The detail pane: one scrolling column. Title, project and one line of
/// state; why the session is on the page; the buttons; its pull requests in
/// words; the first prompt; the sessions it started or was started by. The
/// technical record (branch, model, counts, files, resuming in a terminal)
/// sits under "Details", closed until asked for.
struct SessionDetailView: View {
    let session: AgentSession
    let index: SessionIndex
    let now: Date
    let onSelect: (String) -> Void
    let onOpenInClaude: () -> Void

    /// "Details" stays as the reader left it while they move between sessions.
    @State private var showsDetails = false
    @State private var copiedSummary = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                header
                actions
                if !session.prs.isEmpty {
                    section(session.prs.count == 1 ? "Pull request" : "Pull requests") {
                        ForEach(session.prs, id: \.self) { prRow($0) }
                    }
                }
                if let prompt = session.transcript?.firstPrompt, !prompt.isEmpty {
                    section("First prompt") {
                        Text(prompt)
                            .font(DS.font(.label))
                            .foregroundStyle(DS.Ink.p2)
                            .lineLimit(14)
                            .textSelection(.enabled)
                    }
                }
                related
                details
            }
            .padding(20)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .id(session.id)
        // "Copied" belongs to the session it was about.
        .onChange(of: session.id) { copiedSummary = false }
    }

    // MARK: Header

    private var header: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(session.displayTitle)
                .dsFont(.title, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
                .textSelection(.enabled)
            // A project name is free text and a pill doesn't wrap: shortened
            // in the middle so it can't widen the header past the pane.
            let project = SessionsLayout.projectName(for: session.projectKey, in: index)
            DSPill(SessionsHeader.menuTitle(project, limit: 24))
                .help(project)
            Text(SessionsWording.stateLine(session, now: now))
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
            if let why = SessionsWording.why(session, now: now) {
                Text(why)
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
        }
    }

    // MARK: Buttons

    /// "Open in Claude" first. A session that only ever ran in a terminal
    /// isn't in Claude's app, so its first button resumes it there instead.
    private var actions: some View {
        // Wraps rather than widening the detail pane at the narrow window.
        FlowLayout(spacing: 8, lineSpacing: 6) {
            if session.isInClaudeApp {
                Button("Open in Claude", action: onOpenInClaude)
                    .buttonStyle(.ds(.primary, size: .small))
                    .help(SessionOpenInClaude.help)
            } else {
                SessionResumeButton(session: session, role: .primary)
            }

            if let url = session.pr?.webURL {
                Button {
                    NSWorkspace.shared.open(url)
                } label: {
                    Label("Open pull request", systemImage: "arrow.triangle.pull")
                }
                .buttonStyle(.ds(.secondary, size: .small))
            }

            Button {
                if let path = session.worktree?.path {
                    NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
                }
            } label: {
                Label("Reveal", systemImage: "folder")
            }
            .buttonStyle(.ds(.secondary, size: .small))
            .disabled(!folderExists)
            .help("Show the folder this session worked in, in Finder")

            Button {
                let text = SessionHandoff.markdown(
                    for: session, projectName: SessionsLayout.projectName(for: session.projectKey, in: index))
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(text, forType: .string)
                copiedSummary = true
                Task {
                    try? await Task.sleep(for: .seconds(2))
                    copiedSummary = false
                }
            } label: {
                Label(copiedSummary ? "Copied" : "Copy summary",
                      systemImage: copiedSummary ? "checkmark" : "doc.on.doc")
            }
            .buttonStyle(.ds(.secondary, size: .small))
            .help("Copy a summary of this session to paste into another one")
        }
    }

    private var folderExists: Bool {
        guard let path = session.worktree?.path else { return false }
        return FileManager.default.fileExists(atPath: path)
    }

    // MARK: Pull requests

    private func prRow(_ pr: SessionPR) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 6) {
                Text("\(pr.repo)#\(pr.number)").font(DS.font(.caption, .mono, weight: .medium)).foregroundStyle(DS.Ink.p1)
                Spacer(minLength: 0)
                if let url = pr.webURL {
                    Button("Open") { NSWorkspace.shared.open(url) }
                        .buttonStyle(.ds(.link, size: .small))
                        .accessibilityLabel("Open pull request \(pr.number)")
                }
            }
            Text(SessionsWording.status(of: pr)).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
            if pr.stale {
                Text(SessionsWording.outOfDate).font(DS.font(.caption)).foregroundStyle(DS.Status.warn)
            }
        }
    }

    // MARK: Related sessions

    @ViewBuilder
    private var related: some View {
        let parent = SessionsLayout.parent(of: session, in: index)
        let children = SessionsLayout.children(of: session, in: index)
        if parent != nil || !children.isEmpty {
            section("Related sessions") {
                if let parent { relatedRow(parent, prefix: "Started by") }
                ForEach(children) { relatedRow($0, prefix: "Started") }
            }
        }
    }

    private func relatedRow(_ other: AgentSession, prefix: String) -> some View {
        Button { onSelect(other.id) } label: {
            HStack(spacing: 6) {
                Text(prefix).font(DS.font(.caption)).foregroundStyle(DS.Ink.p4)
                SessionStateDot(state: other.state, isOpen: other.isOpen)
                Text(other.displayTitle).font(DS.font(.label)).foregroundStyle(DS.Ink.p1).lineLimit(1)
            }
        }
        .buttonStyle(.plainHit)
    }

    // MARK: Details

    private var details: some View {
        DisclosureGroup(isExpanded: $showsDetails) {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 4) {
                    if let branch = session.worktree?.branch { fact("Branch", branch, mono: true) }
                    if let name = session.worktree?.name {
                        fact("Worktree", name + (session.worktree?.dirty == true ? " (uncommitted changes)" : ""), mono: true)
                    }
                    if let model = session.model {
                        fact("Model", [SessionsFormat.shortModel(model), session.effort].compactMap { $0 }.joined(separator: " · "))
                    }
                    if let created = session.createdAt { fact("Created", created.formatted(date: .abbreviated, time: .shortened)) }
                    if let last = session.lastActivityAt { fact("Last active", last.formatted(date: .abbreviated, time: .shortened)) }
                    if let turns = session.turns { fact("Turns", "\(turns)") }
                    if let calls = session.transcript?.toolCalls { fact("Tool calls", "\(calls)") }
                }
                if let files = session.transcript?.filesTouched, !files.isEmpty {
                    section("Files touched") {
                        ForEach(files, id: \.self) { path in
                            Text(path).font(DS.font(.caption, .mono)).foregroundStyle(DS.Ink.p2).lineLimit(1).truncationMode(.middle)
                        }
                    }
                }
                if session.isInClaudeApp {
                    SessionResumeButton(session: session)
                }
            }
            .padding(.top, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
        } label: {
            Text("Details")
                .font(DS.font(.label, weight: .medium))
                .foregroundStyle(DS.Ink.p2)
        }
    }

    // MARK: Pieces

    private func section<Body: View>(_ title: String, @ViewBuilder body: () -> Body) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title.uppercased())
                .font(DS.font(.caption2, weight: .medium))
                .tracking(0.6)
                .foregroundStyle(DS.Ink.p4)
            body()
        }
    }

    private func fact(_ label: String, _ value: String, mono: Bool = false) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label).font(DS.font(.caption)).foregroundStyle(DS.Ink.p4).frame(width: 78, alignment: .leading)
            Text(value).font(mono ? DS.font(.caption, .mono) : DS.font(.caption)).foregroundStyle(DS.Ink.p2).lineLimit(1).truncationMode(.middle)
        }
    }
}
