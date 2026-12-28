import Foundation
import Testing
@testable import JobHunterCore

struct InterviewsTests {
    func job(_ id: Int, status: String, at: String? = nil, notes: String? = nil) throws -> JobSummary {
        var json: [String: Any] = ["id": id, "title": "Job \(id)", "company": "Firma \(id)", "source": "x",
                                   "fetched_at": "2026-12-01T08:00:00+00:00", "score": 60, "status": status,
                                   "remote": false, "salary_predicted": false, "also_seen_on": [], "has_letter": false]
        if let at { json["interview_at"] = at }
        if let notes { json["notes"] = notes }
        return try APIClient.decode(JobSummary.self, from: JSONSerialization.data(withJSONObject: json))
    }

    @Test func groupsAndSortsInterviews() throws {
        let now = Tracker.interviewDate("2026-12-17T11:00")!
        let jobs = [
            try job(1, status: "gespraech", at: "2027-01-07T10:00"),
            try job(2, status: "gespraech", at: "2026-12-21T10:00"),
            try job(3, status: "gespraech"),
            try job(4, status: "gespraech", at: "2026-12-16T10:00"),
            try job(5, status: "beworben", at: "2026-12-18T14:15"),
            try job(6, status: "absage", at: "2026-12-20T10:00"),
            try job(7, status: "beworben"),
        ]
        let e = Interviews.entries(jobs, now: now)
        #expect(e.map(\.id) == [5, 2, 1, 3, 4])
        #expect(e.map(\.group) == [.tomorrow, .week, .later, .missingDate, .past])
    }

    @Test func countdownAndLinks() throws {
        let now = Tracker.interviewDate("2026-12-17T11:00")!
        #expect(Interviews.countdown(Tracker.interviewDate("2026-12-17T14:00")!, now: now) == "heute um 14:00")
        #expect(Interviews.countdown(Tracker.interviewDate("2026-12-18T09:30")!, now: now) == "morgen um 09:30")
        #expect(Interviews.countdown(Tracker.interviewDate("2026-12-21T10:00")!, now: now) == "in 4 Tagen")
        let notes = "📅 Einladung\n🔗 Link: https://example.com/jobs https://teams.microsoft.com/l/meetup-join/abc"
        let urls = Interviews.links(in: notes)
        #expect(urls.first?.host == "teams.microsoft.com" && Interviews.isMeetingLink(urls[0]) && urls.count == 2)
        #expect(Interviews.isMeetingLink(URL(string: "https://meet.beispiel.de/rooms/abc/join")!))
    }
}
