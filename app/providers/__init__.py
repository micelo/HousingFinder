"""Provider registry.

Adding a provider means implementing BaseProvider and registering it here;
nothing else in the pipeline needs to change.
"""

from __future__ import annotations

from collections.abc import Callable

from app.config import AppConfig, ProviderConfig
from app.providers.base import BaseProvider, HousingProvider, RawListing
from app.providers.flatfox import FlatfoxProvider
from app.providers.immobilier import ImmobilierChProvider

ProviderFactory = Callable[[AppConfig, ProviderConfig], BaseProvider]

PROVIDER_REGISTRY: dict[str, ProviderFactory] = {
    FlatfoxProvider.name: FlatfoxProvider,
    ImmobilierChProvider.name: ImmobilierChProvider,
}


def build_provider(name: str, app_config: AppConfig, provider_config: ProviderConfig) -> BaseProvider:
    factory = PROVIDER_REGISTRY.get(name)
    if factory is None:
        raise KeyError(f"unknown provider {name!r}; known: {sorted(PROVIDER_REGISTRY)}")
    return factory(app_config, provider_config)


__all__ = [
    "PROVIDER_REGISTRY",
    "BaseProvider",
    "FlatfoxProvider",
    "HousingProvider",
    "ImmobilierChProvider",
    "RawListing",
    "build_provider",
]
