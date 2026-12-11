"""FastAPI dashboard (server-rendered Jinja2) + daily scheduler."""
from __future__ import annotations

import os
import base64
import binascii
import logging
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import __version__, actions, learning, alerts, letter_doc, letters, links, pipeline, replies, same_release, search_profile, tracker
from .api import build_api_router
from .config import Settings, load_settings
from .db import Database
from .export import to_csv, to_xlsx
from .i18n import LANGS, LANG_LABELS, current_lang, reset_lang, set_lang, translator
from .i18n_phrases import translate_html
from .llm import LLMError
from .models import STATUSES
from .outbox import BLOCKER_TEXT, Gate, render_email, send_state, status_summary
from .views import VIEW_LABELS, VIEWS, annotate, filter_view, outbox_rows, real_sent_ids

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
RECENT_DAYS = 3


def _attachment(filename: str) -> str:
    """Content-Disposition with an ASCII fallback and the UTF-8 name (umlauts in company names)."""
    from urllib.parse import quote
    ascii_name = filename.encode("ascii", "replace").decode().replace("?", "_").replace('"', "")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(filename)}'


def _dmy(value: str | None) -> str:
    """"2026-10-08…" → "08.10.2026"."""
    if not value or len(value) < 10:
        return value or ""
    return f"{value[8:10]}.{value[5:7]}.{value[:4]}"


def _dmyhm(value: str | None) -> str:
    """Local wall time "2026-10-12T10:00" → "12.10.2026 10:00"."""
    if not value:
        return ""
    return _dmy(value) + (f" {value[11:16]}" if len(value) >= 16 else "")


def _localtime(value: str | None, tz: str) -> str:
    """UTC timestamp → "08.10.2026 14:05" in the configured time zone."""
    if not value:
        return ""
    try:
        from zoneinfo import ZoneInfo
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(ZoneInfo(tz)).strftime("%d.%m.%Y %H:%M")
    except Exception:
        return value[:16].replace("T", " ")


def _start_scheduler(settings: Settings):
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger

    sched = BackgroundScheduler(timezone=settings.timezone)
    sched.add_job(lambda: pipeline.run_cycle(settings, letters_in_background=True),
                  CronTrigger.from_crontab(settings.cron, timezone=settings.timezone),
                  id="daily-run", max_instances=1, coalesce=True, misfire_grace_time=3600)
    sched.start()
    log.info("scheduler started: cron=%r tz=%s next=%s", settings.cron, settings.timezone,
             sched.get_job("daily-run").next_run_time)
    if settings.run_on_start:
        threading.Thread(target=pipeline.run_cycle, args=(settings,), kwargs={"letters_in_background": True},
                         daemon=True).start()
    return sched


def create_app(settings: Settings | None = None, db: Database | None = None,
               start_scheduler: bool = False) -> FastAPI:
    settings = settings or load_settings()
    db = db or Database(settings.db_path)
    search_profile.sync_cv_on_start(settings, db)
    search_profile.apply_overrides(settings, db)
    learning.refresh(db)
    t = translator(settings.ui_lang)
    auth_enabled = bool(settings.dashboard_user and settings.dashboard_password)
    if not auth_enabled:
        log.warning("DASHBOARD_USER/DASHBOARD_PASSWORD not set – dashboard has NO authentication")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        sched = _start_scheduler(settings) if start_scheduler else None
        app.state.scheduler = sched
        yield
        if sched:
            sched.shutdown(wait=False)

    app = FastAPI(title="Job-Hunter", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    # Optional URL prefix when served behind a reverse proxy in a sub-folder (e.g. /jobs).
    base = "/" + os.environ.get("BASE_PATH", "").strip().strip("/")
    base = "" if base == "/" else base
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(apply_link=links.apply_link, link_alternatives=links.alternatives, base=base, t=t, STATUSES=STATUSES, auth_enabled=auth_enabled, lang=lambda: current_lang(settings.ui_lang), LANGS=LANGS, LANG_LABELS=LANG_LABELS,
                                 BLOCKER_TEXT=BLOCKER_TEXT)
    # Evaluated on every page render: the send banner must always show the live state.
    def _versions() -> dict:
        app = next((s for s in db.client_states() if s.get("app_version")), None)
        app_v = app.get("app_version") if app else None
        return {"server": __version__, "app": app_v, "match": same_release(__version__, app_v) if app_v else True}
    templates.env.globals["versions"] = _versions
    templates.env.globals["send_status"] = lambda: status_summary(settings, Gate(settings, db), db.client_states())
    def _nav_counts() -> dict:
        jobs = annotate(db.list_jobs(limit=100000), real_sent_ids(db), settings.send.blocklist)
        counts = {v: 0 for v in ("auto", "manual", "applied", "ghosting", "later", "far")}
        cutoff = (datetime.now(timezone.utc) - timedelta(days=RECENT_DAYS)).isoformat()
        recent = 0
        sent = tracker.real_sends(db)
        today_d = date.today()
        follow = 0
        for j in jobs:
            counts[j["view"]] += 1
            if j["view"] not in ("applied", "ghosting", "later") and (j.get("fetched_at") or "") >= cutoff:
                recent += 1
            if tracker.follow_up_due(j, sent, today_d):
                follow += 1
        counts.update(today=min(10, counts["manual"]), total=len(jobs), recent=recent, follow_ups=follow)
        return counts

    templates.env.globals["view_counts"] = _nav_counts
    templates.env.globals.update(VIEW_LABELS=VIEW_LABELS, NAV_VIEWS=VIEWS, source_label=alerts.source_label,
                                 STATUS_LABELS=tracker.STATUS_LABELS, CLOSE_REASONS=tracker.CLOSE_REASON_LABELS,
                                 REPLY_KINDS={k: replies.KIND_LABELS[k] for k in replies.RESPONSE_KINDS},
                                 FOLLOW_UP_DAYS=tracker.FOLLOW_UP_DAYS)
    # Cache-busting for /static (style.css, app.js change with deploys).
    templates.env.globals["asset_v"] = str(int(max(f.stat().st_mtime for f in (HERE / "static").iterdir())))
    templates.env.filters["rel"] = tracker.relative_day
    templates.env.filters["dmy"] = _dmy
    templates.env.filters["dmyhm"] = _dmyhm
    templates.env.filters["localtime"] = lambda v: _localtime(v, settings.timezone)
    llm_name = f"{settings.llm.provider}:{settings.llm.model}"
    templates.env.globals["ki"] = lambda: {"enabled": settings.llm.enabled, "label": llm_name,
                                           "provider": settings.llm.provider,
                                           "max": settings.llm.max_per_run, **letters.status()}

    @app.middleware("http")
    async def ui_language(request: Request, call_next):
        """?lang=de|en|it (remembered in a cookie) > cookie > settings.ui_lang; HTML is translated after rendering."""
        q = request.query_params.get("lang")
        lang = q if q in LANGS else (request.cookies.get("jh_lang") if request.cookies.get("jh_lang") in LANGS else None)
        token = set_lang(lang)
        try:
            response = await call_next(request)
            eff = current_lang(settings.ui_lang)
            if eff != "de" and not request.url.path.rstrip("/").endswith("/anschreiben") and response.headers.get("content-type", "").startswith("text/html"):
                body = b"".join([chunk async for chunk in response.body_iterator])
                page = translate_html(body.decode("utf-8", "replace"), eff).encode("utf-8")
                headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
                response = Response(page, status_code=response.status_code, headers=headers, media_type="text/html")
            if q in LANGS:
                response.set_cookie("jh_lang", q, max_age=365 * 86400, samesite="lax", httponly=True)
            return response
        finally:
            reset_lang(token)

    @app.middleware("http")
    async def basic_auth(request: Request, call_next):
        if not auth_enabled or request.url.path == "/healthz":
            return await call_next(request)
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                user, _, pwd = base64.b64decode(header[6:]).decode("utf-8").partition(":")
            except (binascii.Error, UnicodeDecodeError):
                user, pwd = "", ""
            if (secrets.compare_digest(user.encode(), settings.dashboard_user.encode())
                    and secrets.compare_digest(pwd.encode(), settings.dashboard_password.encode())):
                return await call_next(request)
        return Response("Authentication required", status_code=401,
                        headers={"WWW-Authenticate": 'Basic realm="job-hunter", charset="UTF-8"'})

    @app.middleware("http")
    async def same_origin_posts(request: Request, call_next):
        # Minimal CSRF guard for state-changing requests: Origin/Referer must match our host if present.
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            host = request.headers.get("host", "")
            if origin and host and f"//{host}" not in origin:
                return PlainTextResponse("Cross-origin POST rejected", status_code=403)
        return await call_next(request)

    def _filters(request: Request) -> dict:
        qp = request.query_params
        f = {
            "status": qp.get("status") or "",
            "min_score": qp.get("min_score") or "",
            "source": qp.get("source") or "",
            "since": qp.get("since") or "",
            "q": (qp.get("q") or "").strip(),
            "view": qp.get("view") if (qp.get("view") in VIEWS and qp.get("view") != "today")
            or qp.get("view") == "recent" else "",
        }
        return f

    def _query(f: dict) -> list[dict]:
        since_iso = None
        if f["since"].isdigit():
            since_iso = (datetime.now(timezone.utc) - timedelta(days=int(f["since"]))).isoformat()
        min_score = int(f["min_score"]) if f["min_score"].isdigit() else None
        if f.get("view") == "recent" and not since_iso:
            since_iso = (datetime.now(timezone.utc) - timedelta(days=RECENT_DAYS)).isoformat()
        jobs = db.list_jobs(status=f["status"] or None, min_score=min_score, source=f["source"] or None,
                            since=since_iso, q=f["q"] or None, limit=100000 if f.get("view") else 500)
        annotate(jobs, real_sent_ids(db), settings.send.blocklist)
        if f.get("view") == "recent":
            # "Neu": open jobs found/imported recently, newest first (like the Mac app).
            jobs = sorted([j for j in jobs if j["view"] not in ("applied", "ghosting", "later")],
                          key=lambda j: (j.get("fetched_at") or "", j.get("score") or 0), reverse=True)[:500]
        elif f.get("view"):
            jobs = filter_view(jobs, f["view"])[:500]
        return jobs

    def _with_channel(jobs: list[dict]) -> list[dict]:
        sent = tracker.real_sends(db)
        for j in jobs:
            ch = tracker.channel(j, sent)
            j["channel_label"] = ch["label"] if ch else None
        return jobs

    app.include_router(build_api_router(settings, db, t))

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "running": pipeline.is_running(), "version": __version__}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        f = _filters(request)
        jobs = _query(f)
        gate = Gate(settings, db)
        for j in jobs:
            j["send"] = send_state(j, gate, light=True)
        _with_channel(jobs)
        qs = urlencode({k: v for k, v in f.items() if v})
        return templates.TemplateResponse(request, "index.html", {
            "jobs": jobs, "f": f, "sources": list(dict.fromkeys([*db.sources(), *alerts.ALERT_SOURCES])),
            "counts": db.counts_by_status(),
            "runs": db.last_runs(5), "running": pipeline.is_running(), "qs": qs,
            "msg": request.query_params.get("msg"), "err": request.query_params.get("err"),
            "llm_label": settings.llm.provider, "active_view": f["view"],
        })

    @app.get("/today", response_class=HTMLResponse)
    def today(request: Request):
        jobs = annotate(db.list_jobs(limit=100000), real_sent_ids(db), settings.send.blocklist)
        todo = filter_view(jobs, "today")
        today_iso = date.today().isoformat()
        done = [j for j in jobs if j["view"] == "applied" and (j.get("applied_date") or "") == today_iso]
        return templates.TemplateResponse(request, "today.html", {
            "jobs": todo, "done": done, "msg": request.query_params.get("msg"),
            "err": request.query_params.get("err"), "active_view": "today",
        })

    def _back(target: str, job_id: int | None = None, anchor: str = "letter", **params) -> RedirectResponse:
        qs = ("?" + urlencode(params)) if params else ""
        if target == "today":
            return RedirectResponse(f"{base}/today{qs}", status_code=303)
        if target == "tracker":
            return RedirectResponse(f"{base}/tracker{qs}", status_code=303)
        if target == "list":
            return RedirectResponse(f"{base}/{qs}", status_code=303)
        return RedirectResponse(f"{base}/jobs/{job_id}{qs}#{anchor}", status_code=303)

    @app.post("/jobs/{job_id}/mark-applied")
    def mark_applied(job_id: int, back: str = Form("detail")):
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404)
        actions.update_tracker(db, job, status="beworben")  # notes stay untouched; nothing is sent
        return _back(back, job_id, msg="marked_applied")

    @app.post("/jobs/{job_id}/write-letter")
    def write_letter(job_id: int, back: str = Form("detail")):
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404)
        if not settings.llm.enabled:
            return _back(back, job_id, err="Keine KI konfiguriert (llm.provider / OPENCODE_BIN)")
        if not letters.start(settings, db, [job]):
            return _back(back, job_id, msg="letters_busy")
        return _back(back, job_id, msg="letter_started")

    @app.post("/letters/write-all")
    def write_all(view: str = Form(""), back: str = Form("list")):
        if not settings.llm.enabled:
            return _back(back, err="Keine KI konfiguriert (llm.provider / OPENCODE_BIN)")
        jobs = letters.candidates(settings, db, view=view if view in VIEWS else None)
        if not jobs:
            return _back(back, msg="letters_none")
        if not letters.start(settings, db, jobs, only_needed=True):
            return _back(back, msg="letters_busy")
        return _back(back, msg="letters_started")

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def detail(request: Request, job_id: int):
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404)
        annotate([job], real_sent_ids(db), settings.send.blocklist)
        sent = tracker.real_sends(db)
        from .api import email_preview
        return templates.TemplateResponse(request, "detail.html", {
            "job": job, "msg": request.query_params.get("msg"), "mail": email_preview(settings, db, job),
            "err_mail": request.query_params.get("err_mail"),
            "err": request.query_params.get("err"), "llm_enabled": settings.llm.enabled,
            "llm_label": f"{settings.llm.provider}:{settings.llm.model}" if settings.llm.enabled else None,
            "has_posting": alerts.has_posting_text(job), "is_alert": alerts.is_alert_source(job.get("source")),
            "timeline": tracker.timeline(db, job),
            "tcard": tracker.card(job, sent, date.today()),
            "fu": tracker.follow_up_draft(job, sent, settings.applicant.name),
            "back_url": request.query_params.get("back") or "",
        })

    @app.post("/jobs/{job_id}/description")
    def save_description(job_id: int, description: str = Form(""), write_letter: str = Form("")):
        """"Anzeigentext einfügen": save, re-score, then (optionally) start the KI letter."""
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404)
        job = alerts.set_description(settings, db, job, description[:50000])
        msg = "description_saved"
        if (write_letter and alerts.has_posting_text(job) and settings.llm.enabled
                and job.get("letter_origin") != "manuell"):
            msg = "letter_started" if letters.start(settings, db, [job]) else "letters_busy"
        return RedirectResponse(f"{base}/jobs/{job_id}?msg={msg}#letter", status_code=303)

    @app.get("/jobs/{job_id}/anschreiben", response_class=HTMLResponse)
    def letter_print(request: Request, job_id: int):
        """Print-optimized A4 page of the full letter ("Als PDF speichern" → browser print)."""
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404)
        doc = letter_doc.build_document(job, settings.applicant)
        back = request.query_params.get("back")
        back_url = f"{base}/today" if back == "today" else f"{base}/jobs/{job_id}#letter"
        return templates.TemplateResponse(request, "anschreiben.html", {
            "doc": doc, "back_url": back_url,
            "pdf_url": f"{base}/jobs/{job_id}/anschreiben.pdf" if letter_doc.pdf_available() else None,
        })

    @app.get("/jobs/{job_id}/anschreiben.pdf")
    def letter_pdf(job_id: int):
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404)
        if not letter_doc.pdf_available():
            raise HTTPException(501, "PDF nicht verfügbar (fpdf2 fehlt) – Druckansicht benutzen")
        doc = letter_doc.build_document(job, settings.applicant)
        return Response(letter_doc.render_pdf(doc), media_type="application/pdf",
                        headers={"Content-Disposition": _attachment(doc["filename"])})

    @app.post("/jobs/{job_id}/status")
    def update_status(job_id: int, status: str = Form(...), notes: str | None = Form(None),
                      applied_date: str | None = Form(None), interview_at: str | None = Form(None),
                      follow_up_at: str | None = Form(None), close_reason: str | None = Form(None),
                      reply_kind: str | None = Form(None), docs_requested: str | None = Form(None),
                      reply_fields: str | None = Form(None), back: str = Form("detail")):
        """Tracker form on the detail page (and quick status forms elsewhere). Fields that are not
        in the form stay unchanged."""
        job = db.get_job(job_id)
        if not job or status not in STATUSES:
            raise HTTPException(400)
        kwargs: dict = {"status": status}
        for name, value in (("notes", notes), ("applied_date", applied_date), ("interview_at", interview_at),
                            ("follow_up_at", follow_up_at), ("close_reason", close_reason),
                            ):
            if value is not None:
                kwargs[name] = value
        if reply_fields:  # detail form: empty select/field (sent as None) clears them
            kwargs.update(reply_kind=reply_kind or None, docs_requested=docs_requested or None)
        try:
            actions.update_tracker(db, job, **kwargs)
        except ValueError as exc:
            return _back(back, job_id, anchor="tracker", err=f"Ungültiger Wert: {exc}")
        return _back(back, job_id, anchor="tracker", msg="saved")

    @app.post("/jobs/{job_id}/follow-up")
    def follow_up(job_id: int, action: str = Form("done"), days: int = Form(tracker.FOLLOW_UP_DAYS), back: str = Form("tracker")):
        """"Nachfassen": done = note + next reminder in `days`; snooze = only move the reminder."""
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404)
        days = max(1, min(days, 90))
        due = (date.today() + timedelta(days=days)).isoformat()
        kwargs: dict = {"follow_up_at": due}
        if action == "done":
            line = f"Nachgefasst am {date.today().strftime('%d.%m.%Y')}."
            kwargs["notes"] = ((job.get("notes") or "").rstrip() + "\n" + line).strip()
        actions.update_tracker(db, job, **kwargs)
        return _back(back, job_id, anchor="tracker", msg="followup_done" if action == "done" else "followup_snoozed")

    @app.get("/tracker", response_class=HTMLResponse)
    def tracker_page(request: Request):
        q = (request.query_params.get("q") or "").strip()
        source = request.query_params.get("source") or ""
        jobs = db.list_jobs(q=q or None, source=source or None, limit=100000)
        annotate(jobs, real_sent_ids(db), settings.send.blocklist)
        data = tracker.build(db, jobs, settings.applicant.name, per_column=40)
        return templates.TemplateResponse(request, "tracker.html", {
            "tr": data, "active_view": "tracker", "q": q, "source": source,
            "sources": list(dict.fromkeys([*db.sources(), *alerts.ALERT_SOURCES])),
        })

    @app.post("/jobs/{job_id}/letter")
    def save_letter(job_id: int, letter: str = Form("")):
        if not db.get_job(job_id):
            raise HTTPException(404)
        actions.save_letter(db, job_id, letter)
        return RedirectResponse(f"{base}/jobs/{job_id}?msg=saved#letter", status_code=303)

    @app.post("/jobs/{job_id}/regenerate")
    def regenerate(job_id: int):
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404)
        try:
            actions.regenerate_letter(settings, db, job)
        except LLMError as exc:
            return RedirectResponse(f"{base}/jobs/{job_id}?" + urlencode({"err": str(exc)}) + "#letter",
                                    status_code=303)
        return RedirectResponse(f"{base}/jobs/{job_id}?msg=regenerated#letter", status_code=303)

    @app.post("/jobs/{job_id}/apply-email")
    def set_apply_email(job_id: int, apply_email: str = Form("")):
        if not db.get_job(job_id):
            raise HTTPException(404)
        try:
            actions.set_apply_email(db, job_id, apply_email)
        except ValueError:
            return RedirectResponse(f"{base}/jobs/{job_id}?" + urlencode({"err_mail": "invalid_email"}) + "#mail",
                                    status_code=303)
        return RedirectResponse(f"{base}/jobs/{job_id}?msg=saved#mail", status_code=303)

    @app.post("/jobs/{job_id}/approve")
    def approve(job_id: int):
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404)
        try:
            actions.approve(settings, db, job)
        except actions.SendBlocked as exc:
            return RedirectResponse(f"{base}/jobs/{job_id}?" + urlencode({"err_mail": str(exc)}) + "#mail",
                                    status_code=303)
        return RedirectResponse(f"{base}/jobs/{job_id}?msg=approved#mail", status_code=303)

    @app.post("/jobs/{job_id}/unapprove")
    def unapprove(job_id: int):
        if not db.get_job(job_id):
            raise HTTPException(404)
        actions.unapprove(db, job_id)
        return RedirectResponse(f"{base}/jobs/{job_id}?msg=unapproved#mail", status_code=303)

    @app.get("/profile", response_class=HTMLResponse)
    def profile_page(request: Request):
        """"Suchprofil & Profil": the page talks to /api/v1/search-profile, /cv-profile, … via fetch."""
        return templates.TemplateResponse(request, "profile.html", {"active_view": "profile"})

    @app.get("/outbox", response_class=HTMLResponse)
    def outbox_page(request: Request):
        gate = Gate(settings, db)
        return templates.TemplateResponse(request, "outbox.html", {
            "log": outbox_rows(gate, db), "cfg": settings.send, "active_view": "outbox",
            "score_info": search_profile.auto_min_score_info(settings, db),
            "msg": request.query_params.get("msg"), "err": request.query_params.get("err"),
        })

    @app.post("/outbox/auto-min-score")
    def set_auto_min_score(auto_min_score: str = Form(""), reset: str = Form("")):
        try:
            search_profile.set_auto_min_score(settings, db, None if reset else auto_min_score)
        except search_profile.ProfileError as exc:
            return RedirectResponse(f"{base}/outbox?" + urlencode({"err": "; ".join(exc.errors.values())}), status_code=303)
        return RedirectResponse(f"{base}/outbox?msg=saved", status_code=303)

    @app.post("/run")
    def run_now():
        actions.start_run(settings)
        return RedirectResponse(f"{base}/?msg=run_started", status_code=303)

    @app.get("/export.csv")
    def export_csv(request: Request):
        data = to_csv(_with_channel(_query(_filters(request))))
        return Response(data, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="bewerbungen-{date.today()}.csv"'})

    @app.get("/export.xlsx")
    def export_xlsx(request: Request):
        data = to_xlsx(_with_channel(_query(_filters(request))))
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="bewerbungen-{date.today()}.xlsx"'})

    return app
