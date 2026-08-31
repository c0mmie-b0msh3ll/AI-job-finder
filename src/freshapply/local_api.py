from __future__ import annotations

import asyncio
from datetime import timedelta
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import threading
import time
from typing import Any
from urllib.parse import urlparse
from urllib.error import HTTPError, URLError
from urllib.request import Request as UrlRequest, urlopen
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
import uvicorn

from .config import AppConfig, load_vault
from .dashboard import bootstrap_payload, prewarm_entity, refresh_job_matches
from .events import (
    active_task, create_task, emit_task, events_after, get_task, interrupt_running_tasks, list_tasks,
)
from .ingest import ingest_content
from .income import DEFAULT_INCOME_SOURCES, import_income_opportunity, run_income_scan
from .fit import explain_fit, explain_fit_batch
from .models import utc_now
from .onboarding import (
    OnboardingInput, answer_onboarding, compute_user_match_scan, confirm_onboarding,
    ensure_member_profile, get_member_profile, get_onboarding_session, profile_discovery_sources,
    start_onboarding,
)
from .radar import run_scan
from .resume import decide_resume, prepare_resume, render_resume
from .storage import (
    canonicalize_url, database, get_entity, get_resume_artifact, source_health,
    update_application,
)


ALWAYS_PAUSE = {
    "salary", "compensation", "work authorization", "visa", "sponsorship",
    "legal declaration", "demographic", "gender", "race", "ethnicity",
    "disability", "veteran", "relocation", "notice period", "knockout",
}


def _profile_payload(config: AppConfig, entity_id: str, user_id: str = "local-nam") -> dict:
    vault = _vault_for_user(config, user_id)
    with database(config.database) as connection:
        entity = get_entity(connection, entity_id)
        artifact = connection.execute(
            "SELECT * FROM resume_artifacts WHERE entity_id = ? AND status = 'approved' AND user_id = ? "
            "ORDER BY updated_at DESC LIMIT 1", (entity_id, user_id),
        ).fetchone()
    if not entity:
        raise ValueError(f"Unknown entity: {entity_id}")
    identity = vault.get("identity", {})
    links = identity.get("links") or []
    name_parts = str(identity.get("name") or "").split()
    safe_fields = {
        "full_name": identity.get("name"),
        "first_name": identity.get("given_name") or " ".join(name_parts[1:]),
        "last_name": identity.get("family_name") or (name_parts[0] if name_parts else None),
        "email": identity.get("email"), "phone": identity.get("phone"),
        "location": identity.get("location"),
        "linkedin": next((link for link in links if "linkedin.com" in str(link)), None),
        "github": next((link for link in links if "github.com" in str(link)), None),
    }
    approved = vault.get("approved_answers") or {}
    if isinstance(approved, list):
        approved = {str(item.get("key")): item.get("value") for item in approved if item.get("key")}
    safe_answers = {
        str(key): value for key, value in approved.items()
        if not any(marker in str(key).casefold() for marker in ALWAYS_PAUSE)
    }
    paused_answers = [
        str(key) for key in approved
        if any(marker in str(key).casefold() for marker in ALWAYS_PAUSE)
    ]
    outreach_path = None
    if artifact and artifact["manifest_path"]:
        candidate = Path(artifact["manifest_path"]).parent / "outreach.md"
        outreach_path = str(candidate) if candidate.exists() else None
    return {
        "entity_id": entity_id,
        "application": {"url": entity.get("apply_url") or entity.get("url")},
        "fields": {key: value for key, value in safe_fields.items() if value},
        "approved_answers": safe_answers, "always_pause": sorted(ALWAYS_PAUSE),
        "paused_answer_keys": paused_answers,
        "resume": {
            "artifact_id": artifact["artifact_id"] if artifact else None,
            "pdf_path": artifact["pdf_path"] if artifact else None,
            "content_hash": artifact["content_hash"] if artifact else None,
            "outreach_path": outreach_path,
        },
    }


def _vault_for_user(config: AppConfig, user_id: str) -> dict[str, Any]:
    profile = get_member_profile(config, user_id)
    vault = profile.get("vault") or {}
    if vault.get("facts"):
        return vault
    if user_id == "local-nam":
        return load_vault(config.career_vault)
    raise ValueError("Career Vault is empty; finish onboarding before creating a resume")


class LocalApiHandle:
    def __init__(self, server: uvicorn.Server, thread: threading.Thread, port: int):
        self._server = server
        self._thread = thread
        self.server_address = ("127.0.0.1", port)

    def shutdown(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10)

    def server_close(self) -> None:
        self._server.should_exit = True


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _envelope(data: Any, **meta: Any) -> dict:
    return {"data": data, "meta": meta}


def _token_hash(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def _supabase_identity(token: str) -> str | None:
    base_url = os.environ.get("SUPABASE_URL") or os.environ.get("NEXT_PUBLIC_SUPABASE_URL")
    api_key = os.environ.get("SUPABASE_PUBLISHABLE_KEY") or os.environ.get("NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY")
    if not base_url or not api_key or not token:
        return None
    request = UrlRequest(
        f"{base_url.rstrip('/')}/auth/v1/user",
        headers={"Authorization": f"Bearer {token}", "apikey": api_key, "User-Agent": "FreshApply/0.3"},
    )
    try:
        with urlopen(request, timeout=8) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError):
        return None
    value = str(payload.get("id") or "").strip()
    return value or None


def create_app(config: AppConfig, root_token: str) -> FastAPI:
    app = FastAPI(title="FreshApply Local API", docs_url=None, redoc_url=None)
    app.state.config = config
    app.state.root_token = root_token
    app.state.pairing_challenges: dict[str, dict[str, Any]] = {}
    hosted_origin = os.environ.get("FRESHAPPLY_WEB_ORIGIN", "").rstrip("/")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin for origin in ["http://127.0.0.1:8766", "http://localhost:8766", "http://localhost:3000", hosted_origin] if origin],
        allow_origin_regex=r"chrome-extension://.*",
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Last-Event-ID"],
        allow_credentials=False,
    )

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "service": "freshapply-api"}

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        origin = request.headers.get("origin", "")
        if origin.startswith("chrome-extension://"):
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        return response

    def authorized(request: Request, *, extension_ok: bool = True) -> str:
        supplied = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if supplied and hmac.compare_digest(supplied, root_token):
            return "local-nam"
        cloud_identity = _supabase_identity(supplied)
        if cloud_identity:
            return cloud_identity
        if supplied and extension_ok:
            origin = request.headers.get("origin", "")
            with database(config.database) as connection:
                row = connection.execute(
                    "SELECT pairing_id FROM extension_pairings WHERE token_hash = ? "
                    "AND revoked_at IS NULL AND extension_origin = ?",
                    (_token_hash(supplied), origin),
                ).fetchone()
                if row:
                    connection.execute(
                        "UPDATE extension_pairings SET last_used_at = ? WHERE pairing_id = ?",
                        (utc_now().isoformat(), row["pairing_id"]),
                    )
                    return "local-nam"
        raise HTTPException(status_code=401, detail={"code": "unauthorized"})

    @app.exception_handler(ValueError)
    async def value_error_handler(_request: Request, exc: ValueError):
        return JSONResponse({"error": {"code": "invalid_request", "message": str(exc), "retryable": False}}, status_code=400)

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.get("/v1/bootstrap")
    async def bootstrap(request: Request):
        user_id = authorized(request, extension_ok=False)
        profile = ensure_member_profile(config, user_id, seed_existing=user_id == "local-nam")
        payload = bootstrap_payload(config, user_id=user_id, vault_override=_vault_for_user(config, user_id))
        payload["member_profile"] = {key: profile.get(key) for key in ("user_id", "display_name", "onboarding_status", "profile_version", "target")}
        return _envelope(payload)

    @app.get("/v1/system/status")
    async def system_status(request: Request):
        authorized(request, extension_ok=False)
        return _envelope({
            "llm_configured": bool(os.environ.get("FRESHAPPLY_LLM_BASE_URL") and os.environ.get("FRESHAPPLY_LLM_MODEL")),
            "telegram_configured": bool(config.telegram.enabled and os.environ.get("FRESHAPPLY_TELEGRAM_BOT_TOKEN")),
            "api": "healthy", "database": str(config.database.name),
        })

    @app.get("/v1/onboarding/me")
    async def onboarding_me(request: Request):
        user_id = authorized(request, extension_ok=False)
        ensure_member_profile(config, user_id, seed_existing=user_id == "local-nam")
        return _envelope(get_member_profile(config, user_id))

    @app.get("/v1/onboarding/sessions/{session_id}")
    async def onboarding_session(request: Request, session_id: str):
        user_id = authorized(request, extension_ok=False)
        return _envelope(get_onboarding_session(config, user_id, session_id))

    @app.post("/v1/onboarding/sessions")
    async def onboarding_start(request: Request):
        user_id = authorized(request, extension_ok=False)
        content_type = request.headers.get("content-type", "")
        if content_type.startswith("multipart/form-data"):
            form = await request.form()
            upload = form.get("file")
            if upload is None or not hasattr(upload, "read"):
                raise ValueError("CV file is required")
            content = await upload.read()
            source = OnboardingInput(
                kind="cv", filename=getattr(upload, "filename", None),
                content_type=getattr(upload, "content_type", None), content=content,
            )
        else:
            body = await request.json()
            source = OnboardingInput(kind="prompt", text=str(body.get("text") or ""))
            if not source.text.strip():
                raise ValueError("Hãy kể một chút về bản thân trước khi bắt đầu")
        result = await asyncio.to_thread(start_onboarding, config, user_id, source)
        return JSONResponse(_envelope(result), status_code=201)

    @app.post("/v1/onboarding/sessions/{session_id}/answers")
    async def onboarding_answer(request: Request, session_id: str):
        user_id = authorized(request, extension_ok=False)
        body = await request.json()
        return _envelope(answer_onboarding(config, user_id, session_id, str(body.get("text") or "")))

    @app.patch("/v1/onboarding/sessions/{session_id}/confirm")
    async def onboarding_confirm(request: Request, session_id: str):
        user_id = authorized(request, extension_ok=False)
        body = await request.json()
        return _envelope(confirm_onboarding(config, user_id, session_id, dict(body.get("target") or {})))

    def run_fit_batch(task_id: str, user_id: str, entity_ids: list[str]) -> None:
        try:
            emit_task(
                config, task_id, "task.started", {"count": len(entity_ids)}, phase="batching_grounded_explanations",
                status="running", progress={"mode": "determinate", "completed": 0, "total": len(entity_ids), "unit": "jobs"},
            )
            explanations = explain_fit_batch(
                config, entity_ids, user_id=user_id, vault_override=_vault_for_user(config, user_id)
            )
            for index, entity_id in enumerate(entity_ids, start=1):
                emit_task(
                    config, task_id, "fit.explanation.cached", {"entity_id": entity_id},
                    phase="saving_explanation_cache",
                    progress={"mode": "determinate", "completed": index, "total": len(entity_ids), "unit": "jobs"},
                )
            emit_task(
                config, task_id, "fit.batch.ready", {"count": len(explanations)}, phase="ready", status="succeeded",
                progress={"mode": "determinate", "completed": len(entity_ids), "total": len(entity_ids), "unit": "jobs"},
                result={"explanations": explanations},
            )
        except Exception as exc:
            emit_task(config, task_id, "task.failed", {"message": str(exc)}, phase="failed", status="failed", error={"message": str(exc)})

    def start_fit_batch(user_id: str, entity_ids: list[str]) -> str | None:
        entity_ids = list(dict.fromkeys(filter(None, entity_ids)))[:12]
        if not entity_ids:
            return None
        task_id = create_task(
            config, "fit_explanation_batch", phase="queued", user_id=user_id,
            context_id=sha256("|".join(entity_ids).encode("utf-8")).hexdigest()[:20],
        )
        threading.Thread(
            target=run_fit_batch, args=(task_id, user_id, entity_ids),
            name=f"fit-batch-{task_id}", daemon=True,
        ).start()
        return task_id

    def run_onboarding_match(task_id: str, user_id: str) -> None:
        try:
            emit_task(config, task_id, "task.started", {"user_id": user_id}, phase="preparing_profile_search", status="running", progress={"mode": "determinate", "completed": 4, "total": 100, "unit": "percent"})
            profile_sources = profile_discovery_sources(config, user_id)
            if profile_sources:
                emit_task(
                    config, task_id, "scan.profile_sources.started",
                    {"source_count": len(profile_sources), "sources": [source.kind for source in profile_sources]},
                    phase="fetching_profile_sources",
                    progress={"mode": "determinate", "completed": 7, "total": 100, "unit": "percent"},
                )
                source_result = run_scan(config, profile_sources)
                emit_task(
                    config, task_id, "scan.profile_sources.completed",
                    {
                        "fetched": len(source_result.get("events", [])),
                        "failed": source_result.get("sources_failed", 0),
                    },
                    phase="normalizing_profile_results",
                    progress={"mode": "determinate", "completed": 70, "total": 100, "unit": "percent"},
                )
            scan = compute_user_match_scan(config, user_id)
            candidates, observed = scan["matches"], scan["observed"]
            time.sleep(0.35)
            if observed:
                total_observed = max(1, len(observed))
                for index, job in enumerate(observed, start=1):
                    progress = 8 + round((index / total_observed) * 62)
                    emit_task(config, task_id, "match.candidate.observed", {
                        "candidate": {key: job.get(key) for key in (
                            "entity_id", "title", "company", "location", "source", "description_excerpt",
                            "jd_sections", "scan_signal",
                        )},
                        "score": job.get("score"), "bucket": job.get("bucket"),
                    }, phase="reading_real_jobs", progress={"mode": "determinate", "completed": min(progress, 70), "total": 100, "unit": "percent"})
                    time.sleep(0.22)
            emit_task(config, task_id, "match.canonicalized", {"candidate_count": len(candidates)}, phase="canonicalizing", progress={"mode": "determinate", "completed": 84, "total": 100, "unit": "percent"})
            time.sleep(0.2)
            emit_task(config, task_id, "match.ranked", {"candidate_count": len(candidates)}, phase="personalized_ranking", progress={"mode": "determinate", "completed": 94, "total": 100, "unit": "percent"})
            result = {"jobs": candidates, "observed": observed, "first_results_ready": bool(candidates), "background_continues": True}
            emit_task(config, task_id, "match.shortlist.ready", {"count": len(candidates)}, phase="first_matches_ready" if candidates else "no_matches", status="succeeded", progress={"mode": "determinate", "completed": 100, "total": 100, "unit": "percent"}, result=result)
            if candidates:
                start_fit_batch(user_id, [job["entity_id"] for job in candidates])
        except Exception as exc:
            emit_task(config, task_id, "task.failed", {"message": str(exc)}, phase="failed", status="failed", error={"message": str(exc)})

    @app.post("/v1/onboarding/sessions/{session_id}/match")
    async def onboarding_match(request: Request, session_id: str):
        user_id = authorized(request, extension_ok=False)
        session = get_onboarding_session(config, user_id, session_id)
        if session.get("status") != "confirmed":
            raise ValueError("Confirm the profile before matching")
        task_id = create_task(
            config, "onboarding_match", context_id=session_id, phase="queued", user_id=user_id
        )
        threading.Thread(target=run_onboarding_match, args=(task_id, user_id), name=f"onboarding-match-{task_id}", daemon=True).start()
        return JSONResponse(_envelope({"task_id": task_id}), status_code=202)

    @app.post("/v1/entities/{entity_id}/fit-explanation")
    async def fit_explanation(request: Request, entity_id: str):
        user_id = authorized(request, extension_ok=False)
        return _envelope(await asyncio.to_thread(
            explain_fit, config, entity_id, user_id=user_id, vault_override=_vault_for_user(config, user_id)
        ))

    @app.post("/v1/fit-explanations/batch")
    async def fit_explanation_batch(request: Request):
        user_id = authorized(request, extension_ok=False)
        body = await request.json()
        entity_ids = [str(value) for value in body.get("entity_ids") or [] if str(value).strip()][:12]
        cached = await asyncio.to_thread(
            explain_fit_batch, config, entity_ids, user_id=user_id,
            vault_override=_vault_for_user(config, user_id), generate_missing=False,
        )
        if len(cached) == len(set(entity_ids)):
            return _envelope({"status": "cached", "explanations": cached})
        task_id = start_fit_batch(user_id, entity_ids)
        return JSONResponse(_envelope({"status": "queued", "task_id": task_id}), status_code=202)

    @app.get("/v1/sources/health")
    async def sources_status(request: Request):
        authorized(request, extension_ok=False)
        with database(config.database) as connection:
            return _envelope(source_health(connection))

    @app.get("/v1/tasks")
    async def tasks(request: Request):
        user_id = authorized(request, extension_ok=False)
        return _envelope(list_tasks(config, user_id=None if user_id == "local-nam" else user_id))

    @app.get("/v1/tasks/{task_id}")
    async def task_detail(request: Request, task_id: str):
        user_id = authorized(request, extension_ok=False)
        task = get_task(config, task_id, user_id=None if user_id == "local-nam" else user_id)
        if not task:
            raise HTTPException(status_code=404, detail={"code": "unknown_task"})
        return _envelope(task)

    @app.get("/v1/events")
    async def events(request: Request):
        user_id = authorized(request, extension_ok=False)
        raw_cursor = request.headers.get("Last-Event-ID", "")
        try:
            cursor = int(raw_cursor.rsplit(":", 1)[-1]) if raw_cursor else 0
        except ValueError:
            cursor = 0

        async def stream():
            nonlocal cursor
            heartbeat_at = time.monotonic()
            while True:
                if await request.is_disconnected():
                    return
                epoch, items = events_after(
                    config, cursor, user_id=None if user_id == "local-nam" else user_id
                )
                for item in items:
                    cursor = int(item["event_id"])
                    yield f"id: {epoch}:{cursor}\nevent: message\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
                if time.monotonic() - heartbeat_at >= 15:
                    heartbeat_at = time.monotonic()
                    yield ": keepalive\n\n"
                await asyncio.sleep(0.6)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    def run_income_scan_task(task_id: str, user_id: str) -> None:
        try:
            emit_task(
                config, task_id, "task.started", {"radar": "income"},
                phase="contacting_income_sources", status="running",
                progress={"mode": "determinate", "completed": 0, "total": len(DEFAULT_INCOME_SOURCES), "unit": "sources"},
            )
            result = run_income_scan(config, task_id=task_id)
            terminal = "succeeded_with_warnings" if result["warnings"] else "succeeded"
            emit_task(
                config, task_id, "income.scan.completed",
                {"observed": len(result["observed"]), "warnings": len(result["warnings"])},
                phase="income_shortlist_ready", status=terminal,
                progress={"mode": "determinate", "completed": len(DEFAULT_INCOME_SOURCES), "total": len(DEFAULT_INCOME_SOURCES), "unit": "sources"},
                result=result, warnings=result["warnings"],
            )
        except Exception as exc:
            emit_task(
                config, task_id, "task.failed", {"message": str(exc)},
                phase="failed", status="failed", error={"message": str(exc)},
            )

    @app.post("/v1/income/scans")
    async def start_income_scan(request: Request):
        user_id = authorized(request, extension_ok=False)
        running = active_task(config, "income_scan", user_id=user_id)
        if running:
            return JSONResponse(_envelope({"task_id": running["task_id"], "coalesced": True}), status_code=202)
        task_id = create_task(config, "income_scan", phase="queued", user_id=user_id)
        threading.Thread(
            target=run_income_scan_task, args=(task_id, user_id),
            name=f"income-scan-{task_id}", daemon=True,
        ).start()
        return JSONResponse(_envelope({"task_id": task_id, "coalesced": False}), status_code=202)

    @app.post("/v1/income/opportunities/import")
    async def income_import(request: Request):
        authorized(request, extension_ok=False)
        raw = await request.body()
        if len(raw) > 1_000_000:
            raise HTTPException(status_code=413, detail={"code": "too_large"})
        body = json.loads(raw or b"{}")
        return _envelope(import_income_opportunity(config, str(body.get("text") or "")))

    @app.post("/v1/income/opportunities/{opportunity_id}/action")
    async def income_action(request: Request, opportunity_id: str):
        user_id = authorized(request, extension_ok=False)
        body = await request.json()
        state = str(body.get("state") or "").strip().casefold()
        if state not in {"saved", "applying", "applied", "paid", "dismissed"}:
            raise ValueError("Unknown income opportunity state")
        with database(config.database) as connection:
            exists = connection.execute(
                "SELECT 1 FROM income_opportunities WHERE opportunity_id=?", (opportunity_id,)
            ).fetchone()
            if not exists:
                raise HTTPException(status_code=404, detail={"code": "unknown_income_opportunity"})
            connection.execute(
                "INSERT INTO income_opportunity_actions(user_id, opportunity_id, state, note, updated_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(user_id, opportunity_id) DO UPDATE SET "
                "state=excluded.state, note=excluded.note, updated_at=excluded.updated_at",
                (user_id, opportunity_id, state, str(body.get("note") or "")[:1000], utc_now().isoformat()),
            )
        return _envelope({"opportunity_id": opportunity_id, "state": state})

    def run_scan_task(task_id: str) -> None:
        selected = [source for source in config.sources if source.enabled]
        emit_task(config, task_id, "task.started", {"source_count": len(selected)}, phase="contacting_sources", status="running", progress={"mode": "determinate", "completed": 0, "total": len(selected), "unit": "sources"})
        try:
            result = run_scan(config, selected, task_id=task_id)
            emit_task(config, task_id, "scan.canonicalized", result.get("dedup", {}), phase="ranking")
            refresh_job_matches(config, force=True)
            notable = result.get("notable", [])
            emit_task(config, task_id, "scan.matches.found", {
                "a": sum(1 for item in notable if item.get("bucket") == "A"),
                "b": sum(1 for item in notable if item.get("bucket") == "B"),
                "sample": notable[:3],
            }, phase="publishing")
            terminal = "partial" if result.get("sources_failed") else "succeeded"
            emit_task(config, task_id, "scan.completed", result, phase="complete", status=terminal, result=result)
            for item in notable:
                if item.get("bucket") == "A" and item.get("eligible") and not item.get("blockers") and item.get("entity_id"):
                    _start_prewarm(item["entity_id"], parent_task_id=task_id)
        except Exception as exc:  # task boundary records the failure; request thread stays alive
            emit_task(config, task_id, "task.failed", {"code": "scan_failed", "message": str(exc)}, phase="failed", status="failed", error={"code": "scan_failed", "message": str(exc)})

    @app.post("/v1/scans")
    async def start_scan(request: Request):
        authorized(request, extension_ok=False)
        running = active_task(config, "scan")
        if running:
            return JSONResponse(_envelope({"task_id": running["task_id"], "coalesced": True}), status_code=202)
        task_id = create_task(config, "scan", phase="queued")
        threading.Thread(target=run_scan_task, args=(task_id,), name=f"scan-{task_id}", daemon=True).start()
        return JSONResponse(_envelope({"task_id": task_id, "coalesced": False}), status_code=202)

    @app.post("/v1/inbox")
    async def inbox(request: Request):
        authorized(request, extension_ok=False)
        raw = await request.body()
        if len(raw) > 1_000_000:
            raise HTTPException(status_code=413, detail={"code": "too_large"})
        body = json.loads(raw or b"{}")
        text = str(body.get("text") or "").strip()
        if not text:
            raise ValueError("Inbox text or URL is required")
        inbox_id = f"inb_{uuid4().hex[:20]}"
        now = utc_now().isoformat()
        with database(config.database) as connection:
            connection.execute(
                "INSERT INTO inbox_items(inbox_id, kind, source, raw_text, status, created_at, updated_at) "
                "VALUES (?, 'text', ?, ?, 'processing', ?, ?)",
                (inbox_id, str(body.get("source") or "ui_inbox"), text, now, now),
            )
        result = ingest_content(config, text, source_name=str(body.get("source") or "ui_inbox"))
        refresh_job_matches(config, force=True)
        with database(config.database) as connection:
            connection.execute(
                "UPDATE inbox_items SET status='complete', extraction_json=?, updated_at=? WHERE inbox_id=?",
                (json.dumps(result, ensure_ascii=False), utc_now().isoformat(), inbox_id),
            )
        return _envelope({"inbox_id": inbox_id, "result": result})

    def _start_prewarm(entity_id: str, parent_task_id: str | None = None) -> str:
        running = active_task(config, "prewarm", entity_id)
        if running:
            return str(running["task_id"])
        task_id = create_task(config, "prewarm", entity_id=entity_id, parent_task_id=parent_task_id)

        def work() -> None:
            try:
                emit_task(config, task_id, "task.started", {"entity_id": entity_id}, phase="extracting_requirements", status="running", progress={"mode": "indeterminate"})
                result = prewarm_entity(config, entity_id)
                emit_task(config, task_id, "resume.requirements.extracted", {
                    "requirements": result["requirements"], "matrix": result["matrix"],
                }, phase="selecting_evidence")
                emit_task(config, task_id, "resume.evidence.selected", {
                    "profile": result["profile"],
                    "selected": [{"evidence_id": fact.get("id"), "heading": fact.get("text", "")[:90]} for fact in result["selected"]],
                    "matched_count": len(result["matrix"].get("matched", [])),
                    "missing_count": len(result["matrix"].get("missing", [])),
                }, phase="ready")
                emit_task(config, task_id, "resume.prewarm.ready", result, phase="ready", status="succeeded", result=result)
            except Exception as exc:
                emit_task(config, task_id, "task.failed", {"message": str(exc)}, phase="failed", status="failed", error={"message": str(exc)})
        threading.Thread(target=work, name=f"prewarm-{task_id}", daemon=True).start()
        return task_id

    @app.post("/v1/entities/{entity_id}/prewarm")
    async def prewarm(request: Request, entity_id: str):
        authorized(request, extension_ok=False)
        return JSONResponse(_envelope({"task_id": _start_prewarm(entity_id)}), status_code=202)

    @app.post("/v1/entities/{entity_id}/resumes")
    async def create_resume(request: Request, entity_id: str):
        user_id = authorized(request, extension_ok=False)
        vault = _vault_for_user(config, user_id)
        running = active_task(config, "resume", entity_id, user_id=user_id)
        if running:
            return JSONResponse(_envelope({"task_id": running["task_id"], "coalesced": True}), status_code=202)
        task_id = create_task(config, "resume", entity_id=entity_id, user_id=user_id)

        def work() -> None:
            try:
                emit_task(config, task_id, "task.started", {"entity_id": entity_id}, phase="loading_context", status="running", progress={"mode": "indeterminate"})
                local = prewarm_entity(config, entity_id, vault_override=vault)
                emit_task(config, task_id, "resume.requirements.extracted", {"requirements": local["requirements"]}, phase="selecting_evidence")
                emit_task(config, task_id, "resume.evidence.selected", {"profile": local["profile"], "selected": local["selected"]}, phase="drafting_rewrites")
                result = prepare_resume(
                    config, entity_id, use_llm=True, vault_override=vault, user_id=user_id
                )
                emit_task(config, task_id, "resume.rewrites.validated", {"matrix": result.get("matrix", {})}, phase="writing_review")
                emit_task(config, task_id, "resume.review.ready", result, phase="ready_for_review", status="succeeded", result=result)
            except Exception as exc:
                emit_task(config, task_id, "task.failed", {"message": str(exc)}, phase="failed", status="failed", error={"message": str(exc)})
        threading.Thread(target=work, name=f"resume-{task_id}", daemon=True).start()
        return JSONResponse(_envelope({"task_id": task_id, "coalesced": False}), status_code=202)

    @app.post("/v1/resumes/{artifact_id}/render")
    async def render_artifact(request: Request, artifact_id: str):
        user_id = authorized(request, extension_ok=False)
        vault = _vault_for_user(config, user_id)
        with database(config.database) as connection:
            if not get_resume_artifact(connection, artifact_id, user_id=user_id):
                raise HTTPException(status_code=404, detail={"code": "unknown_artifact"})
        task_id = create_task(config, "render", context_id=artifact_id, user_id=user_id)
        def work() -> None:
            try:
                emit_task(config, task_id, "task.started", {"artifact_id": artifact_id}, phase="validating_decisions", status="running", progress={"mode": "indeterminate"})
                result = render_resume(
                    config, artifact_id, vault_override=vault, user_id=user_id
                )
                emit_task(config, task_id, "resume.pdf.rendered", {"artifact_id": artifact_id}, phase="verifying_pdf")
                emit_task(config, task_id, "resume.pdf.verified", result, phase="complete", status="succeeded", result=result)
            except Exception as exc:
                emit_task(config, task_id, "task.failed", {"message": str(exc)}, phase="failed", status="failed", error={"message": str(exc)})
        threading.Thread(target=work, name=f"render-{task_id}", daemon=True).start()
        return JSONResponse(_envelope({"task_id": task_id}), status_code=202)

    @app.patch("/v1/resumes/{artifact_id}/decisions")
    async def resume_decisions(request: Request, artifact_id: str):
        user_id = authorized(request, extension_ok=False)
        body = await request.json()
        return _envelope(decide_resume(
            config,
            artifact_id,
            accept_fact_ids=[str(value) for value in body.get("accept", [])],
            reject_fact_ids=[str(value) for value in body.get("reject", [])],
            vault_override=_vault_for_user(config, user_id),
            user_id=user_id,
        ))

    @app.get("/v1/resumes/{artifact_id}/pdf")
    async def resume_pdf(request: Request, artifact_id: str):
        user_id = authorized(request)
        with database(config.database) as connection:
            artifact = get_resume_artifact(connection, artifact_id, user_id=user_id)
        if not artifact or artifact.get("status") != "approved" or not artifact.get("pdf_path"):
            raise HTTPException(status_code=404, detail={"code": "artifact_not_ready"})
        path = Path(artifact["pdf_path"]).resolve()
        root = (config.output_directory.parent / "resumes").resolve()
        if root not in path.parents or not path.exists():
            raise HTTPException(status_code=404, detail={"code": "artifact_missing"})
        return FileResponse(path, media_type="application/pdf", filename=path.name, headers={"ETag": artifact.get("content_hash") or ""})

    @app.get("/v1/entity/{entity_id}/application-profile")
    async def application_profile(request: Request, entity_id: str):
        user_id = authorized(request)
        try:
            return _profile_payload(config, entity_id, user_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail={"code": "unknown_entity", "message": str(exc)}) from exc

    @app.post("/v1/application/start")
    async def application_start(request: Request):
        user_id = authorized(request)
        body = await request.json()
        entity_id = str(body.get("entity_id") or "")
        with database(config.database) as connection:
            if not get_entity(connection, entity_id):
                raise ValueError(f"Unknown entity: {entity_id}")
            application_id = update_application(
                connection, entity_id=entity_id, state="applying",
                resume_artifact_id=body.get("resume_artifact_id"), apply_url=body.get("url"),
                observed_at=utc_now(),
                user_id=user_id,
            )
        return {"application_id": application_id, "state": "applying"}

    @app.post("/v1/application/confirm-submitted")
    async def confirm_submitted(request: Request):
        user_id = authorized(request)
        body = await request.json()
        if body.get("confirmed") is not True:
            raise HTTPException(status_code=409, detail={"code": "explicit_confirmation_required"})
        receipt = body.get("receipt") or {}
        required = {"url", "timestamp", "resume_hash", "answer_snapshot"}
        missing = sorted(required - set(receipt) | {key for key in {"url", "timestamp", "resume_hash"} if not receipt.get(key)})
        if missing:
            raise HTTPException(status_code=400, detail={"code": "incomplete_receipt", "missing": missing})
        with database(config.database) as connection:
            application_id = update_application(
                connection, entity_id=str(body.get("entity_id") or ""), state="submitted",
                application_id=body.get("application_id"), receipt=receipt,
                observed_at=utc_now(), confirmed_submitted=True,
                user_id=user_id,
            )
        return {"application_id": application_id, "state": "submitted"}

    @app.post("/v1/pairing/challenges")
    async def pairing_challenge(request: Request):
        authorized(request, extension_ok=False)
        challenge_id = f"pch_{uuid4().hex[:16]}"
        code = f"{secrets.randbelow(1_000_000):06d}"
        app.state.pairing_challenges[challenge_id] = {
            "code_hash": _token_hash(code), "expires_at": utc_now() + timedelta(minutes=2), "attempts": 0,
        }
        return _envelope({"challenge_id": challenge_id, "code": code, "expires_in": 120})

    @app.post("/v1/pairing/redeem")
    async def pairing_redeem(request: Request):
        origin = request.headers.get("origin", "")
        if not origin.startswith("chrome-extension://"):
            raise HTTPException(status_code=403, detail={"code": "invalid_extension_origin"})
        body = await request.json()
        challenge_id, code = str(body.get("challenge_id") or ""), str(body.get("code") or "")
        challenge = app.state.pairing_challenges.get(challenge_id)
        if not challenge or challenge["expires_at"] < utc_now():
            raise HTTPException(status_code=410, detail={"code": "challenge_expired"})
        challenge["attempts"] += 1
        if challenge["attempts"] > 5 or not hmac.compare_digest(challenge["code_hash"], _token_hash(code)):
            raise HTTPException(status_code=403, detail={"code": "invalid_code"})
        del app.state.pairing_challenges[challenge_id]
        raw_token = secrets.token_urlsafe(32)
        pairing_id = f"pair_{uuid4().hex[:18]}"
        now = utc_now().isoformat()
        with database(config.database) as connection:
            connection.execute(
                "INSERT INTO extension_pairings(pairing_id, token_hash, extension_origin, scopes_json, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (pairing_id, _token_hash(raw_token), origin, json.dumps(["resolve", "profile", "apply", "confirm"]), now),
            )
        return _envelope({"pairing_id": pairing_id, "token": raw_token})

    @app.post("/v1/entities/{entity_id}/apply-context")
    async def apply_context(request: Request, entity_id: str):
        authorized(request, extension_ok=False)
        body = await request.json()
        with database(config.database) as connection:
            entity = get_entity(connection, entity_id)
            if not entity:
                raise ValueError(f"Unknown entity: {entity_id}")
            artifact = connection.execute(
                "SELECT artifact_id FROM resume_artifacts WHERE entity_id=? AND status='approved' ORDER BY updated_at DESC LIMIT 1",
                (entity_id,),
            ).fetchone()
            context_id = f"ctx_{uuid4().hex[:20]}"
            now = utc_now()
            url = str(body.get("url") or entity.get("apply_url") or entity.get("url") or "")
            connection.execute(
                "INSERT INTO apply_contexts(context_id, entity_id, resume_artifact_id, normalized_url, expires_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (context_id, entity_id, artifact["artifact_id"] if artifact else None,
                 canonicalize_url(url), (now + timedelta(hours=2)).isoformat(), now.isoformat()),
            )
        return _envelope({"context_id": context_id, "url": url, "expires_in": 7200})

    @app.patch("/v1/entities/{entity_id}/action")
    async def entity_action(request: Request, entity_id: str):
        authorized(request, extension_ok=False)
        body = await request.json()
        action = str(body.get("action") or "")
        if action not in {"snooze", "dismiss", "review"}:
            raise ValueError("Unknown entity action")
        now = utc_now()
        snoozed_until = (now + timedelta(hours=min(168, max(1, int(body.get("hours") or 24))))).isoformat() if action == "snooze" else None
        with database(config.database) as connection:
            if not get_entity(connection, entity_id):
                raise ValueError(f"Unknown entity: {entity_id}")
            connection.execute(
                """
                INSERT INTO entity_action_state(entity_id, action, reason, note, snoozed_until, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(entity_id) DO UPDATE SET action=excluded.action, reason=excluded.reason,
                    note=excluded.note, snoozed_until=excluded.snoozed_until, updated_at=excluded.updated_at
                """,
                (entity_id, action, body.get("reason"), body.get("note"), snoozed_until, now.isoformat()),
            )
        return _envelope({"entity_id": entity_id, "action": action, "snoozed_until": snoozed_until})

    @app.get("/v1/context/resolve")
    async def resolve_context(request: Request, url: str):
        authorized(request)
        normalized = canonicalize_url(url)
        with database(config.database) as connection:
            context = connection.execute(
                "SELECT * FROM apply_contexts WHERE normalized_url=? AND expires_at>? ORDER BY created_at DESC LIMIT 1",
                (normalized, utc_now().isoformat()),
            ).fetchone()
            if context:
                return _envelope({"entity_id": context["entity_id"], "context_id": context["context_id"], "ambiguous": False})
            rows = connection.execute(
                "SELECT e.entity_id FROM job_entities e JOIN jobs j ON j.job_key=e.canonical_job_key "
                "WHERE j.url=? OR j.apply_url=? LIMIT 3", (url, url),
            ).fetchall()
        return _envelope({"candidates": [row["entity_id"] for row in rows], "ambiguous": len(rows) > 1})

    return app


def start_local_api(config: AppConfig) -> LocalApiHandle:
    port = config.localhost_port or _free_port()
    if _port_in_use(port):
        raise RuntimeError(f"FreshApply local API port {port} is already in use")
    interrupt_running_tasks(config)
    token = os.environ.get("FRESHAPPLY_SESSION_TOKEN") or secrets.token_urlsafe(32)
    token_path = config.database.parent / "session-token"
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(token, encoding="utf-8")
    app = create_app(config, token)
    uvicorn_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    server = uvicorn.Server(uvicorn_config)
    thread = threading.Thread(target=server.run, name="freshapply-local-api", daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    if not server.started:
        raise RuntimeError("FreshApply local API failed to start")
    return LocalApiHandle(server, thread, port)
