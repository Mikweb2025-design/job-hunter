import JobHunterCore
import SwiftUI

/// "Colloqui": every interview at a glance – next one as a hero card with countdown, then grouped
/// by Heute / Morgen / Diese Woche / Später, interviews without a date and past ones awaiting an answer.
struct InterviewsView: View {
    @Environment(AppModel.self) private var model
    @State private var now = Date.now
    private let tick = Timer.publish(every: 60, on: .main, in: .common).autoconnect()

    var body: some View {
        let entries = Interviews.entries(model.allJobs, now: now)
        let upcoming = entries.filter { [.today, .tomorrow, .week, .later].contains($0.group) }
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 18) {
                summary(entries, upcoming: upcoming)
                if let next = upcoming.first { hero(next) }
                if entries.isEmpty {
                    ContentUnavailableView("Noch keine Gespräche", systemImage: "person.2",
                                           description: Text("Einladungen aus deinen Mails erscheinen hier automatisch – mit Termin, Link und allen Infos."))
                        .padding(.top, 40)
                }
                ForEach(Interviews.Group.allCases) { group in
                    let items = entries.filter { $0.group == group && $0.id != upcoming.first?.id }
                    if !items.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(spacing: 6) {
                                Circle().fill(color(group)).frame(width: 9, height: 9)
                                Text(group.rawValue).font(.headline)
                                Text("\(items.count)").font(.caption.weight(.semibold))
                                    .padding(.horizontal, 7).padding(.vertical, 1)
                                    .background(.quaternary, in: Capsule())
                            }
                            ForEach(items) { InterviewCard(entry: $0, now: now, prominent: false) }
                        }
                    }
                }
            }
            .padding(20)
            .frame(maxWidth: 900, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
        .navigationTitle("Colloqui")
        .onReceive(tick) { now = $0 }
    }

    private func color(_ g: Interviews.Group) -> Color {
        switch g {
        case .today: .red
        case .tomorrow: .orange
        case .week: .blue
        case .later: .teal
        case .missingDate: .yellow
        case .past: .gray
        }
    }

    private func summary(_ entries: [Interviews.Entry], upcoming: [Interviews.Entry]) -> some View {
        let week = entries.filter { [.today, .tomorrow, .week].contains($0.group) }.count
        let missing = entries.filter { $0.group == .missingDate }.count
        let past = entries.filter { $0.group == .past }.count
        return HStack(spacing: 12) {
            tile("\(upcoming.count)", "anstehend", "calendar", .blue)
            tile("\(week)", "in 7 Tagen", "clock.badge", .orange)
            tile("\(missing)", "Termin fehlt", "calendar.badge.exclamationmark", missing > 0 ? .yellow : .secondary)
            tile("\(past)", "warten auf Antwort", "hourglass", .secondary)
        }
    }

    private func tile(_ value: String, _ label: String, _ icon: String, _ tint: Color) -> some View {
        HStack(spacing: 10) {
            Image(systemName: icon).font(.title2).foregroundStyle(tint).frame(width: 30)
            VStack(alignment: .leading, spacing: 0) {
                Text(value).font(.title.weight(.bold)).monospacedDigit()
                Text(label).font(.caption).foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
        }
        .padding(12)
        .frame(maxWidth: .infinity)
        .background(.background.secondary, in: RoundedRectangle(cornerRadius: 12))
    }

    private func hero(_ entry: Interviews.Entry) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Label("Nächstes Gespräch", systemImage: "star.fill")
                .font(.caption.weight(.semibold)).foregroundStyle(.orange).textCase(.uppercase)
            InterviewCard(entry: entry, now: now, prominent: true)
        }
    }
}

private struct InterviewCard: View {
    @Environment(AppModel.self) private var model
    let entry: Interviews.Entry
    let now: Date
    let prominent: Bool
    @State private var history: [HistoryEvent]?
    @State private var showAllNotes = false

    var body: some View {
        let job = model.job(entry.id) ?? entry.job
        let selected = model.selectedJobID == job.id
        HStack(alignment: .top, spacing: 14) {
            dateBadge
            VStack(alignment: .leading, spacing: 7) {
                header(job)
                facts(job)
                links(job)
                if !job.notes.isNilOrEmpty { notesBlock(job) }
                if prominent { mailHistory }
                actions(job)
            }
        }
        .padding(prominent ? 16 : 12)
        .background(.background.secondary, in: RoundedRectangle(cornerRadius: 14))
        .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(selected ? Color.accentColor : (prominent ? Color.orange.opacity(0.6) : .clear), lineWidth: selected ? 2 : 1.5))
        .contentShape(Rectangle())
        .onTapGesture { model.selectedJobID = job.id }
        .task(id: job.id) { if prominent { history = await model.history(id: job.id) } }
    }

    private var dateBadge: some View {
        VStack(spacing: 2) {
            if let d = entry.date {
                Text(Interviews.weekday(d).prefix(3).uppercased()).font(.caption2.weight(.bold)).foregroundStyle(.white)
                    .frame(maxWidth: .infinity).padding(.vertical, 2).background(badgeColor, in: UnevenRoundedRectangle(topLeadingRadius: 8, topTrailingRadius: 8))
                Text("\(Tracker.calendar.component(.day, from: d))").font(.system(size: prominent ? 30 : 24, weight: .bold)).monospacedDigit()
                Text(monthShort(d)).font(.caption2).foregroundStyle(.secondary)
                Text(String(format: "%02d:%02d", Tracker.calendar.component(.hour, from: d), Tracker.calendar.component(.minute, from: d)))
                    .font(.caption.weight(.semibold)).monospacedDigit().padding(.bottom, 4)
            } else {
                Image(systemName: "calendar.badge.exclamationmark").font(.title).foregroundStyle(.yellow).padding(.vertical, 14)
            }
        }
        .frame(width: prominent ? 74 : 62)
        .background(.background, in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(.quaternary))
    }

    private var badgeColor: Color {
        switch entry.group { case .today: .red; case .tomorrow: .orange; case .past: .gray; default: .blue }
    }

    private func monthShort(_ d: Date) -> String {
        ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"][Tracker.calendar.component(.month, from: d) - 1]
    }

    private func header(_ job: JobSummary) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .firstTextBaseline) {
                Text(job.company ?? "–").font(prominent ? .title3.weight(.bold) : .headline).lineLimit(1)
                if let d = entry.date {
                    Text(Interviews.countdown(d, now: now))
                        .font(.caption.weight(.semibold))
                        .padding(.horizontal, 8).padding(.vertical, 2)
                        .background(badgeColor.opacity(0.18), in: Capsule())
                        .foregroundStyle(badgeColor)
                } else {
                    Text("Termin eintragen").font(.caption.weight(.semibold)).padding(.horizontal, 8).padding(.vertical, 2)
                        .background(Color.yellow.opacity(0.25), in: Capsule())
                }
                Spacer()
                if job.score > 0 { ScoreBadge(score: job.score) }
            }
            Text(job.title == "(Stelle unbekannt)" ? "Stelle noch unbekannt – Anzeige ergänzen" : job.title)
                .font(.callout).foregroundStyle(.secondary).lineLimit(2)
        }
    }

    private func facts(_ job: JobSummary) -> some View {
        var items: [(String, String)] = []
        if let d = entry.date { items.append(("calendar", "\(Interviews.weekday(d)), \(Tracker.fmtDateTime(d)) Uhr")) }
        if let l = job.location, !l.isEmpty { items.append(("mappin.and.ellipse", l)) }
        if job.remote { items.append(("house", "Remote")) }
        if let lo = job.salaryMin, lo > 0 {
            let hi = job.salaryMax.flatMap { $0 > lo ? $0 : nil }
            items.append(("eurosign.circle", hi.map { "\(Int(lo / 1000))–\(Int($0 / 1000)) T€" } ?? "ab \(Int(lo / 1000)) T€"))
        }
        if let d = Tracker.daysSinceApplied(job) { items.append(("paperplane", "beworben vor \(d) Tagen")) }
        items.append(("tray", job.sourceLabel ?? job.source))
        let req = Tracker.openRequests(job)
        return VStack(alignment: .leading, spacing: 4) {
            FlowRow(items: items)
            if !req.isEmpty {
                Label("Noch nachzureichen: " + req.joined(separator: ", "), systemImage: "exclamationmark.triangle.fill")
                    .font(.caption.weight(.semibold)).foregroundStyle(.orange)
            }
        }
    }

    @ViewBuilder private func links(_ job: JobSummary) -> some View {
        let urls = Interviews.links(in: job.notes)
        if !urls.isEmpty {
            HStack(spacing: 8) {
                ForEach(Array(urls.prefix(3)), id: \.self) { url in
                    Link(destination: url) {
                        Label(Interviews.isMeetingLink(url) ? "Meeting beitreten" : (url.host ?? "Link"),
                              systemImage: Interviews.isMeetingLink(url) ? "video.fill" : "link")
                    }
                    .buttonStyle(.borderedProminent).controlSize(.small)
                    .tint(Interviews.isMeetingLink(url) ? .green : .blue)
                }
            }
        }
    }

    private static let linkPattern = try! NSRegularExpression(pattern: "https?://([^/\\s]+)[^\\s]*")

    /// "https://teams.microsoft.com/l/meetup-join/…" → "teams.microsoft.com/…" (the full link is the button above).
    private func shortenLinks(_ text: String) -> String {
        guard text.contains("http") else { return text }
        return Self.linkPattern.stringByReplacingMatches(in: text, range: NSRange(text.startIndex..., in: text), withTemplate: "$1/…")
    }

    private func notesBlock(_ job: JobSummary) -> some View {
        let lines = Interviews.infoLines(job.notes)
        let shown = (showAllNotes || prominent) ? lines : Array(lines.suffix(2))
        return VStack(alignment: .leading, spacing: 3) {
            ForEach(Array(shown.enumerated()), id: \.offset) { _, l in
                Text(shortenLinks(l)).font(.caption).foregroundStyle(.secondary).lineLimit(prominent ? 4 : 2)
            }
            if !prominent, lines.count > 2 {
                Button(showAllNotes ? "weniger" : "alle \(lines.count) Notizen") { showAllNotes.toggle() }
                    .buttonStyle(.link).font(.caption)
            }
        }
        .padding(8).frame(maxWidth: .infinity, alignment: .leading)
        .background(.background, in: RoundedRectangle(cornerRadius: 8))
    }

    @ViewBuilder private var mailHistory: some View {
        let events = (history ?? []).filter { $0.kind == "reply" || $0.kind == "status" || $0.kind == "sent" }.suffix(5)
        if !events.isEmpty {
            VStack(alignment: .leading, spacing: 3) {
                Text("Verlauf").font(.caption.weight(.semibold))
                ForEach(Array(events)) { e in
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(e.date.map { Tracker.fmtDay($0) } ?? "").font(.caption2).monospacedDigit().foregroundStyle(.secondary)
                        Text(e.label).font(.caption.weight(.medium))
                        if let d = e.detail, !d.isEmpty { Text(d).font(.caption2).foregroundStyle(.secondary).lineLimit(1) }
                    }
                }
            }
        }
    }

    private func actions(_ job: JobSummary) -> some View {
        HStack(spacing: 8) {
            Button { model.interviewSheetJobID = job.id } label: {
                Label(entry.date == nil ? "Termin eintragen" : "Termin ändern", systemImage: "calendar.badge.clock")
            }
            if entry.date != nil {
                Button { model.openInterviewInCalendar(job) } label: { Label("In Kalender", systemImage: "calendar.badge.plus") }
            }
            Button { model.noteSheetJobID = job.id } label: { Label("Notiz", systemImage: "note.text") }
            Button { model.selectedJobID = job.id } label: { Label("Details", systemImage: "sidebar.right") }
            Spacer()
            Menu {
                Button("Angebot erhalten") { model.setStatus(ids: [job.id], .angebot) }
                Button("Absage erhalten …") { model.reasonSheetJobIDs = [job.id] }
                Button("Zurück zu „Beworben“") { model.setStatus(ids: [job.id], .beworben) }
            } label: { Label("Ergebnis", systemImage: "flag.checkered") }
            .menuStyle(.borderlessButton).fixedSize()
        }
        .buttonStyle(.bordered).controlSize(.small)
    }
}

private extension Optional where Wrapped == String {
    var isNilOrEmpty: Bool { self?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true }
}

/// Small icon+text facts that wrap onto several lines.
private struct FlowRow: View {
    let items: [(String, String)]
    var body: some View {
        HStack(spacing: 12) {
            ForEach(Array(items.enumerated()), id: \.offset) { _, i in
                Label(i.1, systemImage: i.0).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
        }
    }
}
