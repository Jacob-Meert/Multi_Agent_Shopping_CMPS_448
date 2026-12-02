"""Pinterest inspiration adapter (owner: Jason). Not implemented yet.

Fills the `ImageSearchTool` contract (images.py) so it can replace `MockImageSearch`
in `fashion/demo.py`.
"""

from fashion.core.schemas import InspirationImage


class PinterestImageSearch:
    def search(
        self, query: str, reference_images: list[str], exclude_urls: set[str]
    ) -> list[InspirationImage]:
        raise NotImplementedError
