import asyncio
import logging

from app.config import Settings
from app.filters_store import list_filters
from app.scrapers.base import BaseScraper
from app.services.telegram_service import TelegramService

logger = logging.getLogger(__name__)


class Worker:
    """Polls every configured scraper on an interval and notifies on filter matches.

    No scrapers are registered yet (that's the "leave for later" part) —
    once app/scrapers/* has real implementations, add them to `scrapers`
    below and this loop will pick them up as-is.
    """

    def __init__(self, telegram: TelegramService, settings: Settings, scrapers: list[BaseScraper] | None = None):
        self._telegram = telegram
        self._settings = settings
        self._scrapers = scrapers or []

    async def run_forever(self) -> None:
        while True:
            try:
                await self._run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Error during polling cycle")
            await asyncio.sleep(self._settings.poll_interval_seconds)

    async def _run_once(self) -> None:
        if not self._scrapers:
            logger.debug("No scrapers configured yet; skipping cycle")
            return

        filters = list_filters()
        for scraper in self._scrapers:
            listings = await scraper.fetch_listings()
            for listing in listings:
                for filter_settings in filters:
                    if filter_settings.matches(listing):
                        await self._telegram.send_listing(listing, matched_filter=filter_settings.name)
                        break
