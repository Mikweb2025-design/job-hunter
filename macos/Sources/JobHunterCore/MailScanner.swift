import Foundation

// One incremental pass over the mailboxes for job alerts, employer replies and sent mails.
//
// Before 1.3.0 every import ran several `messages of mb whose …` queries. On a 21,000-message INBOX
// each of them keeps Mail at 100 % CPU for 40 s and more, every 15 minutes – that was a beach ball in
// Mail itself. Reading message 1, 2, 3 … (newest first) until known ones appear costs ~0.4–1 s each, so one
// pass is also limited in time: it returns a bookmark and the next pass continues there.

/// One message seen by the scan.
public struct ScannedMail: Sendable, Equatable {
    public var id: String
    public var receivedAt: Date
    /// Sender; for sent mails the recipients ("Name <addr>, …").
    public var sender: String
    public var subject: String
    /// Plain text (Mail's `content`).
    public var content: String
    /// Raw RFC 822 source (job alerts, invitations, HTML-only mails), else empty.
    public var source: String
    public var isSent: Bool

    public init(id: String, receivedAt: Date, sender: String, subject: String, content: String = "",
                source: String = "", isSent: Bool = false) {
        self.id = id
        self.receivedAt = receivedAt
        self.sender = sender
        self.subject = subject
        self.content = content
        self.source = source
        self.isSent = isSent
    }
}

public enum MailScanner {
    /// Days read by the very first scan (older mails were handled by the previous reader).
    public static let firstScanDays = 3
    /// A mailbox is up to date after this many known messages in a row.
    public static let stopAfterKnown = 3
    static let stopAfterKnownThorough = 12
    public static let maxPerMailbox = 1500
    /// Mail is kept busy at most this long per pass; the app pauses before it continues.
    public static let maxSeconds = 20

    /// Texts that mark a mail as a possible interview invitation → the raw source is read as well.
    public static let meetingMarkers = [
        "teams.microsoft.com", "teams.live.com", "zoom.us/", "meet.google.com", "webex.com", "whereby.com",
        "https://meet.", "calendly.com", "bookings.cloud.microsoft", "bookings.microsoft", "cronofy.com", "calendar.google.com",
    ]
    static let inviteSubjects = ["Einladung", "Invitation", "Termin", "Besprechung", "Meeting", "Interview", "Gespräch"]

    /// `scan(accountName, daysBack, knownIDs, sourceSenders, markers, inviteSubjects, stopAfter, maxCount,
    /// maxSeconds, startBox, startIndex, startName, stopResumed)` →
    /// list of {id, secondsFromNow, sender/recipients, subject, content, source, "in"|"out"}. Read-only.
    /// Out of time: the last item is {"@resume", mailbox number, message number, mailbox name}.
    public static let scriptSource = #"""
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

    on has_any(theText, patterns)
        ignoring case
            repeat with p in patterns
                if theText contains (contents of p) then return true
            end repeat
        end ignoring
        return false
    end has_any

    on newest_id(accountName)
        set acc to find_account(accountName)
        with timeout of 30 seconds
            tell application "Mail"
                repeat with n in {"INBOX", "Posteingang"}
                    try
                        set m to message 1 of mailbox (contents of n) of acc
                        set mid to message id of m
                        if mid is missing value or mid is "" then set mid to "mail-local:" & (id of m as text)
                        return mid
                    on error number errNo
                        if errNo is -1743 or errNo is -600 then error number errNo
                    end try
                end repeat
            end tell
        end timeout
        return ""
    end newest_id

    on scan(accountName, daysBack, knownIDs, sourceSenders, markers, inviteSubjects, stopAfter, maxCount, maxSeconds, startBox, startIndex, startName, stopResumed)
        set acc to find_account(accountName)
        set cutoff to (current date) - (daysBack * days)
        set out to {}
        set seen to {}
        set readable to 0
        set started to current date
        set boxNo to 0
        set inNames to {"INBOX", "Posteingang", "Archive", "Spam", "Junk-E-Mail", "Junk", "Trash", "Papierkorb"}
        with timeout of 120 seconds
            tell application "Mail"
                set boxes to (get every mailbox of acc)
                if startBox > 0 then
                    -- mailboxes changed since the bookmark was set: start again
                    if startBox > (count of boxes) then
                        set startBox to 0
                    else if (name of (item startBox of boxes)) is not startName then
                        set startBox to 0
                    end if
                end if
                repeat with mb in boxes
                    set boxNo to boxNo + 1
                    set mbn to ""
                    try
                        set mbn to name of mb
                    end try
                    ignoring case
                        set isSent to (mbn contains "sent") or (mbn contains "gesendet")
                    end ignoring
                    if boxNo ≥ startBox and (isSent or (inNames contains mbn)) then
                        set i to 0
                        set limit to stopAfter
                        if boxNo is startBox then set limit to stopResumed
                        -- a few messages back, in case some were deleted meanwhile
                        if (boxNo is startBox) and startIndex > 6 then set i to startIndex - 6
                        set knownRun to 0
                        set oldRun to 0
                        set failRun to 0
                        repeat while i < maxCount
                            set i to i + 1
                            if ((current date) - started) ≥ maxSeconds then
                                set end of out to {"@resume", boxNo as text, i as text, mbn}
                                return out
                            end if
                            -- one odd message must never hide the rest of the mailbox
                            try
                                set m to message i of mb
                                if isSent then
                                    set d to date sent of m
                                else
                                    set d to date received of m
                                end if
                                set failRun to 0
                                set readable to readable + 1
                                if d < cutoff then
                                    set oldRun to oldRun + 1
                                    if oldRun ≥ 3 then exit repeat
                                else
                                    set oldRun to 0
                                    set mid to message id of m
                                    if mid is missing value or mid is "" then set mid to "mail-local:" & (id of m as text)
                                    if (knownIDs contains mid) or (seen contains mid) then
                                        set knownRun to knownRun + 1
                                        if knownRun ≥ limit then exit repeat
                                    else
                                        set knownRun to 0
                                        set subj to subject of m
                                        if subj is missing value then set subj to ""
                                        set who to ""
                                        if isSent then
                                            repeat with r in (to recipients of m)
                                                set nm to name of r
                                                if nm is missing value then set nm to ""
                                                set who to who & nm & " <" & (address of r) & ">, "
                                            end repeat
                                        else
                                            set who to sender of m
                                        end if
                                        set c to ""
                                        set src to ""
                                        if (not isSent) and my has_any(who, sourceSenders) then
                                            set src to source of m
                                        else
                                            try
                                                set c to content of m
                                            end try
                                            if c is missing value then set c to ""
                                            if (length of c) > 20000 then set c to text 1 thru 20000 of c
                                            if not isSent then
                                                if (length of c) < 20 or my has_any(c, markers) or my has_any(subj, inviteSubjects) then
                                                    try
                                                        set src to source of m
                                                        if (length of src) > 200000 then set src to text 1 thru 200000 of src
                                                    end try
                                                end if
                                            end if
                                        end if
                                        set secs to (d - (current date)) as integer
                                        set end of seen to mid
                                        set dir to "in"
                                        if isSent then set dir to "out"
                                        set end of out to {mid, secs as text, who, subj, c, src, dir}
                                    end if
                                end if
                            on error number errNo
                                if errNo is -1743 or errNo is -600 then error number errNo
                                set failRun to failRun + 1
                                if failRun ≥ 3 then exit repeat
                            end try
                        end repeat
                    end if
                end repeat
            end tell
        end timeout
        if readable is 0 then error "Keine Nachricht lesbar (Mail antwortet nicht)." number 1002
        return out
    end scan
    """#

    /// Where a pass ran out of time; `days` keeps the range of the pass that set it.
    public struct Bookmark: Codable, Sendable, Equatable {
        public var days: Int
        public var box: Int
        public var index: Int
        public var name: String
        public var setAt: Date

        /// Continued at once: the known ones before the bookmark are few. Later (app was closed) any number of
        /// new mails may have moved it down, so known ones must not end the pass.
        func stopAfterKnown(now: Date) -> Int { now.timeIntervalSince(setAt) < 300 ? 15 : maxPerMailbox }

        public init(days: Int, box: Int, index: Int, name: String, setAt: Date = .now) {
            self.days = days
            self.box = box
            self.index = index
            self.name = name
            self.setAt = setAt
        }
    }

    public struct Pass: Sendable, Equatable {
        public var mails: [ScannedMail]
        /// nil = everything up to date.
        public var next: Bookmark?

        public init(mails: [ScannedMail], next: Bookmark? = nil) {
            self.mails = mails
            self.next = next
        }
    }

    public static func scan(account: String, daysBack: Int, known: [String], thorough: Bool = false,
                            from start: Bookmark? = nil) async throws -> Pass {
        let days = max(1, start?.days ?? daysBack)
        return try await AppleMailSender.call(
            "scan",
            [.text(account), .int(days), .texts(known), .texts(AlertSource.senderPatterns),
             .texts(meetingMarkers), .texts(inviteSubjects), .int(thorough ? stopAfterKnownThorough : stopAfterKnown),
             .int(maxPerMailbox), .int(maxSeconds), .int(start?.box ?? 0), .int(start?.index ?? 0), .text(start?.name ?? ""),
             .int(start?.stopAfterKnown(now: .now) ?? 0)],
            source: scriptSource
        ) { pass(from: $0, days: days, now: .now) }
    }

    static func pass(from list: NSAppleEventDescriptor, days: Int, now: Date) -> Pass {
        var out = Pass(mails: [])
        guard list.numberOfItems > 0 else { return out }
        for i in 1...list.numberOfItems {
            guard let item = list.atIndex(i) else { continue }
            func text(_ n: Int) -> String { item.atIndex(n)?.stringValue ?? "" }
            if text(1) == "@resume", let box = Int(text(2)), let index = Int(text(3)) {
                out.next = Bookmark(days: days, box: box, index: index, name: text(4), setAt: now)
            } else if item.numberOfItems >= 7, !text(1).isEmpty {
                out.mails.append(ScannedMail(
                    id: text(1), receivedAt: now.addingTimeInterval(Double(text(2)) ?? 0), sender: text(3),
                    subject: text(4), content: text(5), source: text(6), isSent: text(7) == "out"))
            }
        }
        return out
    }
}

/// Serves the three importers from one finished scan.
public struct ScannedMailReader: AlertMailReading, EmployerReplyReading {
    let mails: [ScannedMail]
    let error: String?

    public init(_ mails: [ScannedMail], error: String? = nil) {
        self.mails = mails
        self.error = error
    }

    private func check() throws { if let error { throw SendError.mail(error) } }

    public func alertMessages(account: String, daysBack: Int, skipIDs: [String]) async throws -> [AlertMailMessage] {
        try check()
        let skip = Set(skipIDs)
        return mails.filter { m in
            !m.isSent && !skip.contains(m.id) && Self.contains(m.sender, AlertSource.senderPatterns)
        }.map { AlertMailMessage(id: $0.id, receivedAt: $0.receivedAt, sender: $0.sender, subject: $0.subject, source: $0.source) }
    }

    public func replyMessages(account: String, daysBack: Int, skipIDs: [String], senderKeys: [String],
                              maxCount: Int) async throws -> [AlertMailMessage] {
        try check()
        let skip = Set(skipIDs)
        return mails.filter { !$0.isSent && !skip.contains($0.id) && Self.isReply($0, senderKeys: senderKeys) }
            .map { AlertMailMessage(id: $0.id, receivedAt: $0.receivedAt, sender: $0.sender, subject: $0.subject,
                                    source: Self.replyText($0)) }
    }

    public func sentMessages(account: String, daysBack: Int, skipIDs: [String], senderKeys: [String],
                             maxCount: Int) async throws -> [AlertMailMessage] {
        try check()
        let skip = Set(skipIDs)
        return mails.filter { m in
            m.isSent && !skip.contains(m.id)
                && (Self.contains(m.subject, EmployerReplyFilter.subjectKeys) || Self.contains(m.sender, senderKeys))
        }.map { AlertMailMessage(id: $0.id, receivedAt: $0.receivedAt, sender: $0.sender, subject: $0.subject,
                                 source: String($0.content.prefix(6000))) }
    }

    static func contains(_ text: String, _ keys: [String]) -> Bool {
        keys.contains { text.range(of: $0, options: .caseInsensitive) != nil }
    }

    /// Known subject/sender, or an interview invitation whatever its subject is
    /// ("Daniele Michelin - Meet Isabel" from Microsoft Bookings).
    static func isReply(_ m: ScannedMail, senderKeys: [String]) -> Bool {
        if contains(m.subject, EmployerReplyFilter.subjectKeys) || contains(m.sender, senderKeys) { return true }
        if CalendarInvite.parse(source: m.source) != nil { return true }
        let isBulk = m.source.range(of: "\nlist-unsubscribe:", options: .caseInsensitive) != nil   // webinars, newsletters
        return !isBulk && contains(m.content, MailScanner.meetingMarkers)
    }

    /// Text for the server; the appointment of a calendar invitation comes first, because Mail's
    /// `content` does not contain the date of an Outlook/Teams invitation.
    static func replyText(_ m: ScannedMail) -> String {
        let text = m.content.trimmingCharacters(in: .whitespacesAndNewlines).count >= 20 || m.source.isEmpty
            ? m.content : MailText.plainText(m.source)
        guard let line = CalendarInvite.parse(source: m.source)?.line else { return text }
        return line + "\n\n" + text
    }
}

/// Appointment of a `text/calendar` part (Outlook/Teams, Google, Bookings …).
public struct CalendarInvite: Sendable, Equatable {
    public var start: Date
    public var cancelled: Bool

    /// "Termin: 28.12.2026 15:15 Uhr" (Berlin time) – understood by the server's `interview_time`.
    public var line: String? {
        guard !cancelled else { return nil }
        let c = Self.berlin.dateComponents([.day, .month, .year, .hour, .minute], from: start)
        return String(format: "Termin: %02d.%02d.%04d %02d:%02d Uhr", c.day!, c.month!, c.year!, c.hour!, c.minute!)
    }

    private static let berlin: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "Europe/Berlin")!
        return c
    }()

    /// Outlook writes Windows time zone names.
    private static let windowsZones = [
        "gmt standard time": "Europe/London", "greenwich standard time": "Atlantic/Reykjavik", "utc": "UTC",
        "e. europe standard time": "Europe/Chisinau", "fle standard time": "Europe/Kiev",
        "gtb standard time": "Europe/Bucharest", "eastern standard time": "America/New_York",
        "central standard time": "America/Chicago", "pacific standard time": "America/Los_Angeles",
        "india standard time": "Asia/Kolkata",
    ]

    public static func parse(source: String) -> CalendarInvite? {
        guard source.range(of: "text/calendar", options: .caseInsensitive) != nil,
              let ics = MIMEText.calendar(of: source) else { return nil }
        return parse(ics: ics)
    }

    public static func parse(ics: String) -> CalendarInvite? {
        let lines = ics.replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\n ", with: "").replacingOccurrences(of: "\n\t", with: "")
            .components(separatedBy: "\n")
        var inEvent = false, cancelled = false
        var start: Date?
        for l in lines {
            let u = l.uppercased()
            if u.hasPrefix("METHOD:CANCEL") || (inEvent && u.hasPrefix("STATUS:CANCELLED")) { cancelled = true }
            if u.hasPrefix("BEGIN:VEVENT") { inEvent = true }
            if u.hasPrefix("END:VEVENT") { break }      // first event only
            if inEvent, start == nil, u.hasPrefix("DTSTART") { start = date(l) }   // VTIMEZONE has DTSTART lines too
        }
        return start.map { CalendarInvite(start: $0, cancelled: cancelled) }
    }

    private static func date(_ line: String) -> Date? {
        guard let colon = line.lastIndex(of: ":") else { return nil }
        let value = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
        let digits = value.filter(\.isNumber).compactMap(\.wholeNumberValue)
        guard digits.count >= 12, value.contains("T") else { return nil }       // all-day: no interview time
        func n(_ a: Int, _ c: Int) -> Int { digits[a..<(a + c)].reduce(0) { $0 * 10 + $1 } }
        var cal = berlin
        if value.hasSuffix("Z") {
            cal.timeZone = TimeZone(identifier: "UTC")!
        } else if let r = line.range(of: "TZID=", options: .caseInsensitive) {
            let name = line[r.upperBound..<colon].prefix { $0 != ";" }.replacingOccurrences(of: "\"", with: "")
            if let tz = TimeZone(identifier: windowsZones[name.lowercased()] ?? name) { cal.timeZone = tz }
        }
        return cal.date(from: DateComponents(year: n(0, 4), month: n(4, 2), day: n(6, 2), hour: n(8, 2), minute: n(10, 2)))
    }
}
