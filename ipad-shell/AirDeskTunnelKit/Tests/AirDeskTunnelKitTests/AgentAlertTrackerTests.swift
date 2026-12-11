import Foundation
import Testing
@testable import AirDeskTunnelKit

@Suite("AgentAlertTracker Tests")
struct AgentAlertTrackerTests {
    @Test("Decodes JS bridge JSON payload with default needsAttention = true")
    func decodesBridgeJSONPayload() throws {
        let json = """
        {
          "id": "task-bridge-1",
          "provider": "codex",
          "label": "AirDesk-Mac",
          "status": "completed",
          "summary": "已完成协议迁移与单元测试",
          "alertSeq": 4,
          "updatedAt": 1730000000000,
          "changedFilesCount": 3
        }
        """

        let event = try JSONDecoder().decode(AgentNotificationEvent.self, from: Data(json.utf8))
        #expect(event.id == "task-bridge-1")
        #expect(event.provider == "codex")
        #expect(event.label == "AirDesk-Mac")
        #expect(event.status == "completed")
        #expect(event.summary == "已完成协议迁移与单元测试")
        #expect(event.alertSeq == 4)
        #expect(event.needsAttention == true)
        #expect(event.updatedAt == 1_730_000_000_000)
        #expect(event.changedFilesCount == 3)

        // Codable round-trip preserves equality
        let encoded = try JSONEncoder().encode(event)
        let roundTripped = try JSONDecoder().decode(AgentNotificationEvent.self, from: encoded)
        #expect(roundTripped == event)
    }

    @Test("Decodes snapshot ai.tasks[] items using changedFiles or touchedFiles arrays")
    func decodesSnapshotTasksArrays() throws {
        let snapshotJSON = """
        {
          "ai": {
            "tasks": [
              {
                "id": "task-touched",
                "provider": "antigravity",
                "label": "重构隧道层",
                "status": "completed",
                "summary": "全部测试通过",
                "touchedFiles": ["a.swift", "b.swift"],
                "alertSeq": 2,
                "needsAttention": true,
                "updatedAt": 1730000001000
              },
              {
                "id": "task-changed",
                "provider": "claude",
                "label": "修复构建",
                "status": "waiting_user",
                "summary": "请确认是否合并 PR",
                "changedFiles": ["x.ts", "y.ts", "z.ts", "w.ts"],
                "alertSeq": 5,
                "needsAttention": false,
                "updatedAt": 1730000002000
              }
            ]
          }
        }
        """

        let tracker = AgentAlertTracker()
        // First snapshot primes without emitting alerts
        let primed = try tracker.ingestSnapshotData(Data(snapshotJSON.utf8))
        #expect(primed.isEmpty)
        #expect(tracker.isPrimed == true)
        #expect(tracker.lastSeenAlertSeq(for: "task-touched") == 2)
        #expect(tracker.lastSeenAlertSeq(for: "task-changed") == 5)

        // Second snapshot with incremented alertSeq and changedFiles/touchedFiles emits formatted notifications
        let nextSnapshotJSON = """
        {
          "ai": {
            "tasks": [
              {
                "id": "task-touched",
                "provider": "antigravity",
                "label": "重构隧道层",
                "status": "completed",
                "summary": "新增 iPad 通知",
                "touchedFiles": ["a.swift", "b.swift"],
                "alertSeq": 3,
                "needsAttention": true,
                "updatedAt": 1730000003000
              },
              {
                "id": "task-changed",
                "provider": "claude",
                "label": "修复构建",
                "status": "waiting_user",
                "summary": "请确认是否发布",
                "changedFiles": ["x.ts", "y.ts", "z.ts", "w.ts"],
                "alertSeq": 6,
                "needsAttention": true,
                "updatedAt": 1730000004000
              }
            ]
          }
        }
        """

        let emitted = try tracker.ingestSnapshotData(Data(nextSnapshotJSON.utf8))
        #expect(emitted.count == 2)
        #expect(emitted[0].title == "Antigravity · 任务已完成")
        #expect(emitted[0].subtitle == "重构隧道层")
        #expect(emitted[0].body == "新增 iPad 通知（改动 2 个文件）")
        #expect(emitted[0].isTimeSensitive == false)
        #expect(emitted[0].identifier == "airdesk-ai-task-touched-3")
        #expect(emitted[0].threadIdentifier == "airdesk-ai")

        #expect(emitted[1].title == "Claude Code · 等待你确认")
        #expect(emitted[1].subtitle == "修复构建")
        #expect(emitted[1].body == "请确认是否发布（改动 4 个文件）")
        #expect(emitted[1].isTimeSensitive == true)
        #expect(emitted[1].identifier == "airdesk-ai-task-changed-6")
    }

    @Test("Formats all providers, statuses, fallbacks, and time-sensitivity flags")
    func formatsProvidersStatusesAndFallbacks() {
        let completed = AgentNotificationEvent(
            id: "t1",
            provider: "antigravity",
            label: "后台优化",
            status: "completed",
            summary: "",
            alertSeq: 1,
            changedFilesCount: 0
        )
        let f1 = AgentAlertTracker.format(event: completed)
        #expect(f1 == FormattedNotification(
            identifier: "airdesk-ai-t1-1",
            threadIdentifier: "airdesk-ai",
            taskId: "t1",
            title: "Antigravity · 任务已完成",
            subtitle: "后台优化",
            body: "后台优化",
            isTimeSensitive: false
        ))

        let waiting = AgentNotificationEvent(
            id: "t2",
            provider: "codex",
            label: "依赖升级",
            status: "waiting_user",
            summary: "等待授权执行迁移脚本",
            alertSeq: 2,
            changedFilesCount: 1
        )
        let f2 = AgentAlertTracker.format(event: waiting)
        #expect(f2?.title == "Codex · 等待你确认")
        #expect(f2?.body == "等待授权执行迁移脚本（改动 1 个文件）")
        #expect(f2?.isTimeSensitive == true)

        let errored = AgentNotificationEvent(
            id: "t3",
            provider: "claude",
            label: "编译检查",
            status: "error",
            summary: "swift test 失败：缺少依赖",
            alertSeq: 3,
            changedFilesCount: 0
        )
        let f3 = AgentAlertTracker.format(event: errored)
        #expect(f3?.title == "Claude Code · 执行出错")
        #expect(f3?.body == "swift test 失败：缺少依赖")
        #expect(f3?.isTimeSensitive == true)

        let custom = AgentNotificationEvent(
            id: "t4",
            provider: "custom",
            label: "自定义脚本",
            status: "completed",
            summary: "构建产物已生成",
            alertSeq: 7,
            changedFilesCount: 5
        )
        let f4 = AgentAlertTracker.format(event: custom)
        #expect(f4?.title == "Agent · 任务已完成")
        #expect(f4?.body == "构建产物已生成（改动 5 个文件）")
        #expect(f4?.isTimeSensitive == false)

        // Non-alertable statuses return nil
        let working = AgentNotificationEvent(
            id: "t5",
            provider: "codex",
            label: "扫描代码",
            status: "working",
            summary: "正在分析",
            alertSeq: 1
        )
        #expect(AgentAlertTracker.format(event: working) == nil)
    }

    @Test("Initial snapshot priming suppresses historical alerts and only fires new alerts later")
    func initialSnapshotPrimingSuppressesOldAlerts() {
        let tracker = AgentAlertTracker()
        let initialTasks = [
            AgentNotificationEvent(
                id: "old-done",
                provider: "codex",
                label: "旧任务",
                status: "completed",
                summary: "已经完成很久了",
                alertSeq: 10,
                needsAttention: true
            ),
            AgentNotificationEvent(
                id: "old-wait",
                provider: "claude",
                label: "旧确认",
                status: "waiting_user",
                summary: "之前就已等待",
                alertSeq: 11,
                needsAttention: true
            ),
        ]

        #expect(tracker.ingestSnapshotTasks(initialTasks).isEmpty)

        // Repeating the same snapshot fires nothing
        #expect(tracker.ingestSnapshotTasks(initialTasks).isEmpty)

        // A brand new alert or incremented alertSeq DOES fire
        let updatedTasks = [
            initialTasks[0],
            AgentNotificationEvent(
                id: "old-wait",
                provider: "claude",
                label: "旧确认",
                status: "error",
                summary: "执行超时",
                alertSeq: 12,
                needsAttention: true
            ),
            AgentNotificationEvent(
                id: "brand-new",
                provider: "antigravity",
                label: "新任务",
                status: "completed",
                summary: "已构建完成",
                alertSeq: 13,
                needsAttention: true,
                changedFilesCount: 2
            ),
        ]

        let alerts = tracker.ingestSnapshotTasks(updatedTasks)
        #expect(alerts.count == 2)
        #expect(alerts.map(\.identifier) == ["airdesk-ai-old-wait-12", "airdesk-ai-brand-new-13"])
    }

    @Test("Cross-source deduplication prevents double-firing between JS bridge and snapshot polling")
    func deduplicatesBetweenBridgeAndSnapshotPolling() throws {
        let tracker = AgentAlertTracker()

        // Prime snapshot with empty list first
        #expect(tracker.ingestSnapshotTasks([]).isEmpty)

        // 1. JS bridge delivers alertSeq = 1 first
        let bridgePayload = """
        {"id":"shared-task","provider":"antigravity","label":"联调","status":"completed","summary":"JS 桥先到达","alertSeq":1,"updatedAt":1730000000000,"changedFilesCount":2}
        """
        let fromBridge = try tracker.recordAndFormat(jsonString: bridgePayload)
        #expect(fromBridge != nil)
        #expect(fromBridge?.identifier == "airdesk-ai-shared-task-1")

        // Same alert arriving via native snapshot polling MUST NOT double-fire
        let snapshotCopy = AgentNotificationEvent(
            id: "shared-task",
            provider: "antigravity",
            label: "联调",
            status: "completed",
            summary: "JS 桥先到达",
            alertSeq: 1,
            needsAttention: true,
            changedFilesCount: 2
        )
        #expect(tracker.ingestSnapshotTasks([snapshotCopy]).isEmpty)

        // Duplicate JS bridge call with same alertSeq also suppressed
        #expect(try tracker.recordAndFormat(jsonString: bridgePayload) == nil)

        // 2. Native background polling catches alertSeq = 2 first
        let bgEvent = AgentNotificationEvent(
            id: "shared-task",
            provider: "antigravity",
            label: "联调",
            status: "waiting_user",
            summary: "后台轮询先到达",
            alertSeq: 2,
            needsAttention: true
        )
        let fromSnapshot = tracker.ingestSnapshotTasks([bgEvent])
        #expect(fromSnapshot.count == 1)
        #expect(fromSnapshot[0].identifier == "airdesk-ai-shared-task-2")
        #expect(fromSnapshot[0].isTimeSensitive == true)

        // When WebView resumes and JS bridge replays alertSeq = 2, MUST NOT double-fire
        #expect(tracker.recordAndFormat(event: bgEvent) == nil)
    }

    @Test("Ignores non-attention, alertSeq <= 0, and non-alertable statuses while remaining thread-safe")
    func ignoresNonAlertableAndHandlesConcurrency() async {
        let tracker = AgentAlertTracker()
        #expect(tracker.ingestSnapshotTasks([]).isEmpty)

        // needsAttention == false
        let acknowledged = AgentNotificationEvent(
            id: "ack-task",
            provider: "codex",
            label: "已确认",
            status: "completed",
            summary: "done",
            alertSeq: 5,
            needsAttention: false
        )
        #expect(tracker.recordAndFormat(event: acknowledged) == nil)
        #expect(tracker.lastSeenAlertSeq(for: "ack-task") == 5)

        // alertSeq == 0
        let zeroSeq = AgentNotificationEvent(
            id: "zero-seq",
            provider: "codex",
            label: "初始化",
            status: "completed",
            summary: "init",
            alertSeq: 0,
            needsAttention: true
        )
        #expect(tracker.recordAndFormat(event: zeroSeq) == nil)

        // Concurrent fire of the exact same (id, alertSeq) across 24 tasks must emit exactly once
        let raceEvent = AgentNotificationEvent(
            id: "race-task",
            provider: "claude",
            label: "并发测试",
            status: "error",
            summary: "并发去重验证",
            alertSeq: 99,
            needsAttention: true
        )

        let deliveredCount = await withTaskGroup(of: Int.self) { group in
            for _ in 0..<24 {
                group.addTask {
                    tracker.recordAndFormat(event: raceEvent) != nil ? 1 : 0
                }
            }
            var total = 0
            for await value in group {
                total += value
            }
            return total
        }

        #expect(deliveredCount == 1)
    }

    @Test("Bridge alert before first snapshot priming does not downgrade seenAlertSeq or double-fire")
    func bridgeAlertBeforeFirstSnapshotPriming() throws {
        let tracker = AgentAlertTracker()

        // Bridge fires alertSeq = 3 before any native snapshot has been fetched
        let earlyBridge = AgentNotificationEvent(
            id: "task-early",
            provider: "codex",
            label: "热更新",
            status: "completed",
            summary: "前台先收到",
            alertSeq: 3,
            needsAttention: true
        )
        let first = tracker.recordAndFormat(event: earlyBridge)
        #expect(first?.identifier == "airdesk-ai-task-early-3")
        #expect(tracker.isPrimed == false)

        // First native snapshot arrives with older seq for task-early and historical seq for task-hist
        let snapshot1 = [
            AgentNotificationEvent(
                id: "task-early",
                provider: "codex",
                label: "热更新",
                status: "completed",
                summary: "旧快照",
                alertSeq: 2,
                needsAttention: true
            ),
            AgentNotificationEvent(
                id: "task-hist",
                provider: "claude",
                label: "历史任务",
                status: "completed",
                summary: "早已完成",
                alertSeq: 5,
                needsAttention: true
            ),
        ]
        #expect(tracker.ingestSnapshotTasks(snapshot1).isEmpty)
        #expect(tracker.isPrimed == true)
        #expect(tracker.lastSeenAlertSeq(for: "task-early") == 3)
        #expect(tracker.lastSeenAlertSeq(for: "task-hist") == 5)

        // Subsequent snapshot repeating task-early seq 3 must still be suppressed, while task-hist seq 6 fires
        let snapshot2 = [
            earlyBridge,
            AgentNotificationEvent(
                id: "task-hist",
                provider: "claude",
                label: "历史任务",
                status: "waiting_user",
                summary: "需要审批",
                alertSeq: 6,
                needsAttention: true
            ),
        ]
        let alerts = tracker.ingestSnapshotTasks(snapshot2)
        #expect(alerts.count == 1)
        #expect(alerts[0].identifier == "airdesk-ai-task-hist-6")
    }

    @Test("Normalizes whitespace, truncates long summaries, and supports reset")
    func normalizesWhitespaceTruncatesAndResets() {
        let longSummary = String(repeating: "构建步骤完成 ", count: 40)
        let event = AgentNotificationEvent(
            id: "long-task",
            provider: "unknown_provider",
            label: "  多行\n标签  ",
            status: "COMPLETED",
            summary: "\n  \(longSummary)\n",
            alertSeq: 1,
            changedFilesCount: 2
        )

        let formatted = AgentAlertTracker.format(event: event)
        #expect(formatted != nil)
        #expect(formatted?.title == "Agent · 任务已完成")
        #expect(formatted?.subtitle == "多行 标签")
        #expect(formatted?.body.contains("…（改动 2 个文件）") == true)
        #expect(formatted?.body.contains("\n") == false)

        let tracker = AgentAlertTracker()
        #expect(tracker.recordAndFormat(event: event) != nil)
        #expect(tracker.recordAndFormat(event: event) == nil)
        tracker.reset()
        #expect(tracker.isPrimed == false)
        #expect(tracker.lastSeenAlertSeq(for: "long-task") == 0)
        #expect(tracker.recordAndFormat(event: event) != nil)
    }
}
