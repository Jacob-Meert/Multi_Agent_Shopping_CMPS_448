# Shop / Serper evaluation snapshot v1

Collected December 3, 2026 for the CMPSC 448 evaluation. This is a fixed test
fixture made from real search responses. Prices and stock describe the capture,
not current availability. The original synthetic fixture in `data/mock/` and the
default evaluation profiles remain available.

| File | Contents |
| --- | --- |
| `catalog.json` | 200 existing-schema `Product` records from Shop MCP |
| `inspirations.json` | 30 existing-schema `InspirationImage` records found with Serper |
| `profiles.json` | 10 fictional evaluation profiles with constraints and 14 linked style references |
| `collection_plan.json` | The 50 product and 15 inspiration queries, quotas, and requested sizes |
| `manifest.json` | Original product records, timestamps, query ranks, size evidence, image checks and curation notes |
| `checksums.json` | SHA-256 of the frozen JSON files, using UTF-8 text with LF line endings |

The catalog contains 60 tops, 60 pants, 60 jackets and 20 dresses from 146
retailers. Prices range from $8.91 to $608.00. Recorded sizes are M (112),
L (36), S (24), XL (12), XXL (12) and XS (4). There are 51 listings below $35,
79 from $35 to below $70, 38 from $70 to below $120, 21 from $120 to below
$250, and 11 at $250 or above.

Queries span Streetwear, Minimalist, Old Money, Vintage/Retro, Grunge, Business
Casual, Smart Casual, Athletic/Athleisure, Techwear, Y2K, Workwear, Preppy, Quiet
Luxury, Alternative and Casual Basics. An aesthetic in the manifest records how
the listing was found. It is not an exclusive style label or an approval label.

## How the records were selected

Product collection used the existing Shop MCP adapter's read-only search method.
Each query requested 30 results in USD, shipping to the US, with the category
and letter-size filters recorded in the plan. The first four distinct usable
listings per query were retained. No recommendation scores were used to choose
products, and no prices, fabrics, brands or stock were invented.

Each product ID is the exact available variant returned by Shop. Only that
variant's own letter size is included. Other sizes advertised in a product's
option menu do **not** establish availability. Duplicate seller/product families
were removed, so separate sizes of one listing cannot fill multiple slots.
Numeric-only sizing, missing descriptions/photos, unavailable variants,
non-USD prices and results whose actual size differed from the query were skipped.
The original response for every retained listing is in `manifest.json`.

This deliberately preserves messy merchant descriptions, off-style search
results, pricing differences and near-matches. For example, eight retrieved
black oversized hoodies vary in composition, visible branding and drawstring
details. Product descriptions remain source claims; they have not all been
independently verified against their photos. Categories use the query's Shop
taxonomy filter mapped to the app's four broad fixture categories.

Serper supplied the inspiration URLs, source links and captions. The existing
adapter excludes Pinterest, Instagram, TikTok and Facebook. Blocked or unreadable
image links were skipped after robots and header checks. The first two accessible
distinct image URLs per aesthetic were inspected by the assistant, which wrote
the visible-clothing descriptions. There are 30 references; the two Alternative
references show different views of the same outfit. Some web results are outfit
collages or merchant illustrations; photographic authenticity is not established.
Material claims such as cashmere and waterproofing are not inferred from images.

All 200 main product images returned HTTP 200 and a supported image content type
at collection. All 30 final inspiration images were successfully downloaded for
temporary inspection. The versioned dataset stores links and descriptions, not
image binaries. Image checks and inspiration content hashes are recorded in the
manifest; these checks do not guarantee future access or access from Claude's
servers.

## What the profiles mean

The ten profiles are assistant-authored fictional test scenarios, not real
users discovered by Serper. They make 21 total item requests, spanning multiple
garments, budgets and explicit restrictions. Examples include a drawstring-free
hoodie, office-appropriate trousers, waterproof rainwear, Y2K without glitter,
and workwear without faux leather. Both systems receive the same confirmed
style text and descriptions of the associated inspiration images.

Every profile has enough catalog items to satisfy category, size and budget
constraints together. This only checks hard feasibility; it does not certify
that those items match the profile's taste. The original deliberately impossible
profiles remain in `evaluation/profiles.json` for separate constraint checks.

There are **no human approval labels**. `user_approved` is null for inspiration
records. The `liked` references in profiles are authored experimental inputs.
Before claiming agreement with people, have teammates independently label a
sample of profile/product pairs without seeing the recommending system. Record
suitability, a 1–5 relevance score, an exact violated restriction or none, and a
short reason. Preserve this dataset and the old results when comparing runs.

## Review and run in Git Bash

Run these commands from the repository root, with dependencies already installed.

```bash
source .venv/Scripts/activate
python -m evaluation.preview_snapshot
```

Open `evaluation/results/snapshot-preview.html` in a browser to browse all
products, style references and profiles. It has a text filter and source links.
Opening the gallery loads remote images, but does not call Shop, Serper or Claude.

Run the existing evaluator with the scripted model to check the workflow:

```bash
python -m evaluation.evaluate \
  --catalog data/snapshots/shop-serper-v1/catalog.json \
  --profiles data/snapshots/shop-serper-v1/profiles.json \
  --repeats 3 \
  --output evaluation/results/snapshot-mock.json
```

This run needs no keys, search services or real retailer carts. Scripted model
scores test wiring and cannot establish recommendation quality.

Use Claude with product photos for both recommendation systems and the independent
judge (paid calls; requires `ANTHROPIC_API_KEY` in `.env`):

```bash
./.venv/Scripts/python.exe -m evaluation.evaluate \
  --model claude --repeats 3 --image-mode on \
  --catalog data/snapshots/shop-serper-v1/catalog.json \
  --profiles data/snapshots/shop-serper-v1/profiles.json \
  --output evaluation/results/claude-snapshot-images.json
```

For text-only evaluation, replace `--image-mode on` with `--image-mode off` and
choose a different output filename. With the default `auto`, custom catalogs
use photos and the built-in swatch fixture uses text only. The same resolved
mode always applies to the baseline, multi-agent workflow and judge.

Both systems first choose a listing from text, then inspect only its main photo
once before accepting or declining it. The baseline makes its own decision;
the multi-agent workflow also has the Critic. Missing or unreadable photos skip
the item and consume an attempt. Each case records `photo_inspection` counts
for accepted, declined, failed and missing photos, with reasons in interactions.
Photo calls are included in model usage and runtime; failed calls with unknown
usage make token and cost totals unavailable instead of reporting zero cost.
The report records resolved `image_mode` and CLI `requested_image_mode`.

Earlier reports produced before this change used photos only for the multi-agent
Shopper and judge. Preserve those reports separately; rerun both systems for a
comparison with equal photo access. The scripted tests do not establish Claude's
performance or guarantee that image hosts are accessible from Claude's servers.

Catalog search and simulated verification always read the local JSON. Claude
still requires the internet. A photo-enabled run also depends on remote image
hosts. These files do not evaluate live search or the Curator's interactive chat,
and they do not change the web demo's default synthetic catalog.

## Collect a later version

Collection uses the configured `SERPER_API_KEY` and consumes Serper search
credits. Shop MCP needs no key. The collector makes no Claude calls and never
creates retailer carts. Keep caches in the ignored `evaluation/results/` folder.
Copy `collection_plan.json` into a new `data/snapshots/shop-serper-v2/` directory
first and change its `dataset_id` to `shop-serper-v2`, then run:

```bash
python -m evaluation.collect_snapshot \
  --plan data/snapshots/shop-serper-v2/collection_plan.json \
  --output data/snapshots/shop-serper-v2 \
  --cache evaluation/results/snapshot-v2-collection.json
```

The collector resumes completed queries from its cache and refuses
to overwrite an existing catalog. New results need image access checks, visual
descriptions, reviewed profiles, provenance and checksums before being treated
as another frozen release. Search results can change, so a refresh will not
recreate this release byte-for-byte. Product and image content remains attributable
to its original sources; collection does not confer redistribution rights.
