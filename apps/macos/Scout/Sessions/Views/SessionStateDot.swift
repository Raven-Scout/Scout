import SwiftUI

/// A session's state as a small coloured dot, beside its title in the detail
/// pane's list of related sessions. The colour is never the only cue: the dot
/// carries the state's words for VoiceOver, and the page itself says the
/// state in its section headings.
struct SessionStateDot: View {
    let state: AgentSessionState
    var isOpen = false

    var body: some View {
        Circle()
            .fill(Self.color(state, isOpen: isOpen))
            .frame(width: 8, height: 8)
            .accessibilityLabel(state.label)
    }

    /// State colours from the design system. A paused session is a shade
    /// darker while it is still open.
    static func color(_ state: AgentSessionState, isOpen: Bool = false) -> Color {
        switch state {
        case .needsYou: return DS.Attention.you
        case .running:  return DS.Status.ok
        case .waiting:  return DS.Priority.todo
        case .parked:   return isOpen ? DS.Ink.p3 : DS.Ink.p4
        case .stale:    return DS.Priority.done.opacity(0.6)
        case .done:     return DS.Priority.done
        }
    }
}
