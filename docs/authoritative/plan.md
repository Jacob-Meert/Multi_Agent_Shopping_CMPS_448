# Multi-Agent Fashion Shopping System: Design Spec

CMPSC 448 Final Project. Demo and report due Dec 4, 2026.

This document is the shared spec for teammates and for any coding agent building the system. Items marked **TBD** have not been decided yet. Do not fill them in without checking with the team.

---

## 1. Overview

A user provides inspiration photos and/or a text description of a style, plus what they want to buy. Three agents work in a loop that starts and ends with the Style Curator:

1. **Style Curator** chats with the user throughout. It refines their style using Pinterest, goes shopping when told to, presents the cart, and handles the purchase.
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
- **Payment:** the system never pays. The Style Curator loads retailer carts and returns checkout links.
- **Persistence:** session only. Everything lives in LangGraph state while the app runs. Nothing is saved to disk.
- **Model:** all three agents use the **same multimodal model**. They differ only in prompt, context, and tools. Claude Haiku 5.5 (`claude-haiku-5-5`) through the Anthropic API, for the entire repository. The ID is fixed in `fashion/models/claude.py` and is not configurable.
- **Framework:** LangGraph.
- **UI:** web UI (specific library **TBD**).

---

## 3. User inputs

| Input | Notes |
|---|---|
| Inspiration | Photos, a text description, or both |
| Clothing categories | What to buy, e.g. 2 tops, 1 jacket, 1 pants |
| Budget | Total for the cart |
| Size | Letter size (S, M, L, etc.) |

All agents are told these constraints. The **Style Curator has the final say** on whether they are met.

---

## 4. Agents

All agents share one multimodal model. The table summarizes each agent; details follow.

| Agent | Stance | Main inputs | Main outputs | Talks to |
|---|---|---|---|---|
| Style Curator | Collaborative on style, rule enforcer at purchase | User inspiration, user approve/deny feedback, removed cart items, final cart, constraints, chat messages | Liked and disliked style descriptions, text taste profile, verified per-retailer carts, checkout links | User, (feeds) Shopper and Critic, Critic (budget overflow) |
| Shopper | Loose, exploratory | Taste profile, liked and disliked style descriptions, constraints, rejection reasons | Item proposals, at most one appeal per item | Critic |
| Critic | Strict, adversarial | Same as Shopper, plus each proposed item | Approve or reject (with reason), final call on appeals, budget trims | Shopper, Style Curator |

### Design decision: view each image once, then use text (saves tokens)

**Decision:** during shopping, the model views a clothing image **at most once per session**. That view produces a detailed text description, and every later step uses the text. **Do not add images to any other agent call without checking with the team.**

**Why:** images are expensive input. The earlier design kept the style references as images (up to 20 liked and 10 disliked) and resent them with every Shopper and Critic call, so a single shopping trip could send them dozens of times, before appeals. Now they are stored as text descriptions, so no style images are sent while shopping; the only images viewed during shopping are product photos, each once, when first proposed.

| Image | Viewed when | What agents use afterwards |
|---|---|---|
| User upload | Once, at intake | Description in `liked` |
| Pinterest result | Once, when searched (up to 6 per search) | Description in `liked` or `disliked` after the user's decision. Mismatches are discarded |
| Product photo | Once, when first proposed (main photo only; other candidates are not viewed) | `appearance` text on the proposal and cart item |

Rules for anyone changing the code:
- `fashion/models/vision.py` is the only shopping-agent code that may send images to the model. The Shopper, Critic, Curator conversation, taste profile rewrite, appeals, and budget trim send text only (`images=[]`).
- The **user** still sees the real inspiration images and product photos. URLs are kept for display, duplicate checks, and image search references, not for later model calls.
- Descriptions state only what is visible, and list unclear details as uncertain. The user's approval and reason are stored separately from the description.
- The Shopper and Critic receive the full liked and disliked descriptions. An image affects shopping only after the user rates it or removes the item.
- Viewed URLs are remembered, so an image that was rejected or could not be read is not viewed again. An unreadable product photo falls back to the listing text.
- **Exception:** the independent evaluator (`evaluation/evaluator.py`) views product photos, once per distinct product record, because it must judge without relying on the agents' descriptions.
- **Tradeoff:** details missing from a description are lost to every agent, so description quality matters. It has **not yet been tested with the real model**.
- `test_each_image_is_viewed_once_and_only_by_view_tasks` in `tests/test_graph.py` enforces this.

### 4.1 Style Curator
**Job:** chat with the user and call tools, one action at a time, until it replies and waits. It captures the user's style, sends the Shopper and Critic shopping on request, and handles the purchase.

**Style curation:**

- Starts from the user's photos and/or text description.
- Searches Pinterest and views up to **6** new images per search, **once each**. Matches get a heavily detailed text description; the rest are discarded and not viewed again.
- User-uploaded photos are also viewed and described once, at intake, and count as approved.
- Shows the matching images to the user. The user **approves or denies each image**, with an optional reason.
- Repeats for as long as the user wants. There is no minimum image count. The user **telling the Curator to shop** is the only handoff condition. The **Go shopping** button is the direct version: it starts the shop action without a Curator model call, so the model cannot misread it.
- Owns the **text taste profile** and rewrites it whenever new feedback arrives, including image ratings, removed cart items, and preferences stated in chat.

**Outputs:**
- **Liked styles:** text descriptions (plus the user's reason) of user uploads and approved Pinterest images. Agents read the text, never the image. Capped at **20**, oldest dropped first (FIFO). User uploads are not protected from eviction.
- **Text taste profile:** a written description of the user's taste, updated over time.
- **Verified per-retailer carts and checkout links** (from purchasing, below).

**Purchasing** (when the user asks to purchase):
- Checks every item against the specs (letter size available, correct category, can be added to a cart). Items that fail are **dropped silently**.
- Checks the cart total against the budget. If over budget, sends the cart to the **Critic** to trim, then rechecks.
- Groups items by retailer and loads **one cart per retailer** behind the scenes (e.g. via Shop MCP).
- Returns checkout links. The user sees a single unified cart and pays on each retailer's site themselves.
- Reports any cart-loading failure to the user. The user can then **retry the purchase**, redo style curation, shop again, or finish. These choices are also available after a successful purchase attempt.
- A retry reruns verification and the budget check, since stock and prices may have changed.

### 4.2 Shopper
**Job:** find candidate products and propose them to the Critic one at a time.

- Prompted to be **loose**. Proposes items that plausibly fit, including ones that stretch the style a bit.
- Sees the same style inputs as the Critic (taste profile, liked and disliked style descriptions) plus the constraints. Picks from listing text. The main photo of each proposed product is then viewed and described once, and that text is reused by the Critic, appeals, and trimming. Its looser behavior comes **only from its prompt**.
- On rejection it gets **the reason only**. The rejected item is dropped and must not be proposed again.
- **Appeal:** for a given item the Shopper may send **one** message to argue the Critic is wrong. It should only appeal when it believes the item is an exceptionally good fit and the Critic is making a big mistake. The Critic's answer to the appeal is final.

### 4.3 Critic
**Job:** gatekeeper for the cart.

- Prompted to be **strict**. Judges each proposed item against the taste profile, the liked and disliked style descriptions, and the constraints. Sees **text only**.
- **Hard rules first:** before any model call, plain code (`candidate_issue` in `fashion/core/rules.py`) rejects a proposal whose category is already filled or was not requested, whose letter size is unavailable, or that costs more than the remaining budget. The Shopper filters its candidates with the same check.
- Approve: the item goes into the cart. This is the **only** way an item enters the cart, enforced in code. The Shopper has no cart access.
- Reject: the item is dropped and a short reason goes back to the Shopper.
- Answers at most one appeal per item. Its decision is final.
- **Budget trim:** if the Style Curator reports the cart is over budget, the Critic decides which items to remove. This happens silently. The user is not shown the trimmed items.

---

## 5. Workflow

```mermaid
flowchart TD
    A[User intake: inspiration, categories, budget, size] --> P[Write taste profile]
    P --> B{Style Curator picks an action}
    B -->|reply| U[User chats, rates images, removes items]
    U --> P
    B -->|search inspiration| S[Pinterest search] --> B
    B -->|rate images / remove items / record preference| P
    B -->|shop| D
    subgraph Shopping
        D[Shopper proposes item] --> E{Critic}
        E -->|approve| F[Add to cart]
        E -->|reject + reason| G{Shopper appeals? once}
        G -->|no| I
        G -->|yes| H{Critic final decision}
        H -->|approve| F
        H -->|reject| I
        F --> I{Stop condition?}
        I -->|no| D
    end
    I -->|yes| B
    B -->|purchase or retry: verify, trim if over budget, load carts| B
    B -->|finish| R[End session]
```

### Step by step
1. **Intake.** User gives inspiration (photos and/or text), categories, budget, size. The Curator writes the first taste profile.
2. **Chat.** The Curator chooses one action at a time: search inspiration, rate images, record a preference, remove items, shop, purchase, finish, or reply. Replying waits for the user. Invalid actions are returned to the Curator as errors, and the number of actions per user message is capped.
   - The user can also rate images and remove cart items directly in the UI. New feedback always triggers a taste profile rewrite.
   - Removed items and denied images are added, as text, to the **disliked styles** (capped at **10**, oldest dropped first). Removed items are not refilled until the user asks to shop again.
3. **Shopping.** Started when the user tells the Curator to shop. New categories are **added to what is already in the cart** and replace any unfilled request. With no new categories, it continues the open request. Per item: Shopper proposes, Critic approves or rejects, Shopper may appeal once, Critic decides.
   - **Stops when any of these is true:**
     - every requested category is filled
     - the remaining budget cannot fit another item, or no matching products remain
   - There are no time, token, or proposal cutoffs. Every proposal is either added to the cart or excluded from later proposals, so a trip always ends.
   - Control always returns to the Curator, which presents the cart. Shopping again keeps the cart and rejections.
4. **Purchase.** Curator drops items with bad specs (silently), sends over-budget carts to the Critic for silent trimming, loads per-retailer carts, and returns checkout links or reports a failure. The conversation then continues, so the user can retry or keep shopping.
5. **Finish.** The session ends when the user says they are done.

---

## 6. Agent interactions

| From | To | Message | When |
|---|---|---|---|
| User | Curator | Chat, image ratings, cart removals | Any time |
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

Tools are listed by their names in the code. External tools are interfaces in `fashion/providers/`; the real adapters (Pinterest, Shop MCP) are **TBD** unless noted.

### Style Curator
| Tool | What it must do | Implementations |
|---|---|---|
| `ImageSearchTool.search` (`fashion/providers/images.py`) | Given text queries and/or reference images, return style images with image URLs and source links | `MockImageSearch` (`fashion/demo.py`) today. Live: `PinterestImageSearch` stub (`fashion/providers/pinterest.py`), **TBD** (**risk:** Pinterest API access tiers and whether general search is supported need checking; another image source is acceptable) |
| `view_uploads` / `view_inspiration` (`fashion/models/vision.py`) | View an uploaded or inspiration image once and return a detailed text description | The shared model |
| `VerificationTool.verify_item` (`fashion/providers/carts.py`) | Return the product's current details and whether the user's letter size can be added to a cart. `verify` (`fashion/pipeline/purchase.py`) runs on top of it and drops items whose category changed, whose size is unavailable, that are duplicates, or that exceed the requested count per category | `SimulatedCartTool` (`fashion/providers/carts.py`) today. Live: `ShopMCPTool` stub (`fashion/providers/shop_mcp.py`), **TBD** |
| `RetailerCartTool.create_cart` (`fashion/providers/carts.py`) | Create one cart per retailer containing all of its items in a single call. Honor the idempotency key so a retry does not create a duplicate cart. Raise `CartToolError` for a retailer failure the user can retry; that retailer is reported as unavailable and the others still get checkout links | `SimulatedCartTool` (`fashion/providers/carts.py`) today. Live: `ShopMCPTool` stub (`fashion/providers/shop_mcp.py`), **TBD** (ideally `https://mcp.shop.com`) |
| `RetailerCartTool.get_checkout_link` (`fashion/providers/carts.py`) | Return the checkout URL for each retailer cart | `SimulatedCartTool` (`fashion/providers/carts.py`) today. Live: `ShopMCPTool` stub (`fashion/providers/shop_mcp.py`), **TBD** |

### Shopper
| Tool | What it must do | Implementations |
|---|---|---|
| `ProductSearchTool.search` (`fashion/providers/products.py`) | Search products by text (category, style keywords) and return name, price, available sizes, image URL, product URL, retailer | `CatalogProductSearch` (`fashion/providers/products.py`): the mock catalog today and the fixed evaluation catalog. Live: `ShopMCPTool` stub (`fashion/providers/shop_mcp.py`), **TBD** (may be a different search tool) |
| `ProductSearchTool.get_product_details` (`fashion/providers/products.py`) | Fetch full details for one product (all images, size availability, current price) | Same implementations as `ProductSearchTool.search` |
| `view_product` (`fashion/models/vision.py`) | View a proposed product's main photo once and return a detailed `appearance` description, which the Critic, appeals, and trimming reuse | The shared model |

### Critic
The Critic has no tools. It judges each proposal's text against the taste profile and the liked and disliked style descriptions with the shared model (`critic.judge`, text only). It does not search; it only judges what the Shopper brings.

All three `view_*` tools live in `fashion/models/vision.py`, the only agent code that sends images to the model.

### Shared
| Tool | What it must do |
|---|---|
| `cart_total` / `remaining_budget` (`fashion/core/rules.py`) | Compute the cart total and remaining budget. Plain code, not an LLM |
| `candidate_issue` (`fashion/core/rules.py`) | Hard-rule check used by the Shopper (to filter candidates) and the Critic (to reject before the model call): category still needed, size available, within remaining budget |
| `missing_categories` (`fashion/core/rules.py`) | What is still left to buy. Shopping stops when it is empty |
| `proposal_allowed` (`fashion/core/rules.py`) | Block re-proposing an item that is already in the cart or was rejected or removed |
| `can_appeal` (`fashion/core/rules.py`) | Allow at most one appeal per item |
| `append_fifo` (`fashion/core/rules.py`) | Keep the liked (20) and disliked (10) style lists capped, dropping the oldest first |

---

## 8. Shared state (LangGraph)

The schema lives in `fashion/core/state.py`, with records in `fashion/core/schemas.py`. Main groups: user inputs, conversation (messages and the Curator's current action), style, shopping, usage, and checkout.

### Graphs
- **Main** (`fashion/pipeline/graph.py`): `intake`, `view_photos`, `curator`, `reply` (the only human-in-the-loop interrupt), `search_inspiration`, `rate_images`, `remove_items`, `update_profile`, `rewrite_profile`, `shop`, `shopping`, `shopping_report`, `purchase`
- **Shopping subgraph** (`fashion/pipeline/shopping.py`): `start_shopping`, `stop_check`, `shopper_propose`, `critic_judge`, `shopper_appeal`, `critic_appeal`
- **Purchase tool** (`fashion/pipeline/purchase.py`): run by the Curator's `purchase` node. It is not a separate agent or graph

Agents are passed to `build_graph` as `Agents(curator, shopper, critic)`. The contracts are in `fashion/agents/base.py`, and any object that matches can be swapped in without changing the graphs.

---

## 9. Configuration

| Setting | Default |
|---|---|
| Images viewed per search | 6 |
| Liked styles cap | 20 |
| Disliked styles cap | 10 |
| Eviction policy | Oldest first |
| Appeals per item | 1 |

---

## 10. Run modes

| Mode | Taste profile | Inspiration images | Products | Purchasing (Style Curator) | Model |
|---|---|---|---|---|---|
| Mock demo (runs today) | Built by the user chatting with the Curator | Mock fixture (`data/mock/`) | Mock catalog (`data/mock/`) | Simulated, no real carts | Scripted mock, or Haiku 5.5 if `ANTHROPIC_API_KEY` is set |
| Live demo (target) | Built by the user chatting with the Curator | Pinterest (**TBD**) | Shop MCP (**TBD**) | Real retailer carts and checkout links via Shop MCP | Haiku 5.5 |
| Evaluation (offline) | Handwritten (`evaluation/profiles.json`), Curator skipped | Not used | Fixed catalog (**TBD**; mock catalog until chosen) | Simulated, no real carts | Scripted mock by default, Haiku 5.5 with `--model claude` |

The three choices are independent: the model can be swapped in any mode, and only the evaluation uses handwritten profiles.

The offline mode exists so evaluation runs are repeatable. Dataset and catalog choice: **TBD (owned by Jason)**.

---

## 11. Web UI screens

1. **Intake form:** upload photos, text description, categories with counts, budget, size dropdown.
2. **Chat:** one screen with the conversation, suggested images (approve / deny, optional reason), the cart (product photos, keep / remove), checkout links, and shortcut buttons for common requests. **Go shopping** starts shopping directly; the other shortcuts send a chat message to the Curator. Shows progress while the Shopper and Critic work.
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
| Recommendation Success Rate | Percentage of recommended items judged suitable for the user's style. |
| Style Relevance | Average style compatibility rating (1-5). |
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

- Success Rate = Suitable recommendations / Total recommendations * 100
- Preference Violation Rate = Items violating preferences / Total recommendations * 100
- Category Fulfillment Rate = Fulfilled requested items / Total requested items * 100
- Budget Compliance = Carts within budget / Total carts * 100
- Size Compliance = Items available in requested size / Total recommendations * 100

Category fulfillment should be capped at the requested quantity for each
category. Empty carts receive zero fulfillment, and recommendation success
rate is undefined rather than treated as 100%.

### 12.6 Automated Testing

Implement a Python evaluation script that:

1. Loads the predefined user profiles and offline product catalog.
2. Runs each test case through both systems.
3. Gives both systems the same handwritten style profile from
   `evaluation/profiles.json` (the Curator conversation is skipped) to isolate
   the effectiveness of the shopping architecture.
4. Passes the generated recommendations to an independent evaluator agent,
   without revealing which system produced them.
5. Evaluates subjective metrics using a consistent scoring rubric and
   predetermined reference criteria.
6. Calculates objective metrics such as budget, size, and category
   compliance programmatically.
7. Records execution time, token usage, and agent interactions.
8. Aggregates results and exports them to CSV or JSON for analysis.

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
- Using handwritten style profiles isolates the shopping architecture but
  does not evaluate how well the Style Curator builds a profile.

---

## 13. Open items

- Web UI library
- Product search source (Shop MCP or something else)
- Optional embedding similarity score to support the Critic's judgment
- Pinterest access method
- Offline dataset and catalog (Jason)
- Retry behavior: an unchanged cart reuses its idempotency key. Replacing an earlier retailer cart after the cart changes is still undecided
- Changing size mid-session (currently fixed at intake)
- Whether already purchased items should leave the cart (the system cannot see payment, so the user would have to report it)
