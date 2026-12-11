import Dispatch
import Foundation
import Network
import Testing
@testable import AirDeskTunnelKit

@Suite("Loopback Proxy & USB/AWDL Failover Tests")
struct LoopbackProxyAndFailoverTests {
    @Test("LocalLoopbackProxy relays concurrent HTTP and bidirectional WebSocket-style frames")
    func localLoopbackProxyRelaysHTTPAndBidirectionalStream() async throws {
        let muxServer = try MockMuxServer(mode: .httpAndWebSocketEcho(transportTag: "awdl"))
        defer { muxServer.stop() }
        let muxPort = try muxServer.startSync()

        let conn = NWConnection(
            host: .ipv4(.loopback),
            port: NWEndpoint.Port(rawValue: muxPort)!,
            using: .tcp
        )
        let session = MuxClientSession(connection: conn, transportMode: .awdl, heartbeatInterval: 10.0)
        defer { session.close() }

        try await waitForSessionReady(session)

        let proxy = LocalLoopbackProxy(preferredPort: 0)
        defer { proxy.stop() }
        let localPort = try await proxy.start()
        proxy.setActiveSession(session)

        // 1. Real URLSession HTTP GET via LocalLoopbackProxy
        let url = URL(string: "http://127.0.0.1:\(localPort)/api/health")!
        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:]
        let urlSession = URLSession(configuration: config)
        defer { urlSession.invalidateAndCancel() }

        let (data, response) = try await urlSession.data(from: url)
        let httpResp = try #require(response as? HTTPURLResponse)
        #expect(httpResp.statusCode == 200)
        #expect(httpResp.value(forHTTPHeaderField: "X-Transport") == "awdl")
        #expect(String(data: data, encoding: .utf8) == #"{"ok":true,"transport":"awdl"}"#)

        // 2. Multiple concurrent HTTP requests simultaneously
        try await withThrowingTaskGroup(of: String.self) { group in
            for idx in 0..<6 {
                group.addTask {
                    let reqURL = URL(string: "http://127.0.0.1:\(localPort)/api/item/\(idx)")!
                    let (body, resp) = try await urlSession.data(from: reqURL)
                    let http = try #require(resp as? HTTPURLResponse)
                    #expect(http.statusCode == 200)
                    return String(data: body, encoding: .utf8) ?? ""
                }
            }
            var responses: [String] = []
            for try await body in group {
                responses.append(body)
            }
            #expect(responses.count == 6)
        }

        // 3. Bidirectional WebSocket-style full-duplex frames over persistent TCP stream
        let wsConn = NWConnection(
            host: .ipv4(.loopback),
            port: NWEndpoint.Port(rawValue: localPort)!,
            using: .tcp
        )
        defer { wsConn.cancel() }

        let wsQueue = DispatchQueue(label: "test.ws.stream")
        let wsReady = AsyncLatch<Void>()
        wsConn.stateUpdateHandler = { state in
            if state == .ready { wsReady.resolve(()) }
        }
        wsConn.start(queue: wsQueue)
        try await wsReady.wait(timeout: 5.0)

        let upgradeReq = "GET /ws HTTP/1.1\r\nHost: 127.0.0.1:\(localPort)\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
        try await sendAll(on: wsConn, data: Data(upgradeReq.utf8))
        let handshakeReply = try await receiveAtLeast(on: wsConn, minBytes: 12)
        #expect(String(data: handshakeReply, encoding: .utf8)?.contains("101 Switching Protocols") == true)

        for frameIndex in 1...3 {
            let msg = Data("ws-frame-\(frameIndex):payload-ok\n".utf8)
            try await sendAll(on: wsConn, data: msg)
            let echoed = try await receiveExact(on: wsConn, count: msg.count)
            #expect(echoed == msg)
        }
    }

    @Test("USB priority upgrades over AWDL and automatically fails back to AWDL on unplug")
    func usbPriorityUpgradeAndFailoverToAWDL() async throws {
        let pin = "4242"

        // Start AWDL TLS-PSK server tagged "awdl"
        let awdlServer = try MockMuxServer(
            mode: .httpAndWebSocketEcho(transportTag: "awdl"),
            parameters: TLSPSKConfig.makeTLSServerParameters(pin: pin, includePeerToPeer: false)
        )
        defer { awdlServer.stop() }
        let awdlPort = try awdlServer.startSync()

        // Start LocalLoopbackProxy + USBListenerService (ephemeral loopback port for test)
        let proxy = LocalLoopbackProxy(preferredPort: 0)
        defer { proxy.stop() }
        let localPort = try await proxy.start()

        let usbListener = USBListenerService(port: 0, heartbeatInterval: 10.0)
        defer { usbListener.stop() }
        let usbPort = try await usbListener.start()

        // Connect AWDL session first
        let browser = AWDLBrowserService()
        let awdlSession = browser.connect(
            endpoint: .hostPort(host: .ipv4(.loopback), port: NWEndpoint.Port(rawValue: awdlPort)!),
            pin: pin,
            includePeerToPeer: false
        )
        defer { awdlSession.close() }
        try await waitForSessionReady(awdlSession)
        proxy.setActiveSession(awdlSession)

        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:]
        let urlSession = URLSession(configuration: config)
        defer { urlSession.invalidateAndCancel() }
        let healthURL = URL(string: "http://127.0.0.1:\(localPort)/api/health")!

        // Step 1: Verify traffic routes over AWDL
        let (_, resp1) = try await urlSession.data(from: healthURL)
        #expect((resp1 as? HTTPURLResponse)?.value(forHTTPHeaderField: "X-Transport") == "awdl")
        #expect(proxy.activeTransportMode == .awdl)

        // Step 2: Simulate Mac ios_usb_manager.py plugging in via usbmuxd -> connecting to iPad USB listener
        let usbConnectedLatch = AsyncLatch<MuxClientSession>()
        let usbDisconnectedLatch = AsyncLatch<Void>()

        usbListener.onSessionConnected = { usbSession in
            proxy.setActiveSession(usbSession, closeExistingConnections: true)
            usbConnectedLatch.resolve(usbSession)
        }
        usbListener.onSessionDisconnected = { _, _ in
            proxy.setActiveSession(awdlSession, closeExistingConnections: true)
            usbDisconnectedLatch.resolve(())
        }

        let mockMacUSBDialer = MockMacUSBDialer(transportTag: "usb")
        defer { mockMacUSBDialer.stop() }
        mockMacUSBDialer.connect(toPort: usbPort)

        let usbSession = try await usbConnectedLatch.wait(timeout: 5.0)
        #expect(usbSession.transportMode == .usb)
        #expect(proxy.activeTransportMode == .usb)

        // Verify traffic now routes over USB
        let (_, resp2) = try await urlSession.data(from: healthURL)
        #expect((resp2 as? HTTPURLResponse)?.value(forHTTPHeaderField: "X-Transport") == "usb")

        // Step 3: Unplug USB cable -> automatic failover to AWDL
        mockMacUSBDialer.stop()
        try await usbDisconnectedLatch.wait(timeout: 5.0)
        #expect(proxy.activeTransportMode == .awdl)

        let (_, resp3) = try await urlSession.data(from: healthURL)
        #expect((resp3 as? HTTPURLResponse)?.value(forHTTPHeaderField: "X-Transport") == "awdl")
    }

    @Test("LocalLoopbackProxy falls back to ephemeral port when preferred port is busy")
    func localLoopbackProxyFallbackWhenBusy() async throws {
        let first = LocalLoopbackProxy(preferredPort: 0)
        defer { first.stop() }
        let busyPort = try await first.start()

        let second = LocalLoopbackProxy(preferredPort: busyPort)
        defer { second.stop() }
        let fallbackPort = try await second.start()

        #expect(fallbackPort > 0)
        #expect(fallbackPort != busyPort)
    }

    // MARK: - Helpers

    private func waitForSessionReady(_ session: MuxClientSession) async throws {
        let latch = AsyncLatch<Void>()
        session.onStateChange = { state in
            switch state {
            case .ready:
                latch.resolve(())
            case .closed(let reason):
                latch.fail(NSError(
                    domain: "LoopbackProxyAndFailoverTests",
                    code: 1,
                    userInfo: [NSLocalizedDescriptionKey: reason ?? "closed"]
                ))
            case .idle, .connecting:
                break
            }
        }
        session.start()
        try await latch.wait(timeout: 5.0)
    }

    private func sendAll(on connection: NWConnection, data: Data) async throws {
        try await withCheckedThrowingContinuation { (cont: CheckedContinuation<Void, Error>) in
            connection.send(content: data, completion: .contentProcessed { error in
                if let error {
                    cont.resume(throwing: error)
                } else {
                    cont.resume()
                }
            })
        }
    }

    private func receiveAtLeast(on connection: NWConnection, minBytes: Int) async throws -> Data {
        try await withCheckedThrowingContinuation { (cont: CheckedContinuation<Data, Error>) in
            connection.receive(minimumIncompleteLength: minBytes, maximumLength: 65_536) { data, _, _, error in
                if let error {
                    cont.resume(throwing: error)
                } else {
                    cont.resume(returning: data ?? Data())
                }
            }
        }
    }

    private func receiveExact(on connection: NWConnection, count: Int) async throws -> Data {
        var collected = Data()
        while collected.count < count {
            let chunk = try await receiveAtLeast(on: connection, minBytes: 1)
            if chunk.isEmpty { break }
            collected.append(chunk)
        }
        return collected
    }
}
