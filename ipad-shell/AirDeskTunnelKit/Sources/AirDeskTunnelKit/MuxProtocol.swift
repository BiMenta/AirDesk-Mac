import Dispatch
import Foundation
import Network

/// Protocol constants for the 9-byte Big-Endian binary stream multiplexer.
public enum MuxConstants {
    public static let headerLength = 9
    public static let maxPayloadLength: UInt32 = 1_048_576
    public static let maxDataChunkSize = 65_536
    public static let defaultHeartbeatInterval: TimeInterval = 10.0
    public static let defaultPongTimeout: TimeInterval = 25.0
}

/// Wire frame types matching `mac-awdl-bridge` and `ios_usb_manager.py` byte-for-byte.
public enum MuxFrameType: UInt8, Sendable, Equatable, CaseIterable {
    case open = 0x01
    case data = 0x02
    case close = 0x03
    case ping = 0x04
    case pong = 0x05
    case openErr = 0x06
    case hello = 0x07
}

/// Transport channel carrying a multiplexed session.
public enum MuxTransportMode: String, Sendable, Equatable, Codable {
    case usb
    case awdl
    case lan
}

/// Lifecycle state of a `MuxClientSession`.
public enum MuxSessionState: Sendable, Equatable {
    case idle
    case connecting
    case ready
    case closed(String?)
}

/// Codec and session errors for `MuxProtocol`.
public enum MuxError: Error, Sendable, Equatable, LocalizedError {
    case unknownFrameType(UInt8)
    case payloadTooLarge(UInt32)
    case malformedHeader
    case sessionClosed
    case streamClosed(UInt32)

    public var errorDescription: String? {
        switch self {
        case .unknownFrameType(let raw):
            return "Unknown mux frame type: 0x\(String(raw, radix: 16))"
        case .payloadTooLarge(let length):
            return "Mux payload length \(length) exceeds maximum \(MuxConstants.maxPayloadLength)"
        case .malformedHeader:
            return "Malformed mux frame header"
        case .sessionClosed:
            return "Mux session is closed"
        case .streamClosed(let id):
            return "Mux stream \(id) is closed"
        }
    }
}

/// Optional JSON metadata exchanged in `HELLO` (`0x07`) frames.
public struct MuxHelloPayload: Codable, Sendable, Equatable {
    public let role: String?
    public let v: Int?
    public let port: UInt16?
    public let name: String?

    public init(role: String? = nil, v: Int? = nil, port: UInt16? = nil, name: String? = nil) {
        self.role = role
        self.v = v
        self.port = port
        self.name = name
    }
}

/// A single 9-byte-header Big-Endian mux frame.
public struct MuxFrame: Sendable, Equatable {
    public let type: MuxFrameType
    public let streamId: UInt32
    public let payload: Data

    public init(type: MuxFrameType, streamId: UInt32, payload: Data = Data()) {
        self.type = type
        self.streamId = streamId
        self.payload = payload
    }

    /// Encodes header (9 bytes BE) + payload. Throws if payload exceeds `maxPayloadLength`.
    public func encode() throws -> Data {
        guard payload.count <= Int(MuxConstants.maxPayloadLength) else {
            throw MuxError.payloadTooLarge(UInt32(min(payload.count, Int(UInt32.max))))
        }
        var out = Data(capacity: MuxConstants.headerLength + payload.count)
        out.append(type.rawValue)

        var sidBE = streamId.bigEndian
        withUnsafeBytes(of: &sidBE) { out.append(contentsOf: $0) }

        var lenBE = UInt32(payload.count).bigEndian
        withUnsafeBytes(of: &lenBE) { out.append(contentsOf: $0) }

        if !payload.isEmpty {
            out.append(payload)
        }
        return out
    }

    /// Decodes a 9-byte header from the first 9 bytes of `data`.
    public static func decodeHeader(from data: Data) throws -> (type: MuxFrameType, streamId: UInt32, payloadLen: UInt32) {
        guard data.count >= MuxConstants.headerLength else {
            throw MuxError.malformedHeader
        }
        return try data.withUnsafeBytes { raw in
            let rawType = raw.load(fromByteOffset: 0, as: UInt8.self)
            guard let frameType = MuxFrameType(rawValue: rawType) else {
                throw MuxError.unknownFrameType(rawType)
            }
            let sidBE = raw.loadUnaligned(fromByteOffset: 1, as: UInt32.self)
            let lenBE = raw.loadUnaligned(fromByteOffset: 5, as: UInt32.self)
            let streamId = UInt32(bigEndian: sidBE)
            let payloadLen = UInt32(bigEndian: lenBE)
            guard payloadLen <= MuxConstants.maxPayloadLength else {
                throw MuxError.payloadTooLarge(payloadLen)
            }
            return (frameType, streamId, payloadLen)
        }
    }
}

/// Streaming frame decoder handling arbitrary TCP segmentation and coalesced frames.
public final class MuxFrameDecoder {
    private var buffer = Data()
    private var readOffset = 0

    public init() {}

    /// Number of unconsumed bytes currently buffered.
    public var bufferedCount: Int {
        buffer.count - readOffset
    }

    /// Appends incoming stream bytes and returns all complete decoded frames.
    public func append(_ chunk: Data) throws -> [MuxFrame] {
        if !chunk.isEmpty {
            buffer.append(chunk)
        }
        var frames: [MuxFrame] = []

        while true {
            let available = buffer.count - readOffset
            guard available >= MuxConstants.headerLength else {
                break
            }

            let (frameType, streamId, payloadLen): (MuxFrameType, UInt32, UInt32) = try buffer.withUnsafeBytes { raw in
                let base = readOffset
                let rawType = raw.load(fromByteOffset: base, as: UInt8.self)
                guard let parsedType = MuxFrameType(rawValue: rawType) else {
                    throw MuxError.unknownFrameType(rawType)
                }
                let sidBE = raw.loadUnaligned(fromByteOffset: base + 1, as: UInt32.self)
                let lenBE = raw.loadUnaligned(fromByteOffset: base + 5, as: UInt32.self)
                let sid = UInt32(bigEndian: sidBE)
                let plen = UInt32(bigEndian: lenBE)
                guard plen <= MuxConstants.maxPayloadLength else {
                    throw MuxError.payloadTooLarge(plen)
                }
                return (parsedType, sid, plen)
            }

            let totalFrameBytes = MuxConstants.headerLength + Int(payloadLen)
            guard available >= totalFrameBytes else {
                break
            }

            let payloadStart = buffer.startIndex + readOffset + MuxConstants.headerLength
            let payloadEnd = payloadStart + Int(payloadLen)
            let payload = payloadLen == 0 ? Data() : Data(buffer[payloadStart..<payloadEnd])

            frames.append(MuxFrame(type: frameType, streamId: streamId, payload: payload))
            readOffset += totalFrameBytes
        }

        compactIfNeeded()
        return frames
    }

    public func reset() {
        buffer.removeAll(keepingCapacity: false)
        readOffset = 0
    }

    private func compactIfNeeded() {
        if readOffset == buffer.count {
            buffer.removeAll(keepingCapacity: true)
            readOffset = 0
        } else if readOffset >= 65_536 {
            let remainingStart = buffer.startIndex + readOffset
            buffer = Data(buffer[remainingStart..<buffer.endIndex])
            readOffset = 0
        }
    }
}

/// Handle representing one active multiplexed client-initiated stream.
public final class MuxStreamHandle: @unchecked Sendable {
    public let streamId: UInt32
    private weak var session: MuxClientSession?
    private let lock = NSLock()
    private var closed = false

    internal init(streamId: UInt32, session: MuxClientSession) {
        self.streamId = streamId
        self.session = session
    }

    public var isClosed: Bool {
        lock.lock()
        defer { lock.unlock() }
        return closed
    }

    /// Sends stream payload data, automatically chunked to `MuxConstants.maxDataChunkSize`.
    public func send(_ data: Data, completion: (@Sendable (Error?) -> Void)? = nil) {
        if isClosed {
            completion?(MuxError.streamClosed(streamId))
            return
        }
        guard let session else {
            completion?(MuxError.sessionClosed)
            return
        }
        session.sendStreamData(streamId: streamId, data: data, completion: completion)
    }

    /// Gracefully closes this stream and notifies the peer with a `CLOSE` frame.
    public func close() {
        let shouldSend: Bool = {
            lock.lock()
            defer { lock.unlock() }
            if closed { return false }
            closed = true
            return true
        }()
        guard shouldSend else { return }
        session?.closeStreamLocally(streamId: streamId)
    }

    internal func markClosedFromSession() {
        lock.lock()
        closed = true
        lock.unlock()
    }
}

/// Thread-safe GCD-backed multiplexed client session over an `NWConnection` (USB or AWDL TLS-PSK).
public final class MuxClientSession: @unchecked Sendable {
    private struct StreamCallbacks {
        weak var handle: MuxStreamHandle?
        let onData: @Sendable (Data) -> Void
        let onClose: @Sendable (String?) -> Void
    }

    public let id = UUID()
    public let transportMode: MuxTransportMode

    private let connection: NWConnection
    private let queue: DispatchQueue
    private let heartbeatInterval: TimeInterval
    private let pongTimeout: TimeInterval
    private let sendClientHello: Bool

    private let stateLock = NSLock()
    private var _state: MuxSessionState = .idle
    private var _peerHello: MuxHelloPayload?
    private var _lastRTT: TimeInterval?

    private var decoder = MuxFrameDecoder()
    private var nextStreamId: UInt32 = 1
    private var streams: [UInt32: StreamCallbacks] = [:]
    private var heartbeatTimer: DispatchSourceTimer?
    private var lastActivityTime: DispatchTime = .now()
    private var awaitingPong = false
    private var pendingPingNonce: UInt64 = 0
    private var pendingPingSentAt: DispatchTime?
    private var started = false
    private var terminated = false

    public var onStateChange: (@Sendable (MuxSessionState) -> Void)?
    public var onHello: (@Sendable (MuxHelloPayload) -> Void)?
    public var onRTT: (@Sendable (TimeInterval) -> Void)?

    public var state: MuxSessionState {
        stateLock.lock()
        defer { stateLock.unlock() }
        return _state
    }

    public var isActive: Bool {
        switch state {
        case .ready, .connecting:
            return true
        case .idle, .closed:
            return false
        }
    }

    public var isReady: Bool {
        state == .ready
    }

    public var peerHello: MuxHelloPayload? {
        stateLock.lock()
        defer { stateLock.unlock() }
        return _peerHello
    }

    public var lastRTT: TimeInterval? {
        stateLock.lock()
        defer { stateLock.unlock() }
        return _lastRTT
    }

    public var activeStreamCount: Int {
        queue.sync { streams.count }
    }

    public init(
        connection: NWConnection,
        transportMode: MuxTransportMode,
        heartbeatInterval: TimeInterval = MuxConstants.defaultHeartbeatInterval,
        pongTimeout: TimeInterval = MuxConstants.defaultPongTimeout,
        sendClientHello: Bool = true,
        queueLabel: String? = nil
    ) {
        self.connection = connection
        self.transportMode = transportMode
        self.heartbeatInterval = heartbeatInterval
        self.pongTimeout = pongTimeout
        self.sendClientHello = sendClientHello
        self.queue = DispatchQueue(
            label: queueLabel ?? "com.airdesk.mux.\(transportMode.rawValue).\(UUID().uuidString.prefix(8))",
            qos: .userInitiated
        )
    }

    deinit {
        close(reason: "deinit")
    }

    /// Starts the underlying `NWConnection`, frame receive loop, and heartbeat timer.
    public func start() {
        queue.async { [weak self] in
            guard let self, !self.started, !self.terminated else { return }
            self.started = true
            self.updateState(.connecting)

            self.connection.stateUpdateHandler = { [weak self] newState in
                self?.handleConnectionState(newState)
            }
            self.connection.start(queue: self.queue)
        }
    }

    /// Opens a new multiplexed stream (`streamId = 1, 2, ...`) and sends `OPEN`.
    public func openStream(
        onData: @escaping @Sendable (Data) -> Void,
        onClose: @escaping @Sendable (String?) -> Void
    ) -> MuxStreamHandle? {
        queue.sync {
            guard !terminated else { return nil }
            let sid = allocateStreamId()
            let handle = MuxStreamHandle(streamId: sid, session: self)
            streams[sid] = StreamCallbacks(handle: handle, onData: onData, onClose: onClose)
            sendFrameOnQueue(MuxFrame(type: .open, streamId: sid), completion: nil)
            return handle
        }
    }

    /// Sends an explicit `PING` frame with an optional custom payload.
    public func sendPing(payload: Data? = nil, completion: (@Sendable (Error?) -> Void)? = nil) {
        queue.async { [weak self] in
            guard let self, !self.terminated else {
                completion?(MuxError.sessionClosed)
                return
            }
            let body: Data
            if let payload {
                body = payload
            } else {
                self.pendingPingNonce &+= 1
                var nonceBE = self.pendingPingNonce.bigEndian
                body = withUnsafeBytes(of: &nonceBE) { Data($0) }
                self.pendingPingSentAt = .now()
                self.awaitingPong = true
            }
            self.sendFrameOnQueue(MuxFrame(type: .ping, streamId: 0, payload: body), completion: completion)
        }
    }

    /// Sends a JSON `HELLO` frame (`streamId = 0`).
    public func sendHello(_ payload: MuxHelloPayload, completion: (@Sendable (Error?) -> Void)? = nil) {
        queue.async { [weak self] in
            guard let self, !self.terminated else {
                completion?(MuxError.sessionClosed)
                return
            }
            let data = (try? JSONEncoder().encode(payload)) ?? Data()
            self.sendFrameOnQueue(MuxFrame(type: .hello, streamId: 0, payload: data), completion: completion)
        }
    }

    /// Gracefully tears down the session and notifies all open streams.
    public func close(reason: String? = nil) {
        queue.async { [weak self] in
            self?.teardownOnQueue(reason: reason)
        }
    }

    // MARK: - Internal stream helpers

    internal func sendStreamData(
        streamId: UInt32,
        data: Data,
        completion: (@Sendable (Error?) -> Void)?
    ) {
        queue.async { [weak self] in
            guard let self, !self.terminated else {
                completion?(MuxError.sessionClosed)
                return
            }
            guard self.streams[streamId] != nil else {
                completion?(MuxError.streamClosed(streamId))
                return
            }
            if data.isEmpty {
                completion?(nil)
                return
            }

            let chunkSize = MuxConstants.maxDataChunkSize
            if data.count <= chunkSize {
                self.sendFrameOnQueue(MuxFrame(type: .data, streamId: streamId, payload: data), completion: completion)
                return
            }

            var offset = data.startIndex
            let end = data.endIndex
            while offset < end {
                let next = data.index(offset, offsetBy: min(chunkSize, data.distance(from: offset, to: end)))
                let slice = Data(data[offset..<next])
                let isLast = (next == end)
                self.sendFrameOnQueue(
                    MuxFrame(type: .data, streamId: streamId, payload: slice),
                    completion: isLast ? completion : nil
                )
                offset = next
            }
        }
    }

    internal func closeStreamLocally(streamId: UInt32) {
        queue.async { [weak self] in
            guard let self, !self.terminated else { return }
            guard self.streams.removeValue(forKey: streamId) != nil else { return }
            self.sendFrameOnQueue(MuxFrame(type: .close, streamId: streamId), completion: nil)
        }
    }

    // MARK: - Private queue-isolated implementation

    private func allocateStreamId() -> UInt32 {
        var candidate = nextStreamId
        while candidate == 0 || streams[candidate] != nil {
            candidate &+= 1
            if candidate == 0 { candidate = 1 }
        }
        nextStreamId = candidate &+ 1
        if nextStreamId == 0 { nextStreamId = 1 }
        return candidate
    }

    private func handleConnectionState(_ newState: NWConnection.State) {
        guard !terminated else { return }
        switch newState {
        case .ready:
            lastActivityTime = .now()
            updateState(.ready)
            if sendClientHello {
                let hello = MuxHelloPayload(role: "ipad", v: 1)
                if let encoded = try? JSONEncoder().encode(hello) {
                    sendFrameOnQueue(MuxFrame(type: .hello, streamId: 0, payload: encoded), completion: nil)
                }
            }
            startHeartbeatTimer()
            receiveLoop()
        case .failed(let error):
            teardownOnQueue(reason: "connection_failed: \(error)")
        case .cancelled:
            teardownOnQueue(reason: "connection_cancelled")
        case .waiting(let error):
            // Surface TLS-PSK auth failure quickly rather than hanging indefinitely.
            if case .tls = error {
                teardownOnQueue(reason: "tls_error: \(error)")
            } else if case .posix(let code) = error,
                      code == .ECONNREFUSED || code == .ECONNRESET || code == .EPIPE {
                teardownOnQueue(reason: "posix_error: \(code)")
            }
        default:
            break
        }
    }

    private func receiveLoop() {
        guard !terminated else { return }
        connection.receive(minimumIncompleteLength: 1, maximumLength: MuxConstants.maxDataChunkSize) { [weak self] data, _, isComplete, error in
            guard let self, !self.terminated else { return }

            if let data, !data.isEmpty {
                self.lastActivityTime = .now()
                do {
                    let frames = try self.decoder.append(data)
                    for frame in frames {
                        self.handleIncomingFrame(frame)
                    }
                } catch {
                    self.teardownOnQueue(reason: "protocol_error: \(error.localizedDescription)")
                    return
                }
            }

            if let error {
                self.teardownOnQueue(reason: "receive_error: \(error)")
                return
            }

            if isComplete {
                self.teardownOnQueue(reason: "peer_eof")
                return
            }

            self.receiveLoop()
        }
    }

    private func handleIncomingFrame(_ frame: MuxFrame) {
        switch frame.type {
        case .data:
            guard let entry = streams[frame.streamId] else { return }
            entry.onData(frame.payload)

        case .close:
            guard let entry = streams.removeValue(forKey: frame.streamId) else { return }
            entry.handle?.markClosedFromSession()
            entry.onClose(nil)

        case .openErr:
            let reason = String(data: frame.payload, encoding: .utf8) ?? "open_failed"
            guard let entry = streams.removeValue(forKey: frame.streamId) else { return }
            entry.handle?.markClosedFromSession()
            entry.onClose(reason)

        case .ping:
            sendFrameOnQueue(MuxFrame(type: .pong, streamId: 0, payload: frame.payload), completion: nil)

        case .pong:
            awaitingPong = false
            lastActivityTime = .now()
            if let sentAt = pendingPingSentAt {
                let elapsedNs = DispatchTime.now().uptimeNanoseconds - sentAt.uptimeNanoseconds
                let rtt = Double(elapsedNs) / 1_000_000_000.0
                pendingPingSentAt = nil
                stateLock.lock()
                _lastRTT = rtt
                stateLock.unlock()
                onRTT?(rtt)
            }

        case .hello:
            if let parsed = try? JSONDecoder().decode(MuxHelloPayload.self, from: frame.payload) {
                stateLock.lock()
                _peerHello = parsed
                stateLock.unlock()
                onHello?(parsed)
            }

        case .open:
            // Client sessions initiate streams; reject unsolicited server OPEN cleanly.
            let reason = Data("client_does_not_accept_open".utf8)
            sendFrameOnQueue(MuxFrame(type: .openErr, streamId: frame.streamId, payload: reason), completion: nil)
        }
    }

    private func sendFrameOnQueue(_ frame: MuxFrame, completion: (@Sendable (Error?) -> Void)?) {
        guard !terminated else {
            completion?(MuxError.sessionClosed)
            return
        }
        let encoded: Data
        do {
            encoded = try frame.encode()
        } catch {
            completion?(error)
            return
        }

        connection.send(content: encoded, completion: .contentProcessed { [weak self] error in
            if let error {
                completion?(error)
                self?.teardownOnQueue(reason: "send_error: \(error)")
            } else {
                completion?(nil)
            }
        })
    }

    private func startHeartbeatTimer() {
        heartbeatTimer?.cancel()
        guard heartbeatInterval > 0 else { return }

        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(
            deadline: .now() + heartbeatInterval,
            repeating: heartbeatInterval,
            leeway: .milliseconds(250)
        )
        timer.setEventHandler { [weak self] in
            self?.handleHeartbeatTick()
        }
        heartbeatTimer = timer
        timer.resume()
    }

    private func handleHeartbeatTick() {
        guard !terminated else { return }
        let now = DispatchTime.now()
        let idleSeconds = Double(now.uptimeNanoseconds - lastActivityTime.uptimeNanoseconds) / 1_000_000_000.0

        if awaitingPong && idleSeconds >= pongTimeout {
            teardownOnQueue(reason: "heartbeat_timeout")
            return
        }

        pendingPingNonce &+= 1
        var nonceBE = pendingPingNonce.bigEndian
        let payload = withUnsafeBytes(of: &nonceBE) { Data($0) }
        pendingPingSentAt = now
        awaitingPong = true
        sendFrameOnQueue(MuxFrame(type: .ping, streamId: 0, payload: payload), completion: nil)
    }

    private func teardownOnQueue(reason: String?) {
        guard !terminated else { return }
        terminated = true

        heartbeatTimer?.cancel()
        heartbeatTimer = nil

        let pendingStreams = streams
        streams.removeAll()

        connection.stateUpdateHandler = nil
        connection.cancel()

        updateState(.closed(reason))

        for (_, entry) in pendingStreams {
            entry.handle?.markClosedFromSession()
            entry.onClose(reason ?? "session_closed")
        }
    }

    private func updateState(_ newState: MuxSessionState) {
        stateLock.lock()
        let changed = (_state != newState)
        _state = newState
        stateLock.unlock()
        if changed {
            onStateChange?(newState)
        }
    }
}
