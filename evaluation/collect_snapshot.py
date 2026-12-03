"""Collect a frozen evaluation fixture using read-only Shop MCP and Serper calls.

No model calls, retailer carts, or purchases. Run from the repository root.
The resumable collection cache belongs in evaluation/results/ (git-ignored).
"""

import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

from fashion.providers.serper import SerperImageSearch
from fashion.providers.shop_mcp import ShopMCPTool, category_id


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def normalize_listing(data: dict, category: str):
    """Preserve the featured variant's actual size; never infer stock from option menus."""
    product = ShopMCPTool._product(data, category)
    variant = (data.get("variants") or [{}])[0]
    if not product:
        return None, "invalid_or_non_usd"
    if not variant.get("availability", {}).get("available"):
        return None, "unavailable"
    if not product.sizes:
        return None, "no_explicit_letter_size"
    if not product.image_urls or not product.description.strip():
        return None, "missing_image_or_description"
    if product.price <= 0:
        return None, "nonpositive_price"
    if not all(urlsplit(url).scheme == "https" for url in [product.product_url, *product.image_urls]):
        return None, "non_https_link"
    return product, ""


def family_key(data: dict) -> str:
    variant = data["variants"][0]
    return variant["seller"]["domain"] + "/" + (variant.get("seller_product_id") or data["id"])


def collect(plan: dict, cache: dict, cache_path: Path, shop, images) -> None:
    for index, spec in enumerate(plan["products"], 1):
        key = spec["id"]
        if key in cache["product_queries"]:
            continue
        print(f"Shop {index}/{len(plan['products'])}: {key}", flush=True)
        filters = {"ships_to": {"country": "US"}, "attributes": [{"name": "Size", "values": [spec["size"]]}]}
        if taxonomy := category_id(spec["category"]):
            filters["categories"] = [taxonomy]
        document = shop._read("search_catalog", {
            "query": spec["query"], "filters": filters, "pagination": {"limit": 30},
        })
        cache["product_queries"][key] = {"captured_at": now(), "spec": spec, "products": document.get("products", [])}
        write_json(cache_path, cache)
    for index, spec in enumerate(plan["inspirations"], 1):
        key = spec["id"]
        if key in cache["image_queries"]:
            continue
        print(f"Serper {index}/{len(plan['inspirations'])}: {key}", flush=True)
        found = images.search(spec["query"], set())
        cache["image_queries"][key] = {
            "captured_at": now(), "spec": spec, "images": [item.model_dump(mode="json") for item in found],
        }
        write_json(cache_path, cache)


def assemble(plan: dict, cache: dict) -> tuple[list, list, dict]:
    products, inspirations, provenance, image_provenance, query_report = [], [], {}, {}, []
    seen_families, seen_ids, seen_images = set(), set(), set()
    for spec in plan["products"]:
        batch = cache["product_queries"][spec["id"]]
        accepted, excluded = [], Counter()
        for rank, raw in enumerate(batch["products"], 1):
            product, reason = normalize_listing(raw, spec["category"])
            if reason:
                excluded[reason] += 1
                continue
            family = family_key(raw)
            if family in seen_families or product.id in seen_ids:
                excluded["duplicate_listing"] += 1
                continue
            if spec["size"] not in product.sizes:
                excluded["returned_size_did_not_match_query"] += 1
                continue
            products.append(product.model_dump(mode="json"))
            seen_families.add(family)
            seen_ids.add(product.id)
            accepted.append(product.id)
            provenance[product.id] = {
                "provider": "Shop MCP", "captured_at": batch["captured_at"], "query_id": spec["id"],
                "query": spec["query"], "retrieval_aesthetic": spec["aesthetic"], "rank": rank,
                "category_mapping": spec["category"], "family_key": family,
                "source_product": raw,
            }
            if len(accepted) == spec["count"]:
                break
        query_report.append({"id": spec["id"], "requested": spec["count"], "collected": len(accepted),
                             "excluded_before_quota": dict(excluded)})
    for spec in plan["inspirations"]:
        batch = cache["image_queries"][spec["id"]]
        accepted = 0
        for rank, image in enumerate(batch["images"], 1):
            if image["image_url"] in seen_images:
                continue
            # Search titles are metadata, not verified visual descriptions or user approvals.
            inspirations.append(image)
            seen_images.add(image["image_url"])
            image_provenance[image["image_url"]] = {
                "provider": "Serper", "captured_at": batch["captured_at"], "query_id": spec["id"],
                "query": spec["query"], "retrieval_aesthetic": spec["aesthetic"], "rank": rank,
                "visual_review": "pending", "user_approved": None,
            }
            accepted += 1
            if accepted == spec["count"]:
                break
        query_report.append({"id": spec["id"], "requested": spec["count"], "collected": accepted})
    manifest = {
        "dataset_id": plan["dataset_id"], "created_at": now(), "currency": "USD", "country": "US",
        "kind": "frozen_real_listing_fixture", "collection_plan_sha256": cache["plan_sha256"],
        "selection": "First distinct valid listings in recorded search order, capped by query quotas. No agent scores used.",
        "size_policy": "Only the available featured variant's explicit letter size. Other advertised options are not stock claims.",
        "category_policy": "Map the query's Shop taxonomy filter to top, pants, jacket, or dress.",
        "images": "Remote source URLs only; no image files saved. Accessibility and contents can change.",
        "aesthetic_policy": "Retrieval query labels are provenance, not exclusive style labels or suitability ground truth.",
        "product_count": len(products), "inspiration_count": len(inspirations),
        "category_counts": dict(Counter(item["category"] for item in products)),
        "size_counts": dict(Counter(size for item in products for size in item["sizes"])),
        "retailer_count": len({item["retailer"] for item in products}),
        "queries": query_report, "products": provenance, "inspirations": image_provenance,
    }
    return products, inspirations, manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=Path("evaluation/results/snapshot-collection.json"))
    args = parser.parse_args()
    if any((args.output / name).exists() for name in ("catalog.json", "inspirations.json", "manifest.json")):
        parser.error("Use a new output directory to preserve an existing frozen dataset.")
    plan_bytes = args.plan.read_bytes()
    plan = json.loads(plan_bytes)
    digest = sha256(plan_bytes).hexdigest()
    cache = json.loads(args.cache.read_text(encoding="utf-8")) if args.cache.exists() else {
        "plan_sha256": digest, "product_queries": {}, "image_queries": {},
    }
    if cache["plan_sha256"] != digest:
        parser.error("The cache belongs to another collection plan; choose a new --cache path.")
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    if not os.getenv("SERPER_API_KEY"):
        parser.error("SERPER_API_KEY is required for collection (never required for evaluation).")
    shop = ShopMCPTool()
    images = SerperImageSearch(os.environ["SERPER_API_KEY"])
    try:
        collect(plan, cache, args.cache, shop, images)
    finally:
        shop.client.close()
        images.client.close()
    products, inspirations, manifest = assemble(plan, cache)
    if len(products) < 150 or len(inspirations) < 15:
        parser.error("Too few usable records; inspect the cache and collection queries before freezing.")
    for name, value in (("catalog.json", products), ("inspirations.json", inspirations), ("manifest.json", manifest)):
        write_json(args.output / name, value)
    print(f"Saved {len(products)} products and {len(inspirations)} inspiration links to {args.output}")


if __name__ == "__main__":
    main()
