#if canImport(UIKit) && canImport(UserNotifications)
import AirDeskTunnelKit
import Combine
import Foundation
import UIKit
import UserNotifications

/// Manages native iPadOS `UNUserNotificationCenter` delivery, permission status, inline task
/// acknowledgement (`POST /api/control`), and notification tap routing for AirDesk Agent alerts.
@MainActor
public final class NotificationManager: NSObject, ObservableObject, UNUserNotificationCenterDelegate {
    public static let shared = NotificationManager()

    public static let enabledDefaultsKey = "airdesk.notifications.enabled"
    public static let categoryIdentifier = "AIRDESK_AI_ALERT"
    public static let acknowledgeActionIdentifier = "AIRDESK_ACK_ACTION"

    @Published public var isEnabled: Bool {
        didSet {
            UserDefaults.standard.set(isEnabled, forKey: Self.enabledDefaultsKey)
        }
    }

    /// Cached iPadOS notification permission status synced to `window.AirDeskNative.getNotificationStatus()`.
    /// Values: `"authorized"`, `"denied"`, or `"notDetermined"`.
    @Published public private(set) var authorizationStatus: String = "notDetermined"

    /// Most recent Agent task ID tapped from a delivered iPadOS notification.
    @Published public private(set) var lastTappedTaskId: String?

    /// Unique token updated on every tap so repeated taps for the same `taskId` still trigger dispatch.
    @Published public private(set) var lastTapToken: UUID = UUID()

    /// Shared deduplicator across foreground JS bridge payloads and background snapshot polling.
    public let tracker = AgentAlertTracker()

    /// Supplies the active local loopback proxy (or manual direct) base URL for `/api/control`.
    public var controlBaseURLProvider: (() -> URL?)?

    private var isConfigured = false

    public override init() {
        if let stored = UserDefaults.standard.object(forKey: Self.enabledDefaultsKey) as? Bool {
            self.isEnabled = stored
        } else {
            self.isEnabled = true
        }
        super.init()
    }

    /// Attaches the notification center delegate, registers inline Agent alert actions, and refreshes permission state.
    public func configure() {
        let center = UNUserNotificationCenter.current()
        center.delegate = self

        if !isConfigured {
            isConfigured = true
            let ackAction = UNNotificationAction(
                identifier: Self.acknowledgeActionIdentifier,
                title: "已查看 / 归档",
                options: []
            )
            let category = UNNotificationCategory(
                identifier: Self.categoryIdentifier,
                actions: [ackAction],
                intentIdentifiers: [],
                options: [.customDismissAction]
            )
            center.setNotificationCategories([category])
        }

        refreshAuthorizationStatus()
    }

    /// Queries iPadOS for the current notification authorization state and updates `authorizationStatus`.
    public func refreshAuthorizationStatus() {
        Task { [weak self] in
            let settings = await UNUserNotificationCenter.current().notificationSettings()
            guard let self else { return }
            self.authorizationStatus = Self.mapAuthorizationStatus(settings.authorizationStatus)
        }
    }

    /// Prompts the user for iPadOS notification permissions (`.alert`, `.sound`, `.badge`) and refreshes status.
    public func requestAuthorization() {
        Task { [weak self] in
            _ = try? await UNUserNotificationCenter.current().requestAuthorization(
                options: [.alert, .sound, .badge]
            )
            self?.refreshAuthorizationStatus()
        }
    }

    /// Opens iPadOS Settings directly to AirDesk's notification configuration screen.
    public func openSystemNotificationSettings() {
        let urlString: String
        if #available(iOS 16.0, *) {
            urlString = UIApplication.openNotificationSettingsURLString
        } else {
            urlString = UIApplication.openSettingsURLString
        }
        guard let url = URL(string: urlString) else { return }
        UIApplication.shared.open(url, options: [:], completionHandler: nil)
    }

    /// Processes a JSON payload from `window.AirDeskNative.notifyAgent(payloadJson)`.
    public func handleBridgePayload(_ jsonString: String) {
        // Always advance tracker deduplication state even if user disabled notifications,
        // so re-enabling later never replays historical alerts.
        guard let formatted = try? tracker.recordAndFormat(jsonString: jsonString) else {
            return
        }
        guard isEnabled else { return }
        scheduleNotification(formatted)
    }

    /// Processes raw `/api/snapshot` JSON data (used for initial priming and background snapshot polling).
    public func ingestSnapshotData(_ data: Data) {
        guard let notifications = try? tracker.ingestSnapshotData(data),
              !notifications.isEmpty else {
            return
        }
        guard isEnabled else { return }
        for formatted in notifications {
            scheduleNotification(formatted)
        }
    }

    /// Sends an inline `ai_acknowledge` command to AirDesk backend (`POST /api/control`).
    public func sendAcknowledge(taskId: String) async {
        let trimmed = taskId.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              let baseURL = controlBaseURLProvider?(),
              var components = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
            return
        }
        components.path = "/api/control"
        guard let controlURL = components.url else { return }

        struct AcknowledgePayload: Encodable {
            let type: String
            let taskId: String
        }

        guard let bodyData = try? JSONEncoder().encode(
            AcknowledgePayload(type: "ai_acknowledge", taskId: trimmed)
        ) else {
            return
        }

        var request = URLRequest(url: controlURL)
        request.httpMethod = "POST"
        request.timeoutInterval = 5.0
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = bodyData

        _ = try? await URLSession.shared.data(for: request)
    }

    // MARK: - UNUserNotificationCenterDelegate

    public nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        [.banner, .list, .sound]
    }

    public nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse
    ) async {
        let actionId = response.actionIdentifier
        let taskId = response.notification.request.content.userInfo["taskId"] as? String
        let notificationId = response.notification.request.identifier
        await handleNotificationResponse(
            actionIdentifier: actionId,
            taskId: taskId,
            notificationIdentifier: notificationId
        )
    }

    // MARK: - Internal Helpers

    private func handleNotificationResponse(
        actionIdentifier: String,
        taskId: String?,
        notificationIdentifier: String
    ) async {
        if actionIdentifier == Self.acknowledgeActionIdentifier {
            if let taskId, !taskId.isEmpty {
                await sendAcknowledge(taskId: taskId)
            }
            UNUserNotificationCenter.current().removeDeliveredNotifications(
                withIdentifiers: [notificationIdentifier]
            )
            return
        }

        if actionIdentifier == UNNotificationDismissActionIdentifier {
            return
        }

        if let taskId, !taskId.isEmpty {
            lastTappedTaskId = taskId
            lastTapToken = UUID()
        }
    }

    private func scheduleNotification(_ formatted: FormattedNotification) {
        let content = UNMutableNotificationContent()
        content.title = formatted.title
        if !formatted.subtitle.isEmpty {
            content.subtitle = formatted.subtitle
        }
        content.body = formatted.body
        content.sound = .default
        content.categoryIdentifier = Self.categoryIdentifier
        content.threadIdentifier = formatted.threadIdentifier
        content.userInfo = ["taskId": formatted.taskId]
        if #available(iOS 15.0, *) {
            content.interruptionLevel = formatted.isTimeSensitive ? .timeSensitive : .active
        }

        let request = UNNotificationRequest(
            identifier: formatted.identifier,
            content: content,
            trigger: nil
        )
        Task {
            try? await UNUserNotificationCenter.current().add(request)
        }
    }

    private static func mapAuthorizationStatus(_ status: UNAuthorizationStatus) -> String {
        switch status {
        case .authorized, .provisional, .ephemeral:
            return "authorized"
        case .denied:
            return "denied"
        case .notDetermined:
            return "notDetermined"
        @unknown default:
            return "notDetermined"
        }
    }
}
#endif
