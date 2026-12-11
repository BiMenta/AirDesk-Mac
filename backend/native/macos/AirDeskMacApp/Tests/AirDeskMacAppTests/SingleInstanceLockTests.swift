import AirDeskMacAppCore
import Darwin
import Foundation
import Testing

@Suite("SingleInstanceLock Tests")
struct SingleInstanceLockTests {
    @Test("Acquires exclusive flock, detects duplicate launch with PID, and releases cleanly")
    func acquiresDetectsDuplicateAndReleases() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("airdesk-lock-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }
        let lockURL = tmp.appendingPathComponent("airdesk_18720.lock")

        let lock1 = SingleInstanceLock(lockFileURL: lockURL)
        let lock2 = SingleInstanceLock(lockFileURL: lockURL)

        #expect(try lock1.tryAcquire() == .acquired)
        #expect(lock1.isLocked == true)

        let duplicate = try lock2.tryAcquire()
        #expect(duplicate == .alreadyRunning(existingPID: getpid()))
        #expect(lock2.isLocked == false)

        lock1.release()
        #expect(lock1.isLocked == false)

        #expect(try lock2.tryAcquire() == .acquired)
        #expect(lock2.isLocked == true)
        lock2.release()
    }

    @Test("Lock fd uses O_CLOEXEC so child processes do not inherit the instance lock")
    func childProcessDoesNotInheritLock() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("airdesk-cloexec-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }
        let lockURL = tmp.appendingPathComponent("airdesk_18721.lock")

        let lock1 = SingleInstanceLock(lockFileURL: lockURL)
        #expect(try lock1.tryAcquire() == .acquired)

        let child = Process()
        child.executableURL = URL(fileURLWithPath: "/bin/sleep")
        child.arguments = ["5"]
        try child.run()
        defer {
            if child.isRunning {
                child.terminate()
                child.waitUntilExit()
            }
        }

        // Release parent lock while child is still alive; lock2 MUST succeed because O_CLOEXEC closed fd in child.
        lock1.release()
        let lock2 = SingleInstanceLock(lockFileURL: lockURL)
        #expect(try lock2.tryAcquire() == .acquired)
        lock2.release()
    }
}
