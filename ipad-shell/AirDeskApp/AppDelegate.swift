import Foundation
import UIKit

/// Supported orientation lock modes matching `android-shell` and `QuickBar.tsx`.
public enum AirDeskOrientationMode: String, CaseIterable {
    case auto
    case landscape
    case portrait

    public static let storageKey = "airdesk.orientation"

    public static func normalize(_ raw: String?) -> AirDeskOrientationMode {
        switch raw?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "landscape":
            return .landscape
        case "portrait":
            return .portrait
        default:
            return .auto
        }
    }

    public static func loadSaved() -> AirDeskOrientationMode {
        normalize(UserDefaults.standard.string(forKey: storageKey))
    }

    public func save() {
        UserDefaults.standard.set(rawValue, forKey: Self.storageKey)
    }

    public var interfaceOrientationMask: UIInterfaceOrientationMask {
        switch self {
        case .auto:
            return .all
        case .landscape:
            return .landscape
        case .portrait:
            return [.portrait, .portraitUpsideDown]
        }
    }
}

/// UIKit application delegate enabling native keep-awake (`isIdleTimerDisabled = true`)
/// and dynamic orientation lock driven by `window.AirDeskNative.setOrientation(mode)`.
public final class AppDelegate: NSObject, UIApplicationDelegate {
    public static private(set) var orientationMode: AirDeskOrientationMode = .loadSaved()

    public func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil
    ) -> Bool {
        application.isIdleTimerDisabled = true
        Self.orientationMode = .loadSaved()
        #if canImport(UserNotifications)
        MainActor.assumeIsolated {
            NotificationManager.shared.configure()
        }
        #endif
        return true
    }

    public func applicationDidBecomeActive(_ application: UIApplication) {
        application.isIdleTimerDisabled = true
        #if canImport(UserNotifications)
        MainActor.assumeIsolated {
            NotificationManager.shared.refreshAuthorizationStatus()
        }
        #endif
    }

    public func application(
        _ application: UIApplication,
        supportedInterfaceOrientationsFor window: UIWindow?
    ) -> UIInterfaceOrientationMask {
        Self.orientationMode.interfaceOrientationMask
    }

    /// Persists the requested orientation mode and immediately asks iPadOS to update window geometry.
    @MainActor
    public static func applyOrientation(_ mode: AirDeskOrientationMode) {
        orientationMode = mode
        mode.save()

        let mask = mode.interfaceOrientationMask
        for scene in UIApplication.shared.connectedScenes {
            guard let windowScene = scene as? UIWindowScene else { continue }
            for window in windowScene.windows {
                window.rootViewController?.setNeedsUpdateOfSupportedInterfaceOrientations()
            }
            let preferences = UIWindowScene.GeometryPreferences.iOS(interfaceOrientations: mask)
            windowScene.requestGeometryUpdate(preferences) { _ in
                // Best-effort rotation update; supportedInterfaceOrientationsFor enforces lock.
            }
        }
    }
}
