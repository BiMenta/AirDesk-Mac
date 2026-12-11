import AVFoundation
import SwiftUI
import UIKit

/// Full-screen QR scanner sheet scanning Mac AirDesk `/pair` QR codes (`AVCaptureSession` + `.qr`).
public struct QRScannerSheet: View {
    public let onCodeScanned: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var permissionDenied = false

    public init(onCodeScanned: @escaping (String) -> Void) {
        self.onCodeScanned = onCodeScanned
    }

    public var body: some View {
        ZStack {
            Color(red: 7.0 / 255.0, green: 8.0 / 255.0, blue: 11.0 / 255.0)
                .ignoresSafeArea()

            if permissionDenied {
                permissionDeniedView
            } else {
                QRScannerView(
                    onCodeScanned: { code in
                        let generator = UINotificationFeedbackGenerator()
                        generator.notificationOccurred(.success)
                        onCodeScanned(code)
                        dismiss()
                    },
                    onPermissionDenied: {
                        permissionDenied = true
                    }
                )
                .ignoresSafeArea()

                reticleOverlay
            }

            VStack {
                HStack {
                    Text("扫描 Mac 端 AirDesk 配对二维码")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundColor(.white)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 10)
                        .background(.ultraThinMaterial, in: Capsule())

                    Spacer()

                    Button {
                        dismiss()
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundColor(.white)
                            .frame(width: 40, height: 40)
                            .background(.ultraThinMaterial, in: Circle())
                    }
                }
                .padding(.horizontal, 24)
                .padding(.top, 20)

                Spacer()

                Text("打开 Mac 菜单栏 →「配对二维码 (/pair)」对准框内即可自动连接")
                    .font(.system(size: 13))
                    .foregroundColor(Color.white.opacity(0.85))
                    .padding(.horizontal, 18)
                    .padding(.vertical, 10)
                    .background(Color.black.opacity(0.55), in: Capsule())
                    .padding(.bottom, 36)
            }
        }
    }

    private var reticleOverlay: some View {
        RoundedRectangle(cornerRadius: 24, style: .continuous)
            .stroke(
                LinearGradient(
                    colors: [
                        Color(red: 125.0 / 255.0, green: 211.0 / 255.0, blue: 252.0 / 255.0),
                        Color(red: 167.0 / 255.0, green: 139.0 / 255.0, blue: 250.0 / 255.0),
                        Color(red: 56.0 / 255.0, green: 189.0 / 255.0, blue: 248.0 / 255.0),
                    ],
                    startPoint: .topLeading,
                    endPoint: .bottomTrailing
                ),
                lineWidth: 3
            )
            .frame(width: 260, height: 260)
            .shadow(color: Color(red: 56.0 / 255.0, green: 189.0 / 255.0, blue: 248.0 / 255.0).opacity(0.45), radius: 18)
            .allowsHitTesting(false)
    }

    private var permissionDeniedView: some View {
        VStack(spacing: 16) {
            Image(systemName: "camera.fill")
                .font(.system(size: 40))
                .foregroundColor(Color(red: 125.0 / 255.0, green: 211.0 / 255.0, blue: 252.0 / 255.0))
            Text("未开启相机权限")
                .font(.title3.weight(.semibold))
                .foregroundColor(.white)
            Text("请在「系统设置 → AirDesk」中允许访问相机，或返回直接输入 4 位配对码。")
                .font(.subheadline)
                .foregroundColor(Color.white.opacity(0.7))
                .multilineTextAlignment(.center)
                .frame(maxWidth: 340)
            Button("前往系统设置") {
                if let url = URL(string: UIApplication.openSettingsURLString) {
                    UIApplication.shared.open(url)
                }
            }
            .buttonStyle(.borderedProminent)
            .tint(Color(red: 56.0 / 255.0, green: 189.0 / 255.0, blue: 248.0 / 255.0))
        }
        .padding(32)
    }
}

/// UIKit camera capture wrapper using `AVCaptureSession` + `AVMetadataObject.ObjectType.qr`.
public struct QRScannerView: UIViewControllerRepresentable {
    public let onCodeScanned: (String) -> Void
    public let onPermissionDenied: () -> Void

    public init(
        onCodeScanned: @escaping (String) -> Void,
        onPermissionDenied: @escaping () -> Void
    ) {
        self.onCodeScanned = onCodeScanned
        self.onPermissionDenied = onPermissionDenied
    }

    public func makeUIViewController(context: Context) -> QRScannerViewController {
        let vc = QRScannerViewController()
        vc.onCodeScanned = onCodeScanned
        vc.onPermissionDenied = onPermissionDenied
        return vc
    }

    public func updateUIViewController(_ uiViewController: QRScannerViewController, context: Context) {
        uiViewController.onCodeScanned = onCodeScanned
        uiViewController.onPermissionDenied = onPermissionDenied
    }
}

public final class QRScannerViewController: UIViewController, AVCaptureMetadataOutputObjectsDelegate {
    var onCodeScanned: ((String) -> Void)?
    var onPermissionDenied: (() -> Void)?

    private let session = AVCaptureSession()
    private let sessionQueue = DispatchQueue(label: "com.airdesk.qr-scanner", qos: .userInitiated)
    private var previewLayer: AVCaptureVideoPreviewLayer?
    private var isConfigured = false
    private var hasDeliveredCode = false

    public override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = UIColor(red: 7.0 / 255.0, green: 8.0 / 255.0, blue: 11.0 / 255.0, alpha: 1.0)
        checkPermissionsAndSetup()
    }

    public override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        previewLayer?.frame = view.bounds
        updatePreviewOrientation()
    }

    public override func viewWillAppear(_ animated: Bool) {
        super.viewWillAppear(animated)
        hasDeliveredCode = false
        sessionQueue.async { [weak self] in
            guard let self, self.isConfigured, !self.session.isRunning else { return }
            self.session.startRunning()
        }
    }

    public override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        sessionQueue.async { [weak self] in
            guard let self, self.session.isRunning else { return }
            self.session.stopRunning()
        }
    }

    private func checkPermissionsAndSetup() {
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized:
            configureSession()
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .video) { [weak self] granted in
                DispatchQueue.main.async {
                    if granted {
                        self?.configureSession()
                    } else {
                        self?.onPermissionDenied?()
                    }
                }
            }
        default:
            DispatchQueue.main.async { [weak self] in
                self?.onPermissionDenied?()
            }
        }
    }

    private func configureSession() {
        sessionQueue.async { [weak self] in
            guard let self, !self.isConfigured else { return }
            guard let videoDevice = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back)
                ?? AVCaptureDevice.default(for: .video),
                  let videoInput = try? AVCaptureDeviceInput(device: videoDevice) else {
                DispatchQueue.main.async {
                    self.onPermissionDenied?()
                }
                return
            }

            self.session.beginConfiguration()
            if self.session.canAddInput(videoInput) {
                self.session.addInput(videoInput)
            }

            let metadataOutput = AVCaptureMetadataOutput()
            if self.session.canAddOutput(metadataOutput) {
                self.session.addOutput(metadataOutput)
                metadataOutput.setMetadataObjectsDelegate(self, queue: DispatchQueue.main)
                if metadataOutput.availableMetadataObjectTypes.contains(.qr) {
                    metadataOutput.metadataObjectTypes = [.qr]
                }
            }
            self.session.commitConfiguration()
            self.isConfigured = true

            DispatchQueue.main.async {
                let layer = AVCaptureVideoPreviewLayer(session: self.session)
                layer.videoGravity = .resizeAspectFill
                layer.frame = self.view.bounds
                self.view.layer.insertSublayer(layer, at: 0)
                self.previewLayer = layer
                self.updatePreviewOrientation()
            }

            self.session.startRunning()
        }
    }

    private func updatePreviewOrientation() {
        guard let connection = previewLayer?.connection else { return }
        let interfaceOrientation = view.window?.windowScene?.interfaceOrientation ?? .landscapeRight

        if #available(iOS 17.0, *) {
            let angle: CGFloat
            switch interfaceOrientation {
            case .portrait: angle = 90
            case .portraitUpsideDown: angle = 270
            case .landscapeLeft: angle = 180
            case .landscapeRight: angle = 0
            default: angle = 0
            }
            if connection.isVideoRotationAngleSupported(angle) {
                connection.videoRotationAngle = angle
            }
        } else if connection.isVideoOrientationSupported {
            switch interfaceOrientation {
            case .portrait: connection.videoOrientation = .portrait
            case .portraitUpsideDown: connection.videoOrientation = .portraitUpsideDown
            case .landscapeLeft: connection.videoOrientation = .landscapeLeft
            case .landscapeRight: connection.videoOrientation = .landscapeRight
            default: connection.videoOrientation = .landscapeRight
            }
        }
    }

    public func metadataOutput(
        _ output: AVCaptureMetadataOutput,
        didOutput metadataObjects: [AVMetadataObject],
        from connection: AVCaptureConnection
    ) {
        guard !hasDeliveredCode else { return }
        guard let readable = metadataObjects.first as? AVMetadataMachineReadableCodeObject,
              readable.type == .qr,
              let value = readable.stringValue,
              !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return
        }

        hasDeliveredCode = true
        sessionQueue.async { [weak self] in
            self?.session.stopRunning()
        }
        onCodeScanned?(value)
    }
}
