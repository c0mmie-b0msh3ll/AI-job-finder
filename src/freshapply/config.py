from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

from .models import SourcePolicy


@dataclass(slots=True)
class SourceConfig:
    kind: str
    board: str
    company: str
    enabled: bool = True
    settings: dict[str, Any] = field(default_factory=dict)
    policy: SourcePolicy = field(default_factory=SourcePolicy)


@dataclass(slots=True)
class Preferences:
    target_titles: list[str] = field(default_factory=list)
    locations: list[str] = field(default_factory=list)
    remote_ok: bool = True
    required_terms: list[str] = field(default_factory=list)
    excluded_terms: list[str] = field(default_factory=list)
    minimum_salary: float | None = None
    minimum_score: int = 60
    fresh_hours: int = 24
    strict_location: bool = False
    excluded_title_terms: list[str] = field(default_factory=list)
    minimum_title_match_score: int = 0
    maximum_required_years: int | None = None


@dataclass(slots=True)
class TelegramConfig:
    enabled: bool = False
    chat_id: str | None = None
    poll_timeout_seconds: int = 25
    digest_hours: list[int] = field(default_factory=lambda: [8, 18])


@dataclass(slots=True)
class AppConfig:
    database: Path
    output_directory: Path
    career_vault: Path
    request_timeout_seconds: int
    user_agent: str
    sources: list[SourceConfig]
    preferences: Preferences
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    localhost_port: int = 8765


def _resolved(base: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (base / path).resolve()


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path).resolve()
    raw: dict[str, Any] = json.loads(config_path.read_text(encoding="utf-8"))
    base = config_path.parent
    sources = []
    for source in raw.get("sources", []):
        source = dict(source)
        settings = dict(source.get("settings", {}))
        if settings.get("path"):
            settings["path"] = str(_resolved(base, settings["path"]))
        source["settings"] = settings
        policy_values = {
            "authoritative": bool(settings.get("authoritative", True)),
            "cadence_seconds": int(settings.get("cadence_seconds", 900)),
        }
        policy_values.update(source.get("policy") or {})
        source["policy"] = SourcePolicy(**policy_values)
        sources.append(SourceConfig(**source))
    preferences = Preferences(**raw.get("preferences", {}))
    return AppConfig(
        database=_resolved(base, raw.get("database", ".freshapply/freshapply.db")),
        output_directory=_resolved(
            base, raw.get("output_directory", ".freshapply/packets")
        ),
        career_vault=_resolved(base, raw.get("career_vault", "career_vault.json")),
        request_timeout_seconds=int(raw.get("request_timeout_seconds", 20)),
        user_agent=str(raw.get("user_agent", "FreshApply/0.1")),
        sources=sources,
        preferences=preferences,
        telegram=TelegramConfig(**raw.get("telegram", {})),
        localhost_port=int(raw.get("localhost_port", 8765)),
    )


def load_vault(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))
