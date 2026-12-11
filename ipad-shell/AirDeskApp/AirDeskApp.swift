import SwiftUI
import UIKit

@main
struct AirDeskApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var coordinator = TunnelCoordinator(notificationManager: .shared)
    @ObservedObject private var notificationManager = NotificationManager.shared
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            AirDeskRootView(coordinator: coordinator, notificationManager: notificationManager)
                .preferredColorScheme(.dark)
                .statusBarHidden(true)
                .persistentSystemOverlays(.hidden)
                .onAppear {
                    UIApplication.shared.isIdleTimerDisabled = true
                    notificationManager.configure()
                    coordinator.start()
                }
                .onChange(of: scenePhase) { newPhase in
                    switch newPhase {
                    case .active:
                        UIApplication.shared.isIdleTimerDisabled = true
                        notificationManager.refreshAuthorizationStatus()
                        coordinator.handleSceneBecameActive()
                    case .background:
                        coordinator.handleSceneEnteredBackground()
                    default:
                        break
                    }
                }
        }
    }
}

/// Edge-to-edge obsidian root hosting the full-screen `WKWebView` and dark glass pairing overlay.
private struct AirDeskRootView: View {
    @ObservedObject var coordinator: TunnelCoordinator
    @ObservedObject var notificationManager: NotificationManager

    var body: some View {
        ZStack {
            Color(red: 7.0 / 255.0, green: 8.0 / 255.0, blue: 11.0 / 255.0)
                .ignoresSafeArea()

            if let url = coordinator.activeWebURL {
                AirDeskWebView(
                    url: url,
                    reloadToken: coordinator.webReloadToken,
                    transportMode: coordinator.transportMode ?? .awdl,
                    notificationStatus: notificationManager.authorizationStatus,
                    tappedTaskId: notificationManager.lastTappedTaskId,
                    tappedTaskToken: notificationManager.lastTapToken,
                    onThreeFingerTap: {
                        withAnimation(.easeInOut(duration: 0.24)) {
                            coordinator.showPairingOverlay.toggle()
                        }
                    },
                    onRequestPairing: {
                        withAnimation(.easeInOut(duration: 0.24)) {
                            coordinator.showPairingOverlay = true
                        }
                    },
                    onNotifyAgent: { payloadJson in
                        notificationManager.handleBridgePayload(payloadJson)
                    },
                    onRequestNotificationPermission: {
                        notificationManager.requestAuthorization()
                    }
                )
                .ignoresSafeArea()
            }

            // Subtle top-right corner long-press zone (0.8s) to open pairing settings single-handedly
            if !coordinator.showPairingOverlay {
                VStack {
                    HStack {
                        Spacer()
                        Color.clear
                            .frame(width: 56, height: 56)
                            .contentShape(Rectangle())
                            .onLongPressGesture(minimumDuration: 0.75) {
                                let feedback = UIImpactFeedbackGenerator(style: .light)
                                feedback.impactOccurred()
                                withAnimation(.easeInOut(duration: 0.24)) {
                                    coordinator.showPairingOverlay = true
                                }
                            }
                            .accessibilityLabel("长按打开 AirDesk 配对设置")
                    }
                    Spacer()
                }
                .ignoresSafeArea()
            }

            if coordinator.showPairingOverlay || !coordinator.isConnected {
                PairingOverlayView(
                    coordinator: coordinator,
                    notificationManager: notificationManager
                )
                .transition(.opacity)
                .zIndex(10)
            }
        }
        .onChange(of: notificationManager.lastTapToken) { _ in
            if notificationManager.lastTappedTaskId != nil,
               coordinator.isConnected,
               coordinator.showPairingOverlay {
                withAnimation(.easeInOut(duration: 0.24)) {
                    coordinator.showPairingOverlay = false
                }
            }
        }
        .animation(.easeInOut(duration: 0.25), value: coordinator.showPairingOverlay)
        .animation(.easeInOut(duration: 0.25), value: coordinator.isConnected)
    }
}
