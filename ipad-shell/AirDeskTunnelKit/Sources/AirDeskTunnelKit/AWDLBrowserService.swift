import Dispatch
import Foundation
import Network

/// A Mac advertising `_airdesk._tcp` over Bonjour / Apple AWDL Peer-to-Peer Wi-Fi.
public struct DiscoveredMac: Identifiable, Hashable, @unchecked Sendable {
    public let id: String
    public let name: String
    public let host: String
    public let port: UInt16?
    public let tlsMode: String
    public let protocolVersion: String
    public let endpoint: NWEndpoint

    public init(
        id: String,
        name: String,
        host: String,
        port: UInt16? = nil,
        tlsMode: String = "psk",
        protocolVersion: String = "1",
        endpoint: NWEndpoint
    ) {
        self.id = id
        self.name = name
        self.host = host
        self.port = port
        self.tlsMode = tlsMode
        self.protocolVersion = protocolVersion
        self.endpoint = endpoint
    }
}

/// Discovers `_airdesk._tcp` Macs via `NWBrowser` (`includePeerToPeer = true`) and dials
/// authenticated TLS-PSK `MuxClientSession` connections over Apple AWDL / local network.
public final class AWDLBrowserService: @unchecked Sendable {
    private let serviceType: String
    private let domain: String?
    private let includePeerToPeer: Bool
    private let queue = DispatchQueue(label: "com.airdesk.awdl-browser", qos: .userInitiated)
    private let lock = NSLock()

    private var browser: NWBrowser?
    private var _discoveredMacs: [DiscoveredMac] = []

    public var onMacsChanged: (@Sendable ([DiscoveredMac]) -> Void)?
    public var onStateChanged: (@Sendable (NWBrowser.State) -> Void)?

    public var discoveredMacs: [DiscoveredMac] {
        lock.lock()
        defer { lock.unlock() }
        return _discoveredMacs
    }

    public init(
        serviceType: String = TLSPSKConfig.serviceType,
        domain: String? = nil,
        includePeerToPeer: Bool = true
    ) {
        self.serviceType = serviceType
        self.domain = domain
        self.includePeerToPeer = includePeerToPeer
    }

    deinit {
        stop()
    }

    /// Starts browsing `_airdesk._tcp` with Apple AWDL P2P enabled.
    public func start() {
        queue.async { [weak self] in
            guard let self else { return }
            self.browser?.cancel()

            let params = NWParameters()
            params.includePeerToPeer = self.includePeerToPeer

            let descriptor = NWBrowser.Descriptor.bonjourWithTXTRecord(
                type: self.serviceType,
                domain: self.domain
            )
            let newBrowser = NWBrowser(for: descriptor, using: params)
            self.browser = newBrowser

            newBrowser.stateUpdateHandler = { [weak self] state in
                self?.onStateChanged?(state)
            }

            newBrowser.browseResultsChangedHandler = { [weak self] results, _ in
                self?.handleBrowseResults(results)
            }

            newBrowser.start(queue: self.queue)
        }
    }

    /// Stops browsing and clears the discovered list.
    public func stop() {
        queue.async { [weak self] in
            guard let self else { return }
            self.browser?.stateUpdateHandler = nil
            self.browser?.browseResultsChangedHandler = nil
            self.browser?.cancel()
            self.browser = nil

            self.lock.lock()
            let hadItems = !self._discoveredMacs.isEmpty
            self._discoveredMacs = []
            self.lock.unlock()

            if hadItems {
                self.onMacsChanged?([])
            }
        }
    }

    /// Connects to a discovered Mac via TLS-PSK (`includePeerToPeer = true`) and returns a started `.awdl` session.
    public func connect(
        to mac: DiscoveredMac,
        pin: String,
        includePeerToPeer: Bool? = nil,
        heartbeatInterval: TimeInterval = MuxConstants.defaultHeartbeatInterval,
        pongTimeout: TimeInterval = MuxConstants.defaultPongTimeout,
        sendClientHello: Bool = true
    ) -> MuxClientSession {
        connect(
            endpoint: mac.endpoint,
            pin: pin,
            includePeerToPeer: includePeerToPeer ?? self.includePeerToPeer,
            heartbeatInterval: heartbeatInterval,
            pongTimeout: pongTimeout,
            sendClientHello: sendClientHello
        )
    }

    /// Connects to an arbitrary `NWEndpoint` via TLS-PSK and returns an unstarted `.awdl` `MuxClientSession`.
    /// Call `session.start()` after attaching callbacks (`onStateChange`, `onHello`, `onRTT`).
    public func connect(
        endpoint: NWEndpoint,
        pin: String,
        includePeerToPeer: Bool = true,
        heartbeatInterval: TimeInterval = MuxConstants.defaultHeartbeatInterval,
        pongTimeout: TimeInterval = MuxConstants.defaultPongTimeout,
        sendClientHello: Bool = true
    ) -> MuxClientSession {
        let params = TLSPSKConfig.makeAWDLClientParameters(
            pin: pin,
            includePeerToPeer: includePeerToPeer
        )
        let connection = NWConnection(to: endpoint, using: params)
        return MuxClientSession(
            connection: connection,
            transportMode: .awdl,
            heartbeatInterval: heartbeatInterval,
            pongTimeout: pongTimeout,
            sendClientHello: sendClientHello
        )
    }

    /// Parses a single `NWBrowser.Result` into a `DiscoveredMac` (exposed internally for testing).
    public static func makeDiscoveredMac(from result: NWBrowser.Result) -> DiscoveredMac? {
        guard case .service(let name, let type, let domain, _) = result.endpoint else {
            return nil
        }

        var host = name
        var port: UInt16?
        var tlsMode = "psk"
        var version = "1"

        if case .bonjour(let txt) = result.metadata {
            if let txtHost = extractTXTString(txt, key: "host"), !txtHost.isEmpty {
                host = txtHost
            }
            if let txtPort = extractTXTString(txt, key: "port"), let parsed = UInt16(txtPort) {
                port = parsed
            }
            if let txtTLS = extractTXTString(txt, key: "tls"), !txtTLS.isEmpty {
                tlsMode = txtTLS
            }
            if let txtVer = extractTXTString(txt, key: "v"), !txtVer.isEmpty {
                version = txtVer
            }
        }

        let stableId = "\(name)|\(type)|\(domain)"
        return DiscoveredMac(
            id: stableId,
            name: name,
            host: host,
            port: port,
            tlsMode: tlsMode,
            protocolVersion: version,
            endpoint: result.endpoint
        )
    }

    // MARK: - Private

    private func handleBrowseResults(_ results: Set<NWBrowser.Result>) {
        var uniqueById: [String: DiscoveredMac] = [:]
        for result in results {
            if let mac = Self.makeDiscoveredMac(from: result) {
                uniqueById[mac.id] = mac
            }
        }

        let sorted = uniqueById.values.sorted {
            $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending
        }

        lock.lock()
        let changed = (_discoveredMacs != sorted)
        _discoveredMacs = sorted
        lock.unlock()

        if changed {
            onMacsChanged?(sorted)
        }
    }

    private static func extractTXTString(_ txt: NWTXTRecord, key: String) -> String? {
        switch txt.getEntry(for: key) {
        case .string(let value):
            return value
        case .data(let data):
            return String(data: data, encoding: .utf8)
        default:
            return nil
        }
    }
}
