"""Build a local browser gallery for reviewing a frozen dataset; no API calls."""

import argparse
from html import escape
import json
from pathlib import Path


def render(snapshot: Path) -> str:
    def read(name):
        return json.loads((snapshot / name).read_text(encoding="utf-8"))

    products, inspirations, profiles, manifest = (read(name) for name in (
        "catalog.json", "inspirations.json", "profiles.json", "manifest.json",
    ))
    cards = []
    for product in products:
        source = manifest["products"][product["id"]]
        label = f"{product['category']} | {source['retrieval_aesthetic']} | {product['retailer']}"
        search = f"{label} {product['name']} {product['description']} {' '.join(product['sizes'])}".lower()
        cards.append(f'''<article data-search="{escape(search, quote=True)}">
<img loading="lazy" src="{escape(product['image_urls'][0], quote=True)}" alt="{escape(product['name'], quote=True)}">
<h3>{escape(product['name'])}</h3><p>{escape(label)}</p>
<p><strong>${escape(product['price'])}</strong> | recorded size: {escape(', '.join(product['sizes']))}</p>
<details><summary>Listing description and ID</summary><p>{escape(product['description'])}</p><code>{escape(product['id'])}</code></details>
<p><a href="{escape(product['product_url'], quote=True)}" target="_blank" rel="noopener noreferrer">Source listing</a></p></article>''')
    image_cards = []
    for item in inspirations:
        source = manifest["inspirations"][item["image_url"]]
        image_cards.append(f'''<article><img loading="lazy" src="{escape(item['image_url'], quote=True)}" alt="{escape(item['summary'], quote=True)}">
<h3>{escape(source['retrieval_aesthetic'])}</h3><p>{escape(item['summary'])}</p>
<details><summary>Visual description</summary><p>{escape(item['description'])}</p></details>
<p><a href="{escape(item['source_url'], quote=True)}" target="_blank" rel="noopener noreferrer">Inspiration source</a></p></article>''')
    profile_cards = []
    for profile in profiles:
        user = profile["user"]
        profile_cards.append(f'''<details><summary>{escape(profile['id'])} | size {escape(user['size'])} | ${escape(user['budget'])}</summary>
<p>{escape(profile['style']['taste_profile'])}</p><p>Request: {escape(str(user['categories']))}</p>
<p>Explicit restrictions: {escape('; '.join(profile['disliked']))}</p></details>''')
    return '''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Frozen fashion dataset review</title><style>
body{font:16px system-ui,sans-serif;background:#f5f5f0;color:#20251f;margin:0 auto;padding:32px;max-width:1400px}
h1{font-size:2rem}nav a{margin-right:24px}input{padding:12px;width:min(90%,600px);margin:16px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:20px}
article{padding:16px;background:white;border:1px solid #d4d8cf;border-radius:8px;overflow-wrap:anywhere}
article img{width:100%;height:300px;object-fit:contain;background:#eee}h3{font-size:1.05rem}details{margin:12px 0}
summary{cursor:pointer}a{color:#205b40}code{font-size:12px}section{margin-top:40px}[hidden]{display:none!important}
</style><h1>Frozen fashion dataset review</h1>''' + f'''
<p>{len(products)} Shop MCP listings, {len(inspirations)} Serper references and {len(profiles)} fictional test profiles. Prices and recorded sizes are snapshots.
Photos load from external sites and may change. These are not human approval labels.</p>
<nav><a href="#profiles">Test profiles</a><a href="#products">Products</a><a href="#inspirations">Inspiration</a></nav>
<section id="profiles"><h2>Test profiles</h2>''' + "\n".join(profile_cards) + '''</section>
<section id="products"><h2>Products</h2><label for="search">Filter by name, category, retailer or retrieval aesthetic</label><br>
<input id="search" type="search" placeholder="Try hoodie, Y2K, pants or cashmere"><p id="count">''' + str(len(products)) + ''' listings</p>
<p>Aesthetic labels record the collection query. Products may match several styles or be poor matches for that query.</p>
<div class="grid">''' + "\n".join(cards) + '''</div></section>
<section id="inspirations"><h2>Inspiration</h2><p>Descriptions were written after visual inspection by the assistant. Human review is pending.</p>
<div class="grid">''' + "\n".join(image_cards) + '''</div></section><script>
const cards = [...document.querySelectorAll('[data-search]')];
document.getElementById('search').addEventListener('input', event => {
  const words = event.target.value.toLowerCase().trim().split(/\\s+/);
  cards.forEach(card => card.hidden = !words.every(word => card.dataset.search.includes(word)));
  document.getElementById('count').textContent = `${cards.filter(card => !card.hidden).length} listings`;
});
</script></html>'''


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=Path("data/snapshots/shop-serper-v1"))
    parser.add_argument("--output", type=Path, default=Path("evaluation/results/snapshot-preview.html"))
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render(args.snapshot), encoding="utf-8")
    print(f"Open {args.output.resolve()} in your browser. Photos require internet access.")


if __name__ == "__main__":
    main()
