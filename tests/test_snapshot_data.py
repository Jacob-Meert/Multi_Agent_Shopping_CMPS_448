"""The real-listing fixture must load offline and retain its source evidence."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from pydantic import TypeAdapter

from evaluation.collect_snapshot import normalize_listing
from evaluation.evaluator import EvaluationProfile
from fashion.core.schemas import InspirationImage
from fashion.providers.products import CatalogProductSearch, ProductQuery


ROOT = Path(__file__).resolve().parents[1] / "data" / "snapshots" / "shop-serper-v1"


def read(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def test_snapshot_products_preserve_variant_stock_prices_and_sources():
    catalog = CatalogProductSearch.from_json(ROOT / "catalog.json")
    manifest = read("manifest.json")
    assert 150 <= len(catalog.products) <= 200
    assert len(catalog.products) == manifest["product_count"]
    assert len({row["family_key"] for row in manifest["products"].values()}) == len(catalog.products)
    assert Counter(p.category for p in catalog.products.values()) == manifest["category_counts"]
    assert {size for p in catalog.products.values() for size in p.sizes} >= {"XS", "S", "M", "L", "XL", "XXL"}
    for product in catalog.products.values():
        source = manifest["products"][product.id]
        original, reason = normalize_listing(source["source_product"], source["category_mapping"])
        assert not reason and original == product
        assert product.seller_domain and product.product_url.startswith("https://")
        assert product.id.startswith("gid://shopify/ProductVariant/")


def test_snapshot_rejects_advertised_but_unverified_size_and_stock():
    source = next(iter(read("manifest.json")["products"].values()))
    raw = source["source_product"]
    # The parent may advertise M, but only the featured variant's own label is usable.
    raw["options"] = [{"name": "Size", "values": [{"label": "M"}]}]
    raw["variants"][0]["options"] = [{"name": "Size", "label": "32"}]
    assert normalize_listing(raw, "pants")[1] == "no_explicit_letter_size"
    raw["variants"][0]["options"] = [{"name": "Size", "label": "M"}]
    raw["variants"][0]["availability"]["available"] = False
    assert normalize_listing(raw, "pants")[1] == "unavailable"


def test_snapshot_profiles_load_and_have_feasible_hard_constraints():
    profiles = TypeAdapter(list[EvaluationProfile]).validate_python(read("profiles.json"))
    catalog = CatalogProductSearch.from_json(ROOT / "catalog.json")
    assert len(profiles) == len({p.id for p in profiles}) == 10
    for profile in profiles:
        floor = 0
        for category, count in profile.user.categories.items():
            found = catalog.search(ProductQuery(category, "", profile.user.size, limit=200))
            assert len(found) >= count
            floor += sum(sorted(p.price for p in found)[:count])
        # Feasibility is only category/size/budget, not a claim about style suitability.
        assert floor <= profile.user.budget
        assert all(rule.casefold() in profile.style.taste_profile.casefold() for rule in profile.disliked)


def test_snapshot_inspirations_are_sourced_and_not_user_approval_labels():
    images = TypeAdapter(list[InspirationImage]).validate_python(read("inspirations.json"))
    manifest = read("manifest.json")
    assert len(images) == len({i.image_url for i in images}) == 30
    assert len({row["retrieval_aesthetic"] for row in manifest["inspirations"].values()}) == 15
    for image in images:
        source = manifest["inspirations"][image.image_url]
        assert source["provider"] == "Serper" and source["user_approved"] is None
        assert image.image_url.startswith("https://") and image.source_url.startswith("http")
        assert image.caption
        assert source["visual_review"] == "assistant_inspected"
        assert source["access_check"]["status"] == "accessible"
        assert image.description and image.summary
    by_url = {image.image_url: image.description for image in images}
    for profile in TypeAdapter(list[EvaluationProfile]).validate_python(read("profiles.json")):
        assert profile.style.liked
        for reference in profile.style.liked:
            assert by_url[reference.image_url] == reference.description


def test_frozen_files_match_recorded_checksums():
    for name, expected in read("checksums.json").items():
        # Git may convert line endings on Windows; the frozen content is UTF-8 with LF.
        assert sha256((ROOT / name).read_text(encoding="utf-8").encode("utf-8")).hexdigest() == expected
