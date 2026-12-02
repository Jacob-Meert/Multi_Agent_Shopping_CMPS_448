from typing import Any

from fashion.models.base import ModelSession, reference_text, style_text
from fashion.core.schemas import CartItem, CuratorTurn, ImageFeedback, InspirationImage, Name, Record, StyleProfile, StyleReference
from fashion.core.schemas import UserInput
from fashion.providers.images import ImageSearchTool


class TasteDescription(Record):
    taste_profile: Name


def rewrite_profile(
    model: ModelSession,
    intake: UserInput,
    style: StyleProfile | None = None,
    ratings: list[ImageFeedback] | None = None,
    removed: list[CartItem] | None = None,
    note: str | None = None,
    uploads: list[StyleReference] | None = None,
) -> str:
    ratings = ratings or []
    removed = removed or []
    references = style.liked + style.disliked if style else []
    described = {item.image_url: item.description for item in references}
    return model.ask(
        "curator_profile",
        "Write a concise taste profile from the user's inspiration and explicit feedback. Images are given as text descriptions. "
        "Retain preferences still supported by the evidence. Treat denied images and removed "
        "cart items as negative examples. Avoid inferring a universal dislike from one example.",
        {
            "inspiration_text": intake.inspiration_text,
            "constraints": intake.constraints().model_dump(mode="json"),
            "previous_profile": style.taste_profile if style else None,
            **(style_text(style) if style else {"liked_styles": reference_text(uploads or [])}),
            "image_feedback": [
                {"approved": rating.approved, "reason": rating.reason,
                 "description": described.get(rating.image_url)} for rating in ratings
            ],
            "user_note": note,
            "removed_products": [
                item.product.model_dump(mode="json", exclude={"image_urls"}) for item in removed
            ],
        },
        [],
        TasteDescription,
    ).taste_profile


def search_images(
    tool: ImageSearchTool, query: str, style: StyleProfile, reviewed: set[str]
) -> list[InspirationImage]:
    liked = [item.image_url for item in style.liked]
    seen = reviewed | set(liked) | {item.image_url for item in style.disliked}
    images = []
    for image in tool.search(query, liked, seen.copy()):
        if image.image_url not in seen:
            images.append(image)
            seen.add(image.image_url)
    return images


def take_turn(model: ModelSession, style: StyleProfile, context: dict[str, Any]) -> CuratorTurn:
    """Choose one action. The graph runs it and calls again until the Curator replies."""
    return model.ask(
        "curator_turn",
        "You are the user's style curator and their only point of contact. Read the conversation "
        "and choose one action. Tool messages report the results of your earlier actions.\n"
        "reply: end your turn and wait for the user.\n"
        "search_inspiration: view new style images once and show the matches for the user to rate.\n"
        "rate_images: record approvals or denials the user gave in chat.\n"
        "update_profile: record a preference the user stated in chat.\n"
        "remove_items: remove cart products the user rejected.\n"
        "shop: send the Shopper and Critic to fill the cart. Use only when the user asks to shop or "
        "continue. Set items only for newly requested items; null continues the open request.\n"
        "purchase: verify the cart and prepare checkout links, including retries. Use only when the "
        "user asks. You never pay.\n"
        "finish: end the session when the user is done.\n"
        "Put what the user should read in message. After shopping, present the new cart. If shopping "
        "hit a time, token, or proposal limit, ask whether to continue.",
        context,
        [],
        CuratorTurn,
    )
