from __future__ import annotations

from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from pathlib import Path
import secrets
import threading
from urllib.parse import urlparse

from .config import AppConfig, load_vault
from .models import utc_now
from .storage import database, get_entity, update_application


ALWAYS_PAUSE = {
    "salary", "compensation", "work authorization", "visa", "sponsorship",
    "legal declaration", "demographic", "gender", "race", "ethnicity",
    "disability", "veteran", "relocation", "notice period", "knockout",
}


def _profile_payload(config: AppConfig, entity_id: str) -> dict:
    vault = load_vault(config.career_vault)
    with database(config.database) as connection:
        entity = get_entity(connection, entity_id)
        artifact = connection.execute(
            "SELECT * FROM resume_artifacts WHERE entity_id = ? AND status = 'approved' "
            "ORDER BY updated_at DESC LIMIT 1",
            (entity_id,),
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
        "email": identity.get("email"),
        "phone": identity.get("phone"),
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
        "approved_answers": safe_answers,
        "always_pause": sorted(ALWAYS_PAUSE),
        "paused_answer_keys": paused_answers,
        "resume": {
            "artifact_id": artifact["artifact_id"] if artifact else None,
            "pdf_path": artifact["pdf_path"] if artifact else None,
            "content_hash": artifact["content_hash"] if artifact else None,
            "outreach_path": outreach_path,
        },
    }


class _ApiServer(ThreadingHTTPServer):
    config: AppConfig
    session_token: str


class _Handler(BaseHTTPRequestHandler):
    server: _ApiServer

    def log_message(self, format: str, *args) -> None:
        return

    def _headers(self, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def _json(self, value: dict, status: int = 200) -> None:
        self._headers(status)
        self.wfile.write(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))

    def _authorized(self) -> bool:
        supplied = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        return hmac.compare_digest(supplied, self.server.session_token)

    def _body(self) -> dict:
        length = min(int(self.headers.get("Content-Length", "0") or 0), 1_000_000)
        return json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

    def do_OPTIONS(self) -> None:
        self._headers(204)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/health":
            self._json({"ok": True})
            return
        if not self._authorized():
            self._json({"error": "unauthorized"}, 401)
            return
        if path.startswith("/v1/entity/") and path.endswith("/application-profile"):
            entity_id = path.split("/")[3]
            try:
                self._json(_profile_payload(self.server.config, entity_id))
            except ValueError as exc:
                self._json({"error": str(exc)}, 404)
            return
        self._json({"error": "not_found"}, 404)

    def do_POST(self) -> None:
        if not self._authorized():
            self._json({"error": "unauthorized"}, 401)
            return
        path = urlparse(self.path).path
        try:
            body = self._body()
            entity_id = str(body.get("entity_id") or "")
            if path == "/v1/application/start":
                with database(self.server.config.database) as connection:
                    if not get_entity(connection, entity_id):
                        raise ValueError(f"Unknown entity: {entity_id}")
                    application_id = update_application(
                        connection,
                        entity_id=entity_id,
                        state="applying",
                        resume_artifact_id=body.get("resume_artifact_id"),
                        apply_url=body.get("url"),
                        observed_at=utc_now(),
                    )
                self._json({"application_id": application_id, "state": "applying"})
                return
            if path == "/v1/application/confirm-submitted":
                if body.get("confirmed") is not True:
                    self._json({"error": "explicit_confirmation_required"}, 409)
                    return
                required_receipt = {"url", "timestamp", "resume_hash", "answer_snapshot"}
                receipt = body.get("receipt") or {}
                missing = sorted(required_receipt - set(receipt))
                missing = sorted(set(missing) | {
                    key for key in {"url", "timestamp", "resume_hash"} if not receipt.get(key)
                })
                if missing:
                    self._json({"error": "incomplete_receipt", "missing": missing}, 400)
                    return
                with database(self.server.config.database) as connection:
                    application_id = update_application(
                        connection,
                        entity_id=entity_id,
                        state="submitted",
                        application_id=body.get("application_id"),
                        receipt=receipt,
                        observed_at=utc_now(),
                        confirmed_submitted=True,
                    )
                self._json({"application_id": application_id, "state": "submitted"})
                return
            self._json({"error": "not_found"}, 404)
        except (ValueError, json.JSONDecodeError) as exc:
            self._json({"error": str(exc)}, 400)


def start_local_api(config: AppConfig) -> _ApiServer:
    token = os.environ.get("FRESHAPPLY_SESSION_TOKEN") or secrets.token_urlsafe(32)
    token_path = config.database.parent / "session-token"
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(token, encoding="utf-8")
    server = _ApiServer(("127.0.0.1", config.localhost_port), _Handler)
    server.config = config
    server.session_token = token
    thread = threading.Thread(target=server.serve_forever, name="freshapply-local-api", daemon=True)
    thread.start()
    return server
