"""APScheduler-driven cycle runner with a database-backed lock.

Two independent guards prevent overlapping work:
  * `max_instances=1` + `coalesce` stops this process from double-running.
  * the `SchedulerLock` row stops *other replicas* from running at the
    same time, and is stolen automatically if a holder dies.
"""

from __future__ import annotations

import asyncio
import os
import socket
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.config import AppConfig, Secrets
from app.database import session_scope
from app.logging import get_logger
from app.repositories.provider_repository import LockRepository, StateRepository
from app.services.search_service import SearchService
from app.telegram.commands import PAUSED_KEY, CommandHandler

logger = get_logger(__name__)

CYCLE_LOCK = "search_cycle"


class MonitorScheduler:
    def __init__(
        self,
        config: AppConfig,
        secrets: Secrets,
        search_service: SearchService,
        command_handler: CommandHandler | None = None,
    ) -> None:
        self.config = config
        self.secrets = secrets
        self.search_service = search_service
        self.command_handler = command_handler
        self.scheduler = AsyncIOScheduler(timezone="UTC")
        self.holder = f"{socket.gethostname()}:{os.getpid()}"
        self._shutdown = asyncio.Event()

    async def run_cycle_locked(self) -> dict[str, Any]:
        """Run one cycle if we can take the lock and are not paused."""
        async with session_scope() as session:
            if await StateRepository(session).get_bool(PAUSED_KEY):
                logger.info("cycle.skipped.paused")
                return {}

        async with session_scope() as session:
            acquired = await LockRepository(session).acquire(
                CYCLE_LOCK, self.holder, self.config.scheduler.lock_stale_after_minutes
            )
        if not acquired:
            logger.info("cycle.skipped.locked", holder=self.holder)
            return {}

        heartbeat = asyncio.create_task(self._heartbeat())
        try:
            return await self.search_service.run_cycle()
        except Exception:
            logger.exception("cycle.failed")
            return {}
        finally:
            heartbeat.cancel()
            try:
                async with session_scope() as session:
                    await LockRepository(session).release(CYCLE_LOCK, self.holder)
            except Exception:
                logger.exception("cycle.lock_release_failed")

    async def _heartbeat(self) -> None:
        """Keep the lock fresh so a long cycle is not judged abandoned."""
        interval = max(30, self.config.scheduler.lock_stale_after_minutes * 60 // 3)
        try:
            while True:
                await asyncio.sleep(interval)
                async with session_scope() as session:
                    await LockRepository(session).heartbeat(CYCLE_LOCK, self.holder)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("cycle.heartbeat_failed")

    async def poll_commands(self) -> None:
        if self.command_handler is None:
            return
        try:
            await self.command_handler.poll_once()
        except Exception:
            logger.exception("commands.poll_cycle_failed")

    def start(self) -> None:
        self.scheduler.add_job(
            self.run_cycle_locked,
            trigger=IntervalTrigger(minutes=self.config.scheduler.interval_minutes),
            id="search_cycle",
            name="Housing search cycle",
            max_instances=1,
            coalesce=True,  # a backlog collapses into a single run
            misfire_grace_time=300,
        )
        if self.command_handler is not None and self.config.telegram.poll_commands:
            self.scheduler.add_job(
                self.poll_commands,
                trigger=IntervalTrigger(seconds=20),
                id="telegram_commands",
                name="Telegram command polling",
                max_instances=1,
                coalesce=True,
            )
        self.scheduler.start()
        logger.info(
            "scheduler.started",
            interval_minutes=self.config.scheduler.interval_minutes,
            holder=self.holder,
        )

    async def wait_for_shutdown(self) -> None:
        await self._shutdown.wait()

    def request_shutdown(self) -> None:
        self._shutdown.set()

    async def shutdown(self) -> None:
        """Stop accepting jobs, then release the lock we may still hold."""
        if self.scheduler.running:
            self.scheduler.shutdown(wait=True)
        try:
            async with session_scope() as session:
                await LockRepository(session).release(CYCLE_LOCK, self.holder)
        except Exception:
            logger.warning("scheduler.shutdown_lock_release_failed")
        logger.info("scheduler.stopped")
