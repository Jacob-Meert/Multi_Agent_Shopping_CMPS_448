"""Shop MCP adapter (owner: Jacob): live product search, verification, and store carts.

No account or key is needed. It never calls complete_checkout, so it cannot pay.
Reference: https://shop.dev/docs/tools
"""

import re
from decimal import Decimal
from html import unescape
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
from pydantic import ValidationError

from fashion.core.schemas import CartItem, Product, RetailerCart, Verification, normalize_size
from fashion.providers.carts import CartToolError
from fashion.providers.keywords import VOCABULARY
from fashion.providers.products import ProductQuery, ProductSearchError


ENDPOINT = "https://mcp.shop.com/"
PROTOCOL = "2026-07-28"
CONTEXT = {"address_country": "US", "currency": "USD"}
IMAGE_WIDTH = "768"

SIZE_WORDS = {"EXTRA SMALL": "XS", "X-SMALL": "XS", "SMALL": "S", "MEDIUM": "M", "LARGE": "L",
              "EXTRA LARGE": "XL", "X-LARGE": "XL", "ONE SIZE": "OS"}


def category_id(category: str) -> str | None:
    """The Shopify category ID for a word in shop_keywords.txt. Unlisted categories are searched unfiltered."""
    return VOCABULARY.category_id(category)


def letter_size(label: str) -> str | None:
    """"Medium (M)" and "medium" are both M. Unrecognized labels are None."""
    text = label.strip().upper()
    inner = re.search(r"\(([^)]+)\)", text)
    for candidate in ([inner[1].strip()] if inner else []) + [text, re.sub(r"\s*\(.*", "", text)]:
        try:
            return normalize_size(SIZE_WORDS.get(candidate, candidate))
        except ValueError:
            continue
    return None


def _plain(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _smaller(url: str) -> str:
    parts = urlsplit(url)
    if parts.hostname != "cdn.shopify.com":
        return url
    query = {**dict(parse_qsl(parts.query)), "width": IMAGE_WIDTH}
    return urlunsplit(parts._replace(query=urlencode(query)))


def _line(item: CartItem) -> dict[str, Any]:
    return {"item": {"id": item.product.id}, "quantity": 1}


class ShopMCPTool:
    simulated = False

    def __init__(self, client: httpx.Client | None = None) -> None:
        self.client = client or httpx.Client(timeout=30.0)
        self.categories: dict[str, str] = {}  # Shop has no plain category label, so remember the searched one

    def _call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = self.client.post(ENDPOINT, headers={
            "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": PROTOCOL,
            "Mcp-Method": "tools/call", "Mcp-Name": name,
        }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": name, "arguments": arguments, "_meta": {
                "io.modelcontextprotocol/protocolVersion": PROTOCOL,
                "io.modelcontextprotocol/clientInfo": {"name": "shopping-demo", "version": "0.1"},
                "io.modelcontextprotocol/clientCapabilities": {}}}})
        response.raise_for_status()
        result = response.json().get("result") or {}
        document = result.get("structuredContent")
        if result.get("isError") or not isinstance(document, dict):
            raise ProductSearchError(f"{name} failed.")
        return document

    def _read(self, name: str, catalog: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._call(name, {"catalog": {"context": CONTEXT, **catalog}})
        except (httpx.HTTPError, ValueError) as exc:
            raise ProductSearchError(f"{name} failed: {type(exc).__name__}") from exc

    @staticmethod
    def _variant(data: dict[str, Any], size: str | None, words: str) -> dict[str, Any]:
        """The variant to offer: the requested size first, then a colour named in the title or search words.
        The first variant was used before, which once offered a white "BAGGY T-SHIRT - BLACK"."""
        def score(variant: dict[str, Any]) -> int:
            options = {option["name"].lower(): str(option["label"]) for option in variant.get("options", [])}
            fits = size is not None and letter_size(options.get("size", "")) == size
            colour = options.get("color") or options.get("colour") or ""
            named = bool(colour) and all(part in words for part in re.findall(r"[a-z]+", colour.lower()))
            return 2 * fits + named
        variants = data["variants"]
        return max(variants, key=lambda variant: (score(variant), -variants.index(variant)))

    @staticmethod
    def _product(data: dict[str, Any], category: str, size: str | None = None, keywords: str = "") -> Product | None:
        """Build a Product for the featured variant. The variant is the product ID, since it is what is bought.

        A size-filtered search trusts the filter; purchase verification reads the variant's own label.
        """
        try:
            variant = ShopMCPTool._variant(data, size, f"{data.get('title', '')} {keywords}".lower())
            price = variant["price"]
            if price["currency"] != "USD":
                return None
            selected = {option["name"]: option["label"] for option in variant.get("options", [])}
            label = next((value for name, value in selected.items() if name.lower() == "size"), "")
            actual = size or letter_size(label)
            media = variant.get("media") or data.get("media") or []
            return Product(
                id=variant["id"], name=data["title"], category=category, price=Decimal(price["amount"]) / 100,
                description=_plain((data.get("description") or {}).get("plain") or ""),
                sizes=[actual] if actual else [], selected=selected,
                image_urls=[_smaller(item["url"]) for item in media if item.get("type") == "image"],
                product_url=variant["url"], retailer=variant["seller"]["name"],
                seller_domain=variant["seller"]["domain"],
            )
        except (KeyError, IndexError, TypeError, ValidationError):
            return None

    def search(self, query: ProductQuery) -> list[Product]:
        filters: dict[str, Any] = {"ships_to": {"country": "US"}}
        taxonomy = category_id(query.store_category or query.category)
        if taxonomy:
            filters["categories"] = [taxonomy]
        if query.max_price is not None:
            filters["price"] = {"max": max(0, int(query.max_price * 100))}
        attributes = [{"name": "Size", "values": [query.size]}] if query.size else []
        if query.colors:
            attributes.append({"name": "Color", "values": list(query.colors)})
        if query.genders:
            attributes.append({"name": "Target gender", "values": list(query.genders)})
        if attributes:
            filters["attributes"] = attributes
        context = {**CONTEXT, "intent": query.intent} if query.intent else CONTEXT
        document = self._read("search_catalog", {
            "query": query.keywords, "filters": filters, "context": context,
            "pagination": {"limit": min(50, query.limit + len(query.exclude_ids))}})
        found: list[Product] = []
        for data in document.get("products", []):
            product = self._product(data, query.category, query.size, " ".join((query.keywords, *query.colors)))
            if product and product.id not in query.exclude_ids:
                found.append(product)
                self.categories[product.id] = query.category
        return found[:query.limit]

    def _lookup(self, product_id: str, category: str) -> tuple[Product | None, bool]:
        document = self._read("lookup_catalog", {"ids": [product_id], "filters": {"available": False}})
        for data in document.get("products", []):
            product = self._product(data, category)
            if product and product.id == product_id:
                return product, data["variants"][0].get("availability", {}).get("available", False)
        return None, False

    def get_product_details(self, product_id: str) -> Product | None:
        product, available = self._lookup(product_id, self.categories.get(product_id, "unknown"))
        return product if available else None

    def verify_item(self, item: CartItem) -> Verification:
        try:
            product, available = self._lookup(item.product.id, item.product.category)
        except ProductSearchError:
            return Verification(product=None, can_add=False)
        return Verification(product=product, can_add=available)

    def create_cart(
        self, retailer: str, items: list[CartItem], *, idempotency_key: str
    ) -> RetailerCart:
        domains = {item.product.seller_domain for item in items}
        if len(domains) != 1 or not all(domains):
            raise CartToolError("Each cart must belong to one store.")
        document = self._write("create_cart", {
            "shop": domains.pop(), "cart": {"context": CONTEXT, "line_items": [_line(item) for item in items]},
            "meta": {"idempotency-key": str(uuid5(NAMESPACE_URL, idempotency_key))}})
        return self._cart(document, retailer, items)

    def update_cart(self, cart: RetailerCart, items: list[CartItem]) -> RetailerCart:
        shop = (cart.items + items)[0].product.seller_domain if cart.items or items else ""
        # An update replaces the whole cart, so start from the store's current copy.
        document = self._write("get_cart", {"shop": shop, "id": cart.id})
        current = {line["item"]["id"]: line for line in document.get("line_items", [])}
        body = {key: value for key, value in document.items() if key not in ("next", "signals", "attribution")}
        body["line_items"] = [current.get(item.product.id) or _line(item) for item in items]
        updated = self._write("update_cart", {"shop": shop, "id": cart.id, "cart": body,
                                              "meta": {"idempotency-key": str(uuid4())}})
        return self._cart(updated, cart.retailer, items)

    def _write(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._call(name, arguments)
        except (httpx.HTTPError, ProductSearchError, ValueError) as exc:
            # Not retried here: the outcome of a failed write may be unknown.
            raise CartToolError(f"{name} failed.") from exc

    @staticmethod
    def _cart(document: dict[str, Any], retailer: str, items: list[CartItem]) -> RetailerCart:
        try:
            held = {line["item"]["id"] for line in document["line_items"]}
            return RetailerCart(
                id=document["id"], retailer=retailer, simulated=False, checkout_url=document["continue_url"],
                items=[item for item in items if item.product.id in held],
                warnings=[_plain(message["content"]) for message in document.get("messages", [])
                          if message.get("type") == "warning" and message.get("content")])
        except (KeyError, TypeError) as exc:
            raise CartToolError(f"{retailer} returned an unusable cart.") from exc

    def get_checkout_link(self, cart: RetailerCart) -> str:
        return cart.checkout_url
