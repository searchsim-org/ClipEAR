import EarCore
import Foundation
import KokoroSwift
import MLX
import MLXUtilsLibrary
import Synchronization
import ZIPFoundation
import os

/// Kokoro-82M through KokoroSwift + MisakiSwift (ADR-020): one sentence at a time, 24 kHz mono. KokoroTTS is not
/// thread-safe, so every render runs on one serial queue. Model files live in `Models.directory/kokoro`.
public final class KokoroSpeaker: Speaker, @unchecked Sendable {
    public static let sampleRate = KokoroTTS.Constants.samplingRate  // 24 000
    public static let defaultVoice = "af_heart"  // ADR-020
    private let model: URL
    private let voicesFile: URL
    private var engine: (tts: KokoroTTS, style: MLXArray)?  // created on `queue` at the first render
    private let british: Bool
    private let queue = DispatchQueue(label: "org.example.clipir-ear.kokoro")
    private let stopped = Mutex(false)
    public let voice: String
    static let log = Logger(subsystem: "org.example.clipir-ear", category: "kokoro")

    /// MLX keeps freed GPU buffers for reuse; uncapped, that cache grows by hundreds of MB next to Gemma (ADR-020).
    private static let cacheCap: Void = { MLX.Memory.cacheLimit = 32 * 1_048_576 }()

    public init(voice: String) throws {
        _ = Self.cacheCap
        let dir = Models.directory.appendingPathComponent("kokoro")
        model = dir.appendingPathComponent("kokoro-v1_0.safetensors")
        voicesFile = dir.appendingPathComponent("voices.npz")
        guard FileManager.default.fileExists(atPath: model.path), Self.installedVoices().contains(voice) else {
            throw EarError.notFound("Kokoro model or voice \(voice) (make models ONLY=\"kokoro-…\")")
        }
        british = voice.hasPrefix("b")
        self.voice = voice
    }

    /// Hands MLX's cached GPU buffers back to iOS (memory warning, ADR-020).
    public static func releaseCaches() { MLX.Memory.clearCache() }

    /// MLX's GPU memory in bytes: in use by arrays, cached for reuse, and the peak since launch (memory log).
    public static var mlxMemory: (active: Int, cache: Int, peak: Int) {
        (MLX.Memory.activeMemory, MLX.Memory.cacheMemory, MLX.Memory.peakMemory)
    }

    /// The voices in voices.npz, e.g. ["af_heart", "am_michael", …]. Reads the zip's directory only, never the
    /// voice arrays; cheap enough to call when Settings appears (not in a SwiftUI `body`).
    public static func installedVoices() -> [String] {
        let url = Models.directory.appendingPathComponent("kokoro/voices.npz")
        guard let archive = try? Archive(url: url, accessMode: .read) else { return [] }
        return archive.map { $0.path.replacingOccurrences(of: ".npy", with: "") }.sorted()
    }

    /// One short render in the background, so shader compilation and lazy weight loading do not land on the first
    /// answer (FallbackSpeaker would time it out).
    public func warmUp() {
        queue.async { [self] in
            guard let e = try? loaded() else { return }
            _ = try? e.tts.generateAudio(voice: e.style, language: .enUS, text: "Ready.")
        }
    }

    /// Loads the weights and the voice on first use; runs on `queue` only. Deferred because creating MLX's Metal
    /// device before llama.cpp has its context makes llama.cpp's context creation fail on the iPhone (ADR-020).
    private func loaded() throws -> (tts: KokoroTTS, style: MLXArray) {
        if let engine { return engine }
        guard let voices = NpyzReader.read(fileFromPath: voicesFile), let style = voices[voice + ".npy"] else {
            throw EarError.notFound("Kokoro voice \(voice) in \(voicesFile.lastPathComponent)")
        }
        let e = (tts: KokoroTTS(modelPath: model, g2p: .misaki), style: style)
        engine = e
        return e
    }

    /// Kokoro renders a piece's audio in one pass, so its memory grows with the piece. Whole sentences of a long
    /// answer took MLX from 310 MB to 1.25 GB on the iPhone, and iOS killed the app; pieces of this length cut the
    /// app's peak from 1.92 GB to 1.61 GB (ADR-020).
    public static let maxPieceLength = 60

    /// One sentence → 16-bit samples at `sampleRate`, rendered piece by piece (`Clauses`). Empty when stopped
    /// before it ran.
    public func render(_ text: String) async throws -> [Int16] {
        try await withCheckedThrowingContinuation { cont in
            queue.async { [self] in
                do {
                    var samples: [Int16] = []
                    for piece in Clauses.split(text, maxLength: Self.maxPieceLength) {
                        if stopped.withLock({ $0 }) { break }
                        let e = try loaded()
                        let (audio, _) = try e.tts.generateAudio(
                            voice: e.style, language: british ? .enGB : .enUS, text: piece)
                        samples += audio.map { Int16(max(-1, min(1, $0)) * 32_767) }
                    }
                    cont.resume(returning: samples)
                } catch { cont.resume(throwing: error) }
            }
        }
    }

    public func speak(sentences: AsyncStream<String>) -> AsyncStream<AudioChunk> {
        stopped.withLock { $0 = false }
        let (out, c) = AsyncStream.makeStream(of: AudioChunk.self, bufferingPolicy: .unbounded)
        let task = Task { [self] in
            for await sentence in sentences {
                if stopped.withLock({ $0 }) { break }
                // a failed render yields nothing; FallbackSpeaker then speaks the sentence with the Apple voice
                do {
                    let pcm = try await render(sentence)
                    if !pcm.isEmpty { c.yield(AudioChunk(samples: pcm, sampleRate: Self.sampleRate)) }
                } catch {
                    Self.log.error("Kokoro render: \(String(describing: error), privacy: .public)")
                }
            }
            c.finish()
        }
        c.onTermination = { _ in task.cancel() }
        return out
    }

    public func stop() { stopped.withLock { $0 = true } }
}
