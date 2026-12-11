import AirDeskBridgeCore
import Foundation
import Testing

@Suite("MuxProtocol Codec Tests")
struct MuxProtocolTests {
    @Test("Round-trips all 7 frame types with exact 9-byte Big-Endian header layout")
    func roundTripAllFrameTypes() throws {
        let testCases: [(MuxFrameType, UInt32, Data)] = [
            (.open, 1, Data()),
            (.data, 0x0102_0304, Data("GET /api/state HTTP/1.1\r\n\r\n".utf8)),
            (.close, 42, Data()),
            (.ping, 0, Data("ping-123".utf8)),
            (.pong, 0, Data("ping-123".utf8)),
            (.openErr, 7, Data("connection refused".utf8)),
            (.hello, 0, Data(#"{"role":"mac","v":1,"port":18720}"#.utf8)),
        ]

        var wire = Data()
        for (type, streamId, payload) in testCases {
            let frame = MuxFrame(type: type, streamId: streamId, payload: payload)
            let encoded = try frame.encode()

            #expect(encoded.count == MuxProtocol.headerSize + payload.count)
            #expect(encoded[0] == type.rawValue)
            // Verify Big-Endian streamId bytes
            #expect(encoded[1] == UInt8((streamId >> 24) & 0xFF))
            #expect(encoded[2] == UInt8((streamId >> 16) & 0xFF))
            #expect(encoded[3] == UInt8((streamId >> 8) & 0xFF))
            #expect(encoded[4] == UInt8(streamId & 0xFF))
            // Verify Big-Endian payloadLen bytes
            let len = UInt32(payload.count)
            #expect(encoded[5] == UInt8((len >> 24) & 0xFF))
            #expect(encoded[6] == UInt8((len >> 16) & 0xFF))
            #expect(encoded[7] == UInt8((len >> 8) & 0xFF))
            #expect(encoded[8] == UInt8(len & 0xFF))
            #expect(Data(encoded.dropFirst(9)) == payload)

            wire.append(encoded)
        }

        // Decode all concatenated frames in a single shot
        var decoder = MuxFrameDecoder()
        let decoded = try decoder.decode(wire)
        #expect(decoder.bufferedByteCount == 0)
        #expect(decoded.count == testCases.count)

        for (idx, (type, streamId, payload)) in testCases.enumerated() {
            #expect(decoded[idx] == MuxFrame(type: type, streamId: streamId, payload: payload))
        }
    }

    @Test("Decodes arbitrarily fragmented streams including 1-byte chunks")
    func decodesOneByteAtATime() throws {
        let frames: [MuxFrame] = [
            MuxFrame(type: .hello, streamId: 0, payload: Data(#"{"v":1}"#.utf8)),
            MuxFrame(type: .open, streamId: 100),
            MuxFrame(type: .data, streamId: 100, payload: Data((0..<512).map { UInt8($0 & 0xFF) })),
            MuxFrame(type: .ping, streamId: 0, payload: Data([0xDE, 0xAD, 0xBE, 0xEF])),
            MuxFrame(type: .close, streamId: 100),
        ]

        var stream = Data()
        for frame in frames {
            stream.append(try frame.encode())
        }

        var decoder = MuxFrameDecoder()
        var recovered: [MuxFrame] = []
        for byte in stream {
            let batch = try decoder.decode(Data([byte]))
            recovered.append(contentsOf: batch)
        }

        #expect(recovered == frames)
        #expect(decoder.bufferedByteCount == 0)
    }

    @Test("Splits large DATA payloads into <= 65536-byte chunks")
    func chunksLargeDataPayloads() throws {
        let totalSize = 200_000
        let payload = Data((0..<totalSize).map { UInt8(($0 * 31) & 0xFF) })
        let encodedChunks = try MuxFrame.encodeDataChunks(streamId: 9, payload: payload)

        #expect(encodedChunks.count == 4) // 65536 + 65536 + 65536 + 3392

        var decoder = MuxFrameDecoder()
        var reassembled = Data()
        for chunk in encodedChunks {
            let frames = try decoder.decode(chunk)
            #expect(frames.count == 1)
            #expect(frames[0].type == .data)
            #expect(frames[0].streamId == 9)
            #expect(frames[0].payload.count <= MuxProtocol.maxDataChunkSize)
            reassembled.append(frames[0].payload)
        }

        #expect(reassembled == payload)
    }

    @Test("Accepts max payload 1_048_576 and strictly rejects 1_048_577")
    func enforcesMaxPayloadLimit() throws {
        let maxData = Data(repeating: 0x41, count: Int(MuxProtocol.maxPayloadLength))
        let maxFrame = MuxFrame(type: .data, streamId: 5, payload: maxData)
        let encoded = try maxFrame.encode()

        var decoder = MuxFrameDecoder()
        // Feed in 17 KiB chunks to also exercise buffer compaction
        var recovered: [MuxFrame] = []
        var offset = 0
        while offset < encoded.count {
            let end = min(offset + 17_408, encoded.count)
            recovered.append(contentsOf: try decoder.decode(encoded[offset..<end]))
            offset = end
        }
        #expect(recovered.count == 1)
        #expect(recovered[0].payload.count == Int(MuxProtocol.maxPayloadLength))
        #expect(decoder.bufferedByteCount == 0)

        // Encoding > 1 MiB fails
        let oversized = Data(repeating: 0x42, count: Int(MuxProtocol.maxPayloadLength) + 1)
        #expect(throws: MuxCodecError.payloadTooLarge(MuxProtocol.maxPayloadLength + 1)) {
            _ = try MuxFrame(type: .data, streamId: 5, payload: oversized).encode()
        }

        // Decoding header advertising payloadLen = 1_048_577 fails immediately without waiting for body
        var badHeader = Data([MuxFrameType.data.rawValue, 0, 0, 0, 1])
        var badLenBE = (MuxProtocol.maxPayloadLength + 1).bigEndian
        withUnsafeBytes(of: &badLenBE) { badHeader.append(contentsOf: $0) }

        var badDecoder = MuxFrameDecoder()
        #expect(throws: MuxCodecError.payloadTooLarge(MuxProtocol.maxPayloadLength + 1)) {
            _ = try badDecoder.decode(badHeader)
        }
    }

    @Test("Rejects unknown frame types immediately")
    func rejectsUnknownFrameType() {
        for rawType: UInt8 in [0x00, 0x08, 0x7F, 0xFF] {
            let badHeader = Data([rawType, 0, 0, 0, 1, 0, 0, 0, 0])
            var decoder = MuxFrameDecoder()
            #expect(throws: MuxCodecError.unknownFrameType(rawType)) {
                _ = try decoder.decode(badHeader)
            }
        }
    }
}
