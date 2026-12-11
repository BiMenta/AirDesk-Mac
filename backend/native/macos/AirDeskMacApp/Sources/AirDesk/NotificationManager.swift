import AppKit
import AirDeskMacAppCore
import Foundation
import UserNotifications

final class NotificationManager: NSObject, UNUserNotificationCenterDelegate, @unchecked Sendable {
    private static let appleScriptNotify = """
    on run argv
    set t to item 1 of argv
    set m to item 2 of argv
    set sub to item 3 of argv
    set snd to item 4 of argv
    if sub is not "" and snd is not "" then
        display notification m with title t subtitle sub sound name snd
    else if sub is not "" then
        display notification m with title t subtitle sub
    else if snd is not "" then
        display notification m with title t sound name snd
    else
        display notification m with title t
    end if
    end run
    """

    private let clickURL: URL
    private let logger: AirDeskLogger
    private let isAppBundle: Bool
    private let lock = NSLock()
    private var authorizationGranted: Bool?

    init(clickURL: URL, logger: AirDeskLogger, bundle: Bundle = .main) {
        self.clickURL = clickURL
        self.logger = logger
        self.isAppBundle = bundle.bundleURL.pathExtension.lowercased() == "app" && bundle.bundleIdentifier != nil
        super.init()
    }

    func setup() {
        guard isAppBundle else {
            logger.log("Running outside .app bundle; notifications will use safe osascript fallback.")
            return
        }

        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.requestAuthorization(options: [.alert, .sound]) { [weak self] granted, error in
            guard let self else { return }
            self.setAuthorizationGranted(granted)
            if let error {
                self.logger.log("UNUserNotificationCenter authorization error: \(error.localizedDescription)")
            } else {
                self.logger.log("UNUserNotificationCenter authorization granted=\(granted)")
            }
        }
    }

    func send(title: String, body: String, subtitle: String = "", sound: String? = nil) {
        let cleanTitle = Self.stripNul(title)
        let cleanBody = Self.stripNul(body)
        let cleanSubtitle = Self.stripNul(subtitle)
        let cleanSound = sound.map { Self.stripNul($0).trimmingCharacters(in: .whitespacesAndNewlines) } ?? ""

        guard isAppBundle else {
            sendViaOsascript(title: cleanTitle, body: cleanBody, subtitle: cleanSubtitle, sound: cleanSound)
            return
        }

        if currentAuthorizationGranted() == false {
            sendViaOsascript(title: cleanTitle, body: cleanBody, subtitle: cleanSubtitle, sound: cleanSound)
            return
        }

        let center = UNUserNotificationCenter.current()
        center.getNotificationSettings { [weak self] settings in
            guard let self else { return }
            switch settings.authorizationStatus {
            case .authorized, .provisional, .ephemeral:
                self.setAuthorizationGranted(true)
                self.deliverViaUserNotifications(
                    title: cleanTitle,
                    body: cleanBody,
                    subtitle: cleanSubtitle,
                    sound: cleanSound
                )
            case .notDetermined:
                UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { granted, _ in
                    self.setAuthorizationGranted(granted)
                    if granted {
                        self.deliverViaUserNotifications(
                            title: cleanTitle,
                            body: cleanBody,
                            subtitle: cleanSubtitle,
                            sound: cleanSound
                        )
                    } else {
                        self.sendViaOsascript(title: cleanTitle, body: cleanBody, subtitle: cleanSubtitle, sound: cleanSound)
                    }
                }
            default:
                self.setAuthorizationGranted(false)
                self.sendViaOsascript(title: cleanTitle, body: cleanBody, subtitle: cleanSubtitle, sound: cleanSound)
            }
        }
    }

    private func deliverViaUserNotifications(
        title: String,
        body: String,
        subtitle: String,
        sound: String
    ) {
        let center = UNUserNotificationCenter.current()
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        if !subtitle.isEmpty {
            content.subtitle = subtitle
        }
        if !sound.isEmpty {
            let fileName = sound.hasSuffix(".aiff") ? sound : "\(sound).aiff"
            content.sound = UNNotificationSound(named: UNNotificationSoundName(rawValue: fileName))
        } else {
            content.sound = .default
        }
        content.userInfo = ["url": clickURL.absoluteString]

        let request = UNNotificationRequest(
            identifier: "airdesk-\(UUID().uuidString)",
            content: content,
            trigger: nil
        )
        center.add(request) { [weak self] error in
            if let error {
                self?.logger.log("Failed to deliver UNNotification: \(error.localizedDescription)")
                self?.sendViaOsascript(title: title, body: body, subtitle: subtitle, sound: sound)
            }
        }
    }

    private func sendViaOsascript(title: String, body: String, subtitle: String, sound: String) {
        DispatchQueue.global(qos: .utility).async {
            let process = Process()
            process.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
            process.arguments = [
                "-e", Self.appleScriptNotify,
                "--",
                title,
                body,
                subtitle,
                sound,
            ]
            process.standardInput = FileHandle.nullDevice
            process.standardOutput = FileHandle.nullDevice
            process.standardError = FileHandle.nullDevice
            do {
                try process.run()
                process.waitUntilExit()
            } catch {
                // Best-effort notification fallback.
            }
        }
    }

    private func currentAuthorizationGranted() -> Bool? {
        lock.lock()
        defer { lock.unlock() }
        return authorizationGranted
    }

    private func setAuthorizationGranted(_ granted: Bool) {
        lock.lock()
        authorizationGranted = granted
        lock.unlock()
    }

    private static func stripNul(_ value: String) -> String {
        value.replacingOccurrences(of: "\u{0}", with: "")
    }

    // MARK: - UNUserNotificationCenterDelegate

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound, .list])
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let targetURLString = (response.notification.request.content.userInfo["url"] as? String)
            ?? clickURL.absoluteString
        let targetURL = URL(string: targetURLString) ?? clickURL
        DispatchQueue.main.async {
            NSWorkspace.shared.open(targetURL)
        }
        completionHandler()
    }
}
