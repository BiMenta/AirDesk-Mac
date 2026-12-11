import Foundation
@preconcurrency import Network

/// Events emitted by `BridgeServer` during its lifecycle.
public enum BridgeEvent: Sendable, Equatable {
    case listening(port: UInt16, service: String, name: String, p2p: Bool)
    case peerConnected(count: Int)
    case peerDisconnected(count: Int)
    case stopped
    case error(String)
}

/// Configuration for `BridgeServer`.
public struct BridgeServerConfiguration: Sendable, Equatable {
    public let targetPort: UInt16
    public let pin: String
    public let serviceName: String
    public let listenPort: UInt16
    public let includePeerToPeer: Bool
    public let advertiseBonjour: Bool

    public init(
        targetPort: UInt16 = 18720,
        pin: String,
        serviceName: String,
        listenPort: UInt16 = 0,
        includePeerToPeer: Bool = true,
        advertiseBonjour: Bool = true
    ) {
        self.targetPort = targetPort
        self.pin = pin
        self.serviceName = serviceName
        self.listenPort = listenPort
        self.includePeerToPeer = includePeerToPeer
        self.advertiseBonjour = advertiseBonjour
    }
}

/// Native macOS AWDL Peer-to-Peer + TLS-PSK multiplexed bridge listener.
public final class BridgeServer: @unchecked Sendable {
    private let config: BridgeServerConfiguration
    private let onEvent: @Sendable (BridgeEvent) -> Void
    private let queue = DispatchQueue(label: "com.airdesk.bridge.server")

    private var listener: NWListener?
    private var nextSessionId: UInt64 = 1
    private var pendingSessions: [UInt64: MuxServerSession] = [:]
    private var readySessions: [UInt64: MuxServerSession] = [:]
    private var boundPort: UInt16?
    private var didEmitListening = false
    private var isStopped = false

    public init(
        configuration: BridgeServerConfiguration,
        onEvent: @escaping @Sendable (BridgeEvent) -> Void
    ) {
        self.config = configuration
        self.onEvent = onEvent
    }

    /// The bound TCP port once the listener reaches `.ready`.
    public var listeningPort: UInt16? {
        queue.sync { boundPort }
    }

    /// Number of currently authenticated connected peers.
    public var connectedPeerCount: Int {
        queue.sync { readySessions.count }
    }

    /// Total number of open upstream streams across all authenticated peers.
    public var totalActiveStreamCount: Int {
        let sessions = queue.sync { Array(readySessions.values) }
        return sessions.reduce(0) { $0 + $1.activeStreamCount }
    }

    /// Starts the `NWListener` with TLS-PSK and optional Bonjour `_airdesk._tcp` advertisement.
    public func start() throws {
        let parameters = TLSPSKConfig.makeTLSParameters(
            pin: config.pin,
            includePeerToPeer: config.includePeerToPeer
        )

        let nwListener: NWListener
        if config.listenPort == 0 {
            nwListener = try NWListener(using: parameters, on: .any)
        } else {
            guard let fixedPort = NWEndpoint.Port(rawValue: config.listenPort) else {
                throw NSError(
                    domain: "AirDeskBridge",
                    code: 1,
                    userInfo: [NSLocalizedDescriptionKey: "Invalid listen port: \(config.listenPort)"]
                )
            }
            nwListener = try NWListener(using: parameters, on: fixedPort)
        }

        if config.advertiseBonjour {
            let txt = TLSPSKConfig.makeTXTRecord(
                serviceName: config.serviceName,
                targetPort: config.targetPort
            )
            nwListener.service = NWListener.Service(
                name: config.serviceName,
                type: TLSPSKConfig.serviceType,
                domain: nil,
                txtRecord: txt
            )
        }

        queue.sync {
            guard !isStopped else {
                nwListener.cancel()
                return
            }

            self.listener = nwListener

            nwListener.stateUpdateHandler = { [weak self] state in
                guard let self, !self.isStopped else { return }

                switch state {
                case .ready:
                    guard !self.didEmitListening else { return }
                    self.didEmitListening = true
                    let port = nwListener.port?.rawValue ?? self.config.listenPort
                    self.boundPort = port
                    self.onEvent(
                        .listening(
                            port: port,
                            service: TLSPSKConfig.serviceType,
                            name: self.config.serviceName,
                            p2p: self.config.includePeerToPeer
                        )
                    )
                case .failed(let error):
                    self.onEvent(.error("Listener failed: \(error.localizedDescription)"))
                    self.stopOnQueue(emitStopped: false)
                default:
                    break
                }
            }

            nwListener.newConnectionHandler = { [weak self] connection in
                guard let self else {
                    connection.cancel()
                    return
                }
                self.acceptConnectionOnQueue(connection)
            }

            nwListener.start(queue: queue)
        }
    }

    /// Stops the listener, closes all peer sessions (and their upstream sockets), and emits `.stopped`.
    public func stop() {
        queue.sync {
            stopOnQueue(emitStopped: true)
        }
    }

    // MARK: - Internal (server queue only)

    private func acceptConnectionOnQueue(_ connection: NWConnection) {
        guard !isStopped else {
            connection.cancel()
            return
        }

        let id = nextSessionId
        nextSessionId += 1

        let session = MuxServerSession(
            sessionId: id,
            peerConnection: connection,
            targetPort: config.targetPort,
            onReady: { [weak self] readySession in
                self?.queue.async { [weak self] in
                    guard let self, !self.isStopped else {
                        readySession.close()
                        return
                    }
                    self.pendingSessions.removeValue(forKey: readySession.sessionId)
                    self.readySessions[readySession.sessionId] = readySession
                    self.onEvent(.peerConnected(count: self.readySessions.count))
                }
            },
            onClosed: { [weak self] closedSession, wasReady in
                self?.queue.async { [weak self] in
                    guard let self else { return }
                    self.pendingSessions.removeValue(forKey: closedSession.sessionId)
                    let removedReady = self.readySessions.removeValue(forKey: closedSession.sessionId) != nil
                    if (wasReady || removedReady) && !self.isStopped {
                        self.onEvent(.peerDisconnected(count: self.readySessions.count))
                    }
                }
            }
        )

        pendingSessions[id] = session
        session.start()
    }

    private func stopOnQueue(emitStopped: Bool) {
        guard !isStopped else { return }
        isStopped = true

        listener?.stateUpdateHandler = nil
        listener?.newConnectionHandler = nil
        listener?.cancel()
        listener = nil

        let sessionsToClose = Array(pendingSessions.values) + Array(readySessions.values)
        pendingSessions.removeAll()
        readySessions.removeAll()

        for session in sessionsToClose {
            session.close()
        }

        if emitStopped {
            onEvent(.stopped)
        }
    }
}
