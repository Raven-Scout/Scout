import SwiftUI

/// How tall a box that fits its content should be.
nonisolated enum FittedHeight {
    /// The content's own height once it has been measured (`estimate` until then), never past `maxHeight`.
    static func of(content: CGFloat?, estimate: CGFloat, maxHeight: CGFloat) -> CGFloat {
        let wanted = (content ?? estimate).rounded(.up)
        return min(max(wanted, 1), max(maxHeight, 1))
    }
}

/// A vertical scroll view exactly as tall as what it holds, up to `maxHeight`; past that it scrolls. A plain
/// `ScrollView` takes all the height it is offered, which leaves a short text in a tall empty box.
struct FittedScrollView<Content: View>: View {
    let maxHeight: CGFloat
    /// The height used for the first frame, before the content has been measured.
    var estimate: CGFloat = 200
    @ViewBuilder var content: () -> Content

    @State private var measured: CGFloat?

    var body: some View {
        ScrollView {
            content()
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { measured = $0 }
        }
        .frame(height: FittedHeight.of(content: measured, estimate: estimate, maxHeight: maxHeight))
    }
}
