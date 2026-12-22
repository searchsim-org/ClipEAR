import Foundation
import Network
import XCTest

@testable import EarCore

/// A stand-in Mac: answers every hello with welcome and logs what each connection receives ("pcm" for audio).
/// `drop()` closes the newest connection, as a Wi-Fi drop would.
final class FakeMac: @unchecked Sendable {
    private let listener: NWListener
    private let lock = NSLock()
    private var connections: [NWConnection] = []
    private var logs: [[String]] = []
    private(set) var port = 0

    init() throws {
        let params = NWParameters.tcp
        params.defaultProtocolStack.applicationProtocols.insert(NWProtocolWebSocket.Options(), at: 0)
        listener = try NWListener(using: params, on: .any)
        let ready = DispatchSemaphore(value: 0)
        listener.stateUpdateHandler = { if case .ready = $0 { ready.signal() } }
        listener.newConnectionHandler = { [unowned self] in accept($0) }
        listener.start(queue: .global())
        guard ready.wait(timeout: .now() + 5) == .success, let p = listener.port?.rawValue else {
            throw XCTSkip("could not listen on localhost")
        }
        port = Int(p)
    }

    deinit { listener.cancel() }

    var log: [[String]] { lock.withLock { logs } }

    func drop() { lock.withLock { connections.last }?.cancel() }

    private func accept(_ c: NWConnection) {
        let i = lock.withLock {
            connections.append(c)
            logs.append([])
            return logs.count - 1
        }
        c.start(queue: .global())
        receive(c, i)
    }

    private func receive(_ c: NWConnection, _ i: Int) {
        c.receiveMessage { [unowned self] data, context, _, error in
            guard error == nil, let data,
                let meta = context?.protocolMetadata(definition: NWProtocolWebSocket.definition)
                    as? NWProtocolWebSocket.Metadata
            else { return }
            var entry = "pcm"
            if meta.opcode == .text, let m = ProtocolCodec.decode(String(decoding: data, as: UTF8.self)) {
                entry = [m["t"], m["session_id"]].compactMap { $0 as? String }.joined(separator: ":")
                if entry == "hello" {
                    let welcome = ProtocolCodec.encode(
                        "welcome", ["server": ["models": ["llm": "fake"]], "session_token": "x"])
                    let text = NWProtocolWebSocket.Metadata(opcode: .text)
                    c.send(
                        content: Data(welcome.utf8),
                        contentContext: NWConnection.ContentContext(identifier: "welcome", metadata: [text]),
                        isComplete: true, completion: .idempotent)
                }
            }
            lock.withLock { logs[i].append(entry) }
            receive(c, i)
        }
    }
}

final class ReconnectTests: XCTestCase {
    /// After a dropped connection the phone sends the same session.start again, ahead of any audio, so the Mac
    /// goes on recording the session. After session.stop the phone no longer sends it.
    func testSessionResumesAfterReconnect() async throws {
        let mac = try FakeMac()
        let client = BridgeClient(
            pairing: PairingInfo(host: "127.0.0.1", port: mac.port, token: "TESTTOKN", fp: "none"),
            egress: EgressGuard(ledger: ConnectionLedger()))
        await client.start()
        await client.startSession(["session_id": "s1", "locale": "en-US", "mode": "ambient"])
        let audio = Task {
            while !Task.isCancelled {
                await client.sendPCM([0, 0])
                try? await Task.sleep(for: .milliseconds(20))
            }
        }
        defer { audio.cancel() }
        func until(_ what: String, _ condition: () -> Bool) async throws {
            let deadline = Date().addingTimeInterval(10)
            while !condition() {
                guard Date() < deadline else {
                    throw EarError.notFound("timed out waiting for \(what); log \(mac.log)")
                }
                try await Task.sleep(for: .milliseconds(50))
            }
        }
        try await until("audio on the first connection") { mac.log.first?.contains("pcm") == true }
        mac.drop()
        try await until("audio after the reconnect") { mac.log.count == 2 && mac.log[1].contains("pcm") }
        await client.stopSession("s1")
        try await until("session.stop") { mac.log[1].contains("session.stop:s1") }
        mac.drop()
        try await until("audio after the second reconnect") { mac.log.count == 3 && mac.log[2].contains("pcm") }
        await client.stop()

        let log = mac.log
        let first = try XCTUnwrap(log[0].firstIndex(of: "session.start:s1"), "\(log[0])")
        XCTAssertLessThan(
            first, try XCTUnwrap(log[0].firstIndex(of: "pcm")), "session started before the Mac connected")
        XCTAssertEqual(Array(log[1].prefix(2)), ["hello", "session.start:s1"], "resumed before any audio")
        XCTAssertFalse(log[2].contains { $0.hasPrefix("session.start") }, "not resumed after session.stop")
    }
}
