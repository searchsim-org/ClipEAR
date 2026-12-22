import SwiftUI

/// Streams an answer in smoothly: glyphs up to `revealed` are drawn, and the last few fade in from a slight blur and
/// rise. Animating `revealed` at a steady pace hides how unevenly the model hands over its tokens.
struct StreamReveal: TextRenderer {
    var revealed: Double
    var band = 14.0  // glyphs in the fade

    var animatableData: Double {
        get { revealed }
        set { revealed = newValue }
    }

    func draw(layout: Text.Layout, in ctx: inout GraphicsContext) {
        var index = 0.0
        for line in layout {
            for run in line {
                for glyph in run {
                    let t = min(max((revealed - index) / band, 0), 1)
                    index += 1
                    guard t > 0 else { continue }
                    var c = ctx
                    if t < 1 {
                        c.opacity = t
                        c.addFilter(.blur(radius: (1 - t) * 3))
                        c.translateBy(x: 0, y: (1 - t) * 5)
                    }
                    c.draw(glyph)
                }
            }
        }
    }
}

/// Text that reveals new characters with `StreamReveal` at a reading pace, and shows a reset (new question) at once.
struct StreamingText: View {
    let text: String
    @State private var revealed = 0.0

    var body: some View {
        Text(text)
            .textRenderer(StreamReveal(revealed: revealed))
            .onChange(of: text, initial: true) { old, new in
                if old == new {
                    revealed = 0  // first appearance
                } else if !new.hasPrefix(old) {  // a correction keeps what still matches; new text starts over
                    revealed = min(revealed, Double(new.commonPrefix(with: old).count))
                }
                let target = Double(new.count) + 14  // past the end, so the last glyphs finish fading in
                let seconds = min(max((target - revealed) / 70, 0.15), 1.2)  // about 70 characters a second
                withAnimation(.linear(duration: seconds)) { revealed = target }
            }
    }
}
