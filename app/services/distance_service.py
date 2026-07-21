"""Distance to EPFL and public-transport commute estimation.

No paid API is required. Coordinates usually come from the provider; when
they are missing we fall back to a built-in postcode table for the EPFL
area. Optional Nominatim geocoding and transport.opendata.ch routing can be
enabled in config; both results are cached in the database so the same
address is never looked up twice.
"""

from __future__ import annotations

import math

from app.config import AppConfig, SearchFilters
from app.http import HttpFetcher
from app.logging import get_logger
from app.repositories.geo_repository import GeoCacheRepository

logger = get_logger(__name__)

EARTH_RADIUS_KM = 6371.0088

# Offline centroids for the towns around EPFL, so the basic version needs no
# geocoding service at all. Source: Swiss postcode centroids (WGS84).
POSTCODE_COORDS: dict[str, tuple[float, float]] = {
    "1000": (46.5197, 6.6323),  # Lausanne
    "1003": (46.5210, 6.6330),
    "1004": (46.5290, 6.6180),
    "1005": (46.5220, 6.6430),
    "1006": (46.5140, 6.6350),
    "1007": (46.5170, 6.6120),
    "1010": (46.5390, 6.6520),
    "1012": (46.5290, 6.6510),
    "1015": (46.5191, 6.5668),  # EPFL
    "1018": (46.5410, 6.6260),
    "1020": (46.5370, 6.5880),  # Renens
    "1022": (46.5350, 6.5800),  # Chavannes-près-Renens
    "1023": (46.5470, 6.5730),  # Crissier
    "1024": (46.5450, 6.6040),  # Ecublens/Prilly border
    "1025": (46.5290, 6.5620),  # Saint-Sulpice
    "1026": (46.5280, 6.5560),  # Denges
    "1027": (46.5240, 6.5420),  # Lonay
    "1028": (46.5230, 6.5330),  # Préverenges
    "1029": (46.5590, 6.5480),  # Villars-Ste-Croix
    "1030": (46.5580, 6.5940),  # Bussigny
    "1052": (46.5620, 6.6120),  # Le Mont-sur-Lausanne
    "1066": (46.5510, 6.6570),  # Epalinges
    "1070": (46.5010, 6.7360),  # Puidoux
    "1094": (46.5060, 6.6790),  # Paudex
    "1110": (46.5100, 6.4980),  # Morges
    "1131": (46.5030, 6.4720),  # Tolochenaz
    "1180": (46.4630, 6.3260),  # Rolle
    "1214": (46.2000, 6.1100),  # Vernier (out of range, sanity anchor)
}

TOWN_COORDS: dict[str, tuple[float, float]] = {
    "lausanne": (46.5197, 6.6323),
    "ecublens": (46.5290, 6.5620),
    "ecublens vd": (46.5290, 6.5620),
    "renens": (46.5370, 6.5880),
    "renens vd": (46.5370, 6.5880),
    "chavannes-pres-renens": (46.5350, 6.5800),
    "chavannes-près-renens": (46.5350, 6.5800),
    "saint-sulpice": (46.5090, 6.5580),
    "st-sulpice": (46.5090, 6.5580),
    "prilly": (46.5350, 6.6040),
    "crissier": (46.5470, 6.5730),
    "morges": (46.5100, 6.4980),
    "bussigny": (46.5580, 6.5940),
    "preverenges": (46.5230, 6.5330),
    "denges": (46.5280, 6.5560),
    "epalinges": (46.5510, 6.6570),
    "pully": (46.5100, 6.6620),
    "lutry": (46.5030, 6.6860),
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def _normalize_town(value: str) -> str:
    return (
        value.strip().lower()
        .replace("é", "e").replace("è", "e").replace("ê", "e")
        .replace("à", "a").replace("ô", "o").replace("û", "u")
    )


class DistanceService:
    """Resolves coordinates and computes distance/commute to EPFL."""

    def __init__(
        self,
        config: AppConfig,
        cache: GeoCacheRepository | None = None,
        fetcher: HttpFetcher | None = None,
    ) -> None:
        self.config = config
        self.cache = cache
        self._fetcher = fetcher

    def offline_coordinates(self, postal_code: str | None, city: str | None) -> tuple[float, float] | None:
        """Best-effort coordinates without any network call."""
        if postal_code:
            hit = POSTCODE_COORDS.get(postal_code.strip())
            if hit:
                return hit
        if city:
            hit = TOWN_COORDS.get(_normalize_town(city))
            if hit:
                return hit
        return None

    async def resolve_coordinates(
        self,
        *,
        latitude: float | None,
        longitude: float | None,
        address: str | None,
        postal_code: str | None,
        city: str | None,
    ) -> tuple[float | None, float | None]:
        if latitude is not None and longitude is not None:
            return latitude, longitude

        offline = self.offline_coordinates(postal_code, city)
        if offline:
            return offline

        if not self.config.geo.nominatim_enabled or self._fetcher is None:
            return None, None

        query = ", ".join(p for p in [address, postal_code, city, "Switzerland"] if p)
        if not query.strip(", "):
            return None, None

        cache_key = f"geocode:{query.lower()}"
        if self.cache is not None:
            cached = await self.cache.get(cache_key)
            if cached is not None:
                return (cached.latitude, cached.longitude) if cached.resolved else (None, None)

        lat = lon = None
        try:
            payload = await self._fetcher.get_json(
                self.config.geo.nominatim_url,
                params={"q": query, "format": "jsonv2", "limit": 1, "countrycodes": "ch"},
            )
            if isinstance(payload, list) and payload:
                lat = float(payload[0]["lat"])
                lon = float(payload[0]["lon"])
        except Exception as exc:
            logger.warning("geocode.failed", query=query, error=str(exc))

        if self.cache is not None:
            await self.cache.put(cache_key, "geocode", latitude=lat, longitude=lon, resolved=lat is not None)
        return lat, lon

    def distance_to_epfl_km(
        self, latitude: float | None, longitude: float | None, filters: SearchFilters
    ) -> float | None:
        if latitude is None or longitude is None:
            return None
        return round(haversine_km(latitude, longitude, filters.epfl_latitude, filters.epfl_longitude), 2)

    def estimate_commute_minutes(self, distance_km: float | None) -> int | None:
        """Heuristic transit time used when no routing provider is enabled."""
        if distance_km is None:
            return None
        geo = self.config.geo
        return int(round(geo.commute_fixed_overhead_minutes + distance_km * geo.commute_minutes_per_km))

    async def public_transport_minutes(
        self, *, city: str | None, postal_code: str | None, distance_km: float | None
    ) -> int | None:
        """Optional real routing via the free Swiss transport API, else heuristic."""
        if not self.config.geo.transport_api_enabled or self._fetcher is None:
            return self.estimate_commute_minutes(distance_km)

        origin = city or postal_code
        if not origin:
            return self.estimate_commute_minutes(distance_km)

        cache_key = f"commute:{_normalize_town(origin)}"
        if self.cache is not None:
            cached = await self.cache.get(cache_key)
            if cached is not None:
                return cached.minutes if cached.resolved else self.estimate_commute_minutes(distance_km)

        minutes: int | None = None
        try:
            payload = await self._fetcher.get_json(
                self.config.geo.transport_api_url,
                params={"from": origin, "to": "Ecublens VD, EPFL", "limit": 1},
            )
            connections = (payload or {}).get("connections") if isinstance(payload, dict) else None
            if connections:
                duration = connections[0].get("duration")  # "00d00:23:00"
                if isinstance(duration, str) and ":" in duration:
                    body = duration.split("d")[-1]
                    hours, mins, _ = body.split(":")
                    minutes = int(hours) * 60 + int(mins)
        except Exception as exc:
            logger.warning("commute.failed", origin=origin, error=str(exc))

        if self.cache is not None:
            await self.cache.put(cache_key, "commute", minutes=minutes, resolved=minutes is not None)
        return minutes if minutes is not None else self.estimate_commute_minutes(distance_km)
