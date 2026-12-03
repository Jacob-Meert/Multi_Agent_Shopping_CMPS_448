"""Synthetic fixtures for a credential-free local demo."""

from base64 import b64encode
from csv import DictReader
from pathlib import Path
from re import findall, search
from struct import pack
from zlib import compress, crc32

from fashion.core.config import Settings
from fashion.pipeline.graph import build_graph
from fashion.models.base import ModelResponse, MultimodalModel
from fashion.core.schemas import InspirationImage, Product
from fashion.providers.carts import SimulatedCartTool
from fashion.providers.images import ImageSearchTool
from fashion.providers.products import CatalogProductSearch
from fashion.providers.shop_mcp import ShopMCPTool


MOCK_DATA = Path(__file__).resolve().parents[1] / "data" / "mock"


def _swatch(*colors: str) -> str:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return pack(">I", len(data)) + kind + data + pack(">I", crc32(kind + data))

    side = len(colors)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">2I5B", side, side, 8, 2, 0, 0, 0))
    pixels = (b"\x00" + bytes.fromhex("".join(colors))) * side
    png += chunk(b"IDAT", compress(pixels)) + chunk(b"IEND", b"")
    return "data:image/png;base64," + b64encode(png).decode("ascii")


def mock_catalog() -> CatalogProductSearch:
    with (MOCK_DATA / "products.psv").open(encoding="utf-8", newline="") as data:
        return CatalogProductSearch(
            Product(
                id=row["id"], name=row["name"], description=row["description"], category=row["category"],
                price=row["price"], sizes=row["sizes"].split(), image_urls=[_swatch(row["swatch"])],
                product_url=f"https://example.invalid/products/{row['id']}", retailer=row["retailer"],
            )
            for row in DictReader(data, delimiter="|")
        )


class MockImageSearch:
    def __init__(self) -> None:
        with (MOCK_DATA / "inspiration.psv").open(encoding="utf-8", newline="") as data:
            self.images = [
                (
                    InspirationImage(
                        image_url=_swatch(*row["palette"].split()),
                        source_url=f"https://example.invalid/style/{row['id']}",
                        caption=row["description"],
                    ),
                    row["aesthetic"].split("/") if row["aesthetic"] else [],
                )
                for row in DictReader(data, delimiter="|")
            ]

    def search(self, query: str, exclude_urls: set[str]) -> list[InspirationImage]:
        tokens = findall(r"[a-z0-9]+", query.lower())
        words = set(tokens)
        phrase = " " + " ".join(tokens) + " "

        def relevance(entry: tuple[InspirationImage, list[str]]) -> tuple[bool, int]:
            image, aesthetics = entry
            named_style = any(f" {aesthetic} " in phrase for aesthetic in aesthetics)
            matches = len(words.intersection(findall(r"[a-z0-9]+", image.caption.lower())))
            return named_style, matches

        unseen = [entry for entry in self.images if entry[0].image_url not in exclude_urls]
        return [image for image, _ in sorted(unseen, key=relevance, reverse=True)[:6]]


def _style_words(profile: str) -> str:
    """The style sentences only, so an image search never carries sizes, budgets, or shopping requests."""
    return ". ".join(part for part in profile.split(". ") if not search(r"\$|\bsize\b|\b(need|find|buy)\b|\b\d+\b", part))


class MockModel:
    """Scripted responses exercise the graph and rubric locally without model calls to a provider."""

    def generate(self, *, task, instructions, context, images, response_schema) -> ModelResponse:
        data = self._respond(task, context)
        return ModelResponse(data, input_tokens=0, output_tokens=0, api_cost=0.0)

    def _curator_turn(self, context: dict) -> dict:
        """Keyword routing stands in for a model reading the conversation."""
        messages = context["messages"]
        if len(messages) < 2 and not (messages and messages[0]["role"] != "user"):
            return {"message": "Here are some references for your style. X any you don't like, then press Go shopping when the style looks right.",
                    "action": {"type": "search_inspiration", "query": _style_words(context["taste_profile"]) or "everyday"}}
        last = messages[-1]
        if last["role"] == "tool":
            text = last["text"]
            if text.startswith("shop:"):
                names = ", ".join(product["name"] for product in context["cart"]) or "nothing yet"
                message = f"Your cart has {names}."
                if "(attempts_used)" in text:
                    message += " I hit the limit of tries for one trip. Say keep going to look further."
                return {"message": message, "action": {"type": "reply"}}
            if text.startswith("search_inspiration") and len(messages) <= 3:
                return {"action": {"type": "reply"}}
            return {"message": text.partition(": ")[2] or text, "action": {"type": "reply"}}
        if last["role"] == "curator":
            return {"action": {"type": "reply"}}
        said = last["text"].lower()
        removed = [product["id"] for product in context["cart"] if product["name"].lower() in said]
        if "[removed" not in said and "remove" in said and removed:
            action = {"type": "remove_items", "product_ids": removed}
        elif search(r"\b(done|finish|bye)\b", said):
            return {"message": "Thanks for shopping.", "action": {"type": "finish"}}
        elif (stated := search(r"budget (?:is (?:now )?|of |to )\$?(\d+)", said)) and not search(
                r"\b(shop|shopping|keep going)\b", said) and str(context["budget"] or "") != stated[1]:
            action = {"type": "set_constraints", "budget": stated[1]}
        elif search(r"\b(purchase|buy|checkout|check out|retry)\b", said):
            action = {"type": "purchase"}
        elif search(r"\b(shop|shopping|keep going)\b", said):
            if not context["style_confirmed"]:
                return {"message": "Press Go shopping when my understanding of your style looks right.",
                        "action": {"type": "reply"}}
            wanted = [{"category": name, "count": int(count)} for count, name in
                      findall(r"(\d+) (top|jacket|pants|dress)", said)]
            everything = " ".join(message["text"].lower() for message in messages if message["role"] == "user")
            if not wanted and not context["missing_categories"] and not context["cart"]:
                wanted = [{"category": name, "count": int(count) if count.isdigit() else 1} for count, name in
                          findall(r"\b(\d+|an?) (top|jacket|pants|dress)", everything)]
                if not wanted:
                    return {"message": "What should I look for, and in what size?", "action": {"type": "reply"}}
            budget = search(r"(?:budget (?:of |to )?|under )\$?(\d+)", said) or (
                context["budget"] is None and search(r"(?:budget (?:of |to )?|under )\$?(\d+)", everything))
            size = context["size"] is None and search(r"size (x{0,2}[sl]|m)\b", everything)
            action = {"type": "shop", "items": wanted or None, "budget": budget[1] if budget else None,
                      "size": size[1] if size else None}
        elif search(r"\b(more|refine|references|inspiration)\b|from the board", said):
            action = {"type": "search_inspiration", "query": _style_words(context["taste_profile"]) or "everyday"}
        elif search(r"\b(like|love|hate|prefer|avoid|no)\b", said):
            action = {"type": "update_profile", "note": last["text"]}
        else:
            return {"message": "Noted. Ask me to refine the photos, or press Go shopping.",
                    "action": {"type": "reply"}}
        return {"action": action}

    def _respond(self, task: str, context: dict) -> dict:
        if task == "curator_turn":
            return self._curator_turn(context)
        if task.startswith("view_"):
            # The mock cannot see, so it repeats the caption or listing.
            text = context.get("caption") or context.get("listing") or "Uploaded style."
            garment = {"type": "outfit", "colors": "", "material_and_texture": "", "fit_cut_and_length": "",
                       "pattern": "", "details": text, "logos": "", "condition_or_wash": ""}
            description = {"garments": [garment], "palette": "", "proportions_and_layering": "", "aesthetic": "",
                           "formality": "", "season": "", "uncertain": "Scripted description."}
            if task == "view_product":
                return {"promising": True, "reason": "Fixture item.", "description": description}
            if task == "view_upload":
                return {"description": description}
            return {"matches": True, "summary": text, "description": description}
        if task == "curator_profile":
            profile = context["previous_profile"] or context["inspiration_text"] or "Style from uploaded inspiration."
            note = context["user_note"]
            if note and note not in profile and search(r"\b(like|love|hate|prefer|avoid|no|menswear|womenswear)\b", note.lower()):
                profile += f" {note}"
            return {"taste_profile": profile}
        if task == "shopper_query":
            return {"category": next(iter(context["missing_categories"])), "query": context["taste_profile"]}
        if task in ("shopper_propose", "baseline_select"):
            candidate = context["candidates"][0]
            return {"product_id": candidate["id"], "rationale": "A plausible match from the fixture catalog."}
        if task in ("critic_judge", "critic_appeal"):
            product = context["product"]
            taste = context["taste_profile"].lower()
            if "loud logo" in product["description"].lower() and not any(
                word in taste for word in ("graphic", "streetwear", "logo")
            ):
                return {"approved": False, "reason": "The loud logo is unsupported by the style profile."}
            if product["id"] == "mock-jacket" and task == "critic_judge":
                return {"approved": False, "reason": "The boxy cut may be too pronounced."}
            return {"approved": True, "reason": "The fixture item is consistent with the style request."}
        if task == "shopper_appeal":
            argument = None
            if context["product"]["id"] == "mock-jacket":
                argument = "The boxy shape is consistent with this example's vintage workwear silhouette."
            return {"argument": argument}
        if task == "critic_trim":
            highest = max(context["products"], key=lambda product: float(product["price"]))
            return {"remove_ids": [highest["id"]]}
        if task == "evaluate_recommendation":
            product = context["product"]
            description = f"{product['name']} {product['description']}".lower()
            matches = sum(term.lower() in description for term in context["preferred"])
            violated_rule = next((term for term in context["disliked"] if term.lower() in description), None)
            relevance = 1 if violated_rule else min(5, 2 + 2 * matches)
            return {"relevance": relevance, "violated_rule": violated_rule,
                    "justification": "Mock rubric based on matches against the provided reference terms."}
        raise ValueError(f"No mock response for task {task!r}.")


def build_demo_graph(settings: Settings, model: MultimodalModel | None = None, shop: ShopMCPTool | None = None,
                     images: ImageSearchTool | None = None):
    """Mock providers, or live products, checkouts, and inspiration when a shop and image search are given."""
    products = shop or mock_catalog()
    carts = shop or SimulatedCartTool(products)
    return build_graph(model=model or MockModel(), products=products, images=images or MockImageSearch(),
                       verification=carts, retailer_carts=carts, settings=settings,
                       inspect_product_images=shop is not None)
