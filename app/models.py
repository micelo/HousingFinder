from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class PropertyType(str, Enum):
    APARTMENT = "apartment"
    HOUSE = "house"
    STUDIO = "studio"
    ROOM = "room"


class Listing(BaseModel):
    """A single housing listing, normalized from whichever site it came from."""

    id: str
    source: str
    title: str
    url: str
    location: str
    price_chf: float | None = None
    rooms: float | None = None
    size_sqm: float | None = None
    canton: str | None = None
    image_url: str | None = None
    property_type: PropertyType | None = None
    published_at: datetime | None = None


class FilterSettings(BaseModel):
    """Criteria a listing must meet before we notify about it."""

    name: str
    min_price_chf: float | None = None
    max_price_chf: float | None = None
    min_rooms: float | None = None
    max_rooms: float | None = None
    min_size_sqm: float | None = None
    locations: list[str] = Field(default_factory=list)
    property_types: list[PropertyType] = Field(default_factory=list)

    def matches(self, listing: Listing) -> bool:
        if self.max_price_chf is not None and listing.price_chf is not None and listing.price_chf > self.max_price_chf:
            return False
        if self.min_price_chf is not None and listing.price_chf is not None and listing.price_chf < self.min_price_chf:
            return False
        if self.max_rooms is not None and listing.rooms is not None and listing.rooms > self.max_rooms:
            return False
        if self.min_rooms is not None and listing.rooms is not None and listing.rooms < self.min_rooms:
            return False
        if self.min_size_sqm is not None and listing.size_sqm is not None and listing.size_sqm < self.min_size_sqm:
            return False
        if self.property_types and listing.property_type not in self.property_types:
            return False
        if self.locations:
            location = listing.location.lower()
            if not any(place.lower() in location for place in self.locations):
                return False
        return True
