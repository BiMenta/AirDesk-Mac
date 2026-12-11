import Dispatch
import Foundation
import Network
import Testing
@testable import AirDeskTunnelKit

@Suite("TLS-PSK Live Handshake Tests")
struct TLSPSKLiveTests {
    @Test("PSK key derivation is deterministic, trimmed, and 32 bytes")
    func pskKeyDerivationDeterministicAndTrimmed() {
        let keyA = TLSPSKConfig.derivePSKKey(pin: "8492")
        let keyB = TLSPSKConfig.derivePSKKey(pin: "  8492 \n")
        let keyC = TLSPSKConfig.derivePSKKey(pin: "8493")

        #expect(keyA.count == 32)
        #expect(keyA == keyB)
        #expect(keyA != keyC)
        #expect(String(data: TLSPSKConfig.pskIdentityData(), encoding: .utf8) == "airdesk-v1")
    }

    @Test("Live TLS-PSK client <-> server handshake succeeds with matching PIN and transfers mux frames")
    func liveTLSPSKHandshakeSucceedsWithMatchingPin() async throws {
        let pin = "8492"
        let serverParams = TLSPSKConfig.makeTLSServerParameters(pin: pin, includePeerToPeer: false)
        let server = try MockMuxServer(mode: .echo, parameters: serverParams)
        defer { server.stop() }

        let port = try server.startSync()

        // Exercises production AWDL parameters (includePeerToPeer = true + TLS 1.2 PSK 0x00A8)
        let browser = AWDLBrowserService()
        let session = browser.connect(
            endpoint: .hostPort(host: .ipv4(.loopback), port: NWEndpoint.Port(rawValue: port)!),
            pin: pin,
            includePeerToPeer: true,
            heartbeatInterval: 5.0
        )
        defer { session.close() }

        let readyLatch = AsyncLatch<Void>()
        let helloLatch = AsyncLatch<MuxHelloPayload>()

        session.onStateChange = { state in
            switch state {
            case .ready:
                readyLatch.resolve(())
            case .closed(let reason):
                readyLatch.fail(NSError(
                    domain: "TLSPSKLiveTests",
                    code: 1,
                    userInfo: [NSLocalizedDescriptionKey: "Session closed before ready: \(reason ?? "unknown")"]
                ))
            case .idle, .connecting:
                break
            }
        }
        session.onHello = { hello in
            if hello.role == "mac" {
                helloLatch.resolve(hello)
            }
        }

        session.start()
        try await readyLatch.wait(timeout: 5.0)
        let hello = try await helloLatch.wait(timeout: 5.0)
        #expect(hello.role == "mac")

        let message = Data("airdesk-tls-psk-live-verified".utf8)
        let echoLatch = AsyncLatch<Data>()
        let echoedBox = LockedBox(Data())

        let maybeStream = session.openStream(
            onData: { chunk in
                let snap: Data? = echoedBox.withValue { buf in
                    buf.append(chunk)
                    return buf.count >= message.count ? buf : nil
                }
                if let snap { echoLatch.resolve(snap) }
            },
            onClose: { _ in }
        )
        let stream = try #require(maybeStream)
        stream.send(message)

        let received = try await echoLatch.wait(timeout: 5.0)
        #expect(received == message)
        stream.close()
    }

    @Test("Live TLS-PSK handshake rejects wrong PIN")
    func liveTLSPSKHandshakeRejectsWrongPin() async throws {
        let serverParams = TLSPSKConfig.makeTLSServerParameters(pin: "8492", includePeerToPeer: false)
        let server = try MockMuxServer(mode: .echo, parameters: serverParams)
        defer { server.stop() }

        let port = try server.startSync()

        let browser = AWDLBrowserService()
        let badSession = browser.connect(
            endpoint: .hostPort(host: .ipv4(.loopback), port: NWEndpoint.Port(rawValue: port)!),
            pin: "0000",
            includePeerToPeer: false,
            heartbeatInterval: 5.0
        )
        defer { badSession.close() }

        let closedLatch = AsyncLatch<String?>()
        let reachedReadyBox = LockedBox(false)

        badSession.onStateChange = { state in
            switch state {
            case .ready:
                reachedReadyBox.withValue { $0 = true }
            case .closed(let reason):
                closedLatch.resolve(reason)
            case .idle, .connecting:
                break
            }
        }

        badSession.start()
        let reason = try await closedLatch.wait(timeout: 5.0)
        let didReachReady = reachedReadyBox.value

        #expect(!didReachReady, "TLS-PSK handshake must never succeed with an incorrect PIN")
        #expect(reason != nil)
    }
}
