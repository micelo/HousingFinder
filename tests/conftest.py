from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
import pytest_asyncio

from app import database
from app.config import AppConfig, ProviderConfig, SearchFilters, Secrets, load_app_config
from app.providers.base import RawListing

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def app_config() -> AppConfig:
    config = load_app_config(Path(__file__).resolve().parents[1] / "config.example.yaml")
    # Tests must never reach the network for geo lookups.
    config.geo.nominatim_enabled = False
    config.geo.transport_api_enabled = False
    config.telegram.poll_commands = False
    return config


@pytest.fixture
def filters(app_config: AppConfig) -> SearchFilters:
    return app_config.search


@pytest.fixture
def secrets() -> Secrets:
    return Secrets(
        telegram_bot_token="123:TEST",
        telegram_chat_id="99",
        database_url="sqlite+aiosqlite:///:memory:",
        config_file=Path("config.example.yaml"),
    )


@pytest.fixture
def provider_config() -> ProviderConfig:
    return ProviderConfig(enabled=True, requests_per_minute=600, max_pages=2)


@pytest_asyncio.fixture
async def db():
    """Fresh in-memory database per test."""
    # A shared cache URI keeps one in-memory DB across pooled connections.
    database.init_engine("sqlite+aiosqlite:///file:testdb?mode=memory&cache=shared&uri=true")
    await database.create_all()
    try:
        yield database
    finally:
        await database.dispose_engine()


def make_listing(**overrides) -> RawListing:
    """A listing that passes every mandatory filter by default."""
    base = {
        "provider": "flatfox",
        "provider_listing_id": "1001",
        "canonical_url": "https://flatfox.ch/en/flat/test/1001/",
        "title": "Bright studio near EPFL",
        "monthly_base_rent_chf": 950.0,
        "monthly_additional_costs_chf": 50.0,
        "property_type": "studio",
        "room_count": 1.0,
        "available_from": dt.date(2026, 9, 1),
        "available_until": dt.date(2027, 6, 30),
        "address": "Route Cantonale 1",
        "postal_code": "1015",
        "city": "Ecublens",
        "latitude": 46.5210,
        "longitude": 6.5660,
    }
    base.update(overrides)
    return RawListing(**base)
