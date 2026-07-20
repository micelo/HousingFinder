from datetime import datetime, timezone

from fastapi import APIRouter, Depends

from app.dependencies import get_telegram_service
from app.models import Listing
from app.services.telegram_service import TelegramService

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.post("/test")
async def send_test_notification(telegram: TelegramService = Depends(get_telegram_service)) -> dict:
    """Sends a plain test message, to confirm the bot/chat connection works."""
    await telegram.send_text("🔔 Test notification from HouseWatcher.")
    return {"status": "sent"}


@router.post("/test-listing")
async def send_test_listing(telegram: TelegramService = Depends(get_telegram_service)) -> dict:
    """Sends a fake listing through the full formatting path, so you can see
    what a real match will look like once scrapers are wired up."""
    listing = Listing(
        id="test-1",
        source="example.ch",
        title="Charming 3.5-room apartment",
        url="https://example.ch/listing/123",
        location="Zürich, ZH",
        price_chf=2100,
        rooms=3.5,
        size_sqm=78,
        published_at=datetime.now(timezone.utc),
    )
    await telegram.send_listing(listing, matched_filter="default")
    return {"status": "sent", "listing": listing}
