import AirDeskBridgeCore
import CryptoKit
import Foundation
import Testing

@Suite("CLIConfig, TLSPSKConfig & EventEmitter Tests")
struct CLIConfigTests {
    @Test("Derives deterministic 32-byte SHA-256 PSK with whitespace trimming")
    func pskDerivationMatchesSpec() {
        let expected = Data(SHA256.hash(data: Data("airdesk-psk-v1:123456".utf8)))
        let psk1 = TLSPSKConfig.derivePSK(pin: "123456")
        let psk2 = TLSPSKConfig.derivePSK(pin: "  123456\r\n")

        #expect(psk1.count == 32)
        #expect(psk1 == expected)
        #expect(psk2 == expected)
        #expect(TLSPSKConfig.derivePSK(pin: "654321") != expected)
    }

    @Test("Builds Bonjour TXT record without leaking PIN")
    func txtRecordNeverContainsPin() {
        let txt = TLSPSKConfig.makeTXTRecord(serviceName: "Bi-MacBook", targetPort: 18720)
        #expect(txt["v"] == "1")
        #expect(txt["host"] == "Bi-MacBook")
        #expect(txt["port"] == "18720")
        #expect(txt["tls"] == "psk")
        #expect(txt["pin"] == nil)
    }

    @Test("Parses CLI flags, pin file, env fallback, and --no-p2p")
    func parsesFlagsAndPinSources() throws {
        let tempDir = FileManager.default.temporaryDirectory
        let pinFile = tempDir.appendingPathComponent("airdesk-test-pin-\(UUID().uuidString).txt")
        defer { try? FileManager.default.removeItem(at: pinFile) }
        try "  739204\n".write(to: pinFile, atomically: true, encoding: .utf8)

        let fromFile = try CLIConfig.parse(
            arguments: [
                "airdesk-awdl-bridge",
                "--target-port", "19000",
                "--pin-file", pinFile.path,
                "--name", "Studio-Mac",
                "--listen-port=21000",
                "--no-p2p",
            ],
            environment: ["AIRDESK_LAN_PIN": "999999"],
            defaultNameProvider: { "Fallback-Mac" }
        )

        #expect(fromFile.targetPort == 19000)
        #expect(fromFile.pin == "739204")
        #expect(fromFile.serviceName == "Studio-Mac")
        #expect(fromFile.listenPort == 21000)
        #expect(fromFile.includePeerToPeer == false)

        // Env fallback when neither --pin nor --pin-file is provided
        let fromEnv = try CLIConfig.parse(
            arguments: ["airdesk-awdl-bridge"],
            environment: ["AIRDESK_LAN_PIN": " 424242\n"],
            defaultNameProvider: { "Fallback-Mac" }
        )
        #expect(fromEnv.targetPort == 18720)
        #expect(fromEnv.listenPort == 0)
        #expect(fromEnv.pin == "424242")
        #expect(fromEnv.serviceName == "Fallback-Mac")
        #expect(fromEnv.includePeerToPeer == true)

        // Explicit --pin takes priority over env
        let fromArg = try CLIConfig.parse(
            arguments: ["airdesk-awdl-bridge", "--pin", "112233"],
            environment: ["AIRDESK_LAN_PIN": "999999"],
            defaultNameProvider: { "Fallback-Mac" }
        )
        #expect(fromArg.pin == "112233")
    }

    @Test("Rejects missing PIN and invalid ports")
    func rejectsInvalidConfig() {
        #expect(throws: CLIConfigError.missingPin) {
            _ = try CLIConfig.parse(arguments: ["airdesk-awdl-bridge"], environment: [:])
        }
        #expect(throws: CLIConfigError.invalidPort(flag: "--target-port", value: "0")) {
            _ = try CLIConfig.parse(
                arguments: ["airdesk-awdl-bridge", "--target-port", "0", "--pin", "1234"],
                environment: [:]
            )
        }
        #expect(throws: CLIConfigError.invalidPort(flag: "--listen-port", value: "70000")) {
            _ = try CLIConfig.parse(
                arguments: ["airdesk-awdl-bridge", "--listen-port", "70000", "--pin", "1234"],
                environment: [:]
            )
        }
        #expect(throws: CLIConfigError.helpRequested) {
            _ = try CLIConfig.parse(arguments: ["airdesk-awdl-bridge", "--help"], environment: [:])
        }
    }

    @Test("Formats exact JSON event lines including Unicode names")
    func formatsJSONEvents() throws {
        let emitter = JSONEventEmitter(writer: { _ in })

        let listeningLine = try #require(
            emitter.formatJSON(
                for: .listening(port: 54321, service: "_airdesk._tcp", name: "Bi的 MacBook", p2p: true)
            )
        )
        let listeningObj = try #require(
            try JSONSerialization.jsonObject(with: Data(listeningLine.utf8)) as? [String: Any]
        )
        #expect(listeningObj["event"] as? String == "listening")
        #expect(listeningObj["port"] as? Int == 54321)
        #expect(listeningObj["service"] as? String == "_airdesk._tcp")
        #expect(listeningObj["name"] as? String == "Bi的 MacBook")
        #expect(listeningObj["p2p"] as? Bool == true)

        let connLine = try #require(emitter.formatJSON(for: .peerConnected(count: 1)))
        let connObj = try #require(
            try JSONSerialization.jsonObject(with: Data(connLine.utf8)) as? [String: Any]
        )
        #expect(connObj["event"] as? String == "peer_connected")
        #expect(connObj["count"] as? Int == 1)

        let discLine = try #require(emitter.formatJSON(for: .peerDisconnected(count: 0)))
        let discObj = try #require(
            try JSONSerialization.jsonObject(with: Data(discLine.utf8)) as? [String: Any]
        )
        #expect(discObj["event"] as? String == "peer_disconnected")
        #expect(discObj["count"] as? Int == 0)

        let stoppedLine = try #require(emitter.formatJSON(for: .stopped))
        let stoppedObj = try #require(
            try JSONSerialization.jsonObject(with: Data(stoppedLine.utf8)) as? [String: Any]
        )
        #expect(stoppedObj["event"] as? String == "stopped")
    }
}
