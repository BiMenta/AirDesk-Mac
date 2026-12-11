import Dispatch
import Foundation
import Network

/// Errors emitted by `USBListenerService`.
public enum USBListenerError: Error, Sendable, LocalizedError {
    case failed(String)
    case cancelled
    case invalidPort

    public var errorDescription: String? {
        switch self {
        case .failed(let message):
            return "USB listener failed: \(message)"
        case .cancelled:
            return "USB listener cancelled"
        case .invalidPort:
            return "Unable to determine bound USB listener port"
        }
    }
}

/// Loopback TCP listener bound to `127.0.0.1:18725` (configurable for tests) that accepts
/// incoming Mac `usbmuxd` tunnel connections and exposes a high-priority `.usb` `MuxClientSession`.
public final class USBListenerService: @unchecked Sendable {
    /// Fixed iPad loopback TCP port dialed by Mac's `ios_usb_manager.py` via Apple `usbmuxd`.
    public static let defaultPort: UInt16 = 18725

    public let configuredPort: UInt16
    private let heartbeatInterval: TimeInterval
    private let pongTimeout: TimeInterval
    private let sendClientHello: Bool

    private let queue = DispatchQueue(label: "com.airdesk.usb-listener", qos: .userInitiated)
    private let lock = NSLock()

    private var listener: NWListener?
    private var _listeningPort: UInt16?
    private var _currentSession: MuxClientSession?
    private var pendingSessions: [UUID: MuxClientSession] = [:]
    private var stopped = false

    /// Fired when a Mac connects over USB (`usbmuxd`) and the `.usb` session becomes `.ready`.
    public var onSessionConnected: (@Sendable (MuxClientSession) -> Void)?

    /// Fired when the active `.usb` session closes (so coordinator can fail over to `.awdl`).
    public var onSessionDisconnected: (@Sendable (UUID, String?) -> Void)?

    public var listeningPort: UInt16? {
        lock.lock()
        defer { lock.unlock() }
        return _listeningPort
    }

    public var currentSession: MuxClientSession? {
        lock.lock()
        defer { lock.unlock() }
        return _currentSession
    }

    public var isListening: Bool {
        listeningPort != nil
    }

    public init(
        port: UInt16 = USBListenerService.defaultPort,
        heartbeatInterval: TimeInterval = MuxConstants.defaultHeartbeatInterval,
        pongTimeout: TimeInterval = MuxConstants.defaultPongTimeout,
        sendClientHello: Bool = true
    ) {
        self.configuredPort = port
        self.heartbeatInterval = heartbeatInterval
        self.pongTimeout = pongTimeout
        self.sendClientHello = sendClientHello
    }

    deinit {
        stop()
    }

    /// Starts listening on `127.0.0.1:<configuredPort>` asynchronously and returns the bound port.
    public func start() async throws -> UInt16 {
        try await withCheckedThrowingContinuation { continuation in
            let resumed = LockedFlag()
            start { result in
                guard resumed.trySet() else { return }
                continuation.resume(with: result)
            }
        }
    }

    /// Starts listening on `127.0.0.1:<configuredPort>` and invokes `onReady` when bound.
    public func start(onReady: (@Sendable (Result<UInt16, Error>) -> Void)? = nil) {
        queue.async { [weak self] in
            guard let self else { return }
            self.stopped = false

            let tcpOptions = NWProtocolTCP.Options()
            tcpOptions.noDelay = true
            tcpOptions.enableKeepalive = true
            tcpOptions.keepaliveIdle = 10
            tcpOptions.keepaliveInterval = 3
            tcpOptions.keepaliveCount = 3

            let params = NWParameters(tls: nil, tcp: tcpOptions)
            params.allowLocalEndpointReuse = true
            let nwPort: NWEndpoint.Port = (self.configuredPort == 0)
                ? .any
                : (NWEndpoint.Port(rawValue: self.configuredPort) ?? .any)
            params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: nwPort)

            let newListener: NWListener
            do {
                newListener = try NWListener(using: params)
            } catch {
                onReady?(.failure(error))
                return
            }

            self.listener?.cancel()
            self.listener = newListener

            let deliveredReady = LockedFlag()

            newListener.stateUpdateHandler = { [weak self, weak newListener] state in
                guard let self, let newListener, self.listener === newListener else { return }
                switch state {
                case .ready:
                    if let bound = newListener.port?.rawValue, bound > 0 {
                        self.lock.lock()
                        self._listeningPort = bound
                        self.lock.unlock()
                        if deliveredReady.trySet() {
                            onReady?(.success(bound))
                        }
                    } else if deliveredReady.trySet() {
                        onReady?(.failure(USBListenerError.invalidPort))
                    }
                case .failed(let error):
                    self.lock.lock()
                    self._listeningPort = nil
                    self.lock.unlock()
                    if deliveredReady.trySet() {
                        onReady?(.failure(USBListenerError.failed("\(error)")))
                    }
                case .cancelled:
                    self.lock.lock()
                    self._listeningPort = nil
                    self.lock.unlock()
                    if deliveredReady.trySet() {
                        onReady?(.failure(USBListenerError.cancelled))
                    }
                default:
                    break
                }
            }

            newListener.newConnectionHandler = { [weak self] incoming in
                self?.handleIncomingUSBConnection(incoming)
            }

            newListener.start(queue: self.queue)
        }
    }

    /// Stops the USB listener and closes any active `.usb` session.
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
            let existing = self._currentSession
            self._currentSession = nil
            let pending = Array(self.pendingSessions.values)
            self.pendingSessions.removeAll()
            self.lock.unlock()

            existing?.close(reason: "usb_listener_stopped")
            for session in pending {
                session.close(reason: "usb_listener_stopped")
            }
        }
    }

    // MARK: - Private

    private func handleIncomingUSBConnection(_ incoming: NWConnection) {
        guard !stopped else {
            incoming.cancel()
            return
        }

        let session = MuxClientSession(
            connection: incoming,
            transportMode: .usb,
            heartbeatInterval: heartbeatInterval,
            pongTimeout: pongTimeout,
            sendClientHello: sendClientHello
        )

        let sessionId = session.id
        lock.lock()
        pendingSessions[sessionId] = session
        lock.unlock()

        session.onStateChange = { [weak self] newState in
            guard let self else { return }
            switch newState {
            case .ready:
                var previous: MuxClientSession?
                var promoted: MuxClientSession?
                self.lock.lock()
                promoted = self.pendingSessions.removeValue(forKey: sessionId)
                if let promoted {
                    if self._currentSession?.id != sessionId {
                        previous = self._currentSession
                        self._currentSession = promoted
                    }
                }
                self.lock.unlock()

                previous?.close(reason: "usb_replaced_by_new_connection")
                if let promoted {
                    self.onSessionConnected?(promoted)
                }

            case .closed(let reason):
                var wasCurrent = false
                self.lock.lock()
                self.pendingSessions.removeValue(forKey: sessionId)
                if self._currentSession?.id == sessionId {
                    self._currentSession = nil
                    wasCurrent = true
                }
                self.lock.unlock()

                if wasCurrent {
                    self.onSessionDisconnected?(sessionId, reason)
                }

            case .idle, .connecting:
                break
            }
        }

        session.start()
    }
}
