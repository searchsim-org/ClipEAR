#if DEBUG
    import Foundation
    import GRDB

    extension SQLiteTranscriptStore {
        /// Benchmarks only (debug builds): a day of listening in one transaction, spread over the last 23 hours so a
        /// 24-hour retention window keeps all of it. Sessions are "perf-0"…; segments 4 s apart, questions 90 s apart.
        public func seedDayOfListening(sessions: Int = 96, segmentsPerSession: Int = 225, queriesPerSession: Int = 10)
            async throws
        {
            let start = Date().timeIntervalSince1970 - 23 * 3600
            try await db.write { db in
                for s in 0..<sessions {
                    let id = "perf-\(s)"
                    let t = start + Double(s) * 23 * 3600 / Double(sessions)
                    try db.execute(
                        sql: """
                            INSERT OR IGNORE INTO sessions (id, started_at, ended_at, mode, capture_source, tier_policy,
                              retention_seconds, app_version, device_model, os_version) VALUES (?,?,?,?,?,?,?,?,?,?)
                            """, arguments: [id, t, t + 900, "ambient", "mic", "auto", 86_400, "perf", "perf", "perf"])
                    for k in 0..<segmentsPerSession {
                        try db.execute(
                            sql: """
                                INSERT INTO audio_segments (session_id, t0, t1, wall_clock, text, source, engine)
                                VALUES (?,?,?,?,?,?,?)
                                """,
                            arguments: [
                                id, Double(k) * 4, Double(k) * 4 + 3.5, t + Double(k) * 4,
                                "Segment \(k) of session \(s): the speaker explains how the bridge carried its load.",
                                "mic", "zipformer",
                            ])
                    }
                    for q in 0..<queriesPerSession {
                        try db.execute(
                            sql: """
                                INSERT INTO voice_queries (session_id, asked_at, question, intent, window_seconds,
                                  retrieved_ids, answer, tier, knowledge_tier, model, latency_json)
                                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                                """,
                            arguments: [
                                id, t + Double(q) * 90, "What did they say?", "explainLast", 60, "[]",
                                "They said the bridge carried its load.", "phone", "transcript", "gemma", "{}",
                            ])
                    }
                }
            }
        }
    }
#endif
