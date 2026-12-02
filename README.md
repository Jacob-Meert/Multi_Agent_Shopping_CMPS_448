# Multi-Agent Fashion Shopping

This CMPSC 448 project turns style inspiration and shopping constraints into a unified clothing cart. [plan.md](plan.md) is the shared design specification. The local demo uses a scripted model, 189 synthetic clothing listings, 36 inspiration references, and simulated retailer checkout.

## Run locally

Use Python 3.11 or later. From the repository root in PowerShell, run

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe app.py
```

These commands call the virtual environment's Python directly. If you prefer to use plain `python`, run `.\.venv\Scripts\Activate.ps1` after creating the environment. On macOS or Linux, use `.venv/bin/python` directly or activate it with `source .venv/bin/activate`. Use `cp .env.example .env` to copy the settings file on macOS or Linux.

The `.env` file is optional for the demo. In Git Bash on Windows, activate the environment with `source .venv/Scripts/activate` and run `python app.py`. Open [the local demo](http://127.0.0.1:8000) and select **Use sample style**, or enter a description and upload photos. The fixture supports the categories `top`, `jacket`, `pants`, and `dress`. Rate the suggested images, confirm the style, review the cart, and choose **Prepare checkout** to see the simulated retailer links. A different port can be set with `.\.venv\Scripts\python.exe app.py --port 8001`.

The demo keeps session state in memory. Photos can be PNG, JPEG, WebP, or GIF, up to 7 MB combined. The shopping time and token limits are unset by default. Set `SHOPPING_TIME_SECONDS` or `SHOPPING_TOKEN_LIMIT` in `.env` to exercise those paths. Token cutoffs require token counts from the model adapter. The scripted model reports zero tokens. `SHOPPING_MAX_PROPOSALS` defaults to 20 search turns per window and gives the user the same extend-or-review choice when reached. Extending renews the window while keeping the cart and rejection history. The graph checks resource limits between complete proposal turns. Live adapters should set timeouts on individual requests.

## Project structure

| Location | Responsibility |
| --- | --- |
| `schemas.py`, `state.py` | Validated records and the typed LangGraph state |
| `config.py`, `llm.py` | Environment settings, shared multimodal protocol, structured responses, and usage accounting |
| `graph.py` | Sequential orchestration, conditional routes, human interrupts, and in-memory checkpoints |
| `agents/` | Agent prompts and behavior |
| `tools/` | Provider protocols, JSON catalog adapter, simulated cart tool, and deterministic constraint checks |
| `demo.py` | Scripted model and fixture loading for the mock tools |
| `mock_data/` | Pipe-delimited product and inspiration fixtures |
| `app.py`, `web/` | Local HTTP demo and browser screens using the Python standard library and plain JavaScript |
| `evaluation/` | Profiles, baseline, independent evaluator, comparison runner, and result exports |
| `tests/` | Schema, utility, workflow, evaluation, and HTTP integration tests |

## Mock catalog

The [product fixture](mock_data/products.psv) contains 64 tops, 47 jackets, 47 pairs of pants, and 31 dresses across 15 overlapping aesthetics. Listings use `example.invalid` URLs and `Mock` retailer labels. Prices and size availability are synthetic, including for recognizable retailer names. The [inspiration fixture](mock_data/inspiration.psv) combines outfit descriptions with color palettes. The mock image tool ranks descriptions using style keywords and shows three unseen references per round. The demo illustrates both products and references with color swatches.

For a comparison, try **Techwear waterproof black nylon technical vest utility jacket** and **Old Money cable-knit cream wool sweater navy club blazer** in separate sessions. Use one top, one jacket, size M, and a $380 budget in both runs. For a closer constraint test, request a black oversized hoodie. The catalog includes seven near-matches from $31 to $298 with differences in branding, drawstrings, zipper construction, fabric, and availability. The scripted Critic exercises rejection, appeal, and constraint paths. Judging subtler preferences such as hood construction requires a model adapter.

## Agent interfaces

| Agent | Entry points | Behavior |
| --- | --- | --- |
| Style Curator | `rewrite_profile`, `search_images` | Uses inspiration, approvals, denials, and cart removals to update the style. The graph stores up to 20 positive references and 10 negative references, evicting the oldest first. |
| Shopper | `propose`, `consider_appeal` | Searches the missing categories and chooses one plausible candidate. It receives the Critic's rejection reason and may appeal once per product. |
| Critic | `judge`, `trim` | Uses the same style references as the Shopper and a stricter prompt. It makes the final appeal decision and chooses items to trim when verification brings the cart over budget. |
| Purchaser | `verify`, `checkout` | Checks current category, size, price, and cartability. It groups verified items by retailer and retrieves checkout links. Payment takes place on the retailer's site once a live adapter is integrated. |

The graph applies state updates and enforces final rejections, appeal history, and cart deduplication. It excludes items the user removed during review from subsequent proposals in that session. Both restart paths preserve the items the user kept. The model, products, images, verification, cart adapter, and settings are injected into `build_graph`. Use a unique `session_config` thread ID per workflow, invoke with `UserInput.model_dump()`, and resume with LangGraph `Command` when the graph returns an interrupt. The interrupt payload includes a `kind` so a UI can choose the corresponding form. [LangGraph interrupt documentation](https://docs.langchain.com/oss/python/langgraph/interrupts)

## Connect a provider

1. **Model** — Implement `MultimodalModel.generate` in a new adapter. Convert the task, instructions, context, and role-labelled images to the provider's format. Return structured data and input/output token counts in `ModelResponse`. All four agents receive the same adapter instance. For estimated API cost, return the cost directly or configure the input and output rates per million tokens.
2. **Product search** — Implement `ProductSearchTool.search` and `get_product_details`. Normalize categories and letter sizes, use stable unique IDs across retailers, and honor exclusions, size, maximum price, and result limits. The Shopper calls details after selecting a candidate. The offline JSON adapter uses this same interface.
3. **Inspiration search** — Implement `ImageSearchTool.search` with text and image references. Return image URLs, source URLs, and optional descriptions. Use the exclusion set to skip references already seen.
4. **Verification and carts** — Implement `VerificationTool.verify_item`, `RetailerCartTool.create_cart`, and `get_checkout_link`. Return authoritative current product details with cartability for the requested size. Create one cart per group, honor the idempotency key on retries, and raise `CartToolError` for a recoverable checkout failure.
5. **Wire the adapters** — Keep credentials in environment variables and inject adapters where the graph is built. Use `demo.py` as the local wiring example. The web demo is a temporary frontend while the team chooses a framework.

## Evaluation and tests

```powershell
.\.venv\Scripts\python.exe -m evaluation.evaluate
.\.venv\Scripts\python.exe -m pytest -q
```

The evaluation runs ten handcrafted profiles through the single-agent baseline and multi-agent workflow with identical confirmed style and constraints. The independent evaluator gets products and reference criteria with system names and Critic decisions omitted. Recommendation quality is scored before review, and constraint metrics are recorded both before review and after verification. The JSON report includes per-profile ratings, interaction traces, model calls, tokens, estimated cost, timing, and aggregated metrics. The Critic effectiveness score is the difference in independently rated suitability between final approvals and final rejections, in percentage points. Empty recommendation sets and unavailable metrics appear as JSON `null`. Evaluator usage is recorded separately from the recommendation runs.

The default export is `evaluation/results/comparison.json`. Use `--output` for another path, `--profiles` to load a different profile file, and `--catalog` to load a fixed JSON array matching `Product` in `schemas.py`. To use an injected model and a live, read-only product source for a smoke run, call `evaluation.evaluate.run_comparison` in Python. Both systems have simulated verification and the multi-agent checkout is wired directly to simulated carts. Use a fixed catalog for the offline experiment. The fixture and scripted model are intended for smoke testing; the exported results from that setup cannot support a conclusion about recommendation quality.

## Open decisions and teammate handoffs

| Owner | Independently implementable work |
| --- | --- |
| Model and Critic | Choose the shared multimodal model, implement its adapter and usage reporting, tune strict review and rare appeals, and propose time/token cutoffs from measured runs. |
| Style Curator and UI | Select Pinterest or another image source, build its adapter, and choose the web UI framework. Use the existing interrupt payloads to connect the screens. |
| Shopper | Select Shop MCP or another product source, implement search and details, and tune search queries and exploratory selection. |
| Purchaser | Select and test a retailer cart integration, implement stock/category/cartability checks, and verify retailer checkout link retrieval. |
| Jason / evaluation | Pick the fixed dataset, map it to `Product`, refine the reference criteria, and run the controlled comparison with the selected model. |
