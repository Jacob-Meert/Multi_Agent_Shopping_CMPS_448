# Multi-Agent Fashion Shopping

This CMPSC 448 project turns style inspiration and shopping constraints into a unified clothing cart. [docs/authoritative/plan.md](docs/authoritative/plan.md) is the shared design specification and the single source of truth. The local demo uses a scripted model, 189 synthetic clothing listings, 36 inspiration references, and simulated retailer checkout.

> **Token-saving rule:** agents view each clothing image at most once per session and then work from its text description. Do not send images from anywhere but `fashion/models/vision.py` (the independent evaluator is the one exception). See "Design decision: view each image once" in [plan.md](docs/authoritative/plan.md).

Coding agents and teammates: read [AGENTS.md](AGENTS.md) before installing anything or changing the layout.

## Repository layout

```
Multi_Agent_Shopping_CMPS_448/
├── docs/
│   └── authoritative/
│       └── plan.md            # design spec, single source of truth
│
├── fashion/                   # backend Python package
│   ├── demo.py                # scripted mock model, mock image search, fixture loading, demo graph wiring
│   ├── core/                  # data and rules, no LLM calls
│   │   ├── schemas.py         # validated records (Product, CartItem, UserInput, ...)
│   │   ├── state.py           # typed LangGraph state
│   │   ├── config.py          # settings read from .env
│   │   └── rules.py           # deterministic budget, size, category, and FIFO checks
│   ├── models/                # the LLM layer
│   │   ├── base.py            # shared multimodal protocol, structured responses, usage accounting
│   │   ├── claude.py          # Claude API adapter, fixed to Claude Haiku 5.5
│   │   └── vision.py          # views each clothing image once and turns it into text
│   ├── agents/                # prompts and decisions
│   │   ├── base.py            # swappable agent contracts (Agents, CuratorAgent, ...)
│   │   ├── curator.py         # Style Curator
│   │   ├── shopper.py         # Shopper
│   │   └── critic.py          # Critic
│   ├── pipeline/              # LangGraph wiring
│   │   ├── graph.py           # Curator conversation loop, tool nodes, user interrupt, checkpoints
│   │   ├── shopping.py        # Shopper/Critic subgraph, usable on its own
│   │   ├── nodes.py           # model session and usage accounting for graph nodes
│   │   ├── carts.py           # keeps each store's real cart matching the app's cart
│   │   └── purchase.py        # Curator's purchase step: verify, Critic trim, per-retailer carts
│   ├── providers/             # the outside world: contracts plus real and mock adapters
│   │   ├── products.py        # ProductSearchTool contract + offline CatalogProductSearch
│   │   ├── images.py          # ImageSearchTool contract
│   │   ├── carts.py           # VerificationTool / RetailerCartTool contracts + SimulatedCartTool
│   │   ├── shop_mcp.py        # Shop MCP adapter: live search, verification, checkout links
│   │   ├── shop_keywords.txt  # live-store vocabulary: category IDs, colors, genders (Shopify taxonomy)
│   │   ├── keywords.py        # loads shop_keywords.txt and checks the agents' picks against it
│   │   └── serper.py          # Serper web image search for inspiration
│   └── api/
│       └── server.py          # local HTTP server: serves frontend/ and the /api endpoints
│
├── frontend/                  # everything the browser loads
│   ├── index.html
│   └── app.js
│
├── data/
│   ├── mock/
│   │   ├── products.psv       # pipe-delimited product fixture
│   │   └── inspiration.psv    # pipe-delimited inspiration fixture
│   └── snapshots/
│       └── shop-serper-v1/    # frozen real listings, style references, profiles and provenance
│
├── evaluation/                # baseline vs multi-agent comparison
│   ├── baseline.py            # single-agent baseline
│   ├── evaluate.py            # comparison runner and exports
│   ├── evaluator.py           # independent evaluator and metrics
│   ├── profiles.json          # handcrafted test profiles
│   ├── collect_snapshot.py    # read-only Shop/Serper collection, resumable cache
│   ├── preview_snapshot.py    # local dataset review gallery generator
│   └── results/               # run output; selected checkpoint reports tracked
│
├── tests/                     # schema, utility, workflow, evaluation, and HTTP tests
│
├── AGENTS.md                  # rules for coding agents and teammates
├── CLAUDE.md                  # points Claude Code at AGENTS.md
├── pyproject.toml             # pytest settings
├── requirements.txt
├── .env.example
└── .gitignore
```

Everything is imported through the `fashion` package, for example `from fashion.pipeline.graph import build_graph`. Run commands from the repository root.

## Run locally

Use Python 3.11 or later. From the repository root:

**macOS / Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m fashion.api.server
```

**Windows (PowerShell)**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m fashion.api.server
```

In Git Bash on Windows, activate with `source .venv/Scripts/activate` and run `python -m fashion.api.server`.

The `.env` file is optional for the demo. With `ANTHROPIC_API_KEY` set, the server uses Claude Haiku 5.5 (paid calls); `--mock` forces the scripted model. Evaluation uses the mock unless run with `--model claude`. Open [the local demo](http://127.0.0.1:8000) and describe your style and what you want in the chat box (photos are optional). Add `--live` for real Shop MCP products and checkout links; no account is needed, and it never pays. With `SERPER_API_KEY` set, `--live` also fills the inspiration board from web image search. The fixture supports the categories `top`, `jacket`, `pants`, and `dress`. Chat with the Curator, X any photo off the inspiration board, then press **Go shopping** to confirm the style and shop, then type "purchase my cart" to see the simulated retailer links. The scripted Curator matches keywords, for example "shop for 2 pants". A different port can be set with `python -m fashion.api.server --port 8001`.

The demo keeps session state in memory. Photos can be PNG, JPEG, WebP, or GIF, up to 7 MB combined. A shopping trip runs until every category is filled, the budget is used up, no matching products remain, or the Shopper has made `MAX_PROPOSALS_PER_TRIP` attempts (5 by default); after the cap, asking to keep going starts another trip with the same cart and rejections. There are no time or token cutoffs. `CURATOR_MAX_STEPS` caps Curator actions per user message at 8 by default. Live adapters should set timeouts on individual requests.

## Frontend

The frontend is the plain HTML and JavaScript UI in [`frontend/`](frontend/). It has no build step and no dependencies: `fashion/api/server.py` reads the files straight from `frontend/` and serves them.

| File | What it does |
| --- | --- |
| `frontend/index.html` | Page shell: intake form, chat screen, and finished screen |
| `frontend/app.js` | Screen logic: sends requests, reads the streamed events, renders chat, images, cart, and checkout links |

**How it talks to the backend.** The server is the only backend the UI needs.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/` , `/app.js` | Serve `frontend/index.html` and `frontend/app.js` |
| `POST` | `/api/start` | Start a session from the intake form (`UserInput`) |
| `POST` | `/api/resume` | Answer the current prompt: `{ session_id, interrupt_id, answer }` |
| `GET` | `/demo-checkout` | Placeholder page behind simulated checkout links |

Both `POST` endpoints stream newline-delimited JSON (`application/x-ndjson`): `progress` events (`agent` and `message`) as each agent step starts, which the page shows next to a spinner, then the next `chat` interrupt payload for the screen to render. Each answer is a `UserMessage`.

**Run it.** Start the server (`python -m fashion.api.server --mock`) and open http://127.0.0.1:8000. Edit the files in `frontend/` and refresh; there is nothing to rebuild.

**Adding a framework later.** The UI is plain HTML, CSS, and JavaScript with no build step. If the team ever adds a framework (React, Svelte, ...), it lives entirely inside `frontend/`: `package.json` and the lockfile at `frontend/`, dependencies in `frontend/node_modules/` (git-ignored), build output in `frontend/dist/` (git-ignored). Point `WEB` in `fashion/api/server.py` at the build output, and keep using the same `/api/start` and `/api/resume` contract.

## Mock catalog

The [product fixture](data/mock/products.psv) contains 64 tops, 47 jackets, 47 pairs of pants, and 31 dresses across 15 overlapping aesthetics. Listings use `example.invalid` URLs and `Mock` retailer labels. Prices and size availability are synthetic, including for recognizable retailer names. The [inspiration fixture](data/mock/inspiration.psv) combines outfit descriptions with color palettes. The mock image tool ranks descriptions using style keywords and returns up to six unseen references per search. The demo illustrates both products and references with color swatches.

For a comparison, try **Techwear waterproof black nylon technical vest utility jacket** and **Old Money cable-knit cream wool sweater navy club blazer** in separate sessions. Use one top, one jacket, size M, and a $380 budget in both runs. For a closer constraint test, request a black oversized hoodie. The catalog includes seven near-matches from $31 to $298 with differences in branding, drawstrings, zipper construction, fabric, and availability. The scripted Critic exercises rejection, appeal, and constraint paths. Judging subtler preferences such as hood construction requires a model adapter.

The new [Shop/Serper snapshot](data/snapshots/shop-serper-v1/README.md) provides 200 real product records, 30 sourced inspiration references and 10 fictional evaluation profiles. It preserves the existing schemas and leaves the default mock demo intact. The dataset README includes Git Bash commands, source/stock caveats, human-labeling guidance, and Claude comparison commands with matching image access for both systems. Run `python -m evaluation.preview_snapshot` to generate a searchable browser gallery in `evaluation/results/snapshot-preview.html`.

## Agent interfaces

| Agent | Entry points | Behavior |
| --- | --- | --- |
| Style Curator | `take_turn`, `rewrite_profile`, `search_images` | Chooses one action per step in the conversation, including shopping and purchasing (`fashion/pipeline/purchase.py`). Uses inspiration, the board, and stated preferences to update the style. Up to 20 liked style descriptions (text, not images) reach the Shopper and Critic, evicting the oldest first. There are no negative examples. |
| Shopper | `propose`, `consider_appeal` | Searches the missing categories and chooses one plausible candidate. It receives the Critic's rejection reason and may appeal once per product. |
| Critic | `judge`, `trim` | Uses the same style references as the Shopper and a stricter prompt. It makes the final appeal decision and chooses items to trim when verification brings the cart over budget. |

The graph applies state updates and enforces final rejections, appeal history, and cart deduplication. It excludes items the user removed during review from subsequent proposals in that session. Shopping again preserves the items the user kept. To swap an agent, pass `Agents(shopper=my_shopper)` with any module or object that has the functions in `fashion/agents/base.py`. The model, products, images, verification, cart adapter, and settings are injected into `build_graph`. Use a unique `session_config` thread ID per workflow, invoke with `UserInput.model_dump()`, and resume with LangGraph `Command` when the graph returns an interrupt. Each interrupt is a `chat` payload, and the answer is a `UserMessage`. [LangGraph interrupt documentation](https://docs.langchain.com/oss/python/langgraph/interrupts)

## Connect a provider

1. **Model** — Implement `MultimodalModel.generate` (`fashion/models/base.py`) in a new adapter under `fashion/models/`. Convert the task, instructions, context, and role-labelled images to the provider's format. Return structured data and input/output token counts in `ModelResponse`. All three agents receive the same adapter instance. For estimated API cost, return the cost directly or configure the input and output rates per million tokens.
2. **Product search** — Implement `ProductSearchTool.search` and `get_product_details` (`fashion/providers/products.py`). Normalize categories and letter sizes, use stable unique IDs across retailers, and honor exclusions, size, maximum price, and result limits. The Shopper calls details after selecting a candidate. The offline JSON adapter uses this same interface. Shop MCP goes in `fashion/providers/shop_mcp.py`.
3. **Inspiration search** — Implement `ImageSearchTool.search` (`fashion/providers/images.py`) with a text query. Return image URLs, source URLs, and captions, and skip the excluded URLs. `fashion/providers/serper.py` is the live adapter.
4. **Verification and carts** — Implement `VerificationTool.verify_item`, `RetailerCartTool.create_cart`, and `get_checkout_link` (`fashion/providers/carts.py`). Return authoritative current product details with cartability for the requested size. Create one cart per group, honor the idempotency key on retries, and raise `CartToolError` for a recoverable checkout failure.
5. **Wire the adapters** — Keep credentials in environment variables and inject adapters where the graph is built. Use `fashion/demo.py` as the local wiring example.

## Evaluation and tests

```bash
python -m evaluation.evaluate
python -m pytest -q
```

The evaluation prints progress for each profile and stage. To try one profile before running the full Claude comparison, run `python -m evaluation.evaluate --model claude --profile neutral-minimalist --output evaluation/results/claude-smoke.json`. Claude runs make paid API calls. The JSON report is written when the run finishes.

Use `--repeats 3` for three paired runs on every profile. The default is one run per profile. Use `MAX_PROPOSALS_PER_TRIP` to set both workflows' attempt cap. The runner prepares and records one shared search query per category and profile before the paired runs. It records that setup's model usage and time separately from each workflow. Both workflows apply the same highest-price-first rule after simulated verification.

Evaluation supports `--image-mode auto|on|off` for both recommendation systems and the independent judge. The default `auto` disables photos for the built-in swatches and enables them for a custom `--catalog`. `on` enables inspection and `off` makes all three text-only. The baseline and Shopper select a listing from text, inspect its main photo once using the same function, and skip declines or unreadable images within the same attempt cap. The Critic still reads the resulting description. Reports record the resolved `image_mode`, `inspect_product_images`, CLI `requested_image_mode`, and per-system `photo_inspection` outcome counts. Photo calls count toward usage and runtime; unknown usage after failed calls stays undefined. Live demo image behavior is unchanged.

The evaluation runs ten handcrafted profiles through the single-agent baseline and multi-agent workflow with identical confirmed style and constraints. The independent evaluator gets products and reference criteria with system names and Critic decisions omitted. Recommendation quality is scored before review, and constraint metrics are recorded both before review and after verification. The JSON report includes per-profile ratings, interaction traces, model calls, tokens, estimated cost, timing, and aggregated metrics. The Critic effectiveness score is the difference in independently rated suitability between final approvals and final rejections, in percentage points. Empty recommendation sets and unavailable metrics appear as JSON `null`. Evaluator usage is recorded separately from the recommendation runs.

The headline `recommendation_success_rate` counts suitable items per requested slot, so empty slots give no credit. The report also includes `suitability_among_recommendations` and mean 1–5 `style_relevance`. The summary first averages repeats within each profile and then weights profiles equally. An empty cart has zero success for a nonempty request and no mean relevance. `paired_comparison` reports multi-agent minus single-agent differences by profile and across the profiles for each repeat, with the mean, minimum, maximum, and sample standard deviation. The judge reuses ratings for identical products on the same profile across repeats.

Record explicit restrictions in each profile's `disliked` list. A missing preference can lower the relevance score. A preference violation counts only when the evaluator cites a matching `disliked` entry, which the report includes as `violated_rule`. An item is suitable when its relevance is at least 4 out of 5 and no verified restriction was violated.

The default export is `evaluation/results/comparison.json`. Use `--output` for another path, `--profiles` to load a different profile file, and `--catalog` to load a fixed JSON array matching `Product` in `fashion/core/schemas.py`. To use an injected model and a live, read-only product source for a smoke run, call `evaluation.evaluate.run_comparison` in Python. Both systems have simulated verification and the multi-agent checkout is wired directly to simulated carts. Use a fixed catalog for the offline experiment. The fixture and scripted model are intended for smoke testing; the exported results from that setup cannot support a conclusion about recommendation quality.

## Open decisions and teammate handoffs

| Owner | Independently implementable work |
| --- | --- |
| Model and Critic | Choose the shared multimodal model, implement its adapter and usage reporting, tune strict review and rare appeals. |
| Style Curator and UI | Choose the web UI framework. Use the `chat` interrupt payload to connect the screen. |
| Shopper | Select Shop MCP or another product source, implement search and details, and tune search queries and exploratory selection. |
| Purchasing | Select and test a retailer cart integration, implement stock/category/cartability checks, and verify retailer checkout link retrieval. |
| Jason / evaluation | Pick the fixed dataset, map it to `Product`, refine the reference criteria, and run the controlled comparison with the selected model. |

Completed Claude checkpoint reports are preserved under [evaluation/results/](evaluation/results/README.md). That index distinguishes the current comparison from historical runs with different scoring or image access. New generated output remains ignored unless its exact filename is added to `.gitignore`; collection caches, smoke reports, logs and downloaded review images stay local.
