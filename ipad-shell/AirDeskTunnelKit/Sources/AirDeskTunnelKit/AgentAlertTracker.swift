import Foundation

/// Represents an Agent task alert event decoded from either the `WKWebView` JS bridge payload
/// or a backend `/api/snapshot` `ai.tasks[]` entry.
public struct AgentNotificationEvent: Codable, Equatable, Sendable {
    public let id: String
    public let provider: String
    public let label: String
    public let status: String
    public let summary: String
    public let alertSeq: Int
    public let needsAttention: Bool
    public let updatedAt: Int64
    public let changedFilesCount: Int

    public init(
        id: String,
        provider: String = "custom",
        label: String = "",
        status: String,
        summary: String = "",
        alertSeq: Int = 0,
        needsAttention: Bool = true,
        updatedAt: Int64 = 0,
        changedFilesCount: Int = 0
    ) {
        self.id = id
        self.provider = provider
        self.label = label
        self.status = status
        self.summary = summary
        self.alertSeq = alertSeq
        self.needsAttention = needsAttention
        self.updatedAt = updatedAt
        self.changedFilesCount = max(0, changedFilesCount)
    }

    private enum CodingKeys: String, CodingKey {
        case id
        case provider
        case label
        case status
        case summary
        case alertSeq
        case alertSeqSnake = "alert_seq"
        case needsAttention
        case needsAttentionSnake = "needs_attention"
        case updatedAt
        case updatedAtSnake = "updated_at"
        case changedFilesCount
        case changedFilesCountSnake = "changed_files_count"
        case changedFiles
        case changedFilesSnake = "changed_files"
        case touchedFiles
        case touchedFilesSnake = "touched_files"
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)

        self.id = try container.decode(String.self, forKey: .id)
        self.provider = try container.decodeIfPresent(String.self, forKey: .provider) ?? "custom"
        self.label = try container.decodeIfPresent(String.self, forKey: .label) ?? ""
        self.status = try container.decode(String.self, forKey: .status)
        self.summary = try container.decodeIfPresent(String.self, forKey: .summary) ?? ""

        if let seq = try container.decodeIfPresent(Int.self, forKey: .alertSeq) {
            self.alertSeq = seq
        } else if let seq = try container.decodeIfPresent(Int.self, forKey: .alertSeqSnake) {
            self.alertSeq = seq
        } else {
            self.alertSeq = 0
        }

        if let attention = try container.decodeIfPresent(Bool.self, forKey: .needsAttention) {
            self.needsAttention = attention
        } else if let attention = try container.decodeIfPresent(Bool.self, forKey: .needsAttentionSnake) {
            self.needsAttention = attention
        } else {
            // JS bridge payloads omit `needsAttention` because JS already filtered to alertable tasks.
            self.needsAttention = true
        }

        self.updatedAt = Self.decodeTimestamp(from: container, keys: [.updatedAt, .updatedAtSnake])

        if let explicitCount = try container.decodeIfPresent(Int.self, forKey: .changedFilesCount) {
            self.changedFilesCount = max(0, explicitCount)
        } else if let explicitCount = try container.decodeIfPresent(Int.self, forKey: .changedFilesCountSnake) {
            self.changedFilesCount = max(0, explicitCount)
        } else if let changedFiles = try container.decodeIfPresent([String].self, forKey: .changedFiles) {
            self.changedFilesCount = changedFiles.count
        } else if let changedFiles = try container.decodeIfPresent([String].self, forKey: .changedFilesSnake) {
            self.changedFilesCount = changedFiles.count
        } else if let touchedFiles = try container.decodeIfPresent([String].self, forKey: .touchedFiles) {
            self.changedFilesCount = touchedFiles.count
        } else if let touchedFiles = try container.decodeIfPresent([String].self, forKey: .touchedFilesSnake) {
            self.changedFilesCount = touchedFiles.count
        } else {
            self.changedFilesCount = 0
        }
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(id, forKey: .id)
        try container.encode(provider, forKey: .provider)
        try container.encode(label, forKey: .label)
        try container.encode(status, forKey: .status)
        try container.encode(summary, forKey: .summary)
        try container.encode(alertSeq, forKey: .alertSeq)
        try container.encode(needsAttention, forKey: .needsAttention)
        try container.encode(updatedAt, forKey: .updatedAt)
        try container.encode(changedFilesCount, forKey: .changedFilesCount)
    }

    private static func decodeTimestamp(
        from container: KeyedDecodingContainer<CodingKeys>,
        keys: [CodingKeys]
    ) -> Int64 {
        for key in keys {
            if let value = try? container.decodeIfPresent(Int64.self, forKey: key) {
                return value
            }
            if let doubleValue = try? container.decodeIfPresent(Double.self, forKey: key) {
                return Int64(doubleValue.rounded())
            }
        }
        return 0
    }
}

/// Platform-independent notification payload formatted for `UNUserNotificationCenter`.
public struct FormattedNotification: Equatable, Sendable {
    public let identifier: String
    public let threadIdentifier: String
    public let taskId: String
    public let title: String
    public let subtitle: String
    public let body: String
    public let isTimeSensitive: Bool

    public init(
        identifier: String,
        threadIdentifier: String,
        taskId: String,
        title: String,
        subtitle: String,
        body: String,
        isTimeSensitive: Bool
    ) {
        self.identifier = identifier
        self.threadIdentifier = threadIdentifier
        self.taskId = taskId
        self.title = title
        self.subtitle = subtitle
        self.body = body
        self.isTimeSensitive = isTimeSensitive
    }
}

/// Thread-safe deduplicator and formatter shared between the `WKWebView` JS bridge and native
/// background `/api/snapshot` polling so neither source can double-fire or spam on initial load.
public final class AgentAlertTracker: @unchecked Sendable {
    public static let threadIdentifier = "airdesk-ai"

    private static let maxBodySummaryLength = 180

    private let lock = NSLock()
    private var seenAlertSeq: [String: Int] = [:]
    private var primed = false

    public init() {}

    /// Whether the tracker has processed its initial snapshot priming pass.
    public var isPrimed: Bool {
        lock.lock()
        defer { lock.unlock() }
        return primed
    }

    /// Returns the highest `alertSeq` recorded for a given task identifier, or `0` if unseen.
    public func lastSeenAlertSeq(for taskId: String) -> Int {
        lock.lock()
        defer { lock.unlock() }
        return seenAlertSeq[taskId] ?? 0
    }

    /// Resets priming and deduplication state.
    public func reset() {
        lock.lock()
        defer { lock.unlock() }
        seenAlertSeq.removeAll()
        primed = false
    }

    /// Ingests `ai.tasks[]` from `/api/snapshot`.
    ///
    /// On the first call, primes `seenAlertSeq` for all existing tasks and returns `[]` so opening
    /// or connecting to AirDesk never replays historical completions. Subsequent calls return only
    /// newly alerted tasks whose `alertSeq` exceeds the previously seen value for that task ID.
    public func ingestSnapshotTasks(_ tasks: [AgentNotificationEvent]) -> [FormattedNotification] {
        lock.lock()
        defer { lock.unlock() }

        if !primed {
            for task in tasks {
                let taskId = task.id.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !taskId.isEmpty else { continue }
                let existing = seenAlertSeq[taskId] ?? 0
                if task.alertSeq > existing {
                    seenAlertSeq[taskId] = task.alertSeq
                }
            }
            primed = true
            return []
        }

        var notifications: [FormattedNotification] = []
        for task in tasks {
            if let formatted = evaluateLocked(event: task) {
                notifications.append(formatted)
            }
        }
        return notifications
    }

    /// Decodes a raw `/api/snapshot` JSON payload and passes `ai.tasks` through `ingestSnapshotTasks(_:)`.
    public func ingestSnapshotData(_ data: Data) throws -> [FormattedNotification] {
        let envelope = try JSONDecoder().decode(SnapshotEnvelope.self, from: data)
        return ingestSnapshotTasks(envelope.ai.tasks ?? [])
    }

    /// Deduplicates and formats a single event delivered by the `WKWebView` JS bridge against the
    /// exact same `seenAlertSeq` table used by snapshot polling.
    public func recordAndFormat(event: AgentNotificationEvent) -> FormattedNotification? {
        lock.lock()
        defer { lock.unlock() }
        return evaluateLocked(event: event)
    }

    /// Decodes a JSON string delivered by `window.AirDeskNative.notifyAgent(payloadJson)` and runs
    /// it through `recordAndFormat(event:)`.
    public func recordAndFormat(jsonString: String) throws -> FormattedNotification? {
        let data = Data(jsonString.utf8)
        let event = try JSONDecoder().decode(AgentNotificationEvent.self, from: data)
        return recordAndFormat(event: event)
    }

    // MARK: - Formatting

    /// Maps backend provider identifiers to concise user-facing display names.
    public static func providerDisplayName(for provider: String) -> String {
        switch provider.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "antigravity":
            return "Antigravity"
        case "codex":
            return "Codex"
        case "claude":
            return "Claude Code"
        default:
            return "Agent"
        }
    }

    /// Pure formatter converting an alertable `AgentNotificationEvent` into a `FormattedNotification`.
    /// Returns `nil` for non-alertable statuses (`idle`, `thinking`, `working`, etc.) or empty IDs.
    public static func format(event: AgentNotificationEvent) -> FormattedNotification? {
        let taskId = event.id.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !taskId.isEmpty else { return nil }

        let normalizedStatus = event.status.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let providerName = providerDisplayName(for: event.provider)

        let title: String
        let isTimeSensitive: Bool
        switch normalizedStatus {
        case "completed":
            title = "\(providerName) · 任务已完成"
            isTimeSensitive = false
        case "waiting_user":
            title = "\(providerName) · 等待你确认"
            isTimeSensitive = true
        case "error":
            title = "\(providerName) · 执行出错"
            isTimeSensitive = true
        default:
            return nil
        }

        let cleanLabel = collapseWhitespace(event.label)
        let cleanSummary = truncate(collapseWhitespace(event.summary), maxLength: maxBodySummaryLength)
        let baseBody = !cleanSummary.isEmpty ? cleanSummary : cleanLabel

        let body: String
        if event.changedFilesCount > 0 {
            if baseBody.isEmpty {
                body = "改动 \(event.changedFilesCount) 个文件"
            } else {
                body = "\(baseBody)（改动 \(event.changedFilesCount) 个文件）"
            }
        } else {
            body = baseBody.isEmpty ? title : baseBody
        }

        return FormattedNotification(
            identifier: "airdesk-ai-\(taskId)-\(event.alertSeq)",
            threadIdentifier: Self.threadIdentifier,
            taskId: taskId,
            title: title,
            subtitle: cleanLabel,
            body: body,
            isTimeSensitive: isTimeSensitive
        )
    }

    // MARK: - Internal Helpers

    private func evaluateLocked(event: AgentNotificationEvent) -> FormattedNotification? {
        let taskId = event.id.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !taskId.isEmpty else { return nil }

        let existingSeq = seenAlertSeq[taskId] ?? 0
        guard event.alertSeq > existingSeq else {
            return nil
        }

        // Advance seenAlertSeq even if `needsAttention` is false so already-acknowledged alerts
        // are not replayed if a stale update arrives later.
        guard event.needsAttention,
              let formatted = Self.format(event: event) else {
            seenAlertSeq[taskId] = event.alertSeq
            return nil
        }

        seenAlertSeq[taskId] = event.alertSeq
        return formatted
    }

    private static func collapseWhitespace(_ raw: String) -> String {
        raw.components(separatedBy: .whitespacesAndNewlines)
            .filter { !$0.isEmpty }
            .joined(separator: " ")
    }

    private static func truncate(_ text: String, maxLength: Int) -> String {
        guard text.count > maxLength else { return text }
        let end = text.index(text.startIndex, offsetBy: maxLength)
        return String(text[..<end]) + "…"
    }

    private struct SnapshotEnvelope: Decodable {
        struct AIContainer: Decodable {
            let tasks: [AgentNotificationEvent]?
        }
        let ai: AIContainer
    }
}
