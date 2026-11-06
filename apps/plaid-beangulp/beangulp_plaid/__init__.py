"""beangulp_plaid — the Plaid + beangulp ingestion front end.

Fetches transactions from Plaid (sandbox or production), applies
beangulp-style recipes, and renders self-contained Beancount documents with
provenance, balance assertions, and transfer matching. A small web app
(``beangulp_plaid serve``) walks a user through Plaid Link server-side and
shows accounts, sync results, and the generated ledger.

Layout:
    plaid.py     API client (JSON POSTs, link tokens, sandbox items)
    state.py     per-environment state file (token, item, cursor) — 0600
    kinds.py     investment transaction classification (reference map)
    recipes.py   payee -> account recipes (beangulp-style, data-driven)
    transfers.py transfer detection (reference-number matching)
    render.py    .bean rendering (opens, provenance, assertions)
    engine.py    fetch orchestration (the cron path)
    web/         the web application
    cli.py       command line entry point
"""

__version__ = "0.1.0"
