// swift-tools-version: 5.9
import Foundation
import PackageDescription

var testSwiftSettings: [SwiftSetting] = []
let cltTestingPlugin = "/Library/Developer/CommandLineTools/usr/lib/swift/host/plugins/testing/libTestingMacros.dylib"
let devDir = ProcessInfo.processInfo.environment["DEVELOPER_DIR"] ?? ""
let hasXcode = devDir.contains(".app") || FileManager.default.fileExists(atPath: "/Applications/Xcode.app")
if !hasXcode && FileManager.default.fileExists(atPath: cltTestingPlugin) {
    // Work around Swift 6.4 CLT SwiftBuild not forwarding libTestingMacros.dylib automatically.
    testSwiftSettings.append(.unsafeFlags(["-load-plugin-library", cltTestingPlugin]))
}

let package = Package(
    name: "AirDeskTunnelKit",
    platforms: [
        .iOS(.v16),
        .macOS(.v13),
    ],
    products: [
        .library(
            name: "AirDeskTunnelKit",
            targets: ["AirDeskTunnelKit"]
        ),
    ],
    targets: [
        .target(
            name: "AirDeskTunnelKit",
            path: "Sources/AirDeskTunnelKit"
        ),
        .testTarget(
            name: "AirDeskTunnelKitTests",
            dependencies: ["AirDeskTunnelKit"],
            path: "Tests/AirDeskTunnelKitTests",
            swiftSettings: testSwiftSettings
        ),
    ]
)
