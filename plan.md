# Multi-Agent Fashion Shopping System: Design Spec

CMPSC 448 Final Project. Demo and report due Dec 4, 2026.

This document is the shared spec for teammates and for any coding agent building the system. Items marked **TBD** have not been decided yet. Do not fill them in without checking with the team.

---

## 1. Overview

A user provides inspiration photos and/or a text description of a style, plus what they want to buy. Four agents work in a fixed pipeline:

1. **Style Curator** expands the inspiration using Pinterest until the user confirms their style is captured.
2. **Shopper** searches for products that roughly match the style and proposes them one at a time.
3. **Critic** strictly judges each proposed item against the user's style and decides whether it enters the cart.
4. **Purchaser** verifies the final cart against the user's constraints and loads it into retailer carts. The user completes payment themselves.

The user sees one unified cart and never has to visit sites one by one.

### Why multi-agent
- **Shopper vs Critic** is an adversarial setup. The Shopper is intentionally loose so it surfaces items the Critic would not have searched for itself. The Critic is strict so that only strong matches reach the user.
- Each agent has a narrow job, its own prompt, and its own tools, which keeps context small and behavior easier to debug and evaluate.

---

## 2. Scope and simplifications

- **Sizing:** letter sizes only (S, M, L, etc.). No length or numeric measurements for any clothing.
- **Payment:** the system never pays. The Purchaser loads retailer carts and returns checkout links.
- **Persistence:** session only. Everything lives in LangGraph state while the app runs. Nothing is saved to disk.
- **Model:** all four agents use the **same multimodal model**. They differ only in prompt, context, and tools. Specific model: **TBD**.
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

All agents are told these constraints. The **Purchaser has the final say** on whether they are met.

---

## 4. Agents

All agents share one multimodal model. The table summarizes each agent; details follow.

| Agent | Stance | Main inputs | Main outputs | Talks to |
|---|---|---|---|---|
| Style Curator | Collaborative | User inspiration, user approve/deny feedback, removed cart items | Positive image set, text taste profile | User, (feeds) Shopper and Critic |
| Shopper | Loose, exploratory | Taste profile, positive and negative image sets, constraints, rejection reasons | Item proposals, at most one appeal per item | Critic |
| Critic | Strict, adversarial | Same as Shopper, plus each proposed item | Approve or reject (with reason), final call on appeals, budget trims | Shopper, Purchaser |
| Purchaser | Rule enforcer | Final cart, constraints | Verified per-retailer carts, checkout links | Critic (budget overflow), User |

### 4.1 Style Curator
**Job:** turn the user's starting inspiration into a confirmed picture of their style.

- Starts from the user's photos and/or text description.
- Searches Pinterest for more images that match.
- Shows the images to the user. The user **approves or denies each image**, with an optional reason.
- Repeats until the **user confirms** their style is represented. There is no minimum image count. The user's confirmation is the only handoff condition.
- Owns the **text taste profile** and rewrites it whenever new feedback arrives, both during curation and after cart review (section 5, step 4).

**Outputs:**
- **Positive image set:** user uploads plus approved Pinterest images. Capped at **20**, oldest dropped first (FIFO). User uploads are not protected from eviction.
- **Text taste profile:** a written description of the user's taste, updated over time.

### 4.2 Shopper
**Job:** find candidate products and propose them to the Critic one at a time.

- Prompted to be **loose**. Proposes items that plausibly fit, including ones that stretch the style a bit.
- Sees the same style inputs as the Critic (taste profile, positive set, negative set) plus the constraints. Its looser behavior comes **only from its prompt**.
- On rejection it gets **the reason only**. The rejected item is dropped and must not be proposed again.
- **Appeal:** for a given item the Shopper may send **one** message to argue the Critic is wrong. It should only appeal when it believes the item is an exceptionally good fit and the Critic is making a big mistake. The Critic's answer to the appeal is final.

### 4.3 Critic
**Job:** gatekeeper for the cart.

- Prompted to be **strict**. Judges each proposed item against the taste profile, the positive image set, the negative image set, and the constraints.
- Approve: the item goes into the cart.
- Reject: the item is dropped and a short reason goes back to the Shopper.
- Answers at most one appeal per item. Its decision is final.
- **Budget trim:** if the Purchaser reports the cart is over budget, the Critic decides which items to remove. This happens silently. The user is not shown the trimmed items.

### 4.4 Purchaser
**Job:** final constraint check and cart loading.

- Checks every item against the specs (letter size available, correct category, can be added to a cart). Items that fail are **dropped silently**.
- Checks the cart total against the budget. If over budget, sends the cart to the **Critic** to trim, then rechecks.
- Groups items by retailer and loads **one cart per retailer** behind the scenes (e.g. via Shop MCP).
- Returns checkout links. The user sees a single unified cart and pays on each retailer's site themselves.

---

## 5. Workflow

```mermaid
flowchart TD
    A[User inputs: inspiration, categories, budget, size] --> B[Style Curator: search Pinterest]
    B --> C{User approves / denies each image}
    C -->|not done| B
    C -->|user confirms style| D[Shopper proposes item]
    D --> E{Critic}
    E -->|approve| F[Add to cart]
    E -->|reject + reason| G{Shopper strongly disagrees?}
    G -->|no| D
    G -->|yes, one appeal| H{Critic final decision}
    H -->|approve| F
    H -->|reject| D
    F --> I{Stop condition?}
    I -->|no| D
    I -->|cutoff hit| J{User: extend?}
    J -->|yes| D
    J -->|no| K
    I -->|categories filled or budget full| K[User reviews cart: keep / remove]
    K --> L[Removed items to negative set; Curator rewrites taste profile]
    L --> M{User: purchase or restart?}
    M -->|restart: redo style| B
    M -->|restart: shop again| D
    M -->|purchase| N[Purchaser: drop items with bad specs]
    N --> O{Over budget?}
    O -->|yes| P[Critic silently trims]
    P --> O
    O -->|no| Q[Load per-retailer carts, return checkout links]
```

### Step by step
1. **Intake.** User gives inspiration (photos and/or text), categories, budget, size.
2. **Style curation loop.** Curator searches Pinterest, user approves or denies each image (optional reason), Curator updates the positive set and taste profile. Repeats until the user confirms.
3. **Shopper / Critic loop.** Per item: Shopper proposes, Critic approves or rejects, Shopper may appeal once, Critic decides. Approved items go into the cart.
   - **Stops when any of these is true:**
     - every requested category is filled
     - the remaining budget cannot fit another item
     - a time or token cutoff is reached. In this case the user is shown progress and **asked whether to extend**.
4. **User review (at the end of the loop).** User marks each cart item keep or remove.
   - Removed items' images go into the **negative image set** (capped at **10**, oldest dropped first).
   - The **Style Curator rewrites the taste profile** using the removed items.
   - Removed items do **not** get refilled automatically. This step only updates what the system has learned.
5. **Decision.** User chooses:
   - **Purchase:** go to step 6.
   - **Restart:** user picks whether to redo style curation (step 2) or just shop again (step 3). Items still in the cart stay in the cart.
6. **Purchase.** Purchaser drops items with bad specs (silently), sends over-budget carts to the Critic for silent trimming, loads per-retailer carts, and returns checkout links.

---

## 6. Agent interactions

| From | To | Message | When |
|---|---|---|---|
| User | Curator | Inspiration, approve/deny + optional reason, "style confirmed" | Step 2 |
| Curator | Shopper, Critic | Taste profile, positive set (via shared state) | After step 2, updated after step 4 |
| Shopper | Critic | Item proposal | Step 3, each item |
| Critic | Shopper | Approve, or reject + reason | Step 3, each item |
| Shopper | Critic | One appeal message (rare) | Step 3, after a reject |
| Critic | Shopper | Final decision on appeal | Step 3 |
| User | Curator | Removed items | Step 4 |
| Purchaser | Critic | Over-budget cart | Step 6 |
| Critic | Purchaser | Items to remove | Step 6 |
| Purchaser | User | Unified cart + checkout links | Step 6 |

The Curator never talks to the Critic or Purchaser directly. It writes to shared state, which the other agents read.

---

## 7. Tools

Tools are listed by what they need to do. Specific implementations are **TBD** unless noted.

### Style Curator
| Tool | What it must do | Candidate |
|---|---|---|
| `pinterest_search` | Given text queries and/or reference images, return style images with image URLs and source links | Pinterest API (**risk:** access tiers and whether general search is supported need checking), or another image source |
| `describe_images` | Summarize a set of images into style attributes for the taste profile | Built into the multimodal model, no external tool needed |

### Shopper
| Tool | What it must do | Candidate |
|---|---|---|
| `product_search` | Search products by text (category, style keywords) and return name, price, available sizes, image URL, product URL, retailer | Shop MCP search (**TBD**, may be a different search tool). Offline catalog for evaluation |
| `get_product_details` | Fetch full details for one product (all images, size availability, current price) | Same source as `product_search` |

### Critic
| Tool | What it must do | Candidate |
|---|---|---|
| `compare_to_style` | Compare a product image to the positive and negative image sets | Multimodal model directly. Optional embedding similarity score (**TBD**) |

The Critic does not search. It only judges what the Shopper brings.

### Purchaser
| Tool | What it must do | Candidate |
|---|---|---|
| `verify_item` | Confirm the user's letter size is in stock, the category is right, and the item can be added to a cart | Shop MCP product lookup (**TBD**) |
| `create_cart` / `add_to_cart` | Create one cart per retailer and add items | Shop MCP (`https://mcp.shop.com`), ideally |
| `get_checkout_link` | Return the checkout URL for each retailer cart | Shop MCP |

### Shared
| Tool | What it must do |
|---|---|
| `check_budget` | Compute the cart total and remaining budget. Plain code, not an LLM |
| `cutoff_guard` | Track elapsed time and tokens for the Shopper/Critic loop and trigger the "extend?" prompt |

---

## 8. Shared state (LangGraph)

A starting point for the state schema. Field names can change.

```python
class FashionState(TypedDict):
    # user inputs
    inspiration_images: list[str]      # user uploads
    inspiration_text: str | None
    categories: dict[str, int]         # e.g. {"top": 2, "jacket": 1}
    budget: float                      # total cart budget
    size: str                          # letter size only: "S", "M", "L", ...

    # style (owned by Style Curator)
    positive_images: list[str]         # cap 20, FIFO
    negative_images: list[str]         # cap 10, FIFO
    taste_profile: str                 # text taste description
    style_confirmed: bool

    # shopping
    cart: list[dict]                   # Critic-approved items
    rejected_item_ids: set[str]        # never re-propose these
    current_proposal: dict | None
    appeal_used: bool                  # per current item

    # limits
    loop_started_at: float
    tokens_used: int

    # purchase
    retailer_carts: dict[str, dict]    # retailer -> cart info
    checkout_links: list[str]
```

### Graph nodes
- `intake`
- `curator_search`
- `user_style_feedback` (human-in-the-loop interrupt)
- `shopper_propose`
- `critic_judge`
- `shopper_appeal`
- `stop_check`
- `user_extend_prompt` (interrupt)
- `user_cart_review` (interrupt)
- `curator_update_profile`
- `user_decision` (interrupt: purchase / redo style / shop again)
- `purchaser_verify`
- `critic_trim`
- `purchaser_checkout`

---

## 9. Configuration

| Setting | Default |
|---|---|
| Positive image set cap | 20 |
| Negative image set cap | 10 |
| Eviction policy | Oldest first |
| Appeals per item | 1 |
| Loop time cutoff | **TBD** |
| Loop token cutoff | **TBD** |

---

## 10. Run modes

| Mode | Style source | Product source | Purchaser |
|---|---|---|---|
| Demo (live) | Pinterest | Live product search | Real retailer carts, checkout links |
| Evaluation (offline) | Fixed dataset | Fixed product catalog | Simulated, no real carts |

The offline mode exists so evaluation runs are repeatable. Dataset and catalog choice: **TBD (owned by Jason)**.

---

## 11. Web UI screens

1. **Intake form:** upload photos, text description, categories with counts, budget, size dropdown.
2. **Style curation:** image grid with approve / deny per image, optional reason box, "My style is captured" button.
3. **Shopping progress:** status while the Shopper/Critic loop runs. "Extend?" prompt if a cutoff is hit.
4. **Cart review:** unified cart with keep / remove per item, then a purchase or restart choice (redo style / shop again).
5. **Checkout:** final unified cart with per-retailer checkout links.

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
3. Uses identical confirmed style profiles and inspiration sets to isolate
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
after Purchaser verification.

The Purchaser will operate in simulated mode during evaluation.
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

- Multimodal model choice
- Web UI library
- Product search source (Shop MCP or something else)
- Pinterest access method
- Loop time and token cutoff values
- Offline dataset and catalog (Jason)
