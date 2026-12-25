import Foundation

/// Where a job stands from the user's point of view: does the app apply by e-mail, or must
/// he apply by hand through the portal?
public enum ApplyCategory: String, CaseIterable, Sendable, Identifiable, Hashable {
    /// Has an application address and is not blocked: the app can send it (server rules apply).
    case automatic
    /// No address (or company on the blocklist): apply by hand via the posting/portal.
    case manual
    /// Applied (status beworben/gespräch/angebot, or an e-mail was really sent).
    case applied
    /// Applied more than `ghostingDays` days ago and still no reply from the employer
    /// (same rule as the server's `👻 Ghosting` view).
    case ghosting
    /// Rejected / put aside (status absage or zu_weit): never auto-sent.
    case later

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .automatic: "✉ Automatisch per E-Mail"
        case .manual: "🖐 Manuell bewerben"
        case .applied: "✅ Beworben"
        case .ghosting: "👻 Ghosting"
        case .later: "⏸ Später/abgelehnt"
        }
    }

    /// Same threshold as the server's `views.GHOSTING_DAYS`.
    public static let ghostingDays = 15

    public static func of(_ job: JobSummary, blocklist: [String] = [], now: Date = .now) -> ApplyCategory {
        if job.sendState?.isSent == true || [.beworben, .gespraech, .angebot].contains(job.status) {
            return isGhosting(job, now: now) ? .ghosting : .applied
        }
        switch job.status {
        case .absage, .zuWeit: return .later
        case .neu, .interessant: break
        case .beworben, .gespraech, .angebot: break  // handled above
        }
        if let email = job.applyEmail?.trimmingCharacters(in: .whitespaces), !email.isEmpty,
           !isBlocked(company: job.company, blocklist: blocklist) {
            return .automatic
        }
        return .manual
    }

    /// Application day: `applied_date`, else the last status change (server `views._applied_day`).
    public static func appliedDay(_ job: JobSummary) -> Date? {
        Tracker.day(job.appliedDate ?? job.statusUpdatedAt)
    }

    /// Applied (`beworben`) at least `ghostingDays` ago and still no employer reply.
    /// An answer from the mailbox (Rückfrage, Unterlagen, Einladung, Absage) ends ghosting;
    /// an Eingangsbestätigung alone does not (server `replies.RESPONSE_KINDS`).
    public static func isGhosting(_ job: JobSummary, now: Date = .now) -> Bool {
        guard job.status == .beworben, Tracker.replyKind(job) == nil,
              let applied = appliedDay(job) else { return false }
        return Tracker.days(from: applied, to: now) >= ghostingDays
    }

    /// Days since applying (for the label), nil when the date is unknown.
    public static func ghostDays(_ job: JobSummary, now: Date = .now) -> Int? {
        appliedDay(job).map { Tracker.days(from: $0, to: now) }
    }

    /// Same rule as the server (`send.blocklist`: case-insensitive substring of the company).
    public static func isBlocked(company: String?, blocklist: [String]) -> Bool {
        guard let company = company?.lowercased(), !company.isEmpty else { return false }
        return blocklist.contains { !$0.isEmpty && company.contains($0.lowercased()) }
    }

    /// Anti-trasloco predicate shared by the far list, the detail boxes and the
    /// auto-send guard: user-marked (`zu_weit`) or server-classified (`view == far`).
    /// Far jobs are never auto-sent and have no send button.
    public static func isFar(_ job: JobSummary) -> Bool {
        job.status == .zuWeit || job.view == "far"
    }

    /// Not shown anywhere in the app: outside the home region and never picked up by the user.
    /// The status only survives as a guard, so that such jobs are never sent automatically.
    public static func isHidden(_ job: JobSummary) -> Bool {
        job.status == .zuWeit || (job.status == .neu && job.view == "far")
    }

    /// Same idea as the server's `outbox.Gate.would_auto_send`: the job would go out by e-mail
    /// once it has a real letter (approved, or auto mode + score + not far + automatic category).
    /// Only these get KI letters by themselves; all others only on request (wish 19.10.).
    public static func wouldAutoSend(_ job: JobSummary, mode: String?, autoMinScore: Int?,
                                     blocklist: [String] = []) -> Bool {
        guard [.neu, .interessant].contains(job.status), of(job, blocklist: blocklist) == .automatic,
              !isFar(job) else { return false }
        if job.sendApproved == true { return mode == "approve" || mode == "auto" }
        guard mode == "auto", let min = autoMinScore else { return false }
        return job.score >= min
    }

    /// Same as the server's `views.freshness_bonus`: posting age (published, else first seen)
    /// ≤ 3 days +10, ≤ 7 +5, ≤ 14 0, ≤ 21 -5, older -10; unknown date 0.
    public static func freshnessBonus(_ job: JobSummary, now: Date = .now) -> Int {
        freshnessBonus(job, today: civilDay(of: now))
    }

    /// Faster variant: `today` from `civilDay(of:)` computed once per list (pure integer maths per job).
    public static func freshnessBonus(_ job: JobSummary, today: Int) -> Int {
        let raw = job.published?.isEmpty == false ? job.published! : job.fetchedAt
        let b = Array(raw.utf8.prefix(10))
        guard b.count == 10, b[4] == 45, b[7] == 45 else { return 0 }
        func num(_ from: Int, _ n: Int) -> Int? {
            var v = 0
            for i in from..<(from + n) {
                guard b[i] >= 48, b[i] <= 57 else { return nil }
                v = v * 10 + Int(b[i] - 48)
            }
            return v
        }
        guard let y = num(0, 4), let m = num(5, 2), let d = num(8, 2), (1...12).contains(m), (1...31).contains(d)
        else { return 0 }
        switch today - daysFromCivil(y, m, d) {
        case ...3: return 10
        case ...7: return 5
        case ...14: return 0
        case ...21: return -5
        default: return -10
        }
    }

    /// Days since 1970-01-01 of the local (system time zone) calendar day containing `date`.
    public static func civilDay(of date: Date) -> Int {
        let c = Calendar(identifier: .gregorian).dateComponents([.year, .month, .day], from: date)
        return daysFromCivil(c.year ?? 1970, c.month ?? 1, c.day ?? 1)
    }

    static func daysFromCivil(_ y0: Int, _ m: Int, _ d: Int) -> Int {
        let y = m <= 2 ? y0 - 1 : y0
        let era = (y >= 0 ? y : y - 399) / 400
        let yoe = y - era * 400
        let doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1
        let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy
        return era * 146_097 + doe - 719_468
    }

    /// "Heute zu tun": open manual jobs, best score + freshness first (old postings are often filled).
    public static func todayManual(_ jobs: [JobSummary], blocklist: [String] = [], limit: Int = 10,
                                   now: Date = .now) -> [JobSummary] {
        let today = civilDay(of: now)
        return Array(jobs.filter { of($0, blocklist: blocklist) == .manual }
            .map { ($0, $0.score + freshnessBonus($0, today: today)) }
            .sorted { ($0.1, $0.0.fetchedAt) > ($1.1, $1.0.fetchedAt) }
            .map(\.0)
            .prefix(limit))
    }
}

extension JobFilter {
    /// Local equivalent of the server's list filter, so lists work offline.
    /// `description` (posting text, if cached) is searched like the server's `q`.
    public func matches(_ job: JobSummary, description: String? = nil, now: Date = .now) -> Bool {
        switch status {
        case .all: break
        case .active: if job.status == .absage || job.status == .zuWeit { return false }
        case .only(let s): if job.status != s { return false }
        }
        if minScore > 0 && job.score < minScore { return false }
        if let source, !source.isEmpty, job.source != source, !job.alsoSeenOn.contains(source) { return false }
        if let sinceDays, sinceDays > 0 {
            guard let fetched = job.fetchedDate,
                  fetched >= now.addingTimeInterval(-Double(sinceDays) * 86_400) else { return false }
        }
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if !q.isEmpty {
            let hay = [job.title, job.company ?? "", job.location ?? "", description ?? ""]
            if !hay.contains(where: { $0.localizedCaseInsensitiveContains(q) }) { return false }
        }
        return true
    }
}
