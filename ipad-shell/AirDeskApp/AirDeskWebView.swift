import AirDeskTunnelKit
import SwiftUI
import UIKit
import WebKit

/// Edge-to-edge obsidian `WKWebView` hosting AirDesk from `http://127.0.0.1:<localPort>/`
/// with `window.AirDeskNative` JS bridge matching `android-shell/MainActivity.java`.
public struct AirDeskWebView: UIViewRepresentable {
    public let url: URL
    public let reloadToken: UUID
    public let transportMode: MuxTransportMode
    public let notificationStatus: String
    public let tappedTaskId: String?
    public let tappedTaskToken: UUID?
    public let onThreeFingerTap: () -> Void
    public let onRequestPairing: () -> Void
    public let onNotifyAgent: (String) -> Void
    public let onRequestNotificationPermission: () -> Void

    public init(
        url: URL,
        reloadToken: UUID,
        transportMode: MuxTransportMode,
        notificationStatus: String = "notDetermined",
        tappedTaskId: String? = nil,
        tappedTaskToken: UUID? = nil,
        onThreeFingerTap: @escaping () -> Void,
        onRequestPairing: @escaping () -> Void,
        onNotifyAgent: @escaping (String) -> Void = { _ in },
        onRequestNotificationPermission: @escaping () -> Void = {}
    ) {
        self.url = url
        self.reloadToken = reloadToken
        self.transportMode = transportMode
        self.notificationStatus = notificationStatus
        self.tappedTaskId = tappedTaskId
        self.tappedTaskToken = tappedTaskToken
        self.onThreeFingerTap = onThreeFingerTap
        self.onRequestPairing = onRequestPairing
        self.onNotifyAgent = onNotifyAgent
        self.onRequestNotificationPermission = onRequestNotificationPermission
    }

    public func makeCoordinator() -> Coordinator {
        Coordinator(
            initialURL: url,
            initialTransport: transportMode,
            initialNotificationStatus: notificationStatus,
            onThreeFingerTap: onThreeFingerTap,
            onRequestPairing: onRequestPairing,
            onNotifyAgent: onNotifyAgent,
            onRequestNotificationPermission: onRequestNotificationPermission
        )
    }

    public func makeUIView(context: Context) -> WKWebView {
        let contentController = WKUserContentController()
        let initialOrientation = AirDeskOrientationMode.loadSaved().rawValue

        // Inject `window.AirDeskNative` synchronously before document parsing so React reads it on boot
        let bridgeScript = WKUserScript(
            source: Self.makeNativeBridgeScript(
                initialOrientation: initialOrientation,
                initialTransport: transportMode.rawValue,
                initialNotificationStatus: notificationStatus
            ),
            injectionTime: .atDocumentStart,
            forMainFrameOnly: false
        )
        contentController.addUserScript(bridgeScript)

        // Prevent accidental iOS zoom / selection callout on display surfaces
        let displayStyleScript = WKUserScript(
            source: Self.displayHardeningScript,
            injectionTime: .atDocumentEnd,
            forMainFrameOnly: true
        )
        contentController.addUserScript(displayStyleScript)

        let weakHandler = WeakScriptMessageHandler(delegate: context.coordinator)
        contentController.add(weakHandler, name: Coordinator.messageHandlerName)
        contentController.add(weakHandler, name: Coordinator.notifyAgentHandlerName)
        contentController.add(weakHandler, name: Coordinator.requestNotifyPermHandlerName)

        let config = WKWebViewConfiguration()
        config.userContentController = contentController
        config.allowsInlineMediaPlayback = true
        config.mediaTypesRequiringUserActionForPlayback = []
        config.websiteDataStore = .default()
        config.defaultWebpagePreferences.allowsContentJavaScript = true

        let webView = WKWebView(frame: .zero, configuration: config)
        let obsidian = UIColor(red: 7.0 / 255.0, green: 8.0 / 255.0, blue: 11.0 / 255.0, alpha: 1.0)
        webView.isOpaque = false
        webView.backgroundColor = obsidian
        webView.underPageBackgroundColor = obsidian
        webView.navigationDelegate = context.coordinator
        webView.allowsBackForwardNavigationGestures = false
        webView.allowsLinkPreview = false

        let scrollView = webView.scrollView
        scrollView.backgroundColor = obsidian
        scrollView.bounces = false
        scrollView.alwaysBounceVertical = false
        scrollView.alwaysBounceHorizontal = false
        scrollView.showsVerticalScrollIndicator = false
        scrollView.showsHorizontalScrollIndicator = false
        scrollView.contentInsetAdjustmentBehavior = .never
        scrollView.minimumZoomScale = 1.0
        scrollView.maximumZoomScale = 1.0
        scrollView.pinchGestureRecognizer?.isEnabled = false
        scrollView.delegate = context.coordinator

        // 3-finger tap anywhere toggles the dark glass pairing/status overlay
        let threeFingerTap = UITapGestureRecognizer(
            target: context.coordinator,
            action: #selector(Coordinator.handleThreeFingerTap(_:))
        )
        threeFingerTap.numberOfTouchesRequired = 3
        threeFingerTap.numberOfTapsRequired = 1
        threeFingerTap.cancelsTouchesInView = false
        threeFingerTap.delegate = context.coordinator
        webView.addGestureRecognizer(threeFingerTap)

        context.coordinator.webView = webView
        context.coordinator.lastLoadedURL = url
        context.coordinator.lastReloadToken = reloadToken
        context.coordinator.isPageLoaded = false
        if let taskId = tappedTaskId, !taskId.isEmpty, let token = tappedTaskToken {
            context.coordinator.lastDispatchedTapToken = token
            context.coordinator.pendingTappedTaskId = taskId
        }
        webView.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15))
        return webView
    }

    public func updateUIView(_ webView: WKWebView, context: Context) {
        context.coordinator.onThreeFingerTap = onThreeFingerTap
        context.coordinator.onRequestPairing = onRequestPairing
        context.coordinator.onNotifyAgent = onNotifyAgent
        context.coordinator.onRequestNotificationPermission = onRequestNotificationPermission

        if context.coordinator.lastTransportMode != transportMode {
            context.coordinator.lastTransportMode = transportMode
            let modeEscaped = Self.jsStringLiteral(transportMode.rawValue)
            webView.evaluateJavaScript("window.__airdeskSetTransport && window.__airdeskSetTransport(\(modeEscaped));", completionHandler: nil)
        }

        if context.coordinator.lastNotificationStatus != notificationStatus {
            context.coordinator.lastNotificationStatus = notificationStatus
            let statusEscaped = Self.jsStringLiteral(notificationStatus)
            webView.evaluateJavaScript("window.__airdeskSetNotificationStatus && window.__airdeskSetNotificationStatus(\(statusEscaped));", completionHandler: nil)
        }

        if let taskId = tappedTaskId, !taskId.isEmpty, let token = tappedTaskToken,
           context.coordinator.lastDispatchedTapToken != token {
            context.coordinator.lastDispatchedTapToken = token
            if context.coordinator.isPageLoaded {
                Self.dispatchNotificationTap(on: webView, taskId: taskId)
            } else {
                context.coordinator.pendingTappedTaskId = taskId
            }
        }

        if context.coordinator.lastLoadedURL != url || context.coordinator.lastReloadToken != reloadToken {
            context.coordinator.cancelRetry()
            context.coordinator.isPageLoaded = false
            context.coordinator.lastLoadedURL = url
            context.coordinator.lastReloadToken = reloadToken
            webView.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15))
        }
    }

    public static func dismantleUIView(_ webView: WKWebView, coordinator: Coordinator) {
        coordinator.cancelRetry()
        let controller = webView.configuration.userContentController
        controller.removeScriptMessageHandler(forName: Coordinator.messageHandlerName)
        controller.removeScriptMessageHandler(forName: Coordinator.notifyAgentHandlerName)
        controller.removeScriptMessageHandler(forName: Coordinator.requestNotifyPermHandlerName)
        webView.navigationDelegate = nil
        webView.scrollView.delegate = nil
    }

    // MARK: - Injected JS

    private static func makeNativeBridgeScript(
        initialOrientation: String,
        initialTransport: String,
        initialNotificationStatus: String
    ) -> String {
        let orientationLiteral = jsStringLiteral(initialOrientation)
        let transportLiteral = jsStringLiteral(initialTransport)
        let notifyStatusLiteral = jsStringLiteral(initialNotificationStatus)
        return """
        (function() {
          var _orientation = \(orientationLiteral);
          var _transport = \(transportLiteral);
          var _notificationStatus = \(notifyStatusLiteral);
          window.__airdeskSetTransport = function(mode) {
            if (!mode || _transport === mode) return;
            _transport = String(mode);
            try {
              window.dispatchEvent(new CustomEvent('airdesk:transportchange', { detail: { mode: _transport } }));
            } catch (e) {}
          };
          window.__airdeskSetNotificationStatus = function(status) {
            if (!status || _notificationStatus === status) return;
            _notificationStatus = String(status);
            try {
              window.dispatchEvent(new CustomEvent('airdesk:notification-status', { detail: { status: _notificationStatus } }));
            } catch (e) {}
          };
          window.AirDeskNative = {
            isNativeApp: function() { return true; },
            getOrientation: function() { return _orientation; },
            setOrientation: function(mode) {
              var norm = (mode === 'landscape' || mode === 'portrait') ? mode : 'auto';
              _orientation = norm;
              try {
                if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.airdeskNative) {
                  window.webkit.messageHandlers.airdeskNative.postMessage({ action: 'setOrientation', mode: norm });
                }
              } catch (e) {}
            },
            getTransportMode: function() { return _transport; },
            notifyAgent: function(payloadJson) {
              try {
                var serialized = (typeof payloadJson === 'string') ? payloadJson : JSON.stringify(payloadJson);
                if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.airdeskNotifyAgent) {
                  window.webkit.messageHandlers.airdeskNotifyAgent.postMessage(serialized);
                }
              } catch (e) {}
            },
            requestNotificationPermission: function() {
              try {
                if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.airdeskRequestNotifyPerm) {
                  window.webkit.messageHandlers.airdeskRequestNotifyPerm.postMessage({});
                }
              } catch (e) {}
            },
            getNotificationStatus: function() { return _notificationStatus; },
            openPairing: function() {
              try {
                if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.airdeskNative) {
                  window.webkit.messageHandlers.airdeskNative.postMessage({ action: 'openPairing' });
                }
              } catch (e) {}
            }
          };
        })();
        """
    }

    static func dispatchNotificationTap(on webView: WKWebView, taskId: String) {
        let escaped = jsStringLiteral(taskId)
        let script = "window.dispatchEvent(new CustomEvent('airdesk:notification-tap', { detail: { taskId: \(escaped) } }));"
        webView.evaluateJavaScript(script, completionHandler: nil)
    }

    static func jsStringLiteral(_ value: String) -> String {
        guard let data = try? JSONEncoder().encode(value),
              let encoded = String(data: data, encoding: .utf8) else {
            let escaped = value
                .replacingOccurrences(of: "\\", with: "\\\\")
                .replacingOccurrences(of: "'", with: "\\'")
                .replacingOccurrences(of: "\n", with: "\\n")
                .replacingOccurrences(of: "\r", with: "\\r")
            return "'\(escaped)'"
        }
        return encoded
            .replacingOccurrences(of: "\u{2028}", with: "\\u2028")
            .replacingOccurrences(of: "\u{2029}", with: "\\u2029")
    }

    private static let displayHardeningScript = """
    (function() {
      try {
        var meta = document.querySelector('meta[name="viewport"]');
        if (!meta) {
          meta = document.createElement('meta');
          meta.name = 'viewport';
          document.head && document.head.appendChild(meta);
        }
        meta.content = 'width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover';
        var style = document.createElement('style');
        style.textContent = 'html, body { overscroll-behavior: none; -webkit-touch-callout: none; background-color: #07080b; }';
        document.head && document.head.appendChild(style);
      } catch (e) {}
    })();
    """

    // MARK: - Coordinator

    public final class Coordinator: NSObject, WKNavigationDelegate, WKScriptMessageHandler, UIScrollViewDelegate, UIGestureRecognizerDelegate {
        static let messageHandlerName = "airdeskNative"
        static let notifyAgentHandlerName = "airdeskNotifyAgent"
        static let requestNotifyPermHandlerName = "airdeskRequestNotifyPerm"

        weak var webView: WKWebView?
        var lastLoadedURL: URL
        var lastReloadToken = UUID()
        var lastTransportMode: MuxTransportMode
        var lastNotificationStatus: String
        var lastDispatchedTapToken: UUID?
        var pendingTappedTaskId: String?
        var isPageLoaded = false
        var onThreeFingerTap: () -> Void
        var onRequestPairing: () -> Void
        var onNotifyAgent: (String) -> Void
        var onRequestNotificationPermission: () -> Void

        private var retryWorkItem: DispatchWorkItem?

        init(
            initialURL: URL,
            initialTransport: MuxTransportMode,
            initialNotificationStatus: String,
            onThreeFingerTap: @escaping () -> Void,
            onRequestPairing: @escaping () -> Void,
            onNotifyAgent: @escaping (String) -> Void,
            onRequestNotificationPermission: @escaping () -> Void
        ) {
            self.lastLoadedURL = initialURL
            self.lastTransportMode = initialTransport
            self.lastNotificationStatus = initialNotificationStatus
            self.onThreeFingerTap = onThreeFingerTap
            self.onRequestPairing = onRequestPairing
            self.onNotifyAgent = onNotifyAgent
            self.onRequestNotificationPermission = onRequestNotificationPermission
        }

        deinit {
            cancelRetry()
        }

        func cancelRetry() {
            retryWorkItem?.cancel()
            retryWorkItem = nil
        }

        @objc func handleThreeFingerTap(_ recognizer: UITapGestureRecognizer) {
            if recognizer.state == .ended {
                onThreeFingerTap()
            }
        }

        // MARK: WKScriptMessageHandler

        public func userContentController(
            _ userContentController: WKUserContentController,
            didReceive message: WKScriptMessage
        ) {
            switch message.name {
            case Self.notifyAgentHandlerName:
                if let payloadJson = message.body as? String {
                    Task { @MainActor [weak self] in
                        self?.onNotifyAgent(payloadJson)
                    }
                } else if JSONSerialization.isValidJSONObject(message.body),
                          let data = try? JSONSerialization.data(withJSONObject: message.body),
                          let payloadJson = String(data: data, encoding: .utf8) {
                    Task { @MainActor [weak self] in
                        self?.onNotifyAgent(payloadJson)
                    }
                }

            case Self.requestNotifyPermHandlerName:
                Task { @MainActor [weak self] in
                    self?.onRequestNotificationPermission()
                }

            case Self.messageHandlerName:
                guard let body = message.body as? [String: Any],
                      let action = body["action"] as? String else {
                    return
                }
                switch action {
                case "setOrientation":
                    let mode = AirDeskOrientationMode.normalize(body["mode"] as? String)
                    Task { @MainActor in
                        AppDelegate.applyOrientation(mode)
                    }
                case "openPairing":
                    Task { @MainActor [weak self] in
                        self?.onRequestPairing()
                    }
                default:
                    break
                }

            default:
                break
            }
        }

        // MARK: WKNavigationDelegate

        public func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            cancelRetry()
            isPageLoaded = true
            let mode = AirDeskWebView.jsStringLiteral(lastTransportMode.rawValue)
            let notifyStatus = AirDeskWebView.jsStringLiteral(lastNotificationStatus)
            webView.evaluateJavaScript(
                "window.__airdeskSetTransport && window.__airdeskSetTransport(\(mode)); window.__airdeskSetNotificationStatus && window.__airdeskSetNotificationStatus(\(notifyStatus));",
                completionHandler: nil
            )
            if let pendingTaskId = pendingTappedTaskId {
                pendingTappedTaskId = nil
                AirDeskWebView.dispatchNotificationTap(on: webView, taskId: pendingTaskId)
            }
        }

        public func webView(
            _ webView: WKWebView,
            didFailProvisionalNavigation navigation: WKNavigation!,
            withError error: Error
        ) {
            scheduleReloadIfNeeded(error: error)
        }

        public func webView(
            _ webView: WKWebView,
            didFail navigation: WKNavigation!,
            withError error: Error
        ) {
            scheduleReloadIfNeeded(error: error)
        }

        private func scheduleReloadIfNeeded(error: Error) {
            let nsError = error as NSError
            if nsError.domain == NSURLErrorDomain && nsError.code == NSURLErrorCancelled {
                return
            }
            cancelRetry()
            let item = DispatchWorkItem { [weak self] in
                guard let self, let webView = self.webView else { return }
                let request = URLRequest(
                    url: self.lastLoadedURL,
                    cachePolicy: .reloadIgnoringLocalCacheData,
                    timeoutInterval: 15
                )
                webView.load(request)
            }
            retryWorkItem = item
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.0, execute: item)
        }

        // MARK: UIScrollViewDelegate (disable pinch zoom)

        public func viewForZooming(in scrollView: UIScrollView) -> UIView? {
            nil
        }

        // MARK: UIGestureRecognizerDelegate

        public func gestureRecognizer(
            _ gestureRecognizer: UIGestureRecognizer,
            shouldRecognizeSimultaneouslyWith otherGestureRecognizer: UIGestureRecognizer
        ) -> Bool {
            true
        }
    }
}

/// Prevents the `WKUserContentController -> WKScriptMessageHandler` strong retain cycle.
private final class WeakScriptMessageHandler: NSObject, WKScriptMessageHandler {
    private weak var delegate: WKScriptMessageHandler?

    init(delegate: WKScriptMessageHandler) {
        self.delegate = delegate
    }

    func userContentController(
        _ userContentController: WKUserContentController,
        didReceive message: WKScriptMessage
    ) {
        delegate?.userContentController(userContentController, didReceive: message)
    }
}
