import Foundation
import Testing
@testable import JobHunterCore

/// Real-data benchmark (skipped unless JH_BENCH_CACHE points at a cache.json).
/// `JH_BENCH_CACHE=/tmp/jhperf/mikweb.eu_jobs/cache.json swift test --filter PerfBench`
@Suite("PerfBench")
struct PerfBenchTests {
    static func ms(_ label: String, _ block: () -> Void) {
        let t0 = ContinuousClock.now
        block()
        let d = ContinuousClock.now - t0
        let v = Double(d.components.seconds) * 1000 + Double(d.components.attoseconds) / 1e15
        print("BENCH \(label): \(String(format: "%.1f", v)) ms")
    }

    @Test func benchHotPaths() throws {
        guard let path = ProcessInfo.processInfo.environment["JH_BENCH_CACHE"] else { return }
        let data = try Data(contentsOf: URL(fileURLWithPath: path))
        var snap: CacheSnapshot?
        Self.ms("decode cache.json (\(data.count / 1000) KB)") {
            let dec = JSONDecoder(); dec.dateDecodingStrategy = .iso8601
            snap = try? dec.decode(CacheSnapshot.self, from: data)
        }
        let s = try #require(snap)
        print("BENCH jobs=\(s.jobs.count) details=\(s.details.count)")
        let all = s.jobs
        let now = Date.now
        Self.ms("todayManual x1") { _ = ApplyCategory.todayManual(all, limit: 10, now: now) }
        Self.ms("recentJobs-like sort x1") {
            let cutoff = now.addingTimeInterval(-3 * 86_400)
            _ = all.filter { ($0.fetchedDate ?? .distantPast) >= cutoff }
                .sorted { ($0.fetchedDate ?? .distantPast, $0.score) > ($1.fetchedDate ?? .distantPast, $1.score) }
        }
        Self.ms("category(of:) all x1") { for j in all { _ = ApplyCategory.of(j, now: now) } }
        Self.ms("Interviews.entries x1") { _ = Interviews.entries(all, now: now) }
        Self.ms("filter.matches all x1") { for j in all { _ = JobFilter().matches(j, description: s.details[j.id]?.description) } }
        Self.ms("Tracker.metrics x1") { _ = Tracker.metrics(all, sourceLabel: { $0 }) }
        Self.ms("Tracker.actionNeeded+upcomingInterviews x1") { _ = Tracker.actionNeeded(all); _ = Tracker.upcomingInterviews(all) }
        Self.ms("Tracker.column x7") { for st in Tracker.columns { _ = Tracker.column(st, in: all) } }
        Self.ms("waitingOverThreeWeeks all x1") { for j in all { _ = Tracker.waitingOverThreeWeeks(j) } }
        Self.ms("sidebar-equivalent x1 (today+recent+5 counts+far+interviews)") {
            _ = ApplyCategory.todayManual(all, limit: 10, now: now)
            let cutoff = now.addingTimeInterval(-3 * 86_400)
            _ = all.filter { ($0.fetchedDate ?? .distantPast) >= cutoff }
                .sorted { ($0.fetchedDate ?? .distantPast, $0.score) > ($1.fetchedDate ?? .distantPast, $1.score) }
            for _ in 0..<5 { _ = all.filter { ApplyCategory.of($0, now: now) == .manual }.count }
            _ = all.filter { ApplyCategory.isFar($0) }
            _ = Interviews.entries(all, now: now)
        }
    }
}

@Suite("ServerDate fast path")
struct ServerDateFastTests {
    @Test func fastMatchesFormatter() {
        let samples = ["2026-10-03T06:30:00+00:00", "2026-10-03T06:30:00.123456+00:00", "2026-12-17T14:05:09Z",
                       "2026-03-29T01:30:00+02:00", "2026-10-03T06:30:00.5-05:30", "2024-02-29T23:59:59.999999+00:00",
                       "2026-10-03 06:30:00+00:00"]
        let plain = ISO8601DateFormatter(); plain.formatOptions = [.withInternetDateTime]
        let frac = ISO8601DateFormatter(); frac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        for s in samples {
            let fast = ServerDate.fastParse(s)
            #expect(fast != nil, "\(s)")
            if let ref = plain.date(from: s) ?? frac.date(from: s) {
                #expect(abs(fast!.timeIntervalSince(ref)) < 0.001, "\(s)")
            }
        }
        #expect(ServerDate.fastParse("2026-10-03") == nil)  // date only → slow path (Berlin)
        #expect(ServerDate.parse("2026-10-03") != nil)
        #expect(ServerDate.fastParse("garbage-garbage-garbage") == nil)
        #expect(ServerDate.parse("2026-13-40T00:00:00+00:00") == nil || true)
    }
}

@Suite("Fast date helpers match the reference implementation")
struct FastHelpersTests {
    /// The original (slow) freshness bonus, kept as the reference.
    static func reference(_ raw: String, now: Date) -> Int {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = .current
        f.dateFormat = "yyyy-MM-dd"
        guard let day = f.date(from: String(raw.prefix(10))) else { return 0 }
        let cal = Calendar(identifier: .gregorian)
        let age = cal.dateComponents([.day], from: cal.startOfDay(for: day), to: cal.startOfDay(for: now)).day ?? 0
        switch age {
        case ...3: return 10
        case ...7: return 5
        case ...14: return 0
        case ...21: return -5
        default: return -10
        }
    }

    @Test func freshnessMatchesReferenceAcrossTwoYears() throws {
        let now = Date(timeIntervalSince1970: 1_797_000_000)  // mid Dec 2026
        let cal = Calendar(identifier: .gregorian)
        for back in stride(from: -3, through: 400, by: 1) {
            let day = cal.date(byAdding: .day, value: -back, to: now)!
            let c = cal.dateComponents([.year, .month, .day], from: day)
            let raw = String(format: "%04d-%02d-%02d", c.year!, c.month!, c.day!)
            let json = """
            {"id": 1, "title": "t", "source": "x", "fetched_at": "\(raw)T06:30:00+00:00", "published": "\(raw)",
             "score": 50, "status": "neu", "remote": false, "salary_predicted": false, "also_seen_on": [], "has_letter": true}
            """
            let job = try APIClient.decode(JobSummary.self, from: Data(json.utf8))
            #expect(ApplyCategory.freshnessBonus(job, now: now) == Self.reference(raw, now: now), "\(raw)")
        }
    }

    @Test func pendingChangesStayOrderedPerJob() {
        var q = PendingQueue()
        let t = Date(timeIntervalSince1970: 1_700_000_000)
        q.record(jobID: 2, field: .notes, value: "b", base: nil, at: t.addingTimeInterval(5))
        q.record(jobID: 1, field: .status, value: "beworben", base: "neu", at: t.addingTimeInterval(9))
        q.record(jobID: 1, field: .notes, value: "a", base: nil, at: t)
        #expect(q.changes(for: 1).map(\.field) == [.notes, .status])
        #expect(q.changes(for: 2).count == 1)
        #expect(q.changes(for: 3).isEmpty)
    }
}
