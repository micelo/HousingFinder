from fastapi import APIRouter, HTTPException

from app.filters_store import delete_filter, list_filters, upsert_filter
from app.models import FilterSettings

router = APIRouter(prefix="/filters", tags=["filters"])


@router.get("")
async def get_filters() -> list[FilterSettings]:
    return list_filters()


@router.put("/{name}")
async def set_filter(name: str, filter_settings: FilterSettings) -> dict:
    if filter_settings.name != name:
        raise HTTPException(status_code=400, detail="name in path and body must match")
    upsert_filter(filter_settings)
    return {"status": "ok"}


@router.delete("/{name}")
async def remove_filter(name: str) -> dict:
    if not delete_filter(name):
        raise HTTPException(status_code=404, detail="filter not found")
    return {"status": "deleted"}
