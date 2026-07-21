"""Entrypoint for the headless housing-monitor daemon.

Commands:
    python -m app.main run          start the daemon (default)
    python -m app.main once         run a single cycle and exit
    python -m app.main healthcheck  exit 0 when the service is healthy
    python -m app.main providers    print provider health and exit
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import signal
import sys

from sqlalchemy import text

from app.config import AppConfig, Secrets, get_config, get_secrets
from app.database import dispose_engine, init_engine, session_scope
from app.logging import configure_logging, get_logger
from app.repositories.provider_repository import CycleRepository, ProviderRepository
from app.scheduler import MonitorScheduler
from app.services.search_service import SearchService
from app.telegram.client import TelegramClient, TelegramError
from app.telegram.commands import CommandHandler

logger = get_logger(__name__)

# Health is stale if no cycle finished in this many scheduler intervals.
HEALTH_STALE_INTERVALS = 3


def _bootstrap() -> tuple[AppConfig, Secrets]:
    secrets = get_secrets()
    configure_logging(secrets.log_level, secrets.json_logs)
    config = get_config()
    init_engine(secrets.database_url)
    return config, secrets


async def _verify_telegram(client: TelegramClient, config: AppConfig) -> None:
    if not config.telegram.enabled:
        return
    try:
        me = await client.get_me()
        logger.info("telegram.connected", username=me.get("username"))
    except TelegramError as exc:
        # Not fatal: the search loop is still useful and Telegram may recover.
        logger.error("telegram.unreachable", error=str(exc))


async def cmd_run() -> int:
    config, secrets = _bootstrap()
    telegram = TelegramClient(secrets.telegram_bot_token, timeout_seconds=config.http_timeout_seconds)
    await _verify_telegram(telegram, config)

    search_service = SearchService(config, secrets, telegram)
    handler = CommandHandler(telegram, config, secrets, trigger_search=None)
    scheduler = MonitorScheduler(config, secrets, search_service, handler)
    # /search must go through the lock, like any scheduled cycle.
    handler._trigger_search = scheduler.run_cycle_locked

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, scheduler.request_shutdown)

    scheduler.start()
    logger.info("service.started", providers=config.enabled_providers())

    if config.scheduler.run_on_startup:
        asyncio.create_task(scheduler.run_cycle_locked())

    try:
        await scheduler.wait_for_shutdown()
    finally:
        logger.info("service.stopping")
        await scheduler.shutdown()
        await telegram.aclose()
        await dispose_engine()
    return 0


async def cmd_once() -> int:
    config, secrets = _bootstrap()
    telegram = TelegramClient(secrets.telegram_bot_token, timeout_seconds=config.http_timeout_seconds)
    await _verify_telegram(telegram, config)
    try:
        search_service = SearchService(config, secrets, telegram)
        scheduler = MonitorScheduler(config, secrets, search_service)
        stats = await scheduler.run_cycle_locked()
        logger.info("once.finished", **{k: v for k, v in stats.items() if k != "errors"})
        for error in stats.get("errors", []):
            logger.warning("once.provider_error", detail=error)
    finally:
        await telegram.aclose()
        await dispose_engine()
    return 0


async def cmd_healthcheck() -> int:
    """Exit 0 when the database is reachable and cycles are running."""
    config, _ = _bootstrap()
    try:
        async with session_scope() as session:
            await session.execute(text("SELECT 1"))
            last = await CycleRepository(session).last_success_at()
    except Exception as exc:
        print(f"unhealthy: database unreachable: {exc}", file=sys.stderr)
        return 1
    finally:
        await dispose_engine()

    if last is None:
        # Fresh deployment: no cycle has completed yet, which is not a failure.
        print("healthy: no cycle completed yet")
        return 0

    max_age = dt.timedelta(minutes=config.scheduler.interval_minutes * HEALTH_STALE_INTERVALS)
    age = dt.datetime.now(dt.UTC) - last
    if age > max_age:
        print(f"unhealthy: last cycle {age.total_seconds() / 60:.1f} min ago", file=sys.stderr)
        return 1
    print(f"healthy: last cycle {age.total_seconds() / 60:.1f} min ago")
    return 0


async def cmd_providers() -> int:
    _bootstrap()
    try:
        async with session_scope() as session:
            health = await ProviderRepository(session).all()
        if not health:
            print("no provider health recorded yet")
        for h in sorted(health, key=lambda x: x.provider):
            state = "enabled" if h.enabled else ("auto-disabled" if h.auto_disabled else "muted")
            print(
                f"{h.provider:<16} {state:<14} failures={h.consecutive_failures} "
                f"avg_ms={h.average_response_time_ms or 0:.0f} last_error={h.last_error or '-'}"
            )
    finally:
        await dispose_engine()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="housing-monitor", description=__doc__)
    parser.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=["run", "once", "healthcheck", "providers"],
    )
    args = parser.parse_args()

    runners = {
        "run": cmd_run,
        "once": cmd_once,
        "healthcheck": cmd_healthcheck,
        "providers": cmd_providers,
    }
    try:
        return asyncio.run(runners[args.command]())
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
