from abc import ABC, abstractmethod

from app.models import Listing


class BaseScraper(ABC):
    """Interface every site-specific scraper must implement.

    Concrete scrapers (Homegate, ImmoScout24, Comparis, etc.) are not
    implemented yet — this is just the shape the worker expects.
    """

    name: str

    @abstractmethod
    async def fetch_listings(self) -> list[Listing]:
        raise NotImplementedError
