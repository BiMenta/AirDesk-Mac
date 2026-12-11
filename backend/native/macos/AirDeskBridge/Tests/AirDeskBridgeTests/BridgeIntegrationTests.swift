import AirDeskBridgeCore
import Foundation
@preconcurrency import Network
import Testing

// MARK: - Test Helpers

/// Thread-safe event recorder with blocking wait helper for deterministic async tests.
private final class EventRecorder: @unchecked Sendable {
    private let lock = NSLock()
    private var events: [BridgeEvent] = []
    private var waiters: [(predicate: (BridgeEvent) -> Bool, sem: DispatchSemaphore)] = []

    func record(_ event: BridgeEvent) {
        lock.lock()
        events.append(event)
        var remaining: [(predicate: (BridgeEvent) -> Bool, sem: DispatchSemaphore)] = []
        for waiter in waiters {
            if waiter.predicate(event) {
                waiter.sem.signal()
            } else {
                remaining.append(waiter)
            }
        }
        waiters = remaining
        lock.unlock()
    }

    func snapshot() -> [BridgeEvent] {
        lock.lock()
        defer { lock.unlock() }
        return events
    }

    @discardableResult
    func waitFor(
        timeout: TimeInterval = 5.0,
        matching predicate: @escaping (BridgeEvent) -> Bool
    ) -> BridgeEvent? {
        let sem = DispatchSemaphore(value: 0)
        lock.lock()
        if let existing = events.first(where: predicate) {
            lock.unlock()
            return existing
        }
        waiters.append((predicate, sem))
        lock.unlock()

        let result = sem.wait(timeout: .now() + timeout)
        guard result == .success else { return nil }
        lock.lock()
        defer { lock.unlock() }
        return events.last(where: predicate)
    }
}

/// Minimal local mock TCP server simulating AirDesk's HTTP API + persistent bidirectional WebSocket stream.
private final class MockLocalBackendServer: @unchecked Sendable {
    let queue = DispatchQueue(label: "test.mock.backend")
    let listener: NWListener
    private let lock = NSLock()
    private var activeConnections: [ObjectIdentifier: NWConnection] = [:]
    private var connectionCountWaiters: [(target: Int, sem: DispatchSemaphore)] = []

    let largePayload: Data

    init() throws {
        let params = NWParameters.tcp
        params.allowLocalEndpointReuse = true
        self.listener = try NWListener(using: params, on: .any)
        self.largePayload = Data((0..<180_000).map { UInt8(65 + ($0 % 26)) }) // 180 KiB ASCII
    }

    var activeConnectionCount: Int {
        lock.lock()
        defer { lock.unlock() }
        return activeConnections.count
    }

    func start() throws -> UInt16 {
        let readySem = DispatchSemaphore(value: 0)
        let portBox = LockedBox<UInt16?>(nil)

        listener.stateUpdateHandler = { [weak self] state in
            if case .ready = state {
                portBox.set(self?.listener.port?.rawValue)
                readySem.signal()
            } else if case .failed = state {
                readySem.signal()
            }
        }
        listener.newConnectionHandler = { [weak self] conn in
            self?.handleConnection(conn)
        }
        listener.start(queue: queue)

        guard readySem.wait(timeout: .now() + 5) == .success, let port = portBox.get() else {
            throw NSError(domain: "MockBackend", code: 1, userInfo: [NSLocalizedDescriptionKey: "Failed to start mock backend"])
        }
        return port
    }

    func stop() {
        listener.cancel()
        lock.lock()
        let conns = Array(activeConnections.values)
        activeConnections.removeAll()
        lock.unlock()
        for c in conns {
            c.cancel()
        }
    }

    func waitForActiveConnectionCount(_ target: Int, timeout: TimeInterval = 5.0) -> Bool {
        let sem = DispatchSemaphore(value: 0)
        lock.lock()
        if activeConnections.count == target {
            lock.unlock()
            return true
        }
        connectionCountWaiters.append((target, sem))
        lock.unlock()
        return sem.wait(timeout: .now() + timeout) == .success
    }

    private func registerConnection(_ conn: NWConnection) {
        lock.lock()
        activeConnections[ObjectIdentifier(conn)] = conn
        notifyCountWaitersLocked()
        lock.unlock()
    }

    private func unregisterConnection(_ conn: NWConnection) {
        lock.lock()
        let existed = activeConnections.removeValue(forKey: ObjectIdentifier(conn)) != nil
        if existed {
            notifyCountWaitersLocked()
        }
        lock.unlock()
    }

    private func notifyCountWaitersLocked() {
        let current = activeConnections.count
        var remaining: [(target: Int, sem: DispatchSemaphore)] = []
        for w in connectionCountWaiters {
            if w.target == current {
                w.sem.signal()
            } else {
                remaining.append(w)
            }
        }
        connectionCountWaiters = remaining
    }

    private func handleConnection(_ conn: NWConnection) {
        registerConnection(conn)

        conn.stateUpdateHandler = { [weak self] state in
            if case .failed = state {
                self?.unregisterConnection(conn)
                conn.cancel()
            } else if case .cancelled = state {
                self?.unregisterConnection(conn)
            }
        }

        conn.start(queue: queue)
        readInitialRequest(conn: conn, buffer: Data())
    }

    private func readInitialRequest(conn: NWConnection, buffer: Data) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 16_384) { [weak self] data, _, isComplete, error in
            guard let self else { return }
            var acc = buffer
            if let data {
                acc.append(data)
            }

            let delimiter = Data("\r\n\r\n".utf8)
            if let range = acc.range(of: delimiter) {
                let headerText = String(data: acc[..<range.lowerBound], encoding: .utf8) ?? ""
                let firstLine = headerText.components(separatedBy: "\r\n").first ?? ""
                let remainder = Data(acc[range.upperBound...])

                if firstLine.hasPrefix("GET /ws ") {
                    let upgrade = Data("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n".utf8)
                    conn.send(content: upgrade, completion: .contentProcessed { [weak self] _ in
                        guard let self else { return }
                        if !remainder.isEmpty {
                            let echoed = Data("ECHO:".utf8) + remainder
                            conn.send(content: echoed, completion: .contentProcessed { _ in })
                        }
                        self.echoLoop(conn: conn)
                    })
                    return
                } else if firstLine.hasPrefix("GET /api/large ") {
                    let body = self.largePayload
                    let header = "HTTP/1.1 200 OK\r\nContent-Length: \(body.count)\r\nConnection: close\r\n\r\n"
                    let response = Data(header.utf8) + body
                    conn.send(content: response, contentContext: .finalMessage, isComplete: true, completion: .contentProcessed { [weak self] _ in
                        self?.unregisterConnection(conn)
                        conn.cancel()
                    })
                    return
                } else if firstLine.hasPrefix("GET /api/ping/") {
                    let path = firstLine.split(separator: " ").dropFirst().first.map(String.init) ?? "/api/ping/0"
                    let body = Data("PONG:\(path)".utf8)
                    let header = "HTTP/1.1 200 OK\r\nContent-Length: \(body.count)\r\nConnection: close\r\n\r\n"
                    let response = Data(header.utf8) + body
                    conn.send(content: response, contentContext: .finalMessage, isComplete: true, completion: .contentProcessed { [weak self] _ in
                        self?.unregisterConnection(conn)
                        conn.cancel()
                    })
                    return
                } else {
                    let body = Data("NOT_FOUND".utf8)
                    let header = "HTTP/1.1 404 Not Found\r\nContent-Length: \(body.count)\r\nConnection: close\r\n\r\n"
                    conn.send(content: Data(header.utf8) + body, contentContext: .finalMessage, isComplete: true, completion: .contentProcessed { [weak self] _ in
                        self?.unregisterConnection(conn)
                        conn.cancel()
                    })
                    return
                }
            }

            if isComplete || error != nil {
                self.unregisterConnection(conn)
                conn.cancel()
                return
            }

            self.readInitialRequest(conn: conn, buffer: acc)
        }
    }

    private func echoLoop(conn: NWConnection) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [weak self] data, _, isComplete, error in
            guard let self else { return }
            if let data, !data.isEmpty {
                let echoed = Data("ECHO:".utf8) + data
                conn.send(content: echoed, completion: .contentProcessed { [weak self] sendErr in
                    if sendErr != nil {
                        self?.unregisterConnection(conn)
                        conn.cancel()
                    }
                })
            }
            if isComplete || error != nil {
                self.unregisterConnection(conn)
                conn.cancel()
                return
            }
            self.echoLoop(conn: conn)
        }
    }
}

private final class LockedBox<T>: @unchecked Sendable {
    private let lock = NSLock()
    private var value: T

    init(_ value: T) {
        self.value = value
    }

    func get() -> T {
        lock.lock()
        defer { lock.unlock() }
        return value
    }

    func set(_ newValue: T) {
        lock.lock()
        value = newValue
        lock.unlock()
    }

    func mutate(_ body: (inout T) -> Void) {
        lock.lock()
        body(&value)
        lock.unlock()
    }
}

/// TLS-PSK Mux test client speaking the exact iPad wire protocol.
private final class MuxTestClient: @unchecked Sendable {
    enum ConnectResult: Sendable {
        case connected
        case failed(String)
    }

    private let connection: NWConnection
    private let queue = DispatchQueue(label: "test.mux.client")
    private let lock = NSLock()
    private var decoder = MuxFrameDecoder()
    private var receivedFrames: [MuxFrame] = []
    private var frameWaiters: [(predicate: (MuxFrame) -> Bool, sem: DispatchSemaphore)] = []

    init(endpoint: NWEndpoint, pin: String, includePeerToPeer: Bool = true) {
        let params = TLSPSKConfig.makeTLSParameters(pin: pin, includePeerToPeer: includePeerToPeer)
        self.connection = NWConnection(to: endpoint, using: params)
    }

    convenience init(port: UInt16, pin: String, includePeerToPeer: Bool = true) {
        let endpoint = NWEndpoint.hostPort(
            host: .ipv4(.loopback),
            port: NWEndpoint.Port(rawValue: port)!
        )
        self.init(endpoint: endpoint, pin: pin, includePeerToPeer: includePeerToPeer)
    }

    func connect(timeout: TimeInterval = 5.0) -> ConnectResult {
        let sem = DispatchSemaphore(value: 0)
        let resultBox = LockedBox<ConnectResult?>(nil)

        connection.stateUpdateHandler = { [weak self] state in
            guard let self else { return }
            switch state {
            case .ready:
                if resultBox.get() == nil {
                    resultBox.set(.connected)
                    self.receiveLoop()
                    sem.signal()
                }
            case .waiting(let error):
                if resultBox.get() == nil {
                    resultBox.set(.failed("waiting(\(error))"))
                    self.connection.cancel()
                    sem.signal()
                }
            case .failed(let error):
                if resultBox.get() == nil {
                    resultBox.set(.failed("failed(\(error))"))
                    self.connection.cancel()
                    sem.signal()
                }
            default:
                break
            }
        }
        connection.start(queue: queue)

        guard sem.wait(timeout: .now() + timeout) == .success, let res = resultBox.get() else {
            connection.cancel()
            return .failed("timeout")
        }
        return res
    }

    func send(_ frame: MuxFrame) throws {
        let encoded = try frame.encode()
        let sem = DispatchSemaphore(value: 0)
        let errBox = LockedBox<NWError?>(nil)
        connection.send(content: encoded, completion: .contentProcessed { error in
            errBox.set(error)
            sem.signal()
        })
        _ = sem.wait(timeout: .now() + 5)
        if let err = errBox.get() {
            throw err
        }
    }

    func waitForFrame(
        timeout: TimeInterval = 5.0,
        matching predicate: @escaping (MuxFrame) -> Bool
    ) -> MuxFrame? {
        let sem = DispatchSemaphore(value: 0)
        lock.lock()
        if let idx = receivedFrames.firstIndex(where: predicate) {
            let found = receivedFrames.remove(at: idx)
            lock.unlock()
            return found
        }
        frameWaiters.append((predicate, sem))
        lock.unlock()

        guard sem.wait(timeout: .now() + timeout) == .success else { return nil }
        lock.lock()
        defer { lock.unlock() }
        if let idx = receivedFrames.firstIndex(where: predicate) {
            return receivedFrames.remove(at: idx)
        }
        return nil
    }

    func collectStreamUntilClose(streamId: UInt32, timeout: TimeInterval = 8.0) -> Data? {
        var collected = Data()
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            let remaining = max(0.05, deadline.timeIntervalSinceNow)
            guard let frame = waitForFrame(timeout: remaining, matching: {
                $0.streamId == streamId && ($0.type == .data || $0.type == .close || $0.type == .openErr)
            }) else {
                return nil
            }
            switch frame.type {
            case .data:
                collected.append(frame.payload)
            case .close:
                return collected
            case .openErr:
                return nil
            default:
                break
            }
        }
        return nil
    }

    func close() {
        connection.cancel()
    }

    private func receiveLoop() {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [weak self] data, _, isComplete, error in
            guard let self else { return }
            if let data, !data.isEmpty {
                self.lock.lock()
                let decoded = (try? self.decoder.decode(data)) ?? []
                if !decoded.isEmpty {
                    self.receivedFrames.append(contentsOf: decoded)
                    var remainingWaiters: [(predicate: (MuxFrame) -> Bool, sem: DispatchSemaphore)] = []
                    for waiter in self.frameWaiters {
                        if self.receivedFrames.contains(where: waiter.predicate) {
                            waiter.sem.signal()
                        } else {
                            remainingWaiters.append(waiter)
                        }
                    }
                    self.frameWaiters = remainingWaiters
                }
                self.lock.unlock()
            }
            if isComplete || error != nil {
                return
            }
            self.receiveLoop()
        }
    }
}

// MARK: - Live Integration Tests

@Suite("Live TLS-PSK & Multiplexed Bridge Integration Tests", .serialized)
struct BridgeIntegrationTests {
    @Test("Live TLS-PSK handshake succeeds with matching PIN and rejects mismatched PIN")
    func liveTLSPSKHandshakeMatchAndMismatch() throws {
        let events = EventRecorder()
        let config = BridgeServerConfiguration(
            targetPort: 18720,
            pin: "482910",
            serviceName: "AirDesk-Test-TLS",
            listenPort: 0,
            includePeerToPeer: true,
            advertiseBonjour: false
        )
        let server = BridgeServer(configuration: config) { events.record($0) }
        try server.start()
        defer { server.stop() }

        let listeningEvent = events.waitFor {
            if case .listening = $0 { return true }
            return false
        }
        guard case .listening(let port, let service, let name, let p2p) = listeningEvent else {
            Issue.record("Did not receive listening event")
            return
        }
        #expect(port > 0)
        #expect(service == "_airdesk._tcp")
        #expect(name == "AirDesk-Test-TLS")
        #expect(p2p == true)

        // 1. Wrong PIN MUST fail TLS-PSK handshake and NOT count as a connected peer
        let badClient = MuxTestClient(port: port, pin: "000000", includePeerToPeer: true)
        let badResult = badClient.connect(timeout: 5.0)
        switch badResult {
        case .connected:
            badClient.close()
            Issue.record("Wrong PIN unexpectedly completed TLS-PSK handshake!")
        case .failed(let reason):
            #expect(reason.contains("-9820") || reason.lowercased().contains("mac") || !reason.isEmpty)
        }
        #expect(server.connectedPeerCount == 0)

        // 2. Matching PIN MUST succeed, deliver HELLO, reply PONG, and track peer count
        let goodClient = MuxTestClient(port: port, pin: "482910", includePeerToPeer: true)
        defer { goodClient.close() }
        let goodResult = goodClient.connect(timeout: 5.0)
        guard case .connected = goodResult else {
            Issue.record("Valid PIN failed TLS-PSK handshake: \(goodResult)")
            return
        }

        let connectedEvt = events.waitFor { $0 == .peerConnected(count: 1) }
        #expect(connectedEvt == .peerConnected(count: 1))
        #expect(server.connectedPeerCount == 1)

        // Verify HELLO metadata frame from Mac bridge
        let hello = try #require(goodClient.waitForFrame { $0.type == .hello && $0.streamId == 0 })
        let helloJSON = try #require(
            try JSONSerialization.jsonObject(with: hello.payload) as? [String: Any]
        )
        #expect(helloJSON["role"] as? String == "mac")
        #expect(helloJSON["v"] as? Int == 1)
        #expect(helloJSON["port"] as? Int == 18720)

        // Verify PING -> PONG echo
        let pingPayload = Data("heartbeat-2026".utf8)
        try goodClient.send(MuxFrame(type: .ping, streamId: 0, payload: pingPayload))
        let pong = try #require(goodClient.waitForFrame { $0.type == .pong && $0.streamId == 0 })
        #expect(pong.payload == pingPayload)

        // Disconnect client and confirm peer_disconnected(count: 0)
        goodClient.close()
        let disconnectedEvt = events.waitFor { $0 == .peerDisconnected(count: 0) }
        #expect(disconnectedEvt == .peerDisconnected(count: 0))
        #expect(server.connectedPeerCount == 0)
    }

    @Test("Multiplexes concurrent HTTP fetches + 180KiB download + bidirectional WebSocket echo over one TLS-PSK link")
    func liveMultiplexedHTTPAndBidirectionalWebSocket() throws {
        let backend = try MockLocalBackendServer()
        let backendPort = try backend.start()
        defer { backend.stop() }

        let events = EventRecorder()
        let server = BridgeServer(
            configuration: BridgeServerConfiguration(
                targetPort: backendPort,
                pin: "918273",
                serviceName: "AirDesk-Test-Mux",
                listenPort: 0,
                includePeerToPeer: true,
                advertiseBonjour: false
            ),
            onEvent: { events.record($0) }
        )
        try server.start()
        defer { server.stop() }

        guard case .listening(let listenPort, _, _, _) = events.waitFor(matching: {
            if case .listening = $0 { return true }
            return false
        }) else {
            Issue.record("Bridge listener did not become ready")
            return
        }

        let client = MuxTestClient(port: listenPort, pin: "918273", includePeerToPeer: true)
        defer { client.close() }
        guard case .connected = client.connect() else {
            Issue.record("TLS-PSK client failed to connect")
            return
        }
        _ = try #require(client.waitForFrame { $0.type == .hello })

        // 1. Open persistent WebSocket-style bidirectional stream (streamId = 1)
        let wsStreamId: UInt32 = 1
        try client.send(MuxFrame(type: .open, streamId: wsStreamId))
        try client.send(
            MuxFrame(
                type: .data,
                streamId: wsStreamId,
                payload: Data("GET /ws HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\n\r\n".utf8)
            )
        )
        let upgradeFrame = try #require(client.waitForFrame { $0.streamId == wsStreamId && $0.type == .data })
        let upgradeText = String(data: upgradeFrame.payload, encoding: .utf8) ?? ""
        #expect(upgradeText.contains("101 Switching Protocols"))

        // 2. Launch 5 concurrent small HTTP streams + 1 large 180 KiB HTTP stream simultaneously
        //    while exchanging bidirectional messages on the persistent WS stream!
        let httpGroup = DispatchGroup()
        let httpResultsBox = LockedBox<[UInt32: Data]>([:])

        // Open streams 2..6 (small HTTP) and stream 7 (180 KiB large HTTP)
        for streamId: UInt32 in 2...6 {
            try client.send(MuxFrame(type: .open, streamId: streamId))
            let req = "GET /api/ping/\(streamId) HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
            try client.send(MuxFrame(type: .data, streamId: streamId, payload: Data(req.utf8)))
        }
        let largeStreamId: UInt32 = 7
        try client.send(MuxFrame(type: .open, streamId: largeStreamId))
        try client.send(
            MuxFrame(
                type: .data,
                streamId: largeStreamId,
                payload: Data("GET /api/large HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".utf8)
            )
        )

        for streamId: UInt32 in 2...7 {
            httpGroup.enter()
            DispatchQueue.global().async {
                if let resp = client.collectStreamUntilClose(streamId: streamId, timeout: 8.0) {
                    httpResultsBox.mutate { $0[streamId] = resp }
                }
                httpGroup.leave()
            }
        }

        // Simultaneously push 5 bidirectional WS messages on stream 1 and a control PING on stream 0
        for seq in 1...5 {
            let msg = "telemetry-frame-\(seq)"
            try client.send(MuxFrame(type: .data, streamId: wsStreamId, payload: Data(msg.utf8)))
            let echo = try #require(client.waitForFrame { $0.streamId == wsStreamId && $0.type == .data })
            #expect(String(data: echo.payload, encoding: .utf8) == "ECHO:\(msg)")
        }

        try client.send(MuxFrame(type: .ping, streamId: 0, payload: Data("mid-flight".utf8)))
        let pong = try #require(client.waitForFrame { $0.type == .pong && $0.streamId == 0 })
        #expect(pong.payload == Data("mid-flight".utf8))

        #expect(httpGroup.wait(timeout: .now() + 8.0) == .success)

        let httpResults = httpResultsBox.get()

        // Verify all 5 small HTTP responses
        for streamId: UInt32 in 2...6 {
            let raw = try #require(httpResults[streamId])
            let text = String(data: raw, encoding: .utf8) ?? ""
            #expect(text.contains("HTTP/1.1 200 OK"))
            #expect(text.hasSuffix("PONG:/api/ping/\(streamId)"))
        }

        // Verify 180 KiB large download arrived completely intact across multiple 64 KiB DATA chunks
        let largeRaw = try #require(httpResults[largeStreamId])
        let sep = Data("\r\n\r\n".utf8)
        let sepRange = try #require(largeRaw.range(of: sep))
        let largeBody = Data(largeRaw[sepRange.upperBound...])
        #expect(largeBody == backend.largePayload)

        // Close persistent WS stream and confirm backend connection closes cleanly
        try client.send(MuxFrame(type: .close, streamId: wsStreamId))
        #expect(backend.waitForActiveConnectionCount(0, timeout: 5.0))
    }

    @Test("Cleans up all upstream loopback streams when peer disconnects abruptly")
    func peerDisconnectCleansUpUpstreams() throws {
        let backend = try MockLocalBackendServer()
        let backendPort = try backend.start()
        defer { backend.stop() }

        let events = EventRecorder()
        let server = BridgeServer(
            configuration: BridgeServerConfiguration(
                targetPort: backendPort,
                pin: "554433",
                serviceName: "AirDesk-Test-Cleanup",
                listenPort: 0,
                includePeerToPeer: true,
                advertiseBonjour: false
            ),
            onEvent: { events.record($0) }
        )
        try server.start()
        defer { server.stop() }

        guard case .listening(let listenPort, _, _, _) = events.waitFor(matching: {
            if case .listening = $0 { return true }
            return false
        }) else {
            Issue.record("Bridge did not start")
            return
        }

        let client = MuxTestClient(port: listenPort, pin: "554433", includePeerToPeer: true)
        guard case .connected = client.connect() else {
            Issue.record("Client failed to connect")
            return
        }
        _ = try #require(client.waitForFrame { $0.type == .hello })

        // Open 3 persistent WS streams
        for streamId: UInt32 in 10...12 {
            try client.send(MuxFrame(type: .open, streamId: streamId))
            try client.send(
                MuxFrame(
                    type: .data,
                    streamId: streamId,
                    payload: Data("GET /ws HTTP/1.1\r\nUpgrade: websocket\r\n\r\n".utf8)
                )
            )
            _ = try #require(client.waitForFrame { $0.streamId == streamId && $0.type == .data })
        }

        #expect(backend.waitForActiveConnectionCount(3, timeout: 5.0))
        #expect(server.totalActiveStreamCount == 3)

        // Abruptly sever the TLS-PSK peer link
        client.close()

        #expect(events.waitFor(matching: { $0 == .peerDisconnected(count: 0) }) != nil)
        #expect(backend.waitForActiveConnectionCount(0, timeout: 5.0))
        #expect(server.totalActiveStreamCount == 0)
    }

    @Test("Returns OPEN_ERR when loopback target port refuses connection without killing session")
    func returnsOpenErrorOnRefusedUpstream() throws {
        // Reserve an ephemeral TCP port and immediately close it so 127.0.0.1:<unusedPort> refuses connections.
        let tempListener = try NWListener(using: .tcp, on: .any)
        let readySem = DispatchSemaphore(value: 0)
        let portBox = LockedBox<UInt16?>(nil)
        tempListener.stateUpdateHandler = { state in
            if case .ready = state {
                portBox.set(tempListener.port?.rawValue)
                readySem.signal()
            }
        }
        tempListener.newConnectionHandler = { $0.cancel() }
        tempListener.start(queue: DispatchQueue(label: "test.unused.port"))
        #expect(readySem.wait(timeout: .now() + 3) == .success)
        let unusedPort = try #require(portBox.get())
        tempListener.cancel()

        let events = EventRecorder()
        let server = BridgeServer(
            configuration: BridgeServerConfiguration(
                targetPort: unusedPort,
                pin: "667788",
                serviceName: "AirDesk-Test-OpenErr",
                listenPort: 0,
                includePeerToPeer: true,
                advertiseBonjour: false
            ),
            onEvent: { events.record($0) }
        )
        try server.start()
        defer { server.stop() }

        guard case .listening(let listenPort, _, _, _) = events.waitFor(matching: {
            if case .listening = $0 { return true }
            return false
        }) else {
            Issue.record("Bridge did not start")
            return
        }

        let client = MuxTestClient(port: listenPort, pin: "667788", includePeerToPeer: true)
        defer { client.close() }
        guard case .connected = client.connect() else {
            Issue.record("Client failed to connect")
            return
        }
        _ = try #require(client.waitForFrame { $0.type == .hello })

        try client.send(MuxFrame(type: .open, streamId: 99))
        let errFrame = try #require(client.waitForFrame { $0.type == .openErr && $0.streamId == 99 })
        #expect(!errFrame.payload.isEmpty)

        // Session must remain healthy after an individual stream OPEN_ERR
        try client.send(MuxFrame(type: .ping, streamId: 0, payload: Data("still-alive".utf8)))
        let pong = try #require(client.waitForFrame { $0.type == .pong && $0.streamId == 0 })
        #expect(pong.payload == Data("still-alive".utf8))
    }

    @Test("Advertises _airdesk._tcp over Bonjour/AWDL with valid TXT record and accepts resolved TLS-PSK client")
    func liveBonjourAdvertisementAndDiscovery() throws {
        let uniqueName = "AirDesk-Test-\(UUID().uuidString.prefix(8))"
        let pin = "314159"
        let events = EventRecorder()
        let server = BridgeServer(
            configuration: BridgeServerConfiguration(
                targetPort: 18720,
                pin: pin,
                serviceName: uniqueName,
                listenPort: 0,
                includePeerToPeer: true,
                advertiseBonjour: true
            ),
            onEvent: { events.record($0) }
        )
        try server.start()
        defer { server.stop() }

        guard case .listening = events.waitFor(matching: {
            if case .listening = $0 { return true }
            return false
        }) else {
            Issue.record("Bridge did not reach listening state")
            return
        }

        let browserParams = NWParameters()
        browserParams.includePeerToPeer = true
        let descriptor = NWBrowser.Descriptor.bonjourWithTXTRecord(
            type: TLSPSKConfig.serviceType,
            domain: nil
        )
        let browser = NWBrowser(for: descriptor, using: browserParams)
        let foundSem = DispatchSemaphore(value: 0)
        let foundEndpointBox = LockedBox<NWEndpoint?>(nil)
        let foundTXTBox = LockedBox<NWTXTRecord?>(nil)

        browser.browseResultsChangedHandler = { results, _ in
            for result in results {
                if case .service(let name, let type, _, _) = result.endpoint,
                   name == uniqueName,
                   type == TLSPSKConfig.serviceType
                {
                    if case .bonjour(let txt) = result.metadata {
                        foundTXTBox.set(txt)
                    }
                    foundEndpointBox.set(result.endpoint)
                    foundSem.signal()
                    break
                }
            }
        }
        browser.start(queue: DispatchQueue(label: "test.bonjour.browser"))
        defer { browser.cancel() }

        #expect(foundSem.wait(timeout: .now() + 8.0) == .success)
        let discoveredEndpoint = try #require(foundEndpointBox.get())
        let txt = try #require(foundTXTBox.get())

        #expect(txt["v"] == "1")
        #expect(txt["host"] == uniqueName)
        #expect(txt["port"] == "18720")
        #expect(txt["tls"] == "psk")
        #expect(txt["pin"] == nil)

        // Connect directly to the discovered Bonjour service endpoint over AWDL TLS-PSK
        let client = MuxTestClient(endpoint: discoveredEndpoint, pin: pin, includePeerToPeer: true)
        defer { client.close() }
        guard case .connected = client.connect(timeout: 8.0) else {
            Issue.record("Failed to connect to Bonjour-discovered _airdesk._tcp endpoint")
            return
        }
        let hello = try #require(client.waitForFrame { $0.type == .hello && $0.streamId == 0 })
        #expect(!hello.payload.isEmpty)
    }
}
