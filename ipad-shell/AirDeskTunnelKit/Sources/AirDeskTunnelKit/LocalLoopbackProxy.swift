import Dispatch
import Foundation
import Network

/// Errors emitted by `LocalLoopbackProxy`.
public enum LocalLoopbackProxyError: Error, Sendable, LocalizedError {
    case listenerFailed(String)
    case listenerCancelled
    case invalidPort

    public var errorDescription: String? {
        switch self {
        case .listenerFailed(let message):
            return "Local loopback proxy failed: \(message)"
        case .listenerCancelled:
            return "Local loopback proxy was cancelled"
        case .invalidPort:
            return "Unable to determine bound loopback port"
        }
    }
}

/// Loopback TCP listener (`127.0.0.1:0` by default) that pipes `WKWebView` HTTP & WebSocket
/// connections over the currently active `MuxClientSession` (supporting seamless USB <-> AWDL switching).
public final class LocalLoopbackProxy: @unchecked Sendable {
    private final class ProxiedConnection: @unchecked Sendable {
        let id = UUID()
        private let localConnection: NWConnection
        private let session: MuxClientSession
        private let queue: DispatchQueue
        private let onFinished: @Sendable (UUID) -> Void

        private var stream: MuxStreamHandle?
        private var closed = false

        init(
            localConnection: NWConnection,
            session: MuxClientSession,
            queue: DispatchQueue,
            onFinished: @escaping @Sendable (UUID) -> Void
        ) {
            self.localConnection = localConnection
            self.session = session
            self.queue = queue
            self.onFinished = onFinished
        }

        func start() {
            localConnection.stateUpdateHandler = { [weak self] state in
                self?.handleLocalState(state)
            }
            localConnection.start(queue: queue)
        }

        func forceClose() {
            close(gracefulLocalFIN: false)
        }

        private func handleLocalState(_ state: NWConnection.State) {
            guard !closed else { return }
            switch state {
            case .ready:
                openUpstreamStream()
            case .failed, .cancelled:
                close(gracefulLocalFIN: false)
            default:
                break
            }
        }

        private func openUpstreamStream() {
            guard !closed else { return }
            guard let handle = session.openStream(
                onData: { [weak self] data in
                    guard let self else { return }
                    self.queue.async {
                        self.forwardUpstreamDataToLocal(data)
                    }
                },
                onClose: { [weak self] _ in
                    guard let self else { return }
                    self.queue.async {
                        self.close(gracefulLocalFIN: true)
                    }
                }
            ) else {
                close(gracefulLocalFIN: false)
                return
            }

            stream = handle
            readLocalLoop()
        }

        private func readLocalLoop() {
            guard !closed else { return }
            localConnection.receive(
                minimumIncompleteLength: 1,
                maximumLength: MuxConstants.maxDataChunkSize
            ) { [weak self] data, _, isComplete, error in
                guard let self, !self.closed else { return }

                if let data, !data.isEmpty, let stream = self.stream {
                    stream.send(data) { [weak self] sendError in
                        guard let self else { return }
                        self.queue.async {
                            guard !self.closed else { return }
                            if sendError != nil || error != nil || isComplete {
                                self.close(gracefulLocalFIN: false)
                            } else {
                                self.readLocalLoop()
                            }
                        }
                    }
                    return
                }

                if error != nil || isComplete {
                    self.close(gracefulLocalFIN: false)
                    return
                }

                self.readLocalLoop()
            }
        }

        private func forwardUpstreamDataToLocal(_ data: Data) {
            guard !closed, !data.isEmpty else { return }
            localConnection.send(content: data, completion: .contentProcessed { [weak self] error in
                guard let self else { return }
                if error != nil {
                    self.queue.async {
                        self.close(gracefulLocalFIN: false)
                    }
                }
            })
        }

        private func close(gracefulLocalFIN: Bool) {
            guard !closed else { return }
            closed = true

            let activeStream = stream
            stream = nil
            activeStream?.close()

            localConnection.stateUpdateHandler = nil
            onFinished(id)

            if gracefulLocalFIN {
                // Send clean TCP FIN after any queued response bytes so HTTP/1.0 responses never truncate.
                localConnection.send(
                    content: nil,
                    contentContext: .finalMessage,
                    isComplete: true,
                    completion: .contentProcessed { [localConnection] _ in
                        localConnection.cancel()
                    }
                )
            } else {
                localConnection.cancel()
            }
        }
    }

    private let preferredPort: UInt16
    private let queue = DispatchQueue(label: "com.airdesk.local-loopback-proxy", qos: .userInitiated)
    private let lock = NSLock()

    private var listener: NWListener?
    private var _listeningPort: UInt16?
    private var _activeSession: MuxClientSession?
    private var activeConnections: [UUID: ProxiedConnection] = [:]
    private var stopped = false

    public var listeningPort: UInt16? {
        lock.lock()
        defer { lock.unlock() }
        return _listeningPort
    }

    public var baseURL: URL? {
        guard let port = listeningPort else { return nil }
        return URL(string: "http://127.0.0.1:\(port)/")
    }

    public var activeSession: MuxClientSession? {
        lock.lock()
        defer { lock.unlock() }
        return _activeSession
    }

    public var activeTransportMode: MuxTransportMode? {
        activeSession?.transportMode
    }

    public var activeConnectionCount: Int {
        queue.sync { activeConnections.count }
    }

    /// Creates a loopback proxy bound to `127.0.0.1`. Pass `preferredPort: 0` (default) for ephemeral `127.0.0.1:0`.
    /// If a non-zero `preferredPort` is busy, the listener automatically falls back to `127.0.0.1:0`.
    public init(preferredPort: UInt16 = 0) {
        self.preferredPort = preferredPort
    }

    deinit {
        stop()
    }

    /// Updates the active upstream `MuxClientSession` used for incoming local TCP connections.
    /// Set `closeExistingConnections = true` to immediately migrate long-lived WebSockets (e.g. AWDL -> USB upgrade).
    public func setActiveSession(_ session: MuxClientSession?, closeExistingConnections: Bool = false) {
        lock.lock()
        _activeSession = session
        lock.unlock()

        if closeExistingConnections {
            queue.async { [weak self] in
                guard let self else { return }
                let existing = Array(self.activeConnections.values)
                for conn in existing {
                    conn.forceClose()
                }
            }
        }
    }

    /// Starts the loopback listener asynchronously and returns the bound local port.
    public func start() async throws -> UInt16 {
        try await withCheckedThrowingContinuation { continuation in
            let resumed = LockedFlag()
            start { result in
                guard resumed.trySet() else { return }
                continuation.resume(with: result)
            }
        }
    }

    /// Starts the loopback listener and invokes `onReady` once bound to `127.0.0.1:<port>`.
    public func start(onReady: (@Sendable (Result<UInt16, Error>) -> Void)? = nil) {
        queue.async { [weak self] in
            guard let self else { return }
            self.stopped = false
            self.startListener(port: self.preferredPort, allowEphemeralFallback: self.preferredPort != 0, onReady: onReady)
        }
    }

    /// Stops the loopback listener and closes all proxied local connections.
    public func stop() {
        queue.async { [weak self] in
            guard let self else { return }
            self.stopped = true
            self.listener?.stateUpdateHandler = nil
            self.listener?.newConnectionHandler = nil
            self.listener?.cancel()
            self.listener = nil

            self.lock.lock()
            self._listeningPort = nil
            self.lock.unlock()

            let existing = Array(self.activeConnections.values)
            self.activeConnections.removeAll()
            for conn in existing {
                conn.forceClose()
            }
        }
    }

    // MARK: - Private

    private func startListener(
        port: UInt16,
        allowEphemeralFallback: Bool,
        onReady: (@Sendable (Result<UInt16, Error>) -> Void)?
    ) {
        guard !stopped else {
            onReady?(.failure(LocalLoopbackProxyError.listenerCancelled))
            return
        }

        let tcpOptions = NWProtocolTCP.Options()
        tcpOptions.noDelay = true

        let params = NWParameters(tls: nil, tcp: tcpOptions)
        params.allowLocalEndpointReuse = true
        let nwPort: NWEndpoint.Port = (port == 0) ? .any : (NWEndpoint.Port(rawValue: port) ?? .any)
        params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: nwPort)

        let newListener: NWListener
        do {
            newListener = try NWListener(using: params)
        } catch {
            if allowEphemeralFallback {
                startListener(port: 0, allowEphemeralFallback: false, onReady: onReady)
            } else {
                onReady?(.failure(error))
            }
            return
        }

        listener?.cancel()
        listener = newListener

        let deliveredReady = LockedFlag()

        newListener.stateUpdateHandler = { [weak self, weak newListener] state in
            guard let self, let newListener, self.listener === newListener else { return }
            switch state {
            case .ready:
                if let boundPort = newListener.port?.rawValue, boundPort > 0 {
                    self.lock.lock()
                    self._listeningPort = boundPort
                    self.lock.unlock()
                    if deliveredReady.trySet() {
                        onReady?(.success(boundPort))
                    }
                } else if deliveredReady.trySet() {
                    onReady?(.failure(LocalLoopbackProxyError.invalidPort))
                }
            case .failed(let error):
                newListener.cancel()
                if allowEphemeralFallback && !deliveredReady.isSet {
                    self.startListener(port: 0, allowEphemeralFallback: false, onReady: onReady)
                } else if deliveredReady.trySet() {
                    onReady?(.failure(LocalLoopbackProxyError.listenerFailed("\(error)")))
                }
            case .cancelled:
                if deliveredReady.trySet() {
                    onReady?(.failure(LocalLoopbackProxyError.listenerCancelled))
                }
            default:
                break
            }
        }

        newListener.newConnectionHandler = { [weak self] incoming in
            self?.handleIncomingLocalConnection(incoming)
        }

        newListener.start(queue: queue)
    }

    private func handleIncomingLocalConnection(_ incoming: NWConnection) {
        guard !stopped else {
            incoming.cancel()
            return
        }
        guard let session = activeSession, session.isActive else {
            incoming.cancel()
            return
        }

        let bridge = ProxiedConnection(
            localConnection: incoming,
            session: session,
            queue: queue
        ) { [weak self] connectionId in
            guard let self else { return }
            self.queue.async {
                self.activeConnections.removeValue(forKey: connectionId)
            }
        }
        activeConnections[bridge.id] = bridge
        bridge.start()
    }
}

/// Small thread-safe one-shot latch for safely resuming async continuations.
internal final class LockedFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var flag = false

    var isSet: Bool {
        lock.lock()
        defer { lock.unlock() }
        return flag
    }

    func trySet() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        if flag { return false }
        flag = true
        return true
    }
}
