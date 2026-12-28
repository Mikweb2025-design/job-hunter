import Foundation

/// Everything about interviews in one place (the "Colloqui" view): grouping by time, countdown,
/// meeting link and contact info taken from the notes the server writes from the employer's mails.
public enum Interviews {
    public enum Group: String, CaseIterable, Sendable, Identifiable {
        case today = "Heute", tomorrow = "Morgen", week = "Diese Woche", later = "Später"
        case missingDate = "Termin fehlt", past = "Vergangen – Rückmeldung abwarten"
        public var id: String { rawValue }
    }

    public struct Entry: Identifiable, Sendable, Hashable {
        public var job: JobSummary
        public var date: Date?
        public var group: Group
        public var id: Int { job.id }
    }

    /// Jobs with an interview date or status Gespräch (not closed by an Absage), grouped and sorted.
    public static func entries(_ jobs: [JobSummary], now: Date = .now) -> [Entry] {
        let cal = Tracker.calendar
        let today = cal.startOfDay(for: now)
        var out: [Entry] = []
        for j in jobs where j.closeReason != Tracker.CloseReason.duplikat.rawValue {
            let date = Tracker.interviewDate(j.interviewAt)
            guard date != nil || j.status == .gespraech else { continue }
            if j.status == .absage || j.status == .zuWeit { continue }
            let group: Group
            if let date {
                let d = cal.startOfDay(for: date)
                let days = cal.dateComponents([.day], from: today, to: d).day ?? 0
                if date < now && days < 0 || (days == 0 && date.addingTimeInterval(3600) < now) { group = .past }
                else if days == 0 { group = .today }
                else if days == 1 { group = .tomorrow }
                else if days <= 7 { group = .week }
                else { group = .later }
            } else {
                group = .missingDate
            }
            out.append(Entry(job: j, date: date, group: group))
        }
        let order = Group.allCases
        return out.sorted {
            let a = order.firstIndex(of: $0.group) ?? 0, b = order.firstIndex(of: $1.group) ?? 0
            if a != b { return a < b }
            if $0.group == .past { return ($0.date ?? .distantPast) > ($1.date ?? .distantPast) }
            return ($0.date ?? .distantFuture) < ($1.date ?? .distantFuture)
        }
    }

    /// "in 2 Tagen", "heute um 10:00", "in 3 Std." …
    public static func countdown(_ date: Date, now: Date = .now) -> String {
        let cal = Tracker.calendar
        let days = cal.dateComponents([.day], from: cal.startOfDay(for: now), to: cal.startOfDay(for: date)).day ?? 0
        let time = String(format: "%02d:%02d", cal.component(.hour, from: date), cal.component(.minute, from: date))
        if date < now {
            let hours = Int(now.timeIntervalSince(date) / 3600)
            if days == 0 { return hours < 1 ? "läuft gerade / gerade vorbei" : "vor \(hours) Std." }
            return days == -1 ? "gestern um \(time)" : "vor \(-days) Tagen"
        }
        if days == 0 {
            let minutes = Int(date.timeIntervalSince(now) / 60)
            return minutes < 60 ? "in \(max(minutes, 1)) Min. (\(time))" : "heute um \(time)"
        }
        if days == 1 { return "morgen um \(time)" }
        return "in \(days) Tagen"
    }

    public static let weekdays = ["Sonntag", "Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag"]

    public static func weekday(_ date: Date) -> String {
        weekdays[(Tracker.calendar.component(.weekday, from: date) - 1) % 7]
    }

    // NSDataDetector is thread-safe and expensive to create (it was built for every card and redraw).
    nonisolated(unsafe) private static let linkDetector =
        try? NSDataDetector(types: NSTextCheckingResult.CheckingType.link.rawValue)

    /// Links in the notes (video call, booking page) – meeting links first.
    public static func links(in notes: String?) -> [URL] {
        guard let notes, !notes.isEmpty, notes.contains("http"), let detector = linkDetector else { return [] }
        let ns = notes as NSString
        let urls = detector.matches(in: notes, range: NSRange(location: 0, length: ns.length)).compactMap(\.url)
            .filter { $0.scheme == "http" || $0.scheme == "https" }
        func isMeeting(_ u: URL) -> Bool {
            let h = (u.host ?? "").lowercased()
            return ["teams.", "zoom.", "meet.google", "webex", "whereby", "cronofy", "calendly", "bookings"].contains { h.contains($0) }
                || h.hasPrefix("meet.")
        }
        return urls.filter(isMeeting) + urls.filter { !isMeeting($0) }
    }

    public static func isMeetingLink(_ url: URL) -> Bool {
        let h = (url.host ?? "").lowercased()
        // "meet.": self-hosted rooms of the employer (Jitsi, OpenTalk … – meet.example.org/rooms/…)
        return h.hasPrefix("meet.") || ["teams.", "zoom.", "meet.google", "webex", "whereby"].contains { h.contains($0) }
    }

    /// Notes without the 🔗/📅 machine lines' URLs noise: the human-readable lines of the interview mails.
    public static func infoLines(_ notes: String?) -> [String] {
        (notes ?? "").split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }
}
