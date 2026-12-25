import Foundation

/// Reads new mails from Apple Mail (read-only: nothing is moved, marked or sent).
///
/// Like `AppleMailSender`, every value is passed as an Apple Event parameter to an AppleScript
/// handler – never spliced into script source.
public protocol MailScanning: Sendable {
    func scan(account: String, daysBack: Int, known: [String], thorough: Bool,
              from start: MailScanner.Bookmark?) async throws -> MailScanner.Pass
}

public struct AppleMailAlertReader: MailScanning {
    public init() {}

    public static let scriptSource = #"""
    on account_names()
        tell application "Mail"
            return name of every account
        end tell
    end account_names
    """#

    public func scan(account: String, daysBack: Int, known: [String], thorough: Bool,
                     from start: MailScanner.Bookmark?) async throws -> MailScanner.Pass {
        try await MailScanner.scan(account: account, daysBack: daysBack, known: known, thorough: thorough, from: start)
    }

    /// Names of the accounts configured in Mail (for the settings picker).
    public func accountNames() async throws -> [String] {
        try await AppleMailSender.call("account_names", [], source: Self.scriptSource) { result in
            guard result.numberOfItems > 0 else { return [String]() }
            return (1...result.numberOfItems).compactMap { result.atIndex($0)?.stringValue }
        }
    }
}
