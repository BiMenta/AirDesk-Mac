import Foundation
@preconcurrency import Network

/// Handles a single TLS-PSK peer connection and multiplexes its logical streams
/// strictly to `127.0.0.1:<targetPort>` (hardcoded loopback — zero SSRF).
public final class MuxServerSession: @unchecked Sendable {
    private static let upstreamConnectTimeout: TimeInterval = 10.0
    private static let maxPendingUpstreamBytesPerStream = 8 * 1024 * 1024

    private final class UpstreamStream: @unchecked Sendable {
        let streamId: UInt32
        let connection: NWConnection
        var isReady = false
        var isClosed = false
        var pendingWrites: [Data] = []
        var pendingByteCount = 0
        var connectTimeoutWorkItem: DispatchWorkItem?

        init(streamId: UInt32, connection: NWConnection) {
            self.streamId = streamId
            self.connection = connection
        }
    }

    public let sessionId: UInt64
    private let peerConnection: NWConnection
    private let targetPort: NWEndpoint.Port
    private let targetPortNumber: UInt16
    private let queue: DispatchQueue
    private let onReady: @Sendable (MuxServerSession) -> Void
    private let onClosed: @Sendable (MuxServerSession, Bool) -> Void

    private var decoder = MuxFrameDecoder()
    private var streams: [UInt32: UpstreamStream] = [:]
    private var didBecomeReady = false
    private var isClosed = false

    public init(
        sessionId: UInt64,
        peerConnection: NWConnection,
        targetPort: UInt16,
        onReady: @escaping @Sendable (MuxServerSession) -> Void,
        onClosed: @escaping @Sendable (MuxServerSession, Bool) -> Void
    ) {
        self.sessionId = sessionId
        self.peerConnection = peerConnection
        self.targetPortNumber = targetPort
        self.targetPort = NWEndpoint.Port(rawValue: targetPort)!
        self.queue = DispatchQueue(label: "com.airdesk.bridge.session.\(sessionId)")
        self.onReady = onReady
        self.onClosed = onClosed
    }

    /// Starts the TLS-PSK peer connection and begins serving frames once authenticated.
    public func start() {
        queue.async { [weak self] in
            guard let self, !self.isClosed else { return }

            self.peerConnection.stateUpdateHandler = { [weak self] state in
                guard let self else { return }
                switch state {
                case .ready:
                    self.handlePeerReady()
                case .failed:
                    self.teardownOnQueue()
                case .cancelled:
                    self.teardownOnQueue()
                case .waiting:
                    // If the connection stalls before completing TLS-PSK handshake, drop it.
                    if !self.didBecomeReady {
                        self.teardownOnQueue()
                    }
                default:
                    break
                }
            }
            self.peerConnection.start(queue: self.queue)
        }
    }

    /// Gracefully closes the peer connection and all active upstream streams.
    public func close() {
        queue.async { [weak self] in
            self?.teardownOnQueue()
        }
    }

    /// Current active upstream stream count (for diagnostics & tests).
    public var activeStreamCount: Int {
        queue.sync { streams.count }
    }

    // MARK: - Peer Lifecycle (session queue only)

    private func handlePeerReady() {
        guard !isClosed, !didBecomeReady else { return }
        didBecomeReady = true

        sendHelloFrame()
        onReady(self)
        peerReceiveLoop()
    }

    private func sendHelloFrame() {
        let metadata = #"{"role":"mac","v":1,"port":\#(targetPortNumber),"transport":"awdl"}"#
        sendFrame(MuxFrame(type: .hello, streamId: 0, payload: Data(metadata.utf8)))
    }

    private func peerReceiveLoop() {
        guard !isClosed else { return }

        peerConnection.receive(
            minimumIncompleteLength: 1,
            maximumLength: MuxProtocol.maxDataChunkSize
        ) { [weak self] data, _, isComplete, error in
            guard let self, !self.isClosed else { return }

            if let data, !data.isEmpty {
                do {
                    let frames = try self.decoder.decode(data)
                    for frame in frames {
                        if self.isClosed { return }
                        self.handleIncomingFrame(frame)
                    }
                } catch {
                    self.teardownOnQueue()
                    return
                }
            }

            if isComplete || error != nil {
                self.teardownOnQueue()
                return
            }

            self.peerReceiveLoop()
        }
    }

    private func handleIncomingFrame(_ frame: MuxFrame) {
        switch frame.type {
        case .open:
            handleOpenStream(streamId: frame.streamId)
        case .data:
            handleStreamData(streamId: frame.streamId, payload: frame.payload)
        case .close:
            handleStreamCloseFromPeer(streamId: frame.streamId)
        case .ping:
            sendFrame(MuxFrame(type: .pong, streamId: 0, payload: frame.payload))
        case .pong, .hello, .openErr:
            break
        }
    }

    // MARK: - Upstream Stream Management (session queue only)

    private func handleOpenStream(streamId: UInt32) {
        guard streamId != 0 else {
            sendOpenError(streamId: 0, reason: "streamId 0 is reserved for control frames")
            return
        }

        guard streams[streamId] == nil else {
            sendOpenError(streamId: streamId, reason: "stream \(streamId) is already open")
            return
        }

        let tcpOptions = NWProtocolTCP.Options()
        tcpOptions.noDelay = true
        let params = NWParameters(tls: nil, tcp: tcpOptions)

        // Upstream safety invariant: ONLY dial hardcoded loopback 127.0.0.1:<targetPort>.
        let upstreamConn = NWConnection(
            host: .ipv4(.loopback),
            port: targetPort,
            using: params
        )
        let upstream = UpstreamStream(streamId: streamId, connection: upstreamConn)
        streams[streamId] = upstream

        let timeoutWorkItem = DispatchWorkItem { [weak self, weak upstream] in
            guard let self, let upstream, !self.isClosed, !upstream.isClosed, !upstream.isReady else {
                return
            }
            self.failOpeningUpstream(upstream, reason: "upstream connect timeout")
        }
        upstream.connectTimeoutWorkItem = timeoutWorkItem
        queue.asyncAfter(deadline: .now() + Self.upstreamConnectTimeout, execute: timeoutWorkItem)

        upstreamConn.stateUpdateHandler = { [weak self, weak upstream] state in
            guard let self, let upstream, !self.isClosed, !upstream.isClosed else { return }

            switch state {
            case .ready:
                upstream.connectTimeoutWorkItem?.cancel()
                upstream.connectTimeoutWorkItem = nil
                upstream.isReady = true

                if !upstream.pendingWrites.isEmpty {
                    let queued = upstream.pendingWrites
                    upstream.pendingWrites.removeAll()
                    upstream.pendingByteCount = 0
                    for chunk in queued {
                        self.writeToUpstream(upstream, data: chunk)
                    }
                }
                self.upstreamReceiveLoop(upstream)

            case .waiting(let error):
                // Network.framework transitions refused loopback connects to `.waiting(ECONNREFUSED)`.
                if !upstream.isReady {
                    self.failOpeningUpstream(upstream, reason: error.localizedDescription)
                }

            case .failed(let error):
                if !upstream.isReady {
                    self.failOpeningUpstream(upstream, reason: error.localizedDescription)
                } else {
                    self.closeUpstreamAndNotifyPeer(upstream)
                }

            case .cancelled:
                upstream.connectTimeoutWorkItem?.cancel()
                upstream.connectTimeoutWorkItem = nil
                if !upstream.isClosed {
                    upstream.isClosed = true
                    self.streams.removeValue(forKey: upstream.streamId)
                }

            default:
                break
            }
        }

        upstreamConn.start(queue: queue)
    }

    private func handleStreamData(streamId: UInt32, payload: Data) {
        guard !payload.isEmpty, let upstream = streams[streamId], !upstream.isClosed else {
            return
        }

        if !upstream.isReady {
            upstream.pendingByteCount += payload.count
            if upstream.pendingByteCount > Self.maxPendingUpstreamBytesPerStream {
                failOpeningUpstream(upstream, reason: "pending write buffer exceeded")
                return
            }
            upstream.pendingWrites.append(payload)
            return
        }

        writeToUpstream(upstream, data: payload)
    }

    private func handleStreamCloseFromPeer(streamId: UInt32) {
        guard let upstream = streams.removeValue(forKey: streamId), !upstream.isClosed else {
            return
        }
        upstream.isClosed = true
        upstream.connectTimeoutWorkItem?.cancel()
        upstream.connectTimeoutWorkItem = nil
        upstream.connection.stateUpdateHandler = nil

        if upstream.isReady {
            // Flush any previously enqueued writes before tearing down the socket.
            upstream.connection.send(
                content: nil,
                contentContext: .finalMessage,
                isComplete: true,
                completion: .contentProcessed { _ in
                    upstream.connection.cancel()
                }
            )
        } else {
            upstream.pendingWrites.removeAll()
            upstream.pendingByteCount = 0
            upstream.connection.cancel()
        }
    }

    private func writeToUpstream(_ upstream: UpstreamStream, data: Data) {
        guard !isClosed, !upstream.isClosed else { return }

        upstream.connection.send(
            content: data,
            completion: .contentProcessed { [weak self, weak upstream] error in
                guard let self, let upstream, !self.isClosed, !upstream.isClosed else { return }
                if error != nil {
                    self.closeUpstreamAndNotifyPeer(upstream)
                }
            }
        )
    }

    private func upstreamReceiveLoop(_ upstream: UpstreamStream) {
        guard !isClosed, !upstream.isClosed else { return }

        upstream.connection.receive(
            minimumIncompleteLength: 1,
            maximumLength: MuxProtocol.maxDataChunkSize
        ) { [weak self, weak upstream] data, _, isComplete, error in
            guard let self, let upstream, !self.isClosed, !upstream.isClosed else { return }

            if let data, !data.isEmpty {
                do {
                    let encodedChunks = try MuxFrame.encodeDataChunks(
                        streamId: upstream.streamId,
                        payload: data,
                        maxChunkSize: MuxProtocol.maxDataChunkSize
                    )
                    if isComplete || error != nil {
                        for chunk in encodedChunks {
                            self.sendRawEncodedFrame(chunk)
                        }
                        self.closeUpstreamAndNotifyPeer(upstream)
                        return
                    }

                    // Natural per-stream backpressure: schedule next upstream read after the
                    // last chunk is accepted by the peer TLS/TCP send stack.
                    for (index, chunk) in encodedChunks.enumerated() {
                        let isLast = (index == encodedChunks.count - 1)
                        if isLast {
                            self.sendRawEncodedFrame(chunk) { [weak self, weak upstream] in
                                guard let self, let upstream, !self.isClosed, !upstream.isClosed else {
                                    return
                                }
                                self.upstreamReceiveLoop(upstream)
                            }
                        } else {
                            self.sendRawEncodedFrame(chunk)
                        }
                    }
                    return
                } catch {
                    self.closeUpstreamAndNotifyPeer(upstream)
                    return
                }
            }

            if isComplete || error != nil {
                self.closeUpstreamAndNotifyPeer(upstream)
                return
            }

            self.upstreamReceiveLoop(upstream)
        }
    }

    private func failOpeningUpstream(_ upstream: UpstreamStream, reason: String) {
        guard !upstream.isClosed else { return }
        upstream.isClosed = true
        upstream.connectTimeoutWorkItem?.cancel()
        upstream.connectTimeoutWorkItem = nil
        upstream.pendingWrites.removeAll()
        upstream.pendingByteCount = 0
        streams.removeValue(forKey: upstream.streamId)
        upstream.connection.stateUpdateHandler = nil
        upstream.connection.cancel()

        sendOpenError(streamId: upstream.streamId, reason: reason)
    }

    private func closeUpstreamAndNotifyPeer(_ upstream: UpstreamStream) {
        guard !upstream.isClosed else { return }
        upstream.isClosed = true
        upstream.connectTimeoutWorkItem?.cancel()
        upstream.connectTimeoutWorkItem = nil
        upstream.pendingWrites.removeAll()
        upstream.pendingByteCount = 0
        streams.removeValue(forKey: upstream.streamId)
        upstream.connection.stateUpdateHandler = nil
        upstream.connection.cancel()

        sendFrame(MuxFrame(type: .close, streamId: upstream.streamId))
    }

    // MARK: - Peer Frame Transmission (session queue only)

    private func sendOpenError(streamId: UInt32, reason: String) {
        sendFrame(MuxFrame(type: .openErr, streamId: streamId, payload: Data(reason.utf8)))
    }

    private func sendFrame(_ frame: MuxFrame, onProcessed: (@Sendable () -> Void)? = nil) {
        guard !isClosed else { return }
        do {
            let encoded = try frame.encode()
            sendRawEncodedFrame(encoded, onProcessed: onProcessed)
        } catch {
            teardownOnQueue()
        }
    }

    private func sendRawEncodedFrame(_ encoded: Data, onProcessed: (@Sendable () -> Void)? = nil) {
        guard !isClosed else { return }

        peerConnection.send(
            content: encoded,
            completion: .contentProcessed { [weak self] error in
                guard let self, !self.isClosed else { return }
                if error != nil {
                    self.teardownOnQueue()
                    return
                }
                onProcessed?()
            }
        )
    }

    private func teardownOnQueue() {
        guard !isClosed else { return }
        isClosed = true

        let activeStreams = streams.values
        streams.removeAll()
        for upstream in activeStreams {
            upstream.isClosed = true
            upstream.connectTimeoutWorkItem?.cancel()
            upstream.connectTimeoutWorkItem = nil
            upstream.pendingWrites.removeAll()
            upstream.pendingByteCount = 0
            upstream.connection.stateUpdateHandler = nil
            upstream.connection.cancel()
        }

        peerConnection.stateUpdateHandler = nil
        peerConnection.cancel()

        onClosed(self, didBecomeReady)
    }
}
