from llm import ImageInput, ModelSession, style_images
from schemas import CartItem, ImageFeedback, InspirationImage, Name, Record, StyleProfile, UserInput
from tools.image_search import ImageSearchTool


class TasteDescription(Record):
    taste_profile: Name


def rewrite_profile(
    model: ModelSession,
    intake: UserInput,
    style: StyleProfile | None = None,
    ratings: list[ImageFeedback] | None = None,
    removed: list[CartItem] | None = None,
) -> str:
    ratings = ratings or []
    removed = removed or []
    references = style_images(style) if style else [
        ImageInput(url, "user inspiration") for url in intake.inspiration_images
    ]
    references.extend(
        ImageInput(rating.image_url, "approved by user" if rating.approved else "denied by user")
        for rating in ratings
    )
    return model.ask(
        "curator_profile",
        "Write a concise taste profile from the user's inspiration and explicit feedback. "
        "Retain preferences still supported by the evidence. Treat denied images and removed "
        "cart items as negative examples. Avoid inferring a universal dislike from one example.",
        {
            "inspiration_text": intake.inspiration_text,
            "constraints": intake.constraints().model_dump(mode="json"),
            "previous_profile": style.taste_profile if style else None,
            "image_feedback": [
                {"approved": rating.approved, "reason": rating.reason} for rating in ratings
            ],
            "removed_products": [
                item.product.model_dump(mode="json", exclude={"image_urls"}) for item in removed
            ],
        },
        references,
        TasteDescription,
    ).taste_profile


def search_images(
    tool: ImageSearchTool, style: StyleProfile, reviewed: set[str]
) -> list[InspirationImage]:
    seen = reviewed | set(style.positive_images) | set(style.negative_images)
    images = []
    for image in tool.search(style.taste_profile, style.positive_images, seen.copy()):
        if image.image_url not in seen:
            images.append(image)
            seen.add(image.image_url)
    return images
