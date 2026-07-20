import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import get_settings
from app.routers import filters, health, notifications
from app.services.telegram_service import TelegramService
from app.worker import Worker

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    telegram = TelegramService(settings)
    app.state.telegram = telegram

    try:
        me = await telegram.get_me()
        logger.info("Connected to Telegram bot @%s", me.get("username"))
        await telegram.send_text("✅ HouseWatcher started and connected.")
    except Exception:
        logger.exception("Could not reach Telegram on startup — check TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID")

    worker = Worker(telegram=telegram, settings=settings)
    worker_task = asyncio.create_task(worker.run_forever())

    yield

    worker_task.cancel()
    await telegram.aclose()


def create_app() -> FastAPI:
    app = FastAPI(title="HouseWatcher", lifespan=lifespan)
    app.include_router(health.router)
    app.include_router(notifications.router)
    app.include_router(filters.router)
    return app


app = create_app()
