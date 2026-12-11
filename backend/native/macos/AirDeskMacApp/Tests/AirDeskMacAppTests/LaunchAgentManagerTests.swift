import AirDeskMacAppCore
import Foundation
import Testing

@Suite("LaunchAgentManager Tests")
struct LaunchAgentManagerTests {
    @Test("Writes valid com.airdesk.companion plist with dynamic PATH and deletes cleanly")
    func writesAndRemovesLaunchAgentPlist() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("airdesk-launchagent-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }

        let fakeHome = tmp.appendingPathComponent("Users/tester", isDirectory: true).path
        let manager = LaunchAgentManager(homeDirectory: fakeHome)

        #expect(manager.plistURL.path == "\(fakeHome)/Library/LaunchAgents/com.airdesk.companion.plist")
        #expect(manager.isEnabled() == false)

        let appExec = "/Applications/AirDesk.app/Contents/MacOS/AirDesk"
        try manager.setEnabled(true, executablePath: appExec)

        #expect(manager.isEnabled() == true)
        let dict = try #require(manager.readPlist())
        #expect(dict["Label"] as? String == "com.airdesk.companion")
        #expect(dict["ProgramArguments"] as? [String] == [appExec])
        #expect(dict["RunAtLoad"] as? Bool == true)
        #expect(dict["KeepAlive"] as? Bool == false)

        let env = try #require(dict["EnvironmentVariables"] as? [String: String])
        #expect(env["PATH"] == "\(fakeHome)/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")

        // Disable removes plist cleanly and is idempotent
        try manager.setEnabled(false, executablePath: appExec)
        #expect(manager.isEnabled() == false)
        #expect(!fm.fileExists(atPath: manager.plistURL.path))
        try manager.setEnabled(false, executablePath: appExec)
    }
}
