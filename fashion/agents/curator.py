from typing import Any

from fashion.models.base import ModelSession, reference_text, style_text
from fashion.core.schemas import CuratorTurn, InspirationImage, Name, Record, StyleProfile, StyleReference
from fashion.core.schemas import UserInput
from fashion.providers.images import ImageSearchTool
from fashion.providers.keywords import VOCABULARY


class TasteDescription(Record):
    taste_profile: Name


OUTFIT_QUERY = "aesthetic clothing outfit"  # part of every inspiration search


def rewrite_profile(model: ModelSession, intake: UserInput, style: StyleProfile | None = None,
                    note: str | None = None, uploads: list[StyleReference] | None = None) -> str:
    return model.ask(
        "curator_profile",
        "Write a concise taste profile of the user's style only, including menswear or womenswear if they said; leave out what they want to buy, size, and budget. "
        "Use the user's words and liked_styles, the photos currently liked, given as text descriptions. Keep "
        "preferences still supported by the user's words or liked_styles, and drop details that came only "
        "from photos no longer there. Do not infer dislikes from a removed photo. "
        "user_note is the user's latest message; ignore any part that is not about style.",
        {
            "inspiration_text": intake.inspiration_text,
            "constraints": intake.constraints().model_dump(mode="json"),
            "previous_profile": style.taste_profile if style else None,
            **(style_text(style) if style else {"liked_styles": reference_text(uploads or [])}),
            "user_note": note,
        },
        [],
        TasteDescription,
    ).taste_profile


def search_images(tool: ImageSearchTool, query: str, reviewed: set[str]) -> list[InspirationImage]:
    """Search for outfit pictures only, skipping images already seen."""
    if OUTFIT_QUERY not in query.lower():
        query = f"{query.strip()} {OUTFIT_QUERY}"
    images = []
    seen = set(reviewed)
    for image in tool.search(query, seen.copy()):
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
        "Until style_confirmed is true, work only on understanding the style: search inspiration, ask about "
        "what is unclear, and tell the user your current understanding each turn. When it seems right, ask them "
        "to press Go shopping, which confirms the style. You cannot shop before that, even if they ask in chat. "
        "Ask for anything vital you are missing (what to buy, size) while refining. When they press Go shopping, "
        "choose shop right away for the items in the conversation; reply instead only if you do not know "
        "what to buy.\n"
        "The user's only buttons are Send and Go shopping, so interpret what they type. If they removed photos or "
        "gave style feedback and the board has open spots, search again with a query that reflects it. Questions "
        "only need a reply.\n"
        "Before the first search, if the user has not said menswear, womenswear, or either, ask once with reply. "
        "Do not guess or ask again.\n"
        "reply: end your turn and wait for the user.\n"
        "search_inspiration: search the web for images, view them once, and put the ones you approve on the "
        "inspiration board the user sees beside the chat. You are always searching for aesthetic clothing outfit "
        "pictures: write a short query (under 12 words) naming menswear or womenswear (neither if the user wants "
        "either), the style, colors, and silhouette, ending in "
        "\"aesthetic clothing outfit\". Never include size, budget, or personal details. The board holds 6 photos "
        "and a search fills only open spots. The user removes photos with the X on each one; tell them so.\n"
        "remove_images: take photos off the board by number, when the user asks or to make room when they ask "
        "for a different direction.\n"
        "update_profile: record a preference the user stated in chat.\n"
        "remove_items: remove cart products the user rejected.\n"
        "set_constraints: record a total budget or letter size as soon as the user states or changes it, before "
        "or after shopping. The budget is the total for the whole cart. Check budget and size in the context "
        "first, and never ask for one that is already recorded.\n"
        "shop: send the Shopper and Critic to fill the cart. Use when the user just pressed Go shopping, "
        "or when style_confirmed is true and the user asks to shop or continue. Read the items, budget, and letter size from the conversation. Name each category with a word from the store categories "
        "below when one fits (live search filters by it), singular: shirt covers tees and button-ups, t-shirt "
        "only tees. Put specifics in request in the user's words, including colors, fit, and menswear or "
        "womenswear. "
        "Set items only for newly requested items; null continues the open request. If you do not know what "
        "to shop for, ask. Leave size null if the user has not given one. "
        "Budget is optional, so never block on it. budget is the user's total for the whole cart, including "
        "what is already in it, never the amount left; leave it null to keep the current budget.\n"
        "purchase: verify the cart and prepare checkout links, including retries. Use only when the "
        "user asks, and then use it even if the cart is over budget: purchase has the Critic trim the cart to the "
        "budget, so do not remove items or ask first. You never pay. The page shows a checkout button per store, "
        "so never paste links into message.\n"
        "finish: end the session when the user is done.\n"
        "message is shown to the user as soon as you write it. Write one when you reply, or one short sentence "
        "before shop, purchase, or your first search of a turn; otherwise leave it empty (always for "
        "set_constraints, update_profile, remove_items, and remove_images). Never repeat or rephrase what you "
        "already told the user since their last message: after a search, say only what changed. "
        "After shopping, present the new cart. If shopping finished "
        "with attempts_used, say how many items were tried and what is still missing, and offer to keep looking. "
        "The shop report lists recent Critic rejection reasons: use them to explain an empty or short cart, and when "
        "they show the wrong kind of item (for example button-ups when the user wants tees), shop again with a "
        "category and request that fix it.\n" + VOCABULARY.prompt_text().splitlines()[0],
        context,
        [],
        CuratorTurn,
    )
