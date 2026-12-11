import Dispatch
import Foundation
import Network
@testable import AirDeskTunnelKit

/// Thread-safe mutable box for Swift 6 Sendable test closures.
final class LockedBox<Value>: @unchecked Sendable {
    private let lock = NSLock()
    private var storage: Value

    init(_ initial: Value) {
        self.storage = initial
    }

    func withValue<T>(_ body: (inout Value) -> T) -> T {
        lock.lock()
        defer { lock.unlock() }
        return body(&storage)
    }

    var value: Value {
        lock.lock()
        defer { lock.unlock() }
        return storage
    }
}

/// Thread-safe one-shot async latch bridging GCD callbacks into Swift Testing `async throws` tests.
final class AsyncLatch<Value: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var result: Result<Value, Error>?
    private var continuation: CheckedContinuation<Value, Error>?

    func resolve(_ value: Value) {
        complete(.success(value))
    }

    func fail(_ error: Error) {
        complete(.failure(error))
    }

    private func complete(_ next: Result<Value, Error>) {
        lock.lock()
        guard result == nil else {
            lock.unlock()
            return
        }
        result = next
        let cont = continuation
        continuation = nil
        lock.unlock()
        cont?.resume(with: next)
    }

    func wait(timeout: TimeInterval = 5.0) async throws -> Value {
        try await withCheckedThrowingContinuation { cont in
            lock.lock()
            if let existing = result {
                lock.unlock()
                cont.resume(with: existing)
                return
            }
            continuation = cont
            lock.unlock()

            DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + timeout) { [weak self] in
                self?.fail(NSError(
                    domain: "AsyncLatch",
                    code: 408,
                    userInfo: [NSLocalizedDescriptionKey: "Timed out after \(timeout)s"]
                ))
            }
        }
    }
}

/// Test double mimicking `mac-awdl-bridge` (listener) and `ios_usb_manager.py` (USB dialer).
final class MockMuxServer: @unchecked Sendable {
    enum Mode {
        case echo
        case httpAndWebSocketEcho(transportTag: String)
    }

    private let mode: Mode
    private let listener: NWListener
    private let queue = DispatchQueue(label: "com.airdesk.test.mock-mux-server", qos: .userInitiated)
    private let lock = NSLock()
    private var connections: [NWConnection] = []
    private var handlers: [MockMuxPeerHandler] = []
    private var _maxObservedDataChunkSize = 0
    private var _rejectNextOpenWithReason: String?

    var maxObservedDataChunkSize: Int {
        lock.lock()
        defer { lock.unlock() }
        return _maxObservedDataChunkSize
    }

    var rejectNextOpenWithReason: String? {
        get {
            lock.lock()
            defer { lock.unlock() }
            return _rejectNextOpenWithReason
        }
        set {
            lock.lock()
            _rejectNextOpenWithReason = newValue
            lock.unlock()
        }
    }

    init(mode: Mode, parameters: NWParameters? = nil) throws {
        self.mode = mode
        let params: NWParameters
        if let parameters {
            params = parameters
        } else {
            let tcp = NWProtocolTCP.Options()
            tcp.noDelay = true
            params = NWParameters(tls: nil, tcp: tcp)
            params.allowLocalEndpointReuse = true
        }
        params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: .any)
        self.listener = try NWListener(using: params)
    }

    func startSync(timeout: TimeInterval = 5.0) throws -> UInt16 {
        let sema = DispatchSemaphore(value: 0)
        var result: Result<UInt16, Error>?

        listener.stateUpdateHandler = { [weak self] state in
            guard let self else { return }
            switch state {
            case .ready:
                if let port = self.listener.port?.rawValue {
                    result = .success(port)
                } else {
                    result = .failure(NSError(domain: "MockMuxServer", code: 1))
                }
                sema.signal()
            case .failed(let err):
                result = .failure(err)
                sema.signal()
            default:
                break
            }
        }

        listener.newConnectionHandler = { [weak self] conn in
            self?.accept(conn)
        }

        listener.start(queue: queue)
        if sema.wait(timeout: .now() + timeout) == .timedOut {
            throw NSError(domain: "MockMuxServer", code: 2, userInfo: [NSLocalizedDescriptionKey: "Timed out waiting for listener"])
        }
        return try result!.get()
    }

    func stop() {
        queue.sync {
            listener.cancel()
            for conn in connections {
                conn.cancel()
            }
            connections.removeAll()
            handlers.removeAll()
        }
    }

    private func accept(_ conn: NWConnection) {
        connections.append(conn)
        let handler = MockMuxPeerHandler(
            connection: conn,
            mode: mode,
            queue: queue,
            onObservedDataSize: { [weak self] size in
                guard let self else { return }
                self.lock.lock()
                if size > self._maxObservedDataChunkSize {
                    self._maxObservedDataChunkSize = size
                }
                self.lock.unlock()
            },
            takeRejectReason: { [weak self] in
                guard let self else { return nil }
                self.lock.lock()
                defer { self.lock.unlock() }
                let reason = self._rejectNextOpenWithReason
                self._rejectNextOpenWithReason = nil
                return reason
            }
        )
        handlers.append(handler)
        handler.start()
    }
}

/// Test double mimicking Mac `ios_usb_manager.py` dialing iPad loopback port via `usbmuxd`.
final class MockMacUSBDialer: @unchecked Sendable {
    private let transportTag: String
    private let queue = DispatchQueue(label: "com.airdesk.test.mock-usb-dialer", qos: .userInitiated)
    private var connection: NWConnection?
    private var handler: MockMuxPeerHandler?

    init(transportTag: String = "usb") {
        self.transportTag = transportTag
    }

    func connect(toPort port: UInt16) {
        let tcp = NWProtocolTCP.Options()
        tcp.noDelay = true
        let params = NWParameters(tls: nil, tcp: tcp)
        let conn = NWConnection(
            host: .ipv4(.loopback),
            port: NWEndpoint.Port(rawValue: port)!,
            using: params
        )
        let peerHandler = MockMuxPeerHandler(
            connection: conn,
            mode: .httpAndWebSocketEcho(transportTag: transportTag),
            queue: queue,
            onObservedDataSize: { _ in },
            takeRejectReason: { nil }
        )
        queue.sync {
            connection = conn
            handler = peerHandler
        }
        peerHandler.start()
    }

    func stop() {
        queue.sync {
            connection?.cancel()
            connection = nil
            handler = nil
        }
    }
}

/// Shared peer-side mux engine used by both `MockMuxServer` and `MockMacUSBDialer`.
private final class MockMuxPeerHandler: @unchecked Sendable {
    private struct StreamState {
        var requestBuffer = Data()
        var upgradedToWebSocket = false
    }

    private let connection: NWConnection
    private let mode: MockMuxServer.Mode
    private let queue: DispatchQueue
    private let onObservedDataSize: (Int) -> Void
    private let takeRejectReason: () -> String?

    private let decoder = MuxFrameDecoder()
    private var streams: [UInt32: StreamState] = [:]

    init(
        connection: NWConnection,
        mode: MockMuxServer.Mode,
        queue: DispatchQueue,
        onObservedDataSize: @escaping (Int) -> Void,
        takeRejectReason: @escaping () -> String?
    ) {
        self.connection = connection
        self.mode = mode
        self.queue = queue
        self.onObservedDataSize = onObservedDataSize
        self.takeRejectReason = takeRejectReason
    }

    func start() {
        connection.stateUpdateHandler = { [weak self] state in
            guard let self else { return }
            if state == .ready {
                let hello = MuxHelloPayload(role: "mac", v: 1, port: 18720, name: "MockMac")
                if let encoded = try? JSONEncoder().encode(hello) {
                    self.send(MuxFrame(type: .hello, streamId: 0, payload: encoded))
                }
                self.readLoop()
            }
        }
        connection.start(queue: queue)
    }

    private func readLoop() {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [weak self] data, _, isComplete, error in
            guard let self else { return }
            if let data, !data.isEmpty {
                do {
                    let frames = try self.decoder.append(data)
                    for frame in frames {
                        self.handle(frame)
                    }
                } catch {
                    self.connection.cancel()
                    return
                }
            }
            if error != nil || isComplete {
                self.connection.cancel()
                return
            }
            self.readLoop()
        }
    }

    private func handle(_ frame: MuxFrame) {
        switch frame.type {
        case .open:
            if let reason = takeRejectReason() {
                send(MuxFrame(type: .openErr, streamId: frame.streamId, payload: Data(reason.utf8)))
                return
            }
            streams[frame.streamId] = StreamState()

        case .data:
            onObservedDataSize(frame.payload.count)
            guard var state = streams[frame.streamId] else { return }
            switch mode {
            case .echo:
                send(MuxFrame(type: .data, streamId: frame.streamId, payload: frame.payload))

            case .httpAndWebSocketEcho(let tag):
                if state.upgradedToWebSocket {
                    send(MuxFrame(type: .data, streamId: frame.streamId, payload: frame.payload))
                    return
                }

                state.requestBuffer.append(frame.payload)
                let separator = Data("\r\n\r\n".utf8)
                guard let headerRange = state.requestBuffer.range(of: separator) else {
                    streams[frame.streamId] = state
                    return
                }

                let headerData = state.requestBuffer[..<headerRange.lowerBound]
                let headerText = String(data: headerData, encoding: .utf8) ?? ""
                let remaining = Data(state.requestBuffer[headerRange.upperBound...])

                if headerText.lowercased().contains("upgrade: websocket") {
                    state.upgradedToWebSocket = true
                    state.requestBuffer = Data()
                    streams[frame.streamId] = state

                    let switching = "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nX-Transport: \(tag)\r\n\r\n"
                    send(MuxFrame(type: .data, streamId: frame.streamId, payload: Data(switching.utf8)))
                    if !remaining.isEmpty {
                        send(MuxFrame(type: .data, streamId: frame.streamId, payload: remaining))
                    }
                } else {
                    let body = #"{"ok":true,"transport":"\#(tag)"}"#
                    let resp = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: \(body.utf8.count)\r\nX-Transport: \(tag)\r\nConnection: close\r\n\r\n\(body)"
                    send(MuxFrame(type: .data, streamId: frame.streamId, payload: Data(resp.utf8)))
                    send(MuxFrame(type: .close, streamId: frame.streamId))
                    streams.removeValue(forKey: frame.streamId)
                }
            }

        case .close:
            streams.removeValue(forKey: frame.streamId)

        case .ping:
            send(MuxFrame(type: .pong, streamId: 0, payload: frame.payload))

        case .pong, .openErr, .hello:
            break
        }
    }

    private func send(_ frame: MuxFrame) {
        guard let wire = try? frame.encode() else { return }
        connection.send(content: wire, completion: .contentProcessed { _ in })
    }
}
