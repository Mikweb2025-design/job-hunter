import Foundation
import os

/// Lightweight performance diagnostics (beach-ball hunting).
///
/// * `PerfLog.log` – durations of heavy main-thread steps; always goes to the unified log
///   (subsystem `de.daniele.JobHunter`, category `perf`) when > 30 ms.
/// * `PerfLog.startWatchdog()` – with `JOBHUNTER_PERFLOG=1` a background thread pings the main
///   thread every 50 ms and writes every stall > 150 ms (that is what a beach ball is) to
///   `~/Library/Logs/JobHunter-hangs.log`.
enum PerfLog {
    private static let logger = Logger(subsystem: "de.daniele.JobHunter", category: "perf")
    static let enabled = ["1", "tour"].contains(ProcessInfo.processInfo.environment["JOBHUNTER_PERFLOG"])
    /// `JOBHUNTER_PERFLOG=tour`: after start the app walks through all views and types a search
    /// (reproducible beach-ball test, see `AppModel.runPerfTour`).
    static let tour = ProcessInfo.processInfo.environment["JOBHUNTER_PERFLOG"] == "tour"

    static func now() -> ContinuousClock.Instant { .now }

    static func log(_ what: String, since t0: ContinuousClock.Instant, _ detail: String = "") {
        let d = ContinuousClock.now - t0
        let ms = Double(d.components.seconds) * 1000 + Double(d.components.attoseconds) / 1e15
        guard ms > 30 || enabled else { return }
        logger.notice("\(what, privacy: .public) \(String(format: "%.1f", ms), privacy: .public) ms \(detail, privacy: .public)")
        if enabled { append("\(stamp()) \(what) \(String(format: "%.1f", ms)) ms \(detail)") }
    }

    static func mark(_ text: String) { if enabled { append("\(stamp()) # \(text)") } }

    private static let url = FileManager.default.homeDirectoryForCurrentUser
        .appending(path: "Library/Logs/JobHunter-hangs.log")

    private static func stamp() -> String {
        let f = ISO8601DateFormatter()
        return f.string(from: .now)
    }

    private static func append(_ line: String) {
        guard let data = (line + "\n").data(using: .utf8) else { return }
        if let h = try? FileHandle(forWritingTo: url) {
            defer { try? h.close() }
            _ = try? h.seekToEnd()
            try? h.write(contentsOf: data)
        } else {
            try? data.write(to: url)
        }
    }

    nonisolated(unsafe) private static var started = false

    @MainActor static func startWatchdog() {
        guard enabled, !started else { return }
        started = true
        append("\(stamp()) --- watchdog started (pid \(ProcessInfo.processInfo.processIdentifier))")
        let lastPong = OSAllocatedUnfairLock(initialState: ContinuousClock.now)
        // Main thread answers a ping every 50 ms.
        Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { _ in
            lastPong.withLock { $0 = .now }
        }
        let thread = Thread {
            var reported = false
            var peak = 0.0
            while true {
                Thread.sleep(forTimeInterval: 0.05)
                let gap = ContinuousClock.now - lastPong.withLock { $0 }
                let ms = Double(gap.components.seconds) * 1000 + Double(gap.components.attoseconds) / 1e15
                peak = max(peak, ms)
                if ms > 150 {
                    if !reported {
                        reported = true
                        append("\(stamp()) HANG main thread blocked > 150 ms (so far \(Int(ms)) ms)")
                    }
                } else if !reported {
                    peak = 0
                } else if reported {
                    reported = false
                    append("\(stamp()) hang over, lasted ~\(Int(peak)) ms")
                    peak = 0
                }
            }
        }
        thread.name = "JobHunter.watchdog"
        thread.qualityOfService = .utility
        thread.start()
    }
}
