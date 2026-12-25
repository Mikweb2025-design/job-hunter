import Foundation
import Testing
@testable import JobHunterCore

private func job(_ id: Int, status: String, applied: String? = "2026-10-01", replyKind: String? = nil,
                 replyAt: String? = nil, docs: String? = nil, email: String? = nil) throws -> JobSummary {
    var obj: [String: Any] = [
        "id": id, "title": "Job \(id)", "company": "Firma \(id)", "source": "arbeitsagentur",
        "fetched_at": "2026-09-01T08:00:00+00:00", "score": 70, "status": status, "remote": false,
        "salary_predicted": false, "also_seen_on": [], "has_letter": true,
    ]
    obj["applied_date"] = applied
    obj["reply_kind"] = replyKind
    obj["reply_at"] = replyAt
    obj["docs_requested"] = docs
    obj["apply_email"] = email
    return try APIClient.decode(JobSummary.self, from: JSONSerialization.data(withJSONObject: obj))
}

private func day(_ s: String) -> Date { Tracker.interviewDate(s + "T12:00")! }

actor FakeReplyReader: EmployerReplyReading {
    var messages: [AlertMailMessage]
    private(set) var lastSenderKeys: [String] = []
    init(_ messages: [AlertMailMessage]) { self.messages = messages }
    func replyMessages(account: String, daysBack: Int, skipIDs: [String], senderKeys: [String],
                       maxCount: Int) async throws -> [AlertMailMessage] {
        lastSenderKeys = senderKeys
        return messages.filter { !skipIDs.contains($0.id) }
    }
}

actor FakeReplyAPI: EmployerReplyAPI {
    var fail: APIError?
    private(set) var received: [EmployerReplyMail] = []
    init(fail: APIError? = nil) { self.fail = fail }
    func setFail(_ e: APIError?) { fail = e }
    func employerReplies(_ items: [EmployerReplyMail]) async throws -> RepliesResult {
        if let fail { throw fail }
        received += items
        return RepliesResult(received: items.count, matched: [7], unmatched: items.count - 1, duplicates: 0, invalid: 0,
                             statusChanged: [], kinds: ["unterlagen": 1, "eingang": items.count - 1])
    }
}

@Suite("Antworten der Firmen")
struct EmployerRepliesTests {
    @Test func rueckfrageAndDocumentsCountAsRueckmeldung() throws {
        let asked = try job(1, status: "beworben", replyKind: "unterlagen", replyAt: "2026-10-05T09:00:00+00:00",
                            docs: "Arbeitszeugnisse, Gehaltsvorstellung")
        let talked = try job(2, status: "beworben", replyKind: "rueckfrage", replyAt: "2026-10-04T09:00:00+00:00")
        let silent = try job(3, status: "beworben")
        #expect(Tracker.hasResponse(asked) && Tracker.hasResponse(talked) && !Tracker.hasResponse(silent))
        #expect(Tracker.openRequests(asked) == ["Arbeitszeugnisse", "Gehaltsvorstellung"])
        #expect(Tracker.nextStep(asked) == "Nachreichen / beantworten: Arbeitszeugnisse, Gehaltsvorstellung")
        #expect(Tracker.nextStep(talked, now: day("2026-10-06")) == "Rückfrage der Firma beantwortet? Dann auf Antwort warten")

        let m = Tracker.metrics([asked, talked, silent], now: day("2026-10-20"))
        #expect(m.applied == 3 && m.responses == 2 && m.responseRate == 67)
        #expect(m.rueckfragen == 2 && m.docsRequested == 1 && m.openRequests == 1 && m.waiting == 1)
        #expect(m.requested.map(\.item) == ["Arbeitszeugnisse", "Gehaltsvorstellung"])
        #expect(m.avgDaysToAnswer == 3.5)
        #expect(Tracker.actionNeeded([asked, talked, silent]).map(\.id) == [1])
    }

    @Test func noFollowUpWhileRequestsAreOpenAndCountFromTheReply() throws {
        let now = day("2026-10-20")
        let open = try job(1, status: "beworben", applied: "2026-10-01", replyKind: "unterlagen",
                           replyAt: "2026-10-03T09:00:00+00:00", docs: "Zeugnis")
        #expect(!Tracker.followUpDue(open, now: now))
        let answered = try job(2, status: "beworben", applied: "2026-10-01", replyKind: "rueckfrage",
                               replyAt: "2026-10-14T09:00:00+00:00")
        #expect(!Tracker.followUpDue(answered, now: now))
        // closed jobs never show open requests
        let rejected = try job(3, status: "absage", replyKind: "absage", docs: "Zeugnis")
        #expect(Tracker.openRequests(rejected).isEmpty)
    }

    @Test func jobUpdateEncodesReplyFields() throws {
        let set = try JSONSerialization.jsonObject(with: JSONEncoder().encode(JobUpdate(replyKind: .set("rueckfrage")))) as? [String: Any]
        #expect(set?["reply_kind"] as? String == "rueckfrage" && set?["docs_requested"] == nil)
        let clear = String(data: try JSONEncoder().encode(JobUpdate(docsRequested: .clear)), encoding: .utf8)
        #expect(clear == #"{"docs_requested":null}"#)
        let c = PendingChange(jobID: 1, field: .docsRequested, value: nil, base: "Zeugnis", createdAt: .now)
        #expect(c.jobUpdate == JobUpdate(docsRequested: .clear))
        var q = PendingQueue()
        q.record(jobID: 1, field: .replyKind, value: "unterlagen", base: nil, at: .now)
        let s = q.apply(to: try job(1, status: "beworben"))
        #expect(s.replyKind == "unterlagen" && Tracker.hasResponse(s))
    }

    @Test func senderKeysIncludeAppliedDomainsAndATS() throws {
        let keys = EmployerReplyFilter.senderKeys(applied: [
            try job(1, status: "beworben", email: "jobs@zollbeispiel.de"),
            try job(2, status: "neu", applied: nil, email: "hr@nichtbeworben.de"),
        ])
        #expect(keys.contains("@zollbeispiel.de") && keys.contains("personio.de"))
        #expect(!keys.contains("@nichtbeworben.de"))
    }

    @Test func importerSkipsAlertsAndOwnMailsQueuesOfflineAndFlushes() async throws {
        let msgs = [
            AlertMailMessage(id: "<1>", receivedAt: .now, sender: "Zoll <jobs@zollbeispiel.de>",
                             subject: "Deine Bewerbung bei Zoll", source: "Kannst Du uns die Arbeitszeugnisse zukommen lassen?"),
            AlertMailMessage(id: "<2>", receivedAt: .now, sender: "LinkedIn <jobs-noreply@linkedin.com>",
                             subject: "Ihre Bewerbung wurde gesendet", source: "x"),
            AlertMailMessage(id: "<3>", receivedAt: .now, sender: "Ich <info@example.org>", subject: "Bewerbung als X", source: "y"),
            AlertMailMessage(id: "<4>", receivedAt: .now, sender: "HR <karriere@firma.de>", subject: "Eingangsbestätigung Bewerbung", source: "z"),
        ]
        let reader = FakeReplyReader(msgs)
        var state = JobAlertState()
        // offline: queued
        var out = await EmployerReplyImporter.run(state: &state, reader: reader, api: nil, account: "a", daysBack: 14,
                                                  senderKeys: ["personio.de"], ownAddresses: ["info@example.org"])
        #expect(out.mails == 2 && out.queued == 2 && state.pendingReplies?.map(\.messageId) == ["<1>", "<4>"])
        #expect(state.processedReplies?.count == 4)
        // online, nothing new in Mail: the queue goes out
        let api = FakeReplyAPI()
        out = await EmployerReplyImporter.run(state: &state, reader: reader, api: api, account: "a", daysBack: 14,
                                              senderKeys: [])
        #expect(out.mails == 0 && out.queued == 0 && out.matched == 1 && out.requests == 1)
        #expect(await api.received.map(\.messageId) == ["<1>", "<4>"])
        #expect(out.summary == "1 Rückfrage/Unterlagen-Anfrage")
    }

    @Test func olderServerKeepsTheQueue() async throws {
        let reader = FakeReplyReader([AlertMailMessage(id: "<1>", receivedAt: .now, sender: "a@b.de", subject: "Ihre Bewerbung", source: "x")])
        let api = FakeReplyAPI(fail: .notFound)
        var state = JobAlertState()
        let out = await EmployerReplyImporter.run(state: &state, reader: reader, api: api, account: "a", daysBack: 14, senderKeys: [])
        #expect(out.queued == 1 && out.serverError?.contains("Backend aktualisieren") == true)
        await api.setFail(nil)
        let again = await EmployerReplyImporter.run(state: &state, reader: nil, api: api, account: "a", daysBack: 14, senderKeys: [])
        #expect(again.queued == 0 && state.pendingReplies?.isEmpty == true)
    }

    @Test func stepStoneForwardedFeedbackIsAReply() {
        let fwd = AlertMailMessage(id: "<s>", receivedAt: .now, sender: "Stepstone <info@email.stepstone.de>",
                                   subject: "Neuigkeiten zu deiner Bewerbung als IT User Support Specialist bei Beispiel LLP", source: "x")
        let sent = AlertMailMessage(id: "<t>", receivedAt: .now, sender: "Stepstone <info@email.stepstone.de>",
                                    subject: "Daniele, deine Bewerbung als X ist raus", source: "x")
        #expect(EmployerReplyFilter.isCandidate(fwd) && !EmployerReplyFilter.isCandidate(sent))
    }

    @Test func stateDecodesWithoutReplyFields() throws {
        let old = #"{"processed":{},"pending":[]}"#.data(using: .utf8)!
        let s = try JSONDecoder().decode(JobAlertState.self, from: old)
        #expect(s.processedReplies == nil && s.pendingReplies == nil)
    }

    @Test func scanScriptIsIncrementalAndNeverFiltersTheWholeMailbox() {
        let src = MailScanner.scriptSource
        #expect(src.contains("\"INBOX\", \"Posteingang\", \"Archive\", \"Spam\"") && src.contains("\"Papierkorb\""))
        #expect(src.contains("message i of mb") && src.contains("knownRun ≥ limit"))
        #expect(!src.contains("whose"))     // a `whose` query blocks Mail for 40 s on a 21,000-message INBOX
        #expect(src.contains("date sent") && src.contains("gesendet") && src.contains("to recipients"))
    }

    @Test func scanOutOfTimeReturnsABookmark() {
        func list(_ v: [String]) -> NSAppleEventDescriptor {
            let l = NSAppleEventDescriptor.list()
            for (i, t) in v.enumerated() { l.insert(NSAppleEventDescriptor(string: t), at: i + 1) }
            return l
        }
        let all = NSAppleEventDescriptor.list()
        all.insert(list(["<a>", "-60", "x@y.de", "Hallo", "Text", "", "in"]), at: 1)
        all.insert(list(["@resume", "24", "31", "INBOX"]), at: 2)
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let p = MailScanner.pass(from: all, days: 3, now: now)
        #expect(p.mails.map(\.id) == ["<a>"] && p.mails[0].receivedAt == now.addingTimeInterval(-60))
        #expect(p.next == .init(days: 3, box: 24, index: 31, name: "INBOX", setAt: now))
        #expect(p.next!.stopAfterKnown(now: now.addingTimeInterval(10)) == 15)
        #expect(p.next!.stopAfterKnown(now: now.addingTimeInterval(7200)) == MailScanner.maxPerMailbox)
        #expect(MailScanner.pass(from: .list(), days: 3, now: now) == .init(mails: []))
    }

    @Test func releaseVersionsAndVersionFile() throws {
        #expect(ReleaseVersion.same("1.1.0", "1.1") && ReleaseVersion.same("1.1.0", "1.1.4"))
        #expect(!ReleaseVersion.same("1.1.0", "1.0") && !ReleaseVersion.same(nil, "1.1.0"))
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let v = try String(contentsOf: root.appending(path: "VERSION"), encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
        #expect(v.split(separator: ".").count == 3)
        let h = try APIClient.decode(Health.self, from: Data(#"{"ok":true,"api_version":1,"running":false,"llm_enabled":true,"server_time":"x","version":"\#(v)"}"#.utf8))
        #expect(h.version == v && ReleaseVersion.same(h.version, v))
    }

    @Test func htmlOnlySourceIsDecodedToText() {
        let raw = "Return-Path: <career@example.com>\nFrom: \"Beispiel GmbH\" <career@example.com>\n"
            + "Subject: Deine Bewerbung\nMessage-Id: <x@example.com>\nMIME-Version: 1.0\n"
            + "Content-Type: text/html; charset=\"UTF-8\"\nContent-Transfer-Encoding: quoted-printable\n\n"
            + "<html><body><p>Lieber Daniele,</p><p>wir m=C3=B6chten dich zu einem Gespr=C3=A4ch einladen.</p></body></html>\n"
        let text = MailText.plainText(raw)
        #expect(text.contains("Lieber Daniele,"))
        #expect(text.contains("wir möchten dich zu einem Gespräch einladen."))
        #expect(!text.contains("<p>") && !text.contains("Return-Path"))
        #expect(MailText.plainText("Hallo, normaler Text") == "Hallo, normaler Text")
    }

    @Test func calendarInvitesAreReadAsReplies() {
        #expect(EmployerReplyFilter.subjectKeys.contains("Einladung"))
    }
}

struct SentMailTests {
    @Test func firstForeignRecipientSkipsOwnAddresses() {
        let to = "Ich <info@daniele-michelin.com>, HR Team <jobs@firma.de>, "
        #expect(EmployerReplyFilter.firstForeignRecipient(to, ownAddresses: ["info@daniele-michelin.com"]) == "HR Team <jobs@firma.de>")
        #expect(EmployerReplyFilter.firstForeignRecipient("Ich <info@daniele-michelin.com>, ", ownAddresses: ["info@daniele-michelin.com"]) == nil)
    }

    @Test func outgoingMailEncodesDirection() throws {
        let m = EmployerReplyMail(messageId: "<a>", sender: "x <a@b.de>", subject: "Bewerbung", body: "hi",
                                  receivedAt: .now, direction: "out")
        let json = String(decoding: try APIClient.encoder.encode(m), as: UTF8.self)
        #expect(json.contains("\"direction\":\"out\""))
    }
}

@Suite("Einladungen mit beliebigem Betreff")
struct InvitationTests {
    static let ics = "BEGIN:VCALENDAR\nMETHOD:REQUEST\nBEGIN:VTIMEZONE\nTZID:W. Europe Standard Time\nBEGIN:STANDARD\n"
        + "DTSTART:16010101T030000\nEND:STANDARD\nEND:VTIMEZONE\nBEGIN:VEVENT\nSUMMARY:Max Muster - Meet Erika\n"
        + "DTSTART;TZID=W. Europe Standard Time:20261228T151500\nEND:VEVENT\nEND:VCALENDAR\n"

    private func bookings(_ ics: String = ics) -> ScannedMail {
        let source = "From: Erika BEISPIEL <erika@example.com>\nSubject: Max Muster - Meet Erika\n"
            + "Content-Type: multipart/alternative;\n\tboundary=\"_000_x_\"\n\n--_000_x_\nContent-Type: text/plain; charset=UTF-8\n\n"
            + "Diese Besprechung wurde geplant.\n--_000_x_\nContent-Type: text/calendar; charset=\"utf-8\"; method=REQUEST\n"
            + "Content-Transfer-Encoding: base64\n\n" + Data(ics.utf8).base64EncodedString() + "\n--_000_x_--\n"
        return ScannedMail(id: "<b>", receivedAt: .now, sender: "Erika BEISPIEL <erika@example.com>",
                           subject: "Max Muster - Meet Erika",
                           content: "Diese Besprechung wurde über die Buchungsseite geplant.\nhttps://teams.microsoft.com/meet/1",
                           source: source)
    }

    @Test func bookingsInvitationIsReadWithItsDate() async throws {
        let r = ScannedMailReader([bookings()])
        let got = try await r.replyMessages(account: "a", daysBack: 14, skipIDs: [], senderKeys: [], maxCount: 9)
        #expect(got.count == 1)
        #expect(got.first?.source.hasPrefix("Termin: 28.12.2026 15:15 Uhr\n") == true)
        #expect(try await r.alertMessages(account: "a", daysBack: 14, skipIDs: []).isEmpty)
        #expect(try await r.replyMessages(account: "a", daysBack: 14, skipIDs: ["<b>"], senderKeys: [], maxCount: 9).isEmpty)
    }

    @Test func calendarTimesAreConvertedToBerlin() {
        func line(_ dtstart: String) -> String? {
            CalendarInvite.parse(ics: "BEGIN:VEVENT\nDTSTART\(dtstart)\nEND:VEVENT")?.line
        }
        #expect(line(":20260105T140000Z") == "Termin: 05.01.2026 15:00 Uhr")
        #expect(line(";TZID=Europe/Berlin:20260705T140000") == "Termin: 05.07.2026 14:00 Uhr")
        #expect(line(";TZID=GMT Standard Time:20260105T140000") == "Termin: 05.01.2026 15:00 Uhr")
        #expect(line(";VALUE=DATE:20260105") == nil)
        #expect(CalendarInvite.parse(ics: Self.ics.replacingOccurrences(of: "REQUEST", with: "CANCEL"))?.line == nil)
    }

    @Test func newslettersWithMeetingLinksStayOut() async throws {
        let body = "Unser Webinar: https://zoom.us/j/1"
        let news = ScannedMail(id: "<n>", receivedAt: .now, sender: "x@y.de", subject: "Neues im Januar", content: body,
                               source: "From: x@y.de\nList-Unsubscribe: <u>\n\n" + body)
        let person = ScannedMail(id: "<p>", receivedAt: .now, sender: "x@y.de", subject: "Hallo", content: body,
                                 source: "From: x@y.de\n\n" + body)
        let got = try await ScannedMailReader([news, person]).replyMessages(account: "a", daysBack: 1, skipIDs: [], senderKeys: [], maxCount: 9)
        #expect(got.map(\.id) == ["<p>"])
    }

    @Test func failedScanIsReportedAndSeenMailsAreRemembered() async {
        await #expect(throws: (any Error).self) {
            try await ScannedMailReader([], error: "x").replyMessages(account: "a", daysBack: 1, skipIDs: [], senderKeys: [], maxCount: 1)
        }
        var s = JobAlertState()
        s.parserVersion = JobAlertParser.version
        s.markScanned(["<1>"])
        #expect(s.knownMailIDs == ["<1>"])
        s.parserVersion = 1
        #expect(s.knownMailIDs.isEmpty)     // improved parser: alert mails are read again
    }
}
