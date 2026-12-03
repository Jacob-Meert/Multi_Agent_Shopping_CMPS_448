import json
from decimal import Decimal

import httpx
import pytest

from fashion.core.schemas import CartItem
from fashion.providers.carts import CartToolError
from fashion.providers.products import ProductQuery, ProductSearchError
from fashion.providers.shop_mcp import ShopMCPTool, category_id, letter_size


def item(size="Medium (M)", currency="USD"):
    return {"title": "Hoodie", "description": {"plain": "<p>Soft &amp; warm</p>"}, "variants": [{
        "id": "gid://shopify/ProductVariant/1", "price": {"amount": 2550, "currency": currency},
        "availability": {"available": True}, "options": [{"name": "Size", "label": size}],
        "media": [{"type": "image", "url": "https://cdn.shopify.com/a.jpg?v=2"}],
        "url": "https://x.test/p?variant=1&utm_source=shopify", "seller": {"name": "X", "domain": "x.myshopify.com"}}]}


def shop(document, calls, status=200):
    def handle(request):
        body = json.loads(request.content)["params"]
        assert request.headers["Mcp-Name"] == body["name"]
        calls.append((body["name"], body["arguments"]))
        return httpx.Response(status, json={"result": {"structuredContent": document}})
    return ShopMCPTool(httpx.Client(transport=httpx.MockTransport(handle)))


def test_search_sends_only_known_fields_and_trims_products():
    calls = []
    tool = shop({"products": [item(), item(currency="INR"), {"title": "broken"}]}, calls)
    [product] = tool.search(ProductQuery("hoodie", "black hoodie", "M", Decimal("65"), limit=6))
    assert calls[0][1]["catalog"]["filters"] == {
        "ships_to": {"country": "US"}, "categories": ["aa-1-13-13"], "price": {"max": 6500},
        "attributes": [{"name": "Size", "values": ["M"]}]}
    assert (product.price, product.description, product.sizes) == (Decimal("25.5"), "Soft & warm", ["M"])
    assert product.image_urls == ["https://cdn.shopify.com/a.jpg?v=2&width=768"]
    assert product.product_url == "https://x.test/p?variant=1&utm_source=shopify"
    tool.search(ProductQuery("kimono", "silk kimono", None))
    assert calls[1][1]["catalog"]["filters"] == {"ships_to": {"country": "US"}}


def test_store_cart_is_created_updated_and_emptied_without_paying():
    calls, lines = [], []

    def handle(request):
        params = json.loads(request.content)["params"]
        name, arguments = params["name"], params["arguments"]
        calls.append((name, arguments))
        if name in ("create_cart", "update_cart"):
            lines[:] = [{"id": "line", **line} for line in arguments["cart"]["line_items"]]
        return httpx.Response(200, json={"result": {"structuredContent": {
            "products": [item()], "id": "c1", "continue_url": "https://x.test/cart", "line_items": lines, "next": [],
            "messages": [{"type": "warning", "content": "Final sale"}]}}})

    tool = ShopMCPTool(httpx.Client(transport=httpx.MockTransport(handle)))
    [product] = tool.search(ProductQuery("hoodie", "hoodie", "M"))
    entry = CartItem(product=product, size="M")
    second = CartItem(product=product.model_copy(update={"id": "v2"}), size="M")
    cart = tool.create_cart("X", [entry], idempotency_key="abc")
    assert calls[-1][1]["shop"] == "x.myshopify.com" and len(calls[-1][1]["meta"]["idempotency-key"]) == 36
    assert tool.get_checkout_link(cart) == "https://x.test/cart" and cart.warnings == ["Final sale"]
    cart = tool.update_cart(cart, [entry, second])
    sent = calls[-1][1]["cart"]
    assert "next" not in sent and sent["line_items"][0]["id"] == "line"  # existing lines are kept
    assert [held.product.id for held in cart.items] == [product.id, "v2"]
    assert tool.update_cart(cart, []).items == []
    assert {name for name, _ in calls} == {"search_catalog", "create_cart", "get_cart", "update_cart"}


def test_wrong_size_is_caught_when_verifying_and_failures_are_typed():
    tool = shop({"products": [item(size="Large")]}, [])
    [product] = tool.search(ProductQuery("hoodie", "hoodie", "M"))
    assert tool.verify_item(CartItem(product=product, size="M")).product.sizes == ["L"]
    broken = shop({}, [], status=429)
    with pytest.raises(ProductSearchError):
        broken.search(ProductQuery("hoodie", "hoodie", "M"))
    with pytest.raises(CartToolError):
        broken.create_cart("X", [CartItem(product=product, size="M")], idempotency_key="k")


def test_labels():
    assert [letter_size(label) for label in ("M", "Medium (M)", "medium", "X-Large", "32")] == ["M", "M", "M", "XL", None]
    assert category_id("Jackets") == "aa-1-10" and category_id("dresses") == "aa-1-4" and category_id("cape") is None


def test_shirt_means_any_top_and_button_ups_stay_narrow():
    assert category_id("shirt") == category_id("shirts") == category_id("top") == "aa-1-13"
    assert category_id("button-up") == "aa-1-13-7" and category_id("tee") == category_id("t-shirt") == "aa-1-13-8"


def test_the_offered_variant_matches_the_size_and_the_colour_in_the_title():
    def variant(number, colour, size):
        return {**item()["variants"][0], "id": f"v{number}",
                "options": [{"name": "Color", "label": colour}, {"name": "Size", "label": size}]}

    data = {**item(), "title": "BAGGY T-SHIRT - BLACK",
            "variants": [variant(1, "Białe", "L"), variant(2, "Black", "M"), variant(3, "Black", "L")]}
    [product] = shop({"products": [data]}, []).search(ProductQuery("t-shirt", "baggy t-shirt", "L"))
    assert product.id == "v3" and product.selected == {"Color": "Black", "Size": "L"}


def test_search_sends_store_category_colors_genders_and_intent():
    calls = []
    tool = shop({"products": [item(size="Large")]}, calls)
    [product] = tool.search(ProductQuery("shirt", "baggy tee", "L", store_category="t-shirt", colors=("Black", "Navy"),
                                         genders=("Male", "Unisex"), intent="baggy black and navy tees, menswear"))
    catalog = calls[0][1]["catalog"]
    assert catalog["filters"]["categories"] == ["aa-1-13-8"]
    assert catalog["filters"]["attributes"] == [{"name": "Size", "values": ["L"]}, {"name": "Color", "values": ["Black", "Navy"]},
                                                {"name": "Target gender", "values": ["Male", "Unisex"]}]
    assert catalog["context"]["intent"] == "baggy black and navy tees, menswear" and catalog["context"]["currency"] == "USD"
    assert product.category == "shirt"  # the cart slot, not the narrower store category
