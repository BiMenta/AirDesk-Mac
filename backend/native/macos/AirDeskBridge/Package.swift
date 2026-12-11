// swift-tools-version: 6.0
import Foundation
import PackageDescription

// On macOS Command Line Tools without full Xcode.app, Swift 6.4's default build system
// needs the CLT testing macro plugin directory on the compiler plugin search path.
let cltTestingPluginDir = "/Library/Developer/CommandLineTools/usr/lib/swift/host/plugins/testing"
var testSwiftSettings: [SwiftSetting] = [
    .swiftLanguageMode(.v6),
]
if FileManager.default.fileExists(atPath: cltTestingPluginDir + "/libTestingMacros.dylib") {
    testSwiftSettings.append(.unsafeFlags(["-plugin-path", cltTestingPluginDir]))
}

let package = Package(
    name: "AirDeskBridge",
    platforms: [
        .macOS(.v14),
    ],
    products: [
        .library(
            name: "AirDeskBridgeCore",
            targets: ["AirDeskBridgeCore"]
        ),
        .executable(
            name: "airdesk-awdl-bridge",
            targets: ["airdesk-awdl-bridge"]
        ),
    ],
    targets: [
        .target(
            name: "AirDeskBridgeCore",
            dependencies: [],
            swiftSettings: [
                .swiftLanguageMode(.v6),
            ]
        ),
        .executableTarget(
            name: "airdesk-awdl-bridge",
            dependencies: ["AirDeskBridgeCore"],
            swiftSettings: [
                .swiftLanguageMode(.v6),
            ]
        ),
        .testTarget(
            name: "AirDeskBridgeTests",
            dependencies: ["AirDeskBridgeCore"],
            swiftSettings: testSwiftSettings
        ),
    ]
)
