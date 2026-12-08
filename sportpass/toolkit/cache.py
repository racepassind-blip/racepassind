"""Explicit cache policy primitives for HTTP handlers.

The default for application responses is private/no-store. Public caching must
be opted into at the route boundary after authorization and projection review.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class CacheClass(StrEnum):
    PUBLIC = "public"
    PRIVATE = "private"
    MUTATION = "mutation"


@dataclass(frozen=True, slots=True)
class CachePolicy:
    """A complete HTTP caching policy with safe defaults."""

    cache_class: CacheClass
    browser_max_age: int = 0
    edge_max_age: int = 0
    stale_while_revalidate: int = 0
    must_revalidate: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.cache_class, CacheClass):
            raise ValueError("cache_class must be a CacheClass")
        for name in ("browser_max_age", "edge_max_age", "stale_while_revalidate"):
            value = getattr(self, name)
            if not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")

        if self.cache_class is not CacheClass.PUBLIC and any(
            value > 0
            for value in (self.browser_max_age, self.edge_max_age, self.stale_while_revalidate)
        ):
            raise ValueError("private and mutation responses cannot have public TTLs")

    @classmethod
    def public_projection(
        cls,
        *,
        browser_max_age: int = 30,
        edge_max_age: int = 60,
        stale_while_revalidate: int = 30,
    ) -> "CachePolicy":
        return cls(
            CacheClass.PUBLIC,
            browser_max_age=browser_max_age,
            edge_max_age=edge_max_age,
            stale_while_revalidate=stale_while_revalidate,
        )

    @classmethod
    def private(cls) -> "CachePolicy":
        return cls(CacheClass.PRIVATE)

    @classmethod
    def mutation(cls) -> "CachePolicy":
        return cls(CacheClass.MUTATION)

    @property
    def is_shared(self) -> bool:
        return self.cache_class is CacheClass.PUBLIC

    def cache_control(self) -> str:
        if self.cache_class is CacheClass.PUBLIC:
            value = f"public, max-age={self.browser_max_age}, s-maxage={self.edge_max_age}"
            if self.stale_while_revalidate:
                value += f", stale-while-revalidate={self.stale_while_revalidate}"
            if self.must_revalidate:
                value += ", must-revalidate"
            return value
        return "private, no-store"

    def headers(self) -> dict[str, str]:
        headers = {"cache-control": self.cache_control()}
        if self.is_shared:
            headers["vary"] = "Accept-Encoding"
        return headers


def validate_query_keys(query: Mapping[str, object] | None, allowed: set[str] | frozenset[str]) -> None:
    """Reject unknown query keys before a public URL becomes cacheable."""

    if not isinstance(query, Mapping):
        return
    unknown = sorted(str(key) for key in query if str(key) not in allowed)
    if unknown:
        raise ValueError(f"unsupported query parameter: {unknown[0]}")
