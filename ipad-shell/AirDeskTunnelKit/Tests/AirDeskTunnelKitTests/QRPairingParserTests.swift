import Testing
@testable import AirDeskTunnelKit

@Suite("QRPairingParser Tests")
struct QRPairingParserTests {
    @Test("Parses Bonjour /pair QR URL with PIN")
    func parsesBonjourPairQRWithPin() {
        let parsed = QRPairingParser.parse("http://BiMateBook.local:18720/?pin=8492")
        #expect(parsed != nil)
        #expect(parsed?.pin == "8492")
        #expect(parsed?.host == "BiMateBook.local")
        #expect(parsed?.port == 18720)
        #expect(parsed?.suggestedMacName == "BiMateBook")
        #expect(parsed?.url?.absoluteString == "http://BiMateBook.local:18720/?pin=8492")
        #expect(parsed?.baseURL?.absoluteString == "http://BiMateBook.local:18720/")
    }

    @Test("Parses LAN IP /pair QR URL with PIN")
    func parsesLANIPPairQRWithPin() {
        let parsed = QRPairingParser.parse("  http://10.194.17.54:18720/?pin=123456  ")
        #expect(parsed != nil)
        #expect(parsed?.pin == "123456")
        #expect(parsed?.host == "10.194.17.54")
        #expect(parsed?.port == 18720)
        #expect(parsed?.suggestedMacName == nil)
        #expect(parsed?.baseURL?.absoluteString == "http://10.194.17.54:18720/")
    }

    @Test("Parses raw 4-16 digit PIN strings")
    func parsesRawDigitsPin4To16() {
        let pin4 = QRPairingParser.parse("8492")
        #expect(pin4?.pin == "8492")
        #expect(pin4?.host == nil)
        #expect(pin4?.url == nil)

        let pin16 = QRPairingParser.parse("  1234567890123456\n")
        #expect(pin16?.pin == "1234567890123456")
    }

    @Test("Parses direct URL with and without explicit scheme")
    func parsesDirectURLWithAndWithoutScheme() {
        let https = QRPairingParser.parse("https://mac.tailnet.ts.net:18720")
        #expect(https?.host == "mac.tailnet.ts.net")
        #expect(https?.port == 18720)
        #expect(https?.pin == nil)
        #expect(https?.url?.absoluteString == "https://mac.tailnet.ts.net:18720")

        let bare = QRPairingParser.parse("192.168.1.15:18720/?pin=9876")
        #expect(bare?.pin == "9876")
        #expect(bare?.host == "192.168.1.15")
        #expect(bare?.port == 18720)
        #expect(bare?.baseURL?.absoluteString == "http://192.168.1.15:18720/")
    }

    @Test("Parses custom airdesk:// scheme")
    func parsesCustomAirDeskScheme() {
        let custom = QRPairingParser.parse("airdesk://pair?pin=8492&host=MacBookPro")
        #expect(custom?.pin == "8492")
        #expect(custom?.host == "MacBookPro")
        #expect(custom?.suggestedMacName == "MacBookPro")
        #expect(custom?.url == nil)
    }

    @Test("Rejects empty, malformed, and out-of-range inputs")
    func rejectsInvalidInputs() {
        #expect(QRPairingParser.parse("") == nil)
        #expect(QRPairingParser.parse("   ") == nil)
        #expect(QRPairingParser.parse("123") == nil)
        #expect(QRPairingParser.parse("12345678901234567") == nil)
        #expect(QRPairingParser.parse("random text without url") == nil)
        #expect(QRPairingParser.parse("ftp://192.168.1.10/file") == nil)
    }
}
