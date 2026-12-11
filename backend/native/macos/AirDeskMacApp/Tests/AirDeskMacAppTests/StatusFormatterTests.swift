import AirDeskMacAppCore
import Foundation
import Testing

@Suite("StatusFormatter Tests")
struct StatusFormatterTests {
    @Test("Formats lifecycle, iPad transport, AWDL, campus stealth, and Android USB status lines")
    func formatsAllStatusStates() {
        #expect(
            StatusFormatter.format(state: .starting, snapshot: nil, lanInfo: nil, lanEnabled: true)
                == "正在启动后端..."
        )
        #expect(
            StatusFormatter.format(state: .bootstrapping, snapshot: nil, lanInfo: nil, lanEnabled: true)
                == "正在初始化运行环境..."
        )
        #expect(
            StatusFormatter.format(state: .failed("端口被占用"), snapshot: nil, lanInfo: nil, lanEnabled: true)
                == "后端异常：端口被占用"
        )

        let usbConnectedSnap = AirDeskSnapshotResponse(
            meta: ConnectionMetaDTO(ipadConnected: true, ipadTransport: "usb", awdlReady: true)
        )
        #expect(
            StatusFormatter.format(state: .running(pid: 100), snapshot: usbConnectedSnap, lanInfo: nil, lanEnabled: true)
                == "iPad 已连接 (USB 直连)"
        )

        let awdlConnectedSnap = AirDeskSnapshotResponse(
            meta: ConnectionMetaDTO(ipadConnected: true, ipadTransport: "awdl", awdlReady: true)
        )
        #expect(
            StatusFormatter.format(state: .running(pid: 100), snapshot: awdlConnectedSnap, lanInfo: nil, lanEnabled: false)
                == "iPad 已连接 (隔空直连 AWDL)"
        )

        let awdlReadyLan = LanInfoResponse(lanEnabled: true, pin: "1473", awdlReady: true)
        #expect(
            StatusFormatter.format(state: .running(pid: 100), snapshot: nil, lanInfo: awdlReadyLan, lanEnabled: true)
                == "隔空直连 AWDL + USB 就绪 · PIN 1473"
        )

        let stealthNoAwdl = LanInfoResponse(lanEnabled: false, pin: "1473", awdlReady: false)
        #expect(
            StatusFormatter.format(state: .running(pid: 100), snapshot: nil, lanInfo: stealthNoAwdl, lanEnabled: false)
                == "校园网隐身模式 · PIN 1473"
        )

        let androidEcoSnap = AirDeskSnapshotResponse(
            meta: ConnectionMetaDTO(
                usbConnected: true,
                deviceModel: "Xiaomi Pad 6",
                tabletEcoMode: true,
                tabletEcoApplied: true,
                awdlReady: true
            )
        )
        #expect(
            StatusFormatter.format(state: .running(pid: 100), snapshot: androidEcoSnap, lanInfo: awdlReadyLan, lanEnabled: true)
                == "隔空直连 AWDL + USB 就绪 · PIN 1473 · Android USB (Xiaomi Pad 6) · 省电中"
        )
    }
}
