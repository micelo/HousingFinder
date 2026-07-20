from fastapi import FastAPI

from app.routers import filters, health


def create_app() -> FastAPI:
    app = FastAPI(title="HouseWatcher")
    app.include_router(health.router)
    app.include_router(filters.router)
    return app


app = create_app()
