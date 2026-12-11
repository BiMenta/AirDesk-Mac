import AirDeskMacAppCore
import Foundation
import Testing

@Suite("AppConfig & SettingsStore Tests")
struct AppConfigTests {
    @Test("Resolves bundled .app layout and internal-disk writable paths")
    func resolvesBundledAppPaths() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("airdesk-cfg-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }

        let fakeApp = tmp.appendingPathComponent("AirDesk.app", isDirectory: true)
        let resources = fakeApp.appendingPathComponent("Contents/Resources", isDirectory: true)
        let appDir = resources.appendingPathComponent("app", isDirectory: true)
        let binDir = resources.appendingPathComponent("bin", isDirectory: true)
        try fm.createDirectory(at: appDir.appendingPathComponent("scripts"), withIntermediateDirectories: true)
        try fm.createDirectory(at: appDir.appendingPathComponent("backend"), withIntermediateDirectories: true)
        try fm.createDirectory(at: binDir, withIntermediateDirectories: true)
        try Data("#!/usr/bin/env python3\n".utf8).write(to: appDir.appendingPathComponent("scripts/launch_airdesk.py"))
        try Data("# main\n".utf8).write(to: appDir.appendingPathComponent("backend/main.py"))

        let bridge = binDir.appendingPathComponent("airdesk-awdl-bridge")
        try Data("#!/bin/sh\n".utf8).write(to: bridge)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: bridge.path)

        let fakeHome = tmp.appendingPathComponent("Home", isDirectory: true).path
        let cfg = try AppConfig.resolve(
            arguments: ["AirDesk", "-psn_0_12345"],
            environment: [:],
            bundleResourceURL: resources,
            bundleURL: fakeApp,
            executableURL: fakeApp.appendingPathComponent("Contents/MacOS/AirDesk"),
            currentDirectoryURL: tmp,
            homeDirectory: fakeHome
        )

        #expect(cfg.runningInsideAppBundle == true)
        #expect(cfg.appPayloadDir == appDir)
        #expect(cfg.awdlBridgeBinary == bridge)
        #expect(cfg.existingAwdlBridgeBinary() == bridge)
        #expect(cfg.dataDir.path == "\(fakeHome)/Library/Application Support/AirDesk")
        #expect(cfg.venvDir.path == "\(fakeHome)/Library/Application Support/AirDesk/venv")
        #expect(cfg.venvPython.path == "\(fakeHome)/Library/Application Support/AirDesk/venv/bin/python")
        #expect(cfg.logFile.path == "\(fakeHome)/Library/Logs/AirDesk/airdesk.log")
        #expect(cfg.lockFile.path == "\(fakeHome)/Library/Application Support/AirDesk/airdesk_18720.lock")
        #expect(cfg.settingsFile.path == "\(fakeHome)/Library/Application Support/AirDesk/settings.json")
        #expect(cfg.port == 18720)
        #expect(cfg.cleanPath == "\(fakeHome)/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")
    }

    @Test("Resolves dev checkout fallback and CLI/env port precedence")
    func resolvesDevFallbackAndPortOverrides() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("airdesk-dev-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }

        let repo = tmp.appendingPathComponent("AirDesk-Mac", isDirectory: true)
        let nested = repo.appendingPathComponent("backend/native/macos/AirDeskMacApp/.build/debug", isDirectory: true)
        try fm.createDirectory(at: repo.appendingPathComponent("scripts"), withIntermediateDirectories: true)
        try fm.createDirectory(at: repo.appendingPathComponent("backend"), withIntermediateDirectories: true)
        try fm.createDirectory(at: nested, withIntermediateDirectories: true)
        try Data().write(to: repo.appendingPathComponent("scripts/launch_airdesk.py"))
        try Data().write(to: repo.appendingPathComponent("backend/main.py"))

        let envCfg = try AppConfig.resolve(
            arguments: ["AirDesk"],
            environment: ["AIRDESK_PORT": "19001"],
            bundleResourceURL: nil,
            bundleURL: nested,
            executableURL: nested.appendingPathComponent("AirDesk"),
            currentDirectoryURL: tmp,
            homeDirectory: tmp.path
        )
        #expect(envCfg.runningInsideAppBundle == false)
        #expect(envCfg.appPayloadDir.standardizedFileURL == repo.standardizedFileURL)
        #expect(envCfg.port == 19001)
        #expect(envCfg.lockFile.lastPathComponent == "airdesk_19001.lock")

        let cliCfg = try AppConfig.resolve(
            arguments: ["AirDesk", "--port", "19002", "--local-only"],
            environment: ["AIRDESK_PORT": "19001"],
            bundleResourceURL: nil,
            bundleURL: nested,
            executableURL: nested.appendingPathComponent("AirDesk"),
            currentDirectoryURL: tmp,
            homeDirectory: tmp.path
        )
        #expect(cliCfg.port == 19002)
        #expect(cliCfg.resolvedHost(settings: AppSettings(lanEnabled: true)) == "127.0.0.1")

        #expect(throws: AppConfigError.invalidPort("70000")) {
            _ = try AppConfig.resolve(
                arguments: ["AirDesk", "--port=70000"],
                environment: [:],
                bundleResourceURL: nil,
                bundleURL: nested,
                executableURL: nil,
                currentDirectoryURL: tmp,
                homeDirectory: tmp.path
            )
        }
    }

    @Test("SettingsStore preserves sibling keys atomically and handles defaults/corrupt JSON")
    func settingsStoreAtomicPreservesSiblings() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("airdesk-settings-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }
        let settingsURL = tmp.appendingPathComponent("settings.json")
        let store = SettingsStore(fileURL: settingsURL)

        // Missing file -> defaults true/true
        #expect(store.read() == AppSettings(lanEnabled: true, aiNotificationsEnabled: true))

        // Seed sibling backend keys
        try fm.createDirectory(at: tmp, withIntermediateDirectories: true)
        let initialJSON = """
        {
          "preferred_source": "Apple Music",
          "tablet_eco_options": {
            "wifi": true,
            "refresh_60hz": false
          },
          "custom_count": 42
        }
        """
        try Data(initialJSON.utf8).write(to: settingsURL)

        try store.setLanEnabled(false)
        try store.setAINotificationsEnabled(false)

        #expect(store.read() == AppSettings(lanEnabled: false, aiNotificationsEnabled: false))

        let raw = store.readRawDictionary()
        #expect(raw["preferred_source"] as? String == "Apple Music")
        #expect(raw["custom_count"] as? Int == 42)
        let eco = try #require(raw["tablet_eco_options"] as? [String: Any])
        #expect(eco["wifi"] as? Bool == true)
        #expect(eco["refresh_60hz"] as? Bool == false)

        // Ensure no leftover temp files remain in parent directory
        let contents = try fm.contentsOfDirectory(atPath: tmp.path)
        #expect(contents == ["settings.json"])

        // Corrupt JSON gracefully falls back to defaults
        try Data("{not-valid-json".utf8).write(to: settingsURL)
        #expect(store.read() == AppSettings(lanEnabled: true, aiNotificationsEnabled: true))
    }
}
