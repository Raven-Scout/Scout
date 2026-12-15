import SwiftUI
import AppKit

// The design system's colours, kept as raw sRGB values so they can be checked
// as well as drawn. `DS.Paper`, `DS.Ink`, `DS.Accent`, `DS.Status` and
// `DS.SlotType` all read from `DS.Palette`; `DS.ContrastPairs` lists every
// text-on-surface pairing the app relies on, and `ContrastPairsTests` fails if
// any of them drops below WCAG AA in light, dark or Increase Contrast.

extension DS {

    /// An sRGB colour with alpha, components 0…1.
    nonisolated struct RGB: Equatable, Sendable {
        var r: Double
        var g: Double
        var b: Double
        var a: Double = 1

        init(_ r: Double, _ g: Double, _ b: Double, _ a: Double = 1) {
            self.r = r; self.g = g; self.b = b; self.a = a
        }

        /// WCAG 2.x relative luminance of the opaque colour.
        var relativeLuminance: Double {
            func linear(_ c: Double) -> Double {
                c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4)
            }
            return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)
        }

        /// This colour composited over an opaque `background` ("source over").
        func over(_ background: RGB) -> RGB {
            RGB(r * a + background.r * (1 - a),
                g * a + background.g * (1 - a),
                b * a + background.b * (1 - a))
        }

        /// WCAG 2.x contrast ratio, 1…21. A translucent foreground is
        /// composited over the background first.
        static func contrast(_ foreground: RGB, _ background: RGB) -> Double {
            let fg = foreground.a < 1 ? foreground.over(background) : foreground
            let l1 = fg.relativeLuminance, l2 = background.relativeLuminance
            return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)
        }

        var nsColor: NSColor { NSColor(srgbRed: r, green: g, blue: b, alpha: a) }
    }

    /// The four appearances a colour resolves for.
    nonisolated enum Appearance: CaseIterable, Sendable, CustomStringConvertible {
        case light, dark, lightIncreasedContrast, darkIncreasedContrast

        var isDark: Bool { self == .dark || self == .darkIncreasedContrast }

        var description: String {
            switch self {
            case .light: return "light"
            case .dark: return "dark"
            case .lightIncreasedContrast: return "light + Increase Contrast"
            case .darkIncreasedContrast: return "dark + Increase Contrast"
            }
        }

        /// Which of the four an `NSAppearance` is. Increase Contrast shows up
        /// either as a high-contrast appearance or only as the system flag,
        /// depending on where the appearance came from, so both count.
        init(_ appearance: NSAppearance,
             increaseContrast: Bool = NSWorkspace.shared.accessibilityDisplayShouldIncreaseContrast) {
            let match = appearance.bestMatch(from: [
                .aqua, .darkAqua, .accessibilityHighContrastAqua, .accessibilityHighContrastDarkAqua,
            ])
            let dark = match == .darkAqua || match == .accessibilityHighContrastDarkAqua
            let increased = increaseContrast
                || match == .accessibilityHighContrastAqua || match == .accessibilityHighContrastDarkAqua
            self.init(isDark: dark, increaseContrast: increased)
        }

        init(isDark: Bool, increaseContrast: Bool) {
            switch (isDark, increaseContrast) {
            case (false, false): self = .light
            case (true, false):  self = .dark
            case (false, true):  self = .lightIncreasedContrast
            case (true, true):   self = .darkIncreasedContrast
            }
        }
    }

    /// A named colour with light and dark values, and optional stronger
    /// values for Increase Contrast (System Settings ▸ Accessibility ▸
    /// Display). Without them, Increase Contrast uses the normal values.
    nonisolated struct Swatch: Sendable {
        let name: String
        let light: RGB
        let dark: RGB
        var lightIncreasedContrast: RGB? = nil
        var darkIncreasedContrast: RGB? = nil

        func resolved(_ appearance: Appearance) -> RGB {
            switch appearance {
            case .light: return light
            case .dark: return dark
            case .lightIncreasedContrast: return lightIncreasedContrast ?? light
            case .darkIncreasedContrast: return darkIncreasedContrast ?? dark
            }
        }

        /// A dynamic SwiftUI colour that follows the window's appearance.
        var color: Color {
            let swatch = self
            return Color(nsColor: NSColor(name: NSColor.Name(name)) { appearance in
                swatch.resolved(Appearance(appearance)).nsColor
            })
        }
    }

    /// Every text, surface and accent colour. Edit values here;
    /// `ContrastPairsTests` checks the pairs in `ContrastPairs` against them.
    nonisolated enum Palette {
        // Surfaces
        static let paperBase   = Swatch(name: "Paper",       light: RGB(0.985, 0.984, 0.975), dark: RGB(0.145, 0.147, 0.160))
        static let paperSunk   = Swatch(name: "PaperSunk",   light: RGB(0.960, 0.958, 0.948), dark: RGB(0.118, 0.120, 0.132))
        static let paperRaised = Swatch(name: "PaperRaised", light: RGB(1.000, 0.999, 0.995), dark: RGB(0.180, 0.182, 0.197))
        /// A row under the pointer inside a raised card: the prototype's `.row:hover` (#FDFCF8). A shade of
        /// its own, so the row never takes the page's colour and the card's edge stays visible around it.
        static let paperHover  = Swatch(name: "PaperHover",  light: RGB(0.992, 0.988, 0.973), dark: RGB(0.165, 0.167, 0.181))

        /// The two radial tints `PaperBackdrop` lays over `paperBase`. At
        /// their centres they darken the page, so text on the backdrop is
        /// checked against base-plus-tint as well as plain paper.
        static let backdropTintLeading  = Swatch(name: "BackdropTintLeading",
                                                 light: RGB(0.83, 0.81, 0.92, 0.45), dark: RGB(0.20, 0.18, 0.30, 0.45))
        static let backdropTintTrailing = Swatch(name: "BackdropTintTrailing",
                                                 light: RGB(0.95, 0.85, 0.62, 0.40), dark: RGB(0.25, 0.18, 0.10, 0.40))

        // Text. Before C7, p3 was ~3.7:1 and p4 ~2.3:1 on light paper.
        static let inkP1 = Swatch(name: "InkP1", light: RGB(0.125, 0.130, 0.195), dark: RGB(0.950, 0.948, 0.940))
        static let inkP2 = Swatch(name: "InkP2", light: RGB(0.310, 0.315, 0.380), dark: RGB(0.780, 0.775, 0.760),
                                  lightIncreasedContrast: RGB(0.200, 0.205, 0.265), darkIncreasedContrast: RGB(0.880, 0.878, 0.870))
        static let inkP3 = Swatch(name: "InkP3", light: RGB(0.372, 0.372, 0.415), dark: RGB(0.665, 0.663, 0.650),
                                  lightIncreasedContrast: RGB(0.250, 0.255, 0.310), darkIncreasedContrast: RGB(0.820, 0.818, 0.808))
        static let inkP4 = Swatch(name: "InkP4", light: RGB(0.398, 0.398, 0.425), dark: RGB(0.600, 0.598, 0.588),
                                  lightIncreasedContrast: RGB(0.300, 0.305, 0.360), darkIncreasedContrast: RGB(0.760, 0.758, 0.748))
        /// Dark text for labels on a mid-tone tint (slot-type pills, weekday
        /// dots); white on those tints is 2–4:1.
        static let inkOnTint = Swatch(name: "InkOnTint", light: RGB(0.100, 0.080, 0.040), dark: RGB(0.100, 0.080, 0.040))
        /// Non-text strokes: strikethroughs, empty-day outlines, timeline
        /// ticks. The pre-C7 `p4`, which was too faint for text but is the
        /// right weight for a line; `p4` itself is now a text colour.
        static let inkDecorative = Swatch(name: "InkDecorative", light: RGB(0.660, 0.660, 0.700), dark: RGB(0.440, 0.438, 0.425),
                                          lightIncreasedContrast: RGB(0.500, 0.500, 0.540), darkIncreasedContrast: RGB(0.600, 0.598, 0.588))

        // Rules (non-text; stronger under Increase Contrast)
        static let ruleSoft = Swatch(name: "RuleSoft", light: RGB(0.910, 0.905, 0.890), dark: RGB(0.240, 0.244, 0.260),
                                     lightIncreasedContrast: RGB(0.700, 0.700, 0.690), darkIncreasedContrast: RGB(0.480, 0.484, 0.500))
        static let ruleHard = Swatch(name: "RuleHard", light: RGB(0.870, 0.865, 0.848), dark: RGB(0.300, 0.305, 0.325),
                                     lightIncreasedContrast: RGB(0.600, 0.600, 0.590), darkIncreasedContrast: RGB(0.560, 0.565, 0.585))

        // Accent
        static let accentFill   = Swatch(name: "AccentFill",   light: RGB(0.745, 0.540, 0.240), dark: RGB(0.915, 0.790, 0.470))
        static let accentInk    = Swatch(name: "AccentInk",    light: RGB(0.535, 0.365, 0.112), dark: RGB(0.940, 0.840, 0.560))
        /// A tinted surface (selected chips, pending comments). Darker in dark
        /// mode than before C7 so every paper text colour still reads on it.
        static let accentWash   = Swatch(name: "AccentWash",   light: RGB(0.975, 0.945, 0.880), dark: RGB(0.220, 0.180, 0.100))
        /// Text on `accentFill`. White there was ~3:1 (light) and ~1.6:1 (dark).
        static let accentOnFill = Swatch(name: "AccentOnFill", light: RGB(0.120, 0.090, 0.030), dark: RGB(0.145, 0.147, 0.160))

        // Status (text-safe on paper)
        static let statusOk   = Swatch(name: "StatusOk",   light: RGB(0.225, 0.440, 0.292), dark: RGB(0.430, 0.720, 0.500))
        /// Orange, not amber: in light mode it must not read as `accentInk`
        /// (ΔE ≥ 15 from it and from `statusErr`, checked in the tests).
        static let statusWarn = Swatch(name: "StatusWarn", light: RGB(0.620, 0.280, 0.020), dark: RGB(0.880, 0.660, 0.300))
        /// Dark mode lightened from (0.895, 0.480, 0.410) so error text keeps
        /// 4.5:1 on an error pill's wash inside a card.
        static let statusErr  = Swatch(name: "StatusErr",  light: RGB(0.690, 0.255, 0.180), dark: RGB(0.930, 0.560, 0.490))

        /// "Waiting on you": a topic-board item that is yours, a session that
        /// needs you. Cobalt, so it never reads as the urgent red (#107), and
        /// ΔE 15+ from the board's Doing steel blue and the People violet
        /// (checked in the tests). Text-safe on paper.
        static let attentionYou = Swatch(name: "AttentionYou", light: RGB(0.120, 0.330, 0.780), dark: RGB(0.480, 0.660, 1.000))

        /// The urgent priority red (dots, bars, the Urgent pill's wash).
        /// `DS.Priority.urgent` draws it. Not text-safe on its own wash.
        static let priorityUrgent = Swatch(name: "PriorityUrgent", light: RGB(0.750, 0.310, 0.200), dark: RGB(0.880, 0.450, 0.340))
        /// The Urgent pill's text: the urgent red, darkened (light) or
        /// lightened (dark) until it reads on its wash. Close to `statusErr` on
        /// purpose, and no ΔE test keeps them apart: both say "stop and look",
        /// as the urgent hue and the error red already did before v2, and a
        /// pill always names itself ("Urgent", "Failed"), so colour is never
        /// the only cue where they sit side by side (the menu-bar "N urgent" pill).
        static let priorityUrgentInk = Swatch(name: "PriorityUrgentInk", light: RGB(0.640, 0.230, 0.130), dark: RGB(0.950, 0.600, 0.500))

        /// "In progress" / "pending": a calm steel blue for status pills. The
        /// slot-type blue it replaces isn't text-safe on paper.
        static let statusInfo = Swatch(name: "StatusInfo", light: RGB(0.180, 0.390, 0.530), dark: RGB(0.540, 0.740, 0.880))

        // Slot-type hues (fills; their labels use `inkOnTint`)
        static let slotBriefing      = Swatch(name: "SlotBriefing",      light: RGB(0.860, 0.660, 0.180), dark: RGB(0.910, 0.760, 0.340))
        static let slotConsolidation = Swatch(name: "SlotConsolidation", light: RGB(0.400, 0.580, 0.760), dark: RGB(0.520, 0.700, 0.870))
        static let slotDreaming      = Swatch(name: "SlotDreaming",      light: RGB(0.560, 0.460, 0.760), dark: RGB(0.700, 0.620, 0.880))
        static let slotResearch      = Swatch(name: "SlotResearch",      light: RGB(0.420, 0.620, 0.420), dark: RGB(0.520, 0.740, 0.540))
        static let slotManual        = Swatch(name: "SlotManual",        light: RGB(0.620, 0.620, 0.640), dark: RGB(0.520, 0.520, 0.535))

        /// A slot type's swatch.
        static func slotSwatch(_ type: Scout.SlotType) -> Swatch {
            switch type {
            case .briefing:      return slotBriefing
            case .consolidation: return slotConsolidation
            case .dreaming:      return slotDreaming
            case .research:      return slotResearch
            case .manual:        return slotManual
            }
        }
    }

    /// The text-on-surface pairings the app draws, with the minimum ratio
    /// each must meet. WCAG AA asks 4.5:1 for text under 18 pt (14 pt bold);
    /// almost all of Scout's text is 9–13 pt, so every pair uses 4.5.
    nonisolated enum ContrastPairs {
        nonisolated struct Pair: Sendable, CustomStringConvertible {
            let foreground: Swatch
            let background: Surface
            var minimum: Double = 4.5
            var description: String { "\(foreground.name) on \(background.name)" }

            func ratio(_ appearance: Appearance) -> Double {
                RGB.contrast(foreground.resolved(appearance), background.resolved(appearance))
            }
        }

        /// A background: a plain swatch, or a translucent swatch composited
        /// over another one (the backdrop tints over paper).
        nonisolated struct Surface: Sendable {
            let name: String
            let swatch: Swatch
            var under: Swatch? = nil
            /// Draw `swatch` at this opacity over `under` (a tinted wash).
            var opacity: Double? = nil

            func resolved(_ appearance: Appearance) -> RGB {
                var top = swatch.resolved(appearance)
                if let opacity { top.a = opacity }
                guard let under else { return top }
                return top.over(under.resolved(appearance))
            }
        }

        /// Every surface body text sits on.
        static let paperSurfaces: [Surface] = [
            Surface(name: "Paper.base", swatch: Palette.paperBase),
            Surface(name: "Paper.sunk", swatch: Palette.paperSunk),
            Surface(name: "Paper.raised", swatch: Palette.paperRaised),
            Surface(name: "Paper.hover", swatch: Palette.paperHover),
            Surface(name: "backdrop (leading tint)", swatch: Palette.backdropTintLeading, under: Palette.paperBase),
            Surface(name: "backdrop (trailing tint)", swatch: Palette.backdropTintTrailing, under: Palette.paperBase),
            Surface(name: "Accent.wash", swatch: Palette.accentWash),
        ]

        /// The wash a `DSPill` draws behind its text.
        static let statusWashOpacity = 0.10

        /// The papers a pill sits on: the page, a card, a well.
        static let pillPapers: [(name: String, swatch: Swatch)] = [
            ("Paper.base", Palette.paperBase), ("Paper.raised", Palette.paperRaised), ("Paper.sunk", Palette.paperSunk),
        ]

        /// The surfaces a pill's text is drawn on: its wash over each paper,
        /// or its solid fill.
        static func pillSurfaces(_ colors: PillColors) -> [Surface] {
            guard colors.washOpacity < 1 else { return [Surface(name: colors.tint.name, swatch: colors.tint)] }
            return pillPapers.map {
                Surface(name: "\(colors.tint.name) wash on \($0.name)", swatch: colors.tint,
                        under: $0.swatch, opacity: colors.washOpacity)
            }
        }

        /// Swatches used as text on paper.
        static let paperText: [Swatch] = [
            Palette.inkP1, Palette.inkP2, Palette.inkP3, Palette.inkP4,
            Palette.accentInk, Palette.statusOk, Palette.statusWarn, Palette.statusErr,
            Palette.attentionYou, Palette.statusInfo,
        ]

        static let all: [Pair] = {
            var pairs = paperText.flatMap { text in
                paperSurfaces.map { Pair(foreground: text, background: $0) }
            }
            // Labels on the accent (badges, primary buttons).
            pairs.append(Pair(foreground: Palette.accentOnFill,
                              background: Surface(name: "Accent.fill", swatch: Palette.accentFill)))
            // Every design-system button label on its own fill, enabled and
            // disabled (`DSButtonStyle`). Links have no fill; their labels are
            // paper text, checked above.
            for role in ButtonRole.allCases {
                for enabled in [true, false] {
                    let colors = buttonColors(role, enabled: enabled)
                    guard let fill = colors.fill else { continue }
                    pairs.append(Pair(foreground: colors.label,
                                      background: Surface(name: fill.name, swatch: fill)))
                }
            }
            // The selected segment of `EditorialSegmentedControl`: paper on ink.
            pairs.append(Pair(foreground: Palette.paperBase,
                              background: Surface(name: "Ink.p1", swatch: Palette.inkP1)))
            // Every `DSPill` tone's text on its wash over each paper (or on
            // its solid fill).
            for tone in PillTone.all {
                let colors = pillColors(tone)
                for surface in pillSurfaces(colors) {
                    pairs.append(Pair(foreground: colors.text, background: surface))
                }
            }
            // The topic board's action chip: paper on the "waiting on you" fill.
            pairs.append(Pair(foreground: Palette.paperBase,
                              background: Surface(name: "Attention.you", swatch: Palette.attentionYou)))
            // A `DSBanner`'s text on each tone's wash, on the page and in a card.
            for tone in BannerTone.allCases {
                for paper in [Palette.paperBase, Palette.paperRaised] {
                    let wash = Surface(name: "\(tone.tint.name) banner on \(paper.name)", swatch: tone.tint,
                                       under: paper, opacity: bannerWashOpacity)
                    for text in bannerText {
                        pairs.append(Pair(foreground: text, background: wash))
                    }
                }
            }
            // Slot-type pills, weekday dots and the day-circle strip.
            for slot in [Palette.slotBriefing, Palette.slotConsolidation, Palette.slotDreaming,
                         Palette.slotResearch, Palette.slotManual] {
                pairs.append(Pair(foreground: Palette.inkOnTint,
                                  background: Surface(name: slot.name, swatch: slot)))
            }
            return pairs
        }()
    }
}
