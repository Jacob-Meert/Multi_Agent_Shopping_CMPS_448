# Multi-Agent Fashion Shopping System: Design Spec

CMPSC 448 Final Project. Demo and report due Dec 4, 2026.

This document is the shared spec for teammates and for any coding agent building the system. Items marked **TBD** have not been decided yet. Do not fill them in without checking with the team.

---

## 1. Overview

A user provides inspiration photos and/or a text description of a style, plus what they want to buy. Three agents work in a loop that starts and ends with the Style Curator:

1. **Style Curator** chats with the user throughout. It refines their style using web image search (Serper), goes shopping when told to, presents the cart, and handles the purchase.
2. **Shopper** searches for products that roughly match the style and proposes them one at a time.
3. **Critic** strictly judges each proposed item against the user's style and decides whether it enters the cart.

When the Shopper/Critic loop finishes, the conversation returns to the **Style Curator** with the new cart. When the user asks to buy, it verifies the cart against the user's constraints and loads it into retailer carts. The user completes payment themselves. Control then stays with the user and Curator, so the user can retry the purchase, refine their style, or shop again.

The user sees one unified cart and never has to visit sites one by one.

### Why multi-agent
- **Shopper vs Critic** is an adversarial setup. The Shopper is intentionally loose so it surfaces items the Critic would not have searched for itself. The Critic is strict so that only strong matches reach the user.
- Each agent has its own role, prompt, and tools, which keeps context small and behavior easier to debug and evaluate.
- The **Curator** is the user-facing agent at both ends of the loop. Retrying a purchase or changing direction continues the same session instead of requiring a separate final agent.

---

## 2. Scope and simplifications

- **Sizing:** letter sizes only (S, M, L, etc.). No length or numeric measurements for any clothing.
- **Payment:** the system never pays. The Style Curator loads retailer carts and returns checkout links. Tracking what the user later buys is out of scope: the cart and its checkout links are the end result.
- **Persistence:** none. Chats are not persistent.
  - Each page load starts a new chat. The session ID lives only in the page's JavaScript memory (no cookies, `localStorage`, or URL), so reloading or closing the tab ends the chat, and it cannot be reopened or listed.
  - The server holds session state in LangGraph's in-memory checkpointer (`InMemorySaver`, `fashion/pipeline/graph.py`) while it runs. Restarting the server clears every session.
  - Nothing is saved to disk: no chat history, photos, taste profiles, or carts. Retailer carts created through Shop MCP live on the retailer's side; the app does not keep them after the chat ends.
- **Model:** all three agents use the **same multimodal model**. They differ only in prompt, context, and tools. Claude Haiku 5.5 (`claude-haiku-5-5`) through the Anthropic API, for the entire repository. The ID is fixed in `fashion/models/claude.py` and is not configurable.
- **Framework:** LangGraph.
- **Input:** one chat box. No form fields.
- **UI:** plain HTML, CSS, and JavaScript in `frontend/`, with no framework or build step.

---

## 3. User inputs

| Input | Notes |
|---|---|
| Chat text | Style, items wanted, budget, and size, all in the user's own words. There are no separate fields |
| Photos (optional) | Inspiration images attached to the first message |

The Curator reads these from the conversation:

| Value | If missing |
|---|---|
| Items (any clothing category, with counts) | Vital. The Curator asks |
| Size (letter size) | The Curator asks. If the user has no preference, it is left out of the search |
| Budget (total for the cart) | Not vital. Left out of the search |

All agents are told these constraints. The **Style Curator has the final say** on whether they are met.

---

## 4. Agents

All agents share one multimodal model. The table summarizes each agent; details follow.

| Agent | Stance | Main inputs | Main outputs | Talks to |
|---|---|---|---|---|
| Style Curator | Collaborative on style, rule enforcer at purchase | User inspiration, the inspiration board, final cart, constraints, chat messages | Liked style descriptions, text taste profile, verified per-retailer carts, checkout links | User, (feeds) Shopper and Critic, Critic (budget overflow) |
| Shopper | Loose, exploratory | Taste profile, liked style descriptions, constraints, rejection reasons | Item proposals, at most one appeal per item | Critic |
| Critic | Strict, adversarial | Same as Shopper, plus each proposed item | Approve or reject (with reason), final call on appeals, budget trims | Shopper, Style Curator |

### Design decision: view each image once, then use text (saves tokens)

**Decision:** during shopping, the model views a clothing image **at most once per session**. That view produces a detailed text description, and every later step uses the text. **Do not add images to any other agent call without checking with the team.**

**Why:** images are expensive input, and the earlier design resent them on every call. With up to 20 style images and a Shopper plus a Critic call for every proposal, style images would be resent dozens of times per shopping trip, before appeals. Now they are sent zero times while shopping.

| Image | Viewed when | What agents use afterwards |
|---|---|---|
| User upload | Once, at intake | Description in `liked` |
| Web image result | Once, when searched (up to 12 per search) | Description on the inspiration board if the Curator approves it. Mismatches are discarded. A photo the user X's is removed along with its description |
| Product photo | Once, when the Shopper finds the listing promising (main photo only; other candidates are not viewed). Without a readable photo the item is skipped | `appearance` text on the proposal and cart item |

Rules for anyone changing the code:
- `fashion/models/vision.py` is the only shopping-agent code that may send images to the model. The Shopper, Critic, Curator conversation, taste profile rewrite, appeals, and budget trim send text only (`images=[]`).
- The **user** still sees the real inspiration images and product photos. URLs are kept for display, duplicate checks, and image search references, not for later model calls.
- Descriptions state only what is visible, and list unclear details as uncertain.
- The Shopper and Critic receive the full liked descriptions: user uploads and the photos on the board. **There are no negative examples.** A removed photo or cart item is never shown to them.
- Viewed URLs are remembered, so an image that was rejected or could not be read is not viewed again. Product descriptions are kept for the session, so a product that comes up again is not viewed again.
- **Exception:** the independent evaluator (`evaluation/evaluator.py`) views product photos, once per distinct product record, because it must judge without relying on the agents' descriptions.
- **Tradeoff:** details missing from a description are lost to every agent, so description quality matters. It has **not yet been tested with the real model**.
- `test_each_image_is_viewed_once_and_only_by_view_tasks` in `tests/test_graph.py` enforces this.

### 4.1 Style Curator
**Job:** chat with the user and call tools, one action at a time, until it replies and waits. It captures the user's style, sends the Shopper and Critic shopping on request, and handles the purchase.

**Style curation:**

- Starts from the user's photos and/or text description.
- Searches the web for images with Serper. Every query asks for **aesthetic clothing outfit** pictures, in the Curator's prompt and enforced in code. Pinterest, Instagram, TikTok, and Facebook results are skipped (Pinterest's guidelines prohibit unauthorized data extraction, and the others blocked their full-size images). Images are not saved to disk.
- If the user has not said menswear, womenswear, or either, the Curator asks once before the first search and puts the answer in the query.
- Plain `http://` image links are requested over `https://`, since the model only downloads https images.
- The app downloads each web photo itself, the way a browser would, and sends the model the bytes; many sites refuse the model API's own image fetcher. Only public `https://` addresses are downloaded, up to the model's per-image size limit. A failed download falls back to sending the link.
- A photo whose site refuses access (for example in `robots.txt`) is skipped, with no other copy viewed in its place. It does not count as a view.
- Declines any photo whose main garments conflict with a stated preference.
- Views up to **12** new images per search, **once each**, and stops when the board is full. Approved images get a heavily detailed text description and appear on the **inspiration board** one by one as they are approved; the rest are discarded and not viewed again.
- User-uploaded photos are also viewed and described once, at intake, and count as liked.
- The board holds **6** photos. The user can **X any photo** to remove it, which frees a spot. The next search fills the open spots. A removed photo is not shown again and is not used as a negative example.
- Repeats for as long as the user wants. There is no minimum image count. The first message describes both the style and what to buy; the Curator refines its understanding of the style and presents it each round.
- The chat has two buttons: **Send** and **Go shopping**. Everything typed is interpreted by the Curator (refining, removing, purchasing, finishing).
- Pressing **Go shopping** confirms the style and starts shopping for the items in the conversation. It is the only way to unlock shopping, enforced in code; typing it is not enough the first time. The Curator asks for a missing item or size while refining; after the press it asks only if it does not know what to buy. The style stays confirmed for the session, so later trips can be requested in chat.
- Owns the **text taste profile** and rewrites it when the board changes or the user states a preference in chat. Until the style is confirmed, every chat message is passed to the rewrite, so a short answer such as "menswear" is never lost. Photo removals are applied with the user's next message, so an X costs no model call by itself.

**Outputs:**
- **Liked styles:** text descriptions of user uploads and the photos on the board. Agents read the text, never the image. Capped at **20**, oldest dropped first (FIFO). User uploads are not protected from eviction.
- **Text taste profile:** a written description of the user's taste, updated over time.
- **Verified per-retailer carts and checkout links** (from purchasing, below).

**Retailer carts:** the app's cart is the source of truth, and each store's real cart is kept matching it, without an account. A Critic approval adds the item to that store's cart; a user removal, failed check, or budget trim takes it out. A store that cannot be reached is reported and retried at the next change or purchase.

**Purchasing** (when the user asks to purchase):
- Checks every item against the specs (letter size available, correct category, can be added to a cart). Items that fail are **dropped silently**.
- Checks the cart total against the budget. If over budget, sends the cart to the **Critic** to trim, then rechecks.
- Checks that the **one cart per retailer** (below) matches the app's cart.
- Returns each retailer cart's link. The user sees a single unified cart and pays on each retailer's site themselves.
- Reports any cart-loading failure to the user. The user can then **retry the purchase**, redo style curation, shop again, or finish. These choices are also available after a successful purchase attempt.
- A retry reruns verification and the budget check, since stock and prices may have changed.

### 4.2 Shopper
**Job:** find candidate products and propose them to the Critic one at a time.

- Prompted to be **loose**. Proposes items that plausibly fit, including ones that stretch the style a bit.
- Sees the same style inputs as the Critic (taste profile, liked style descriptions) plus the constraints. Writes a short search query from few-shot examples, and picks search filters only from the store vocabulary in `fashion/providers/shop_keywords.txt`: a narrower store category inside the requested one (for example t-shirt for a shirt), the colors the user asked for, and Male / Female / Unisex for menswear or womenswear. Code drops any pick that is not in the file, or a store category outside the requested one. The user's request in their own words goes with the search for ranking. Reads **listing text only** to find a promising item, then views that item's main photo **once** and writes its own description. It can **decline the item after viewing**. No one views the photo again until the user does. Its looser behavior comes **only from its prompt**.
- On rejection it gets **the reason only**. The rejected item is dropped and must not be proposed again.
- **Appeal:** for a given item the Shopper may send **one** message to argue the Critic is wrong. It should only appeal when it believes the item is an exceptionally good fit and the Critic is making a big mistake. The Critic's answer to the appeal is final.

### 4.3 Critic
**Job:** gatekeeper for the cart.

- Prompted to be **strict**. Judges each proposed item against the taste profile, the liked style descriptions, and the constraints. Sees **text only**.
- Approve: the item goes into the cart. This is the **only** way an item enters the cart, enforced in code. The Shopper has no cart access.
- Reject: the item is dropped and a short reason goes back to the Shopper.
- Answers at most one appeal per item. Its decision is final.
- **Budget trim:** if the Style Curator reports the cart is over budget, the Critic decides which items to remove. The Curator then presents the smaller cart and tells the user which items were removed to fit the budget.

---

## 5. Workflow

```mermaid
flowchart TD
    A[User's first message and optional photos] --> P[Write taste profile]
    P --> B{Style Curator picks an action}
    B -->|reply| U[User chats, X's photos, removes items]
    U --> P
    B -->|search inspiration| S[Serper search, approved photos stream onto the board] --> B
    B -->|remove photos / remove items / record preference| P
    B -->|shop, only after Go shopping is pressed| D0
    subgraph Shopping
        D0[Shopper searches and picks a promising listing] --> D1{Shopper views photo once}
        D1 -->|declines| I
        D1 -->|recommends| D[Shopper proposes item] --> E{Critic}
        E -->|approve| F[Add to app cart and store cart]
        E -->|reject + reason| G{Shopper appeals? once}
        G -->|no| I
        G -->|yes| H{Critic final decision}
        H -->|approve| F
        H -->|reject| I
        F --> I{Stop condition?}
        I -->|no| D0
    end
    I -->|yes| B
    B -->|purchase or retry: verify, trim if over budget, load carts| B
    B -->|finish| R[End session]
```

### Step by step
1. **Intake.** User sends a first chat message, optionally with photos. The Curator writes the first taste profile.
2. **Chat.** The Curator chooses one action at a time: search inspiration, remove photos, record a preference, record a budget or size, remove items, shop, purchase, finish, or reply. Replying waits for the user. The budget is always the total for the whole cart: the Curator records a new one as soon as the user states it, and "keep going" never replaces it with the amount left. Invalid actions are returned to the Curator as errors, and the number of actions per user message is capped.
   - The user can also X photos off the board and remove cart items directly in the UI. A changed board or a stated preference triggers a taste profile rewrite.
   - Removed cart items leave the cart and are not proposed again, but they do not change the style. They are not refilled until the user asks to shop again.
3. **Shopping.** Starts when the user presses **Go shopping**. After that, the user can ask for more shopping in chat. New categories are **added to what is already in the cart** and replace any unfilled request. With no new categories, it continues the open request. Per item: Shopper searches, views one promising item, and proposes it or declines it, Critic approves or rejects, Shopper may appeal once, Critic decides.
   - **Stops when any of these is true:**
     - every requested category is filled
     - the remaining budget cannot fit another item, or no matching products remain
     - the Shopper has made **5** attempts this trip (`MAX_PROPOSALS_PER_TRIP`). Live search keeps surfacing new products, and each rejected item costs about four model calls, so without a cap a strict Critic could keep a trip running for hundreds of calls. The Curator then says how many items were tried and what is still missing, and offers to keep looking
   - There are no time or token cutoffs. Every proposal is added to the cart, declined, or rejected, and declined or rejected items are not proposed again.
   - Control always returns to the Curator, which presents the cart. Shopping again keeps the cart and rejections.
4. **Purchase.** Curator drops items with bad specs (silently), sends over-budget carts to the Critic for trimming (and tells the user what was removed), loads per-retailer carts, and returns checkout links or reports a failure. The conversation then continues, so the user can retry or keep shopping.
5. **Finish.** The session ends when the user says they are done.

---

## 6. Agent interactions

| From | To | Message | When |
|---|---|---|---|
| User | Curator | Chat, photos X'd off the board, cart removals | Any time |
| Curator | Shopper, Critic | Taste profile, style descriptions, shopping request (via shared state) | Step 3 |
| Shopper | Critic | Item proposal | Step 3, each item |
| Critic | Shopper | Approve, or reject + reason | Step 3, each item |
| Shopper | Critic | One appeal message (rare) | Step 3, after a reject |
| Critic | Shopper | Final decision on appeal | Step 3 |
| Shopping | Curator | New cart + stop reason | End of step 3 |
| Curator | Critic | Over-budget cart | Step 4 |
| Critic | Curator | Items to remove | Step 4 |
| Curator | User | Unified cart + checkout links, or failure report | Step 4 |

The Curator passes style information only through shared state, which the other agents read. Its one direct exchange with the Critic is the budget trim in step 4.

---

## 7. Tools

Tools are listed by their names in the code. External tools are interfaces in `fashion/providers/`, with offline implementations for the mock demo and evaluation and live ones for `--live`. All three `view_*` tools live in `fashion/models/vision.py`, the only agent code that sends images to the model.

### Style Curator
| Tool | What it must do | Implementations |
|---|---|---|
| `ImageSearchTool.search` (`fashion/providers/images.py`) | Given a text query, return style images with image URLs and source links | Live: `SerperImageSearch` (`fashion/providers/serper.py`, Serper Google Images, needs `SERPER_API_KEY`). Chosen over Pinterest, whose public search needs approval. Offline: `MockImageSearch` (`fashion/demo.py`) |
| `view_uploads` / `view_inspiration` (`fashion/models/vision.py`) | View an uploaded or inspiration image once and return a detailed text description | The shared model |
| `VerificationTool.verify_item` (`fashion/providers/carts.py`) | Confirm the user's letter size is in stock, the category is right, and the item can be added to a cart. `verify` (`fashion/pipeline/purchase.py`) runs on top of it | Live: `ShopMCPTool` (`fashion/providers/shop_mcp.py`), Shop MCP `lookup_catalog`. Offline: `SimulatedCartTool` |
| `RetailerCartTool.create_cart` / `update_cart` (`fashion/providers/carts.py`) | Keep one cart per retailer matching the app's cart. Run by code (`fashion/pipeline/carts.py`), not chosen by an agent. Raise `CartToolError` for a retailer that cannot be reached | Live: `ShopMCPTool`, Shop MCP `create_cart`, `update_cart` (`https://mcp.shop.com`). Never `complete_checkout`. Offline: `SimulatedCartTool` |
| `RetailerCartTool.get_checkout_link` (`fashion/providers/carts.py`) | Return the checkout URL for each retailer cart | Live: `ShopMCPTool`, the Shop MCP cart's `continue_url`. Offline: `SimulatedCartTool` |

### Shopper
| Tool | What it must do | Implementations |
|---|---|---|
| `ProductSearchTool.search` (`fashion/providers/products.py`) | Search products by text (category, style keywords) and return name, price, available sizes, image URL, product URL, retailer | Live: `ShopMCPTool`, Shop MCP `search_catalog`, using only: query, category (when it maps to a Shopify category in `shop_keywords.txt`), maximum price (remaining budget), and the Size, Color, and Target gender filters, plus the user's request as the search intent. US and USD. The store ignores unknown values without a warning ("Navy Blue" returns unrelated items, "Men" returns nothing), so `shop_keywords.txt` lists only Shopify taxonomy values. Offline: `CatalogProductSearch` (mock catalog and the fixed evaluation catalog) |
| `ProductSearchTool.get_product_details` (`fashion/providers/products.py`) | Fetch full details for one product (all images, size availability, current price) | Same implementations as `ProductSearchTool.search` |
| `view_product` (`fashion/models/vision.py`) | View a promising product's main photo once and return a detailed `appearance` description, which the Critic, appeals, and trimming reuse | The shared model |

### Critic
The Critic has no tools. It judges each proposal's text against the taste profile and the liked style descriptions with the shared model (`critic.judge`, text only). It does not search; it only judges what the Shopper brings.

### Shared
| Tool | What it must do |
|---|---|
| `cart_total` / `remaining_budget` (`fashion/core/rules.py`) | Compute the cart total and remaining budget. Plain code, not an LLM |
| `candidate_issue` (`fashion/core/rules.py`) | Hard-rule check used by the Shopper (to filter candidates) and the Critic (to reject before the model call): category still needed, size available, within remaining budget |
| `missing_categories` (`fashion/core/rules.py`) | What is still left to buy. Shopping stops when it is empty |
| `proposal_allowed` (`fashion/core/rules.py`) | Block re-proposing an item that is already in the cart or was rejected, declined, or removed |
| `can_appeal` (`fashion/core/rules.py`) | Allow at most one appeal per item |
| `append_fifo` (`fashion/core/rules.py`) | Keep the liked style list capped at 20, dropping the oldest first |

---

## 8. Shared state (LangGraph)

The schema lives in `fashion/core/state.py`, with records in `fashion/core/schemas.py`. Main groups: user inputs, conversation (messages and the Curator's current action), style, shopping, usage, and checkout.

### Graphs
- **Main** (`fashion/pipeline/graph.py`): `intake`, `view_photos`, `curator`, `reply` (the only human-in-the-loop interrupt), `search_inspiration`, `remove_images`, `remove_items`, `sync_store_carts`, `update_profile`, `set_constraints`, `rewrite_profile`, `shop`, `shopping`, `shopping_report`, `purchase`
- **Shopping subgraph** (`fashion/pipeline/shopping.py`): `start_shopping`, `stop_check`, `shopper_propose`, `critic_judge`, `shopper_appeal`, `critic_appeal`, `sync_store_carts`
- **Purchase tool** (`fashion/pipeline/purchase.py`): run by the Curator's `purchase` node. It is not a separate agent or graph

Agents are passed to `build_graph` as `Agents(curator, shopper, critic)`. The contracts are in `fashion/agents/base.py`, and any object that matches can be swapped in without changing the graphs.

---

## 9. Configuration

| Setting | Default |
|---|---|
| Images viewed per search | 12 |
| Inspiration searches per user message | 2 |
| Liked styles cap | 20 |
| Inspiration board size | 6 |
| Eviction policy | Oldest first |
| Appeals per item | 1 |
| Shopper attempts per shopping trip (`MAX_PROPOSALS_PER_TRIP`) | 5 (a live try takes about 20 s, so a trip stays under 2 minutes) |

**API keys.** Each teammate sets these in their own `.env` at the repo root. `.env` is git-ignored; never commit, paste, or hardcode a value. `.env.example` lists the names.

| Variable | Used for | Needed when |
|---|---|---|
| `ANTHROPIC_API_KEY` | Claude Haiku 5.5, for all agents | Running without `--mock` (paid). When it is empty, the scripted model runs instead |
| `SERPER_API_KEY` | Inspiration image search (`fashion/providers/serper.py`) | Running with `--live`. When it is empty, the board uses mock images |

Shop MCP needs no key.

---

## 10. Run modes

| Mode | Taste profile | Inspiration images | Products | Purchasing (Style Curator) | Model |
|---|---|---|---|---|---|
| Mock demo (`python -m fashion.api.server`) | Built by the user chatting with the Curator | Mock fixture (`data/mock/`) | Mock catalog (`data/mock/`) | Simulated, no real carts | Scripted mock, or Haiku 5.5 if `ANTHROPIC_API_KEY` is set and `--mock` is not passed |
| Live demo (`--live`) | Built by the user chatting with the Curator | Serper web image search (mock images without `SERPER_API_KEY`) | Shop MCP | Real retailer carts and checkout links via Shop MCP | Same as the mock demo |
| Evaluation (offline, `python -m evaluation.evaluate`) | Handwritten (`evaluation/profiles.json`), Curator skipped | Not used | Fixed catalog via `--catalog` (**TBD**; mock catalog until chosen) | Simulated, no real carts | Scripted mock by default, Haiku 5.5 with `--model claude` |

The choices are independent: the model can be swapped in any mode, and only the evaluation uses handwritten profiles.

The offline mode exists so evaluation runs are repeatable. Dataset and catalog choice: **TBD (owned by Jason)**.

---

## 11. Web UI screens

1. **First message:** one chat box, with optional photo attachments.
2. **Chat:** one screen with the conversation, the inspiration board to the right of the chat (3 across, 2 down; photos appear as the Curator approves them; hover shows an X that removes the photo), **Send** and **Go shopping** buttons, the cart (product photos, keep / remove), checkout links. While any agent works, a loading spinner shows which agent is running right now and what it is doing (Curator, Shopper, Critic, or store cart sync). The label switches as agents hand off, and the spinner disappears only when the whole request has finished. While shopping it also shows the try count and how many items are in the cart (for example "Try 4 of 5 · 1 item in the cart"). Items appear in the cart as the Critic approves them; keep / remove comes back when the trip ends. The Curator's replies appear in the chat as soon as they are written, and the user's own message appears as soon as it is sent. The Curator writes a message when it replies or just before a long action, and does not repeat itself within one turn; it runs at most 2 inspiration searches per user message. Every shopping trip ends with a chat message saying why it stopped, what is in the cart, and what is still missing; if the Curator writes none, the code writes it.
3. **Finished:** end of session.

---

## 12. Evaluation

### 12.1 Objective

Determine whether multi-agent collaboration improves personalized clothing
recommendations compared to a single-agent system, particularly whether the
adversarial relationship between the Shopper and Critic improves recommendation
quality.

### 12.2 Baseline Systems

- **Single-Agent (Baseline):** One agent interprets the user's style, searches
  the product catalog, and selects clothing recommendations.
- **Multi-Agent:** Specialized agents collaborate to discover, evaluate,
  and verify clothing recommendations according to the system architecture.

Both systems should use the same underlying model, user inputs, offline product
catalog, and shopping constraints. Both should attempt to fulfill the same
requested clothing categories and quantities.

For each profile, generate one search query per requested category and reuse the
queries for both systems and all repeats. Apply the same candidate retrieval
rules to the slots still open in each system's cart. Both systems have the same
attempt cap. A shopping turn counts once, including turns that yield no item or
an item that fails review. After simulated verification, both systems remove
the most expensive items first if they need to trim the cart to budget.

Evaluation supports `--image-mode auto|on|off`. Auto enables product photos
for a custom `--catalog` and disables them for the built-in synthetic swatches.
The resolved setting applies to both recommendation systems and the independent
judge. In image mode the baseline uses the same `vision.view_product` step as
the Shopper: select from listing text, inspect the main photo once, and either
keep its description or decline the item. Missing or unreadable photos skip the
item in both systems. Declines and failures consume a shopping attempt; excluded
products are not retried. The baseline remains one agent with no separate Critic.
Record photo outcomes and mode in results, including failed inspection attempts.
The same model session accounts for image calls, tokens and execution time.

### 12.3 Evaluation Dataset

Evaluation will be performed offline to ensure repeatability and avoid
dependencies on live product availability.

- **User profiles:** Approximately 10 handcrafted test cases containing
  style descriptions, inspiration images (where applicable), clothing
  categories, budget, and letter size.
- **Product catalog:** A fixed dataset of clothing products containing
  product IDs, names, categories, prices, available sizes, images,
  descriptions, and other relevant attributes.
- **Reference criteria:** Predetermined style preferences and disliked
  attributes for each test case to guide independent evaluation.

Test cases should represent diverse fashion styles, constraints, and levels
of specificity.

Specific dataset and catalog sources: **TBD**.

### 12.4 Evaluation Metrics

#### Recommendation Quality

| Metric | Measurement |
|---|---|
| Recommendation Success Rate | Percentage of requested slots filled with recommendations judged suitable for the user's style. This is the headline quality metric. |
| Suitability Among Recommendations | Percentage of returned recommendations judged suitable for the user's style. |
| Style Relevance | Average style compatibility rating (1-5) of returned recommendations. |
| Preference Violation Rate | Percentage of items containing explicitly disliked features. |

#### Constraint Satisfaction

| Metric | Measurement |
|---|---|
| Category Fulfillment Rate | Percentage of requested clothing items successfully fulfilled, respecting category counts. |
| Budget Compliance | Percentage of final carts within the user's total budget. |
| Size Compliance | Percentage of recommended items available in the user's requested size. |
| Product Validity | Percentage of recommended items with valid catalog IDs and accurate product information. |

#### Computational Performance

| Metric | Measurement |
|---|---|
| Execution Time | Average time required to generate recommendations. |
| Token Usage | Average total tokens consumed per test case. |
| API Cost | Estimated average API cost per test case. |
| Model Calls | Average number of LLM calls per test case. |

#### Agent Collaboration

| Metric | Measurement |
|---|---|
| Critic Rejection Rate | Percentage of initial Shopper proposals rejected by the Critic. |
| Appeal Success Rate | Percentage of appeals resulting in a reversed Critic decision. |
| Critic Effectiveness | Difference in suitability between approved and rejected proposals, measured independently. |

Agent collaboration metrics are specific to the multi-agent system and
are intended to help explain its behavior.

### 12.5 Metric Calculations

- Success Rate = Requested slots filled with suitable recommendations / Total requested slots * 100
- Suitability Among Recommendations = Suitable recommendations / Total recommendations * 100
- Preference Violation Rate = Items violating preferences / Total recommendations * 100
- Category Fulfillment Rate = Fulfilled requested items / Total requested items * 100
- Budget Compliance = Carts within budget / Total carts * 100
- Size Compliance = Items available in requested size / Total recommendations * 100

Cap both category fulfillment and suitable slots at the requested quantity for
each category. Empty carts receive zero fulfillment and zero success for a
nonempty request. Suitability among recommendations and mean relevance are
undefined when the cart is empty.

Average each metric across repeats for a profile, then give each profile equal
weight in the overall summary. Exclude undefined scores from averages and keep
missing cost or token data visible as undefined.

### 12.6 Automated Testing

Implement a Python evaluation script that:

1. Loads the predefined user profiles and offline product catalog.
2. Runs each test case through both systems.
3. Uses identical confirmed style profiles and inspiration sets to isolate
   the effectiveness of the shopping architecture.
4. Passes the generated recommendations to an independent evaluator agent,
   without revealing which system produced them.
5. Evaluates subjective metrics using a consistent scoring rubric and
   predetermined reference criteria.
6. Calculates objective metrics such as budget, size, and category
   compliance programmatically.
7. Records execution time, token usage, and agent interactions.
8. Supports repeated paired runs on each profile and reports the range and
   sample standard deviation of the per-profile and overall paired differences.
   Reuse the evaluator's rating of the same product for a profile across repeats.
9. Exports run details and aggregate results to JSON
   (`evaluation/results/comparison.json` by default). Record the shared search
   queries, attempt cap, attempts used, and stop reason.

Recommendation quality should be evaluated before simulated user cart
review, while final constraint satisfaction should also be measured
after Style Curator purchase verification.

The Style Curator's purchasing step will operate in simulated mode during evaluation.
No real retailer carts or purchases will be created.

### 12.7 Independent Evaluator

The evaluator agent is separate from the recommendation pipeline and
must not use the Critic's decisions as ground truth.

For each recommended item, the evaluator determines:

- Whether the item is a suitable recommendation (yes/no).
- Style relevance on a scale of 1-5.
- Whether the item violates any explicit user preferences.
- A short justification for its assessment.

The same evaluation prompt and scoring criteria should be used for
both systems.

### 12.8 Hypothesis

The multi-agent system is expected to achieve higher recommendation
success rates, greater style relevance, and fewer preference violations
than the single-agent baseline due to agent specialization and
independent criticism.

These improvements may come at the expense of increased execution time,
token usage, and API costs.

### 12.9 Limitations

- Automated style evaluation is a proxy for actual user satisfaction.
- Fashion preferences are inherently subjective.
- A small offline dataset may limit generalizability.
- Offline evaluation does not fully capture live shopping conditions.
- Using confirmed style profiles isolates the shopping architecture but
  does not independently evaluate the Style Curator's interactive performance.

---

## 13. Open items

- Offline dataset and catalog (Jason)
