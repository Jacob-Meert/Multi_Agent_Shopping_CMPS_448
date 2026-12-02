from decimal import Decimal

import pytest
from pydantic import ValidationError

from fashion.core.config import Settings
from fashion.demo import mock_catalog
from fashion.models.base import ModelResponse, ModelSession
from fashion.core.schemas import CartItem, CriticDecision, StyleReference, UserInput
from fashion.core.state import constraints_from, style_from
from fashion.core.rules import append_fifo, can_appeal, cart_total, cutoff_reason, fulfilled_quantity
from fashion.core.rules import missing_categories, proposal_allowed, remaining_budget, size_available
from fashion.providers.products import CatalogProductSearch, ProductQuery


def test_intake_and_shared_state():
    values = {"inspiration_images": ["upload"], "categories": {" Top ": 2}, "budget": "50.35", "size": " m "}
    user = UserInput.model_validate(values)
    state = {**user.model_dump(), "liked": [StyleReference(image_url="upload", description="Knit")],
             "taste_profile": "Clean lines"}
    assert constraints_from(state).model_dump() == {"categories": {"top": 2}, "budget": Decimal("50.35"), "size": "M",
                                                     "request": ""}
    assert style_from(state).liked == state["liked"]


@pytest.mark.parametrize("overrides", [
    {"inspiration_images": []}, {"size": "32"}, {"size": "M/32"}, {"size": "banana"},
    {"budget": "-1"}, {"budget": "1.001"}, {"categories": {"top": 0}}, {"categories": {"top": "2"}},
    {"categories": {" top ": 1, "TOP": 1}},
])
def test_invalid_intake_is_rejected(overrides):
    with pytest.raises(ValidationError):
        UserInput.model_validate({
            "inspiration_images": ["upload"], "categories": {"top": 1}, "budget": "15", "size": "2xl",
            **overrides,
        })


def test_cart_budget_categories_and_sizes():
    source = mock_catalog()
    top = source.get_product_details("mock-knit")
    pants = source.get_product_details("mock-denim")
    dress = source.get_product_details("mock-dress")
    top = top.model_copy(update={"price": Decimal("32.19")})
    cart = [CartItem(product=top, size="M"), CartItem(product=pants, size="M")]
    assert cart_total(cart) == Decimal("70.19")
    assert remaining_budget(Decimal("100"), cart) == Decimal("29.81")
    assert remaining_budget(Decimal("60"), cart) == Decimal("-10.19")
    assert missing_categories({"top": 2, "pants": 1, "jacket": 1}, cart) == {"top": 1, "jacket": 1}
    assert fulfilled_quantity({"top": 1}, cart + cart) == 1
    assert size_available(top, " m ")
    assert not size_available(dress, "XL")


def test_fifo_dupes_rejections_and_one_appeal():
    assert append_fifo([f"upload-{i}" for i in range(20)], ["new"], 20)[0] == "upload-1"
    assert append_fifo(list(range(10)), [10, 11], 10) == list(range(2, 12))
    assert append_fifo([1], [2], 0) == []
    cart = [CartItem(product=mock_catalog().get_product_details("mock-knit"), size="M")]
    assert not proposal_allowed("mock-knit", cart, set())
    assert not proposal_allowed("mock-logo", cart, {"mock-logo"})
    assert proposal_allowed("mock-linen", cart, {"mock-logo"})
    assert can_appeal("mock-logo", set())
    assert not can_appeal("mock-logo", {"mock-logo"})


def test_search_and_duplicate_catalog():
    source = mock_catalog()
    results = source.search(ProductQuery("top", "linen", "M", exclude_ids=frozenset({"mock-knit"})))
    assert results[0].id == "mock-linen"
    assert "mock-knit" not in {product.id for product in results}
    assert all(product.category == "top" and "M" in product.sizes for product in results)
    with pytest.raises(ValueError, match="Duplicate"):
        CatalogProductSearch([results[0], results[0]])


def test_cutoffs_and_provider_usage_accounting():
    settings = Settings(shopping_time_seconds=4.0, shopping_token_limit=100, max_proposals_per_window=2,
                        input_cost_per_million=2.0, output_cost_per_million=4.0)
    assert cutoff_reason(settings, 3.99, 99, 1) is None
    assert cutoff_reason(settings, 4.0, 0, 0) == "time_cutoff"
    assert cutoff_reason(settings, 0.0, 100, 0) == "token_cutoff"
    assert cutoff_reason(settings, 0.0, 0, 2) == "proposal_limit"

    class Model:
        def generate(self, **kwargs):
            assert kwargs["response_schema"]["title"] == "CriticDecision"
            return ModelResponse({"approved": True, "reason": "fits"}, input_tokens=120, output_tokens=20)

    session = ModelSession(Model(), settings)
    result = session.ask("test", "Assess", {}, [], CriticDecision)
    assert result.approved
    assert session.usage.total_tokens == 140
    assert session.usage.model_calls == 1
    assert session.usage.api_cost == pytest.approx(0.00032)
