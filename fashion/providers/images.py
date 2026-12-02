from typing import Protocol

from fashion.core.schemas import InspirationImage


class ImageSearchTool(Protocol):
    def search(
        self, query: str, reference_images: list[str], exclude_urls: set[str]
    ) -> list[InspirationImage]:
        """Accept text and/or image references and return images with source links."""
        ...
