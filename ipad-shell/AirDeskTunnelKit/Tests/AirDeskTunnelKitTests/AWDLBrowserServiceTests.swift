import Dispatch
import Foundation
import Network
import Testing
@testable import AirDeskTunnelKit

@Suite("AWDLBrowserService Tests")
struct AWDLBrowserServiceTests {
    @Test("Discovers live Bonjour _airdesk._tcp service with TXT metadata and connects via TLS-PSK")
    func discoversBonjourServiceWithTXTAndConnectsViaTLSPSK() async throws {
        let pin = "7391"
        let serviceName = "AirDesk-Test-\(UUID().uuidString.prefix(6))"
        let testServiceType = "_airdesk._tcp"

        // Advertise a real local Bonjour service with the exact mac-awdl-bridge TXT schema
        let serverParams = TLSPSKConfig.makeTLSServerParameters(pin: pin, includePeerToPeer: false)
        let listener = try NWListener(using: serverParams)
        var txt = NWTXTRecord()
        txt["v"] = "1"
        txt["host"] = serviceName
        txt["port"] = "18720"
        txt["tls"] = "psk"
        listener.service = NWListener.Service(
            name: serviceName,
            type: testServiceType,
            domain: nil,
            txtRecord: txt
        )

        let serverQueue = DispatchQueue(label: "test.bonjour.server")
        let listenerReady = AsyncLatch<Void>()
        let serverConnections = LockedBox<[NWConnection]>([])

        listener.stateUpdateHandler = { state in
            if state == .ready {
                listenerReady.resolve(())
            }
        }
        listener.newConnectionHandler = { conn in
            serverConnections.withValue { $0.append(conn) }
            conn.stateUpdateHandler = { state in
                if state == .ready {
                    let hello = MuxHelloPayload(role: "mac", v: 1, port: 18720, name: serviceName)
                    if let payload = try? JSONEncoder().encode(hello),
                       let wire = try? MuxFrame(type: .hello, streamId: 0, payload: payload).encode() {
                        conn.send(content: wire, completion: .contentProcessed { _ in })
                    }
                }
            }
            conn.start(queue: serverQueue)
        }

        defer {
            listener.cancel()
            for c in serverConnections.value { c.cancel() }
        }

        listener.start(queue: serverQueue)
        try await listenerReady.wait(timeout: 5.0)

        // Browse using AWDLBrowserService
        let browser = AWDLBrowserService(serviceType: testServiceType, includePeerToPeer: true)
        defer { browser.stop() }

        let foundMacLatch = AsyncLatch<DiscoveredMac>()
        browser.onMacsChanged = { macs in
            if let match = macs.first(where: { $0.name == serviceName }) {
                foundMacLatch.resolve(match)
            }
        }
        browser.start()

        let discovered = try await foundMacLatch.wait(timeout: 8.0)
        #expect(discovered.name == serviceName)
        #expect(discovered.host == serviceName)
        #expect(discovered.port == 18720)
        #expect(discovered.tlsMode == "psk")
        #expect(discovered.protocolVersion == "1")

        // Dial the discovered Bonjour endpoint using TLS-PSK
        let session = browser.connect(to: discovered, pin: pin)
        defer { session.close() }

        let helloLatch = AsyncLatch<MuxHelloPayload>()
        session.onHello = { hello in
            helloLatch.resolve(hello)
        }
        session.start()

        let hello = try await helloLatch.wait(timeout: 8.0)
        #expect(hello.role == "mac")
        #expect(hello.name == serviceName)
        #expect(hello.port == 18720)
    }
}
