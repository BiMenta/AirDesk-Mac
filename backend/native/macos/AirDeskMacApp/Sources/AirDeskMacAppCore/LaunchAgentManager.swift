import Foundation

public struct LaunchAgentManager: Sendable {
    public static let defaultLabel = "com.airdesk.companion"

    public let label: String
    public let plistURL: URL
    public let homeDirectory: String

    public init(
        label: String = LaunchAgentManager.defaultLabel,
        plistURL: URL? = nil,
        homeDirectory: String = NSHomeDirectory()
    ) {
        self.label = label
        self.homeDirectory = homeDirectory
        if let plistURL {
            self.plistURL = plistURL
        } else {
            self.plistURL = URL(fileURLWithPath: homeDirectory, isDirectory: true)
                .appendingPathComponent("Library/LaunchAgents/\(label).plist", isDirectory: false)
        }
    }

    public var environmentPath: String {
        "\(homeDirectory)/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    }

    public func readPlist() -> [String: Any]? {
        guard let data = try? Data(contentsOf: plistURL),
              let raw = try? PropertyListSerialization.propertyList(from: data, options: [], format: nil),
              let dict = raw as? [String: Any]
        else {
            return nil
        }
        return dict
    }

    public func isEnabled() -> Bool {
        guard let dict = readPlist(),
              let plistLabel = dict["Label"] as? String,
              plistLabel == label,
              let programArgs = dict["ProgramArguments"] as? [String],
              !programArgs.isEmpty
        else {
            return false
        }
        return true
    }

    /// Writes or deletes the LaunchAgent plist directly without invoking `launchctl bootout` on self.
    public func setEnabled(_ enabled: Bool, executablePath: String) throws {
        if !enabled {
            do {
                try FileManager.default.removeItem(at: plistURL)
            } catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileNoSuchFileError {
                return
            } catch let error as NSError where error.domain == NSPOSIXErrorDomain && error.code == Int(ENOENT) {
                return
            }
            return
        }

        let plist: [String: Any] = [
            "Label": label,
            "ProgramArguments": [executablePath],
            "RunAtLoad": true,
            "KeepAlive": false,
            "EnvironmentVariables": [
                "PATH": environmentPath,
            ],
        ]
        let data = try PropertyListSerialization.data(
            fromPropertyList: plist,
            format: .xml,
            options: 0
        )
        try AtomicFileWriter.write(data, to: plistURL)
    }

    public static func defaultExecutablePath(
        bundle: Bundle = .main,
        fallbackArgument0: String? = ProcessInfo.processInfo.arguments.first
    ) -> String {
        if bundle.bundleURL.pathExtension.lowercased() == "app",
           let execURL = bundle.executableURL
        {
            return execURL.standardizedFileURL.path
        }
        if let arg0 = fallbackArgument0, !arg0.isEmpty {
            return URL(fileURLWithPath: arg0).standardizedFileURL.path
        }
        return "/Applications/AirDesk.app/Contents/MacOS/AirDesk"
    }
}
