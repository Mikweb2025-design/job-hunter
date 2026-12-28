"""Employer replies from the user's mailbox (read by the macOS app from Apple Mail, read-only).

For every reply the server
* classifies it (rule based, no AI): absage · einladung · unterlagen (documents requested) ·
  rueckfrage (questions / "Rücksprache": salary, start date, availability …) · eingang (automatic
  acknowledgement) · sonstiges,
* extracts what the employer asks for (Arbeitszeugnis, Notenübersicht, Gehaltsvorstellung …),
* matches it to an application (sender domain of the sent e-mail, company name, job title),
* appends a dated line to the job's notes and stores the reply (job_replies, unique Message-ID),
* moves the status forward where the mail is unambiguous (Absage → absage/absage_firma,
  Einladung → gespraech, any reply → at least beworben). A status the user changed after the
  mail was received is never touched.

Rückfrage/Rücksprache and requested documents count as a "Rückmeldung" in the tracker
(see jobhunter.tracker.has_response). Eingangsbestätigungen do not.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .models import JobPosting
from .db import Database, now_iso
from .dedup import dedup_key, _fold, normalize_company, normalize_title

KINDS = ("absage", "einladung", "unterlagen", "rueckfrage", "eingang", "sonstiges")
KIND_LABELS = {
    "absage": "Absage", "einladung": "Einladung zum Gespräch", "unterlagen": "Unterlagen angefordert",
    "rueckfrage": "Rückfrage / Rücksprache", "eingang": "Eingangsbestätigung", "sonstiges": "Sonstige Antwort",
    "gesendet": "Von dir gesendet",
}
KIND_ICONS = {"absage": "✖", "einladung": "📅", "unterlagen": "📎", "rueckfrage": "❓", "eingang": "📨",
              "sonstiges": "✉", "gesendet": "↗"}
# Kinds that are a real answer of the employer ("Rückmeldung").
RESPONSE_KINDS = ("absage", "einladung", "unterlagen", "rueckfrage")
# Kinds that need an action from the applicant.
ACTION_KINDS = ("unterlagen", "rueckfrage")

MAX_BODY = 20000


@dataclass
class ReplyItem:
    message_id: str
    sender: str
    subject: str
    body: str = ""
    received_at: str = ""
    direction: str = "in"     # "out" = a mail the user sent (Gesendet); `sender` then holds the recipient


@dataclass
class Classification:
    kind: str
    documents: list[str] = field(default_factory=list)   # papers to send (Zeugnisse, Zertifikate …)
    questions: list[str] = field(default_factory=list)   # information asked for (Gehalt, Eintritt …)
    deadline: str | None = None                           # "25.10.2026" when the mail names one

    @property
    def requested(self) -> list[str]:
        return self.documents + self.questions


# ---------------------------------------------------------------------------------------------
# Text preparation

_QUOTE_CUTS = [
    re.compile(r"\n\s*(?:Von|From)\s*:.{0,200}\n\s*(?:Gesendet|Sent|Datum|Date)\s*:", re.I | re.S),
    re.compile(r"\n\s*-{2,}\s*(?:Original|Ursprüngliche)[^\n]*", re.I),
    re.compile(r"\n[^\n]{0,40}\bAm\b[^\n]{3,120}\bschrieb\b[^\n]*:", re.I),
    re.compile(r"\n[^\n]{0,40}\bOn\b[^\n]{3,120}\bwrote\b[^\n]*:", re.I),
]


_RECOMMENDATION_CUTS = [
    re.compile(r"(?:das könnte dir auch gefallen|aber das ist kein grund zur sorge|"
               r"basierend auf deiner bewerbung haben wir ähnliche jobs|weitere jobs, die zu dir passen|"
               r"diese jobs könnten dich auch interessieren)", re.I),
]


def strip_quoted(body: str) -> str:
    """The employer's own text: cut the quoted earlier mails (our application / our answer)."""
    text = "\n" + re.sub(r"\r\n?|[\u2028\u2029\u0085]", "\n", (body or "")[:MAX_BODY])
    cut = len(text)
    for rx in _QUOTE_CUTS:
        m = rx.search(text)
        if m:
            cut = min(cut, m.start())
    for rx in _RECOMMENDATION_CUTS:
        m = rx.search(text[:cut])
        if m and m.start() > 20:
            cut = min(cut, m.start())
    lines = [ln for ln in text[:cut].split("\n") if not ln.lstrip().startswith(">")]
    return "\n".join(lines).strip()


def answers_our_mail(body: str) -> bool:
    """The employer replied to a mail of ours (quoted below): earlier requests were answered."""
    text = "\n" + re.sub(r"\r\n?|[\u2028\u2029\u0085]", "\n", (body or "")[:MAX_BODY])
    return any(rx.search(text) for rx in _QUOTE_CUTS)


def _sentences(text: str) -> list[str]:
    flat = re.sub(r"[ \t ]+", " ", text)
    flat = re.sub(r"\n\s*[-•*–]\s*", "; ", flat)          # list items stay in the sentence before
    parts = re.split(r"(?<=[.!?])\s+|\n{2,}", flat)
    return [p.strip() for p in parts if p.strip()]


# Sentences that only talk about a possibility ("falls …", "sollten wir …") never decide the kind.
_CONDITIONAL = re.compile(
    r"\b(falls|sofern|sollten?|solltest|sobald|im falle|wenn sie keine|wenn du keine|als absage zu werten|"
    r"keine rückmeldung (?:von uns )?erhalten|if you (?:have|do not|don't)|in case|abgelehnter bewerber|"
    r"nicht immer (?:eine )?persönliche)\b", re.I)

_ABSAGE = re.compile(
    r"(nicht (?:weiter |mehr )?(?:zu )?berücksichtig|nicht[^.]{0,100}berücksichtig|nicht in die engere auswahl|nicht für sie entschieden|"
    r"nicht für dich entschieden|für (?:eine|einen) andere[nr]? (?:kandidat|bewerber)|"
    r"mit anderen kandidat|anderen bewerber(?:innen|n)? entschieden|"
    r"(?:für|mit|an)\s+(?:andere[nr]?|eine[nr]?\s+anderen?)\s+(?:talente?|kandidat\w*|bewerber\w*)[^.]{0,160}entschieden|"
    r"(?:dir|ihnen|ihm|euch|uns)\s+(?:leider\s+|daher\s+)?absagen|"
    r"decided not to (?:move|proceed|continue|go) forward|not to move forward with (?:your )?(?:candidacy|application)|"
    r"keinen positiven bescheid|keine zusage|(?:als|einen) (?:potenziellen |möglichen )?kandidat(?:en|in)? (?:zu )?verlieren|nicht (?:weiter )?in betracht|nicht (?:mehr )?weiter berücksichtigen|"
    r"(?:müssen|muss) (?:wir|ich) (?:ihnen|dir|euch) leider mitteilen|leider (?:keine|nicht) (?:positive|gute) nachricht|"
    r"move forward with other|proceed with other candidates|(?:chosen|selected) (?:another|other) candidate|"
    r"not (?:able|in a position) to offer you|will not be (?:moving|proceeding)|regret to inform|"
    r"keine positivere? rückmeldung|nicht für die nächste runde|nicht anbieten können|keine erfreulicheren nachrichten|(?:ihre|deine|eine) absage|absage (?:erteilen|mitteilen)|nicht (?:optimal|ausreichend)[^.]{0,80}(?:passt|übereinstimmt|entspricht)|"
    r"leider (?:müssen|muss|können|kann) (?:wir|ich) (?:ihnen|dir|euch)? ?(?:mitteilen|heute mitteilen)|"
    r"(?:stelle|position|bewerbung)[^.]{0,120}nicht (?:in ?frage|infrage) komm|"
    r"nicht (?:weiter )?in die engere (?:auswahl|wahl) (?:zieh|komm)|"
    r"(?:bewerbung|kandidatur|bewerbungsprozess)[^.]{0,120}nicht weiter(?:zu)?\s*führ|"
    r"(?:bewerbung|kandidatur)[^.]{0,100}nicht weiter verfolg|"
    r"(?:stelle|position)[^.]{0,140}(?:an (?:eine|einen|andere)[^.]{0,80})?vergeben|"
    r"(?:stelle|position) (?:wurde |ist )?(?:bereits )?(?:besetzt|vergeben)|"
    r"unfortunately,? (?:we|i) (?:have|had|must|will|are|cannot|can not|decided)|not (?:be )?(?:moving|proceed)|decided to (?:move|proceed) with other|not been successful)",
    re.I)

_EINLADUNG = re.compile(
    r"(zu einem (?:ersten |zweiten |2\. |persönlichen |kurzen )?(?:vorstellungs|kennenlern|video|telefon)?(?:gespräch|interview|telefonat)|"
    r"(?:gespräch|interview|telefonat)[^.]{0,40}einladen|einladen[^.]{0,60}(?:gespräch|interview)|"
    r"kennen ?lernen|terminvorschl|telefoninterview|vorstellungsgespräch|ihr(?:en)? termin am|"
    r"dein(?:en)? termin|neuer termin|terminverschiebung|kalendereinladung|meet\.google\.com|teams\.microsoft\.com|"
    r"zoom\.us/|hast du [^.?]{0,40}zeit\?|haben sie [^.?]{0,40}zeit\?|ich rufe (?:dich|sie) an|"
    r"invite you to (?:an )?interview|schedule (?:a|an) (?:call|interview)|erstgespräch|teamscall|"
    r"(?:^|\n)(?:aktualisierte |neue )?einladung(?: mit hinweis aktualisiert)?:|(?:^|\n)(?:updated )?invitation:|"
    r"bestätigt: [^.\n]{0,60}(?:gespräch|interview|kennenlern|call))",
    re.I)

_EINGANG = re.compile(
    r"(eingangsbestätigung|bestätigen (?:wir )?(?:hiermit )?den eingang|ihre bewerbung (?:ist )?(?:bei uns )?eingegangen|"
    r"deine bewerbung (?:ist )?(?:bei uns )?eingegangen|haben (?:ihre|deine) bewerbung erhalten|"
    r"(?:ihre|deine) (?:unterlagen|mail) (?:haben wir erhalten|ist eingegangen)|automatische antwort|automatic reply|"
    r"(?:wir haben|haben)\s+(?:deine|ihre)\s+bewerbung\b[^.]{0,120}erhalten|eingang (?:deiner|ihrer) bewerbung|"
    r"automatisierte eingangsbestätigung|etwas (?:zeit|geduld)|um (?:etwas |noch )?(?:ein )?(?:klein )?(?:wenig )?geduld|"
    r"(?:melden|setzen) uns (?:so bald|schnellstmöglich|baldmöglichst|zeitnah)|received your application|"
    r"thank you for (?:your )?(?:submitting|application)|vielen dank für (?:deine|ihre|dein|ihr) (?:bewerbung|interesse)|"
    r"(?:prüfen|sichten) (?:deine|ihre) unterlagen|bewerbungsdaten (?:nun )?im)",
    re.I)

# A request addressed to the applicant.
_REQUEST = re.compile(
    r"(rückfrage|(?:wollte|möchte) ich (?:dich|sie|ihnen)[^.?]{0,20} fragen|benötigen (?:wir )?(?:noch|außerdem|zusätzlich)?|bitten? (?:wir |ich )?(?:sie|dich|euch)|bitte (?:sende|schick|reich|teil|nenn|lass)|"
    r"noch folgende|zukommen lassen|nachreich|nachzureichen|nachreichung|zu vervollständigen|vervollständigen sie|"
    r"können sie uns|kannst du uns|könnten sie uns|könntest du uns|teilen sie uns|teile uns|nennen sie uns|"
    r"würde uns interessieren|möchten wir (?:gern|gerne)? ?wissen|(?:zwei|einige|ein paar|noch) fragen|"
    r"ich (?:sie|dich|euch) (?:herzlich )?bitten|würde ich (?:sie|dich|euch) (?:herzlich )?bitten|"
    r"bitte (?:um|noch)|wäre(?:n)? (?:wir )?dankbar|please (?:send|provide|share))",
    re.I)

_DOCS = [
    ("Arbeitszeugnisse", r"arbeitszeugnis|dienstzeugnis|zwischenzeugnis|referenzschreiben|work reference"),
    ("Abschlusszeugnis", r"(?<!schul)abschlusszeugnis|ausbildungszeugnis|abschluss- und|berufsabschlusszeugnis|"
                         r"diplom|bachelorzeugnis|masterzeugnis|ihk-?zeugnis|gesellenbrief|degree certificate"),
    ("Schulzeugnis", r"schulabschlusszeugnis|schulzeugnis|abiturzeugnis|realschulzeugnis"),
    ("Notenübersicht", r"notenübersicht|notenspiegel|transcript"),
    ("Praktikumszeugnis", r"praktikumszeugnis"),
    ("Zertifikate / Weiterbildungsnachweise", r"zertifikat|weiterbildungsnachweis|fortbildungsnachweis|certificat"),
    ("Sprachnachweis", r"sprachzertifikat|sprachnachweis|language certificate"),
    ("Lebenslauf", r"lebenslauf|\bcv\b|curriculum vitae|resume"),
    ("Anschreiben", r"anschreiben|motivationsschreiben|cover letter"),
    ("Führungszeugnis", r"führungszeugnis"),
    ("Arbeitserlaubnis", r"arbeitserlaubnis|aufenthaltstitel|work permit"),
]
_QUESTIONS = [
    ("Gehaltsvorstellung", r"gehaltsvorstellung|gehaltswunsch|jahresbruttogehalt|bruttojahresgehalt|gehalt|"
                           r"verdienen möcht|salary"),
    ("Eintrittstermin / Verfügbarkeit", r"eintrittstermin|eintrittsdatum|frühestmöglich|verfügbarkeit|"
                                         r"anfangen könnt|starttermin|start ?termin|kündigungsfrist|notice period|start date"),
    ("Führerschein", r"führerschein|fahrpraxis|driving licen"),
    ("Berufsabschluss", r"welchen (?:berufs)?abschluss|berufsabschluss haben"),
    ("Terminvorschläge", r"terminvorschläge|termine vorschlagen|wann passt es|wann (?:hast du|haben sie) zeit"),
    ("Datenschutz-Zustimmung", r"zustimmung zu unserer datenschutz|datenschutzerklärung (?:einzusehen und )?(?:anzunehmen|zustimm)|"
                               r"ich habe die datenschutzerklärung zur kenntnis"),
    ("Profil bestätigen", r"vervollständigen sie ihre bewerbung|bewerbungsprofil bestätigen"),
]
_DOCS_RX = [(n, re.compile(p, re.I)) for n, p in _DOCS]
_Q_RX = [(n, re.compile(p, re.I)) for n, p in _QUESTIONS]
_DEADLINE = re.compile(r"\bbis (?:spätestens |zum )?(\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2}))", re.I)
# Questions that are only offers to ask ("Hast du weitere Fragen?").
_FAQ = re.compile(r"(fragen|mehr erfahren|passwort|questions|talentpool|talent community|datenschutz)", re.I)
# Strong requests: even an automatic acknowledgement that contains one is a real request.
_STRONG = re.compile(r"(rückfrage|(?:wollte|möchte) ich (?:dich|sie|ihnen)[^.?]{0,20} fragen|benötigen|noch folgende|zukommen lassen|nachreich|nachzureichen|zu vervollständigen|"
                     r"können sie uns|kannst du uns|könnten sie uns|könntest du uns|teilen sie uns|teile uns|"
                     r"würde uns interessieren|fragen:|please (?:send|provide))", re.I)
# "Questions" that are only portal/admin steps, not an answer of the employer.
ADMIN_QUESTIONS = {"Datenschutz-Zustimmung", "Profil bestätigen"}


def classify(subject: str, body: str) -> Classification:
    """Rule based. Priority: absage > einladung > unterlagen > rueckfrage > eingang > sonstiges."""
    own = strip_quoted(body)
    sents = _sentences(f"{subject or ''}.\n\n{own}")
    firm = [s for s in sents if not _CONDITIONAL.search(s)]
    firm_text = " \n".join(firm)

    docs: list[str] = []
    questions: list[str] = []
    deadline = None
    asking = False
    for s in firm:
        i = sents.index(s)
        req = bool(_REQUEST.search(s))
        q = s.endswith("?") and not _FAQ.search(s)
        if not (req or q):
            continue
        follow = []
        if req:  # a request often introduces a list ("noch folgende Unterlagen: …")
            for nxt in sents[i + 1:i + 8]:  # incl. "…, sofern vorhanden" list items
                if re.search(r"(grüße|grüßen|freue|freuen uns|vielen dank|regards)", nxt, re.I):
                    break
                follow.append(nxt)
        scope = " ".join([s, *follow])
        found_any = False
        for name, rx in _DOCS_RX:
            if rx.search(scope) and name not in docs:
                docs.append(name)
                found_any = True
        if not docs and re.search(r"\b(?:genannten |fehlenden |folgenden |ihre[n]? )?unterlagen\b", scope, re.I):
            docs.append("Unterlagen")
            found_any = True
        for name, rx in _Q_RX:
            if rx.search(scope) and name not in questions:
                questions.append(name)
                found_any = True
        asking = asking or q or found_any or bool(req and _STRONG.search(s))
        m = _DEADLINE.search(scope)
        if m and not deadline:
            deadline = m.group(1)
    if "Schulzeugnis" in docs and "Abschlusszeugnis" in docs and not re.search(
            r"(?<!schul)abschlusszeugnis|ausbildungszeugnis", firm_text, re.I):
        docs.remove("Abschlusszeugnis")

    if _ABSAGE.search(firm_text):
        kind = "absage"
    elif _EINLADUNG.search(firm_text):
        kind = "einladung"
    elif _EINGANG.search(firm_text) and not _STRONG.search(firm_text):
        kind = "eingang"   # automatic acknowledgement that only mentions documents/possibilities
    elif docs:
        kind = "unterlagen"
    elif questions and set(questions) <= ADMIN_QUESTIONS:
        kind = "sonstiges"
    elif asking and (questions or not _EINGANG.search(firm_text) or _STRONG.search(firm_text)):
        kind = "rueckfrage"
    elif _EINGANG.search(firm_text):
        kind = "eingang"
    else:
        kind = "sonstiges"
    if kind in ("absage", "eingang"):
        docs, questions, deadline = [], [], None
    return Classification(kind, docs, questions, deadline)


# ---------------------------------------------------------------------------------------------
# Matching a reply to an application

# Applicant-tracking / mail services: their domain says nothing about the employer.
UNKNOWN_TITLE = "(Stelle unbekannt)"

ATS_DOMAINS = (
    "personio.de", "personio.com", "softgarden", "join.com", "onlyfy.jobs", "successfactors", "icims",
    "hrworks", "workday", "greenhouse", "lever.co", "recruitee", "smartrecruiters", "bamboohr", "d.vinci",
    "dvinci", "rexx", "umantis", "concludis", "jobbase", "talention", "teamtailor", "ashbyhq", "breezy",
    "instaffo.com",
    "gmail.com", "googlemail.com", "outlook.", "hotmail.", "gmx.", "web.de", "t-online.de", "yahoo.",
)
_GENERIC_TOKENS = {
    "bewerbung", "bewerbungen", "karriere", "career", "careers", "jobs", "job", "recruiting", "personal",
    "people", "team", "hr", "talent", "the", "und", "and", "fur", "der", "die", "das", "von", "mit", "it",
    "service", "services", "solutions", "systems", "group", "gruppe", "berlin", "digital", "consulting",
    "software", "technologies", "technology", "informationssysteme", "information", "gesellschaft",
    "wir", "haben", "bei", "zur", "zum", "gemeinde", "stadt", "amt", "verband", "ihre", "deine", "gespeichert", "stelle", "mitarbeiter", "support", "engineer", "mail", "stiftung", "noreply", "reply", "info", "notifications", "communication", "news", "office",
}


def _addr(sender: str) -> str:
    m = re.search(r"<([^>]+)>", sender or "")
    return (m.group(1) if m else (sender or "")).strip().lower()


def _domain(addr: str) -> str:
    return addr.rsplit("@", 1)[-1].lower() if "@" in addr else ""


def _core(domain: str) -> str:
    """career.datagroup.de → datagroup; m.personio.de → '' (ATS)."""
    if not domain or any(a in domain for a in ATS_DOMAINS):
        return ""
    parts = domain.split(".")
    return parts[-2] if len(parts) >= 2 else parts[0]


def _tokens(company: str) -> list[str]:
    return [t for t in normalize_company(company).split() if len(t) >= 3 and t not in _GENERIC_TOKENS]


def _folded(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9+#]+", " ", _fold(text or "")) + " "


def candidate_jobs(db: Database) -> list[dict]:
    """Jobs an employer can answer: applied (status or date), with a real e-mail sent, or marked
    "interessant" (applied on a portal but not marked yet – an Eingangsbestätigung then sets "beworben")."""
    sent_ids = {r["job_id"] for r in db.sent_log(limit=100000, include_dry_run=False)}
    out = []
    for j in db.list_jobs(limit=100000):
        if j.get("close_reason") == "duplikat":
            continue
        if j["status"] in ("interessant", "beworben", "gespraech", "angebot", "absage") or j.get("applied_date") or j["id"] in sent_ids:
            out.append(j)
    return out


def match_job(db: Database, it: ReplyItem, jobs: list[dict] | None = None,
              sent_domains: dict[int, set[str]] | None = None, sent: bool = False) -> dict | None:
    jobs = candidate_jobs(db) if jobs is None else jobs
    if sent_domains is None:
        sent_domains = {}
        for r in db.sent_log(limit=100000, include_dry_run=False):
            sent_domains.setdefault(r["job_id"], set()).add(_domain(r["to_addr"]))
    addr = _addr(it.sender)
    dom = _domain(addr)
    core = _core(dom)
    display = (it.sender or "").split("<")[0]
    head = _folded(f"{display} {addr.replace('.', ' ').replace('@', ' ').replace('-', ' ').replace('+', ' ')} {it.subject}")
    # A sent application is a full cover letter: words like "Root-Cause" or "Collaboration" would
    # match unrelated employers, so sent mails are matched by recipient domain/company and subject only.
    text = _folded(it.subject if sent else f"{it.subject}\n{strip_quoted(it.body)[:4000]}")

    best, best_score = None, 0
    for j in jobs:
        score = 0
        doms = set(sent_domains.get(j["id"], set()))
        if j.get("apply_email"):
            doms.add(_domain(j["apply_email"]))
        if dom and core and (dom in doms or any(d.endswith("." + dom) or dom.endswith("." + d) for d in doms if d)):
            score += 100
        company = j.get("company") or ""
        if re.search(r"\b(bewerbung|gespeichert|wir haben|bewerben sie)\b", company, re.I):
            continue
        toks = _tokens(company)
        company_hit = score >= 100
        if toks:
            # The first distinctive token is the brand ("DACHSER System" → dachser): a hit on a
            # secondary word ("system", "school") alone says nothing about the employer.
            brand = toks[0]
            if core and (core in toks or core.split("-")[0] == brand):
                score += 70
                company_hit = True
            if not sent and f" {brand} " in head:
                score += 60 + 5 * sum(1 for t in toks if f" {t} " in head)
                company_hit = True
            elif not sent and f" {brand} " in text:
                score += 40
                company_hit = True
        if not company_hit:
            continue    # a matching title alone is never enough: many employers post the same title
        title = normalize_title(j.get("title") or "")
        # job titles like "Acme GmbH: Support Engineer" (some sources prefix the company)
        title = title.split("  ")[0]
        if title and len(title) >= 8:
            if f" {title} " in text:
                score += 55
            else:
                words = [w for w in title.split() if len(w) >= 4]
                if words and sum(1 for w in words if f" {w} " in text) >= max(2, int(0.8 * len(words))):
                    score += 30
        if score > best_score or (score == best_score and best is not None and score > 0
                                  and (j.get("applied_date") or "") > (best.get("applied_date") or "")):
            best, best_score = j, score
    return best if best_score >= 55 else None


# ---------------------------------------------------------------------------------------------
# Recording

def _received(it: ReplyItem) -> str:
    try:
        d = datetime.fromisoformat((it.received_at or "").replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except ValueError:
        return now_iso()


def _fmt(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%d.%m.%Y")
    except ValueError:
        return iso[:10]


_MEETING_URL = re.compile(r"https?://(?:meet\.|[^\s<>\"')\]]*(?:teams\.microsoft\.com|teams\.live\.com|zoom\.us|meet\.google\.com|"
                          r"webex\.com|whereby\.com|gotomeeting|cronofy\.com|calendly\.com|bookings\.microsoft|"
                          r"outlook\.office365\.com/owa/calendar|booking\.))[^\s<>\"')\]]*", re.I)


def meeting_link(body: str) -> str | None:
    """First video-call / booking link of an invitation (Teams, Zoom, Meet, Cronofy, Calendly …)."""
    m = _MEETING_URL.search(strip_quoted(body))
    return m.group(0).rstrip(".,;") if m else None


def note_line(c: Classification, subject: str, received: str) -> str:
    line = f"{KIND_ICONS[c.kind]} {_fmt(received)} {KIND_LABELS[c.kind]}"
    if c.documents:
        line += " – Unterlagen: " + ", ".join(c.documents)
    if c.questions:
        line += (" – Fragen: " if c.kind != "unterlagen" or c.documents else " – ") + ", ".join(c.questions)
    if c.deadline:
        line += f" (bis {c.deadline})"
    subj = re.sub(r"\s+", " ", subject or "").strip()
    if subj:
        line += f" · Mail „{subj[:90]}“"
    return line


# Status moves a reply may cause (from → to). Never backwards, never touches "angebot".
_STATUS_MOVES = {
    "absage": {"neu": "absage", "interessant": "absage", "beworben": "absage", "gespraech": "absage", "zu_weit": "absage"},
    "einladung": {"neu": "gespraech", "interessant": "gespraech", "beworben": "gespraech", "zu_weit": "gespraech"},
}
_TO_APPLIED = {"neu", "interessant", "zu_weit"}


def receipt_identity(it: ReplyItem) -> tuple[str, str] | None:
    """Extract a title and employer only from an explicit acknowledgement."""
    body = " ".join(strip_quoted(it.body).split())
    de = re.search(r"(?:danke dir|vielen dank) für (?:deine|ihre) bewerbung als (.{2,180}?) bei ([^.!?]{2,100})[.!?]", body, re.I)
    if de:
        return de.group(1).strip(), de.group(2).strip()
    en = re.search(r"thank you for applying for (.{2,180}?) and your interest in contributing to the mission of ([^.!?]{2,100})[.!?]", body, re.I)
    contact = re.fullmatch(r"(?:Deine|Ihre) Kontaktaufnahme bei (.{2,100})", it.subject, re.I)
    role = re.search(r"Interesse an der Position als (.{2,180}?) für unseren Standort", body, re.I)
    if contact and role and re.search(r"wir melden uns|erste[n]? Schritte", body, re.I):
        return role[1].strip(), contact[1].strip()
    if en and re.search(r"received your application|application has been successfully submitted", it.subject + " " + body, re.I):
        return en.group(1).strip(), en.group(2).strip()
    return None


# Generic acknowledgements from any portal / ATS (DE · EN · IT): title and employer are taken from
# the text; the employer falls back to the sender's display name ("Enpal Hiring Team" → "Enpal").
_RECEIPT_CUE = re.compile(
    r"(thank(?:s| you) for (?:your )?appl|thanks for applying|vielen dank für (?:deine|ihre|dein|ihr) bewerbung|"
    r"danke (?:dir )?für (?:deine|ihre) bewerbung|bewerbung (?:ist )?(?:bei uns )?(?:erfolgreich )?(?:eingegangen|eingetroffen|erhalten|angekommen|abgeschlossen)|"
    r"(?:deine|ihre) bewerbung (?:erfolgreich )?erhalten|erfolgreich erhalten|received your application|"
    r"wir bedanken uns (?:für|über) (?:deine|ihre) (?:bewerbung|bewerbungsunterlagen|übersendung|zusendung)|"
    r"bedanken uns (?:für|über) (?:die )?(?:übersendung|zusendung) (?:deiner|ihrer) bewerbungsunterlagen|"
    r"bestätigen (?:wir |dir |ihnen )?(?:hiermit )?den eingang (?:deiner |ihrer )?bewerbung|"
    r"eingang (?:deiner |ihrer )?bewerbung|"
    r"(?:deine|ihre) bewerbung für die position bei .{1,100} erhalten|"
    r"freuen uns, dass du dich .{0,80}beworben hast|dich bei uns zu bewerben|erfolgreich beworben|"
    r"update zu (?:deiner|ihrer) bewerbung|(?:deine|ihre) bewerbung (?:bei|als)\b|"
    r"application (?:was |has been )?(?:successfully )?(?:received|submitted|sent)|eingangsbestätigung|"
    r"grazie per (?:aver )?(?:la tua |la sua )?candidatura|candidatura (?:ricevuta|inviata))", re.I)
_TITLE_PATTERNS = [
    r"(?:stelle|position) als (.{2,160}?) bei (?:der |dem |uns |der firma )?([^.!?\n]{2,80}?) (?:beworben|erhalten|gesendet)",
    r"thank(?:s| you) for applying (?:for|to) (?:the |our )?(?:position of |role of |position |role )?(.{2,160}?) (?:at|with|@) ([^.!?,\n]{2,80})[.!?,]",
    r"(?:deine|ihre) bewerbung (?:auf|für) (?:die |den |das )?(?:stelle |position |stelle als )?(.{2,160}?) bei ([^.!?\n]{2,80})[.!?]",
    r"your application (?:for|to) (?:the )?(?:position of |role of )?(.{2,160}?) (?:at|with) ([^.!?,\n]{2,80})[.!?,]",
    r"candidatura (?:per|al ruolo di|come) (.{2,160}?) (?:presso|da|in) ([^.!?,\n]{2,80})[.!?,]",
]
_TITLE_ONLY = [
    r"(?:bewerbung|application|candidatura) (?:als|as|for the position of|for the role of|per il ruolo di) (.{2,140}?)(?:\.|!|\?| bei | at | with |,| – | - | l |\n|$)",
    r"(?:stelle|position|role) (?:als|of) (.{2,140}?)(?: beworben|\.|!|\?|,| bei | at |\n|$)",
    r"thank(?:s| you) for applying (?:for|to) (?:the |our )?(?:position of |role of )?(.{2,140}?)(?: at |!|\.|,|\n|$)",
]
_SENDER_NOISE = re.compile(
    r"\b(hiring ?team|recruiting(?: team)?|recruitment(?: team)?|karriere(?:team)?|careers?|talent(?: acquisition)?|"
    r"personal(?:abteilung)?|hr|human resources|bewerbung(?:en)?|jobs?|team|no-?reply|noreply|notifications?|"
    r"people(?: (?:&|and) culture)?|ats|mailer)\b", re.I)


_TALENT_SUBJECT = re.compile(r"(?:willkommen bei|passwort erstellen|bleib immer auf dem laufenden|stay in touch|welcome to)", re.I)


_PERSON = re.compile(r"[A-ZÄÖÜ][a-zäöüß]+(?:[- ][A-ZÄÖÜ][a-zäöüß]+){1,2}")
_LOCAL_NOISE = {"jobs", "job", "karriere", "career", "careers", "recruiting", "hr", "bewerbung", "bewerbungen",
                "noreply", "no", "reply", "candidate", "talent", "team", "mail", "mailbox", "info"}


def _company_from_local(sender: str, display: str) -> str:
    """ATS sender addresses carry the employer: openproject-gmbh-jobs@m.personio.de → Openproject GmbH,
    hannes.memberspotgmbh@recruitee-mailbox.com → Memberspot GmbH."""
    local = _addr(sender).split("@", 1)[0]
    names = {w.lower() for w in re.split(r"\W+", display) if w}
    parts = [p for p in re.split(r"[.\-_+]", local) if p and p.lower() not in _LOCAL_NOISE
             and p.lower() not in names and not re.search(r"\d", p) and len(p) >= 3]
    if not parts:
        return ""
    words = []
    for p in parts:
        m = re.fullmatch(r"([a-z]{3,})(gmbh|ag|se|kg)", p, re.I)
        words += [m.group(1).capitalize(), m.group(2).upper() if m.group(2).lower() != "gmbh" else "GmbH"] if m else \
                 (["GmbH"] if p.lower() == "gmbh" else [p.capitalize()])
    return " ".join(words)


def _company_from_sender(sender: str) -> str:
    name = re.sub(r"<[^>]*>", "", sender or "").replace('"', "").strip()
    dom = _domain(_addr(sender))
    if _PERSON.fullmatch(name) and dom and any(a in dom for a in ATS_DOMAINS):
        from_local = _company_from_local(sender, name)
        if from_local:
            return from_local[:100]
    if " - " in name:       # "Elvira Sinani - Aira" → company after the dash
        name = name.split(" - ")[-1]
    name = _SENDER_NOISE.sub(" ", name)
    name = re.sub(r"\s+", " ", name).strip(" -–|·")
    if not name or "@" in name:
        d = _core(_domain(_addr(sender)))
        name = d.capitalize() if d else ""
    return name[:100]


def _clean_title(t: str) -> str:
    t = re.sub(r"^(?:the|die|den|das|eine?|der)\s+", "", t.strip(), flags=re.I)
    return t.strip(" \t\"'“”„-–|").rstrip(".,;:")[:160]


def _subject_identity(subject: str) -> tuple[str, str]:
    """Employer and role from the subject (only when the subject states them explicitly)."""
    s = re.sub(r"\s+", " ", subject or "").strip()
    s = re.sub(r"(?i)^(?:(?:aw|re|fwd|wg)|automatische antwort|automatic reply|eingangsbestätigung)\s*:\s*", "", s)
    company = title = ""
    # "50Hertz: Vielen Dank für Ihre Bewerbung | Operation Engineer Netzberechnung (w/m/d), 11370"
    m = re.match(r"^([^:|]{2,60}):\s*(.+)$", s)
    if m and re.search(r"(?i)\b(?:bewerbung|application|candidatura)\b", m.group(2)):
        company = m.group(1).strip(" -–|.,;:")
        rest = m.group(2)
        if "|" in rest:
            title = rest.split("|", 1)[1].strip(" -–|.,;:")
    if not company and not title:
        # "Deine Bewerbung bei BET Consulting GmbH als IT-Generalist (m/w/d)"
        # "Ihre Bewerbung bei Projektron über JOIN (Technische Kundenbetreuung)"
        # "Deine Bewerbung als IT-Support (w/m/d)" / "Deine Bewerbung / Your application"
        m = re.match(r"(?i)^(?:deine[rm]?|ihre[rm]?|your|dein|ihr)\s+(?:bewerbung|application)\b(.*)$", s)
        if m:
            rest = m.group(1).strip()
            if rest.startswith("/") or " / " in rest:
                rest = rest.split("/", 1)[0].strip()
            low = rest.lower()
            if low.startswith(("bei ", "at ")):
                rest = rest[3:].strip()
                parts = re.split(r"(?i)\s+als\s+", rest, maxsplit=1)
                head = parts[0].strip()
                if len(parts) == 2 and parts[1].strip():
                    title = title or parts[1].strip()
                if " über " in head:
                    head, tail = head.split(" über ", 1)
                    pm = re.search(r"\(([^()]{3,100})\)\s*$", tail)
                    if pm:
                        title = title or pm.group(1).strip()
                company = head.strip(" -–|.,;:")
            elif low.startswith(("über ", "via ")):
                pm = re.search(r"\(([^()]{3,100})\)\s*$", rest)
                if pm:
                    title = pm.group(1).strip()
                rest2 = re.sub(r"^(?:über|via)\s+\S+\s*", "", rest, flags=re.I).strip()
                if rest2:
                    title = title or rest2
            elif low.startswith("als "):
                title = rest[4:].strip()
            elif low.startswith("für "):
                pass
    if not company:
        m = re.match(r"(?i)^wir haben ihre bewerbung für die position bei (.+?) erhalten[.!]?$", s)
        if not m:
            m = re.match(r"(?i)^(?:eingang\s+|erinnerung:\s*)?deine[r]? bewerbung für die position bei (.+)$", s)
        if m:
            company = m.group(1).strip(" -–|.,;:")
    if title:
        title = re.sub(r",\s*\d{4,6}\s*$", "", title).strip()
        title = re.sub(r"(?i)^(?:deine|ihre|your)\s+", "", title).strip(" -–|.,;:")
    return company, title


_EMPLOYER_RX = re.compile(
    r"([A-ZÄÖÜ][\w&.-]*(?:\s+[A-Za-zÄÖÜäöü0-9&.-]+){0,5}?\s+"
    r"(?:GmbH|AG|SE|KG|e\.\s?V\.|Ltd\.?|Inc\.?))\s+"
    r"(?:hat|prüft|bewertet|freut|möchte|sucht|stellt|ist|bietet)")


def _body_employer(body: str) -> str:
    m = _EMPLOYER_RX.search(body or "")
    return m.group(1).strip() if m else ""


_PORTAL_SENDERS = {"instaffo", "stepstone", "linkedin", "indeed", "myjobboard", "onlyfy", "personio", "join"}


def _named_employer(it: ReplyItem) -> str:
    """Real employer explicitly named in the body of a portal notification (Instaffo, StepStone …)."""
    sender = _company_from_sender(it.sender)
    if not sender or sender.lower() in _PORTAL_SENDERS:
        return _body_employer(" ".join(strip_quoted(it.body).split()))
    return ""


def generic_receipt_identity(it: ReplyItem) -> tuple[str, str] | None:
    body = " ".join(strip_quoted(it.body).split())
    text = f"{it.subject}\n{body}"
    if not _RECEIPT_CUE.search(text):
        return None
    if re.match(r"(?:willkommen bei|passwort|bleib immer auf dem laufenden|newsletter)", it.subject, re.I):
        return None
    company = _company_from_sender(it.sender)
    core = _core(_domain(_addr(it.sender)))
    if core and company.lower() == core.lower():     # name came from the domain: prefer the spelling in the text
        m = re.search(r"\b" + r"\s?".join(re.escape(ch) for ch in core) + r"\b", body, re.I)
        if m and " " in m.group(0):
            company = m.group(0).strip()
    subject_company, subject_title = _subject_identity(it.subject)
    if subject_company:
        company = subject_company     # "Deine Bewerbung bei X" is authoritative, never a portal name
    # Job portals such as Instaffo/MyJobboard name the real employer in the body ("Peak ACE AG hat sich …").
    if not subject_company and (not company or company.lower() in _PORTAL_SENDERS):
        body_company = _body_employer(body)
        if body_company:
            company = body_company
    for pat in _TITLE_PATTERNS:
        m = re.search(pat, " ".join(body.split()), re.I)
        if m:
            return _clean_title(m.group(1)), (subject_company or company or m.group(2).strip())
    body_title = ""
    tm = re.search(r"(?:deine|ihre|deiner|ihrer)\s+bewerbung\s+als\s+(.{2,160}?)(?:\s+und\s+|\s*[.!?,]|$)", body, re.I)
    if tm:
        body_title = _clean_title(tm.group(1))
    if subject_title or body_title:
        title = subject_title or body_title
        if len(title) >= 3 and company:
            return _clean_title(title), company
    if not company:
        return None
    for src in (it.subject, " ".join(body.split())):
        for pat in _TITLE_ONLY:
            m = re.search(pat, src, re.I)
            if m and len(_clean_title(m.group(1))) >= 3:
                return _clean_title(m.group(1)), company
    return UNKNOWN_TITLE, company


_TITLE_STOP = {"m", "w", "d", "f", "in", "und", "der", "die", "das", "for", "the", "with", "and",
               "von", "als", "bei", "full", "time", "teilzeit", "vollzeit"}


def _company_matches(job_company: str, company: str) -> bool:
    nj, nw = normalize_company(job_company or ""), normalize_company(company or "")
    if not nj or not nw:
        return False
    return nj == nw or nj.startswith(nw + " ") or nw.startswith(nj + " ")


def _title_matches(job_title: str, title: str) -> int:
    if not title or title == UNKNOWN_TITLE:
        return 0
    nt, jt = normalize_title(title), normalize_title(job_title or "")
    if not nt or not jt:
        return 0
    if nt == jt:
        return 100
    if jt.startswith(nt + " ") or nt.startswith(jt + " "):
        return 80
    if nt in jt or jt in nt:
        return 70
    toks = [w for w in nt.split() if w not in _TITLE_STOP and len(w) >= 3]
    jtoks = {w for w in jt.split() if w not in _TITLE_STOP}
    if toks and all(w in jtoks for w in toks):
        return 65
    if len(toks) >= 2:
        overlap = sum(1 for w in toks if w in jtoks)
        if overlap / len(toks) >= 0.6:
            return 55
    return 0


def _job_rank(j: dict) -> tuple:
    applied = j["status"] in ("beworben", "gespraech", "absage", "angebot") or bool(j.get("applied_date"))
    return (1 if applied else 0, j.get("score") or 0, j.get("id") or 0)


def receipt_job(db: Database, identity: tuple[str, str], received: str) -> dict | None:
    title, company = identity
    jobs = [j for j in db.list_jobs(limit=100000)
            if j.get("close_reason") != "duplikat" and _company_matches(j.get("company") or "", company)]
    if jobs:
        scored = [(sc, j) for j in jobs if (sc := _title_matches(j.get("title") or "", title)) > 0]
        if scored:
            scored.sort(key=lambda p: (p[0], _job_rank(p[1])), reverse=True)
            return scored[0][1]
        # No title in the mail (or only a partial one): attach to the company's applied job when
        # unambiguous; otherwise fall back to a single posting of that company.
        applied = [j for j in jobs if _job_rank(j)[0]]
        if len(applied) == 1:
            return applied[0]
        if not title or title == UNKNOWN_TITLE:
            if len(jobs) == 1:
                return jobs[0]
            if applied:
                return sorted(applied, key=_job_rank, reverse=True)[0]
    if title and title != UNKNOWN_TITLE:
        pass
    job = JobPosting(source="bewerbungsbestaetigung", source_id="", title=title or UNKNOWN_TITLE, company=company)
    job_id = db.insert_job(job, 0, {}, confirmed_at=received)
    if not job_id:
        with db.conn() as conn:
            row = conn.execute("SELECT id FROM jobs WHERE dedup_key=?", (dedup_key(title or UNKNOWN_TITLE, company),)).fetchone()
        job_id = row["id"] if row else None
    return db.get_job(job_id) if job_id else None


# "deine Bewerbung als IT Consultant (m/w/d)": only with the gender marker, so that "Bewerbung als PDF" is no title.
_APPLIED_AS = re.compile(r"\b(?:bewerbung|application)\s+(?:als|as|for|für)\s+([^.!?:„“]{2,110}?"
                         r"\((?:[mwfdxgn]\s*[/|,*]\s*)+[mwfdxgn]\))", re.I)


def current_application(db: Database, it: ReplyItem, job: dict, received: str, kind: str) -> dict:
    """A later mail of an employer that had already rejected `job` belongs to a newer application there.

    The old application matches by company, so without this an invitation for the second one would stay
    hidden under "Absage". A role named in the mail decides (and is added if it is not tracked yet);
    without one, the latest open application at the same employer."""
    job = db.get_job(job["id"]) or job
    if job["status"] != "absage" or job.get("close_reason") != "absage_firma" \
            or received <= (job.get("status_updated_at") or ""):
        return job
    m = _APPLIED_AS.search(" ".join(f"{it.subject}\n{strip_quoted(it.body)}".split()))
    title = _clean_title(m.group(1)) if m else ""
    if title and _title_matches(job.get("title") or "", title):
        return job
    others = [j for j in candidate_jobs(db)
              if j["id"] != job["id"] and _company_matches(j.get("company") or "", job.get("company") or "")]
    if title:
        scored = [(sc, _job_rank(j), j) for j in others if (sc := _title_matches(j.get("title") or "", title))]
        if scored:
            return max(scored, key=lambda s: s[:2])[2]
        if kind in ("absage", "gesendet"):
            return job
        new = JobPosting(source="bewerbungsbestaetigung", source_id="", title=title, company=job["company"])
        new_id = db.insert_job(new, 0, {}, confirmed_at=received)
        return (db.get_job(new_id) if new_id else None) or job
    still_open = [j for j in others if j["status"] in ("beworben", "gespraech", "angebot")]
    return max(still_open, key=lambda j: (j.get("applied_date") or "", j["id"])) if still_open else job


_NEWSLETTER = re.compile(r"^(?:news|newsletter|marketing|mailing|promo|offers?|deals|info-?mail)\b|mailchimp|"
                         r"sendinblue|brevo|klaviyo", re.I)


def is_newsletter(sender: str) -> bool:
    """News/marketing mails (e.g. news@xing.com) are never an employer's answer."""
    addr = _addr(sender)
    return bool(_NEWSLETTER.search(addr.split("@", 1)[0]) or _NEWSLETTER.search(_domain(addr)))


# Subjects of real answers about an application (marketing mails like "80 % aller Jobs …" are not).
_APPLICATION_CONTEXT = re.compile(r"bewerb|application|candida|kennenlern|gespräch|interview|termin|einladung|"
                                  r"invitation|teamscall|call\b|absage|rückmeldung|unterlagen|position|stelle", re.I)

_LEGAL = re.compile(r"\b(?:GmbH|AG|SE|KG|e\.\s?V\.|gGmbH|Ltd\.?|Inc\.?|GbR|mbH|Group|Gruppe)\b")


def response_employer(it: ReplyItem) -> str:
    """Employer of a real answer (Einladung/Absage …) that matched no application:
    "DIS AG | Danny G." → DIS AG, "Wilken Software Group <karriere@wilken.de>" → Wilken Software Group,
    "Anja R. <karriere@netcom-cs.de>" → Netcom-cs (sender domain)."""
    subject_company, _ = _subject_identity(it.subject)
    if subject_company:
        return subject_company[:100]
    display = re.sub(r"<[^>]*>", "", it.sender or "").replace('"', "").strip()
    parts = [p.strip() for p in re.split(r"\s+[|–-]\s+|\s*\(via [^)]*\)", display) if p and p.strip()]
    for p in parts:
        if _LEGAL.search(p):
            return p[:100]
    named = _named_employer(it) or _body_employer(" ".join(strip_quoted(it.body).split()))
    if named:
        return named[:100]
    core = _core(_domain(_addr(it.sender)))
    if core:
        return core.capitalize()
    cleaned = _company_from_sender(it.sender)
    # a single remaining part without a person-like "First Last" shape is taken as company name
    if cleaned and not re.fullmatch(r"[A-ZÄÖÜ][a-zäöüß]+ [A-ZÄÖÜ][a-zäöüß]+", cleaned):
        return cleaned
    return ""


def employer_job(db: Database, it: ReplyItem, received: str) -> dict | None:
    """Job of an employer that answered (by company name/domain); creates "(Stelle unbekannt)" if none."""
    company = response_employer(it)
    if not company:
        return None
    _, title = _subject_identity(it.subject)
    core = _core(_domain(_addr(it.sender)))
    if core and not any(_company_matches(j.get("company") or "", company) for j in db.list_jobs(limit=100000)):
        # domain core may be the brand of a longer company name ("netcom-cs" → "Netcom Connected Services")
        brand = core.split("-")[0]
        for j in db.list_jobs(limit=100000):
            toks = _tokens(j.get("company") or "")
            if toks and toks[0] == brand and j.get("close_reason") != "duplikat":
                company = j["company"]
                break
    return receipt_job(db, (title or UNKNOWN_TITLE, company), received)


_MONTHS = {"januar": 1, "january": 1, "jan": 1, "februar": 2, "february": 2, "feb": 2, "märz": 3, "maerz": 3,
           "march": 3, "april": 4, "apr": 4, "mai": 5, "may": 5, "juni": 6, "june": 6, "juli": 7, "july": 7,
           "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9, "oktober": 10, "october": 10, "okt": 10,
           "oct": 10, "november": 11, "nov": 11, "dezember": 12, "december": 12, "dez": 12, "dec": 12}
_DATE_NUM = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})\b")
_DATE_TXT = re.compile(r"\b(\d{1,2})\.?\s+(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?\s+(\d{4})\b", re.I)
_TIME = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\s*(uhr|h\b|\(|-|–|bis|am\b|pm\b|$|\s)", re.I)


def interview_time(subject: str, body: str, received: str) -> str | None:
    """Appointment of a confirmed interview ("Datum: Montag, den 21.12.2026 Uhrzeit: 10:00",
    "Zeit Donnerstag, 7. Januar 2027 10:00 - 10:30") as local "YYYY-MM-DDTHH:MM"; None if unclear."""
    text = " ".join(f"{subject}\n{strip_quoted(body)}".split())
    try:
        rec = datetime.fromisoformat(received).date()
    except ValueError:
        rec = datetime.now().date()
    found = []
    for m in list(_DATE_NUM.finditer(text)) + list(_DATE_TXT.finditer(text)):
        try:
            d, mo, y = int(m.group(1)), m.group(2), int(m.group(3))
            mo = int(mo) if mo.isdigit() else _MONTHS[mo.lower()]
            y = y + 2000 if y < 100 else y
            day = datetime(y, mo, d).date()
        except (ValueError, KeyError):
            continue
        if not (rec <= day <= rec.replace(year=rec.year + 1)):
            continue
        tm = _TIME.search(text, m.end(), m.end() + 80)
        if tm:
            hour = int(tm.group(1))
            ampm = tm.group(3).lower()
            if ampm == "pm" and hour < 12:
                hour += 12
            elif ampm == "am" and hour == 12:
                hour = 0
            found.append((m.start(), f"{day.isoformat()}T{hour:02d}:{tm.group(2)}"))
    return sorted(found)[0][1] if found else None


_APPLY_SUBJECT = re.compile(r"bewerb|application|applying|candidatur|candidatura|kandidat", re.I)
_DOCS_SENT = re.compile(r"unterlagen|zeugnis|zertifikat|nachweis|attachment|anlage|anhang|documents", re.I)


def _record_sent(db: Database, it: ReplyItem, jobs: list[dict], sent_domains: dict, out: dict, kinds: Counter) -> None:
    """A mail the user sent (Apple Mail › Gesendet): the application itself or an answer to the employer.

    `it.sender` is the recipient. It lands in the timeline, a first application mail sets "beworben",
    and documents sent after a request clear the open "noch nachzureichen"."""
    mid = it.message_id.strip()
    received = _received(it)
    job = match_job(db, it, jobs, sent_domains, sent=True)
    if job is not None:
        job = current_application(db, it, job, received, "gesendet")
    kinds["gesendet"] += 1
    db.insert_reply(message_id=mid, job_id=job["id"] if job else None, received_at=received,
                    sender=(it.sender or "")[:300], subject=(it.subject or "")[:300], kind="gesendet",
                    documents="", deadline=None,
                    snippet=re.sub(r"\s+", " ", strip_quoted(it.body))[:600])
    if not job:
        out["unmatched"] += 1
        return
    out["matched"].append(job["id"])
    job = db.get_job(job["id"])
    fields: dict = {}
    notes = (job.get("notes") or "").rstrip()
    line = ""
    if job.get("docs_requested") and received > (job.get("reply_at") or "") \
            and (_DOCS_SENT.search(it.subject or "") or _DOCS_SENT.search(strip_quoted(it.body)[:1500])):
        fields["docs_requested"] = None
        line = f"↗ {_fmt(received)} Unterlagen gesendet · Mail „{(it.subject or '')[:80]}“"
    elif job["status"] == "gespraech":
        line = f"↗ {_fmt(received)} Gesendet: „{(it.subject or '')[:80]}“"
    if line and line not in notes:
        fields["notes"] = (notes + "\n" if notes else "") + line
    user_later = (job.get("status_updated_at") or "") > received
    if job["status"] == "neu" and not db.status_history(job["id"]):
        user_later = False      # never touched by the user: the timestamp is only the import time
    if job["status"] in _TO_APPLIED and not user_later and _APPLY_SUBJECT.search(it.subject or ""):
        fields.update(status="beworben", status_updated_at=received)
        out["status_changed"].append(job["id"])
    if (fields.get("status") or job["status"]) in ("beworben", "gespraech") and not job.get("applied_date"):
        fields["applied_date"] = received[:10]
    if fields:
        db.update_job(job["id"], history_source="gesendet", **fields)


def record_replies(db: Database, items: list[ReplyItem]) -> dict:
    out = {"received": len(items), "matched": [], "unmatched": 0, "duplicates": 0, "invalid": 0,
           "status_changed": [], "kinds": {}}
    jobs = candidate_jobs(db)
    sent_domains: dict[int, set[str]] = {}
    for r in db.sent_log(limit=100000, include_dry_run=False):
        sent_domains.setdefault(r["job_id"], set()).add(_domain(r["to_addr"]))
    items = sorted(items, key=lambda i: _received(i))
    sent_jobs: list[dict] | None = None
    kinds: Counter = Counter()
    for it in items:
        mid = (it.message_id or "").strip()
        if not mid or not (it.subject or it.body):
            out["invalid"] += 1
            continue
        if db.reply_exists(mid):
            out["duplicates"] += 1
            continue
        if (it.direction or "in") == "out":
            if sent_jobs is None:     # an application written by hand may still be "neu" in the tracker
                sent_jobs = [j for j in db.list_jobs(limit=100000) if j.get("close_reason") != "duplikat"]
            _record_sent(db, it, sent_jobs, sent_domains, out, kinds)
            continue
        c = classify(it.subject, it.body)
        received = _received(it)
        newsletter = is_newsletter(it.sender)
        if _TALENT_SUBJECT.match(it.subject or "") or newsletter:
            c.kind, c.documents, c.questions = "sonstiges", [], []
        elif c.kind == "rueckfrage" and not c.requested and generic_receipt_identity(it):
            c.kind = "eingang"      # "Was kommt als Nächstes?" in an acknowledgement is not a question to us
        identity = receipt_identity(it)
        if newsletter:
            job = None
        elif identity and c.kind in ("eingang", "sonstiges"):
            c.kind = "eingang"
            job = receipt_job(db, identity, received)
        elif _TALENT_SUBJECT.match(it.subject or ""):
            job = None
            c.kind = "sonstiges"
        elif re.fullmatch(r"(?:Dein|Ihr) Kontakt zur? (.+)", it.subject, re.I):
            employer = re.sub(r"^(?:Dein|Ihr) Kontakt zur? ", "", it.subject, flags=re.I)
            matches = [j for j in candidate_jobs(db) if normalize_company(j["company"]) == normalize_company(employer)]
            job = matches[0] if len(matches) == 1 else None
        elif company_only := re.fullmatch(r"Wir haben Ihre Bewerbung für die Position bei (.+?) erhalten[.!]?", it.subject, re.I):
            matches = [j for j in candidate_jobs(db) if normalize_company(j["company"]) == normalize_company(company_only[1])]
            job = matches[0] if len(matches) == 1 else None
        else:
            job = match_job(db, it, jobs, sent_domains)
            gen = generic_receipt_identity(it) if c.kind in ("absage", "einladung", "unterlagen", "eingang", "sonstiges") else None
            if job is not None and gen:
                # Only an employer named in the subject is authoritative; a sender display name
                # ("Automatische Antwort", a person) must never undo a title/domain match.
                named = _named_employer(it)
                if named and not (set(_tokens(named)) & set(_tokens(job["company"] or ""))) \
                        and not _company_matches(job["company"] or "", named):
                    job = None      # named employer differs from the matched job → do not mix up applications
            if job is None and gen:
                identity = gen
                if c.kind == "sonstiges":
                    c.kind = "eingang"
                job = receipt_job(db, identity, received)
            if job is None and c.kind in ("absage", "einladung", "unterlagen") and _APPLICATION_CONTEXT.search(it.subject or ""):
                # A real answer (Einladung, Absage …) must never get lost: attach it to the employer,
                # even if the application was made on a portal and never marked in the tracker.
                job = employer_job(db, it, received)
                if job is not None:
                    identity = (job.get("title") or UNKNOWN_TITLE, job.get("company") or "")
        if job is not None:
            job = current_application(db, it, job, received, c.kind)
            if c.kind == "sonstiges" and (job["status"] == "gespraech" or job.get("interview_at")) \
                    and meeting_link(it.body) and interview_time(it.subject, it.body, received):
                c.kind = "einladung"    # "dann triffst du … am 13.01.27 um 15:00 Uhr hier: https://meet…"
        kinds[c.kind] += 1
        db.insert_reply(message_id=mid, job_id=job["id"] if job else None, received_at=received,
                        sender=(it.sender or "")[:300], subject=(it.subject or "")[:300], kind=c.kind,
                        documents=", ".join(c.requested), deadline=c.deadline,
                        snippet=re.sub(r"\s+", " ", strip_quoted(it.body))[:600])
        if not job:
            out["unmatched"] += 1
            continue
        out["matched"].append(job["id"])
        job = db.get_job(job["id"])
        fields: dict = {}
        # Notes only for real answers; acknowledgements stay in the timeline (job_replies).
        line = note_line(c, it.subject, received) if c.kind in RESPONSE_KINDS else ""
        if line and c.kind == "einladung":
            link = meeting_link(it.body)
            if link:
                line += f"\n🔗 Link: {link}"
        notes = (job.get("notes") or "").rstrip()
        if line and line.split("\n")[0] not in notes:
            fields["notes"] = (notes + "\n" if notes else "") + line
        if c.kind != "eingang" and c.kind != "sonstiges" and (job.get("reply_at") or "") <= received:
            fields["reply_kind"] = c.kind
            fields["reply_at"] = received
        if c.kind in ACTION_KINDS and c.requested:
            open_ = [] if answers_our_mail(it.body) else \
                [x.strip() for x in (job.get("docs_requested") or "").split(",") if x.strip()]
            fields["docs_requested"] = ", ".join(dict.fromkeys(open_ + c.requested))
        elif c.kind == "absage" or (c.kind == "einladung" and answers_our_mail(it.body)):
            fields["docs_requested"] = None
        if c.kind == "einladung":
            when = interview_time(it.subject, it.body, received)
            if when and (job.get("interview_at") or "") != when:
                fields["interview_at"] = when
        # Status: only forward, and never over a change the user made after this mail.
        user_later = (job.get("status_updated_at") or "") > received
        if identity and job["status"] == "neu" and not db.status_history(job["id"]):
            user_later = False
        new_status = None
        if not user_later:
            new_status = _STATUS_MOVES.get(c.kind, {}).get(job["status"])
            if c.kind == "einladung" and fields.get("interview_at") and job["status"] == "absage" \
                    and job.get("close_reason") == "absage_firma":
                new_status = "gespraech"    # the employer changed its mind: a dated invitation after the Absage
                fields["close_reason"] = None
            if new_status is None and job["status"] in _TO_APPLIED and c.kind != "sonstiges":
                new_status = "beworben"
        if new_status and new_status != job["status"]:
            fields.update(status=new_status, status_updated_at=received)
            if new_status == "absage":
                fields["close_reason"] = "absage_firma"
            out["status_changed"].append(job["id"])
        if (new_status or job["status"]) in ("beworben", "gespraech", "absage") and not job.get("applied_date"):
            fields["applied_date"] = received[:10]
        if fields:
            db.update_job(job["id"], history_source="antwort", **fields)
    out["kinds"] = dict(kinds)
    return out


# ---------------------------------------------------------------------------------------------
# Notes written by hand before this feature ("weitere unterlagen angefordert", "fragen nach gehalt")

_NOTE_DOCS = re.compile(r"unterlage|zeugnis|zertifikat|nachweis", re.I)
_NOTE_RUECK = re.compile(r"rücksprache|ruecksprache|rücksp|rückfrage|rueckfrage|nachfrage|fragen nach|"
                         r"feedback|gehalt|eintritt|start ?termin", re.I)


def backfill_from_notes(db: Database) -> int:
    """One-time: jobs whose notes say the employer asked something get reply_kind (counts as Rückmeldung)."""
    n = 0
    for j in db.list_jobs(limit=100000):
        if j.get("reply_kind") or j["status"] not in ("beworben", "gespraech"):
            continue
        notes = j.get("notes") or ""
        if _NOTE_DOCS.search(notes):
            kind = "unterlagen"
        elif _NOTE_RUECK.search(notes):
            kind = "rueckfrage"
        else:
            continue
        db.update_job(j["id"], reply_kind=kind, reply_at=j.get("status_updated_at") or now_iso())
        n += 1
    return n


def stats(db: Database, applied_ids: set[int]) -> dict:
    """Reply statistics for the tracker (only replies matched to applied jobs count)."""
    rows = db.replies()
    by_kind: Counter = Counter()
    jobs_by_kind: dict[str, set[int]] = {k: set() for k in KINDS}
    requested: Counter = Counter()
    for r in rows:
        if r["job_id"] is None or r["job_id"] not in applied_ids:
            continue
        by_kind[r["kind"]] += 1
        jobs_by_kind.setdefault(r["kind"], set()).add(r["job_id"])
        for d in (r.get("documents") or "").split(","):
            if d.strip():
                requested[d.strip()] += 1
    unmatched = [{"received_at": r["received_at"], "sender": r["sender"], "subject": r["subject"],
                  "kind": r["kind"], "kind_label": KIND_LABELS.get(r["kind"], r["kind"])}
                 for r in rows if r["job_id"] is None and r["kind"] in (*RESPONSE_KINDS, "eingang")]
    unmatched.sort(key=lambda r: r["received_at"] or "", reverse=True)
    return {
        "mails": sum(by_kind.values()),
        "by_kind": [{"kind": k, "label": KIND_LABELS[k], "mails": by_kind.get(k, 0),
                     "jobs": len(jobs_by_kind.get(k, ()))} for k in KINDS],
        "requested": [{"item": k, "count": v} for k, v in requested.most_common(12)],
        "unmatched": unmatched[:30],
        "last_reply_at": max((r["received_at"] for r in rows), default=None),
    }


__all__ = ["ReplyItem", "Classification", "classify", "match_job", "record_replies", "backfill_from_notes",
           "stats", "KIND_LABELS", "RESPONSE_KINDS", "ACTION_KINDS"]
