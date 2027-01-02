import Foundation

/// What a Health card shows before anyone asks for more: what is wrong or waiting, in a sentence a
/// non-engineer reads, at most one line saying what to do (or that there is nothing to do), and the
/// one thing the app can do about it. The engine's own sentence, its fix, commands, paths and ids are
/// `HealthCardDetails`, behind "Technical details".
nonisolated struct HealthCardWords: Equatable, Sendable {
    var title: String
    var line: String? = nil
    var action: HealthCardAction = .none
}

/// The one button a card leads with.
nonisolated enum HealthCardAction: Equatable, Sendable {
    case none
    case signIn(ClaudeSignIn.Flow)
    /// "Use my Claude login instead": runs drop the fallback sign-in.
    case useClaudeLogin
    case openSettings
    /// Settings at one card: Run protection or Sign-in.
    case openSettingsCard(HealthSettingsCard)
    /// Read the run history and the engine's own check again.
    case checkAgain
    /// A Claude session that investigates this finding (the engine builds its prompt).
    case fixWithClaude(findingID: String)
    /// The review sheet for one agent's suggestions.
    case reviewInbox(key: String)
    /// The app updates the engine it manages.
    case updateScout
    /// A Claude session that runs `/scout-update`, for an engine the app doesn't manage.
    case updateWithClaude
    /// The schedule editor, open on one schedule.
    case editSchedule(slot: String)
    /// The app repairs the engine it manages.
    case repairEngine
    /// Settings ▸ Agent copies' "Sync now", for one agent.
    case syncDelegate(key: String)

    static let reviewInboxTitle = "Review suggestions"
    static let updateScoutTitle = "Update Scout"
    static let updateWithClaudeTitle = "Update with Claude"
    static let editScheduleTitle = "Edit schedule"
    static let repairTitle = "Repair…"
    static let syncTitle = "Sync now"
}

/// A Settings card a Health item opens at.
nonisolated enum HealthSettingsCard: String, Equatable, Sendable {
    case runProtection = "run_protection"
    case signIn = "sign_in"

    var buttonTitle: String {
        switch self {
        case .runProtection: "Open Run protection"
        case .signIn: "Open Sign-in"
        }
    }

    var anchor: String {
        switch self {
        case .runProtection: SettingsAnchor.runProtection
        case .signIn: SettingsAnchor.signIn
        }
    }
}

/// The plain words for every finding and engine warning the Health page can show, kept in tables
/// keyed by the engine's ids the way `HealthGroup` is. An id with no row reads as a generic plain
/// sentence for its group, never as the engine's own.
nonisolated enum HealthPlainWords {

    /// What a table row offers. `words(for:)` turns it into the card's button.
    nonisolated enum Offer: Equatable, Sendable { case nothing, openSettings, checkAgain, fixWithClaude }

    /// One row. A title that counts holds `{n}`; `one` is said when the count is 1 and `uncounted`
    /// when the engine gave none. `{name}` is the schedule's display name.
    nonisolated struct Form: Equatable, Sendable {
        let title: String
        var one: String? = nil
        var uncounted: String? = nil
        var line: String? = nil
        var offer: Offer = .nothing
    }

    /// What `words(for:)` needs besides the card.
    nonisolated struct Context: Sendable {
        var runs: [RunLedgerEntry] = []
        /// How scheduled runs sign in now, nil when unknown.
        var mode: ClaudeSignIn.Status.Mode? = nil
        var group: HealthGroup = .waiting
        var now: Date = Date()
        var calendar: Calendar = .current
        var locale: Locale = .current
        /// The app manages the engine, so it can update and repair it itself.
        var appManagedEngine: Bool = false
    }

    // MARK: Tables

    static let nothingToday = "Clean-up. It doesn't affect today's runs."
    /// A note from the engine that no table words yet.
    static let noteTitle = "A note from Scout's check"
    /// The engine's cause on `engine.push_refused` when its names or vault_content check refused the
    /// change: it held words from the notes.
    static let vaultWordsCause = "vault_words"

    /// Run-health findings, by the id before any ":".
    static let findings: [String: Form] = [
        // Signing in. The cards that can offer a sign-in get the app's own sign-in words first
        // (`signInWords`); these rows are what is said when no sign-in can be offered.
        "auth.expired": Form(title: ClaudeSignIn.cannotSignInTitle,
                             line: "Runs stop until you sign in to Claude again, in Settings.", offer: .openSettings),
        "auth.login_ending": Form(title: "Your Claude login for scheduled runs ends soon",
                                  line: "Sign in again in Settings before it ends, so runs keep going.", offer: .openSettings),
        "auth.token_unreadable": Form(title: "The last run couldn't read its saved Claude sign-in",
                                      line: "Keep this Mac unlocked while runs start. If it keeps happening, sign in again in Settings.",
                                      offer: .openSettings),
        "auth.token_expiring": Form(title: "Scheduled runs' Claude sign-in expires soon",
                                    line: "Renew it in Settings so runs keep going.", offer: .openSettings),
        "connectors.unavailable": Form(title: "Scheduled runs can't load your claude.ai connectors",
                                       line: "Runs that need a connector go without it until you sign in to Claude again.",
                                       offer: .openSettings),
        "agent_runtime.signed_out": Form(title: "An AI tool set for some scheduled runs isn't signed in, so those runs are skipped",
                                         line: "Scout can't sign it in yet. Claude can switch those runs back to Claude Code.",
                                         offer: .fixWithClaude),

        // Runs failing or stuck.
        "runs.failing": Form(title: "Scheduled runs keep failing", line: "Claude can find out why.", offer: .fixWithClaude),
        "runs.failed_today": Form(title: "A scheduled run failed today and hasn't finished since",
                                  line: "It clears when that schedule next finishes a run. Claude can find out why it failed.",
                                  offer: .fixWithClaude),
        "runs.hollow_ok": Form(title: "The last run ended almost at once, without doing its work",
                               line: "It clears when the next run does its work. Claude can find out why it stopped early.",
                               offer: .fixWithClaude),
        "session.no_progress": Form(title: "A run has been stuck for a while without doing anything",
                                    line: "The next scheduled run clears it by itself. If runs keep getting stuck, Claude can find out why.",
                                    offer: .fixWithClaude),
        "lock.skips": Form(title: "{n} runs were skipped in the last day because another Scout session was still going",
                           one: "1 run was skipped in the last day because another Scout session was still going",
                           uncounted: "Runs were skipped in the last day because another Scout session was still going",
                           line: "A session may be stuck. Claude can find it.", offer: .fixWithClaude),
        "lease.unavailable": Form(title: "Runs are being skipped because Scout couldn't get its turn to write your shared notes",
                                  line: "Runs start again by themselves once the connection is back. Check this Mac's network.",
                                  offer: .checkAgain),
        "runs.budget_check_failed": Form(title: "Runs are being skipped because Scout can't check your budget",
                                         line: "Claude can find out why.", offer: .fixWithClaude),
        "vault.merge_unfinished": Form(title: "A merge in your notes was never finished, so runs can't save their work",
                                       line: "Claude can help you finish it.", offer: .fixWithClaude),
        "triggers.failing": Form(title: "Scout isn't reacting to new messages",
                                 line: "One of the places it watches can't be checked. Claude can find out why.",
                                 offer: .fixWithClaude),
        "vault.git_damaged": Form(title: "The history of your notes is damaged, so runs can't save their work",
                                  line: "Your notes are still there. Claude can help you repair it.",
                                  offer: .fixWithClaude),
        "schedule.unreadable": Form(title: "Your schedules have a mistake, so no scheduled run starts",
                                    line: "Claude can find it and fix it.", offer: .fixWithClaude),
        "lane.silent": Form(title: "One kind of scheduled run hasn't saved any work for days",
                            line: "Claude can find out why.", offer: .fixWithClaude),
        "lane.dark": Form(title: "One kind of scheduled run hasn't saved any work for days",
                          line: "Claude can find out why.", offer: .fixWithClaude),
        "slot.start_failed": Form(title: "A scheduled run can't start",
                                  line: "Scout keeps trying for a while each time it is due. Claude can find out what is in its way.",
                                  offer: .fixWithClaude),
        "config.unreadable": Form(title: "Scout's settings file has a mistake, so runs use the default settings",
                                  line: "Claude can find the line and fix it.", offer: .fixWithClaude),

        // Privacy checks and write protection.
        "gates.probe_unsafe": Form(title: "Runs are being skipped because Scout couldn't check its privacy protection",
                                   line: "Runs start again by themselves once the check passes. Claude can find what is in its way.",
                                   offer: .fixWithClaude),
        "gates.not_loaded": Form(title: "Runs are being skipped because Scout's privacy protection didn't load",
                                 line: "Runs start again by themselves once it loads. Claude can find out why it didn't.",
                                 offer: .fixWithClaude),
        "sandbox.failed": Form(title: "Runs are being skipped because write protection couldn't start on this Mac",
                               line: "Runs start again by themselves once it works. Write protection is set in Settings.",
                               offer: .openSettings),
        "runs.unsandboxed": Form(title: "The last run ran without write protection",
                                 line: "Write protection is set in Settings.", offer: .openSettings),
        "runs.broker_unavailable": Form(title: "The last run ran with part of its write protection missing",
                                        line: "The next run tries again by itself. If this stays, Claude can find out why.",
                                        offer: .fixWithClaude),
        "run.integrity_restored": Form(title: "{n} runs changed one of Scout's protected files, and Scout put it back",
                                       one: "1 run changed one of Scout's protected files, and Scout put it back",
                                       uncounted: "A run changed one of Scout's protected files, and Scout put it back",
                                       line: "Claude can find out what made the run change it.", offer: .fixWithClaude),
        "run.integrity_unchecked": Form(title: "Scout couldn't check its protected files after the last run",
                                        line: "Claude can find out why.", offer: .fixWithClaude),
        "agent_runtime.denied_calls": Form(title: "A run was refused some of the things it tried to do",
                                           line: "It carried on without them, so it may have missed something. Claude can check what was refused.",
                                           offer: .fixWithClaude),
        "agent_runtime.fallback": Form(title: "A run used Claude Code because Scout couldn't read which AI tool was set for it",
                                       line: "The run still happened. Claude can find the setting that is wrong.",
                                       offer: .fixWithClaude),
        "agent_runtime.refused": Form(title: "Runs are being skipped because Scout won't use the AI tool set for them",
                                      line: "Claude can find out why.", offer: .fixWithClaude),

        // Scout's instructions, against the version Scout tests (#929).
        "brain.drift": Form(title: "Much of what your runs follow was changed in place, so Scout's tests don't cover it",
                            line: "Runs still work and keep those changes. Claude can sort them into rules to keep and ones to drop.",
                            offer: .fixWithClaude),

        // Scout's record of its own changes.
        "changes.shallow_vault": Form(title: "Scout can't read the full history of your notes folder, so it can't list or undo its own changes",
                                      line: "Claude can fetch the missing history.", offer: .fixWithClaude),
        "changes.unbrokered_attribution": Form(title: "{n} runs couldn't label every change they saved",
                                               one: "1 run couldn't label every change it saved",
                                               uncounted: "Some runs couldn't label every change they saved",
                                               line: "One of Scout's helper scripts is out of date. \(nothingToday)"),
        "broker.queue_unsafe": Form(title: "Something unexpected is in the folder where runs queue their saves, so queued saves and messages aren't going through",
                                    line: "Scout didn't put it there. Claude can find out what it is.", offer: .fixWithClaude),
        "broker.queue_failed": Form(title: "{n} saves or messages a run queued couldn't be applied",
                                    one: "1 save or message a run queued couldn't be applied",
                                    uncounted: "Some saves or messages a run queued couldn't be applied",
                                    line: "Claude can show you what they were, so you can keep or drop them.", offer: .fixWithClaude),

        // Scout's own code.
        "engine.review_pending": Form(title: "Scout wants to change its own code: {n} changes are waiting for your review",
                                      one: "Scout wants to change its own code: 1 change is waiting for your review",
                                      uncounted: "Scout wants to change its own code, and the change is waiting for your review",
                                      line: "Nothing changes until you say yes. Claude can walk you through it.",
                                      offer: .fixWithClaude),
        "engine.push_refused": Form(title: "Scout stopped {n} changes to its own code from leaving your Mac",
                                    one: "Scout stopped 1 change to its own code from leaving your Mac",
                                    uncounted: "Scout stopped a change to its own code from leaving your Mac",
                                    line: "Nothing was sent. Nothing to do."),
        "engine.push_credential": Form(title: "A run put a credential into a change to Scout's own code",
                                       line: "Scout stopped it, but look at which run had it.", offer: .fixWithClaude),
        "engine.push_failed": Form(title: "Scout couldn't send {n} changes to its own code",
                                   one: "Scout couldn't send 1 change to its own code",
                                   uncounted: "Scout couldn't send a change to its own code",
                                   line: "Something went wrong on the way, not a safety check. Check again once this Mac is online.",
                                   offer: .checkAgain),
        "engine.dirty": Form(title: "Scout's own code on this Mac has unsaved edits, and every run is using them",
                             line: "They also hold back updates. Claude can save them somewhere safe and put the code back.",
                             offer: .fixWithClaude),
        "engine.off_release": Form(title: "Scout's own code on this Mac isn't on a released version, so updates can't apply",
                                   line: "Claude can put it back on the released version.", offer: .fixWithClaude),

        // Updates.
        "update.failed": Form(title: "Scout's last update didn't finish",
                              line: "Scout keeps running on the version it had. Claude can find out what stopped the update.",
                              offer: .fixWithClaude),
        "update.held": Form(title: "Scout's update is waiting",
                            line: "Scout keeps running on the version it has. Claude can find out what is holding the update.",
                            offer: .fixWithClaude),
        "update.sidecars": Form(title: "The last update left some of your customized files for you to merge",
                                line: "Scout keeps running on your versions. Claude can merge them with you.",
                                offer: .fixWithClaude),

        // Notes shared with other AI agents.
        "delegate.inbox_state": Form(title: "Scout can't trust its record of suggestions from your other AI agents, so none are being taken",
                                     line: "Claude can find out what happened to it.", offer: .fixWithClaude),
        "delegate.inbox_failed": Form(title: "Scout couldn't collect suggestions from one of your other AI agents",
                                      line: "They wait until the next try. Claude can find out why it failed.", offer: .fixWithClaude),
        "delegate.inbox_stalled": Form(title: "Scout hasn't collected suggestions from one of your other AI agents for over a day",
                                       line: "Claude can find out why.", offer: .fixWithClaude),
        "delegate.inbox_waiting": Form(title: "Suggestions from one of your other AI agents have waited over a week for your review",
                                       line: "Notes and comments another AI agent proposed for your knowledge base. Nothing changes until you accept them.",
                                       offer: .fixWithClaude),
        "delegate.inbox_untaken": Form(title: "Files Scout didn't put there are sitting in the folder for another agent's suggestions",
                                       line: "Scout ignores them. Claude can show you what they are.", offer: .fixWithClaude),
        "delegate.inbox_batches": Form(title: "Scout can't trust its record of the suggestions you reviewed together, so none can be accepted",
                                       line: "What each review did is recorded elsewhere too. Claude can check it and set it right.",
                                       offer: .fixWithClaude),
        "delegate.inbox_stray": Form(title: "A change to your notes says you accepted another agent's suggestion, but Scout has no record of that",
                                     line: "Scout didn't count it as accepted. Claude can show you what it changed.",
                                     offer: .fixWithClaude),
        "delegate.state_unverified": Form(title: "Scout can't confirm its record of the notes it shares with your other AI agents, so their copies aren't updating",
                                          line: "Claude can check it and set it right.", offer: .fixWithClaude),
        "delegate.state_unreadable": Form(title: "Scout can't read its record of the notes it shares with your other AI agents, so their copies aren't updating",
                                          line: "Claude can check it and set it right.", offer: .fixWithClaude),
        "delegate.sync_failed": Form(title: "Scout couldn't update the copy of your notes that one of your other AI agents reads",
                                     line: "The agent keeps reading the older copy, and Scout tries again by itself. Claude can find out why it failed.",
                                     offer: .fixWithClaude),
        "delegate.sync_stalled": Form(title: "The copy of your notes that one of your other AI agents reads is out of date",
                                      line: "Claude can find out why it isn't updating.", offer: .fixWithClaude),
    ]

    /// What `agent_runtime.refused` says for each reason the engine gives (`cause`: its refusal codes).
    /// A reason not listed, or none (an older engine or run script), gets the finding's own row, which
    /// doesn't guess at one.
    static let refusals: [String: Form] = {
        let unproven = Form(title: "Runs are being skipped because Scout won't use the AI tool set for them",
                            line: "Scout couldn't confirm that tool keeps your notes private. Claude can find out why.",
                            offer: .fixWithClaude)
        return [
            "tier_too_low": unproven,
            "vault_agent_config": unproven,
            "restrict_tools_unenforceable": unproven,
            "local_only_unenforced": unproven,
            // The engine has one code for a server that didn't answer and for wrong settings.
            "endpoint_unavailable": Form(title: "Runs are being skipped because Scout couldn't reach the model on this Mac",
                                         line: "Its server didn't answer, or its settings are wrong. Nothing was sent to another model. Start the server, or Claude can check the settings.",
                                         offer: .fixWithClaude),
            "model_not_local": Form(title: "Runs are being skipped because the model set for them may not run on this Mac",
                                    line: "Its server didn't confirm that it runs the model itself, so Scout didn't send it your notes. Claude can help you pick one that runs here.",
                                    offer: .fixWithClaude),
            "local_target_changed": Form(title: "Runs are being skipped because a setting names another local model or server than the one you agreed to",
                                         line: "Your notes weren't sent to it. Claude can find the setting.",
                                         offer: .fixWithClaude),
            "local_settings_conflict": Form(title: "Runs are being skipped because Claude Code's own settings name another model or server",
                                            line: "They could send your notes there, so Scout didn't start. If Scout couldn't read the settings, it stops too. Claude can find the setting.",
                                            offer: .fixWithClaude),
            "provider_not_consented": Form(title: "Runs are being skipped because you haven't agreed to let the AI tool set for them read your notes",
                                           line: "Your notes weren't sent to it. Claude can show you how to agree, or switch those runs back to Claude Code.",
                                           offer: .fixWithClaude),
            "local_unresolved": Form(title: "Runs are being skipped because Scout couldn't tell which AI model is set for them",
                                     line: "It may be the one on this Mac, so Scout didn't use Claude Code instead. Claude can check the setting, and whether Scout needs an update.",
                                     offer: .fixWithClaude),
            "sandbox_not_enforced": Form(title: "Runs are being skipped because write protection wasn't on",
                                         line: "The AI tool set for them only runs with it. Write protection is set in Settings.",
                                         offer: .openSettings),
            "mode_needs_connectors": Form(title: "Runs are being skipped because they may need your claude.ai connectors, which only Claude Code can read",
                                          line: "Claude can switch those runs back to Claude Code.", offer: .fixWithClaude),
        ]
    }()

    /// The engine's own warnings (its install check), by the kind `issueKind` gives them.
    static let issues: [String: Form] = [
        "privacy.script-raw-kb-read": Form(title: "{n} helper scripts read your notes without Scout's privacy labels",
                                           one: "1 helper script reads your notes without Scout's privacy labels",
                                           uncounted: "Some helper scripts read your notes without Scout's privacy labels",
                                           line: nothingToday),
        "privacy.script-raw-kb-read.internal": Form(title: "{n} helper scripts read your notes directly, but have no way to send what they read",
                                                    one: "1 helper script reads your notes directly, but has no way to send what it reads",
                                                    uncounted: "Some helper scripts read your notes directly, but have no way to send what they read",
                                                    line: nothingToday),
        "privacy.runner-no-reader": Form(title: "{n} of your own run scripts don't tell Scout that they run unattended",
                                         one: "1 of your own run scripts doesn't tell Scout that it runs unattended",
                                         uncounted: "Some of your own run scripts don't tell Scout that they run unattended",
                                         line: "What to add to each is under Technical details."),
        "doctor.action-items-size": Form(title: "Today's action list is bigger than Scout is built for",
                                         line: "Scout can move the overflow to the backlog. How is under Technical details."),
        "doctor.action-items-duplicates": Form(title: "Some action items are open twice with different wording",
                                               line: "Each pair needs merging into one by hand. Which ones is under Technical details."),
        "doctor.kb-lint": Form(title: "A size setting for one of Scout's files needs adjusting", line: nothingToday),
        "doctor.privacy-blocked": Form(title: "Scout's privacy check stopped {n} attempts to share private notes in the last week",
                                       one: "Scout's privacy check stopped 1 attempt to share private notes in the last week",
                                       uncounted: "Scout's privacy check stopped attempts to share private notes in the last week",
                                       line: "Nothing was sent. Nothing to do."),
        "doctor.privacy-unchecked": Form(title: "{n} saves in the last week were made while the privacy check couldn't run",
                                         one: "1 save in the last week was made while the privacy check couldn't run",
                                         uncounted: "Some saves in the last week were made while the privacy check couldn't run",
                                         line: "They weren't checked for private notes in shared files, so those files are worth a look."),
        "doctor.protection-off": Form(title: "Scout's protection for scheduled runs isn't working, so scheduled runs are skipped",
                                      line: "Write protection and privacy checks are set in Settings.", offer: .openSettings),
        "doctor.protection": Form(title: "Scout's protection for scheduled runs needs a look",
                                  line: "Write protection and privacy checks are set in Settings.", offer: .openSettings),
        "doctor.no-history": Form(title: "Your Scout folder keeps no history of changes",
                                  line: "Apple's free developer tools were probably missing when Scout set the folder up. Once they're installed, Scout can start the history. How is under Technical details."),
        "doctor.leftover-backup": Form(title: "An update left a backup copy of one of your run scripts behind",
                                       line: "Nothing is broken. It can go once you've checked you don't need it."),
        // The engine's run-health check itself failed: what failed is under Technical details.
        "health.unavailable": Form(title: "Scout couldn't check its health",
                                   line: "Scout's check of its scheduled runs stopped with an error. What it said is under Technical details."),
    ]

    /// The engine's install warnings that carry no kind of their own (it ranks them all as
    /// "install" or "protection"), recognized by how the engine's check opens the line. The first
    /// row whose `opens` starts the line and whose `holds` are all in it names the kind.
    static let doctorLines: [(opens: String, holds: [String], kind: String)] = [
        ("action items:", ["past its hard limit"], "doctor.action-items-size"),
        ("action items:", ["open twice"], "doctor.action-items-duplicates"),
        ("kb-lint:", ["size budget"], "doctor.kb-lint"),
        ("kb-lint:", ["report_exclude_globs"], "doctor.kb-lint"),
        ("privacy:", ["blocked outbound"], "doctor.privacy-blocked"),
        ("privacy:", ["privacy check could not run"], "doctor.privacy-unchecked"),
        // Protection that isn't working, so scheduled runs are skipped: broken, before the rows below.
        ("gate probe failed", [], "doctor.protection-off"),
        ("", ["scheduled runs are skipped until"], "doctor.protection-off"),
        ("run sandbox", [], "doctor.protection"),
        ("the last scheduled run ran without the write sandbox", [], "doctor.protection"),
        ("the scout folder keeps no history", [], "doctor.no-history"),
        ("runner backup present:", [], "doctor.leftover-backup"),
        ("run health could not be evaluated", [], "health.unavailable"),
    ]

    // MARK: Kinds

    /// `slot.stale:morning-briefing` → `slot.stale`.
    static func kind(_ id: String) -> String {
        id.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? id
    }

    /// The engine's doctor checks (`items[].check`) the `issues` table words under its own kind.
    static let checkKinds: [String: String] = [
        "action_items.size": "doctor.action-items-size",
        "action_items.duplicates": "doctor.action-items-duplicates",
        "kb_lint.budget": "doctor.kb-lint",
        "kb_lint.exclude": "doctor.kb-lint",
        "kb_lint.config": "doctor.kb-lint",
        "privacy.blocked": "doctor.privacy-blocked",
        "privacy.unchecked": "doctor.privacy-unchecked",
        "privacy.runner_no_reader": "privacy.runner-no-reader",
        "gates.probe": "doctor.protection-off",
        "sandbox.status": "doctor.protection",
        "install.vault_history": "doctor.no-history",
        "install.runner_backup": "doctor.leftover-backup",
    ]

    /// The kind an engine line is worded by: the engine's check when a table knows it (`checkKinds`),
    /// else its own id (`engineID`, the id it ranks a warning under) when a table knows that, else the
    /// kind its opening words name (for an engine that sends no check), else the engine's id as it is
    /// (which no table knows).
    static func issueKind(engineID: String?, check: String? = nil, text: String) -> String? {
        if let check {
            if let named = checkKinds[check] { return named }
            if issues[check] != nil { return check }
        }
        let own = engineID.map(kind)
        if let own, issues[own] != nil { return own }
        let lower = text.lowercased()
        let named = doctorLines.first { row in lower.hasPrefix(row.opens) && row.holds.allSatisfy(lower.contains) }
        return named?.kind ?? own
    }

    // MARK: Words

    /// A card's words. Never the engine's sentence, except a status note no table words.
    static func words(for card: HealthPanelModel.Card, context: Context = Context()) -> HealthCardWords {
        switch card {
        case .finding(let finding):
            var words = words(for: finding, context: context)
            words.action = action(for: finding.action, otherwise: words.action, context: context)
            return words
        case .issue(let issue, let kind):
            var words = words(for: issue, kind: kind, context: context)
            words.action = action(for: issue.action, otherwise: words.action, context: context)
            return words
        case .merged(let merge, let parts):
            return words(for: merge, parts: parts, context: context)
        }
    }

    /// The button for the engine's action (`HealthAction`), on the app's own screens. A kind the app
    /// has no screen for yet (`investigate`, `review_engine_branch`, `review_drift`,
    /// `merge_with_claude`, `run_maintenance`), one it doesn't know, or one missing what it acts on,
    /// keeps the card's button (`otherwise`). A sign-in keeps the card's own sign-in, which already
    /// knows which one fixes it.
    static func action(for engine: HealthAction?, otherwise: HealthCardAction, context: Context) -> HealthCardAction {
        guard let engine else { return otherwise }
        let target = engine.target.flatMap { $0.isEmpty ? nil : $0 }
        switch engine.kind {
        case "review_inbox":
            return target.map { .reviewInbox(key: $0) } ?? otherwise
        case "update_scout":
            return context.appManagedEngine ? .updateScout : .updateWithClaude
        case "edit_schedule":
            return target.map { .editSchedule(slot: $0) } ?? otherwise
        case "repair_engine":
            return context.appManagedEngine ? .repairEngine : otherwise
        case "open_settings":
            if let card = target.flatMap(HealthSettingsCard.init(rawValue:)) { return .openSettingsCard(card) }
            return .openSettings
        case "check_again":
            return .checkAgain
        case "sync_delegate":
            return target.map { .syncDelegate(key: $0) } ?? otherwise
        default:
            return otherwise
        }
    }

    static func words(for finding: RunHealth.Finding, context: Context = Context()) -> HealthCardWords {
        if let own = signInWords(finding, context: context) { return own }
        let base = Self.kind(finding.id)
        switch base {
        case HealthVerdict.pausedFindingID:
            return pausedWords(finding, earlier: nil, context: context)
        case "runs.recurring":
            return recurringWords(finding, context: context)
        case "engine.push_refused":
            // Only the engine says the change held words from the notes (its names or vault_content
            // check refused it): never inferred from the finding's id.
            let vaultWords = finding.cause == vaultWordsCause
            if finding.group == "waiting" {
                // The same kind of run keeps trying (the engine's repeat rule, spec §7 Q1).
                let title = vaultWords ? "A run keeps trying to send Scout's code with words from your notes"
                                       : "A run keeps trying to send changes to Scout's code that Scout's safety checks stop"
                return HealthCardWords(title: title,
                                       line: "Scout stopped it several times this week. Nothing was sent, but look at what the run is trying to do.",
                                       action: .fixWithClaude(findingID: finding.id))
            }
            if let form = findings[base] {
                var words = fill(form, count: leadingCount(finding.summary), findingID: finding.id)
                if vaultWords, let line = words.line { words.line = "They contained words from your notes. \(line)" }
                return words
            }
        case "agent_runtime.refused":
            if let form = finding.cause.flatMap({ refusals[$0] }) {
                return fill(form, count: leadingCount(finding.summary), findingID: finding.id)
            }
        case "scheduler.stalled":
            let title = RunLedgerTime.parse(finding.since).map {
                "Scout's scheduler hasn't run for \(RunOutcomeDisplay.age(context.now.timeIntervalSince($0)))"
            } ?? "Scout's scheduler has never run"
            return HealthCardWords(title: title,
                                   line: "No runs start until it does. Make sure this Mac is awake; if it is, Claude can get the scheduler going again.",
                                   action: .fixWithClaude(findingID: finding.id))
        default:
            break
        }
        if let slot = RunOutcomeDisplay.slotFinding(finding.id), let words = slotWords(finding, slot: slot, context: context) {
            return words
        }
        if let form = findings[base] {
            return fill(form, count: leadingCount(finding.summary), findingID: finding.id)
        }
        // A Skip schedule the Mac slept through is a status line the app words itself.
        if finding.severity == "note", RunOutcomeDisplay.slotFinding(finding.id)?.kind == RunOutcomeDisplay.asleepSkipKind {
            return HealthCardWords(title: RunOutcomeDisplay.noteLine(finding))
        }
        // The engine's own sentence is never a title (spec §4.2): it is under Technical details.
        return fallback(group: context.group, broken: finding.severity == "red", findingID: finding.id,
                        note: finding.severity == "note")
    }

    static func words(for issue: HealthSummary.Issue, kind: String?, context: Context = Context()) -> HealthCardWords {
        guard let kind, let form = issues[kind] else {
            // A line no table words yet: the engine's own sentence is never a title (spec §4.2), it
            // is under Technical details.
            return fallback(group: context.group, broken: issue.severity == .problem, findingID: nil,
                            note: issue.severity == .note)
        }
        // A grouped warning counts its files; any other, the number its sentence opens with.
        let count = issue.items.isEmpty ? leadingCount(issue.title) : issue.items.count
        return fill(form, count: count, findingID: nil)
    }

    /// Several cards about one event, said once.
    static func words(for merge: HealthPanelModel.Merge, parts: [HealthPanelModel.Card],
                      context: Context = Context()) -> HealthCardWords {
        let found = parts.compactMap { part -> RunHealth.Finding? in
            if case .finding(let finding) = part { return finding }
            return nil
        }
        switch merge {
        case .pause:
            guard let paused = found.first(where: { $0.id == HealthVerdict.pausedFindingID }) else { break }
            return pausedWords(paused, earlier: recurringFailures(context.runs, now: context.now).count, context: context)
        case .ownCode:
            guard let waiting = found.first(where: { $0.id == "engine.review_pending" }),
                  let form = findings["engine.review_pending"] else { break }
            var words = fill(form, count: leadingCount(waiting.summary), findingID: waiting.id)
            let stopped = found.first { $0.id == "engine.push_refused" }.flatMap { leadingCount($0.summary) }
            let also: String
            switch stopped {
            case 1?: also = "1 other attempt was stopped before anything was sent."
            case let n?: also = "\(readable(n)) other attempts were stopped before anything was sent."
            case nil: also = "Other attempts were stopped before anything was sent."
            }
            words.line = "Nothing changes until you say yes. \(also)"
            return words
        case .unrecorded:
            let names = found.compactMap { RunOutcomeDisplay.slotFinding($0.id).map { DisplayName.slotKey($0.key) } }
            let title = names.count == 2
                ? "\(names[0]) and \(names[1]) ran, but didn't record how they finished"
                : "\(readable(found.count)) scheduled runs ran, but didn't record how they finished"
            return HealthCardWords(title: title, line: unrecordedLine)
        case .scripts:
            let files = parts.reduce(0) { total, part in
                if case .issue(let issue, _) = part { return total + issue.items.count }
                return total
            }
            guard let form = issues["privacy.script-raw-kb-read"] else { break }
            return fill(form, count: files > 0 ? files : nil, findingID: nil)
        }
        return fallback(group: context.group, broken: false, findingID: found.first?.id)
    }

    // MARK: Pieces

    static let unrecordedLine = "Nothing to do unless it keeps happening."

    /// The app's own words for a finding a sign-in fixes, the connector findings and the sign-in
    /// race (`RunOutcomeDisplay`); nil for any other finding.
    static func signInWords(_ finding: RunHealth.Finding, context: Context) -> HealthCardWords? {
        if finding.id == "connectors.off_by_token" {
            let title = "Scheduled runs don't get your claude.ai connectors"
            return context.mode == .token
                ? HealthCardWords(title: title,
                                  line: "They use the fallback sign-in, which has no connectors. Switch them to your Claude login to get the connectors back.",
                                  action: .useClaudeLogin)
                : HealthCardWords(title: title,
                                  line: "They use a fallback sign-in that was set outside Scout. Claude can find that setting and remove it.",
                                  action: .fixWithClaude(findingID: finding.id))
        }
        if let flow = ClaudeSignIn.signInFlow(for: finding, runs: context.runs, mode: context.mode) {
            if finding.id == "connectors.unavailable" {
                return HealthCardWords(title: "Scheduled runs can't load your claude.ai connectors",
                                       line: "Runs that need a connector go without it until you sign in to Claude again.",
                                       action: .signIn(flow))
            }
            let problem = RunOutcomeDisplay.signInProblem(finding, flow: flow, mode: context.mode)
            // `signInProblem` hands back the engine's words for an id it doesn't word: not those.
            guard problem.title != finding.summary else { return nil }
            return HealthCardWords(title: problem.title, line: problem.impact ?? problem.fix, action: .signIn(flow))
        }
        if let race = RunOutcomeDisplay.raceProblem(finding, runs: context.runs) {
            return HealthCardWords(title: race.title, line: race.fix ?? race.impact)
        }
        return nil
    }

    /// Runs held by a Claude usage limit: until when, in the Mac's own time. `earlier` is how many
    /// runs the same limit stopped before the pause (a merged card), nil when that isn't said here.
    static func pausedWords(_ finding: RunHealth.Finding, earlier: Int?, context: Context) -> HealthCardWords {
        let lifts = RunLedgerTime.parse(finding.until)
        let also: String?
        switch earlier {
        case nil, 0?: also = nil
        case 1?: also = "The same limit stopped 1 earlier run."
        case let n?: also = "The same limit stopped \(readable(n)) earlier runs."
        }
        let title: String, line: String
        if let lifts, lifts <= context.now {
            title = "A Claude usage limit paused the runs, and it has now reset"
            line = "Nothing to do. The next scheduled run picks up."
        } else if let lifts {
            let when = HealthVerdict.when(lifts, now: context.now, calendar: context.calendar, locale: context.locale)
            title = "Runs are paused until \(when) by a Claude usage limit"
            line = "Nothing to do. They start again by themselves."
        } else {
            title = "Runs are paused by a Claude usage limit"
            line = "Nothing to do. They start again by themselves when the limit resets."
        }
        return HealthCardWords(title: title, line: [line, also].compactMap { $0 }.joined(separator: " "))
    }

    /// Runs that failed in the last two days with finished runs in between. The run history says
    /// whether a usage limit stopped them all, which clears by itself; anything else wants a look.
    static func recurringWords(_ finding: RunHealth.Finding, context: Context) -> HealthCardWords {
        let failed = recurringFailures(context.runs, now: context.now)
        if recurringIsUsageLimit(context.runs, now: context.now) {
            let title = failed.count == 1 ? "A Claude usage limit stopped 1 run in the last two days"
                : "A Claude usage limit stopped \(readable(failed.count)) runs in the last two days"
            return HealthCardWords(title: title, line: "Nothing to do. Runs carry on by themselves once the limit resets.")
        }
        let title: String
        switch failed.count {
        case 0: title = "Some runs failed in the last two days, with finished runs in between"
        case 1: title = "1 run failed in the last two days, with finished runs in between"
        default: title = "\(readable(failed.count)) runs failed in the last two days, with finished runs in between"
        }
        return HealthCardWords(title: title, line: "Claude can find out what they have in common.",
                               action: .fixWithClaude(findingID: finding.id))
    }

    /// A finding about one schedule, under the schedule's own name. nil for a kind this build
    /// doesn't know, which reads as the group's generic sentence.
    static func slotWords(_ finding: RunHealth.Finding, slot: (kind: String, key: String),
                          context: Context) -> HealthCardWords? {
        let name = DisplayName.slotKey(slot.key)
        let since = RunLedgerTime.parse(finding.since)
        let awake = "Make sure this Mac is awake at its scheduled time, then check again."
        switch slot.kind {
        case "stale":
            let title = since.map { "\(name) hasn't run for \(RunOutcomeDisplay.age(context.now.timeIntervalSince($0)))" }
                ?? "\(name) hasn't run lately"
            let line = RunOutcomeDisplay.becauseAsleep(finding) ? RunOutcomeDisplay.skipAsleepFix : awake
            return HealthCardWords(title: title, line: line, action: .checkAgain)
        case "never_fired":
            return HealthCardWords(title: "\(name) hasn't run yet", line: awake, action: .checkAgain)
        case "fired_silent":
            let title = since.map {
                "\(name) ran \(HealthVerdict.when($0, now: context.now, calendar: context.calendar, locale: context.locale)), but didn't record how it finished"
            } ?? "\(name) ran, but didn't record how it finished"
            return HealthCardWords(title: title, line: unrecordedLine)
        default:
            return nil
        }
    }

    /// The failed runs the engine's "failures keep coming back" finding counts, worked out from the
    /// run history the same way: runs in the last 48 hours, skips aside, up to the last one that
    /// finished. Empty when none finished in that time.
    static func recurringFailures(_ runs: [RunLedgerEntry], now: Date) -> [RunLedgerEntry] {
        let cutoff = now.addingTimeInterval(-48 * 3600)
        let recent = runs.filter { !$0.isSkip && $0.finishedAt >= cutoff }
        guard let lastFinished = recent.filter({ $0.outcome == "ok" }).map(\.finishedAt).max() else { return [] }
        return recent.filter { $0.outcome == "failed" && $0.finishedAt <= lastFinished }
    }

    /// Whether every one of those failures was a Claude usage limit. False when the run history
    /// shows none of them: what can't be told isn't called harmless.
    static func recurringIsUsageLimit(_ runs: [RunLedgerEntry], now: Date) -> Bool {
        let failed = recurringFailures(runs, now: now)
        return !failed.isEmpty && failed.allSatisfy { DisplayName.normalized($0.failureClass ?? "") == "ratelimited" }
    }

    /// The generic sentence for a card no table knows, by its group.
    /// The words for a card no table words yet, by its group. The engine's own sentence stays under
    /// Technical details; a note says it is one.
    static func fallback(group: HealthGroup, broken: Bool, findingID: String?, note: Bool = false) -> HealthCardWords {
        switch group {
        case .broken, .waiting:
            let title = broken || group == .broken ? "Something in Scout's setup is broken" : "Something in Scout's setup needs a look"
            if let findingID {
                return HealthCardWords(title: title, line: "Claude can find out what it is.",
                                       action: .fixWithClaude(findingID: findingID))
            }
            return HealthCardWords(title: title, line: "What Scout found is under Technical details.")
        case .fix:
            return HealthCardWords(title: "A clean-up job is waiting", line: nothingToday)
        case .guarded:
            return HealthCardWords(title: "Scout's safety checks stopped something", line: "Nothing got out. Nothing to do.")
        case .fyi:
            if note { return HealthCardWords(title: noteTitle, line: "What it says is under Technical details. Nothing to do.") }
            return HealthCardWords(title: "Something happened that clears by itself", line: "Nothing to do.")
        }
    }

    /// A table row as a card's words, with its count and its button.
    static func fill(_ form: Form, count: Int?, findingID: String?) -> HealthCardWords {
        let title: String
        if !form.title.contains("{n}") {
            title = form.title
        } else if let count, count == 1, let one = form.one {
            title = one
        } else if let count, count > 0 {
            // "About 240 runs…": a rounded count that opens the sentence takes its capital.
            let counted = form.title.replacingOccurrences(of: "{n}", with: readable(count))
            title = counted.prefix(1).uppercased() + counted.dropFirst()
        } else {
            title = form.uncounted ?? form.one ?? form.title.replacingOccurrences(of: "{n} ", with: "")
        }
        let action: HealthCardAction
        switch form.offer {
        case .nothing: action = .none
        case .openSettings: action = .openSettings
        case .checkAgain: action = .checkAgain
        case .fixWithClaude: action = findingID.map { .fixWithClaude(findingID: $0) } ?? .none
        }
        return HealthCardWords(title: title, line: form.line, action: action)
    }

    /// The number a sentence opens with ("3 runs in the last…", "privacy: 15 blocked…"); nil when
    /// it opens with anything else.
    static func leadingCount(_ text: String) -> Int? {
        var rest = Substring(text)
        if let colon = rest.firstIndex(of: ":"), rest[..<colon].allSatisfy({ $0.isLetter || $0 == " " || $0 == "-" }) {
            rest = rest[rest.index(after: colon)...].drop(while: { $0 == " " })
        }
        let digits = rest.prefix(while: \.isNumber)
        guard !digits.isEmpty, digits.count <= 6 else { return nil }
        return Int(digits)
    }

    /// A count as a person reads it: exact up to 100, "about 240" beyond.
    static func readable(_ n: Int) -> String {
        guard n > 100 else { return "\(n)" }
        let step = n < 1000 ? 10 : 100
        return "about \(Int((Double(n) / Double(step)).rounded()) * step)"
    }
}
