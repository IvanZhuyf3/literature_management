"""Interface for obtaining a local full-text file from a future provider."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol


@dataclass(frozen=True)
class FullTextRequest:
    doi: str | None = None
    title: str = ""
    url: str | None = None


@dataclass(frozen=True)
class FullTextResult:
    status: Literal["not_configured", "found", "not_found", "failed"]
    path: Path | None = None
    source: str | None = None


class FullTextProvider(Protocol):
    def acquire(self, request: FullTextRequest) -> FullTextResult: ...


def acquire_full_text(
    request: FullTextRequest, provider: FullTextProvider | None = None,
) -> FullTextResult:
    """Use an explicitly supplied provider when one is available."""
    if provider is None:
        return FullTextResult(status="not_configured")
    return provider.acquire(request)
