import Foundation

public struct AiTaskDTO: Equatable, Sendable, Decodable {
    public let id: String
    public let provider: String
    public let label: String
    public let status: String
    public let summary: String
    public let touchedFiles: [String]
    public let needsAttention: Bool
    public let alertSeq: Int

    public init(
        id: String,
        provider: String = "custom",
        label: String = "",
        status: String = "",
        summary: String = "",
        touchedFiles: [String] = [],
        needsAttention: Bool = false,
        alertSeq: Int = 0
    ) {
        self.id = id
        self.provider = provider
        self.label = label
        self.status = status
        self.summary = summary
        self.touchedFiles = touchedFiles
        self.needsAttention = needsAttention
        self.alertSeq = alertSeq
    }

    private enum CodingKeys: String, CodingKey {
        case id
        case provider
        case label
        case status
        case summary
        case touchedFiles
        case touched_files
        case changedFiles
        case changed_files
        case needsAttention
        case needs_attention
        case alertSeq
        case alert_seq
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decode(String.self, forKey: .id)) ?? ""
        provider = (try? c.decode(String.self, forKey: .provider)) ?? "custom"
        label = (try? c.decode(String.self, forKey: .label)) ?? ""
        status = (try? c.decode(String.self, forKey: .status)) ?? ""
        summary = (try? c.decode(String.self, forKey: .summary)) ?? ""

        if let files = try? c.decode([String].self, forKey: .touchedFiles) {
            touchedFiles = files
        } else if let files = try? c.decode([String].self, forKey: .touched_files) {
            touchedFiles = files
        } else if let files = try? c.decode([String].self, forKey: .changedFiles) {
            touchedFiles = files
        } else if let files = try? c.decode([String].self, forKey: .changed_files) {
            touchedFiles = files
        } else {
            touchedFiles = []
        }

        if let attention = try? c.decode(Bool.self, forKey: .needsAttention) {
            needsAttention = attention
        } else if let attention = try? c.decode(Bool.self, forKey: .needs_attention) {
            needsAttention = attention
        } else {
            needsAttention = false
        }

        if let seq = try? c.decode(Int.self, forKey: .alertSeq) {
            alertSeq = seq
        } else if let seq = try? c.decode(Int.self, forKey: .alert_seq) {
            alertSeq = seq
        } else {
            alertSeq = 0
        }
    }
}

public struct AiStateEnvelopeDTO: Equatable, Sendable, Decodable {
    public let tasks: [AiTaskDTO]

    public init(tasks: [AiTaskDTO] = []) {
        self.tasks = tasks
    }

    private enum CodingKeys: String, CodingKey {
        case tasks
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        tasks = (try? c.decode([AiTaskDTO].self, forKey: .tasks)) ?? []
    }
}

public struct ConnectionMetaDTO: Equatable, Sendable, Decodable {
    public let usbConnected: Bool
    public let deviceModel: String?
    public let port: Int
    public let tabletEcoMode: Bool
    public let tabletEcoApplied: Bool
    public let ipadConnected: Bool
    public let ipadTransport: String
    public let awdlReady: Bool
    public let awdlServiceName: String

    public init(
        usbConnected: Bool = false,
        deviceModel: String? = nil,
        port: Int = AppConfig.defaultPort,
        tabletEcoMode: Bool = false,
        tabletEcoApplied: Bool = false,
        ipadConnected: Bool = false,
        ipadTransport: String = "",
        awdlReady: Bool = false,
        awdlServiceName: String = ""
    ) {
        self.usbConnected = usbConnected
        self.deviceModel = deviceModel
        self.port = port
        self.tabletEcoMode = tabletEcoMode
        self.tabletEcoApplied = tabletEcoApplied
        self.ipadConnected = ipadConnected
        self.ipadTransport = ipadTransport
        self.awdlReady = awdlReady
        self.awdlServiceName = awdlServiceName
    }

    private enum CodingKeys: String, CodingKey {
        case usbConnected
        case deviceModel
        case port
        case tabletEcoMode
        case tabletEcoApplied
        case ipadConnected
        case ipadTransport
        case awdlReady
        case awdlServiceName
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        usbConnected = (try? c.decode(Bool.self, forKey: .usbConnected)) ?? false
        deviceModel = try? c.decodeIfPresent(String.self, forKey: .deviceModel)
        port = (try? c.decode(Int.self, forKey: .port)) ?? AppConfig.defaultPort
        tabletEcoMode = (try? c.decode(Bool.self, forKey: .tabletEcoMode)) ?? false
        tabletEcoApplied = (try? c.decode(Bool.self, forKey: .tabletEcoApplied)) ?? false
        ipadConnected = (try? c.decode(Bool.self, forKey: .ipadConnected)) ?? false
        ipadTransport = (try? c.decode(String.self, forKey: .ipadTransport)) ?? ""
        awdlReady = (try? c.decode(Bool.self, forKey: .awdlReady)) ?? false
        awdlServiceName = (try? c.decode(String.self, forKey: .awdlServiceName)) ?? ""
    }
}

public struct AirDeskSnapshotResponse: Equatable, Sendable, Decodable {
    public let ai: AiStateEnvelopeDTO
    public let meta: ConnectionMetaDTO

    public init(ai: AiStateEnvelopeDTO = AiStateEnvelopeDTO(), meta: ConnectionMetaDTO = ConnectionMetaDTO()) {
        self.ai = ai
        self.meta = meta
    }

    private enum CodingKeys: String, CodingKey {
        case ai
        case meta
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ai = (try? c.decode(AiStateEnvelopeDTO.self, forKey: .ai)) ?? AiStateEnvelopeDTO()
        meta = (try? c.decode(ConnectionMetaDTO.self, forKey: .meta)) ?? ConnectionMetaDTO()
    }
}

public struct LanInfoResponse: Equatable, Sendable, Decodable {
    public let host: String
    public let port: Int
    public let lanEnabled: Bool
    public let pin: String
    public let bonjourUrl: String?
    public let lanUrls: [String]
    public let usbBridgeUrls: [String]
    public let recommendedUrl: String
    public let awdlReady: Bool
    public let awdlServiceName: String
    public let ipadConnected: Bool
    public let ipadTransport: String

    public init(
        host: String = "127.0.0.1",
        port: Int = AppConfig.defaultPort,
        lanEnabled: Bool = false,
        pin: String = "",
        bonjourUrl: String? = nil,
        lanUrls: [String] = [],
        usbBridgeUrls: [String] = [],
        recommendedUrl: String = "",
        awdlReady: Bool = false,
        awdlServiceName: String = "",
        ipadConnected: Bool = false,
        ipadTransport: String = ""
    ) {
        self.host = host
        self.port = port
        self.lanEnabled = lanEnabled
        self.pin = pin
        self.bonjourUrl = bonjourUrl
        self.lanUrls = lanUrls
        self.usbBridgeUrls = usbBridgeUrls
        self.recommendedUrl = recommendedUrl
        self.awdlReady = awdlReady
        self.awdlServiceName = awdlServiceName
        self.ipadConnected = ipadConnected
        self.ipadTransport = ipadTransport
    }

    private enum CodingKeys: String, CodingKey {
        case host
        case port
        case lanEnabled
        case pin
        case bonjourUrl
        case lanUrls
        case usbBridgeUrls
        case recommendedUrl
        case awdlReady
        case awdlServiceName
        case ipadConnected
        case ipadTransport
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        host = (try? c.decode(String.self, forKey: .host)) ?? "127.0.0.1"
        port = (try? c.decode(Int.self, forKey: .port)) ?? AppConfig.defaultPort
        lanEnabled = (try? c.decode(Bool.self, forKey: .lanEnabled)) ?? false
        pin = (try? c.decode(String.self, forKey: .pin)) ?? ""
        bonjourUrl = try? c.decodeIfPresent(String.self, forKey: .bonjourUrl)
        lanUrls = (try? c.decode([String].self, forKey: .lanUrls)) ?? []
        usbBridgeUrls = (try? c.decode([String].self, forKey: .usbBridgeUrls)) ?? []
        recommendedUrl = (try? c.decode(String.self, forKey: .recommendedUrl)) ?? ""
        awdlReady = (try? c.decode(Bool.self, forKey: .awdlReady)) ?? false
        awdlServiceName = (try? c.decode(String.self, forKey: .awdlServiceName)) ?? ""
        ipadConnected = (try? c.decode(Bool.self, forKey: .ipadConnected)) ?? false
        ipadTransport = (try? c.decode(String.self, forKey: .ipadTransport)) ?? ""
    }
}

public struct AgentAlertNotification: Equatable, Sendable {
    public let taskId: String
    public let provider: String
    public let status: String
    public let alertSeq: Int
    public let title: String
    public let subtitle: String
    public let body: String
    public let sound: String

    public init(
        taskId: String,
        provider: String,
        status: String,
        alertSeq: Int,
        title: String,
        subtitle: String,
        body: String,
        sound: String
    ) {
        self.taskId = taskId
        self.provider = provider
        self.status = status
        self.alertSeq = alertSeq
        self.title = title
        self.subtitle = subtitle
        self.body = body
        self.sound = sound
    }
}

public final class AgentAlertTracker: @unchecked Sendable {
    private static let providerLabels: [String: String] = [
        "antigravity": "Antigravity",
        "codex": "Codex",
        "claude": "Claude Code",
        "custom": "Agent",
    ]

    private static let alertMeta: [String: (statusText: String, sound: String)] = [
        "completed": ("任务已完成", "Glass"),
        "waiting_user": ("等待你确认", "Ping"),
        "error": ("执行出错", "Basso"),
    ]

    private let mutex = NSLock()
    private var _enabled: Bool
    private var _primed: Bool = false
    private var seenAlertSeq: [String: Int] = [:]

    public init(enabled: Bool = true) {
        self._enabled = enabled
    }

    public var enabled: Bool {
        get {
            mutex.lock()
            defer { mutex.unlock() }
            return _enabled
        }
        set {
            mutex.lock()
            _enabled = newValue
            mutex.unlock()
        }
    }

    public var isPrimed: Bool {
        mutex.lock()
        defer { mutex.unlock() }
        return _primed
    }

    public func reprime() {
        mutex.lock()
        _primed = false
        mutex.unlock()
    }

    public func process(snapshot: AirDeskSnapshotResponse) -> [AgentAlertNotification] {
        process(tasks: snapshot.ai.tasks)
    }

    public func process(tasks: [AiTaskDTO]) -> [AgentAlertNotification] {
        mutex.lock()
        defer { mutex.unlock() }

        if !_primed {
            for task in tasks where !task.id.isEmpty {
                let prev = seenAlertSeq[task.id] ?? 0
                seenAlertSeq[task.id] = max(prev, task.alertSeq)
            }
            _primed = true
            return []
        }

        var alerts: [AgentAlertNotification] = []
        for task in tasks where !task.id.isEmpty {
            guard task.needsAttention,
                  let meta = Self.alertMeta[task.status],
                  task.alertSeq > (seenAlertSeq[task.id] ?? 0)
            else {
                continue
            }

            seenAlertSeq[task.id] = task.alertSeq
            guard _enabled else {
                continue
            }

            let providerLabel = Self.providerLabels[task.provider.lowercased()] ?? "Agent"
            let title = "\(providerLabel) · \(meta.statusText)"
            let label = task.label.trimmingCharacters(in: .whitespacesAndNewlines)
            let summary = task.summary.trimmingCharacters(in: .whitespacesAndNewlines)
            let subtitle = label
            let baseBody = summary.isEmpty ? label : summary
            let body: String
            if task.touchedFiles.isEmpty {
                body = baseBody
            } else {
                body = "\(baseBody)（改动 \(task.touchedFiles.count) 个文件）"
            }

            alerts.append(
                AgentAlertNotification(
                    taskId: task.id,
                    provider: task.provider,
                    status: task.status,
                    alertSeq: task.alertSeq,
                    title: title,
                    subtitle: subtitle,
                    body: body,
                    sound: meta.sound
                )
            )
        }
        return alerts
    }

    public static func decodeSnapshot(from data: Data) throws -> AirDeskSnapshotResponse {
        try JSONDecoder().decode(AirDeskSnapshotResponse.self, from: data)
    }

    public static func decodeLanInfo(from data: Data) throws -> LanInfoResponse {
        try JSONDecoder().decode(LanInfoResponse.self, from: data)
    }
}
