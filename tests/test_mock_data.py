from collections import Counter
from decimal import Decimal

from langgraph.types import Command

from fashion.agents.critic import judge
from fashion.core.config import Settings
from fashion.demo import MockImageSearch, MockModel, build_demo_graph, mock_catalog
from fashion.pipeline.graph import session_config
from fashion.models.base import ModelSession
from fashion.core.schemas import Proposal, ShoppingConstraints, StyleProfile
from fashion.providers.products import ProductQuery


def test_mock_catalog_covers_categories_price_bands_and_sizes():
    products = list(mock_catalog().products.values())
    assert 150 <= len(products) <= 200
    assert len({product.name for product in products}) == len(products)
    category_counts = Counter(product.category for product in products)
    assert set(category_counts) == {"top", "pants", "jacket", "dress"}
    assert min(category_counts.values()) >= 25
    assert {size for product in products for size in product.sizes} == {"XS", "S", "M", "L", "XL", "XXL"}
    for low, high in [(15, 35), (35, 70), (70, 120), (120, 250), (250, 500)]:
        assert any(low <= product.price < high for product in products)
    assert all(product.retailer.startswith("Mock ") and product.product_url.startswith("https://example.invalid/")
               for product in products)


def test_black_oversized_hoodies_include_constraint_and_critic_cases():
    catalog = mock_catalog()
    hoodies = {
        product.id: product for product in catalog.products.values()
        if product.name.startswith("Black oversized") and product.name.endswith("hoodie")
    }
    assert len(hoodies) >= 6
    assert len({product.price for product in hoodies.values()}) == len(hoodies)

    def available(size):
        return {
            product.id for product in catalog.search(
                ProductQuery("top", "black oversized hoodie", size, max_price=Decimal("65"), limit=16)
            )
            if product.id in hoodies
        }

    branded = "mock-street-black-logo-hoodie"
    unbranded = "mock-street-black-loopback-hoodie"
    raw_hem = "mock-grunge-black-distressed-hoodie"
    assert {branded, unbranded} <= available("M")
    assert raw_hem in available("XL") - available("M")
    assert "mock-quiet-drawstringless-hoodie" not in available("M")

    settings = Settings()
    session = ModelSession(MockModel(), settings)
    style = StyleProfile(taste_profile="Plain black oversized hoodie in heavyweight cotton.")
    constraints = ShoppingConstraints(categories={"top": 1}, budget="65", size="M")
    for product_id, expected in [(branded, False), (unbranded, True)]:
        proposal = Proposal(product=hoodies[product_id], rationale="Black oversized hooded layer.")
        assert judge(session, style, constraints, [], proposal).approved is expected


def test_mock_image_search_paginates_thirty_six_distinct_palettes():
    images = MockImageSearch()
    seen = set()
    while batch := images.search("Preppy rugby knit", seen):
        assert len(batch) == 6
        assert all(image.image_url.startswith("data:image/png;base64,") for image in batch)
        urls = {image.image_url for image in batch}
        assert len(urls) == 6 and urls.isdisjoint(seen)
        seen.update(urls)
    assert len(seen) == 36


def test_demo_uses_style_fixture_for_distinct_inspiration_and_carts():
    class TextOnlyProducts(MockModel):
        def generate(self, **kwargs):
            assert kwargs["task"] != "view_product"
            return super().generate(**kwargs)

    settings = Settings()
    graph = build_demo_graph(settings, model=TextOnlyProducts())
    carts = []
    for style, text, expected_top in [
        ("techwear", "Techwear waterproof black nylon technical vest utility jacket", "mock-tech-vest"),
        ("old-money", "Old Money cable-knit cream wool sweater navy club blazer", "mock-money-cable-crew"),
    ]:
        config = session_config(settings, style)
        state = graph.invoke(
            {"inspiration_text": text, "categories": {"top": 1, "jacket": 1}, "size": "M", "budget": 380},
            config,
        )
        references = state["__interrupt__"][0].value["images"]
        assert any(image["summary"].lower().startswith(style.replace("-", " ")) for image in references)
        state = graph.invoke(Command(resume={
            "text": "Go shopping", "style_confirmed": True,
        }), config)
        assert state["__interrupt__"][0].value["kind"] == "chat"
        assert len(state["cart"]) == 2
        cart_ids = {item.product.id for item in state["cart"]}
        assert expected_top in cart_ids
        carts.append(cart_ids)
    assert carts[0].isdisjoint(carts[1])


def test_mock_image_search_prioritizes_explicit_y2k_over_shared_details():
    images = MockImageSearch()
    query = "Y2K-inspired outfits with navy straight track pants and red fitted sleeves"
    batch = images.search(query, set())
    assert {image.source_url.rsplit("/", 1)[-1] for image in batch[:2]} == {"y2k-orbit", "y2k-satellite"}

    next_batch = images.search(query, {image.image_url for image in batch})
    assert len(next_batch) == 6
    assert {image.image_url for image in batch}.isdisjoint(image.image_url for image in next_batch)
