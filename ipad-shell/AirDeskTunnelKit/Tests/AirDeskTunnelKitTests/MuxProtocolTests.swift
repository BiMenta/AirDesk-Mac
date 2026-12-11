import Dispatch
import Foundation
import Network
import Testing
@testable import AirDeskTunnelKit

@Suite("MuxProtocol Tests")
struct MuxProtocolTests {
    @Test("Frame encode/decode exact Big-Endian wire layout")
    func frameEncodeDecodeExactBigEndianWireLayout() throws {
        let payload = Data("hello-airdesk".utf8)
        let frame = MuxFrame(type: .data, streamId: 0x0102_0304, payload: payload)
        let encoded = try frame.encode()

        #expect(encoded.count == 9 + payload.count)
        #expect(encoded[0] == 0x02)
        #expect(Array(encoded[1...4]) == [0x01, 0x02, 0x03, 0x04])
        #expect(Array(encoded[5...8]) == [0x00, 0x00, 0x00, 0x0D])
        #expect(Data(encoded[9...]) == payload)

        let header = try MuxFrame.decodeHeader(from: encoded)
        #expect(header.type == .data)
        #expect(header.streamId == 0x0102_0304)
        #expect(header.payloadLen == UInt32(payload.count))
    }

    @Test("All 7 frame types round-trip byte-by-byte across fragmentation")
    func allSevenFrameTypesRoundTrip() throws {
        let decoder = MuxFrameDecoder()
        let samples: [MuxFrame] = [
            MuxFrame(type: .open, streamId: 1),
            MuxFrame(type: .data, streamId: 1, payload: Data([0xDE, 0xAD, 0xBE, 0xEF])),
            MuxFrame(type: .close, streamId: 1),
            MuxFrame(type: .ping, streamId: 0, payload: Data([1, 2, 3, 4, 5, 6, 7, 8])),
            MuxFrame(type: .pong, streamId: 0, payload: Data([1, 2, 3, 4, 5, 6, 7, 8])),
            MuxFrame(type: .openErr, streamId: 2, payload: Data("connection refused".utf8)),
            MuxFrame(type: .hello, streamId: 0, payload: Data(#"{"role":"mac","v":1,"port":18720}"#.utf8)),
        ]

        var wire = Data()
        for sample in samples {
            wire.append(try sample.encode())
        }

        var decoded: [MuxFrame] = []
        for byte in wire {
            decoded.append(contentsOf: try decoder.append(Data([byte])))
        }

        #expect(decoded == samples)
        #expect(decoder.bufferedCount == 0)
    }

    @Test("Rejects unknown frame type and payload exceeding 1 MiB")
    func rejectsUnknownFrameTypeAndOversizedPayload() {
        let badType = Data([0x09, 0, 0, 0, 1, 0, 0, 0, 0])
        #expect(throws: MuxError.unknownFrameType(0x09)) {
            _ = try MuxFrame.decodeHeader(from: badType)
        }

        let decoder = MuxFrameDecoder()
        #expect(throws: MuxError.unknownFrameType(0x09)) {
            _ = try decoder.append(badType)
        }

        let tooLargeLen: UInt32 = MuxConstants.maxPayloadLength + 1
        var tooLargeHeader = Data([MuxFrameType.data.rawValue, 0, 0, 0, 1])
        var lenBE = tooLargeLen.bigEndian
        withUnsafeBytes(of: &lenBE) { tooLargeHeader.append(contentsOf: $0) }
        #expect(throws: MuxError.payloadTooLarge(tooLargeLen)) {
            _ = try MuxFrame.decodeHeader(from: tooLargeHeader)
        }

        let oversizedFrame = MuxFrame(
            type: .data,
            streamId: 1,
            payload: Data(repeating: 0x41, count: Int(MuxConstants.maxPayloadLength) + 1)
        )
        #expect(throws: MuxError.payloadTooLarge(MuxConstants.maxPayloadLength + 1)) {
            _ = try oversizedFrame.encode()
        }
    }

    @Test("MuxClientSession concurrent streams, >64KB chunking, PING/PONG heartbeat, and OPEN_ERR")
    func muxClientSessionConcurrentStreamsChunkingHeartbeatAndOpenErr() async throws {
        let server = try MockMuxServer(mode: .echo)
        defer { server.stop() }

        let port = try server.startSync()
        let conn = NWConnection(
            host: .ipv4(.loopback),
            port: NWEndpoint.Port(rawValue: port)!,
            using: .tcp
        )
        let session = MuxClientSession(
            connection: conn,
            transportMode: .usb,
            heartbeatInterval: 0.2,
            pongTimeout: 3.0,
            sendClientHello: true
        )
        defer { session.close() }

        let readyLatch = AsyncLatch<Void>()
        let helloLatch = AsyncLatch<MuxHelloPayload>()
        let rttLatch = AsyncLatch<TimeInterval>()

        session.onStateChange = { state in
            if state == .ready {
                readyLatch.resolve(())
            }
        }
        session.onHello = { hello in
            if hello.role == "mac" && hello.port == 18720 {
                helloLatch.resolve(hello)
            }
        }
        session.onRTT = { rtt in
            if rtt >= 0 {
                rttLatch.resolve(rtt)
            }
        }

        session.start()
        try await readyLatch.wait(timeout: 5.0)
        let hello = try await helloLatch.wait(timeout: 5.0)
        #expect(hello.role == "mac")
        #expect(hello.port == 18720)

        let bigPayload = Data((0..<150_000).map { UInt8($0 & 0xFF) })
        let smallPayload = Data("ping-stream-2".utf8)

        let stream1Latch = AsyncLatch<Data>()
        let stream2Latch = AsyncLatch<Data>()

        let s1Box = LockedBox(Data())
        let s2Box = LockedBox(Data())

        let maybeH1 = session.openStream(
            onData: { chunk in
                let snap: Data? = s1Box.withValue { buf in
                    buf.append(chunk)
                    return buf.count >= bigPayload.count ? buf : nil
                }
                if let snap { stream1Latch.resolve(snap) }
            },
            onClose: { _ in }
        )
        let h1 = try #require(maybeH1)

        let maybeH2 = session.openStream(
            onData: { chunk in
                let snap: Data? = s2Box.withValue { buf in
                    buf.append(chunk)
                    return buf.count >= smallPayload.count ? buf : nil
                }
                if let snap { stream2Latch.resolve(snap) }
            },
            onClose: { _ in }
        )
        let h2 = try #require(maybeH2)

        #expect(h1.streamId != h2.streamId)
        #expect(h1.streamId >= 1)

        h1.send(bigPayload)
        h2.send(smallPayload)

        let got1 = try await stream1Latch.wait(timeout: 6.0)
        let got2 = try await stream2Latch.wait(timeout: 6.0)
        let rtt = try await rttLatch.wait(timeout: 5.0)

        #expect(got1 == bigPayload)
        #expect(got2 == smallPayload)
        #expect(rtt >= 0)
        #expect(server.maxObservedDataChunkSize <= MuxConstants.maxDataChunkSize)

        h1.close()
        h2.close()

        // Verify OPEN_ERR propagation
        server.rejectNextOpenWithReason = "target_refused"
        let openErrLatch = AsyncLatch<String?>()
        _ = session.openStream(
            onData: { _ in },
            onClose: { reason in
                openErrLatch.resolve(reason)
            }
        )
        let reason = try await openErrLatch.wait(timeout: 5.0)
        #expect(reason == "target_refused")
    }
}
