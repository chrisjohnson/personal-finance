"""Paths, secrets, and private configuration.

Public repository vs. private data
----------------------------------
This package is public code. Everything that identifies *this household's*
money is private and lives in gitignored files next to the app:

    .env                 PLAID_CLIENT_ID / PLAID_*_SECRET  (credentials; the same names
                         in the process environment win over the file)
    config/accounts.json plaid account id -> beancount path (relationship-revealing)
    config/rules.json    payee -> account recipes (payee names)
    state/               access tokens, item ids, cursors      (0600)
    out/                 generated .bean files

None of those files may ever be committed (Rule 1). The app directory's
.gitignore enforces this; ``scripts/leakcheck.py`` is the backstop.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent  # apps/plaid-beangulp/

# Where the household's private files live. By default next to the app (the standing
# setup: a checkout on one machine). Set BEANGULP_DATA_DIR to put ``config/``, ``state/``,
# ``out/`` and the optional ``.env`` under another directory instead: that is how the
# container image runs (code in the image, data on a mounted volume), and how a test or a
# second instance points at its own data without touching the real one.
DATA_DIR = Path(os.environ["BEANGULP_DATA_DIR"]).resolve() if os.environ.get("BEANGULP_DATA_DIR") else APP_DIR

ENV_FILE = DATA_DIR / ".env"
CONFIG_DIR = DATA_DIR / "config"
STATE_DIR = DATA_DIR / "state"
OUT_DIR = DATA_DIR / "out"
ACCOUNTS_MAP_FILE = CONFIG_DIR / "accounts.json"
RULES_FILE = CONFIG_DIR / "rules.json"
PAIRS_FILE = CONFIG_DIR / "pairs.json"
DEDUP_FILE = CONFIG_DIR / "dedup.json"

BASE_URLS = {
    "sandbox": "https://sandbox.plaid.com",
    "production": "https://production.plaid.com",
}
SECRET_KEYS = {
    "sandbox": "PLAID_SANDBOX_SECRET",
    "production": "PLAID_PRODUCTION_SECRET",
}

TIMEOUT = 30  # seconds, per Plaid request


def repo_root() -> Path:
    """Walk up from the app to the repository root (portability, Rule 6)."""
    for parent in [APP_DIR, *APP_DIR.parents]:
        if (parent / "reference").is_dir() and (parent / "src").is_dir():
            return parent
    raise FileNotFoundError(
        f"cannot locate repository root above {APP_DIR} (need reference/ + src/)"
    )


def reference_file(name: str) -> Path:
    """A shared format-knowledge file from reference/ (single source of truth)."""
    return repo_root() / "reference" / name


# --- secrets -------------------------------------------------------------------


def load_env_file() -> dict[str, str]:
    """Parse .env as KEY=VALUE lines. Never executed, only read."""
    values: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip("'\"")
    return values


def allowed_envs() -> set[str]:
    """Plaid environments this instance may talk to: BEANGULP_ALLOWED_ENVS (comma-separated),
    default all. The container image defaults it to ``sandbox``, so a copy of the production
    data in a dev instance cannot reach the real accounts unless the deployment says so."""
    raw = os.environ.get("BEANGULP_ALLOWED_ENVS", "").strip()
    if not raw:
        return set(BASE_URLS)
    names = {n.strip() for n in raw.split(",") if n.strip()}
    unknown = names - set(BASE_URLS)
    if unknown:
        raise SystemExit(f"BEANGULP_ALLOWED_ENVS names unknown environment(s) {sorted(unknown)} "
                         f"(want some of {sorted(BASE_URLS)})")
    return names


def require_env_allowed(env: str) -> None:
    if env in BASE_URLS and env not in allowed_envs():
        raise SystemExit(f"the {env!r} Plaid environment is not enabled on this instance "
                         f"(BEANGULP_ALLOWED_ENVS={sorted(allowed_envs())})")


def credentials(env: str) -> tuple[str, str]:
    """(client_id, secret) for env. Process environment wins over .env."""
    if env not in BASE_URLS:
        raise ValueError(f"unknown environment {env!r} (want one of {sorted(BASE_URLS)})")
    require_env_allowed(env)
    env_values = load_env_file()

    def pick(key: str) -> str:
        return os.environ.get(key) or env_values.get(key) or ""

    client_id = pick("PLAID_CLIENT_ID")
    secret = pick(SECRET_KEYS[env])
    missing = []
    if not client_id:
        missing.append("PLAID_CLIENT_ID")
    if not secret:
        missing.append(SECRET_KEYS[env])
    if missing:
        raise SystemExit(
            f"missing credential(s): {', '.join(missing)}.\n"
            f"Add them to {ENV_FILE} (gitignored) — never to a committed file."
        )
    return client_id, secret


# --- private configuration -------------------------------------------------------


def _load_json(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    return {}


def _save_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2) + "\n")
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # 0600: payee names are private


# Beancount account path: colon-separated segments of [A-Za-z0-9_-+.],
# each starting with an alphanumeric. No spaces — "Assets:Bank:Checking
# Account" would produce a .bean file that does not parse.
# beancount 3.x account grammar, verified against the parser: every segment
# starts with an UPPERCASE letter; the rest is letters, digits, hyphens.
# (Underscores, dots and plus signs are NOT accepted by beancount 3.x, and
# lowercase-leading segments are a syntax error.)
ACCOUNT_PATH_RE = re.compile(
    r"^[A-Z][A-Za-z0-9-]*(?::[A-Z][A-Za-z0-9-]*)*$"
)


def valid_account_path(path: str) -> bool:
    return bool(ACCOUNT_PATH_RE.match(path))


def _slugify(text: str) -> str:
    """Lowercase + hyphenate (for rule names, not account paths).

    'Shared Spending Old' -> 'shared-spending-old'
    """
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def _path_segment(text: str) -> str:
    """Beancount-3-safe path segment from a human name.

    The words are used verbatim — only the separators become hyphens and
    each word is capitalized, because beancount 3.x requires every account
    segment to start with an uppercase letter:

        'Shared Spending Old' -> 'Shared-Spending-Old'
        'Example Bank'        -> 'Example-Bank'
    """
    words = [w for w in re.split(r"[^A-Za-z0-9]+", (text or "").strip()) if w]
    return "-".join(w[:1].upper() + w[1:] for w in words)


def draft_account_path(name: str, institution: str | None) -> str:
    """Mechanical draft path from the account's own name — no renaming.

    The institution becomes its own segment; a leading '<institution> -'
    prefix on the name is dropped as redundant (the name is otherwise used
    verbatim, hyphenated and capitalized to satisfy beancount 3.x):

        ('Example Bank - Shared Savings Old', 'Example Bank')
            -> 'Assets:Bank:Example-Bank:Shared-Savings-Old'

    Drafts are starting points to edit to taste — they never claim to be
    the household's chart of accounts.
    """
    inst = _path_segment(institution) or "Bank"
    label = (name or "").strip()
    if institution and label.lower().startswith(institution.strip().lower()):
        label = label[len(institution.strip()):].lstrip(" -–—")
    return f"Assets:Bank:{inst}:{_path_segment(label) or 'Account'}"


def unmapped_path(acct_type: str | None, mask: str | None) -> str:
    """Fallback path for an account with no mapping yet.

    Always a valid beancount-3 path, always visibly a placeholder:
        ('depository', '3058') -> 'Assets:Unmapped:Depository-3058'
        (None, None)           -> 'Assets:Unmapped:Account'
    """
    t = _path_segment(acct_type) or "Account"
    m = str(mask or "")
    return f"Assets:Unmapped:{t}" + (f"-{m}" if m else "")


def load_account_map() -> dict[str, str]:
    """plaid account id -> beancount path."""
    return dict(_load_json(ACCOUNTS_MAP_FILE).get("accounts") or {})


def save_account_map(accounts: dict[str, str]) -> None:
    _save_json(ACCOUNTS_MAP_FILE, {"version": 1, "accounts": accounts})


def load_rules() -> list[dict]:
    """Payee recipes: [{"name": ..., "match": <regex>, "account": ...}, ...].

    First match wins (applied to the concatenated description fields).
    """
    return list(_load_json(RULES_FILE).get("rules") or [])


def save_rules(rules: list[dict]) -> None:
    _save_json(RULES_FILE, {"version": 1, "rules": rules})


def load_pairs() -> dict:
    """Manual transfer resolutions (the app's data, tier-2 only):

    {"manual_pairs": [["<debit id>", "<credit id>"], ...],
     "one_sided": ["<id>", ...]}

    manual_pairs: the user judged two legs to be one transfer
    (must be opposite signs, equal absolute amount — a transfer
    transaction must balance). one_sided: the user acknowledged a
    leg with no visible counterparty (family money, unlinked card
    autopay); it renders through InTransit and is reported
    separately, not as an open unpaired leg.
    """
    d = _load_json(PAIRS_FILE)
    return {
        "manual_pairs": [list(p) for p in (d.get("manual_pairs") or [])],
        "one_sided": list(d.get("one_sided") or []),
    }


def save_pairs(pairs: dict) -> None:
    _save_json(PAIRS_FILE, {
        "version": 1,
        "manual_pairs": [list(p) for p in pairs.get("manual_pairs") or []],
        "one_sided": list(pairs.get("one_sided") or []),
    })


#: Cross-source dedup precedence, lowest number wins. The live feed
#: (Plaid/Truthifi) is the most current view of a row, so it outranks a
#: file import; a CSV export outranks a statement PDF (a statement can
#: omit in-progress items a CSV carries). A household may reorder per
#: source in config/dedup.json.
DEFAULT_DEDUP_PRIORITY = {"plaid": 0, "csv": 1, "stmt": 2}


def load_dedup() -> dict[str, int]:
    """source-kind -> precedence (lower wins). config/dedup.json may
    override per kind; unknown kinds fall back to a low priority."""
    d = _load_json(DEDUP_FILE)
    p = d.get("priority")
    if not isinstance(p, dict) or not p:
        return dict(DEFAULT_DEDUP_PRIORITY)
    out = dict(DEFAULT_DEDUP_PRIORITY)
    for k, v in p.items():
        try:
            out[str(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out
