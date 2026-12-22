import Foundation
import GRDB
import XCTest

@testable import EarCore

/// Store timings on a database the size of 24 hours of listening (96 sessions × 225 segments, 10 questions each).
/// Opt-in: `EAR_PERF=1 swift test --filter PerformanceTests`. Prints the median of 5 runs per operation.
final class PerformanceTests: XCTestCase {
    static let sessions = 96, segmentsPerSession = 225, queriesPerSession = 10

    override func setUpWithError() throws {
        try XCTSkipUnless(ProcessInfo.processInfo.environment["EAR_PERF"] != nil, "set EAR_PERF=1 to run")
    }

    static func seeded(at url: URL) async throws -> (SQLiteTranscriptStore, String) {
        let store = try SQLiteTranscriptStore.file(at: url)
        try await store.seedDayOfListening(
            sessions: sessions, segmentsPerSession: segmentsPerSession, queriesPerSession: queriesPerSession)
        return (store, "perf-\(sessions / 2)")
    }

    private func median(_ label: String, _ body: () async throws -> Void) async rethrows -> Double {
        var ms: [Double] = []
        for _ in 0..<5 {
            let t = ContinuousClock.now
            try await body()
            let d = ContinuousClock.now - t
            ms.append(Double(d.components.seconds) * 1000 + Double(d.components.attoseconds) / 1e15)
        }
        let m = ms.sorted()[2]
        print(String(format: "perf: %@ %.1f ms (median of 5)", label, m))
        return m
    }

    func testStoreTimingsOnADayOfListening() async throws {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("perf-\(UUID()).db")
        defer { try? FileManager.default.removeItem(at: url) }
        let (store, middle) = try await Self.seeded(at: url)
        let n = try await store.count()
        XCTAssertEqual(n, Self.sessions * Self.segmentsPerSession)
        _ = try await median("all segments (launch, foreground, pin, forget)") { _ = try await store.all() }
        _ = try await median("latest 200 segments (launch, after the fix)") { _ = try await store.recent(limit: 200) }
        let first = try await store.recent(limit: 200)
        _ = try await median("next older page of 200 (scrolling back)") {
            _ = try await store.recent(limit: 200, before: first.first)
        }
        let deep = try await store.recent(limit: 1, before: try await store.recent(limit: 15_000).first)
        _ = try await median("a page of 200 from 20 hours back") {
            _ = try await store.recent(limit: 200, before: deep.first)
        }
        _ = try await median("one session's segments (export)") { _ = try await store.all(session: middle) }
        _ = try await median("Review: session summaries") { _ = try await Exporter(store: store).sessions() }
        _ = try await median("one session's questions") { _ = try await store.queries(session: middle) }
    }
}
