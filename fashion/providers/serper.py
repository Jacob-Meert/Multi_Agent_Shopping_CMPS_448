"""Serper adapter (owner: Jacob): Google Images results for style inspiration.

Needs SERPER_API_KEY. Only the search query is sent. Reference: https://serper.dev
"""

from typing import Any
from urllib.parse import urlsplit

import httpx

from fashion.core.config import INSPIRATION_VIEW_LIMIT
from fashion.core.schemas import InspirationImage
from fashion.providers.images import ImageSearchError


ENDPOINT = "https://google.serper.dev/images"
MAX_PAGES = 3
# Social sites and their image hosts are skipped (see docs/authoritative/plan.md).
EXCLUDED_SITES = {"pinterest", "pinimg", "instagram", "cdninstagram", "tiktok", "tiktokcdn", "tiktokcdn-us",
                  "facebook", "fbsbx", "fbcdn"}
EXCLUSIONS = "".join(f" -site:{name}.com" for name in ("pinterest", "instagram", "tiktok", "facebook"))


def _web_host(url: Any) -> str:
    """The host of a web link, or nothing if it is not one."""
    try:
        parts = urlsplit(url) if isinstance(url, str) else None
        return (parts.hostname or "").lower() if parts and parts.scheme in ("http", "https") else ""
    except ValueError:
        return ""


def _is_excluded(host: str) -> bool:
    return not EXCLUDED_SITES.isdisjoint(host.split("."))


class SerperImageSearch:
    def __init__(self, api_key: str, client: httpx.Client | None = None) -> None:
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=20.0)

    def search(self, query: str, exclude_urls: set[str]) -> list[InspirationImage]:
        found: dict[str, InspirationImage] = {}
        for page in range(1, MAX_PAGES + 1):
            results = self._page(query, page)
            for result in results:
                image = self._image(result)
                if image and image.image_url not in exclude_urls:
                    found.setdefault(image.image_url, image)
            if len(found) >= INSPIRATION_VIEW_LIMIT or not results:
                break
        return list(found.values())

    def _page(self, query: str, page: int) -> list[Any]:
        try:
            response = self.client.post(ENDPOINT, headers={"X-API-KEY": self.api_key},
                                        json={"q": query + EXCLUSIONS, "page": page})
            response.raise_for_status()
            results = response.json().get("images", [])
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            raise ImageSearchError("Image search is unavailable.") from exc
        return results if isinstance(results, list) else []

    @staticmethod
    def _image(result: Any) -> InspirationImage | None:
        if not isinstance(result, dict):
            return None
        image, source, thumbnail = (result.get(key) for key in ("imageUrl", "link", "thumbnailUrl"))
        hosts = [_web_host(image), _web_host(source)]
        if not all(hosts) or any(map(_is_excluded, hosts)):
            return None
        if image.startswith("http://"):  # Claude only downloads https images, so try the same host over https
            image = "https://" + image.removeprefix("http://")
        return InspirationImage(image_url=image, source_url=source, caption=str(result.get("title") or ""),
                                thumbnail_url=thumbnail if _web_host(thumbnail) else "")
