import Foundation

// Employer replies ("Rückmeldungen") from the user's mailbox.
//
// The app reads – read-only, nothing is moved, marked or sent – the e-mails employers send about
// applications (Absage, Einladung, "bitte senden Sie uns noch Ihre Zeugnisse", "Ihre
// Gehaltsvorstellung?" …) from the same Apple Mail account as the job alerts and posts them to the
// server (`POST /api/v1/jobs/replies`). The server classifies them, matches them to the application,
// writes a line into the job's notes and counts Rückfrage/Rücksprache and requested documents as
// "Rückmeldung" in the tracker (`jobhunter/replies.py`).

/// One employer e-mail (body of `POST /api/v1/jobs/replies`).
public struct EmployerReplyMail: Codable, Sendable, Hashable {
    public var messageId: String
    public var sender: String
    public var subject: String
    /// Plain text of the mail (Mail's `content`), shortened to `maxBody`.
    public var body: String
    public var receivedAt: String
    /// "in" = employer mail received; "out" = mail the user sent (`sender` is then the recipient).
    public var direction: String

    public static let maxBody = 20_000

    public init(messageId: String, sender: String, subject: String, body: String, receivedAt: Date,
                direction: String = "in") {
        self.direction = direction
        self.messageId = messageId
        self.sender = sender
        self.subject = subject
        self.body = String(body.prefix(Self.maxBody))
        self.receivedAt = ISO8601DateFormatter().string(from: receivedAt)
    }

    private enum CodingKeys: String, CodingKey {
        case sender, subject, body, direction
        case messageId = "message_id"
        case receivedAt = "received_at"
    }
}

/// Response of `POST /api/v1/jobs/replies`.
public struct RepliesResult: Decodable, Sendable, Equatable {
    public var received: Int
    public var matched: [Int]
    public var unmatched: Int
    public var duplicates: Int
    public var invalid: Int
    public var statusChanged: [Int]
    /// absage | einladung | unterlagen | rueckfrage | eingang | sonstiges → count
    public var kinds: [String: Int]
}

public enum EmployerReplyFilter {
    /// Subjects that are about an application (AppleScript `contains` ignores case).
    public static let subjectKeys = [
        "Bewerbung", "application", "Bewerbungsunterlagen", "Vorstellungsgespräch", "Interview",
        "kennenlernen", "Kennenlernen", "Absage", "Rückmeldung", "Unterlagen", "Ihre Kandidatur", "candidature",
        "Kontaktaufnahme bei", "Eingangsbestätigung", "Dein Kontakt zur",
        "applying", "applied", "Thanks for", "candidatura", "Grazie per", "Bewerbungseingang",
        // interviews: invitations, calendar invites ("Einladung: … - Fr 18. Dez. 2026 2:15PM"), bookings
        "Einladung", "Termin", "Gespräch", "Erstgespräch", "Invitation", "Bestätigt:", "Teamscall", "Karriere",
    ]
    /// Applicant-tracking systems that send on behalf of employers (any subject, e.g. "Terminverschiebung").
    public static let atsSenders = [
        "personio.de", "softgarden", "join.com", "onlyfy.jobs", "successfactors", "icims", "hrworks",
        "workday", "greenhouse", "lever.co", "recruitee", "smartrecruiters", "dvinci", "rexx-systems",
        "umantis", "concludis", "teamtailor", "ashbyhq", "workable", "bamboohr", "breezy", "jobvite",
        "xing.com", "glassdoor", "monster.", "jobware", "kimeta", "interamt",
    ]

    /// Sender patterns for one run: ATS + the domains the user applied to by e-mail (from the jobs).
    public static func senderKeys(applied jobs: [JobSummary]) -> [String] {
        var keys = atsSenders
        for j in jobs where Tracker.isApplied(j) {
            for addr in [j.sendState?.to, j.applyEmail].compactMap({ $0 }) {
                guard let at = addr.lastIndex(of: "@") else { continue }
                let domain = addr[addr.index(after: at)...].lowercased()
                if domain.count >= 4, !keys.contains("@" + domain) { keys.append("@" + domain) }
            }
        }
        return keys
    }

    /// Job-board mails that forward the employer's answer ("Neuigkeiten zu deiner Bewerbung" = StepStone
    /// with the employer's feedback). All other job-board mails (alerts, "ist raus") are not replies.
    public static let boardReplySubjects = ["Neuigkeiten zu deiner Bewerbung", "Neuigkeiten zu Ihrer Bewerbung"]

    /// Job alerts and the user's own mails are never sent as replies.
    public static func isCandidate(_ m: AlertMailMessage, ownAddresses: [String] = []) -> Bool {
        if let src = AlertSource.from(sender: m.sender) {
            if src == .indeed, m.subject.localizedCaseInsensitiveContains("Indeed Application") { return true }
            return boardReplySubjects.contains { m.subject.localizedCaseInsensitiveContains($0) }
        }
        let s = m.sender.lowercased()
        if ownAddresses.contains(where: { !$0.isEmpty && s.contains($0.lowercased()) }) { return false }
        return !m.subject.isEmpty || !m.source.isEmpty
    }
}

extension AppleMailAlertReader {
    /// `reply_messages(accountName, daysBack, skipIDs, subjectKeys, senderKeys, maxCount)` → list of
    /// {id, secondsFromNow, sender, subject, plain text}. Values are Apple Event parameters only.
    public static let replyScriptSource = #"""
    on find_account(accountName)
        tell application "Mail"
            repeat with acc in (get every account)
                if (name of acc) is accountName then return (contents of acc)
            end repeat
            repeat with acc in (get every account)
                repeat with addr in (get email addresses of acc)
                    if (contents of addr) is accountName then return (contents of acc)
                end repeat
            end repeat
        end tell
        error "Kein Mail-Account „" & accountName & "“ gefunden." number 1001
    end find_account

    on reply_messages(accountName, daysBack, skipIDs, subjectKeys, senderKeys, maxCount)
        set acc to find_account(accountName)
        set cutoff to (current date) - (daysBack * days)
        set out to {}
        set seen to {}
        with timeout of 600 seconds
            tell application "Mail"
                -- Read INBOX and Trash: an employer's answer the user already deleted must still be
                -- imported (e.g. an Absage moved to Trash before the next import run).
                repeat with mbName in {"INBOX", "Posteingang", "Archive", "Spam", "Junk-E-Mail", "Junk", "Trash", "Papierkorb"}
                    try
                        set mb to mailbox (contents of mbName) of acc
                        -- One date query per mailbox (fast) and filter subject/sender locally:
                        -- one ``whose subject contains`` query per key scans the whole mailbox and
                        -- takes minutes on a 20k-message INBOX.
                        set found to (messages of mb whose date received ≥ cutoff)
                        repeat with m in found
                            if (count of out) ≥ maxCount then exit repeat
                            set s to ""
                            set subj to ""
                            try
                                set s to sender of m
                                set subj to subject of m
                            end try
                            set hit to false
                            repeat with k in subjectKeys
                                ignoring case
                                    if subj contains (contents of k) then set hit to true
                                end ignoring
                                if hit then exit repeat
                            end repeat
                            if not hit then
                                repeat with k in senderKeys
                                    ignoring case
                                        if s contains (contents of k) then set hit to true
                                    end ignoring
                                    if hit then exit repeat
                                end repeat
                            end if
                            if hit then
                                set mid to message id of m
                                if mid is missing value or mid is "" then set mid to "mail-local:" & (id of m as text)
                                if (skipIDs does not contain mid) and (seen does not contain mid) then
                                    set end of seen to mid
                                    set secs to ((date received of m) - (current date))
                                    set c to ""
                                    try
                                        set c to content of m
                                    end try
                                    if c is missing value then set c to ""
                                    if (length of c) < 20 then
                                        -- HTML-only mails: Mail's content is empty → raw source (decoded by the app)
                                        try
                                            set c to source of m
                                            if (length of c) > 120000 then set c to text 1 thru 120000 of c
                                        end try
                                    else if (length of c) > 20000 then
                                        set c to text 1 thru 20000 of c
                                    end if
                                    set end of out to {mid, (secs as integer) as text, s, subj, c}
                                end if
                            end if
                        end repeat
                    on error
                        -- Trash may not exist / be readable for this account: keep INBOX results.
                    end try
                end repeat
            end tell
        end timeout
        return out
    end reply_messages
    """#

    /// `sent_messages(accountName, daysBack, skipIDs, subjectKeys, senderKeys, maxCount)` → list of
    /// {id, secondsFromNow, recipients ("Name <addr>, …"), subject, plain text} from the Sent mailboxes.
    public static let sentScriptSource = #"""
    on find_account(accountName)
        tell application "Mail"
            repeat with acc in (get every account)
                if (name of acc) is accountName then return (contents of acc)
            end repeat
            repeat with acc in (get every account)
                repeat with addr in (get email addresses of acc)
                    if (contents of addr) is accountName then return (contents of acc)
                end repeat
            end repeat
        end tell
        error "Kein Mail-Account „" & accountName & "“ gefunden." number 1001
    end find_account

    on sent_messages(accountName, daysBack, skipIDs, subjectKeys, senderKeys, maxCount)
        set acc to find_account(accountName)
        set cutoff to (current date) - (daysBack * days)
        set out to {}
        with timeout of 600 seconds
            tell application "Mail"
                repeat with mb in (get every mailbox of acc)
                    set mbn to ""
                    try
                        set mbn to name of mb
                    end try
                    ignoring case
                        set isSent to (mbn contains "sent") or (mbn contains "gesendet")
                    end ignoring
                    if isSent then
                        try
                            set found to (messages of mb whose date sent ≥ cutoff)
                            repeat with m in found
                                if (count of out) ≥ maxCount then exit repeat
                                set subj to ""
                                set rc to ""
                                try
                                    set subj to subject of m
                                    repeat with r in (to recipients of m)
                                        set nm to ""
                                        try
                                            set nm to name of r
                                        end try
                                        if nm is missing value then set nm to ""
                                        set rc to rc & nm & " <" & (address of r) & ">, "
                                    end repeat
                                end try
                                set hit to false
                                repeat with k in subjectKeys
                                    ignoring case
                                        if subj contains (contents of k) then set hit to true
                                    end ignoring
                                    if hit then exit repeat
                                end repeat
                                if not hit then
                                    repeat with k in senderKeys
                                        ignoring case
                                            if rc contains (contents of k) then set hit to true
                                        end ignoring
                                        if hit then exit repeat
                                    end repeat
                                end if
                                if hit then
                                    set mid to message id of m
                                    if mid is missing value or mid is "" then set mid to "mail-local:" & (id of m as text)
                                    if (skipIDs does not contain mid) then
                                        set secs to ((date sent of m) - (current date))
                                        set c to ""
                                        try
                                            set c to content of m
                                        end try
                                        if c is missing value then set c to ""
                                        if (length of c) > 6000 then set c to text 1 thru 6000 of c
                                        set end of out to {mid, (secs as integer) as text, rc, subj, c}
                                    end if
                                end if
                            end repeat
                        on error
                            -- unreadable mailbox: keep the others
                        end try
                    end if
                end repeat
            end tell
        end timeout
        return out
    end sent_messages
    """#

    public func sentMessages(account: String, daysBack: Int, skipIDs: [String], senderKeys: [String],
                             maxCount: Int) async throws -> [AlertMailMessage] {
        let now = Date.now
        return try await AppleMailSender.call(
            "sent_messages",
            [.text(account), .int(max(1, daysBack)), .texts(skipIDs), .texts(EmployerReplyFilter.subjectKeys),
             .texts(senderKeys), .int(maxCount)],
            source: Self.sentScriptSource
        ) { list in
            guard list.numberOfItems > 0 else { return [AlertMailMessage]() }
            return (1...list.numberOfItems).compactMap { i -> AlertMailMessage? in
                guard let item = list.atIndex(i), item.numberOfItems >= 5,
                      let id = item.atIndex(1)?.stringValue, !id.isEmpty else { return nil }
                let offset = Double(item.atIndex(2)?.stringValue ?? "") ?? 0
                return AlertMailMessage(id: id, receivedAt: now.addingTimeInterval(offset),
                                        sender: item.atIndex(3)?.stringValue ?? "",
                                        subject: item.atIndex(4)?.stringValue ?? "",
                                        source: item.atIndex(5)?.stringValue ?? "")
            }
        }
    }

    public func replyMessages(account: String, daysBack: Int, skipIDs: [String], senderKeys: [String],
                              maxCount: Int) async throws -> [AlertMailMessage] {
        let now = Date.now
        return try await AppleMailSender.call(
            "reply_messages",
            [.text(account), .int(max(1, daysBack)), .texts(skipIDs), .texts(EmployerReplyFilter.subjectKeys),
             .texts(senderKeys), .int(maxCount)],
            source: Self.replyScriptSource
        ) { list in
            guard list.numberOfItems > 0 else { return [AlertMailMessage]() }
            return (1...list.numberOfItems).compactMap { i -> AlertMailMessage? in
                guard let item = list.atIndex(i), item.numberOfItems >= 5,
                      let id = item.atIndex(1)?.stringValue, !id.isEmpty else { return nil }
                let offset = Double(item.atIndex(2)?.stringValue ?? "") ?? 0
                return AlertMailMessage(id: id, receivedAt: now.addingTimeInterval(offset),
                                        sender: item.atIndex(3)?.stringValue ?? "",
                                        subject: item.atIndex(4)?.stringValue ?? "",
                                        source: MailText.plainText(item.atIndex(5)?.stringValue ?? ""))
            }
        }
    }
}

/// Reading replies (separate from the alert protocol so existing readers/mocks stay valid).
public protocol EmployerReplyReading: Sendable {
    /// Employer e-mails of the last `daysBack` days (`source` = plain text), except `skipIDs`.
    func replyMessages(account: String, daysBack: Int, skipIDs: [String], senderKeys: [String],
                       maxCount: Int) async throws -> [AlertMailMessage]
    /// Mails the user sent (applications, answers to employers); `sender` = recipients.
    func sentMessages(account: String, daysBack: Int, skipIDs: [String], senderKeys: [String],
                      maxCount: Int) async throws -> [AlertMailMessage]
}

extension EmployerReplyReading {
    public func sentMessages(account: String, daysBack: Int, skipIDs: [String], senderKeys: [String],
                             maxCount: Int) async throws -> [AlertMailMessage] { [] }
}

extension EmployerReplyFilter {
    /// First recipient of a sent mail that is not the user's own address ("Name <a@b>, Name <c@d>, ").
    public static func firstForeignRecipient(_ recipients: String, ownAddresses: [String]) -> String? {
        recipients.components(separatedBy: ">,").map { $0.trimmingCharacters(in: .whitespaces) }
            .map { $0.hasSuffix(">") || $0.isEmpty ? $0 : $0 + ">" }
            .first { r in
                let l = r.lowercased()
                return l.contains("@") && !ownAddresses.contains { !$0.isEmpty && l.contains($0.lowercased()) }
            }
    }
}

extension AppleMailAlertReader: EmployerReplyReading {}

public protocol EmployerReplyAPI: Sendable {
    func employerReplies(_ items: [EmployerReplyMail]) async throws -> RepliesResult
}

extension APIClient: EmployerReplyAPI {
    /// `POST /api/v1/jobs/replies` (newer servers; older ones answer 404/405 → kept queued).
    public func employerReplies(_ items: [EmployerReplyMail]) async throws -> RepliesResult {
        try await send("POST", "jobs/replies", body: try Self.encoder.encode(items))
    }
}

/// Result of one reply run (merged into the job-alert summary).
public struct EmployerReplyOutcome: Sendable, Equatable {
    public var mails = 0
    /// Mails the user sent that were read this run.
    public var sent = 0
    public var matched = 0
    public var kinds: [String: Int] = [:]
    public var queued = 0
    public var mailError: String?
    public var serverError: String?

    public init() {}

    /// Rückfrage/Rücksprache or documents requested in this run.
    public var requests: Int { (kinds["unterlagen"] ?? 0) + (kinds["rueckfrage"] ?? 0) }

    public var summary: String? {
        guard mails > 0 || sent > 0 || mailError != nil || queued > 0 || matched > 0 else { return nil }
        var parts: [String] = []
        if let mailError { parts.append("Antworten nicht lesbar – \(mailError)") }
        if mails > 0 {
            var s = mails == 1 ? "1 Firmen-Mail" : "\(mails) Firmen-Mails"
            if matched > 0 { s += " (\(matched) zugeordnet)" }
            parts.append(s)
        }
        if sent > 0 { parts.append(sent == 1 ? "1 gesendete Mail" : "\(sent) gesendete Mails") }
        if requests > 0 { parts.append(requests == 1 ? "1 Rückfrage/Unterlagen-Anfrage" : "\(requests) Rückfragen/Unterlagen-Anfragen") }
        if let n = kinds["einladung"], n > 0 { parts.append(n == 1 ? "1 Einladung" : "\(n) Einladungen") }
        if let n = kinds["absage"], n > 0 { parts.append(n == 1 ? "1 Absage" : "\(n) Absagen") }
        if queued > 0 { parts.append("\(queued) Antworten warten auf den Server" + (serverError.map { " (\($0))" } ?? "")) }
        return parts.joined(separator: " · ")
    }
}

public enum EmployerReplyImporter {
    public static let batchSize = 50
    /// Mails read per run at most (the first run reads the whole window).
    public static let maxPerRun = 150

    /// `reader == nil`: only send what is still queued (Mail not running).
    public static func run(state: inout JobAlertState, reader: EmployerReplyReading?, api: EmployerReplyAPI?,
                           account: String, daysBack: Int, senderKeys: [String], ownAddresses: [String] = [],
                           now: Date = .now) async -> EmployerReplyOutcome {
        var out = EmployerReplyOutcome()
        var processed = state.processedReplies ?? [:]
        var pending = state.pendingReplies ?? []
        if let reader { do {
            let messages = try await reader.replyMessages(account: account, daysBack: daysBack,
                                                          skipIDs: Array(processed.keys), senderKeys: senderKeys,
                                                          maxCount: maxPerRun)
            var known = Set(pending.map(\.messageId))
            for m in messages where processed[m.id] == nil {
                processed[m.id] = now
                guard EmployerReplyFilter.isCandidate(m, ownAddresses: ownAddresses), known.insert(m.id).inserted else { continue }
                out.mails += 1
                pending.append(EmployerReplyMail(messageId: m.id, sender: m.sender, subject: m.subject,
                                                 body: m.source, receivedAt: m.receivedAt))
            }
        } catch {
            out.mailError = (error as? LocalizedError)?.errorDescription ?? "\(error)"
        } }
        // The user's own sent mails (applications, answers): tracker timeline, "beworben", documents sent.
        if let reader { do {
            let sent = try await reader.sentMessages(account: account, daysBack: daysBack,
                                                     skipIDs: Array(processed.keys), senderKeys: senderKeys,
                                                     maxCount: maxPerRun)
            var known = Set(pending.map(\.messageId))
            for m in sent where processed[m.id] == nil {
                processed[m.id] = now
                guard let to = EmployerReplyFilter.firstForeignRecipient(m.sender, ownAddresses: ownAddresses),
                      known.insert(m.id).inserted else { continue }
                out.sent += 1
                pending.append(EmployerReplyMail(messageId: m.id, sender: to, subject: m.subject, body: m.source,
                                                 receivedAt: m.receivedAt, direction: "out"))
            }
        } catch {
            out.mailError = out.mailError ?? (error as? LocalizedError)?.errorDescription ?? "\(error)"
        } }
        if let api {
            while !pending.isEmpty {
                let batch = Array(pending.prefix(batchSize))
                do {
                    let r = try await api.employerReplies(batch)
                    out.matched += Set(r.matched).count
                    for (k, v) in r.kinds { out.kinds[k, default: 0] += v }
                    pending.removeFirst(batch.count)
                } catch let e as APIError where !SyncEngine.isTransient(e) && !JobAlertImporter.serverLacksImport(e) {
                    pending.removeFirst(batch.count)   // rejected for good (e.g. 422) – never block the queue
                    out.serverError = e.errorDescription
                } catch {
                    if let e = error as? APIError, JobAlertImporter.serverLacksImport(e) {
                        out.serverError = "Server kennt Firmen-Antworten noch nicht (Backend aktualisieren)"
                    } else {
                        out.serverError = (error as? LocalizedError)?.errorDescription ?? "\(error)"
                    }
                    break
                }
            }
        }
        out.queued = pending.count
        let keep = now.addingTimeInterval(-Double(max(daysBack, 1) + 60) * 86_400)
        state.processedReplies = processed.filter { $0.value >= keep }
        state.pendingReplies = pending
        return out
    }
}

/// Mail text for the server: Mail's `content` as is; a raw RFC 822 source (HTML-only mails, for
/// which Mail returns no `content`) is decoded to visible plain text.
public enum MailText {
    public static func plainText(_ value: String) -> String {
        let head = value.prefix(4000).lowercased()
        guard head.contains("content-type:"), head.contains("\nfrom:") || head.hasPrefix("from:")
                || head.contains("\nreturn-path:") || head.hasPrefix("return-path:") || head.contains("\nmessage-id:")
        else { return value }
        let (plain, html) = MIMEText.bodies(of: value)
        let text: String
        if let plain, plain.trimmingCharacters(in: .whitespacesAndNewlines).count >= 20 {
            text = plain
        } else if let html {
            text = HTMLText.text(html)
        } else {
            return value
        }
        let lines = text.components(separatedBy: .newlines)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        return String(lines.joined(separator: "\n").prefix(EmployerReplyMail.maxBody))
    }
}
