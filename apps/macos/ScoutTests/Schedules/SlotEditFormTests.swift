import Testing
@testable import Scout

@Suite("SlotEditForm")
struct SlotEditFormTests {
    static let sampleSlot = Slot(
        key: "morning-briefing",
        type: .briefing,
        runner: "run-scout.sh",
        firesAtLocal: "08:00",
        weekdays: ["Mon", "Tue", "Wed", "Thu", "Fri"],
        missedWindowHours: 4,
        onMiss: .fire,
        cooldownMinutes: 60
    )

    @Test("validateSlotKey accepts kebab-case identifiers")
    func test_validate_slot_key_kebab_case() {
        #expect(SlotDraft.validateSlotKey("morning-briefing") == nil)
        #expect(SlotDraft.validateSlotKey("a") == nil)
        #expect(SlotDraft.validateSlotKey("a1-b2") == nil)
        #expect(SlotDraft.validateSlotKey("") != nil)
        #expect(SlotDraft.validateSlotKey("MorningBriefing") != nil)
        #expect(SlotDraft.validateSlotKey("has space") != nil)
        #expect(SlotDraft.validateSlotKey("-leading-dash") != nil)
        #expect(SlotDraft.validateSlotKey("1-leading-digit") != nil)
    }

    @Test("validateFiresAtLocal accepts HH:MM in 24-hour format")
    func test_validate_fires_at_local_HH_MM() {
        #expect(SlotDraft.validateFiresAtLocal("00:00") == nil)
        #expect(SlotDraft.validateFiresAtLocal("23:59") == nil)
        #expect(SlotDraft.validateFiresAtLocal("08:30") == nil)
        #expect(SlotDraft.validateFiresAtLocal("25:00") != nil)
        #expect(SlotDraft.validateFiresAtLocal("08:60") != nil)
        #expect(SlotDraft.validateFiresAtLocal("8:00") != nil)   // need leading zero
        #expect(SlotDraft.validateFiresAtLocal("") != nil)
        #expect(SlotDraft.validateFiresAtLocal("not a time") != nil)
    }

    @Test("validateWeekdays requires at least one day")
    func test_validate_weekdays_at_least_one() {
        #expect(SlotDraft.validateWeekdays(["Mon"]) == nil)
        #expect(SlotDraft.validateWeekdays(["Mon", "Tue", "Wed", "Thu", "Fri"]) == nil)
        #expect(SlotDraft.validateWeekdays([]) != nil)
    }

    @Test("isDirty returns true when any field differs from live")
    func test_draft_is_dirty_when_any_field_differs_from_live() {
        let live = Self.sampleSlot
        var draft = SlotDraft(from: live)
        #expect(!draft.isDirty(against: live))
        draft.cooldownMinutes = 999
        #expect(draft.isDirty(against: live))
    }

    @Test("firstError returns non-nil when validation fails")
    func test_first_error_when_validation_fails() {
        var draft = SlotDraft(from: Self.sampleSlot)
        draft.firesAtLocal = "25:00"
        #expect(draft.firstError() != nil)
    }

    @Test("firstError returns nil when all fields valid")
    func test_first_error_when_all_clean() {
        let draft = SlotDraft(from: Self.sampleSlot)
        #expect(draft.firstError() == nil)
    }

    @Test("requiresTypeChangeConfirmation triggers when draft.type != live.type")
    func test_typeChange_triggers_confirmation_path() {
        var draft = SlotDraft(from: Self.sampleSlot)
        #expect(SlotEditForm.requiresTypeChangeConfirmation(draft: draft, live: Self.sampleSlot) == false)
        draft.type = .consolidation
        #expect(SlotEditForm.requiresTypeChangeConfirmation(draft: draft, live: Self.sampleSlot) == true)
        // A new schedule has no kind to change from: picking one is part of adding it.
        #expect(!SlotEditForm.requiresTypeChangeConfirmation(draft: draft, live: Self.sampleSlot, isNewDraft: true))
    }

    // MARK: - A new schedule's name

    @Test("a typed name becomes the file's name: lowercase, one dash for anything else",
          arguments: [("Evening research", "evening-research"), ("  Friday  wrap-up! ", "friday-wrap-up"),
                      ("Café run", "cafe-run"), ("Tidy_notes (late)", "tidy-notes-late"),
                      ("morning-briefing", "morning-briefing"), ("7am check", "7am-check"),
                      ("!!!", ""), ("", "")])
    func nameBecomesKey(_ name: String, _ key: String) {
        #expect(SlotDraft.key(fromName: name) == key)
    }

    @Test("every name the form can make from letters is one the schedule file accepts")
    func derivedKeysAreValid() {
        for name in ["Evening research", "Café run", "A", "Tidy_notes (late)", "Weekly  review — long"] {
            #expect(SlotDraft.validateSlotKey(SlotDraft.key(fromName: name)) == nil, "\(name)")
        }
    }

    @Test("a name the file can't hold says why, in words about the name")
    func nameErrors() {
        // Nothing typed is not an error under the field; Save says "Enter a name".
        #expect(SlotEditForm.nameError(name: "", key: "", takenKeys: []) == nil)
        #expect(SlotEditForm.nameError(name: "   ", key: "", takenKeys: []) == nil)
        #expect(SlotEditForm.nameError(name: "!!!", key: "", takenKeys: []) == SlotValidationMessage.unusableName)
        #expect(SlotEditForm.nameError(name: "7am check", key: "7am-check", takenKeys: [])
                == SlotValidationMessage.badName)
        #expect(SlotEditForm.nameError(name: "Research", key: "research", takenKeys: ["research"])
                == SlotValidationMessage.duplicateName("research"))
        #expect(SlotEditForm.nameError(name: "Yes", key: "yes", takenKeys: []) == SlotValidationMessage.reservedName("yes"))
        #expect(SlotEditForm.nameError(name: "Evening research", key: "evening-research", takenKeys: ["research"]) == nil)
        // The engine keeps these for one-off runs and won't load a schedule so named.
        #expect(SlotEditForm.nameError(name: "Briefing oneoff", key: "briefing-oneoff", takenKeys: [])
                == SlotValidationMessage.oneOffName("briefing-oneoff"))
        #expect(SlotValidationMessage.oneOffName("briefing-oneoff")
                == "“briefing-oneoff” is the name of Scout's one-off briefing run. Pick another name.")
        #expect(SlotEditForm.nameError(name: "Weekly oneoff", key: "weekly-oneoff", takenKeys: []) == nil)
        for message in [SlotValidationMessage.badName, SlotValidationMessage.unusableName] {
            for jargon in ["lowercase", "dash", "kebab", "key"] {
                #expect(!message.contains(jargon), "\(message) still says \(jargon)")
            }
        }
    }

    @Test("the hint shows how the list will name it only when that differs from what was typed")
    func nameHint() {
        let fixed = "You can't rename a schedule after you save it."
        #expect(SlotEditForm.nameHint(name: "", key: "") == fixed)
        #expect(SlotEditForm.nameHint(name: "Evening research", key: "evening-research") == fixed)
        #expect(SlotEditForm.nameHint(name: "EVENING research!", key: "evening-research")
                == "It will be listed as Evening research. \(fixed)")
    }

    @Test("a new schedule opens with no name; one typed earlier comes back as the list will show it")
    func newScheduleOpensUnnamed() {
        let placeholder = SchedulesView.makeNewDraftSlot(key: "new-slot-1")
        let fresh = SlotEditForm.openingDraft(SlotDraft(from: placeholder), live: placeholder, isNewDraft: true)
        #expect(fresh.key.isEmpty)
        #expect(SlotEditForm.openingName(fresh, isNewDraft: true).isEmpty)
        // So Save stays off until a name is typed.
        #expect(SlotEditForm.saveBlockedReason(draft: fresh, live: placeholder, isNewDraft: true, existingKeys: [])
                == SlotValidationMessage.emptyName)

        var typed = SlotDraft(from: placeholder)
        typed.key = "evening-research"
        let reopened = SlotEditForm.openingDraft(typed, live: placeholder, isNewDraft: true)
        #expect(reopened.key == "evening-research")
        #expect(SlotEditForm.openingName(reopened, isNewDraft: true) == "Evening research")

        // A saved schedule keeps its key and shows no name field.
        let saved = SlotEditForm.openingDraft(SlotDraft(from: Self.sampleSlot), live: Self.sampleSlot, isNewDraft: false)
        #expect(saved.key == "morning-briefing")
        #expect(SlotEditForm.openingName(saved, isNewDraft: false).isEmpty)
    }

    // MARK: - Kind of work and its script

    @Test("choosing a kind of work moves the script with it")
    func kindMovesTheScript() {
        var draft = SlotDraft(from: Self.sampleSlot)
        draft.setKind(.research)
        #expect(draft.type == .research)
        #expect(draft.runner == "run-research.sh")
        draft.setKind(.dreaming)
        #expect(draft.runner == "run-dreaming.sh")
        draft.setKind(.consolidation)
        #expect(draft.runner == "run-scout.sh")
        draft.setKind(.briefing)
        #expect(draft.runner == "run-scout.sh")
    }

    @Test("a script the user set stays when the kind changes")
    func ownScriptStays() {
        var draft = SlotDraft(from: Self.sampleSlot)
        draft.runner = "run-respond.sh"
        draft.setKind(.research)
        #expect(draft.type == .research)
        #expect(draft.runner == "run-respond.sh")
    }
}
