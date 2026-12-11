import Darwin
import Foundation

// `struct flock` in `<sys/fcntl.h>` shadows `int flock(int, int)` in Swift's Darwin overlay.
@_silgen_name("flock")
private func posixFlock(_ fd: Int32, _ operation: Int32) -> Int32

public enum SingleInstanceLockResult: Equatable, Sendable {
    case acquired
    case alreadyRunning(existingPID: Int32?)
}

public final class SingleInstanceLock: @unchecked Sendable {
    public let lockFileURL: URL

    private let mutex = NSLock()
    private var fd: Int32 = -1

    public init(lockFileURL: URL) {
        self.lockFileURL = lockFileURL
    }

    public var isLocked: Bool {
        mutex.lock()
        defer { mutex.unlock() }
        return fd >= 0
    }

    public func tryAcquire() throws -> SingleInstanceLockResult {
        mutex.lock()
        defer { mutex.unlock() }

        if fd >= 0 {
            return .acquired
        }

        let parent = lockFileURL.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: parent, withIntermediateDirectories: true)

        // O_CLOEXEC ensures child processes (Python / AWDL bridge) never inherit the instance lock fd.
        let opened = Darwin.open(lockFileURL.path, O_CREAT | O_RDWR | O_CLOEXEC, 0o644)
        guard opened >= 0 else {
            throw NSError(
                domain: NSPOSIXErrorDomain,
                code: Int(errno),
                userInfo: [NSLocalizedDescriptionKey: "Failed to open lock file at \(lockFileURL.path)"]
            )
        }

        if posixFlock(opened, LOCK_EX | LOCK_NB) == 0 {
            _ = Darwin.ftruncate(opened, 0)
            _ = Darwin.lseek(opened, 0, SEEK_SET)
            let pidString = "\(getpid())\n"
            pidString.withCString { cStr in
                _ = Darwin.write(opened, cStr, strlen(cStr))
            }
            fd = opened
            return .acquired
        }

        let err = errno
        if err == EWOULDBLOCK || err == EAGAIN {
            let existingPID = Self.readPID(from: opened)
            Darwin.close(opened)
            return .alreadyRunning(existingPID: existingPID)
        }

        Darwin.close(opened)
        throw NSError(
            domain: NSPOSIXErrorDomain,
            code: Int(err),
            userInfo: [NSLocalizedDescriptionKey: "Failed to acquire flock on \(lockFileURL.path)"]
        )
    }

    public func release() {
        mutex.lock()
        let currentFD = fd
        fd = -1
        mutex.unlock()

        if currentFD >= 0 {
            _ = posixFlock(currentFD, LOCK_UN)
            _ = Darwin.close(currentFD)
        }
    }

    deinit {
        release()
    }

    private static func readPID(from fd: Int32) -> Int32? {
        _ = Darwin.lseek(fd, 0, SEEK_SET)
        var buffer = [CChar](repeating: 0, count: 64)
        let n = Darwin.read(fd, &buffer, buffer.count - 1)
        guard n > 0 else { return nil }
        let bytes = buffer.prefix(n).map { UInt8(bitPattern: $0) }
        guard let text = String(bytes: bytes, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
            let pid = Int32(text),
            pid > 0
        else {
            return nil
        }
        return pid
    }
}
