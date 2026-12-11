import AirDeskMacAppCore
import Foundation
import Testing

@Suite("AgentAlertTracker & API Decoding Tests")
struct AgentAlertTrackerTests {
    @Test("Decodes /api/snapshot and /api/lan-info payloads")
    func decodesBackendJSON() throws {
        let snapshotJSON = """
        {
          "ai": {
            "tasks": [
              {
                "id": "task-1",
                "provider": "antigravity",
                "label": "Mac Native App",
                "status": "completed",
                "summary": "编译通过",
                "touchedFiles": ["AppConfig.swift", "main.swift"],
                "needsAttention": true,
                "alertSeq": 2
              }
            ]
          },
          "meta": {
            "serverTimeMs": 1700000000000,
            "usbConnected": true,
            "deviceModel": "MatePad",
            "port": 18720,
            "tabletEcoMode": true,
            "tabletEcoApplied": true,
            "ipadConnected": true,
            "ipadTransport": "awdl",
            "awdlReady": true,
            "awdlServiceName": "Bi-MacBook"
          }
        }
        """
        let snap = try AgentAlertTracker.decodeSnapshot(from: Data(snapshotJSON.utf8))
        #expect(snap.ai.tasks.count == 1)
        #expect(snap.ai.tasks[0].id == "task-1")
        #expect(snap.ai.tasks[0].provider == "antigravity")
        #expect(snap.ai.tasks[0].touchedFiles == ["AppConfig.swift", "main.swift"])
        #expect(snap.ai.tasks[0].needsAttention == true)
        #expect(snap.ai.tasks[0].alertSeq == 2)
        #expect(snap.meta.ipadConnected == true)
        #expect(snap.meta.ipadTransport == "awdl")
        #expect(snap.meta.awdlReady == true)
        #expect(snap.meta.usbConnected == true)
        #expect(snap.meta.deviceModel == "MatePad")

        let lanInfoJSON = """
        {
          "host": "0.0.0.0",
          "port": 18720,
          "lanEnabled": true,
          "pin": "1473",
          "bonjourUrl": "http://Bi-MacBook.local:18720",
          "lanUrls": ["http://192.168.1.8:18720"],
          "usbBridgeUrls": ["http://192.168.2.1:18720"],
          "recommendedUrl": "http://Bi-MacBook.local:18720",
          "awdlReady": true,
          "awdlServiceName": "Bi-MacBook",
          "ipadConnected": false,
          "ipadTransport": ""
        }
        """
        let info = try AgentAlertTracker.decodeLanInfo(from: Data(lanInfoJSON.utf8))
        #expect(info.lanEnabled == true)
        #expect(info.pin == "1473")
        #expect(info.bonjourUrl == "http://Bi-MacBook.local:18720")
        #expect(info.lanUrls == ["http://192.168.1.8:18720"])
        #expect(info.usbBridgeUrls == ["http://192.168.2.1:18720"])
        #expect(info.recommendedUrl == "http://Bi-MacBook.local:18720")
        #expect(info.awdlReady == true)
        #expect(info.awdlServiceName == "Bi-MacBook")
    }

    @Test("Primes on first snapshot with zero notifications, then fires formatted Chinese alerts")
    func primesAndFiresAlertsOncePerSeq() {
        let tracker = AgentAlertTracker(enabled: true)

        // First snapshot already contains a completed alert -> priming must fire ZERO notifications!
        let initial = [
            AiTaskDTO(
                id: "t-old",
                provider: "codex",
                label: "旧任务",
                status: "completed",
                summary: "之前已完成",
                touchedFiles: ["a.py"],
                needsAttention: true,
                alertSeq: 5
            ),
        ]
        #expect(tracker.isPrimed == false)
        #expect(tracker.process(tasks: initial).isEmpty)
        #expect(tracker.isPrimed == true)

        // Same alertSeq again -> still no notification
        #expect(tracker.process(tasks: initial).isEmpty)

        // New alerts across all four providers & three alert statuses
        let next = [
            AiTaskDTO(
                id: "t-ag",
                provider: "antigravity",
                label: "构建 Swift App",
                status: "completed",
                summary: "全部单测通过",
                touchedFiles: ["a.swift", "b.swift", "c.swift"],
                needsAttention: true,
                alertSeq: 1
            ),
            AiTaskDTO(
                id: "t-codex",
                provider: "codex",
                label: "等待确认 PR",
                status: "waiting_user",
                summary: "",
                touchedFiles: [],
                needsAttention: true,
                alertSeq: 1
            ),
            AiTaskDTO(
                id: "t-claude",
                provider: "claude",
                label: "重构后端",
                status: "error",
                summary: "连接超时",
                touchedFiles: ["main.py"],
                needsAttention: true,
                alertSeq: 2
            ),
            AiTaskDTO(
                id: "t-custom",
                provider: "custom",
                label: "自定义脚本",
                status: "completed",
                summary: "导出完成",
                touchedFiles: [],
                needsAttention: true,
                alertSeq: 1
            ),
            // Should be ignored: working status
            AiTaskDTO(
                id: "t-working",
                provider: "codex",
                label: "正在运行",
                status: "working",
                summary: "...",
                needsAttention: true,
                alertSeq: 9
            ),
            // Should be ignored: needsAttention false
            AiTaskDTO(
                id: "t-quiet",
                provider: "codex",
                label: "静默完成",
                status: "completed",
                summary: "无须提醒",
                needsAttention: false,
                alertSeq: 9
            ),
        ]

        let alerts = tracker.process(tasks: next)
        #expect(alerts.count == 4)

        #expect(alerts[0] == AgentAlertNotification(
            taskId: "t-ag",
            provider: "antigravity",
            status: "completed",
            alertSeq: 1,
            title: "Antigravity · 任务已完成",
            subtitle: "构建 Swift App",
            body: "全部单测通过（改动 3 个文件）",
            sound: "Glass"
        ))
        #expect(alerts[1] == AgentAlertNotification(
            taskId: "t-codex",
            provider: "codex",
            status: "waiting_user",
            alertSeq: 1,
            title: "Codex · 等待你确认",
            subtitle: "等待确认 PR",
            body: "等待确认 PR",
            sound: "Ping"
        ))
        #expect(alerts[2] == AgentAlertNotification(
            taskId: "t-claude",
            provider: "claude",
            status: "error",
            alertSeq: 2,
            title: "Claude Code · 执行出错",
            subtitle: "重构后端",
            body: "连接超时（改动 1 个文件）",
            sound: "Basso"
        ))
        #expect(alerts[3] == AgentAlertNotification(
            taskId: "t-custom",
            provider: "custom",
            status: "completed",
            alertSeq: 1,
            title: "Agent · 任务已完成",
            subtitle: "自定义脚本",
            body: "导出完成",
            sound: "Glass"
        ))

        // Duplicate poll with same seq produces nothing
        #expect(tracker.process(tasks: next).isEmpty)

        // When disabled, suppresses alerts AND still advances seenAlertSeq
        tracker.enabled = false
        let mutedUpdate = [
            AiTaskDTO(
                id: "t-ag",
                provider: "antigravity",
                label: "二阶段",
                status: "completed",
                summary: "静默阶段",
                needsAttention: true,
                alertSeq: 2
            ),
        ]
        #expect(tracker.process(tasks: mutedUpdate).isEmpty)

        // Re-enabling must not replay alertSeq 2
        tracker.enabled = true
        #expect(tracker.process(tasks: mutedUpdate).isEmpty)
    }
}
