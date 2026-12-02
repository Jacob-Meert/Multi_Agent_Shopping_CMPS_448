"""The only place agents look at clothing. Each image is viewed once; everyone else reads the text."""

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

from pydantic import Field

from fashion.models.base import ImageInput, ModelError, ModelSession
from fashion.core.schemas import InspirationImage, Name, Product, Record, StyleReference


Item = TypeVar("Item")
Result = TypeVar("Result")

DETAIL = (
    "Describe the clothing in heavy detail. No one will see this image again, and other agents will "
    "shop from your text alone. Report only what is visible: exact colors, fabric and texture, fit, cut, "
    "length, pattern, and construction details. Put anything hidden or ambiguous in uncertain instead "
    "of guessing. "
)


class Garment(Record):
    type: Name
    colors: str
    material_and_texture: str
    fit_cut_and_length: str
    pattern: str
    details: str = Field(description="Collar, closure, pockets, stitching, hardware, and similar.")
    logos: str
    condition_or_wash: str


class ImageDescription(Record):
    garments: list[Garment] = Field(min_length=1)
    palette: str
    proportions_and_layering: str
    aesthetic: str
    formality: str
    season: str
    uncertain: str

    def render(self) -> str:
        def lines(record: Record, skip: str = "") -> str:
            return "; ".join(f"{key.replace('_', ' ')}: {value}" for key, value in record.model_dump().items()
                             if key != skip and value)
        return "\n".join([*(lines(garment) for garment in self.garments), lines(self, "garments")])


class UploadView(Record):
    description: ImageDescription


class InspirationView(Record):
    matches: bool
    summary: str = Field(description="One sentence for the user. On a mismatch, why it does not match.")
    description: ImageDescription | None = Field(description="Null when the image does not match.")


def _each(session: ModelSession, items: list[Item],
          view: Callable[[ModelSession, Item], Result]) -> list[Result]:
    """View images concurrently, each with its own usage meter."""
    if not items:
        return []
    meters = [ModelSession(session.model, session.settings) for _ in items]
    try:
        with ThreadPoolExecutor(max_workers=len(items)) as pool:
            return list(pool.map(view, meters, items))
    finally:
        for meter in meters:
            session.usage = session.usage.add(meter.usage)


def view_uploads(session: ModelSession, urls: list[str]) -> list[StyleReference]:
    def view(meter: ModelSession, url: str) -> StyleReference:
        seen = meter.ask("view_upload", DETAIL + "The user uploaded this as style inspiration.", {},
                         [ImageInput(url, "user inspiration")], UploadView)
        return StyleReference(image_url=url, description=seen.description.render())
    return _each(session, urls, view)


def view_inspiration(session: ModelSession, images: list[InspirationImage], taste_profile: str,
                     query: str) -> list[InspirationImage]:
    """Return only the images that match, with their descriptions. Unreadable images are skipped."""
    def view(meter: ModelSession, image: InspirationImage) -> InspirationImage | None:
        try:
            seen = meter.ask(
                "view_inspiration",
                "Decide whether this image matches the search and the user's taste. On a mismatch, give "
                "a short reason and a null description. " + DETAIL +
                "The caption may be wrong; trust the image.",
                {"taste_profile": taste_profile, "query": query, "caption": image.caption},
                [ImageInput(image.image_url, "inspiration candidate")], InspirationView)
        except (ModelError, ValueError):
            logging.warning("An inspiration image could not be viewed.", exc_info=True)
            return None
        if not seen.matches or seen.description is None:
            return None
        return image.model_copy(update={"summary": seen.summary, "description": seen.description.render()})
    return [image for image in _each(session, images, view) if image]


def view_product(session: ModelSession, product: Product) -> str:
    """Describe the main photo, or return empty text so the listing is used alone."""
    if not product.image_urls:
        return ""
    try:
        return session.ask(
            "view_product",
            DETAIL + "Describe only the listed product and ignore other clothing in the photo. "
            "Note any conflict with the listing in uncertain.",
            {"name": product.name, "category": product.category, "listing": product.description},
            [ImageInput(product.image_urls[0], "product")], ImageDescription).render()
    except (ModelError, ValueError):
        logging.warning("A product photo could not be viewed.", exc_info=True)
        return ""
