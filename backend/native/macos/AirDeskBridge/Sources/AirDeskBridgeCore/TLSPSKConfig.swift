import CryptoKit
import Foundation
@preconcurrency import Network
import Security

/// Shared AWDL / Bonjour and TLS-PSK configuration matching `AirDeskTunnelKit` on iPadOS.
public enum TLSPSKConfig {
    /// Bonjour service type advertised over AWDL and LAN.
    public static let serviceType = "_airdesk._tcp"

    /// Domain-separation prefix for deriving the 32-byte TLS-PSK from the AirDesk PIN.
    public static let pskDomainPrefix = "airdesk-psk-v1:"

    /// Fixed UTF-8 PSK identity negotiated by Mac bridge and iPad shell.
    public static let pskIdentity = "airdesk-v1"

    /// Protocol version advertised in the Bonjour TXT record.
    public static let protocolVersion = "1"

    /// TLS authentication mode advertised in the Bonjour TXT record.
    public static let tlsMode = "psk"

    /// IANA code point for `TLS_PSK_WITH_AES_128_GCM_SHA256` (RFC 5487).
    public static let pskCipherSuiteRawValue: UInt16 = 0x00A8

    /// Derives the 32-byte pre-shared key:
    /// `SHA256(UTF-8("airdesk-psk-v1:" + pin.trimmingCharacters(in: .whitespacesAndNewlines)))`.
    public static func derivePSK(pin: String) -> Data {
        let normalizedPin = pin.trimmingCharacters(in: .whitespacesAndNewlines)
        let input = Data((pskDomainPrefix + normalizedPin).utf8)
        let digest = SHA256.hash(data: input)
        return Data(digest)
    }

    /// Creates a copied `dispatch_data_t` (`__DispatchData`) safe to pass into Security.framework APIs.
    public static func makeDispatchData(_ data: Data) -> __DispatchData {
        data.withUnsafeBytes { rawBuffer in
            DispatchData(bytes: rawBuffer) as __DispatchData
        }
    }

    /// Builds `NWParameters` configured with TCP (low-latency `noDelay` + keepalive),
    /// TLS 1.2 PSK mutual authentication (`TLS_PSK_WITH_AES_128_GCM_SHA256`), and optional AWDL P2P.
    public static func makeTLSParameters(
        pin: String,
        includePeerToPeer: Bool = true
    ) -> NWParameters {
        let tlsOptions = NWProtocolTLS.Options()
        let secOptions = tlsOptions.securityProtocolOptions

        let pskData = derivePSK(pin: pin)
        let identityData = Data(pskIdentity.utf8)

        let pskDispatchData = makeDispatchData(pskData)
        let identityDispatchData = makeDispatchData(identityData)

        // Apple Security.framework negotiates TLS-PSK cipher suites at TLS 1.2.
        sec_protocol_options_set_min_tls_protocol_version(secOptions, .TLSv12)
        sec_protocol_options_set_max_tls_protocol_version(secOptions, .TLSv12)

        let cipherSuite = tls_ciphersuite_t(rawValue: pskCipherSuiteRawValue)
            ?? unsafeBitCast(pskCipherSuiteRawValue, to: tls_ciphersuite_t.self)
        sec_protocol_options_append_tls_ciphersuite(secOptions, cipherSuite)
        sec_protocol_options_add_pre_shared_key(secOptions, pskDispatchData, identityDispatchData)

        let tcpOptions = NWProtocolTCP.Options()
        tcpOptions.noDelay = true
        tcpOptions.enableKeepalive = true
        tcpOptions.keepaliveIdle = 15
        tcpOptions.keepaliveInterval = 5
        tcpOptions.keepaliveCount = 3

        let parameters = NWParameters(tls: tlsOptions, tcp: tcpOptions)
        parameters.includePeerToPeer = includePeerToPeer
        parameters.allowLocalEndpointReuse = true
        return parameters
    }

    /// Builds the Bonjour TXT record advertised on `_airdesk._tcp`.
    /// Never includes the PIN or derived PSK.
    public static func makeTXTRecord(serviceName: String, targetPort: UInt16) -> NWTXTRecord {
        var txt = NWTXTRecord()
        txt["v"] = protocolVersion
        txt["host"] = serviceName
        txt["port"] = String(targetPort)
        txt["tls"] = tlsMode
        return txt
    }
}
