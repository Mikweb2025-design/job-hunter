import Foundation
import Testing
@testable import JobHunterCore

// 👻 Ghosting view: applied more than 15 days ago and still no reply — same rule as the
// server's `jobhunter.views.is_ghosting` (GHOSTING_DAYS = 15, replies.RESPONSE_KINDS).

private let now = ISO8601DateFormatter().date(from: "2026-12-05T10:00:00+00:00")!

private func day(_ daysAgo: Int) -> String {
    let cal = Calendar(identifier: .gregorian)
    let d = cal.date(byAdding: .day, value: -daysAgo, to: now)!
    return String(format: "%04d-%02d-%02d", cal.component(.year, from: d),
                  cal.component(.month, from: d), cal.component(.day, from: d))
}

private func summary(_ extra: [String: Any] = [:]) throws -> JobSummary {
    var job: [String: Any] = [
        "id": 80, "title": "IT-Administrator", "company": "Acme GmbH", "location": "Berlin",
        "source": "arbeitsagentur", "fetched_at": "2026-10-04T09:36:42+00:00", "score": 74,
        "status": "beworben", "remote": false, "salary_predicted": false,
        "also_seen_on": [], "has_letter": true,
        "applied_date": day(62), "status_updated_at": "2026-10-04T10:01:43.390012+00:00",
    ]
    for (k, v) in extra { job[k] = v }
    let data = try JSONSerialization.data(withJSONObject: ["count": 1, "items": [job]])
    return try APIClient.decode(JobList.self, from: data).items[0]
}

@Suite("👻 Ghosting (server rule)")
struct GhostingTests {
    @Test("15 days without a reply is ghosting, 14 is still applied")
    func threshold() throws {
        #expect(ApplyCategory.isGhosting(try summary(["applied_date": day(15)]), now: now))
        #expect(!ApplyCategory.isGhosting(try summary(["applied_date": day(14)]), now: now))
        #expect(ApplyCategory.of(try summary(["applied_date": day(15)]), now: now) == .ghosting)
        #expect(ApplyCategory.of(try summary(["applied_date": day(14)]), now: now) == .applied)
    }

    @Test("falls back to status_updated_at when applied_date is missing")
    func statusDateFallback() throws {
        let job = try summary(["applied_date": NSNull(), "status_updated_at": day(20) + "T09:00:00+00:00"])
        #expect(ApplyCategory.isGhosting(job, now: now))
    }

    @Test("only status beworben ghosts")
    func onlyBeworben() throws {
        #expect(!ApplyCategory.isGhosting(try summary(["status": "gespraech", "applied_date": day(30)]), now: now))
        #expect(!ApplyCategory.isGhosting(try summary(["status": "angebot", "applied_date": day(30)]), now: now))
        #expect(ApplyCategory.of(try summary(["status": "gespraech", "applied_date": day(30)]), now: now) == .applied)
    }

    @Test("a real employer reply ends ghosting, a receipt does not")
    func replies() throws {
        for kind in ["absage", "einladung", "unterlagen", "rueckfrage"] {
            let job = try summary(["reply_kind": kind])
            #expect(!ApplyCategory.isGhosting(job, now: now), "\(kind) should end ghosting")
            #expect(ApplyCategory.of(job, now: now) == .applied, "\(kind)")
        }
        for kind in ["eingang", "sonstiges"] {
            #expect(ApplyCategory.isGhosting(try summary(["reply_kind": kind]), now: now), "\(kind)")
        }
    }

    @Test("a really sent job is ghosting too once the status is beworben")
    func sent() throws {
        let sent = try summary(["send_state": ["state": "sent", "sent_at": "2026-10-04T10:01:42+00:00"]])
        #expect(ApplyCategory.of(sent, now: now) == .ghosting)
        let freshSent = try summary(["status": "neu", "applied_date": NSNull(),
                                     "send_state": ["state": "sent", "sent_at": "2026-10-04T10:01:42+00:00"]])
        #expect(ApplyCategory.of(freshSent, now: now) == .applied)
    }

    @Test("days and label text")
    func days() throws {
        let job = try summary(["applied_date": day(62)])
        #expect(ApplyCategory.ghostDays(job, now: now) == 62)
        #expect(ApplyCategory.ghostingDays == 15)
        #expect(ApplyCategory.ghosting.title == "👻 Ghosting")
    }

    @Test("active filter still shows ghosting applications")
    func activeFilter() throws {
        #expect(JobFilter(status: .active).matches(try summary()))
    }
}
