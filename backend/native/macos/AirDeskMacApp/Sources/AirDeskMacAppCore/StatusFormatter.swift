import Foundation

public enum BackendLifecycleState: Equatable, Sendable {
    case idle
    case bootstrapping
    case starting
    case running(pid: Int32)
    case restarting
    case stopping
    case failed(String)
}

public enum StatusFormatter {
    public static func format(
        state: BackendLifecycleState,
        snapshot: AirDeskSnapshotResponse?,
        lanInfo: LanInfoResponse?,
        lanEnabled: Bool
    ) -> String {
        switch state {
        case .idle, .starting:
            return "正在启动后端..."
        case .bootstrapping:
            return "正在初始化运行环境..."
        case .restarting:
            return "正在重启 AirDesk 服务..."
        case .stopping:
            return "正在停止 AirDesk 服务..."
        case let .failed(reason):
            return reason.isEmpty ? "后端启动失败，请查看日志" : "后端异常：\(reason)"
        case .running:
            break
        }

        guard snapshot != nil || lanInfo != nil else {
            return "正在启动后端..."
        }

        let ipadConnected = snapshot?.meta.ipadConnected ?? lanInfo?.ipadConnected ?? false
        let ipadTransport: String = {
            if let t = snapshot?.meta.ipadTransport, !t.isEmpty { return t }
            return lanInfo?.ipadTransport ?? ""
        }()
        let awdlReady = (snapshot?.meta.awdlReady ?? false) || (lanInfo?.awdlReady ?? false)
        let pin = lanInfo?.pin.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let pinSuffix = pin.isEmpty ? "" : " · PIN \(pin)"
        let effectiveLan = lanInfo?.lanEnabled ?? lanEnabled

        var text: String
        if ipadConnected && ipadTransport == "usb" {
            text = "iPad 已连接 (USB 直连)"
        } else if ipadConnected && ipadTransport == "awdl" {
            text = "iPad 已连接 (隔空直连 AWDL)"
        } else if awdlReady {
            if effectiveLan {
                text = "隔空直连 AWDL + USB 就绪\(pinSuffix)"
            } else {
                text = "校园网隐身模式 · AWDL + USB 就绪\(pinSuffix)"
            }
        } else if effectiveLan {
            text = "局域网 / USB 已就绪\(pinSuffix)"
        } else {
            text = "校园网隐身模式\(pinSuffix)"
        }

        if let meta = snapshot?.meta, meta.usbConnected {
            let modelText = meta.deviceModel.map { $0.isEmpty ? "" : " (\($0))" } ?? ""
            let ecoText = meta.tabletEcoApplied ? " · 省电中" : ""
            text += " · Android USB\(modelText)\(ecoText)"
        }

        return text
    }
}
