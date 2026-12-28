"""Employer replies from the mailbox: classification, matching, notes, tracker statistics.

The texts are real replies the user received (Oct 2026), shortened and anonymized
(company / person names, addresses and phone numbers replaced).
"""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from jobhunter import replies, tracker
from jobhunter.config import SendConfig
from jobhunter.db import Database
from jobhunter.replies import ReplyItem, classify
from jobhunter.views import annotate
from jobhunter.web import create_app

from .test_opencode_views import add_job

AUTH = ("u", "p")

DOCS_LIST = """Hallo Herr Michelin,   vielen Dank für Ihre Bewerbung und Ihr Interesse an unserem Unternehmen.
Damit wir Ihre vollständige Bewerbung berücksichtigen können, bitte ich Sie, noch folgende Unterlagen an job@beispiel.de zu schicken:

- Schulabschlusszeugnis inkl. Notenübersicht
- Ausbildungszeugnisse inkl. Notenübersicht
- Praktikumszeugnis
- Arbeitszeugnis
- Sprachzertifikat
- Relevante Fort- und Weiterbildungszertifikate, sofern vorhanden.


Ich freue mich auf Ihre Unterlagen!

Mit freundlichen Grüßen
Erika Muster"""

DOCS_AND_QUESTIONS = """Hallo Daniele,
Deine Unterlagen zu lesen fanden wir sehr spannend. Kannst Du uns zur abschließenden Beurteilung Deiner Unterlagen noch die Notenübersichten aus der Ausbildung sowie Deine Arbeitszeugnisse zukommen lassen? Außerdem würde uns interessieren, wann Du bei uns anfangen könntest und was Du gerne verdienen möchtest. Wir freuen uns auf Deine Rückmeldung!
PS: Wenn Du ältere Unterlagen nicht mehr finden solltest, ist das kein Problem.
Liebe Grüße
Max"""

DEADLINE = """~~~~~ Wichtig: Bitte fügen Sie Ihre Antwort oberhalb dieser Zeile ein ~~~~~
Guten Tag Daniele Michelin ,
wir möchten uns nochmals herzlich für Ihre Bewerbung auf die Position "Senior Service Desk Mitarbeiter*in" bedanken.
Für eine umfassende Beurteilung Ihrer Qualifikationen bitten wir Sie, Ihre Bewerbung durch folgende Unterlagen bis spätestens 25.10.2026 zu vervollständigen.
Abschlusszeugnis (Ausbildung oder Studium)
Arbeitszeugnisse
Bitte laden Sie Ihre Unterlagen in Ihrem Profil hoch."""

EINGANG_WITH_OPTIONAL_DOCS = """Guten Tag Daniele Michelin,
vielen Dank für Ihr Interesse an der Stellenausschreibung Senior Service Desk Mitarbeiter*in. Hiermit bestätigen wir den Eingang Ihrer Bewerbungsunterlagen zum 10.10.2026. Ihre Unterlagen werden von uns sorgfältig und individuell geprüft.
Sofern Sie Ihrer Bewerbung weitere Unterlagen (z.B. Abschluss- oder Arbeitszeugnisse) hinzuzufügen möchten, nutzen Sie bitte folgenden Link.
Bitte reichen Sie alle relevanten Nachweise (insbesondere Abschluss- und Arbeitszeugnisse) möglichst vollständig ein."""

RUECKFRAGE = """Guten Tag Daniele Michelin,
wir freuen uns über Ihr Interesse an einer Tätigkeit bei uns und bedanken uns für Ihre Bewerbung. Können Sie uns bitte noch Ihre Verfügbarkeit nennen und Ihr Jahresbruttogehalt. Bitte haben Sie Verständnis dafür, dass wir für eine Rückmeldung noch etwas Zeit benötigen.
Mit freundlichen Grüßen"""

# Our own answer is quoted below the employer's text (Outlook, U+2028 line separators from Apple Mail).
QUOTED = ("Hallo Herr Michelin,\nvielen Dank für Ihre schnelle Antwort. Wir haben in der Tat noch zwei Fragen: "
          "Besitzen Sie einen Führerschein und die dazugehörige Fahrpraxis? Welchen Berufsabschluss haben Sie erworben?\n"
          "Mit freundlichen Grüßen\nPersonalleitung\n Von: Daniele Michelin <info@example.org> Gesendet: Donnerstag\n"
          "Betreff: Re: Ihre Bewerbung\nGehaltsvorstellung: Meine Gehaltsvorstellung liegt bei 48.000 € brutto. "
          "Arbeitszeugnisse sende ich gern nach.")

ABSAGE = """Guten Tag Daniele Michelin,
vielen Dank für Ihre Bewerbung. Leider müssen wir Ihnen mitteilen, dass wir Ihre Bewerbung nicht berücksichtigen konnten. Wir bedauern, Ihnen keinen positiven Bescheid geben zu können."""

ABSAGE_DU = """Guten Tag Daniele, wir haben Deine Unterlagen aufmerksam geprüft und uns entschieden, Deine Bewerbung im weiteren Auswahlprozess nicht zu berücksichtigen, da es aus unserer Sicht aktuell nicht passt."""

STEPSTONE_FEEDBACK = """Neuigkeiten zu deiner Bewerbung
IT User Support Specialist
Beispiel Partners LLP
Hallo Daniele Michelin,
vielen Dank für deine Bewerbung über Stepstone.
Leider hat Beispiel Partners LLP deine Bewerbung nicht für die nächste Runde ausgewählt.
Unten findest du das Feedback von Beispiel Partners LLP*:
Nach einer sorgfältigen Prüfung Ihrer Unterlagen müssen wir Ihnen jedoch leider mitteilen, dass wir Ihnen die gewünschte Position nicht anbieten können."""

ABSAGE_NICHT_INFRAGE = """Sehr geehrte Frau Muster,
wir bedanken uns für Ihre Bewerbung. Ihre Unterlagen haben wir eingehend geprüft. Obwohl Ihre Bewerbung viele positive Elemente enthält, müssen wir Ihnen mitteilen, dass die Stelle, auf die Sie sich beworben haben, nicht infrage kommt. Sie erfordert nachweisliche Erfahrung im Spezialbereich Administration.
Am 02.11.2026 schrieb die Bewerberin: Ich freue mich auf ein Gespräch."""

ABSAGE_ENGERE_WAHL = """Sehr geehrter Herr Michelin, wir haben inzwischen unsere Vorauswahl getroffen.
Leider konnten wir Ihre Bewerbung nicht in die engere Wahl ziehen – wir haben uns für andere Kandidatinnen und Kandidaten entschieden."""

ABSAGE_POSITION_VERGEBEN = """Hallo Daniele, bedauerlicherweise müssen wir dir mitteilen,
dass wir die Position kürzlich an eine andere Person vergeben haben. Daher werden wir deine Bewerbung nicht weiter verfolgen."""

CONDITIONAL_ABSAGE = """Hallo, vielen Dank für deine Bewerbung. Deine Mail ist eingegangen und wird von uns zeitnah gesichtet. Solltest du keine Rückmeldung von uns erhalten, so kannst du davon ausgehen, dass deine Bewerbung leider nicht in die engere Auswahl gekommen und dies als Absage zu werten ist. Aufgrund der vielen Bewerbungseingänge ist uns bedauerlicherweise nicht immer eine persönliche Absage möglich.
If you do not receive any feedback from us, you can assume that your application has unfortunately not been shortlisted. Unfortunately, due to the large number of applications received, it is not always possible for us to reject every applicant personally."""

CONDITIONAL_INVITE = """Sehr geehrter Interessent, wir haben Ihre Bewerbung erhalten. Vielen Dank. Sobald wir eine engere Auswahl getroffen haben, werden wir uns entweder telefonisch oder per E-Mail, zwecks Abstimmung eines Vorstellungsgespräches mit Ihnen in Verbindung setzen. Wir werden uns auch im Falle einer Absage bei Ihnen melden."""

EINLADUNG = """Hallo Daniele, Dein Profil hat uns wirklich gut gefallen, daher möchten wir Dich gerne ein wenig näher kennenlernen und Dich zu einem ersten Gespräch einladen. Der Terminvorschlag: Mittwoch, der 14.10.2026 13:00 Uhr via Google Meet."""

CALL_REQUEST = """Sehr geehrter Herr Michelin, ich habe versucht, Sie telefonisch zu erreichen, um mit Ihnen über Ihre eingegangene Bewerbung zu sprechen. Wann passt es Ihnen? Beste Grüße"""

PORTAL_REMINDER = """Vervollständigen Sie Ihre Bewerbung. Ihre Bewerbung ist fast vollständig, aber sie wird erst abgeschickt, wenn Sie sie auf die Schaltfläche klicken und das Formular ausfüllen."""

EINGANG = """Hallo Daniele, vielen Dank für deine Bewerbung auf unsere ausgeschriebene Position und dein Interesse. Wir prüfen deine Unterlagen genau und melden uns dazu schnellstmöglich bei dir. Hast du weitere Fragen oder möchtest direkt mehr erfahren? Dann schreib uns."""


# ---- classification ------------------------------------------------------------------

def test_documents_list_with_abbreviations_and_conditional_item():
    c = classify("Ihre Bewerbung bei Beispiel", DOCS_LIST)
    assert c.kind == "unterlagen"
    for d in ("Schulzeugnis", "Abschlusszeugnis", "Notenübersicht", "Praktikumszeugnis", "Arbeitszeugnisse",
              "Sprachnachweis", "Zertifikate / Weiterbildungsnachweise"):
        assert d in c.documents
    assert "Gehaltsvorstellung" not in c.questions


def test_documents_plus_salary_and_start_date():
    c = classify("Deine Bewerbung bei Beispiel", DOCS_AND_QUESTIONS)
    assert c.kind == "unterlagen"
    assert c.documents == ["Arbeitszeugnisse", "Notenübersicht"]
    assert c.questions == ["Gehaltsvorstellung", "Eintrittstermin / Verfügbarkeit"]


def test_deadline_is_extracted():
    c = classify("Nachreichung von Bewerbungsunterlagen", DEADLINE)
    assert c.kind == "unterlagen" and c.deadline == "25.10.2026"
    assert set(c.documents) == {"Abschlusszeugnis", "Arbeitszeugnisse"}


def test_acknowledgement_that_only_offers_to_add_documents_is_no_request():
    assert classify("Ihre Bewerbung für die Position", EINGANG_WITH_OPTIONAL_DOCS).kind == "eingang"


def test_rueckfrage_salary_and_availability():
    c = classify("Ihre Bewerbung als IT-Systemadministrator", RUECKFRAGE)
    assert c.kind == "rueckfrage"
    assert set(c.questions) == {"Eintrittstermin / Verfügbarkeit", "Gehaltsvorstellung"}


def test_quoted_own_mail_is_ignored():
    c = classify("AW: Ihre Bewerbung", QUOTED)
    assert c.kind == "rueckfrage"
    assert c.questions == ["Führerschein", "Berufsabschluss"]
    assert c.documents == []


@pytest.mark.parametrize("body", [ABSAGE, ABSAGE_DU, STEPSTONE_FEEDBACK, ABSAGE_NICHT_INFRAGE,
                                  ABSAGE_ENGERE_WAHL, ABSAGE_POSITION_VERGEBEN])
def test_absage(body):
    c = classify("Ihre Bewerbung", body)
    assert c.kind == "absage" and c.requested == []


def test_conditional_rejection_and_invitation_are_acknowledgements():
    assert classify("Re: Bewerbung als Engineer", CONDITIONAL_ABSAGE).kind == "eingang"
    assert classify("AW: Bewerbung als Engineer", CONDITIONAL_INVITE).kind == "eingang"


def test_invitation_and_call_request():
    assert classify("Wir möchten Dich gern kennenlernen", EINLADUNG).kind == "einladung"
    assert classify("Terminverschiebung für Deinen Termin", "Neuer Termin: Mittwoch 12:30 Uhr").kind == "einladung"
    c = classify("Update bezüglich Ihrer Bewerbung", CALL_REQUEST)
    assert c.kind == "rueckfrage" and c.questions == ["Terminvorschläge"]


def test_portal_reminder_and_plain_acknowledgement():
    assert classify("Vervollständigen Sie Ihre Bewerbung", PORTAL_REMINDER).kind == "sonstiges"
    assert classify("Vielen Dank für deine Bewerbung", EINGANG).kind == "eingang"


# ---- matching + recording --------------------------------------------------------------

@pytest.fixture
def ctx(settings):
    settings.dashboard_user, settings.dashboard_password = AUTH
    settings.send = SendConfig()
    db = Database(settings.db_path)
    c = TestClient(create_app(settings, db=db))
    c.auth = AUTH
    return c, settings, db


def applied(db, title, company, email=None, days=5, status="beworben"):
    j = add_job(db, title=title, company=company, email=email)
    db.update_job(j["id"], status=status, applied_date=(date.today() - timedelta(days=days)).isoformat(),
                  status_updated_at=(date.today() - timedelta(days=days)).isoformat() + "T08:00:00+00:00",
                  apply_email=email)
    return db.get_job(j["id"])


def item(mid, sender, subject, body, days=0):
    return ReplyItem(message_id=mid, sender=sender, subject=subject, body=body,
                     received_at=(date.today() - timedelta(days=days)).isoformat() + "T10:00:00+00:00")


def test_match_by_sent_domain_company_and_title(ctx):
    _, _, db = ctx
    a = applied(db, "DevOps Engineer", "Zollbeispiel GmbH", email="jobs@zollbeispiel.de")
    b = applied(db, "Senior Workplace Engineer", "", email="bewerbung@ipb-beispiel.de")
    c = applied(db, "Cloud Support Engineer (m/w/d)", "SysBeispiel GmbH")
    other = applied(db, "Cloud Support Engineer (m/w/d)", "Andere AG")
    assert replies.match_job(db, item("1", "Zollbeispiel GmbH <jobs@zollbeispiel.de>", "Deine Bewerbung", "x"))["id"] == a["id"]
    assert replies.match_job(db, item("2", "HR <bewerbung@ipb-beispiel.de>", "AW: Bewerbung als Senior Workplace Engineer", ""))["id"] == b["id"]
    # ATS sender (personio): company in the display name decides, not the title
    assert replies.match_job(db, item("3", "Jan <sysbeispiel-jobs@m.personio.de>",
                                      "Wir bei der secunet (ehem. SysBeispiel) möchten Dich kennenlernen", ""))["id"] == c["id"]
    assert other["id"] != c["id"]
    assert replies.match_job(db, item("4", "Shop <news@shop.de>", "Angebote der Woche", "Rabatt")) is None
    # job board forwarding the employer's feedback: company in the subject
    d = applied(db, "IT User Support Specialist", "Beispiel Partners LLP")
    assert replies.match_job(db, item("5", "Stepstone <info@email.stepstone.de>",
                                      "Neuigkeiten zu deiner Bewerbung als IT User Support Specialist bei Beispiel Partners LLP",
                                      STEPSTONE_FEEDBACK))["id"] == d["id"]


def test_record_replies_notes_status_and_counts(ctx):
    _, _, db = ctx
    j = applied(db, "DevOps Engineer", "Zollbeispiel GmbH", email="jobs@zollbeispiel.de")
    k = applied(db, "Cloud Engineer", "Prodbeispiel SE", email="jobs@prodbeispiel.com")
    db.update_job(j["id"], notes="Kontakt: Max")
    out = replies.record_replies(db, [
        item("<a@x>", "Zollbeispiel GmbH <jobs@zollbeispiel.de>", "Deine Bewerbung bei Zollbeispiel", DOCS_AND_QUESTIONS),
        item("<b@x>", "recruiting@prodbeispiel.com", "Deine Bewerbung bei Prodbeispiel", ABSAGE),
        item("<c@x>", "Unbekannt <hr@niemand.de>", "Ihre Bewerbung als Hausmeister", RUECKFRAGE),
    ])
    assert out["matched"] == [j["id"], k["id"]] and out["unmatched"] == 1
    j2, k2 = db.get_job(j["id"]), db.get_job(k["id"])
    assert j2["notes"].startswith("Kontakt: Max\n📎 ")
    assert "Unterlagen angefordert – Unterlagen: Arbeitszeugnisse, Notenübersicht – Fragen: Gehaltsvorstellung" in j2["notes"]
    assert j2["reply_kind"] == "unterlagen" and j2["status"] == "beworben"
    assert j2["docs_requested"] == "Arbeitszeugnisse, Notenübersicht, Gehaltsvorstellung, Eintrittstermin / Verfügbarkeit"
    assert k2["status"] == "absage" and k2["close_reason"] == "absage_firma" and k2["reply_kind"] == "absage"
    assert db.status_history(k["id"])[-1]["source"] == "antwort"
    # the same mail again: ignored, notes unchanged
    again = replies.record_replies(db, [item("<a@x>", "jobs@zollbeispiel.de", "Deine Bewerbung", DOCS_AND_QUESTIONS)])
    assert again["duplicates"] == 1 and db.get_job(j["id"])["notes"] == j2["notes"]
    assert len(db.replies()) == 3 and db.replies(None)[-1]["job_id"] is None


def test_status_changed_by_user_after_the_mail_is_kept(ctx):
    _, _, db = ctx
    j = applied(db, "Cloud Engineer", "Prodbeispiel SE", email="jobs@prodbeispiel.com", status="gespraech", days=1)
    replies.record_replies(db, [item("<old@x>", "jobs@prodbeispiel.com", "Ihre Bewerbung", ABSAGE, days=3)])
    j2 = db.get_job(j["id"])
    assert j2["status"] == "gespraech" and "Absage" in j2["notes"]


def test_acknowledgement_marks_applied_but_is_no_answer(ctx):
    _, _, db = ctx
    j = applied(db, "Support Engineer", "Seitenbeispiel GmbH", email="karriere@seitenbeispiel.com", status="interessant")
    db.update_job(j["id"], applied_date=None)
    replies.record_replies(db, [item("<e@x>", "HR <karriere@seitenbeispiel.com>",
                                     "Eingangsbestätigung - Bewerbung bei der Seitenbeispiel GmbH", EINGANG)])
    j2 = db.get_job(j["id"])
    assert j2["status"] == "beworben" and j2["applied_date"] == date.today().isoformat()
    assert j2["reply_kind"] is None
    assert not tracker.has_response(j2, {})


def test_invitation_moves_to_gespraech(ctx):
    _, _, db = ctx
    j = applied(db, "Cloud Support Engineer", "SysBeispiel GmbH")
    replies.record_replies(db, [item("<i@x>", "Jan <sysbeispiel-jobs@m.personio.de>",
                                     "Wir bei SysBeispiel möchten Dich gern kennenlernen", EINLADUNG)])
    assert db.get_job(j["id"])["status"] == "gespraech"


def test_backfill_from_handwritten_notes(ctx):
    _, _, db = ctx
    a = applied(db, "A Engineer", "A GmbH")
    b = applied(db, "B Engineer", "B GmbH")
    c = applied(db, "C Engineer", "C GmbH")
    db.update_job(a["id"], notes="weitere unterlagen angefordert")
    db.update_job(b["id"], notes="Rücksprache wegen Gehalt")
    db.update_job(c["id"], notes="Hinweis Umzugsfilter")
    assert replies.backfill_from_notes(db) == 2
    assert db.get_job(a["id"])["reply_kind"] == "unterlagen"
    assert db.get_job(b["id"])["reply_kind"] == "rueckfrage"
    assert db.get_job(c["id"])["reply_kind"] is None


# ---- tracker + API ---------------------------------------------------------------------

def test_rueckfrage_counts_as_rueckmeldung_in_tracker(ctx):
    c, settings, db = ctx
    j = applied(db, "DevOps Engineer", "Zollbeispiel GmbH", email="jobs@zollbeispiel.de", days=20)
    applied(db, "Other Engineer", "Other GmbH", days=20)
    r = c.post("/api/v1/jobs/replies", json=[{
        "message_id": "<z@x>", "sender": "Zollbeispiel GmbH <jobs@zollbeispiel.de>",
        "subject": "Deine Bewerbung bei Zollbeispiel", "body": DOCS_AND_QUESTIONS,
        "received_at": (date.today() - timedelta(days=2)).isoformat() + "T09:00:00Z"}])
    assert r.status_code == 200 and r.json()["matched"] == [j["id"]]
    tr = c.get("/api/v1/tracker").json()
    k = tr["kpis"]
    assert k["applied"] == 2 and k["responses"] == 1 and k["response_rate"] == 50
    assert k["rueckfragen"] == 1 and k["docs_requested"] == 1 and k["open_requests"] == 1
    assert k["waiting"] == 1 and k["avg_days_to_answer"] == 18.0
    assert [x["id"] for x in tr["action_needed"]] == [j["id"]]
    # open requests: no "Nachfassen" for this one, only for the other (20 days without answer)
    assert tr["follow_ups"] == []  # Nachfassen removed
    card = next(x for col in tr["columns"] for x in col["cards"] if x["id"] == j["id"])
    assert card["next_step"].startswith("Nachreichen / beantworten: Arbeitszeugnisse")
    rp = tr["replies"]
    assert {r["kind"]: r["jobs"] for r in rp["by_kind"]}["unterlagen"] == 1
    assert rp["requested"][0] == {"item": "Arbeitszeugnisse", "count": 1}
    # done: clear open requests (stays a Rückmeldung)
    assert c.patch(f"/api/v1/jobs/{j['id']}", json={"docs_requested": None}).status_code == 200
    k2 = c.get("/api/v1/tracker").json()["kpis"]
    assert k2["open_requests"] == 0 and k2["responses"] == 1
    hist = c.get(f"/api/v1/jobs/{j['id']}/history").json()["events"]
    assert any(e["kind"] == "reply" and "Unterlagen" in e["label"] for e in hist)


def test_reply_kind_set_by_hand(ctx):
    c, _, db = ctx
    j = applied(db, "DevOps Engineer", "Hand GmbH")
    assert c.patch(f"/api/v1/jobs/{j['id']}", json={"reply_kind": "rueckfrage"}).json()["reply_kind"] == "rueckfrage"
    assert c.get("/api/v1/tracker").json()["kpis"]["responses"] == 1
    assert c.patch(f"/api/v1/jobs/{j['id']}", json={"reply_kind": "quatsch"}).status_code == 422
    # dashboard form
    r = c.post(f"/jobs/{j['id']}/status", data={"status": "beworben", "reply_fields": "1", "reply_kind": "", "docs_requested": "Zeugnis"},
               follow_redirects=False)
    assert r.status_code == 303
    j2 = db.get_job(j["id"])
    assert j2["reply_kind"] is None and j2["docs_requested"] == "Zeugnis"


def test_tracker_page_shows_reply_statistics(ctx):
    c, _, db = ctx
    j = applied(db, "DevOps Engineer", "Zollbeispiel GmbH", email="jobs@zollbeispiel.de")
    replies.record_replies(db, [item("<p@x>", "jobs@zollbeispiel.de", "Deine Bewerbung", DOCS_AND_QUESTIONS)])
    html = c.get("/tracker").text
    assert "Rückfragen / Unterlagen" in html and "Antworten der Firmen" in html
    assert "Erledigt – nachgereicht" in html and "Am häufigsten angefragt" in html
    assert "Rückmeldung der Firma" in c.get(f"/jobs/{j['id']}").text


def test_reply_to_our_answer_replaces_open_requests(ctx):
    _, _, db = ctx
    j = applied(db, "IT-Administrator", "Gfbeispiel IT und Service GmbH", email="bewerbung@gfbeispiel.de")
    first = ("Sehr geehrter Herr Michelin, zur abschließenden Einschätzung benötigen wir noch Ihre Angabe zu den "
             "Gehaltsvorstellungen. Besitzen Sie einen Führerschein? Welchen Berufsabschluss haben Sie erworben?")
    replies.record_replies(db, [item("<g1@x>", "Gfbeispiel Bewerbung <bewerbung@gfbeispiel.de>", "Ihre Bewerbung", first, days=1)])
    assert db.get_job(j["id"])["docs_requested"] == "Gehaltsvorstellung, Führerschein, Berufsabschluss"
    replies.record_replies(db, [item("<g2@x>", "Gfbeispiel Bewerbung <bewerbung@gfbeispiel.de>", "AW: Ihre Bewerbung", QUOTED)])
    assert db.get_job(j["id"])["docs_requested"] == "Führerschein, Berufsabschluss"


def test_versions_are_reported_and_compared(ctx):
    from jobhunter import __version__, same_release
    c, _, db = ctx
    assert c.get("/healthz").json()["version"] == __version__
    assert c.get("/api/v1/health").json()["version"] == __version__
    assert same_release("1.1.0", "1.1") and same_release("1.1.0", "1.1.3") and not same_release("1.1.0", "1.0")
    c.post("/api/v1/client-state", json={"client": "macos", "auto_send_enabled": False, "app_version": "1.0"})
    html = c.get("/tracker").text
    assert f"Server {__version__}" in html and "Mac-App 1.0" in html and "Versionen passen nicht zusammen" in html
    c.post("/api/v1/client-state", json={"client": "macos", "auto_send_enabled": False, "app_version": __version__})
    assert "Versionen passen nicht zusammen" not in c.get("/tracker").text


def test_named_receipts_find_new_role_create_missing_and_ignore_welcome(ctx):
    _, _, db = ctx
    existing = add_job(db, title="Knowledge Engineer (m/w/d)", company="Beispiel Software GmbH")
    letters = [
        item("a", "jobs@beispiel.teamtailor.com", "Deine Bewerbung bei Beispiel",
             "Danke dir für deine Bewerbung als Knowledge Engineer bei Beispiel."),
        item("b", "jobs@recruitee.com", "Support Specialist - We've received your application!",
             "Thank you for applying for Support Specialist and your interest in contributing to the mission of Muster."),
        item("c", "jobs@beispiel.teamtailor.com", "Willkommen bei Beispiel", "Vielen Dank für dein Interesse."),
        item("d", "jobs@softgarden.de", "Eingangsbestätigung", "Wir haben Ihre Bewerbung erhalten."),
    ]
    out = replies.record_replies(db, letters)
    assert out["matched"][0] == existing["id"]
    new = db.get_job(out["matched"][1])
    assert (new["company"], new["status"], new["apply_method"]) == ("Muster", "beworben", "manual")
    assert db.get_job(existing["id"])["status"] == "beworben"
    assert out["unmatched"] == 2
    assert replies.record_replies(db, letters)["duplicates"] == 4
    assert any(r["subject"] == "Eingangsbestätigung" for r in replies.stats(db, set())["unmatched"])


GENERIC_RECEIPTS = [
    ("Checkly Hiring Team <no-reply@ashbyhq.com>", "Thanks for applying!",
     "Hi Daniele, Thank you for applying for the Senior Product Engineer at Checkly! We're thrilled that you'd like to join us.",
     "Senior Product Engineer", "Checkly"),
    ("Elvira Sinani - Aira <elvira@airahome.teamtailor-mail.com>", "Deine Bewerbung bei Aira",
     "Hi Daniele, Vielen Dank, dass du dich für die Stelle als Claims & Customer Relations Manager (m/w/d) bei Aira beworben hast. "
     "Wir haben deine Bewerbung erfolgreich erhalten.", "Claims & Customer Relations Manager (m/w/d)", "Aira"),
    ("Enpal Hiring Team <hiringteam@enpal.de>", "Enpal l Thank you for your application l Junior Operations Specialist (w/m/d)",
     "Hey Daniele, vielen Dank für Deine Bewerbung als Junior Operations Specialist (w/m/d). Es gibt eine Menge spannender Organisationen.",
     "Junior Operations Specialist (w/m/d)", "Enpal"),
    ("Eduvia Bildungs Akademie GmbH <l@eduvia.example>", "Vielen Dank für Ihre Bewerbung",
     "Sehr geehrter Herr Michelin, vielen Dank. Ihre Bewerbung ist bei uns eingetroffen.",
     replies.UNKNOWN_TITLE, "Eduvia Bildungs Akademie GmbH"),
    ("Candidature <jobs@esempio.it>", "Grazie per la tua candidatura",
     "Grazie per la tua candidatura per Support Engineer presso Esempio Srl. Ti risponderemo presto.",
     "Support Engineer", "Candidature"),
]


@pytest.mark.parametrize("sender,subject,body,title,company", GENERIC_RECEIPTS)
def test_generic_receipt_identity(sender, subject, body, title, company):
    got = replies.generic_receipt_identity(item("g", sender, subject, body))
    assert got is not None and got[0] == title and got[1] == company


def test_generic_receipts_create_tracked_jobs_and_skip_talent_welcome(ctx):
    _, _, db = ctx
    items = [item(f"r{i}", s, sub, b) for i, (s, sub, b, _, _) in enumerate(GENERIC_RECEIPTS[:4])]
    items.append(item("w", "Davies - Aira <d@airahome.teamtailor-mail.com>", "Bleib immer auf dem Laufenden",
                      "Vielen Dank für dein Interesse an Aira! Du erhältst Benachrichtigungen."))
    out = replies.record_replies(db, items)
    assert len(out["matched"]) == 4
    assert {db.get_job(i)["status"] for i in out["matched"]} == {"beworben"}
    assert out["unmatched"] == 1


def test_ui_language_switch_en_it_cookie(ctx):
    c, _, _ = ctx
    de = c.get("/tracker").text
    assert "Bewerbungs-Tracker" in de and "Application tracker" not in de
    en = c.get("/tracker?lang=en")
    assert "Application tracker" in en.text and "Bewerbungs-Tracker" not in en.text
    assert 'lang="en"' in en.text and "jh_lang=en" in en.headers.get("set-cookie", "")
    assert "Application tracker" in c.get("/tracker").text          # remembered by cookie
    it = c.get("/tracker?lang=it").text
    assert "Tracker candidature" in it and "Prossimi colloqui" in it
    assert "Bewerbungs-Tracker" in c.get("/tracker?lang=de").text
    assert "Skip to content" in c.get("/?lang=en").text


def test_acknowledgement_with_next_steps_is_eingang_and_talent_mail_is_ignored(ctx):
    _, _, db = ctx
    aira = item("a1", "Elvira - Aira <e@airahome.teamtailor-mail.com>", "Deine Bewerbung bei Aira",
                "Vielen Dank, dass du dich für die Stelle als Claims Manager (m/w/d) bei Aira beworben hast. "
                "Wir haben deine Bewerbung erfolgreich erhalten. Was kommt als Nächstes? Wir haben Fragen zu deinem Profil? Keine Sorge.")
    talent = item("a2", "Davies - Aira <d@airahome.teamtailor-mail.com>", "Bleib immer auf dem Laufenden",
                  "Danke für dein Interesse an Aira! Hast du Fragen? Schreib uns.")
    out = replies.record_replies(db, [aira, talent])
    assert out["kinds"].get("rueckfrage", 0) == 0 and out["kinds"]["eingang"] == 1
    assert len(out["matched"]) == 1 and out["unmatched"] == 1


def test_receipt_is_not_mixed_up_with_job_whose_company_contains_bei(ctx):
    _, _, db = ctx
    other = applied(db, "IT-Systemadministrator (m/w/d)", "Gemeinde Musterdorf bei Berlin")
    out = replies.record_replies(db, [item(
        "b1", "Elvira - Aira <e@airahome.teamtailor-mail.com>", "Deine Bewerbung bei Aira",
        "Vielen Dank, dass du dich für die Stelle als Claims Manager (m/w/d) bei Aira beworben hast. "
        "Wir haben deine Bewerbung erfolgreich erhalten.")])
    assert out["matched"] and out["matched"][0] != other["id"]
    assert db.get_job(out["matched"][0])["company"] == "Aira"
    assert db.get_job(other["id"])["reply_kind"] in (None, "")


def test_receipt_company_spelling_from_text_when_sender_is_bare_domain():
    got = replies.generic_receipt_identity(item(
        "bc", "bewerbung@biocompany.de", "Eingangsbestätigung Bewerbung als IT-Support (w/m/d) in Vollzeit",
        "Hallo Daniele, vielen Dank für die Zusendung deiner Unterlagen und dem Interesse an einer Tätigkeit bei der BIO COMPANY! "
        "Wir haben deine Bewerbung erhalten und melden uns."))
    assert got == ("IT-Support (w/m/d) in Vollzeit", "BIO COMPANY")


def test_aira_absage_with_wording_nicht_weiterzuruehren_is_absage():
    c = replies.classify(
        "AIRA | Update zu deiner Bewerbung",
        "Hallo Daniele, nach sorgfältiger Prüfung deiner Bewerbung und Abwägung aller Eindrücke haben wir uns "
        "dazu entschieden, den Bewerbungsprozess mit dir leider nicht weiterzuführen. Viele Grüße Elvira Sinani")
    assert c.kind == "absage"


def test_instaffo_peak_ace_absage_identity():
    it = item("instaffo", "Instaffo <notifications@app.instaffo.com>",
              "Update zu deiner Bewerbung als IT Systemadministrator (m/w/d)",
              "Diese Jobs passen besser zu deinem Profil Hey Daniele, Peak ACE AG hat sich für andere Talente für die "
              "Position als IT Systemadministrator (m/w/d) entschieden. Aber das ist kein Grund zur Sorge.")
    assert replies.classify(it.subject, it.body).kind == "absage"
    assert replies.generic_receipt_identity(it) == ("IT Systemadministrator (m/w/d)", "Peak ACE AG")


@pytest.mark.parametrize("sender,subject,body,company,title", [
    ("Elvira Sinani - Aira <e@airahome.teamtailor-mail.com>", "Deine Bewerbung bei Aira",
     "Vielen Dank, dass du dich für die Stelle als Claims Manager (m/w/d) bei Aira beworben hast.",
     "Aira", "Claims Manager (m/w/d)"),
    ("Elena Günther <jobs@univention.de>", "Deine Bewerbung bei Univention / Your application at Univention",
     "vielen Dank für die Zusendung deiner Bewerbung als Support Engineer Linux & Kubernetes (m/w/d).",
     "Univention", "Support Engineer Linux & Kubernetes (m/w/d)"),
    ("noreply@myjobboard.de", "Deine Bewerbung bei BET Consulting GmbH als IT-Generalist (m/w/d) Software, Automatisierung & KI",
     "Deine Bewerbung ist bei uns angekommen. Das Recruitingteam der BET Consulting GmbH",
     "BET Consulting GmbH", "IT-Generalist (m/w/d) Software, Automatisierung & KI"),
    ("Robert Eiffler <robert@leicht.digital>", "Deine Bewerbung bei Leicht Digital",
     "vielen Dank für deine Bewerbung und dein Interesse an der Arbeit von Leicht Digital. Leider müssen wir dir "
     "mitteilen, dass wir dich nicht berücksichtigen werden.", "Leicht Digital", None),
    ("Recruiting Elia Group <jobs@elia.be>",
     "50Hertz: Vielen Dank für Ihre Bewerbung | Operation Engineer Netzberechnung (w/m/d), 11370",
     "vielen Dank für Ihre Bewerbung und Ihr Interesse.", "50Hertz", "Operation Engineer Netzberechnung (w/m/d)"),
    ("Projektron Jobs <job@projektron.de>", "Ihre Bewerbung bei Projektron über JOIN (Technische Kundenbetreuung)",
     "vielen Dank für Ihre Bewerbung. Bitte schicken Sie uns noch folgende Unterlagen: Arbeitszeugnis.",
     "Projektron", "Technische Kundenbetreuung"),
    ("Bewerbung <Bewerbung@biocompany.de>", "Deine Bewerbung als IT-Support (w/m/d)",
     "wir bedanken uns für die Übersendung deiner Bewerbungsunterlagen bei der BIO COMPANY. Leider müssen wir "
     "dir mitteilen, dass die Position besetzt wurde.", "BIO COMPANY", "IT-Support (w/m/d)"),
])
def test_subject_company_and_50hertz_projektron_identity(sender, subject, body, company, title):
    got = replies.generic_receipt_identity(item("x", sender, subject, body))
    assert got is not None and got[1] == company
    if title:
        assert got[0] == title
    else:
        assert got[0] == replies.UNKNOWN_TITLE


def test_receipts_attach_to_existing_jobs_by_company_and_fuzzy_title(ctx):
    _, _, db = ctx
    leicht = add_job(db, title="IT-Supporter:in für Non-Profits (m/w/d)", company="Leicht Digital GmbH", status="neu")
    bio = add_job(db, title="IT-Support (w/m/d) in Vollzeit", company="BIO COMPANY SE", status="beworben")
    hz = add_job(db, title="Operation Engineer Netzberechnung (w/m/d)", company="50Hertz Transmission GmbH", status="neu")
    projektron = add_job(db, title="IT Support / Technische Kundenbetreuung", company="Projektron GmbH", status="beworben")
    drk1 = add_job(db, title="IT-Spezialist Support / Helpdesk (m/w/d) Berlin",
                   company="DRK-Blutspendedienst Nord-Ost gemeinnützige GmbH", status="neu")
    items = [
        item("l", "Robert Eiffler <robert@leicht.digital>", "Deine Bewerbung bei Leicht Digital",
             "Leider müssen wir dir mitteilen, dass wir dich im weiteren Bewerbungsprozess nicht berücksichtigen werden."),
        item("b", "Bewerbung <Bewerbung@biocompany.de>", "Deine Bewerbung als IT-Support (w/m/d)",
             "Leider müssen wir dir mitteilen, dass die von dir gewünschte Position bereits besetzt wurde. "
             "Wir bedanken uns für die Übersendung deiner Bewerbungsunterlagen und dein Interesse an einer "
             "Mitarbeit bei der BIO COMPANY."),
        item("h", "Recruiting Elia Group <jobs@elia.be>",
             "50Hertz: Vielen Dank für Ihre Bewerbung | Operation Engineer Netzberechnung (w/m/d), 11370",
             "vielen Dank für Ihre Bewerbung und Ihr Interesse."),
        item("p", "Projektron Jobs <job@projektron.de>",
             "Ihre Bewerbung bei Projektron über JOIN (Technische Kundenbetreuung)",
             "vielen Dank für Ihre Bewerbung. Bitte schicken Sie uns noch folgende Unterlagen: Arbeitszeugnis."),
        item("d", "DRK-Blutspendedienst Nord-Ost <support@talentsconnect.com>", "Bewerbung eingereicht",
             "Bestätigung deiner Bewerbung. vielen Dank für deine Bewerbung als „IT-Spezialist Support / Helpdesk (m/w/d) Berlin“. "
             "Wir bestätigen dir hiermit den Eingang deiner Bewerbung."),
    ]
    out = replies.record_replies(db, items)
    assert out["matched"] == [leicht["id"], bio["id"], hz["id"], projektron["id"], drk1["id"]]
    assert db.get_job(leicht["id"])["status"] == "absage"
    assert db.get_job(drk1["id"])["status"] == "beworben"
    assert "Arbeitszeugnisse" in (db.get_job(projektron["id"])["docs_requested"] or "")


def test_sender_display_noise_does_not_unmatch_a_title_match(ctx):
    _, _, db = ctx
    job = add_job(db, title="Technical Support m/w/d PV-Systems", company="Krannich Solar GmbH & Co. KG",
                  status="beworben", email="jobs@krannich-solar.com")
    out = replies.record_replies(db, [item(
        "n", "Automatische Antwort <noreply@krannich-solar.com>", "Eingangsbestätigung",
        "Vielen Dank für Ihre Bewerbung. Wir bestätigen den Eingang Ihrer Bewerbung.")])
    assert out["matched"] == [job["id"]] and out["unmatched"] == 0


# --- 17.12.2026: real mails that were missed (anonymized) -------------------------------------

ABSAGE_ZUSAGE = """Hallo Daniele, herzlichen Dank für deine Bewerbung um die von uns angebotene Stelle.
Die damit verbundenen Entscheidungen haben wir uns nicht leicht gemacht. Vor diesem Hintergrund bedauern wir es sehr,
dir an dieser Stelle keine Zusage machen zu können. Daran ist kein Wert- oder sonstiges Urteil dir gegenüber gebunden."""
ABSAGE_BETRACHT = """Hallo Daniele, vielen Dank, dass Sie sich die Zeit genommen haben, sich auf die Position zu bewerben.
Nach sorgfältiger Prüfung müssen wir Ihnen leider mitteilen, dass wir Ihre Bewerbung derzeit nicht in Betracht ziehen können."""
ABSAGE_EN = """Dear Daniele, We appreciate your interest and the time you invested in applying for the position.
After careful consideration, we have decided to move forward with other candidates whose profiles currently align more closely."""
EINLADUNG_TERMIN = """Hi Daniele, danke für deine Rückmeldung. Wir freuen uns sehr darauf, dich bald im virtuellen Gespräch via MS Teams
zu treffen. Gesprächsdaten: Datum: Montag, den 21.12.2026 Uhrzeit: 10:00 (Europe/Berlin) Uhr Einwahllink: https://teams.microsoft.com/l/x"""
BOOKING = """Beispiel AG | Max Muster Hallo Daniele Michelin Ihre Buchung wurde bestätigt. Bookings-Details Dienstname Video - Kennenlernen
Erstgespräch Mit Max Muster Zeit Donnerstag, 7. Januar 2027 10:00 - 10:30 (UTC+01:00) Amsterdam, Berlin Ort Microsoft Teams-Besprechung"""


@pytest.mark.parametrize("body", [ABSAGE_ZUSAGE, ABSAGE_BETRACHT, ABSAGE_EN])
def test_more_absage_phrasings(body):
    assert classify("Deine Bewerbung als Linux System Engineer", body).kind == "absage"


def test_geduld_is_eingang():
    body = "Wir nehmen uns gerne die Zeit, die Unterlagen sorgfältig zu prüfen. Daher bitten wir noch um ein klein wenig Geduld."
    assert classify("Bewerbung auf die Position Support", body).kind == "eingang"


def test_interview_time_formats():
    assert replies.interview_time("Unser Termin zum Kennenlernen", EINLADUNG_TERMIN, "2026-12-17T06:48:59+00:00") == "2026-12-21T10:00"
    assert replies.interview_time("Bestätigt: Video - Kennenlernen", BOOKING, "2026-12-16T14:08:57+00:00") == "2027-01-07T10:00"
    subj = "Einladung: Daniele Michelin and Erika Muster - Fr 18. Dez. 2026 2:15PM - 2:45PM (MEZ) (info@example.com)"
    assert replies.interview_time(subj, "", "2026-12-15T13:32:15+00:00") == "2026-12-18T14:15"
    assert classify(subj, "Kalendereintrag").kind == "einladung"


def test_unmatched_einladung_creates_tracked_job_with_interview(ctx):
    _, _, db = ctx
    add_job(db, title="Support Consultant", company="Beispiel Software Group", status="zu_weit")
    add_job(db, title="Software Support", company="Beispiel Software Group", status="zu_weit")
    mail = item("<w@x>", "Beispiel Software Group <karriere@beispiel.de>", "Unser Termin zum Kennenlernen", EINLADUNG_TERMIN)
    mail.received_at = "2026-12-15T10:00:00+00:00"      # before the appointment in the text
    out = replies.record_replies(db, [mail])
    assert out["kinds"] == {"einladung": 1} and len(out["matched"]) == 1
    job = db.get_job(out["matched"][0])
    assert job["status"] == "gespraech" and job["interview_at"] == "2026-12-21T10:00"
    assert job["company"] == "Beispiel Software Group"


def test_title_or_secondary_word_alone_does_not_match_other_employer(ctx):
    _, _, db = ctx
    j = add_job(db, title="IT Specialist Standortservice", company="DACHSER System", status="beworben")
    out = replies.record_replies(db, [item("<b@x>", "Andere GmbH <bewerbung@concludis.de>",
                                           "Eingangsbestätigung Ihrer Bewerbung als System Engineer Backup",
                                           "Vielen Dank für Ihre Bewerbung als System Engineer Backup bei der Andere GmbH.")])
    assert j["id"] not in out["matched"]
    assert db.get_job(j["id"])["status"] == "beworben"


def test_newsletter_is_never_a_reply(ctx):
    _, _, db = ctx
    add_job(db, title="Support", company="XING", status="beworben")
    out = replies.record_replies(db, [item("<n@x>", "XING News <news@xing.com>", "Gehälter, Streiks & EZB",
                                           "Können Sie uns sagen, was Sie verdienen möchten?")])
    assert out["matched"] == [] and out["kinds"] == {"sonstiges": 1}


def test_api_app_working_set(ctx):
    c, _, db = ctx
    old = add_job(db, title="Alt", company="A")
    tracked = add_job(db, title="Beworben alt", company="B", status="beworben")
    fresh = add_job(db, title="Frisch", company="C")
    with db.conn() as conn:
        conn.execute("UPDATE jobs SET fetched_at='2026-01-01T00:00:00+00:00', score=10 WHERE id IN (?,?)", (old["id"], tracked["id"]))
    ids = {j["id"] for j in c.get("/api/v1/jobs?status=app&limit=20000", auth=AUTH).json()["items"]}
    assert ids == {tracked["id"], fresh["id"]}


def test_rueckfrage_inside_thanks_and_company_from_ats_address():
    body = ("Lieber Daniele, vielen Dank für deine Bewerbung. In Bezug auf deine Bewerbung habe ich noch eine kurze Rückfrage: "
            "Da eine Anstellung nicht zu 100 % remote möglich ist, wollte ich dich daher fragen, ob du grundsätzlich umzugsbereit wärst.")
    assert classify("Beispiel | Rückfrage zu deiner Bewerbung", body).kind == "rueckfrage"
    assert replies._company_from_sender("Erika Muster <beispiel-gmbh-jobs@m.personio.de>") == "Beispiel GmbH"
    assert replies._company_from_sender("Max Muster <max.musterfirmagmbh@recruitee-mailbox.com>") == "Musterfirma GmbH"
    assert replies._company_from_sender("Beispiel GmbH <karriere@beispiel.de>") == "Beispiel GmbH"


def test_marketing_absage_like_mail_creates_no_job(ctx):
    _, _, db = ctx
    out = replies.record_replies(db, [item("<m@x>", "Jobportal <hello@jobportal.de>", "80 % aller Jobs werden nie ausgeschrieben",
                                           "Leider müssen wir dir mitteilen, dass viele Stellen nie ausgeschrieben werden.")])
    assert out["matched"] == []


def test_invitation_note_carries_meeting_link(ctx):
    _, _, db = ctx
    j = add_job(db, title="Support Consultant", company="Beispiel Software Group", status="beworben")
    body = ("Hi Daniele, danke für deine Rückmeldung. Gesprächsdaten: Datum: Montag, den 21.12.2026 Uhrzeit: 10:00 Uhr "
            "Einwahllink: https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0?context=1 Deine Gesprächspartner: Erika")
    replies.record_replies(db, [item("<l@x>", "Beispiel Software Group <karriere@beispiel.de>", "Unser Termin zum Kennenlernen", body)])
    notes = db.get_job(j["id"])["notes"]
    assert "🔗 Link: https://teams.microsoft.com/l/meetup-join/" in notes and "📅" in notes


def sent(mid, to, subject, body="", when="2026-12-17T09:00:00+00:00"):
    return replies.ReplyItem(message_id=mid, sender=to, subject=subject, body=body, received_at=when, direction="out")


def test_sent_application_mail_marks_job_applied_and_shows_in_timeline(ctx):
    _, _, db = ctx
    j = add_job(db, title="Support Engineer", company="Sendbeispiel GmbH", email="jobs@sendbeispiel.de")
    db.update_job(j["id"], apply_email="jobs@sendbeispiel.de")
    jid = j["id"]
    out = replies.record_replies(db, [sent("<s1@x>", "Jobs <jobs@sendbeispiel.de>", "Bewerbung als Support Engineer")])
    assert out["matched"] == [jid] and out["kinds"] == {"gesendet": 1}
    job = db.get_job(jid)
    assert job["status"] == "beworben" and job["applied_date"] == "2026-12-17"
    assert db.replies(jid)[-1]["kind"] == "gesendet"
    # again: duplicate; a mail to a stranger is stored without a job and changes nothing
    assert replies.record_replies(db, [sent("<s1@x>", "jobs@sendbeispiel.de", "Bewerbung")])["duplicates"] == 1
    far = replies.record_replies(db, [sent("<s2@x>", "mama@example.org", "Bewerbung für den Garten")])
    assert far["unmatched"] == 1


def test_sent_documents_clear_open_request(ctx):
    _, _, db = ctx
    j = applied(db, "Cloud Engineer", "Nachreichbeispiel AG", email="jobs@nachreichbeispiel.de")
    replies.record_replies(db, [item("<d@x>", "jobs@nachreichbeispiel.de", "Deine Bewerbung bei Nachreichbeispiel", DOCS_AND_QUESTIONS)])
    assert db.get_job(j["id"])["docs_requested"]
    replies.record_replies(db, [sent("<s3@x>", "jobs@nachreichbeispiel.de", "Re: Unterlagen", "anbei die Unterlagen",
                                     when="2999-01-01T09:00:00+00:00")])
    job = db.get_job(j["id"])
    assert not job["docs_requested"] and "↗" in job["notes"] and "Unterlagen gesendet" in job["notes"]


def test_sent_mail_body_words_do_not_match_unrelated_jobs(ctx):
    _, _, db = ctx
    root = add_job(db, title="IT 1st & 2nd Level Support", company="ROOT GmbH")
    db.update_job(root["id"], status="beworben")
    host = add_job(db, title="Linux-Administrator / Linux System Engineer", company="hosting.de GmbH")
    db.update_job(host["id"], status="beworben")
    it = replies.ReplyItem(message_id="<s2@x>", sender="<job@030-it.de>", subject="Bewerbung IT-Support – Daniele Michelin",
                           body="Sehr geehrte Damen und Herren, Root-Cause-Analyse, Collaboration-Plattformen und Hosting sind mein Tagesgeschäft.",
                           received_at="2026-12-17T08:00:00+00:00", direction="out")
    out = replies.record_replies(db, [it])
    assert out["matched"] == [] and out["kinds"] == {"gesendet": 1}
    assert db.get_job(root["id"])["status"] == "beworben"
    assert db.get_job(host["id"])["status"] == "beworben"


def test_sent_mail_matches_by_recipient_domain_and_subject_title(ctx):
    _, _, db = ctx
    a = add_job(db, title="Support Engineer", company="Sendbeispiel GmbH")
    db.update_job(a["id"], apply_email="jobs@sendbeispiel.de")
    b = add_job(db, title="Linux System Engineer", company="Hostingbeispiel GmbH")
    db.update_job(b["id"], apply_email="karriere@hostingbeispiel.de")
    out = replies.record_replies(db, [
        sent("<s3@x>", "<jobs@sendbeispiel.de>", "Bewerbung als Support Engineer"),
        sent("<s4@x>", "<karriere@hostingbeispiel.de>", "Bewerbung als Linux System Engineer"),
    ])
    assert out["matched"] == [a["id"], b["id"]]


def test_bookings_invitation_with_any_subject_sets_the_interview_date(ctx):
    """"Max Muster - Meet Erika" (Microsoft Bookings): the Mac app puts the calendar date in the first line."""
    _, _, db = ctx
    j = add_job(db, title="Technical Support", company="BEISPIELTEC CNEE (ex. alt.one)", status="gespraech")
    body = ("Termin: 28.12.2026 15:15 Uhr\n\nDiese Besprechung wurde über die Buchungsseite von Erika BEISPIEL geplant.\n\n"
            "Microsoft Teams-Besprechung\nTeilnehmen: https://teams.microsoft.com/meet/1?p=x\nBenötigen Sie Hilfe?")
    mail = item("<bk@x>", "Erika BEISPIEL <erika.beispiel@beispieltec.com>", "Max Muster - Meet Erika", body)
    mail.received_at = "2026-12-24T10:11:47+00:00"
    out = replies.record_replies(db, [mail])
    job = db.get_job(j["id"])
    assert out["matched"] == [j["id"]] and out["kinds"] == {"einladung": 1}
    assert job["interview_at"] == "2026-12-28T15:15" and "teams.microsoft.com/meet/1" in job["notes"]
    assert not job["docs_requested"]


def _thread(mid, subject, body, at):
    m = item(mid, "Erika Muster <jobs@beispielfirma.de>", subject, body)
    m.received_at = at
    return m


def _rejected(db):
    j = add_job(db, title="Support Engineer Linux & Kubernetes (m/w/d)", company="Beispielfirma")
    db.update_job(j["id"], status="absage", close_reason="absage_firma", applied_date="2026-11-04",
                  status_updated_at="2026-11-04T10:44:39+00:00")
    return j["id"]


def test_second_application_after_absage_gets_its_own_job_and_interview(ctx):
    _, _, db = ctx
    old = _rejected(db)
    mails = [
        _thread("<u1@x>", "Deine Bewerbung bei Beispielfirma / Your application at Beispielfirma",
                "Hallo Max, vielen Dank für die Zusendung deiner Bewerbung als IT Consultant (m/w/d) und das damit "
                "verbundene Interesse an unserem Unternehmen.", "2026-12-15T13:02:27+00:00"),
        _thread("<u2@x>", "Einladung zum Videointerview",
                "Hallo Max, nochmals vielen Dank für deine Bewerbung als IT Consultant (m/w/d). Wir laden dich herzlich "
                "zu einem Videointerview ein: Mittwoch, 06.01.27 um 15:00 Uhr", "2026-12-18T12:11:44+00:00"),
        _thread("<u3@x>", "Re: Einladung zum Videointerview",
                "Hallo Max, ich würde dir gerne einen anderen Terminvorschlag machen. Würde es dir auch am Mittwoch, "
                "13.01.27 um 15:00 Uhr passen?", "2026-12-21T09:18:38+00:00"),
        _thread("<u4@x>", "Re: Einladung zum Videointerview",
                "Hallo Max, wunderbar, dann triffst du unseren Team Lead am 13.01.27 um 15:00 Uhr hier: "
                "https://meet.beispielfirma.de/rooms/abc-def/join Viele Grüße", "2026-12-28T08:31:26+00:00"),
    ]
    out = replies.record_replies(db, mails)
    new = db.get_job(out["matched"][0])
    assert new["id"] != old and set(out["matched"]) == {new["id"]}
    assert new["title"] == "IT Consultant (m/w/d)" and new["applied_date"] == "2026-12-15"
    assert new["status"] == "gespraech" and new["interview_at"] == "2027-01-13T15:00"
    assert "https://meet.beispielfirma.de/rooms/abc-def/join" in new["notes"]
    kept = db.get_job(old)
    assert kept["status"] == "absage" and not kept["interview_at"] and not kept["notes"]


def test_dated_invitation_after_absage_reopens_the_same_application(ctx):
    _, _, db = ctx
    old = _rejected(db)
    replies.record_replies(db, [_thread("<v1@x>", "Einladung zum Videointerview",
        "Hallo Max, wir laden dich nun doch zu einem Videointerview ein: Mittwoch, 13.01.27 um 15:00 Uhr",
        "2026-12-18T12:11:44+00:00")])
    j = db.get_job(old)
    assert j["status"] == "gespraech" and j["close_reason"] is None and j["interview_at"] == "2027-01-13T15:00"


def test_mail_older_than_the_absage_stays_with_the_rejected_job(ctx):
    _, _, db = ctx
    old = _rejected(db)
    out = replies.record_replies(db, [_thread("<o1@x>", "Einladung zum Videointerview",
        "Hallo Max, wir laden dich zu einem Videointerview ein: 02.11.26 um 15:00 Uhr", "2026-10-28T12:00:00+00:00")])
    assert out["matched"] == [old] and db.get_job(old)["status"] == "absage"
