"""Plaid API client (current API shape, stdlib only).

API notes learned the hard way (2026-11):
  * POSTs want JSON bodies with client_id/secret as fields (form-encoding -> 415).
  * Sandbox item creation: /sandbox/public_token/create then
    /item/public_token/exchange (the old /sandbox/item/create is gone).
  * /institutions/get needs country_codes + count + offset + options.products.
  * /transactions/sync takes ONLY access_token + cursor (date fields removed).
  * Account type/subtype are top-level strings; balances is a dict with
    current/available — both shapes are tolerated in account_brief().
  * Error bodies carry error_code + error_message (NOT "message").
  * Routes that 404 as "invalid route" on the 2026 API: /items/add (no
    server-side product-adding; use Link update mode) and
    /investments/transactions (now /investments/transactions/get).
"""

from __future__ import annotations

import json
from urllib import error, request

from . import config


class PlaidError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


def plaid_post(env: str, path: str, fields: dict[str, object]) -> dict:
    """JSON POST to the Plaid API. Returns the decoded JSON body."""
    client_id, secret = config.credentials(env)
    body = json.dumps({**fields, "client_id": client_id, "secret": secret}).encode()
    req = request.Request(
        config.BASE_URLS[env] + path,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=config.TIMEOUT) as resp:
            payload = json.loads(resp.read().decode())
    except error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode())
        except Exception:
            detail = {}
        msg = detail.get("error_message") or detail.get("message") or str(e)
        raise PlaidError(detail.get("error_code", f"http-{e.code}"), msg) from None
    except error.URLError as e:
        raise PlaidError("network", f"cannot reach {config.BASE_URLS[env]}: {e.reason}") from None
    if not isinstance(payload, dict):
        raise PlaidError("bad-response", "unexpected non-object response")
    return payload


# --- accounts --------------------------------------------------------------------


def fetch_accounts(env: str, access_token: str) -> tuple[list[dict], str | None, str | None]:
    """(accounts, item_id, institution_name) from /accounts/get.

    Two live shapes: production returns ``items: [{item_id}]`` plus a
    top-level ``institution: {institution_name}``; sandbox returns a
    singular ``item: {item_id, institution_name, …}``. Both are handled.
    """
    payload = plaid_post(env, "/accounts/get", {"access_token": access_token})
    accounts = payload.get("accounts") or []
    item_id = None
    institution = None
    if payload.get("items"):
        item_id = payload["items"][0].get("item_id")
    if isinstance(payload.get("institution"), dict):
        institution = payload["institution"].get("institution_name")
    if payload.get("item"):  # sandbox shape
        item_id = item_id or payload["item"].get("item_id")
        institution = institution or payload["item"].get("institution_name")
    return accounts, item_id, institution


def account_brief(a: dict) -> dict:
    """Account summary, tolerating both the current API (type/subtype are
    top-level strings) and the older shape (type: {class, subtype})."""
    atype = a.get("type")
    if isinstance(atype, dict):
        atype_str, subtype = atype.get("class"), atype.get("subtype")
    else:
        atype_str, subtype = atype, a.get("subtype")
    balances = a.get("balances")
    if isinstance(balances, dict):
        balances = [balances]
    elif not balances:
        balances = [{}]
    return {
        "name": a.get("name"),
        "official-name": a.get("official_name"),
        "mask": a.get("mask"),
        "type": atype_str,
        "subtype": subtype,
        "balance": balances[0].get("balance", balances[0].get("current")),
        "currency": balances[0].get("iso_currency_code"),
    }


# --- transactions ----------------------------------------------------------------


def search_institutions(env: str, query: str,
                        products: list[str] | None = None) -> list[dict]:
    """/institutions/search (read-only). The coverage check for sources the
    registry wants on Plaid: does Plaid know this institution, and which
    products does it carry? No credentials of the institution are involved
    — only the client's own read-only search."""
    fields: dict[str, object] = {
        "country_codes": ["US"],
        "products": products or ["transactions"],
        "query": query,
        "count": 10,
    }
    payload = plaid_post(env, "/institutions/search", fields)
    return list(payload.get("institutions") or [])


def transactions_get(
    env: str, access_token: str, start: str, end: str, count: int | None = None,
    start_cursor: str | None = None
) -> dict:
    fields: dict[str, object] = {
        "access_token": access_token, "start_date": start, "end_date": end,
    }
    if count:
        fields["count"] = str(count)
    if start_cursor:
        fields["start_cursor"] = start_cursor
    return plaid_post(env, "/transactions/get", fields)


def transactions_sync(env: str, access_token: str, cursor: str) -> dict:
    """One /transactions/sync page. Cursor-only: the cursor defines the window."""
    return plaid_post(env, "/transactions/sync",
                      {"access_token": access_token, "cursor": cursor})


def investments_transactions(env: str, access_token: str,
                             start: str, end: str) -> dict:
    """/investments/transactions/get for a date range.

    (The current API routes it with the /get suffix, like
    /accounts/get — the old /investments/transactions route is gone.)
    Not cursor-based (the investments product has no sync endpoint on the
    current trial); date-windowed with overlap, de-duplicated downstream
    by investment_transaction_id in the raw-log fold.
    """
    return plaid_post(env, "/investments/transactions/get",
                      {"access_token": access_token,
                       "start_date": start, "end_date": end})


def investments_holdings(env: str, access_token: str) -> dict:
    """/investments/holdings/get.

    Used for its ``securities`` reference: investment transactions
    reference securities by opaque ``security_id``, and the securities
    list is the only place Plaid resolves the name (some institutions
    provide symbols, some only fund names).
    """
    return plaid_post(env, "/investments/holdings/get",
                      {"access_token": access_token})


# (There is deliberately no /items/add client here: the current Items API
# has no server-side product-adding route. Adding a product to an existing
# item goes through Link update mode — see create_link_token.)


# --- connecting: link tokens and sandbox items ------------------------------------


def create_link_token(env: str, products: list[str],
                      client_name: str = "Personal Finance",
                      client_user_id: str = "home-user-1",
                      access_token: str | None = None,
                      additional_products: list[str] | None = None) -> dict:
    """/link/token/create with Hosted Link. Returns {link_token, link_url, expiration}.

    `user.client_user_id` is required by the current API; it is an opaque
    search key for Plaid's logs, not PII.

    Update mode: pass the item's `access_token` (plus
    `additional_products` for consented products such as investments) to
    launch a streamlined update session for that existing item — the
    current Items API has no server-side product-adding route, so this is
    the only way to add a product after the initial link.

    Why Hosted Link: the classic flow embeds Plaid's JS SDK in your own
    frontend, and the old URL-based flow (plaid.com/link#/linkToken=…) is
    gone as of 2026-11. Hosted Link has Plaid host the page
    (secure.plaid.com/hl/…) — the user just opens it. No public HTTPS on our
    side, no SDK to bundle, no redirect to register: the public_token comes
    back to the server via /link/token/get polling.
    """
    fields: dict[str, object] = {
        "client_name": client_name,
        "language": "en",
        "country_codes": ["US"],
        "user": {"client_user_id": client_user_id},
        "hosted_link": {},
    }
    if access_token:
        # update mode: no `products` array (that is for credit products on
        # new items); additional consented products go in their own field
        fields["access_token"] = access_token
        if additional_products:
            fields["additional_consented_products"] = list(additional_products)
    else:
        fields["products"] = products
    payload = plaid_post(env, "/link/token/create", fields)
    return {
        "link_token": payload["link_token"],
        "link_url": payload.get("hosted_link_url") or "",
        "expiration": payload.get("expiration"),
    }


def extract_all_public_tokens(payload: dict) -> list[str]:
    """Find every public_token in any /link/token/get response shape.

    The shape has changed over time (flat `public_token`, `on_success`,
    `link_sessions[].results`); walk the whole payload for values that
    look like public tokens. Shape-drift-proof by construction. A
    multi-institution Link session completes with one token per
    institution, so the result is a list (deduped, order preserved).
    """
    found: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "public_token" and isinstance(v, str) and v.startswith("public-"):
                    found.append(v)
                else:
                    walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    return list(dict.fromkeys(found))


def _extract_public_token(payload: dict) -> str | None:
    tokens = extract_all_public_tokens(payload)
    return tokens[-1] if tokens else None


def poll_link_token(env: str, link_token: str) -> tuple[str, list[str], str | None]:
    """/link/token/get. Returns (status, public_tokens, error).

    status: "ready" | "pending" | "expired" | "error". The not-ready shapes
    are expected while the user is inside Link. `public_tokens` is a list:
    a multi-institution session yields one token per institution.
    """
    try:
        payload = plaid_post(env, "/link/token/get", {"link_token": link_token})
    except PlaidError as e:
        code = e.code.upper()
        if any(k in code for k in ("NOT_READY", "PENDING", "IN_PROGRESS", "NOT_FOUND")):
            return "pending", [], None
        if "EXPIR" in code:
            return "expired", [], e.message
        return "error", [], str(e)
    tokens = extract_all_public_tokens(payload)
    if tokens:
        return "ready", tokens, None
    return "pending", [], None


def exchange_public_token(env: str, public_token: str) -> dict:
    """/item/public_token/exchange -> {access_token, item_id, ...}."""
    return plaid_post(env, "/item/public_token/exchange",
                      {"public_token": public_token})


def create_sandbox_item(env: str, institution_id: str,
                        username: str | None = None,
                        password: str | None = None,
                        products: list[str] | None = None) -> dict:
    """Sandbox-only: create a test item, exchange it, return the payload.

    Products default to transactions. Username/password override the sandbox
    test login (user_transactions_dynamic yields realistic history).
    """
    if env != "sandbox":
        raise PlaidError("bad-env", "create_sandbox_item is sandbox-only")
    fields: dict[str, object] = {
        "institution_id": institution_id,
        "initial_products": products or ["transactions"],
    }
    if username or password:
        fields["options"] = {
            "override_username": username or "user_good",
            "override_password": password or "pass_good",
        }
    payload = plaid_post(env, "/sandbox/public_token/create", fields)
    return exchange_public_token(env, payload["public_token"])
