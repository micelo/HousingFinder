"""In-memory filter storage.

This will move to a real database once listings themselves are persisted
(needed for scraper dedup). Until then, an in-process dict is enough to
wire the routers and worker together.
"""

from app.models import FilterSettings

_filters: dict[str, FilterSettings] = {
    "default": FilterSettings(
        name="default",
        max_price_chf=2500,
        min_rooms=2,
        locations=["Zürich", "Zug"],
    )
}


def list_filters() -> list[FilterSettings]:
    return list(_filters.values())


def upsert_filter(filter_settings: FilterSettings) -> None:
    _filters[filter_settings.name] = filter_settings


def delete_filter(name: str) -> bool:
    return _filters.pop(name, None) is not None
