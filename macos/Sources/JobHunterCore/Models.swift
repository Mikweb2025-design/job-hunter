import Foundation

// MARK: - Status

/// Tracker status as used by the server (`jobhunter.models.STATUSES`).
public enum JobStatus: String, CaseIterable, Codable, Sendable, Identifiable, Hashable {
    case neu, interessant, beworben, gespraech, absage, angebot
    /// Too far away (commute/relocation): never auto-sent, like `absage`.
    /// Newer servers (rebuild 07.10.2026); older ones answer PATCH with 422.
    case zuWeit = "zu_weit"

    /// Statuses offered in the UI (`zu_weit` is only an internal send guard since 1.3.0).
    public static let selectable: [JobStatus] = allCases.filter { $0 != .zuWeit }

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .neu: "Neu"
        case .interessant: "Interessant"
        case .beworben: "Beworben"
        case .gespraech: "Gespräch"
        case .absage: "Absage"
        case .angebot: "Angebot"
        case .zuWeit: "Zu weit"
        }
    }

    public var symbolName: String {
        switch self {
        case .neu: "sparkles"
        case .interessant: "star"
        case .beworben: "paperplane"
        case .gespraech: "person.2"
        case .absage: "xmark.circle"
        case .angebot: "checkmark.seal"
        case .zuWeit: "mappin.slash"
        }
    }

    /// Unknown values (newer server) fall back to `.neu` instead of failing the whole list.
    public init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self = JobStatus(rawValue: raw) ?? .neu
    }
}

// MARK: - Jobs

/// One row of `GET /api/v1/jobs` (no posting text / letter, to keep the list light).
public struct JobSummary: Codable, Sendable, Identifiable, Hashable {
    public var id: Int
    public var title: String
    public var company: String?
    public var location: String?
    public var url: String?
    public var source: String
    public var published: String?
    public var fetchedAt: String
    public var score: Int
    public var ruleScore: Int?
    public var llmScore: Int?
    public var status: JobStatus
    public var statusUpdatedAt: String?
    public var appliedDate: String?
    public var salaryMin: Double?
    public var salaryMax: Double?
    public var letterOrigin: String?
    public var remote: Bool
    public var salaryPredicted: Bool
    public var alsoSeenOn: [String]
    public var hasLetter: Bool
    // E-mail applications (newer servers; optional so older servers still decode).
    public var applyEmail: String?
    public var applyMethod: String?
    public var sendApproved: Bool?
    public var sendState: SendStateInfo?
    /// "LinkedIn (Job-Alert)" … (newer servers).
    public var sourceLabel: String?
    /// Characters of posting text on the server (newer servers). < 300: no automatic KI letter.
    public var descriptionLength: Int?
    /// Server-computed category (`jobhunter.views.classify`, newer servers): auto | manual |
    /// applied | later | far. Nil on older servers (the app falls back to `ApplyCategory.of`).
    public var view: String?
    /// Server-computed row label (`jobhunter.views.apply_label`, newer servers).
    /// Shown when present; the local `ApplyMethodLabel` text is the offline fallback.
    public var applyLabel: String?
    // Tracker (newer servers, 08.10.2026; nil on older servers).
    /// Interview date/time, local wall time "YYYY-MM-DDTHH:MM".
    public var interviewAt: String?
    /// Follow-up reminder "YYYY-MM-DD" ("Nachfassen"). Nil = Tracker.followUpDays (10) days after applying.
    public var followUpAt: String?
    /// Why a job was closed with status absage: duplikat | kein_interesse | stelle_besetzt | absage_firma | sonstiges.
    public var closeReason: String?
    /// Tracker notes (the list carries them so rows can show/edit a quick note).
    public var notes: String?
    // Employer replies read from the mailbox (newer servers, 15.10.2026; `jobhunter/replies.py`).
    /// Latest answer of the employer: rueckfrage | unterlagen | einladung | absage. Counts as "Rückmeldung".
    public var replyKind: String?
    /// When that answer was received (ISO).
    public var replyAt: String?
    /// Still open: documents/answers the employer asked for, comma separated ("" = nothing open).
    public var docsRequested: String?

    /// Open requests as a list ("Arbeitszeugnisse", "Gehaltsvorstellung" …).
    public var openRequests: [String] {
        (docsRequested ?? "").split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }

    /// Minimum posting text for a KI letter (same rule as the server's letters.candidates).
    public static let minPostingText = 300

    /// `false` when the server says the posting text is missing/too short (e.g. job alerts).
    public var hasPostingText: Bool { (descriptionLength ?? Self.minPostingText) >= Self.minPostingText }

    public var fetchedDate: Date? { ServerDate.parse(fetchedAt) }
    public var link: URL? { url.flatMap { URL(string: $0) }.flatMap { ["http", "https"].contains($0.scheme?.lowercased()) ? $0 : nil } }

    public var companyAndLocation: String {
        [company, location].compactMap { $0?.isEmpty == false ? $0 : nil }.joined(separator: " · ")
    }

    public var salaryText: String? {
        SalaryFormatter.text(min: salaryMin, max: salaryMax, predicted: salaryPredicted)
    }
}

public struct ScoreBreakdown: Codable, Sendable, Hashable {
    public static let maxKeywords = 40.0
    public static let maxTitle = 25.0
    public static let maxLocation = 15.0
    public static let maxSalary = 20.0

    public var keywords: Double
    public var matched: [String]
    public var title: Double
    public var titleMatch: String?
    public var location: Double
    public var locationReason: String?
    public var salary: Double
    public var salaryReason: String?
    public var penalty: Double
    public var excludedInText: [String]
    public var excluded: [String]
    /// Bonus/malus from the outcomes of past applications (server: jobhunter.learning); nil on old scores.
    public var learned: Double?
    public var learnedReasons: [String]?

    public var isExcluded: Bool { !excluded.isEmpty }
}

/// `GET /api/v1/jobs/{id}`: summary fields plus posting text, breakdown, reason, letter, notes.
public struct JobDetail: Codable, Sendable, Identifiable, Hashable {
    public var summary: JobSummary
    public var description: String
    public var scoreBreakdown: ScoreBreakdown
    public var reason: String?
    public var letter: String
    public var letterUpdatedAt: String?
    public var notes: String
    public var applyEmailSource: String?

    public var id: Int { summary.id }

    private enum CodingKeys: String, CodingKey {
        case description, scoreBreakdown, reason, letter, letterUpdatedAt, notes, applyEmailSource
    }

    public init(from decoder: Decoder) throws {
        summary = try JobSummary(from: decoder)
        let c = try decoder.container(keyedBy: CodingKeys.self)
        description = try c.decodeIfPresent(String.self, forKey: .description) ?? ""
        scoreBreakdown = try c.decode(ScoreBreakdown.self, forKey: .scoreBreakdown)
        reason = try c.decodeIfPresent(String.self, forKey: .reason)
        letter = try c.decodeIfPresent(String.self, forKey: .letter) ?? ""
        letterUpdatedAt = try c.decodeIfPresent(String.self, forKey: .letterUpdatedAt)
        notes = try c.decodeIfPresent(String.self, forKey: .notes) ?? ""
        applyEmailSource = try c.decodeIfPresent(String.self, forKey: .applyEmailSource)
    }

    public func encode(to encoder: Encoder) throws {
        try summary.encode(to: encoder)
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(description, forKey: .description)
        try c.encode(scoreBreakdown, forKey: .scoreBreakdown)
        try c.encodeIfPresent(reason, forKey: .reason)
        try c.encode(letter, forKey: .letter)
        try c.encodeIfPresent(letterUpdatedAt, forKey: .letterUpdatedAt)
        try c.encode(notes, forKey: .notes)
        try c.encodeIfPresent(applyEmailSource, forKey: .applyEmailSource)
    }

    /// Enough posting text for a KI letter.
    public var hasPostingText: Bool {
        description.trimmingCharacters(in: .whitespacesAndNewlines).count >= JobSummary.minPostingText
    }

    /// True for the fixed template draft (server marks it "vorlage"; contains `[...]` gaps).
    public var letterIsTemplate: Bool { summary.letterOrigin == "vorlage" }
}

public struct JobList: Decodable, Sendable {
    public var count: Int
    public var items: [JobSummary]
}

// MARK: - Stats / health / run

public struct LastRun: Codable, Sendable, Hashable {
    public var id: Int
    public var startedAt: String
    public var finishedAt: String?
    public var newJobs: Int
    public var errors: [String]
}

public struct Stats: Codable, Sendable, Hashable {
    public var total: Int
    public var byStatus: [String: Int]
    public var sources: [String]
    public var running: Bool
    public var newSinceLastRun: Int
    public var newSinceLastRunAboveThreshold: Int
    public var threshold: Int
    public var lastRun: LastRun?

    public func count(_ status: JobStatus) -> Int { byStatus[status.rawValue] ?? 0 }
}

public struct Health: Decodable, Sendable, Hashable {
    public var ok: Bool
    public var apiVersion: Int
    public var running: Bool
    public var llmEnabled: Bool
    public var llm: String?
    public var serverTime: String
    /// A server-side letter batch is running (newer servers).
    public var lettersRunning: Bool?
    /// Release number of the server ("1.1.0", newer servers). Same numbering as the app.
    public var version: String?
}

/// Server and app are released together with the same version number (VERSION file /
/// `jobhunter.__version__`). They belong together when major.minor match.
public enum ReleaseVersion {
    public static func same(_ a: String?, _ b: String?) -> Bool {
        guard let a, let b, !a.isEmpty, !b.isEmpty else { return false }
        func mm(_ v: String) -> [Substring] { Array(v.trimmingCharacters(in: .whitespaces).split(separator: ".").prefix(2)) }
        return mm(a) == mm(b)
    }
}

public struct RunResponse: Decodable, Sendable, Hashable {
    public var started: Bool
    public var running: Bool
}

// MARK: - Requests

/// Partial tracker update for `PATCH /api/v1/jobs/{id}`. `nil` fields are not sent.
public struct JobUpdate: Encodable, Sendable, Equatable {
    public enum AppliedDate: Sendable, Equatable {
        case set(String)  // "YYYY-MM-DD"
        case clear
    }

    public var status: JobStatus?
    public var notes: String?
    public var appliedDate: AppliedDate?
    /// Recipient for e-mail applications; "" = none (apply manually).
    public var applyEmail: String?
    /// "YYYY-MM-DDTHH:MM" (local) or clear.
    public var interviewAt: AppliedDate?
    /// "YYYY-MM-DD" or clear.
    public var followUpAt: AppliedDate?
    /// Close reason (with status absage) or clear.
    public var closeReason: AppliedDate?
    /// Employer reply set by hand (rueckfrage | unterlagen | einladung | absage) or clear.
    public var replyKind: AppliedDate?
    /// Open requests (comma separated) or clear ("nachgereicht").
    public var docsRequested: AppliedDate?

    public init(status: JobStatus? = nil, notes: String? = nil, appliedDate: AppliedDate? = nil,
                applyEmail: String? = nil, interviewAt: AppliedDate? = nil, followUpAt: AppliedDate? = nil,
                closeReason: AppliedDate? = nil, replyKind: AppliedDate? = nil, docsRequested: AppliedDate? = nil) {
        self.replyKind = replyKind
        self.docsRequested = docsRequested
        self.status = status
        self.notes = notes
        self.appliedDate = appliedDate
        self.applyEmail = applyEmail
        self.interviewAt = interviewAt
        self.followUpAt = followUpAt
        self.closeReason = closeReason
    }

    private enum CodingKeys: String, CodingKey {
        case status, notes
        case appliedDate = "applied_date"
        case applyEmail = "apply_email"
        case interviewAt = "interview_at"
        case followUpAt = "follow_up_at"
        case closeReason = "close_reason"
        case replyKind = "reply_kind"
        case docsRequested = "docs_requested"
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(status?.rawValue, forKey: .status)
        try c.encodeIfPresent(notes, forKey: .notes)
        try c.encodeIfPresent(applyEmail, forKey: .applyEmail)
        for (value, key) in [(appliedDate, CodingKeys.appliedDate), (interviewAt, .interviewAt),
                             (followUpAt, .followUpAt), (closeReason, .closeReason),
                             (replyKind, .replyKind), (docsRequested, .docsRequested)] {
            switch value {
            case .set(let v): try c.encode(v, forKey: key)
            case .clear: try c.encodeNil(forKey: key)
            case nil: break
            }
        }
    }
}

/// List filters, mirrored from the dashboard.
public struct JobFilter: Sendable, Equatable, Hashable {
    public enum StatusFilter: Sendable, Hashable {
        case all, active, only(JobStatus)
    }

    public var status: StatusFilter = .active
    public var minScore: Int = 0
    public var source: String? = nil
    public var sinceDays: Int? = nil
    public var query: String = ""

    public init(status: StatusFilter = .active, minScore: Int = 0, source: String? = nil,
                sinceDays: Int? = nil, query: String = "") {
        self.status = status
        self.minScore = minScore
        self.source = source
        self.sinceDays = sinceDays
        self.query = query
    }

    public var queryItems: [URLQueryItem] {
        var items: [URLQueryItem] = []
        switch status {
        case .all: break
        case .active: items.append(URLQueryItem(name: "status", value: "aktiv"))
        case .only(let s): items.append(URLQueryItem(name: "status", value: s.rawValue))
        }
        if minScore > 0 { items.append(URLQueryItem(name: "min_score", value: String(minScore))) }
        if let source, !source.isEmpty { items.append(URLQueryItem(name: "source", value: source)) }
        if let sinceDays, sinceDays > 0 { items.append(URLQueryItem(name: "since", value: String(sinceDays))) }
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if !q.isEmpty { items.append(URLQueryItem(name: "q", value: q)) }
        return items
    }
}

// MARK: - Helpers

public enum ServerDate {
    // ISO8601DateFormatter is documented thread-safe.
    nonisolated(unsafe) private static let fractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()
    nonisolated(unsafe) private static let plain: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()
    nonisolated(unsafe) private static let dayOnly: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withFullDate]
        f.timeZone = TimeZone(identifier: "Europe/Berlin")
        return f
    }()

    /// Parses the server's timestamps: `2026-10-03T06:30:00+00:00`, with microseconds, or `2026-10-03`.
    public static func parse(_ value: String?) -> Date? {
        guard let value, !value.isEmpty else { return nil }
        if let d = fastParse(value) { return d }
        return slowParse(value)
    }

    /// Hand-rolled parser for `YYYY-MM-DDTHH:MM:SS[.ffffff](Z|±HH:MM)` – 100× faster than
    /// `ISO8601DateFormatter` (sorting/filtering parses dates thousands of times per render).
    /// Anything else (date only, odd formats) falls back to the formatters.
    static func fastParse(_ value: String) -> Date? {
        let b = Array(value.utf8)
        guard b.count >= 20 else { return nil }
        func num(_ from: Int, _ n: Int) -> Int? {
            var v = 0
            for i in from..<(from + n) {
                guard i < b.count, b[i] >= 48, b[i] <= 57 else { return nil }
                v = v * 10 + Int(b[i] - 48)
            }
            return v
        }
        guard let y = num(0, 4), b[4] == 45, let mo = num(5, 2), b[7] == 45, let d = num(8, 2),
              b[10] == 84 || b[10] == 32,
              let h = num(11, 2), b[13] == 58, let mi = num(14, 2), b[16] == 58, let sec = num(17, 2),
              (1...12).contains(mo), (1...31).contains(d), h < 24, mi < 60, sec < 61 else { return nil }
        var i = 19
        var frac = 0.0
        if b[i] == 46 {
            i += 1
            var scale = 0.1
            let start = i
            while i < b.count, b[i] >= 48, b[i] <= 57 {
                frac += Double(b[i] - 48) * scale
                scale /= 10
                i += 1
            }
            guard i > start else { return nil }
        }
        guard i < b.count else { return nil }
        var offset = 0
        if b[i] == 90 {
            guard i == b.count - 1 else { return nil }
        } else if b[i] == 43 || b[i] == 45 {
            guard let oh = num(i + 1, 2), i + 3 < b.count, b[i + 3] == 58, let om = num(i + 4, 2),
                  i + 6 == b.count else { return nil }
            offset = (oh * 3600 + om * 60) * (b[i] == 45 ? -1 : 1)
        } else {
            return nil
        }
        // days from civil (Howard Hinnant)
        let yy = mo <= 2 ? y - 1 : y
        let era = (yy >= 0 ? yy : yy - 399) / 400
        let yoe = yy - era * 400
        let doy = (153 * (mo + (mo > 2 ? -3 : 9)) + 2) / 5 + d - 1
        let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy
        let days = era * 146_097 + doe - 719_468
        return Date(timeIntervalSince1970: Double(days * 86_400 + h * 3600 + mi * 60 + sec - offset) + frac)
    }

    private static func slowParse(_ value: String) -> Date? {
        if let d = plain.date(from: value) ?? fractional.date(from: value) { return d }
        // Python emits microseconds (6 digits); trim to milliseconds for Foundation.
        if let dot = value.firstIndex(of: "."), let tz = value[dot...].firstIndex(where: { $0 == "+" || $0 == "-" || $0 == "Z" }) {
            let frac = value[value.index(after: dot)..<tz].prefix(3)
            if let d = fractional.date(from: String(value[..<dot]) + "." + frac + String(value[tz...])) { return d }
        }
        return dayOnly.date(from: String(value.prefix(10)))
    }

    /// `YYYY-MM-DD` for `applied_date`.
    public static func dayString(_ date: Date) -> String {
        let cal = Calendar(identifier: .gregorian)
        let c = cal.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
    }
}

public enum SalaryFormatter {
    public static func text(min: Double?, max: Double?, predicted: Bool) -> String? {
        func eur(_ v: Double) -> String {
            v.formatted(.number.precision(.fractionLength(0)).locale(Locale(identifier: "de_DE"))) + " €"
        }
        let value: String
        switch (min, max) {
        case let (lo?, hi?) where lo != hi: value = "\(eur(lo)) – \(eur(hi))"
        case let (lo?, _): value = eur(lo)
        case let (nil, hi?): value = eur(hi)
        default: return nil
        }
        return predicted ? "\(value) (geschätzt)" : value
    }
}
