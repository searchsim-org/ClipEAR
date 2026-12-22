import XCTest

@testable import EarCore

/// A speaker that yields one chunk per sentence, tagged by sample rate, after `delay`; or nothing (`silent`).
final class FakeSpeaker: Speaker, @unchecked Sendable {
    let rate: Int
    let delay: TimeInterval
    let silent: Bool

    init(rate: Int, delay: TimeInterval = 0, silent: Bool = false) {
        self.rate = rate
        self.delay = delay
        self.silent = silent
    }

    func speak(sentences: AsyncStream<String>) -> AsyncStream<AudioChunk> {
        let (rate, delay, silent) = (rate, delay, silent)
        return AsyncStream { c in
            Task {
                for await _ in sentences {
                    if delay > 0 { try? await Task.sleep(for: .seconds(delay)) }
                    if !silent { c.yield(AudioChunk(samples: [1, 2, 3], sampleRate: rate)) }
                }
                c.finish()
            }
        }
    }

    func stop() {}
}

final class FallbackSpeakerTests: XCTestCase {
    static let kokoro = 24_000, apple = 22_050

    private func rates(_ s: Speaker, _ sentences: [String]) async -> [Int] {
        let (stream, c) = AsyncStream.makeStream(of: String.self)
        for s in sentences { c.yield(s) }
        c.finish()
        var out: [Int] = []
        for await chunk in s.speak(sentences: stream) { out.append(chunk.sampleRate) }
        return out
    }

    func testHealthyPrimarySpeaksEverySentence() async {
        let s = FallbackSpeaker(primary: FakeSpeaker(rate: Self.kokoro), fallback: FakeSpeaker(rate: Self.apple))
        let r = await rates(s, ["One.", "Two."])
        XCTAssertEqual(r, [Self.kokoro, Self.kokoro])
    }

    func testLongSentenceIsSpokenPieceByPiece() async {  // first audio after the first piece, not the whole sentence
        let s = FallbackSpeaker(
            primary: FakeSpeaker(rate: Self.kokoro), fallback: FakeSpeaker(rate: Self.apple), pieceLength: 60)
        let r = await rates(
            s, ["Concrete is strong when squeezed but weak when stretched, which is why steel bars carry the tension."])
        XCTAssertEqual(r, [Self.kokoro, Self.kokoro])
        XCTAssertEqual(s.spokenByPrimary, 2)
    }

    func testOneSlowSentenceUsesTheFallbackButKeepsThePrimary() async {
        let s = FallbackSpeaker(
            primary: FakeSpeaker(rate: Self.kokoro, delay: 0.3), fallback: FakeSpeaker(rate: Self.apple),
            sentenceTimeout: 0.1)
        let r = await rates(s, ["One."])
        XCTAssertEqual(r, [Self.apple])
        XCTAssertTrue(s.primaryHealthy, "one slow sentence must not switch Kokoro off")
    }

    func testRepeatedTimeoutsSwitchThePrimaryOff() async {
        let s = FallbackSpeaker(
            primary: FakeSpeaker(rate: Self.kokoro, delay: 0.3), fallback: FakeSpeaker(rate: Self.apple),
            sentenceTimeout: 0.1, maxTimeouts: 2)
        let r = await rates(s, ["One.", "Two.", "Three."])
        XCTAssertEqual(r, [Self.apple, Self.apple, Self.apple])
        XCTAssertFalse(s.primaryHealthy)
        XCTAssertEqual(s.primaryOffReason, "too slow 2 times in a row")
    }

    func testPrimaryWithNoAudioIsSwitchedOffAtOnce() async {
        let s = FallbackSpeaker(
            primary: FakeSpeaker(rate: Self.kokoro, silent: true), fallback: FakeSpeaker(rate: Self.apple))
        let r = await rates(s, ["One."])
        XCTAssertEqual(r, [Self.apple])
        XCTAssertFalse(s.primaryHealthy, "no audio means Kokoro is broken, not slow")
        XCTAssertEqual(s.primaryOffReason, "it produced no audio")
    }

    func testMarkingThePrimaryUnhealthyUsesTheFallback() async {
        let s = FallbackSpeaker(primary: FakeSpeaker(rate: Self.kokoro), fallback: FakeSpeaker(rate: Self.apple))
        s.markPrimaryUnhealthy(reason: "the phone ran short of memory")
        let r = await rates(s, ["One."])
        XCTAssertEqual(r, [Self.apple])
        XCTAssertEqual(s.primaryOffReason, "the phone ran short of memory")
    }

    func testStopDropsQueuedSentences() async {
        let s = FallbackSpeaker(
            primary: FakeSpeaker(rate: Self.kokoro, delay: 0.05), fallback: FakeSpeaker(rate: Self.apple))
        let (stream, c) = AsyncStream.makeStream(of: String.self)
        for s in ["One.", "Two.", "Three.", "Four."] { c.yield(s) }
        c.finish()
        var spoken = 0
        for await _ in s.speak(sentences: stream) {
            spoken += 1
            if spoken == 1 { s.stop() }  // the user taps Stop while the first sentence plays
        }
        XCTAssertEqual(spoken, 1, "no sentence after stop()")
        XCTAssertTrue(s.primaryHealthy, "stopping is not a failure")
    }

    func testCountsWhichVoiceSpokeEachSentence() async {
        let s = FallbackSpeaker(
            primary: FakeSpeaker(rate: Self.kokoro, delay: 0.3), fallback: FakeSpeaker(rate: Self.apple),
            sentenceTimeout: 0.1, maxTimeouts: 5)
        _ = await rates(s, ["One.", "Two."])
        XCTAssertEqual(s.spokenByPrimary, 0)
        XCTAssertEqual(s.spokenByFallback, 2)
    }
}

/// Kokoro renders a sentence's audio in one pass, so its memory grows with the sentence (ADR-020).
final class ClausesTests: XCTestCase {
    func testShortSentenceStaysWhole() {
        XCTAssertEqual(Clauses.split("Corrosion is the enemy.", maxLength: 60), ["Corrosion is the enemy."])
    }

    func testLongSentenceSplitsAtClauses() {
        let s = "Concrete is strong when squeezed but weak when stretched, which is why steel bars carry the tension."
        XCTAssertEqual(
            Clauses.split(s, maxLength: 60),
            ["Concrete is strong when squeezed but weak when stretched,", "which is why steel bars carry the tension."])
    }

    func testClauseLongerThanTheLimitSplitsAtWords() {
        let s = "The oldest stone bridge has seven arches and timber piles that survived by avoiding oxygen."
        let pieces = Clauses.split(s, maxLength: 60)
        XCTAssertEqual(pieces.joined(separator: " "), s)
        XCTAssertTrue(pieces.allSatisfy { $0.count <= 60 }, "\(pieces)")
        XCTAssertEqual(pieces.count, 2)
    }

    func testShortClausesAreMergedBackUpToTheLimit() {
        XCTAssertEqual(
            Clauses.split("Stone, iron, steel, and concrete each changed how bridges were built.", maxLength: 60),
            ["Stone, iron, steel, and concrete each changed how bridges", "were built."])
    }
}
