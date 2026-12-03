# Agent instructions

Multi-agent fashion shopping system (CMPSC 448 final). Three agents (Style Curator, Shopper, Critic) in a LangGraph pipeline.

## Source of truth

`docs/authoritative/` holds the single source of truth for design and scope. Read `docs/authoritative/plan.md` before building any agent, node, tool, or eval. When code and the plan disagree, the plan wins; change the plan first (with team sign-off), then the code. Items marked **TBD** in the plan stay TBD until the team decides.

## Dependencies

All installs stay local to the repo:

- **Python:** a `.venv/` at the repo root. Create it with `python3 -m venv .venv`, activate with `source .venv/bin/activate`, then `pip install -r requirements.txt`. Install packages only with the venv active.
- **Every new Python package** goes into `requirements.txt` in the same change that first imports it, with a version bound (`pkg>=x.y,<z`, matching the existing entries).
- **Node (frontend):** `npm install` inside `frontend/`; `frontend/package.json` and the lockfile are committed, `frontend/node_modules/` stays local.

## Git hygiene

`.gitignore` covers secrets, venvs, `node_modules/`, frontend build output, caches, OS files, and run output. When a new tool creates new local files (caches, databases, logs, build output), add its pattern to `.gitignore` in the same change. API keys live in `.env`, never in code; document each required variable in `.env.example`.

## Layout

The full tree is in `README.md` ("Repository layout"); keep it current when adding or moving files.

- `docs/authoritative/`: the spec (single source of truth).
- `fashion/`: backend package. Import through it (`from fashion.core.schemas import Product`) and run from the repo root (`python -m fashion.api.server`).
- `fashion/providers/`: new external integrations (Shop MCP, Serper, ...) go here, one file each.
- `frontend/`: everything the browser loads.
- `data/mock/`: fixtures.
- `evaluation/results/`: generated output is ignored by default. Specific checkpoint experiment reports and their README are allowlisted in `.gitignore`. Keep caches, temporary scripts, downloaded images, logs, previews and smoke-test output ignored. Document any newly preserved experiment in `evaluation/results/README.md`.
