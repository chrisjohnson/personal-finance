"""Turn a staged, marker-filled registry record into a finalized one.

Registration is two-phase because a document must not enter the ledger until
someone has said what it is. That is correct and also the wall that stops the
pipeline running unattended: `pf register` stages files with `<UNKNOWN>` markers,
`--finalize` refuses while any remain, and so a cron job that registers new
documents makes no further progress on them at all.

This module closes that gap without removing the guard. It fills the fields that
are *derivable* — from the document itself, or from configuration the household
already wrote — and leaves the ones that are genuinely undecided still marked, so
they surface as "needs a human" rather than being guessed at.

What is derivable, and from what:

| field | source |
|---|---|
| `doc-type` | which statement format parsed the file |
| `period-end` / `document-date` | printed on the document |
| `accounts` | the document's own account references, mapped through `last4` in config |
| `institution` | the inbox subdirectory, or the single configured institution |
| `owner` | the single configured owner, when the household has one |
| `retrieval` | a configured default for that source |
| `description` | composed from the above |

**The LLM tier proposes; it never writes.** When a model is configured and a field
is still unresolved, the document is rendered and the model is asked what it is.
Every proposed value is then checked against the same closed vocabularies a human
answer would be checked against — an owner outside `{self, spouse, joint}` or an
account that is not a configured slug is rejected and left marked. A model that
hallucinates an account name produces no record, not a wrong one. This is the
whole design: the expensive, fallible component is allowed to suggest and is not
allowed to decide.

Nothing here finalizes a record that is still incomplete, and nothing here touches
`raw/` beyond reading it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .bootstrap import Roots
from . import pdfstat
from .registry import has_markers, load_registry, save_record

_MARKER = re.compile(r"<UNKNOWN")


def _needs(record: dict, key: str) -> bool:
    """Does this field still require filling?

    Absent and marker-bearing are treated identically. A first pass over this
    module only matched the marker, so a record that simply lacked `period-end`
    was never filled and then failed schema validation with a message pointing at
    the schema rather than at the missing derivation — the worst kind of error to
    chase, because the failing component is not the one at fault.
    """
    if key not in record or record[key] is None:
        return True
    return bool(_MARKER.search(str(record[key])))


@dataclass
class TriageResult:
    doc_id: str
    filled: list[str] = field(default_factory=list)
    still_marked: list[str] = field(default_factory=list)
    finalized: bool = False
    notes: list[str] = field(default_factory=list)
    llm_proposals: dict[str, str] = field(default_factory=dict)
    llm_rejected: list[str] = field(default_factory=list)
    #: Set when the record was altered in a way that is not a field fill — claiming
    #: provenance, or resetting derived fields. Without it a `--claim-derived` pass
    #: computed the marks and then discarded them, because `changed` only looked at
    #: fills and nothing else considered the record dirty.
    dirty: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.filled) or self.dirty


def _read_document(roots: Roots, record: dict):
    """Parse the raw file, returning summaries or None if no format matches."""
    path = roots.raw / str(record.get("path", ""))
    if not path.exists():
        return None
    if path.suffix.lower() != ".pdf":
        return None
    try:
        return pdfstat.extract_summaries(path)
    except Exception:
        return None


def _read_tabular(roots: Roots, record: dict):
    """A bulk-export CSV/TSV, or None.

    Without this branch triage could only classify PDFs, so every bulk export was
    quarantined as unclassifiable — the one outcome this module is supposed to
    reserve for files nothing can read, applied to the richest source in the
    hierarchy (§7.1). The doc-type comes from which format matched, so
    `transactions` and `holdings` stay distinguishable in the registry instead of
    collapsing into one vague "tabular" bucket.
    """
    path = roots.raw / str(record.get("path", ""))
    if not path.exists() or path.suffix.lower() not in (".csv", ".tsv"):
        return None
    from . import csvextract

    try:
        return csvextract.extract_csv(path)
    except Exception:
        return None


#: Which registry doc-type each tabular format produces.
CSV_DOC_TYPES = {
    "csv/vanguard-transactions": "transactions",
    "csv/fidelity-transactions": "transactions",
    "csv/fidelity-hub-activity": "transactions",
    "csv/vanguard-holdings": "holdings",
}


def _slug_for_ref(roots: Roots, ref: str | None, institution: str | None) -> str | None:
    """Map a document's account reference to a configured slug, unambiguously."""
    if not ref:
        return None
    from .config import load as load_config

    try:
        config = load_config(roots)
    except Exception:
        return None
    matches = [
        a.get("slug") for a in config.accounts
        if str(a.get("last4") or "") == str(ref)
        and (institution is None or a.get("institution") == institution)
    ]
    matches = sorted({m for m in matches if m})
    return matches[0] if len(matches) == 1 else None


def _config_accounts(roots: Roots) -> tuple[list[dict], str | None]:
    """(accounts, problem). A missing config is normal; an unreadable one is not.

    Collapsing the two into `[]` was the bug: a YAML syntax error in
    `accounts.yaml` made every institution and owner lookup return empty, triage
    filled nothing, and the stage still exited 0. A broken configuration file is
    the single most likely way a cron run stops doing useful work while reporting
    success, so it has to be indistinguishable from a crash — which means it has
    to be distinguishable from "nothing configured yet".
    """
    from .config import load as load_config

    if not (roots.config / "accounts.yaml").exists():
        return [], None
    try:
        return list(load_config(roots).accounts or []), None
    except Exception as exc:  # noqa: BLE001 - reported, not swallowed
        return [], f"{type(exc).__name__}: {exc}"


def _normalize_label(text: object) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def _label_text(roots: Roots, record: dict) -> str | None:
    """The words a document uses to name itself, however it presents them.

    A CSV states its plan in a preamble line; a PDF prints its account name in a
    page heading. Both are the document's own statement of what it covers, and both
    are resolved through configured `document-labels` rather than a name baked into
    code — a plan name identifies an employer, and an employer name may not enter
    this repository (Rule 1).
    """
    path = roots.raw / str(record.get("path", ""))
    if not path.exists():
        return None
    suffix = path.suffix.lower()
    try:
        if suffix in (".csv", ".tsv"):
            from .csvextract import extract_csv
            labels = extract_csv(path).source_labels
            return _normalize_label(" ".join(labels)) if labels else None
        if suffix == ".pdf":
            import pdfplumber
            with pdfplumber.open(str(path)) as pdf:
                return _normalize_label(
                    " ".join((page.extract_text() or "") for page in pdf.pages[:4]))
    except Exception:  # noqa: BLE001 - an unreadable document is not a label match
        return None
    return None


def _label_match(roots: Roots, record: dict) -> list[str] | None:
    """Resolve an account from words the document prints, when it prints no number.

    A quarterly comprehensive statement says `Roth IRA account` and gives no
    reference anywhere on any page. Those words are the document's own statement of
    what it is, so matching them against a configured `document-labels` list is
    transcription rather than guessing — but only when exactly one account claims the
    label. Two accounts matching one label is a genuine ambiguity and stays marked
    for a human, which is the same rule every other attribution here follows.
    """
    text = _label_text(roots, record)
    if not text:
        return None
    try:
        from .config import load as load_config
        entries = load_config(roots).accounts or []
    except Exception:  # noqa: BLE001 - reported by the config stage
        return None
    # A still-marked institution must not be used as a filter: the marker string is
    # truthy, so comparing against it excluded every configured account and the
    # match silently found nothing. Unresolved means "do not narrow", not "narrow to
    # a value that exists nowhere".
    institution = None if _needs(record, "institution") else record.get("institution")
    hits: set[str] = set()
    for entry in entries:
        if institution and entry.get("institution") != institution:
            continue
        slug = str(entry.get("slug") or "")
        for label in entry.get("document-labels") or []:
            needle = _normalize_label(label)
            if needle and needle in text:
                hits.add(slug)
                break
    return sorted(hits) if len(hits) == 1 else None


def _configured_institutions(roots: Roots) -> list[str]:
    accounts, _ = _config_accounts(roots)
    return sorted({str(a.get("institution")) for a in accounts if a.get("institution")})


def _configured_owners(roots: Roots) -> list[str]:
    accounts, _ = _config_accounts(roots)
    return sorted({str(a.get("owner")) for a in accounts if a.get("owner")})


def fill_derivable(roots: Roots, record: dict, summaries=None) -> TriageResult:
    """Fill every field that the document or configuration already answers."""
    doc_id = str(record.get("doc-id", "?"))
    result = TriageResult(doc_id=doc_id)
    if summaries is None:
        summaries = _read_document(roots, record)

    tabular = None
    if not summaries:
        tabular = _read_tabular(roots, record)

    filename = str(record.get("original-filename") or "")
    stem = Path(filename).stem

    # --- doc-type: which format parsed it ------------------------------------
    if summaries and _needs(record, "doc-type"):
        record["doc-type"] = "statement"
        result.filled.append("doc-type")
        result.notes.append(f"format: {summaries[0].format_name}")

    if tabular and _needs(record, "doc-type"):
        doc_type = CSV_DOC_TYPES.get(tabular.source_format, "transactions")
        record["doc-type"] = doc_type
        result.filled.append("doc-type")
        result.notes.append(
            f"tabular format: {tabular.source_format} ({len(tabular.records)} records)")

    # --- period end: printed on the document ---------------------------------
    if summaries:
        as_of = summaries[0].as_of
        if as_of and _needs(record, "period-end"):
            record["period-end"] = as_of
            result.filled.append("period-end")
        if as_of and not record.get("document-date"):
            record["document-date"] = as_of
            result.filled.append("document-date")
        # The period start is only filled when the document prints it. Deriving it
        # from the previous statement would be cross-document inference in a tier
        # that describes one document (§8.1), and the schema no longer demands it.
        start = summaries[0].opening_as_of
        if start and _needs(record, "period-start"):
            record["period-start"] = start
            result.filled.append("period-start")

    # --- institution: from the inbox subdirectory, else the only one ---------
    if _needs(record, "institution"):
        institutions = _configured_institutions(roots)
        # The staging path is `raw/_inbox/<doc-id>.pdf`, so the only provenance
        # hint is the inbox subdirectory the file was dropped in — recorded at
        # registration as `source-directory`. Households stage downloads as
        # inbox/<institution>/…, and losing that meant every real statement came
        # in ambiguous against a two-institution config and needed a human for a
        # question the directory already answered.
        hint = str(record.get("source-directory") or "").lower() or None
        if not hint:
            parts = Path(filename).parts
            hint = parts[0].lower() if len(parts) > 1 else None
        candidates = [i for i in institutions if hint and hint in i.lower()] or institutions
        if len(candidates) == 1:
            record["institution"] = candidates[0]
            result.filled.append("institution")
        else:
            result.still_marked.append("institution")
            result.notes.append(
                f"institution ambiguous: {len(candidates)} configured candidates")

    institution = None if _needs(record, "institution") else record.get("institution")

    # --- accounts: the document's own references, mapped through config ------
    if not record.get("accounts") and tabular and tabular.account_refs:
        slugs = []
        for ref in tabular.account_refs:
            slug = _slug_for_ref(roots, ref, record.get("institution"))
            if slug and slug not in slugs:
                slugs.append(slug)
        if slugs:
            record["accounts"] = slugs
            result.filled.append("accounts")
            result.notes.append(
                f"multi-account export: mapped {len(slugs)} of "
                f"{len(tabular.account_refs)} account references")
        else:
            result.still_marked.append("accounts")

    if not record.get("accounts") and summaries:
        refs = [s.account_ref for s in summaries if s.account_ref]
        slugs = []
        for ref in refs or [None]:
            slug = _slug_for_ref(roots, ref, institution)
            if slug and slug not in slugs:
                slugs.append(slug)
        if len(refs) <= 1 and len(slugs) == 1:
            record["accounts"] = slugs
            result.filled.append("accounts")
        elif slugs:
            record["accounts"] = slugs
            result.filled.append("accounts")
            result.notes.append(f"consolidated: mapped {len(slugs)} of {len(refs)} refs")
        elif not refs:
            # No reference printed on the document. Attribution is still safe
            # when the institution has exactly one configured account — there is
            # nothing else it can be — and unsafe otherwise, so the rule is
            # unambiguity rather than convenience.
            from .config import load as load_config

            try:
                candidates = [a.get("slug") for a in load_config(roots).accounts
                              if institution is None or a.get("institution") == institution]
            except Exception:
                candidates = []
            candidates = sorted({c for c in candidates if c})
            if len(candidates) == 1:
                record["accounts"] = candidates
                result.filled.append("accounts")
                result.notes.append(
                    f"account attributed by elimination: only {candidates[0]} is "
                    f"configured for {institution or 'this institution'}")
            elif (_lbl := _label_match(roots, record)):
                record["accounts"] = _lbl
                result.filled.append("accounts")
                result.notes.append(
                    "account named in the document's own words; this layout prints "
                    "no account number")
            else:
                result.still_marked.append("accounts")
                result.notes.append(
                    f"{len(candidates)} accounts configured for this institution and "
                    "the document prints no reference; attribution would be a guess")
        else:
            result.still_marked.append("accounts")

    # --- institution and retrieval, revisited once the account is known -------
    # The account entry carries `institution`, so a document whose account
    # resolved already names its source: deriving it from there is reading
    # configuration, not guessing. This also repairs records registered before the
    # inbox subdirectory was preserved, which is most of a migration already under
    # way. Doing it after account resolution is what makes it work at all.
    if record.get("accounts"):
        from .config import load as _load_config

        try:
            entries = {str(a.get("slug")): a
                       for a in (_load_config(roots).accounts or [])}
        except Exception:  # noqa: BLE001 - reported by the config stage
            entries = {}
        owners_of_accounts = {str(entries[s].get("institution"))
                              for s in record["accounts"] if s in entries
                              and entries[s].get("institution")}
        if _needs(record, "institution") and len(owners_of_accounts) == 1:
            record["institution"] = owners_of_accounts.pop()
            result.filled.append("institution")
            result.notes.append(
                "institution taken from the resolved account's configuration")
        if _needs(record, "retrieval"):
            default = _retrieval_default(roots, record.get("institution"))
            if default:
                record["retrieval"] = default
                result.filled.append("retrieval")

    # --- owner: from the resolved account, else household-wide unambiguity ----
    if _needs(record, "owner"):
        # A two-person household made every document ambiguous even when its
        # account was already known — but the account's owner IS configured, on
        # the same entry used to resolve the slug. Deriving it from there is not a
        # guess; leaving it marked was asking a human to re-read a fact the
        # configuration already states. Only when the account is still unresolved
        # does household-wide unambiguity matter.
        account_owners = sorted({
            str(a.get("owner")) for a in _config_accounts(roots)[0]
            if a.get("slug") in (record.get("accounts") or []) and a.get("owner")})
        if len(account_owners) == 1:
            record["owner"] = account_owners[0]
            result.filled.append("owner")
            result.notes.append(
                f"owner taken from the resolved account's configuration")
        else:
            owners = _configured_owners(roots)
            if len(owners) == 1:
                record["owner"] = owners[0]
                result.filled.append("owner")
            else:
                result.still_marked.append("owner")
                result.notes.append(
                    f"owner ambiguous: {account_owners or owners or 'none configured'}")

    # --- retrieval: a configured default, else the source we can see ---------
    if _needs(record, "retrieval"):
        default = _retrieval_default(roots, institution)
        if default:
            record["retrieval"] = default
            result.filled.append("retrieval")
        else:
            result.still_marked.append("retrieval")

    # --- description: composed, never invented -------------------------------
    if _needs(record, "description"):
        pieces = [str(record.get("doc-type") or "document")]
        if record.get("period-end"):
            pieces.append(f"period ending {record['period-end']}")
        if record.get("accounts"):
            pieces.append("/".join(str(a) for a in record["accounts"]))
        if len(pieces) > 1 or record.get("doc-type"):
            record["description"] = " ".join(pieces)
            result.filled.append("description")
            result.notes.append("description composed from derived fields")

    result.still_marked = sorted(set(result.still_marked) | set(has_markers(record)))
    return result


def _retrieval_default(roots: Roots, institution: str | None) -> str | None:
    """How this kind of document is obtained, from configuration."""
    path = roots.config / "triage.yaml"
    if not path.exists():
        return None
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    defaults = data.get("retrieval-defaults") or {}
    if institution and institution in defaults:
        return str(defaults[institution])
    return str(defaults["*"]) if "*" in defaults else None


# --- the LLM tier: proposes, never writes -----------------------------------------

#: Closed vocabularies. A proposal outside one of these is discarded, which is
#: what makes a hallucinated answer harmless rather than merely unlikely.
VALID_OWNERS = {"self", "spouse", "joint"}
VALID_DOC_TYPES = {"statement", "tax-form", "pay-stub", "confirmation", "other"}

#: Fields this module can fill from the document or configuration.
_TRIAGE_FIELDS = ("doc-type", "period-end", "period-start", "institution",
                  "owner", "retrieval", "description")


def propose_with_llm(roots: Roots, record: dict, missing: list[str], client) -> tuple[dict, list[str]]:
    """Ask a model about the fields derivation could not settle.

    Returns (accepted_proposals, rejected_fields). An accepted value is one that
    passes the same validation a human answer would; everything else is reported
    as rejected and stays marked. The model has no path to the registry.
    """
    if client is None or not missing:
        return {}, list(missing)
    path = roots.raw / str(record.get("path", ""))
    if not path.exists():
        return {}, list(missing)

    proposal = client.classify_document(path, missing)
    accepted: dict[str, str] = {}
    rejected: list[str] = []
    for field_name, value in (proposal or {}).items():
        if field_name not in missing or value is None:
            continue
        if field_name == "owner" and str(value) in VALID_OWNERS:
            accepted[field_name] = str(value)
        elif field_name == "doc-type" and str(value) in VALID_DOC_TYPES:
            accepted[field_name] = str(value)
        elif field_name == "institution":
            known = _configured_institutions(roots)
            if str(value) in known:
                accepted[field_name] = str(value)
            else:
                rejected.append(field_name)
        elif field_name == "retrieval" and re.fullmatch(r"[a-z0-9 ._/-]{3,60}", str(value)):
            accepted[field_name] = str(value)
        else:
            rejected.append(field_name)
    return accepted, rejected


def _triage_can_lift(record: dict) -> bool:
    """Was this record quarantined by triage for being unreadable (not for bad data)?"""
    for entry in reversed(record.get("history") or []):
        reason = str(entry.get("reason") or "")
        if reason.startswith("pf triage") and "no registered format" in reason:
            return True
    return False


def registry_record_of(roots: Roots, record: dict) -> dict | None:
    """Re-read a record after a status change, so later edits are not lost."""
    from .registry import load_registry

    return load_registry(roots).get(record.get("sha256", ""))


def _unclassifiable(record: dict, result: "TriageResult") -> bool:
    """True when nothing further can be derived for this record.

    Deliberately narrow: only a document that yielded no format *and* still lacks
    a type counts. A record missing `accounts` because two accounts share an
    institution is a real human decision, not an unclassifiable document, and
    quarantining it would hide a question behind a verdict.
    """
    if any("format:" in n for n in result.notes):
        return False
    return _needs(record, "doc-type")


#: Fields triage derives, listed explicitly rather than "everything optional" so a
#: field added to the schema is not silently swept into a reset nobody designed.
#: Human-owned record fields — `notes`, `history`, `status` — are never listed.
DERIVED_FIELDS = ("doc-type", "period-start", "period-end", "institution", "owner",
                  "accounts", "retrieval", "description")


def claim_derived(record: dict) -> list[str]:
    """Mark fields triage can produce as re-derivable, on a deliberate call.

    Records written before field provenance existed cannot say who set a value.
    Guessing would mean either never refreshing the corpus or silently overwriting a
    human decision, so this is an explicit act a person runs once and reviews, not
    something that happens on its own during a normal run.
    """
    claimed: list[str] = []
    set_by = record.setdefault("set-by", {})
    for field in DERIVED_FIELDS:
        value = record.get(field)
        if set_by.get(field) == "human" or value in (None, "", []):
            continue
        if str(value).startswith("<UNKNOWN"):
            continue
        set_by[field] = "derived"
        claimed.append(field)
    return claimed


def clear_for_rederivation(record: dict) -> list[str]:
    """Reset fields marked derived. NOT wired to a CLI flag yet.

    Clearing `institution` also prevents the account from resolving, because the
    account is narrowed by institution and institution is derived from the account.
    The fixed-point loop added for this does not break that cycle in a single
    document's fields — it needs the document re-read to re-derive accounts, which
    `fill_derivable` only does when it is not already holding values. Left here,
    unexposed, because the provenance model is right and the reset path needs more
    work than it is worth shipping half-done and mislabelled.
    """
    set_by = record.get("set-by") or {}
    cleared = []
    for field in DERIVED_FIELDS:
        if set_by.get(field) == "derived":
            record[field] = f"<UNKNOWN: {field}>"
            cleared.append(field)
    return cleared


def stamp_provenance(record: dict, filled: list[str]) -> None:
    """Record that triage, not a person, established these values.

    Without this the registry cannot distinguish a fact it worked out from a fact it
    was told, and fixing a derivation bug has no safe route to records the buggy code
    already wrote — the exact staleness that made a corrupted `institution` survive a
    full triage untouched during testing.
    """
    set_by = record.setdefault("set-by", {})
    for field in filled:
        base = field.split(" ")[0]
        if base in DERIVED_FIELDS:
            set_by[base] = "derived"


def triage(roots: Roots, *, apply: bool = True, llm_client=None,
           doc_ids: list[str] | None = None,
           claim: bool = False) -> list[TriageResult]:
    """Triage every staged record, or the named ones."""
    from .registry import finalize, save_record as _save

    results: list[TriageResult] = []
    _accounts, config_problem = _config_accounts(roots)
    if config_problem:
        # One loud note rather than one per record: the cause is a single file.
        results.append(TriageResult(
            doc_id="config", still_marked=["accounts.yaml"],
            notes=[f"CONFIG UNREADABLE — {config_problem}; no account, institution "
                   "or owner could be derived for any record"]))
    for record in sorted(load_registry(roots).values(), key=lambda r: r.get("doc-id", "")):
        if doc_ids and record.get("doc-id") not in doc_ids:
            continue
        _dirty = False
        if claim and claim_derived(record):
            _dirty = True
        # A quarantined document still has a registry record, and that record
        # should be well-formed regardless of what is suspected about its data.
        # Skipping non-active records here meant quarantine froze a record in an
        # invalid state and `pf check` could never go green while anything was
        # held out — conflating "this data is suspect" with "this record is
        # malformed", two facts that need completely different responses.
        quarantined = record.get("status") == "quarantined"
        lifted = False
        # A quarantine placed because no format could read the document is a
        # statement about the parser, not the document. When a parser exists —
        # this module gained CSV support exactly that way, and the record it had
        # quarantined stayed buried — the promise in the reason has to be kept, or
        # the only way to recover a good document is to know to delete a status by
        # hand. Only triage's own quarantine is reversed; one the audit applied for
        # a data problem is left alone.
        if quarantined and _triage_can_lift(record):
            # The lift is a write, so it obeys `apply` like every other one. This
            # path was added with the reversibility feature and shipped without the
            # guard: `pf triage --dry-run` was silently reactivating quarantined
            # records, which is the one mutation a dry run must never make — the
            # record leaves quarantine, gets extracted, and enters the ledger from
            # a command whose entire contract was that it changes nothing.
            if apply:
                from .registry import set_status

                set_status(roots, record, "active",
                           "pf triage — a format now reads this document; lifting the "
                           "unclassifiable quarantine")
                record = registry_record_of(roots, record) or record
            else:
                result.notes.append(
                    "would lift the unclassifiable quarantine — a format now reads "
                    "this document (not applied: --dry-run)")
            quarantined = False
            lifted = True
        if record.get("status") not in ("active", "quarantined"):
            continue
        # "Needs triage" is not the same as "carries a marker". A record can be
        # missing a field entirely — produced by an older triage pass, or hand
        # edited — and skipping it because nothing was marked leaves the registry
        # permanently invalid with no way to repair it short of deleting records,
        # which §7 forbids. So the test is whether anything derivable is absent
        # or marked, not whether a marker happens to be present.
        if not any(_needs(record, key) for key in _TRIAGE_FIELDS)                 and not str(record.get("path", "")).startswith("_inbox"):
            continue

        # Derivations run to a fixed point, not once. Several depend on each other
        # in both directions — institution comes from the resolved account, and the
        # account is narrowed by the institution — so a single pass resolves whichever
        # happens to run second and leaves the first marked. That was invisible while
        # fields were only ever filled once; it becomes a hard requirement the moment
        # a record can be reset and expected to come back. Bounded so a pathological
        # pair cannot spin.
        result = fill_derivable(roots, record)
        for _ in range(3):
            if not result.filled:
                break
            step = fill_derivable(roots, record)
            if not step.filled:
                break
            result.filled.extend(step.filled)
            result.notes.extend(step.notes)
            result.still_marked = step.still_marked
        result.dirty = _dirty
        result.dirty = _dirty
        if lifted:
            result.notes.insert(0, "quarantine lifted: a registered format now "
                                   "reads this document")
        still = has_markers(record)
        if still and llm_client is not None:
            accepted, rejected = propose_with_llm(roots, record, still, llm_client)
            result.llm_proposals = accepted
            result.llm_rejected = rejected
            for key, value in accepted.items():
                record[key] = value
                result.filled.append(f"{key} (llm)")
            still = has_markers(record)
        # A quarantined record has already been dealt with: it is held out of the
        # ledger on purpose. Reporting it as "still needing a human" on every run
        # would keep the stage red for a decision that has been made, which is how
        # a real stuck record stops being noticed.
        stamp_provenance(record, result.filled)
        if quarantined:
            result.still_marked = []
        else:
            result.still_marked = sorted(set(result.still_marked) | set(still))

        if apply and result.changed:
            save_record(roots, record)
        if apply and still and not quarantined and _unclassifiable(record, result):
            # A document no registered format can classify will fail triage on
            # every future run. Left alone, that makes the pipeline permanently
            # red, and an alert that always fires is an alert nobody reads — so
            # the state is made explicit instead: quarantined, visible in
            # `pf check` as pending, excluded from generation, and reversible the
            # moment a parser for it exists. The raw file is never touched (§7).
            from .registry import set_status

            set_status(roots, record, "quarantined",
                       "pf triage — no registered format could classify this "
                       "document; it is held out of the ledger until a parser "
                       "exists for it")
            result.notes.append("quarantined as unclassifiable (reversible once a "
                                "format exists)")
            result.still_marked = []

        if apply and not still and not quarantined \
                and str(record.get("path", "")).startswith("_inbox"):
            try:
                finalize(roots, record)
                result.finalized = True
            except Exception as exc:  # a finalize failure is reported, not fatal
                result.notes.append(f"finalize refused: {exc}")
        results.append(result)
    return results
