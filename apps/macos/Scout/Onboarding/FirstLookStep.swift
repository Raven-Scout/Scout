import Foundation
import SwiftUI

/// Setup's optional "A first look" step: what Scout can already find on this
/// Mac, ranked, before any tool is connected. Two separate yeses: a tick
/// before anything is read, and a button before anything goes to Claude.
/// Every decision lives in `OnboardingViewModel`.
struct FirstLookStep: View {
    @ObservedObject var model: OnboardingViewModel

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            help("This is optional. Choose Continue to skip it.")
            whatIsRead
            Toggle(isOn: Binding(get: { model.firstLookAllowed }, set: { model.allowFirstLook($0) })) {
                Text("Let Scout read these on this Mac").font(DS.font(.body, weight: .medium)).foregroundStyle(DS.Ink.p1)
            }
            .toggleStyle(.checkbox)
            help("Reading them sends nothing to Claude. macOS may ask whether Scout can open a folder.")
            HStack(spacing: 8) {
                Button(model.firstLook == nil ? "Show what Scout finds" : "Look again") { Task { await model.runFirstLook() } }
                    .buttonStyle(.dsSecondary)
                    .disabled(!model.canRunFirstLook)
                if model.firstLookActivity == .looking { working("Looking. This takes up to 15 seconds.") }
            }
            if let problem = model.firstLookProblem { warning(problem) }
            if let look = model.firstLook { found(look) }
        }
        .task { await model.pollSignIn() }
    }

    private var whatIsRead: some View {
        VStack(alignment: .leading, spacing: 6) {
            bullet("Your Claude Code sessions from the last 14 days, and Claude's own memory files.")
            bullet("Git projects with work in the last 30 days: branch names, commit subjects, to-do lines and files such as TODO.md.")
            bullet("Notes changed in the last 60 days in ~/notes, ~/Documents/Notes and your Obsidian vaults.")
            bullet("Not folders named Private, nor notes marked private. Sessions that ran in such a folder are still read.")
        }
    }

    // MARK: the list

    @ViewBuilder private func found(_ look: FirstLook) -> some View {
        if let line = look.foundLine { help("Found: \(line)") }
        ForEach(look.missedLines, id: \.self) { warning($0) }
        if look.top.isEmpty {
            Text("Nothing to show yet. That's fine: Scout learns more from the tools you connect next.")
                .font(DS.font(.body)).foregroundStyle(DS.Ink.p2).fixedSize(horizontal: false, vertical: true)
        } else if let briefing = look.briefing {
            heading("Your first briefing, written by Claude")
            section("Today's focus", briefing.focus)
            section("To do", briefing.todo)
            section("Watching", briefing.watching)
            DisclosureGroup("The list it was written from") { ranked(look).padding(.top, 6) }.font(DS.font(.label))
            keep
        } else {
            heading("Top of your list")
            ranked(look)
            askClaude(look)
            keep
        }
    }

    private func ranked(_ look: FirstLook) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(look.top, id: \.project) { project in
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: project.project).font(DS.font(.label, weight: .semibold)).foregroundStyle(DS.Ink.p2)
                    ForEach(project.items, id: \.id) { item in
                        line(item.text, detail: FirstLook.origin(of: item, now: Date()))
                    }
                }
            }
        }
    }

    @ViewBuilder private func section(_ title: String, _ entries: [FirstLook.Entry]) -> some View {
        if !entries.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(DS.font(.label, weight: .semibold)).foregroundStyle(DS.Ink.p2)
                ForEach(Array(entries.enumerated()), id: \.offset) { _, entry in
                    line(entry.title, detail: ([entry.body] + entry.refs).filter { !$0.isEmpty }.joined(separator: " · "))
                }
            }
        }
    }

    /// Text found on the Mac is shown as it is, never read as Markdown.
    private func line(_ text: String, detail: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(verbatim: text).font(DS.font(.body)).foregroundStyle(DS.Ink.p1).fixedSize(horizontal: false, vertical: true)
            Text(verbatim: detail).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3).fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
    }

    // MARK: Claude

    @ViewBuilder private func askClaude(_ look: FirstLook) -> some View {
        let n = look.snippets.count
        let snippets = n == 1 ? "1 short snippet" : "\(n) short snippets"
        VStack(alignment: .leading, spacing: 8) {
            help("Claude can turn this into a short briefing. Nothing has been sent yet. If you say yes, \(snippets) go to Claude through your own Claude account. Scout has taken out what it recognises as passwords, keys and email addresses, but it can miss some, and names stay in.")
            DisclosureGroup("See everything that would be sent") {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(look.snippets, id: \.id) { s in
                        Text(verbatim: "\(s.project) · \(s.kind.replacingOccurrences(of: "_", with: " ")) · \(s.age) · \(s.text)")
                            .font(DS.font(.caption)).foregroundStyle(DS.Ink.p2).fixedSize(horizontal: false, vertical: true)
                    }
                }
                .textSelection(.enabled)
                .padding(.top, 4)
            }
            .font(DS.font(.label))
            if model.isSignedOut {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    warning("Sign in to Claude first.")
                    Button("Sign in…") { model.signIn() }.buttonStyle(.ds(.secondary, size: .small))
                }
            }
            HStack(spacing: 8) {
                Button("Send these to Claude") { Task { await model.askClaudeForBriefing() } }
                    .buttonStyle(.dsSecondary)
                    .disabled(!model.canAskClaudeForBriefing)
                if model.firstLookActivity == .asking { working("Claude is writing. This can take two minutes.") }
            }
        }
        .padding(.top, 4)
    }

    private var keep: some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle(isOn: $model.keepsFirstLook) {
                Text("Start my Scout folder with this list").font(DS.font(.body)).foregroundStyle(DS.Ink.p1)
            }
            .toggleStyle(.checkbox)
            help("Setup then puts it in today's action items, with a page for each project. It stays on this Mac until a run reads it.")
        }
        .padding(.top, 4)
    }

    // MARK: atoms

    private func heading(_ text: String) -> some View {
        Text(text).font(DS.font(.headline, weight: .medium)).foregroundStyle(DS.Ink.p1).accessibilityAddTraits(.isHeader)
    }

    private func bullet(_ text: String) -> some View {
        Text("• " + text).font(DS.font(.body)).foregroundStyle(DS.Ink.p2).fixedSize(horizontal: false, vertical: true)
    }

    private func help(_ text: String) -> some View {
        Text(text).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3).fixedSize(horizontal: false, vertical: true)
    }

    private func warning(_ text: String) -> some View {
        Text(verbatim: text).font(DS.font(.caption)).foregroundStyle(DS.Status.warn).fixedSize(horizontal: false, vertical: true)
    }

    private func working(_ text: String) -> some View {
        HStack(spacing: 6) {
            ProgressView().controlSize(.small)
            Text(text).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
        }
    }
}
