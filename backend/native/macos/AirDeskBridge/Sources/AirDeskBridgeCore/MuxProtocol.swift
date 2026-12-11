import Foundation

/// Wire frame types for the 9-byte Big-Endian AirDesk stream multiplexer.
public enum MuxFrameType: UInt8, Sendable, Equatable, CaseIterable {
    case open = 0x01
    case data = 0x02
    case close = 0x03
    case ping = 0x04
    case pong = 0x05
    case openErr = 0x06
    case hello = 0x07
}

/// Shared constants for the AirDesk binary multiplexer wire format.
public enum MuxProtocol {
    /// Fixed header size: 1 byte type + 4 bytes BE streamId + 4 bytes BE payloadLen.
    public static let headerSize = 9

    /// Strict upper bound on frame payload size (1 MiB). Frames exceeding this are rejected.
    public static let maxPayloadLength: UInt32 = 1_048_576

    /// Maximum payload bytes emitted per `DATA` frame to prevent head-of-line blocking.
    public static let maxDataChunkSize = 65_536
}

/// Errors produced while encoding or decoding mux frames.
public enum MuxCodecError: Error, Sendable, Equatable, CustomStringConvertible {
    case unknownFrameType(UInt8)
    case payloadTooLarge(UInt32)

    public var description: String {
        switch self {
        case .unknownFrameType(let raw):
            return String(format: "Unknown mux frame type: 0x%02X", raw)
        case .payloadTooLarge(let length):
            return "Mux frame payload length \(length) exceeds maximum \(MuxProtocol.maxPayloadLength)"
        }
    }
}

/// A single multiplexed protocol frame.
public struct MuxFrame: Sendable, Equatable {
    public let type: MuxFrameType
    public let streamId: UInt32
    public let payload: Data

    public init(type: MuxFrameType, streamId: UInt32, payload: Data = Data()) {
        self.type = type
        self.streamId = streamId
        self.payload = payload
    }

    /// Encodes the frame into its 9-byte Big-Endian header followed by `payload`.
    public func encode() throws -> Data {
        guard payload.count <= Int(MuxProtocol.maxPayloadLength) else {
            throw MuxCodecError.payloadTooLarge(UInt32(clamping: payload.count))
        }

        var output = Data(capacity: MuxProtocol.headerSize + payload.count)
        output.append(type.rawValue)

        var streamIdBE = streamId.bigEndian
        withUnsafeBytes(of: &streamIdBE) { output.append(contentsOf: $0) }

        var payloadLenBE = UInt32(payload.count).bigEndian
        withUnsafeBytes(of: &payloadLenBE) { output.append(contentsOf: $0) }

        if !payload.isEmpty {
            output.append(payload)
        }
        return output
    }

    /// Splits a potentially large payload into `DATA` frames of at most `maxChunkSize` bytes.
    public static func encodeDataChunks(
        streamId: UInt32,
        payload: Data,
        maxChunkSize: Int = MuxProtocol.maxDataChunkSize
    ) throws -> [Data] {
        guard !payload.isEmpty else { return [] }
        let effectiveChunkSize = max(1, min(maxChunkSize, Int(MuxProtocol.maxPayloadLength)))

        if payload.count <= effectiveChunkSize {
            return [try MuxFrame(type: .data, streamId: streamId, payload: payload).encode()]
        }

        var frames: [Data] = []
        frames.reserveCapacity((payload.count + effectiveChunkSize - 1) / effectiveChunkSize)

        var offset = payload.startIndex
        while offset < payload.endIndex {
            let nextEnd = payload.index(offset, offsetBy: effectiveChunkSize, limitedBy: payload.endIndex)
                ?? payload.endIndex
            let slice = Data(payload[offset..<nextEnd])
            frames.append(try MuxFrame(type: .data, streamId: streamId, payload: slice).encode())
            offset = nextEnd
        }
        return frames
    }
}

/// Incremental, fragmentation-safe streaming decoder for 9-byte Big-Endian mux frames.
public struct MuxFrameDecoder: Sendable {
    private var buffer = Data()
    private var readOffset = 0

    public init() {}

    /// Number of undecoded bytes currently buffered.
    public var bufferedByteCount: Int {
        buffer.count - readOffset
    }

    /// Appends incoming stream bytes and returns all complete frames decoded so far.
    public mutating func decode(_ chunk: Data) throws -> [MuxFrame] {
        if !chunk.isEmpty {
            buffer.append(chunk)
        }

        var decoded: [MuxFrame] = []

        while true {
            let available = buffer.count - readOffset
            guard available >= MuxProtocol.headerSize else { break }

            let headerResult: Result<(MuxFrameType, UInt32, UInt32), MuxCodecError> = buffer.withUnsafeBytes { raw in
                let base = raw.bindMemory(to: UInt8.self)
                let rawType = base[readOffset]
                guard let frameType = MuxFrameType(rawValue: rawType) else {
                    return .failure(.unknownFrameType(rawType))
                }

                let streamId = (UInt32(base[readOffset + 1]) << 24)
                    | (UInt32(base[readOffset + 2]) << 16)
                    | (UInt32(base[readOffset + 3]) << 8)
                    | UInt32(base[readOffset + 4])

                let payloadLen = (UInt32(base[readOffset + 5]) << 24)
                    | (UInt32(base[readOffset + 6]) << 16)
                    | (UInt32(base[readOffset + 7]) << 8)
                    | UInt32(base[readOffset + 8])

                if payloadLen > MuxProtocol.maxPayloadLength {
                    return .failure(.payloadTooLarge(payloadLen))
                }

                return .success((frameType, streamId, payloadLen))
            }

            let (frameType, streamId, payloadLen) = try headerResult.get()
            let totalFrameLength = MuxProtocol.headerSize + Int(payloadLen)
            guard available >= totalFrameLength else { break }

            let payload: Data
            if payloadLen == 0 {
                payload = Data()
            } else {
                payload = buffer.withUnsafeBytes { raw in
                    let start = raw.baseAddress!.advanced(by: readOffset + MuxProtocol.headerSize)
                    return Data(bytes: start, count: Int(payloadLen))
                }
            }

            readOffset += totalFrameLength
            decoded.append(MuxFrame(type: frameType, streamId: streamId, payload: payload))
        }

        compactIfNeeded()
        return decoded
    }

    private mutating func compactIfNeeded() {
        if readOffset == buffer.count {
            buffer.removeAll(keepingCapacity: buffer.count <= 262_144)
            readOffset = 0
        } else if readOffset >= 65_536 && readOffset >= buffer.count / 2 {
            buffer = Data(buffer.dropFirst(readOffset))
            readOffset = 0
        }
    }
}
