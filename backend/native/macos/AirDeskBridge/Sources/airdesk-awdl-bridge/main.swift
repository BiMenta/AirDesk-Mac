import AirDeskBridgeCore
import Darwin
import Dispatch
import Foundation

// Parse CLI arguments and PIN before starting networking.
let cliConfig: CLIConfig
do {
    cliConfig = try CLIConfig.parse(
        arguments: CommandLine.arguments,
        environment: ProcessInfo.processInfo.environment
    )
} catch CLIConfigError.helpRequested {
    JSONEventEmitter.writeStderr(CLIConfig.usage + "\n")
    exit(0)
} catch {
    JSONEventEmitter.writeStderr("[airdesk-awdl-bridge] \(error)\n")
    exit(2)
}

let emitter = JSONEventEmitter()
let signalQueue = DispatchQueue(label: "com.airdesk.bridge.signals")

// Ignore default termination handlers so DispatchSource handles clean shutdown.
signal(SIGTERM, SIG_IGN)
signal(SIGINT, SIG_IGN)
signal(SIGPIPE, SIG_IGN)

final class ShutdownController: @unchecked Sendable {
    private let lock = NSLock()
    private var didShutdown = false

    func beginShutdown() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard !didShutdown else { return false }
        didShutdown = true
        return true
    }
}

let shutdownController = ShutdownController()

let server = BridgeServer(
    configuration: cliConfig.makeServerConfiguration(advertiseBonjour: true),
    onEvent: { event in
        emitter.emit(event)
        if case .error = event {
            if shutdownController.beginShutdown() {
                exit(1)
            }
        }
    }
)

let handleSignal: @Sendable () -> Void = {
    guard shutdownController.beginShutdown() else { return }
    server.stop()
    exit(0)
}

let sigtermSource = DispatchSource.makeSignalSource(signal: SIGTERM, queue: signalQueue)
sigtermSource.setEventHandler(handler: handleSignal)
sigtermSource.resume()

let sigintSource = DispatchSource.makeSignalSource(signal: SIGINT, queue: signalQueue)
sigintSource.setEventHandler(handler: handleSignal)
sigintSource.resume()

do {
    try server.start()
} catch {
    JSONEventEmitter.writeStderr("[airdesk-awdl-bridge] Failed to start listener: \(error.localizedDescription)\n")
    exit(1)
}

dispatchMain()
