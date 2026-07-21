"""Configuration: secrets from environment, search/provider settings from YAML.

Secrets (tokens, DB URL) never live in the YAML file so the YAML can be
committed and reviewed; only `.env` holds credentials.
"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# EPFL Lausanne campus (Esplanade), WGS84. Configurable via YAML.
EPFL_LATITUDE = 46.5191
EPFL_LONGITUDE = 6.5668


class AccommodationType(StrEnum):
    STUDIO = "studio"
    APARTMENT = "apartment"
    ROOM_IN_SHARED_FLAT = "room_in_shared_flat"
    SHARED_ACCOMMODATION = "shared_accommodation"
    HOUSE = "house"
    OTHER = "other"


DEFAULT_ACCEPTED_TYPES = [
    AccommodationType.STUDIO,
    AccommodationType.APARTMENT,
    AccommodationType.ROOM_IN_SHARED_FLAT,
    AccommodationType.SHARED_ACCOMMODATION,
]


class SearchFilters(BaseModel):
    """Mandatory and preferred search criteria.

    Mandatory criteria reject a listing outright; preferred criteria only
    influence the match score. Unknown/missing values never cause rejection
    (see matching_service) — they are recorded as unknown instead.
    """

    max_total_rent_chf: float = 1200
    min_rooms: float = 1
    max_rooms: float = 2
    include_studios: bool = True
    include_shared_rooms: bool = True
    accepted_types: list[AccommodationType] = Field(default_factory=lambda: list(DEFAULT_ACCEPTED_TYPES))

    epfl_radius_km: float = 10
    max_commute_minutes: int = 35
    epfl_latitude: float = EPFL_LATITUDE
    epfl_longitude: float = EPFL_LONGITUDE

    move_in_date: dt.date = dt.date(2026, 9, 1)
    desired_move_out_date: dt.date = dt.date(2026, 12, 31)
    # A listing whose tenancy ends before this is rejected outright.
    required_min_move_out_date: dt.date | None = None

    locations: list[str] = Field(
        default_factory=lambda: [
            "Lausanne",
            "Ecublens",
            "Renens",
            "Chavannes-près-Renens",
            "Saint-Sulpice",
            "Prilly",
            "Crissier",
            "Morges",
        ]
    )
    # When true, a listing inside epfl_radius_km is accepted even if its town
    # is not in `locations` (covers "other locations near EPFL").
    accept_any_town_within_radius: bool = True

    furnished_required: bool | None = None
    min_match_score_to_notify: int = 50

    @field_validator("locations")
    @classmethod
    def _non_empty_locations(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("search.locations must not be empty")
        return v

    @model_validator(mode="after")
    def _check_ranges(self) -> SearchFilters:
        if self.max_total_rent_chf <= 0:
            raise ValueError("search.max_total_rent_chf must be positive")
        if self.min_rooms > self.max_rooms:
            raise ValueError("search.min_rooms must be <= search.max_rooms")
        if self.desired_move_out_date <= self.move_in_date:
            raise ValueError("search.desired_move_out_date must be after search.move_in_date")
        if self.epfl_radius_km <= 0:
            raise ValueError("search.epfl_radius_km must be positive")
        return self


class SchedulerConfig(BaseModel):
    interval_minutes: int = Field(default=10, ge=1)
    # Guards against a hung provider wedging the whole cycle.
    provider_timeout_seconds: int = Field(default=120, ge=5)
    max_concurrent_providers: int = Field(default=4, ge=1)
    # A lock older than this is treated as abandoned by a crashed replica.
    lock_stale_after_minutes: int = Field(default=30, ge=2)
    run_on_startup: bool = True


class TelegramConfig(BaseModel):
    enabled: bool = True
    # Chat IDs allowed to run administrative commands. Empty => only TELEGRAM_CHAT_ID.
    admin_chat_ids: list[int] = Field(default_factory=list)
    send_photos: bool = True
    poll_commands: bool = True
    # Suppress repeat alerts of the same kind within this window.
    admin_alert_cooldown_minutes: int = Field(default=60, ge=1)


class ProviderConfig(BaseModel):
    enabled: bool = False
    # Deterministic pacing; see app/http.py. Not a random sleep.
    requests_per_minute: float = Field(default=30, gt=0)
    max_pages: int = Field(default=5, ge=1)
    # Consecutive failures before the provider is auto-disabled and an admin alerted.
    disable_after_consecutive_failures: int = Field(default=5, ge=1)
    # Overrides the global response cap; national sitemaps legitimately run
    # to tens of megabytes. Still bounded, never unlimited.
    max_response_bytes: int | None = Field(default=None, gt=0)
    options: dict[str, Any] = Field(default_factory=dict)


class GeoConfig(BaseModel):
    """Geocoding and public-transport routing.

    Both are optional and disabled by default: the basic version relies on
    coordinates supplied by the providers plus a built-in postcode table,
    so no external API is required and no paid API is ever needed.
    """

    nominatim_enabled: bool = False
    nominatim_url: str = "https://nominatim.openstreetmap.org/search"
    nominatim_requests_per_minute: float = Field(default=30, gt=0)

    transport_api_enabled: bool = False
    transport_api_url: str = "https://transport.opendata.ch/v1/connections"
    transport_requests_per_minute: float = Field(default=20, gt=0)
    # Fallback when routing is unavailable: minutes of transit per km, plus overhead.
    commute_minutes_per_km: float = 3.0
    commute_fixed_overhead_minutes: float = 8.0


class AppConfig(BaseModel):
    """Root of the YAML configuration file."""

    search: SearchFilters = Field(default_factory=SearchFilters)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    geo: GeoConfig = Field(default_factory=GeoConfig)
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)

    user_agent: str = (
        "HousingMonitorBot/0.1 (+https://github.com/micelo/HousingFinder; personal housing search)"
    )
    http_timeout_seconds: float = 20.0
    # Hard cap on any single response we will buffer, to bound memory.
    max_response_bytes: int = 8 * 1024 * 1024

    def provider(self, name: str) -> ProviderConfig:
        return self.providers.get(name, ProviderConfig(enabled=False))

    def enabled_providers(self) -> list[str]:
        return sorted(name for name, cfg in self.providers.items() if cfg.enabled)


class Secrets(BaseSettings):
    """Credentials and deployment settings, from environment / .env only."""

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    database_url: str = "postgresql+psycopg://housing:housing@localhost:5432/housing"
    log_level: str = "INFO"
    json_logs: bool = True
    config_file: Path = Path("config.yaml")

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @field_validator("database_url")
    @classmethod
    def _normalize_driver(cls, v: str) -> str:
        # SQLAlchemy needs an explicit async-capable driver; accept plain
        # postgres:// URLs from hosting providers and upgrade them.
        if v.startswith("postgres://"):
            v = v.replace("postgres://", "postgresql://", 1)
        if v.startswith("postgresql://"):
            v = v.replace("postgresql://", "postgresql+psycopg://", 1)
        return v


def load_app_config(path: Path) -> AppConfig:
    """Read and validate the YAML config; fall back to defaults if absent."""
    if not path.exists():
        return AppConfig()
    with path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must contain a YAML mapping at the top level")
    return AppConfig.model_validate(raw)


@lru_cache
def get_secrets() -> Secrets:
    return Secrets()


@lru_cache
def get_config() -> AppConfig:
    return load_app_config(get_secrets().config_file)
