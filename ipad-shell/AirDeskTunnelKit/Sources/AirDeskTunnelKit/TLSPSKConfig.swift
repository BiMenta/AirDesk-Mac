import CryptoKit
import Dispatch
import Foundation
import Network
import Security

/// Shared Bonjour, AWDL, and TLS-PSK configuration matching `mac-awdl-bridge` byte-for-byte.
public enum TLSPSKConfig {
    /// Bonjour / AWDL service type advertised by the Mac AirDesk bridge.
    public static let serviceType = "_airdesk._tcp"

    /// Domain-separation prefix used when deriving the 32-byte PSK from the pairing PIN.
    public static let pskDomainPrefix = "airdesk-psk-v1:"

    /// Fixed UTF-8 PSK identity sent during TLS 1.2 handshake.
    public static let pskIdentityString = "airdesk-v1"

    /// `TLS_PSK_WITH_AES_128_GCM_SHA256` (RFC 5487, 0x00A8).
    public static let pskCipherSuiteRawValue: UInt16 = 0x00A8

    /// Derives the 32-byte PSK key: `SHA256(UTF-8("airdesk-psk-v1:" + trimmedPin))`.
    public static func derivePSKKey(pin: String) -> Data {
        let trimmed = pin.trimmingCharacters(in: .whitespacesAndNewlines)
        let material = Data((pskDomainPrefix + trimmed).utf8)
        let digest = SHA256.hash(data: material)
        return Data(digest)
    }

    /// Returns the UTF-8 PSK identity bytes (`"airdesk-v1"`).
    public static func pskIdentityData() -> Data {
        Data(pskIdentityString.utf8)
    }

    /// Creates `NWProtocolTLS.Options` configured for TLS 1.2 PSK mutual authentication.
    public static func makeTLSOptions(pin: String) -> NWProtocolTLS.Options {
        let tlsOptions = NWProtocolTLS.Options()
        let secOpts = tlsOptions.securityProtocolOptions

        sec_protocol_options_set_min_tls_protocol_version(secOpts, .TLSv12)
        sec_protocol_options_set_max_tls_protocol_version(secOpts, .TLSv12)

        if let suite = tls_ciphersuite_t(rawValue: pskCipherSuiteRawValue) {
            sec_protocol_options_append_tls_ciphersuite(secOpts, suite)
        }

        let keyData = derivePSKKey(pin: pin)
        let idData = pskIdentityData()

        let pskDispatchData = keyData.withUnsafeBytes { rawBuffer in
            DispatchData(bytes: rawBuffer)
        }
        let idDispatchData = idData.withUnsafeBytes { rawBuffer in
            DispatchData(bytes: rawBuffer)
        }

        sec_protocol_options_add_pre_shared_key(
            secOpts,
            pskDispatchData as __DispatchData,
            idDispatchData as __DispatchData
        )

        return tlsOptions
    }

    /// Builds `NWParameters` for an AWDL / Bonjour TLS-PSK client connection.
    /// Sets `includePeerToPeer = true` to enable Apple AWDL direct Wi-Fi bypassing AP isolation.
    public static func makeAWDLClientParameters(
        pin: String,
        includePeerToPeer: Bool = true
    ) -> NWParameters {
        let tlsOptions = makeTLSOptions(pin: pin)
        let tcpOptions = NWProtocolTCP.Options()
        tcpOptions.noDelay = true
        tcpOptions.enableKeepalive = true
        tcpOptions.keepaliveIdle = 15
        tcpOptions.keepaliveInterval = 5
        tcpOptions.keepaliveCount = 3

        let params = NWParameters(tls: tlsOptions, tcp: tcpOptions)
        params.includePeerToPeer = includePeerToPeer
        return params
    }

    /// Builds `NWParameters` for a TLS-PSK listener (used in integration tests and symmetric checks).
    public static func makeTLSServerParameters(
        pin: String,
        includePeerToPeer: Bool = false
    ) -> NWParameters {
        let tlsOptions = makeTLSOptions(pin: pin)
        let tcpOptions = NWProtocolTCP.Options()
        tcpOptions.noDelay = true

        let params = NWParameters(tls: tlsOptions, tcp: tcpOptions)
        params.includePeerToPeer = includePeerToPeer
        params.allowLocalEndpointReuse = true
        return params
    }
}
