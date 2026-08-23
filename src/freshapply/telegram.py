from __future__ import annotations

import json
import os
from pathlib import Path
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .config import AppConfig
from .ingest import ingest_file, ingest_text
from .models import utc_now
from .storage import (
    database,
    mark_notification,
    pending_notifications,
    queue_notification,
)


class TelegramBot:
    def __init__(self, config: AppConfig):
        token = os.environ.get("FRESHAPPLY_TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            raise ValueError("Telegram is enabled but FRESHAPPLY_TELEGRAM_BOT_TOKEN is not set")
        if not config.telegram.chat_id:
            raise ValueError("Telegram is enabled but telegram.chat_id is missing")
        self.config = config
        self.token = token
        self.chat_id = str(config.telegram.chat_id)
        self.base_url = f"https://api.telegram.org/bot{token}"
        self.offset = 0

    def _call(self, method: str, data: dict) -> dict:
        request = Request(
            f"{self.base_url}/{method}",
            data=urlencode(data).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urlopen(request, timeout=max(35, self.config.telegram.poll_timeout_seconds + 5)) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except Exception:
            raise RuntimeError("Telegram transport failed") from None
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram API error: {payload.get('description', 'unknown')}")
        return payload

    def send(self, text: str) -> None:
        for start in range(0, len(text), 3900):
            self._call("sendMessage", {"chat_id": self.chat_id, "text": text[start:start + 3900]})

    def poll_inbound(self) -> list[dict]:
        payload = self._call(
            "getUpdates",
            {
                "offset": self.offset,
                "timeout": self.config.telegram.poll_timeout_seconds,
                "allowed_updates": json.dumps(["message"]),
            },
        )
        accepted = []
        for update in payload.get("result", []):
            self.offset = max(self.offset, int(update["update_id"]) + 1)
            message = update.get("message") or {}
            if str((message.get("chat") or {}).get("id")) != self.chat_id:
                continue
            text = str(message.get("text") or message.get("caption") or "").strip()
            document = message.get("document") or {}
            photos = message.get("photo") or []
            if text or document or photos:
                accepted.append({
                    "message_id": message.get("message_id"),
                    "text": text,
                    "file_id": document.get("file_id") or (photos[-1].get("file_id") if photos else None),
                    "file_name": document.get("file_name") or (f"telegram-{message.get('message_id')}.jpg" if photos else None),
                    "is_photo": bool(photos and not document),
                })
        return accepted

    def download_file(self, file_id: str, file_name: str) -> Path:
        metadata = self._call("getFile", {"file_id": file_id})
        remote_path = metadata["result"]["file_path"]
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(file_name).name)
        destination = self.config.database.parent / "inbox" / safe_name
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            with urlopen(f"https://api.telegram.org/file/bot{self.token}/{remote_path}", timeout=35) as response:
                destination.write_bytes(response.read())
        except Exception:
            raise RuntimeError("Telegram file download failed") from None
        return destination


def queue_scan_notifications(config: AppConfig, scan_result: dict) -> int:
    queued = 0
    with database(config.database) as connection:
        for item in scan_result.get("notable", []):
            if item.get("event") not in {"new", "changed", "reopened"}:
                continue
            if item.get("event") == "changed" and not item.get("significant_change", False):
                continue
            if item.get("bucket") not in {"A", "B"} or not item.get("entity_id"):
                continue
            if queue_notification(
                connection,
                entity_id=item["entity_id"],
                version_hash=item["version_hash"],
                channel="telegram",
                kind=item["bucket"],
                payload=item,
            ):
                queued += 1
    return queued


def queue_deadline_notifications(config: AppConfig) -> int:
    queued = 0
    with database(config.database) as connection:
        rows = connection.execute(
            """
            SELECT e.entity_id, j.content_hash, j.company, j.title, j.location, j.url, j.deadline_at
            FROM job_entities e JOIN jobs j ON j.job_key = e.canonical_job_key
            WHERE j.status = 'active' AND j.deadline_at IS NOT NULL
              AND julianday(j.deadline_at) - julianday('now') BETWEEN 0 AND 3
            """
        ).fetchall()
        for row in rows:
            payload = dict(row)
            payload.update({"bucket": "DEADLINE", "score": "-"})
            if queue_notification(
                connection,
                entity_id=row["entity_id"],
                version_hash=row["content_hash"],
                channel="telegram",
                kind="deadline_3d",
                payload=payload,
            ):
                queued += 1
    return queued


def _format_job(item: dict) -> str:
    return (
        f"[{item.get('bucket')}] {item.get('score')}/100 - {item.get('title')}\n"
        f"{item.get('company') or 'Unknown company'} - {item.get('location') or 'Location to verify'}\n"
        f"{item.get('url')}\nEntity: {item.get('entity_id')}"
    )


def flush_notifications(config: AppConfig, bot: TelegramBot, kind: str) -> int:
    with database(config.database) as connection:
        pending = pending_notifications(connection, channel="telegram", kind=kind, limit=50)
    if not pending:
        return 0
    if kind == "A":
        sent_ids = []
        for notification in pending:
            try:
                bot.send("FreshApply high-fit alert\n\n" + _format_job(notification["payload"]))
            except Exception:
                break
            sent_ids.append(notification["notification_id"])
    else:
        header = "FreshApply deadline alert" if kind == "deadline_3d" else "FreshApply B digest"
        body = header + "\n\n" + "\n\n".join(
            _format_job(notification["payload"]) for notification in pending
        )
        bot.send(body)
        sent_ids = [notification["notification_id"] for notification in pending]
    with database(config.database) as connection:
        mark_notification(connection, sent_ids, status="sent", sent_at=utc_now())
    return len(sent_ids)


def handle_inbound(config: AppConfig, bot: TelegramBot) -> int:
    count = 0
    for message in bot.poll_inbound():
        try:
            if message.get("file_id"):
                path = bot.download_file(message["file_id"], message["file_name"])
                if message.get("is_photo"):
                    bot.send(f"Saved the screenshot locally at {path.name}. Send the job text or public link so it can be grounded without guessing from pixels.")
                    continue
                result = ingest_file(config, path, source_name="telegram")
            else:
                result = ingest_text(config, message["text"], source_name="telegram")
            entity = result["jobs"][0]["entity_id"] if result["jobs"] else "unknown"
            bot.send(f"Imported for review. Entity: {entity}")
            count += 1
        except ValueError:
            bot.send("Send a public job link, optionally with pasted job text. FreshApply will not open restricted pages or use account cookies.")
    return count
