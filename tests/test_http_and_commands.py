"""HTTP safety guards, rate limiting, and Telegram command authorisation."""

from __future__ import annotations

import time

import httpx
import pytest
import respx
from sqlalchemy import select

from app.http import (
    BlockedRequestError,
    HttpFetcher,
    RateLimiter,
    ResponseTooLargeError,
    SSRFError,
    assert_url_allowed,
)
from app.database import session_scope
from app.models.listing import Listing
from app.models.provider import ProviderHealth
from app.telegram.client import TelegramClient
from app.telegram.commands import PAUSED_KEY, CommandHandler
from app.repositories.provider_repository import StateRepository

API = "https://api.telegram.org/bot123:TEST"


# ---- SSRF / URL allowlist ---------------------------------------------


def test_rejects_host_outside_allowlist():
    with pytest.raises(SSRFError, match="allowlist"):
        assert_url_allowed("https://evil.example/x", {"flatfox.ch"})


def test_rejects_non_https_scheme():
    with pytest.raises(SSRFError, match="non-https"):
        assert_url_allowed("http://flatfox.ch/x", {"flatfox.ch"})


def test_rejects_localhost_even_if_allowlisted():
    """An allowlisted name that resolves internally must still be refused."""
    with pytest.raises(SSRFError):
        assert_url_allowed("https://localhost/x", {"localhost"})


def test_allows_a_legitimate_provider_host():
    assert_url_allowed("https://flatfox.ch/api/v1/public-listing/", {"flatfox.ch"})


# ---- rate limiting ----------------------------------------------------


async def test_rate_limiter_spaces_requests_deterministically():
    limiter = RateLimiter(rate_per_minute=600)  # 100 ms apart
    started = time.monotonic()
    for _ in range(3):
        await limiter.acquire()
    elapsed = time.monotonic() - started
    # First call is immediate; the next two wait ~100 ms each.
    assert elapsed >= 0.18


def test_rate_limiter_rejects_invalid_rate():
    with pytest.raises(ValueError):
        RateLimiter(rate_per_minute=0)


# ---- fetcher behaviour -------------------------------------------------


@respx.mock
async def test_fetcher_raises_blocked_on_403():
    respx.get("https://flatfox.ch/x").mock(return_value=httpx.Response(403))
    fetcher = HttpFetcher(
        user_agent="t", allowed_hosts={"flatfox.ch"}, requests_per_minute=6000,
        client=httpx.AsyncClient(),
    )
    with pytest.raises(BlockedRequestError):
        await fetcher.get("https://flatfox.ch/x")


@respx.mock
async def test_fetcher_raises_blocked_on_429():
    respx.get("https://flatfox.ch/x").mock(return_value=httpx.Response(429))
    fetcher = HttpFetcher(
        user_agent="t", allowed_hosts={"flatfox.ch"}, requests_per_minute=6000,
        client=httpx.AsyncClient(),
    )
    with pytest.raises(BlockedRequestError):
        await fetcher.get("https://flatfox.ch/x")


@respx.mock
async def test_fetcher_enforces_response_size_cap():
    respx.get("https://flatfox.ch/big").mock(return_value=httpx.Response(200, content=b"x" * 5000))
    fetcher = HttpFetcher(
        user_agent="t", allowed_hosts={"flatfox.ch"}, requests_per_minute=6000,
        max_response_bytes=1000, client=httpx.AsyncClient(),
    )
    with pytest.raises(ResponseTooLargeError):
        await fetcher.get("https://flatfox.ch/big")


@respx.mock
async def test_fetcher_counts_requests():
    respx.get("https://flatfox.ch/x").mock(return_value=httpx.Response(200, json={}))
    fetcher = HttpFetcher(
        user_agent="t", allowed_hosts={"flatfox.ch"}, requests_per_minute=6000,
        client=httpx.AsyncClient(),
    )
    await fetcher.get("https://flatfox.ch/x")
    await fetcher.get("https://flatfox.ch/x")
    assert fetcher.requests_made == 2


# ---- Telegram commands -------------------------------------------------


@pytest.fixture
def handler(app_config, secrets) -> CommandHandler:
    app_config.telegram.poll_commands = True
    client = TelegramClient("123:TEST", client=httpx.AsyncClient(base_url=API, timeout=5))
    return CommandHandler(client, app_config, secrets)


def _message(text: str, chat_id: int) -> dict:
    return {"update_id": 1, "message": {"chat": {"id": chat_id}, "text": text}}


@respx.mock
async def test_pause_and_resume_from_admin_chat(db, handler):
    respx.post(f"{API}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
    )
    # secrets.telegram_chat_id is "99", so 99 is the admin.
    await handler._dispatch(_message("/pause", 99))
    async with session_scope() as session:
        assert await StateRepository(session).get_bool(PAUSED_KEY) is True

    await handler._dispatch(_message("/resume", 99))
    async with session_scope() as session:
        assert await StateRepository(session).get_bool(PAUSED_KEY) is False


@respx.mock
async def test_non_admin_cannot_pause(db, handler):
    route = respx.post(f"{API}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
    )
    await handler._dispatch(_message("/pause", 12345))

    async with session_scope() as session:
        assert await StateRepository(session).get_bool(PAUSED_KEY) is False
    assert "Not authorised" in route.calls[0].request.content.decode()


@respx.mock
async def test_ignore_button_marks_listing_ignored(db, handler):
    respx.post(f"{API}/answerCallbackQuery").mock(return_value=httpx.Response(200, json={"ok": True, "result": True}))
    async with session_scope() as session:
        session.add(
            Listing(
                provider="flatfox", provider_listing_id="1",
                canonical_url="https://flatfox.ch/en/flat/a/1/", title="x", content_hash="h",
            )
        )

    await handler._handle_callback(
        {"id": "cb1", "data": "ignore:1", "message": {"chat": {"id": 99}}}
    )

    async with session_scope() as session:
        listing = (await session.scalars(select(Listing))).one()
        assert listing.ignored is True


@respx.mock
async def test_mute_button_disables_provider(db, handler):
    respx.post(f"{API}/answerCallbackQuery").mock(return_value=httpx.Response(200, json={"ok": True, "result": True}))

    await handler._handle_callback(
        {"id": "cb2", "data": "mute:flatfox", "message": {"chat": {"id": 99}}}
    )

    async with session_scope() as session:
        health = (await session.scalars(select(ProviderHealth))).one()
        assert health.provider == "flatfox"
        assert health.enabled is False


@respx.mock
async def test_non_admin_callback_is_refused(db, handler):
    route = respx.post(f"{API}/answerCallbackQuery").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": True})
    )
    async with session_scope() as session:
        session.add(
            Listing(
                provider="flatfox", provider_listing_id="1",
                canonical_url="https://flatfox.ch/en/flat/a/1/", title="x", content_hash="h",
            )
        )

    await handler._handle_callback({"id": "cb3", "data": "ignore:1", "message": {"chat": {"id": 5555}}})

    async with session_scope() as session:
        assert (await session.scalars(select(Listing))).one().ignored is False
    assert "Not authorised" in route.calls[0].request.content.decode()


@respx.mock
async def test_status_command_reports_state(db, handler):
    route = respx.post(f"{API}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
    )
    await handler._dispatch(_message("/status", 99))

    body = route.calls[0].request.content.decode()
    assert "HousingMonitor status" in body
    assert "Interval" in body


@respx.mock
async def test_update_offset_advances_so_updates_are_not_reprocessed(db, handler):
    respx.post(f"{API}/getUpdates").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": [
            {"update_id": 41, "message": {"chat": {"id": 99}, "text": "/help"}},
        ]})
    )
    respx.post(f"{API}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
    )

    await handler.poll_once()

    async with session_scope() as session:
        from app.telegram.commands import UPDATE_OFFSET_KEY

        assert await StateRepository(session).get(UPDATE_OFFSET_KEY) == "42"
