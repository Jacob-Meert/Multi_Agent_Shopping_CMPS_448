from typing import Protocol

from fashion.core.schemas import InspirationImage


class ImageSearchError(RuntimeError):
    """The image search failed."""


class ImageSearchTool(Protocol):
    def search(self, query: str, exclude_urls: set[str]) -> list[InspirationImage]:
        """Return images for a text query, with source links, skipping the excluded URLs."""
        ...
