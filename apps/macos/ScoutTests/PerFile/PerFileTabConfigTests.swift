// ScoutTests/PerFile/PerFileTabConfigTests.swift
import Testing
@testable import Scout

@Suite("PerFileTabConfig")
struct PerFileTabConfigTests {
    @Test func wishlistConfig() {
        let c = PerFileTabConfig.wishlist
        #expect(c.title == "Wishlist")
        #expect(c.priorities == [.high, .medium, .low])    // no urgent
        #expect(c.optionalField == .source(label: "Source"))
        #expect(c.directoryDefaultRelative == "docs/wishlist")
        #expect(c.pathOverrideKey == "wishlistPath")
    }
    @Test func priorityVocabPerTab() {
        #expect(PerFileTabConfig.wishlist.priorities == [.high, .medium, .low])
        #expect(!PerFileTabConfig.wishlist.priorities.contains(.urgent))  // wishlist has no urgent
    }
}
