from decimal import Decimal

from fashion.agents.shopper import propose
from fashion.core.config import Settings
from fashion.core.schemas import Product, ShoppingConstraints, StyleProfile
from fashion.models.base import ModelResponse, ModelSession


class Picks:
    """Answers the Shopper's search step with the given filters, then picks the first candidate."""

    def __init__(self, **search):
        self.search = search

    def generate(self, *, task, context, **_):
        if task == "shopper_query":
            return ModelResponse({"category": "shirt", "query": "baggy tee", **self.search})
        return ModelResponse({"product_id": context["candidates"][0]["id"], "rationale": "Fits."})


class Store:
    def __init__(self):
        self.queries = []
        self.tee = Product(id="tee", name="Tee", description="Plain", category="shirt", price=Decimal("20"),
                           sizes=["L"], product_url="https://x.test/tee", retailer="X")

    def search(self, query):
        self.queries.append(query)
        return [self.tee]

    def get_product_details(self, product_id):
        return self.tee


def run(**search):
    store = Store()
    constraints = ShoppingConstraints(categories={"shirt": 1}, size="L", request="baggy black tees, menswear")
    turn = propose(ModelSession(Picks(**search), Settings()), store, StyleProfile(taste_profile="minimal"),
                   constraints, [], set(), None)
    assert turn.proposal is not None
    return store.queries[0]


def test_the_shopper_filters_by_store_values_and_sends_the_request():
    query = run(store_category="t-shirt", colors=["black", "Navy"], genders=["Male", "Unisex"])
    assert (query.store_category, query.colors, query.genders) == ("t-shirt", ("Black", "Navy"), ("Male", "Unisex"))
    assert query.intent == "baggy black tees, menswear" and query.category == "shirt"


def test_picks_outside_the_vocabulary_or_the_slot_are_dropped():
    query = run(store_category="jeans", colors=["Navy Blue"], genders=["Men"])
    assert (query.store_category, query.colors, query.genders) == (None, (), ())
