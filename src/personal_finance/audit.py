"""Autonomous review of extracted statements: decide what to trust, what to hold.

This is the stage that lets the pipeline run unattended. Everything before it
transcribes; everything after it publishes. Without it, a document that parses
cleanly and says something impossible reaches the ledger with a straight face —
which is the failure mode that matters, because a parse failure is loud and a
plausible wrong number is not.

Two tiers, deliberately separated by cost:

**Deterministic (always, free).** Checks that need no judgement: a balance that
contradicts another document for the same date, a statement dated in the future,
a negative account value, a chain link that does not hold, a period with no
statement at all. These run on every document every time.

**Sampled LLM (optional, costs money).** A model reads the printed figure from a
rendered region of the document and the extracted value is compared against it.
This is the only tier that can catch a figure that is well-formed, chains
correctly, and *means something else* — a balance printed net of a plan loan, say.
It samples rather than reads everything because parser errors are systematic: one
bad document means every document sharing that layout is suspect, so a small
sample represents the population and a failure quarantines the fingerprint, not
the file.

**Outcomes are `quarantine` or `review`, never a silent pass.** Quarantined
documents are excluded from generation (§7.1) and the exclusion is visible in
`pf check`. Review items are reported and counted but do not block, because a
pipeline that halts on every unusual-but-real event (a rollover empties an
account) trains its operator to ignore it.

The LLM tier is configured in the *private* repository. If it is not configured,
this module says so in its output rather than quietly auditing less than it
appears to.
"""

from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .bootstrap import Roots

#: A finding that blocks publication.
QUARANTINE = "quarantine"
#: A finding that is reported and counted but does not block.
REVIEW = "review"

#: Balances moving by more than this between consecutive statements are flagged.
#: Set well above ordinary market movement (a bad year is ~25%) so the signal is
#: "something structural happened", not "the market moved".
JUMP_FRACTION = Decimal("0.60")

#: A jump must also be large relative to the account's *own scale* — the largest
#: balance it has ever printed — to be worth a human. Without this the check is a
#: percentage with no denominator that matters: on the first real run all 19 jumps
#: came from one rollover IRA reduced to a sweep balance, where $230.03 -> $691.53
#: is a 201% move and a completely unremarkable month. The real event in that same
#: account, $55,010.63 -> $5,278.25, is 90% of the account's largest balance as
#: well as 90% of its previous one. Materiality is what the check is for; a large
#: percentage on a small account is material to nothing.
JUMP_MIN_SCALE_FRACTION = Decimal("0.05")

#: Recorded, explained gaps. §9.11 requires a coverage gap to be written down
#: rather than worked around; this is where "we know it is missing and why" lives.
def recorded_gaps(roots: Roots) -> set[tuple[str, str, str]]:
    """(account, from, to) triples a human has already explained.

    A detected gap that has been recorded stops being a finding. Without this the
    review queue never shrinks: the same dozen historical gaps are reported on
    every run forever, and a queue that never empties is a queue nobody reads,
    which means the genuinely new gap in it goes unnoticed too.
    """
    path = roots.config / "gaps.yaml"
    if not path.exists():
        return set()
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: set[tuple[str, str, str]] = set()
    for entry in data.get("gaps") or []:
        if not isinstance(entry, dict):
            continue
        out.add((str(entry.get("account")), str(entry.get("from")), str(entry.get("to"))))
    return out


def write_gap_record(roots: Roots, findings: list[Finding]) -> Path | None:
    """Persist unexplained coverage gaps so a human can annotate rather than re-derive.

    Written with `reason: unexplained` rather than a guessed cause. The point is to
    make the set of open questions a file, so "answered" becomes a diff instead of
    a memory.
    """
    holes = [f for f in findings if f.check == "coverage-hole"]
    if not holes:
        return None
    import re

    path = roots.config / "gaps.yaml"
    existing: list[dict] = []
    if path.exists():
        import yaml

        existing = ((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("gaps")
                    or [])
        known = {(str(e.get("account")), str(e.get("from")), str(e.get("to")))
                 for e in existing if isinstance(e, dict)}
    else:
        known = set()
    added = 0
    for f in holes:
        m = re.search(r"between (\d{4}-\d{2}-\d{2}) and (\d{4}-\d{2}-\d{2})", f.detail)
        if not m:
            continue
        triple = (f.account, m.group(1), m.group(2))
        if triple in known:
            continue
        existing.append({"account": triple[0], "from": triple[1], "to": triple[2],
                         "reason": "unexplained"})
        added += 1
    if not added:
        return None
    import yaml

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# Coverage gaps detected by `pf audit`, one entry per missing interval.\n"
        "# Replace `reason: unexplained` with what actually happened — the account\n"
        "# did not exist yet, the document was never issued, it was lost. An\n"
        "# explained gap is not re-reported; an unexplained one is (§9.11).\n"
        + yaml.safe_dump({"version": 1, "gaps": existing}, sort_keys=False),
        encoding="utf-8")
    return path


#: Statements used to establish an account's current cadence. Eight is enough to
#: distinguish monthly from quarterly and short enough that a genuine change of
#: rhythm is noticed within a couple of quarters.
CADENCE_WINDOW = 8

#: A gap of more than this multiple of an account's own cadence is a coverage hole.
CADENCE_SLACK = 1.6


@dataclass
class Finding:
    account: str
    doc_id: str
    check: str
    detail: str
    severity: str
    #: Stable identity for this finding, so a human answer can refer to it across
    #: runs. A coverage hole is identified by its interval, a jump by the pair of
    #: dates, a document-level finding by the document. Without a key there is
    #: nothing to acknowledge — the finding would be re-derived every run with no
    #: way to say "I already looked at that".
    key: str = ""

    def as_dict(self) -> dict:
        return {"account": self.account, "doc-id": self.doc_id, "check": self.check,
                "key": self.key, "detail": self.detail, "severity": self.severity}

    @property
    def address(self) -> tuple[str, str, str]:
        return (self.account, self.check, self.key)


@dataclass
class AuditReport:
    findings: list[Finding] = field(default_factory=list)
    documents_reviewed: int = 0
    llm_tier: str = "not configured"
    #: How many findings a human has already answered, so "quiet" can be told
    #: apart from "nobody has looked yet".
    acknowledged_count: int = 0
    #: doc-ids the audit says should be quarantined.
    quarantine: list[str] = field(default_factory=list)

    @property
    def blocking(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == QUARANTINE]

    @property
    def review(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == REVIEW]

    def summary(self) -> str:
        return (f"{self.documents_reviewed} documents reviewed, "
                f"{len(self.blocking)} to quarantine, {len(self.review)} for review, "
                f"LLM tier: {self.llm_tier}")


def _month(key: str) -> date:
    return date.fromisoformat(key[:10])


def _statements(extractions) -> list[dict]:
    """Flatten extraction documents into one row per stated balance."""
    out: list[dict] = []
    for record, document in extractions:
        if record.get("status") == "quarantined":
            continue
        doc_id = document.get("header", {}).get("doc-id", "?")
        institution = str(record.get("institution") or "unknown")
        for rec in document.get("records") or []:
            if rec.get("type") != "statement-summary":
                continue
            as_of = rec.get("period-end") or rec.get("as-of")
            if not as_of:
                continue
            out.append({
                "doc_id": doc_id,
                "account": str(rec.get("account-slug") or rec.get("account-ref")
                               or institution),
                "institution": institution,
                "as_of": str(as_of),
                "closing": Decimal(str(rec["closing-balance"])) if rec.get("closing-balance") else None,
                "opening": Decimal(str(rec["opening-balance"])) if rec.get("opening-balance") else None,
                "opening_as_of": rec.get("period-start"),
                "verification": str(rec.get("self-verification", "absent")),
                "retrieved": str(record.get("retrieved") or ""),
                "note": str(rec.get("note") or ""),
            })
    return out


def audit_statements(statements: list[dict], today: date | None = None,
                     known_gaps: set[tuple[str, str, str]] | None = None) -> list[Finding]:
    """Every deterministic check over a set of stated balances."""
    today = today or date.today()
    known_gaps = known_gaps or set()
    findings: list[Finding] = []
    by_account: dict[str, list[dict]] = {}
    for row in statements:
        by_account.setdefault(row["account"], []).append(row)

    for account, rows in sorted(by_account.items()):
        rows.sort(key=lambda r: r["as_of"])

        # --- per-document checks -------------------------------------------
        for row in rows:
            if row["closing"] is None:
                findings.append(Finding(account, row["doc_id"], "missing-total",
                                        "no closing balance was extracted", QUARANTINE,
                                        key=row["as_of"]))
                continue
            if row["closing"] < 0:
                findings.append(Finding(
                    account, row["doc_id"], "negative-balance",
                    f"closing balance is {row['closing']}; an account value is not "
                    "negative, so this is a misread", QUARANTINE, key=row["as_of"]))
            if _month(row["as_of"]) > today:
                findings.append(Finding(
                    account, row["doc_id"], "future-dated",
                    f"statement dated {row['as_of']} is in the future", QUARANTINE,
                    key=row["as_of"]))
            if row["verification"] == "absent":
                findings.append(Finding(
                    account, row["doc_id"], "unverifiable",
                    "the document states a balance it cannot check by any means "
                    "available to it", REVIEW, key=row["as_of"]))
            if "inconclusive" in row["note"]:
                findings.append(Finding(
                    account, row["doc_id"], "cross-check-inconclusive",
                    row["note"], REVIEW, key=row["as_of"]))
            if row["closing"] == 0:
                findings.append(Finding(
                    account, row["doc_id"], "zero-balance",
                    "closing balance is zero; possible for a closed or emptied "
                    "account, confirm against the document", REVIEW,
                    key=row["as_of"]))

        # --- two documents, one date ---------------------------------------
        by_date: dict[str, list[dict]] = {}
        for row in rows:
            by_date.setdefault(row["as_of"], []).append(row)
        for period_end, group in sorted(by_date.items()):
            values = {g["closing"] for g in group if g["closing"] is not None}
            if len(group) > 1 and len(values) > 1:
                losers = _contradiction_losers(group)
                survivors = sorted({r["doc_id"] for r in group} - set(losers))
                detail = (f"{len(group)} documents state different balances for "
                          f"{period_end} ({', '.join(str(v) for v in sorted(values))}); "
                          "the ledger cannot hold both")
                if not survivors:
                    detail += (" — no document for this date is better evidenced "
                               "than another, so all are held out")
                else:
                    detail += f" — held out: {', '.join(losers)}"
                for doc_id in losers or sorted({r['doc_id'] for r in group}):
                    findings.append(Finding(account, doc_id, "contradiction",
                                            detail, QUARANTINE, key=period_end))

        # --- movement between consecutive periods --------------------------
        ordered = [g[0] for _, g in sorted(by_date.items())]
        scale = max((g[0]["closing"] for g in by_date.values()
                     if g[0]["closing"] is not None), default=None)
        for prev, cur in zip(ordered, ordered[1:]):
            if not prev["closing"] or cur["closing"] is None:
                continue
            if scale and abs(cur["closing"] - prev["closing"]) < scale * JUMP_MIN_SCALE_FRACTION:
                continue
            if prev["closing"] == 0:
                continue
            fraction = abs(cur["closing"] - prev["closing"]) / abs(prev["closing"])
            if fraction > JUMP_FRACTION:
                findings.append(Finding(
                    account, cur["doc_id"], "implausible-jump",
                    f"{prev['as_of']} {prev['closing']} -> {cur['as_of']} "
                    f"{cur['closing']} is a {fraction:.0%} move; a rollover or "
                    "transfer explains this, a misread also does", REVIEW,
                    key=f"{prev['as_of']}..{cur['as_of']}"))

        # --- cross-document chain ------------------------------------------
        # Each statement prints what it believed the account held at the start of
        # its own period. That figure must equal the previous statement's closing
        # balance, because it is the same moment seen from two documents. When it
        # does not, either a document is wrong or the corpus is missing an event —
        # and unlike a jump, this cannot be blamed on market movement, because both
        # numbers are printed as of the same date. Found in the real corpus: a
        # March statement whose opening is January's opening, documenting an 8,661
        # decline with no transaction anywhere to account for it.
        for prev, cur in zip(ordered, ordered[1:]):
            if not cur["opening"] or not prev["closing"]:
                continue
            if cur["opening"] == prev["closing"]:
                continue
            # Only a genuine hand-off. This corpus interleaves monthly and quarterly
            # statements, so the next document by date often covers a period that
            # began on a different day — a quarterly opening is not the same moment
            # as a monthly closing, and comparing them produced 46 "breaks" that were
            # all just cadence. The chain is only broken when the two documents claim
            # to describe the same instant and disagree about it.
            if cur.get("opening_as_of") and cur["opening_as_of"] != prev["as_of"]:
                continue
            findings.append(Finding(
                account, cur["doc_id"], "chain-break",
                f"the statement for {cur['as_of']} says the period began at "
                f"{cur['opening']}, but the previous statement closed at "
                f"{prev['closing']} — a difference of "
                f"{cur['opening'] - prev['closing']}. Both describe the same "
                "moment, so this is not market movement: an event is missing from "
                "the corpus or one document is wrong",
                REVIEW, key=f"{prev['as_of']}..{cur['as_of']}"))

        # --- coverage holes -------------------------------------------------
        # Derived from the account's own cadence rather than an assumed monthly or
        # quarterly schedule, because the corpus contains both and a fixed
        # expectation would invent gaps in one or miss real gaps in the other.
        dates = [_month(r["as_of"]) for r in ordered]
        if len(dates) >= 3:
            gaps = [(b - a).days for a, b in zip(dates, dates[1:]) if (b - a).days > 0]
            if gaps:
                # Cadence is judged *locally*. Vanguard issues a monthly statement
                # only when an account had activity and a quarterly one otherwise, so
                # an account that went dormant for two years and woke up is not
                # missing twenty documents — it behaved exactly as the institution
                # designs. A single median over the account's whole life reads "mostly
                # monthly" and then flags every quarter boundary of the dormant stretch
                # forever; on the first real run 20 of 45 findings were that noise, and
                # a queue that is mostly noise is a queue that stops being read. Each
                # gap is therefore compared against the gaps around it, so a stretch of
                # quarterly statements excuses itself and a genuinely missing month in
                # the middle of a monthly run still stands out.
                for position, (a, b) in enumerate(zip(dates, dates[1:])):
                    window = gaps[max(0, position - CADENCE_WINDOW):
                                  position + CADENCE_WINDOW + 1]
                    cadence = statistics.median(window)
                    if (b - a).days <= cadence * CADENCE_SLACK:
                        continue
                    if (account, a.isoformat(), b.isoformat()) in known_gaps:
                        continue
                    findings.append(Finding(
                        account, "", "coverage-hole",
                        f"no statement between {a} and {b} ({(b - a).days} days) "
                        f"against a local interval of {cadence:.0f} days; either the "
                        "statement is missing or this account is genuinely dormant "
                        "here — fetch it or record why (§9.11)",
                        REVIEW, key=f"{a}..{b}"))
                # Silence is not the same as absence: a source that stopped
                # reporting is a different problem from one that never started.
                trailing_cadence = statistics.median(gaps[-CADENCE_WINDOW:])
                if dates and (today - dates[-1]).days > trailing_cadence * 2:
                    findings.append(Finding(
                        account, "", "stale-source",
                        f"most recent statement is {dates[-1]}, "
                        f"{(today - dates[-1]).days} days ago; the feed may have "
                        "stopped rather than the account having closed", REVIEW,
                        key=str(dates[-1])))
    return findings


def load_llm_config(roots: Roots) -> dict | None:
    """Read the audit's LLM configuration from the private repository.

    Returns None when absent. Callers must report that as "the semantic tier did
    not run", never as "the semantic tier passed" — a cron job that silently
    audits less than it appears to is worse than one that fails loudly.
    """
    path = roots.config / "audit.yaml"
    if not path.exists():
        return None
    import yaml

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        # Same reasoning as triage's config handling: a file that exists but
        # cannot be parsed is not "not configured". Reporting it as absent would
        # let a stray tab disable the semantic tier while the run still printed
        # "not configured", which reads like a choice rather than a breakage.
        raise RuntimeError(f"config/audit.yaml is unreadable: {exc}") from exc
    llm = data.get("llm") or {}
    if not llm.get("model"):
        # A file with no `llm:` section, or a key misspelled as `lm:`, lands here.
        # Distinguish the two: silence about a typo is how a tier goes missing.
        if "llm" not in data:
            raise RuntimeError(
                "config/audit.yaml exists but has no `llm:` section — the semantic "
                "tier will not run. Add `llm: {model: ...}` or delete the file.")
        return None
    return {
        "model": llm["model"],
        "base_url": llm.get("base-url") or "http://127.0.0.1:4000/v1",
        "api_key_env": llm.get("api-key-env") or "PF_AUDIT_API_KEY",
        "sample_fraction": float(llm.get("sample-fraction", 0.05)),
        "min_samples_per_layout": int(llm.get("min-samples-per-layout", 2)),
        "max_samples": int(llm.get("max-samples", 12)),
        # Passed through or the config file could not express it, and the default
        # `auto` probe would then run against whatever endpoint is configured —
        # correct behavior, but not something a deployment could override.
        "vision": str(llm.get("vision", "auto")),
    }


def _contradiction_losers(group: list[dict]) -> list[str]:
    """Which of several disagreeing documents for one date get held out.

    Choosing arbitrarily would mean the ledger's value for that date depends on
    filename sort order, and a wrong choice survives every future run because the
    loser is already quarantined. So the choice is made on evidence:

    1. a document that verified its own figures beats one that could not — the one
       that proved its arithmetic is likelier to have read the right column;
    2. failing that, a later retrieval beats an earlier one, which is how an
       institution's reissued correction should displace what it replaced (§6.4);
    3. if neither separates them, hold out **every** candidate rather than guess.
       An unresolved contradiction is then a visible finding on that account,
       instead of a coin flip that quietly becomes permanent history.

    Returns the doc-ids to quarantine; empty means nothing was distinguishable and
    all of them are held out, which the caller reports as such.
    """
    def rank(row: dict) -> tuple[int, str]:
        return (1 if row["verification"] != "absent" else 0, row.get("retrieved") or "")

    ranked = sorted(group, key=rank, reverse=True)
    best = ranked[0]
    tied = [r for r in ranked[1:] if rank(r) == rank(best)]
    if tied:
        # No evidence separates the leaders, so none of them can be trusted.
        return sorted({r["doc_id"] for r in group})
    return sorted({r["doc_id"] for r in group} - {best["doc_id"]})


def _transactions(extractions) -> list[dict]:
    """Flatten transaction-row records that carry enough to check themselves."""
    out: list[dict] = []
    for record, document in extractions:
        if record.get("status") == "quarantined":
            continue
        doc_id = document.get("header", {}).get("doc-id", "?")
        for rec in document.get("records") or []:
            if rec.get("type") != "transaction-row":
                continue
            try:
                out.append({
                    "doc_id": doc_id,
                    "account": str(rec.get("account-slug") or rec.get("account-ref")
                                   or record.get("institution") or "?"),
                    "record_id": str(rec.get("record-id", "?")),
                    "kind": str(rec.get("kind") or ""),
                    "date": str(rec.get("date") or ""),
                    "amount": Decimal(str(rec.get("amount-accounting")
                                            or rec.get("amount") or "0")) or None,
                    "quantity": Decimal(str(rec["quantity"])) if rec.get("quantity") else None,
                    "price": Decimal(str(rec["price"])) if rec.get("price") else None,
                    "fees": Decimal(str(rec.get("fees") or rec.get("commissions") or "0")),
                    "security": rec.get("security-id") or rec.get("security") or "",
                })
            except (InvalidOperation, ValueError):
                continue
    return out


#: Kinds where the amount is expected to be quantity x price. Dividends and
#: contributions have no such relation, and applying it to them would manufacture
#: findings out of ordinary rows.
TRADED_KINDS = {"purchase", "sale", "sweep-in", "sweep-out"}


def audit_transactions(transactions: list[dict]) -> list[Finding]:
    """Check that a trade's amount matches its quantity and price.

    The transaction analogue of a statement's arithmetic self-check, and the only
    independent verification available for a bulk export: there is no printed total
    to reconcile against, but `quantity x price` is a relation the row asserts
    about itself. A CSV parsed by the wrong column pairing — the failure mode of
    positional matching, which this codebase had once already — shows up here as an
    amount that does not follow from its own quantity and price.

    Tolerance is a cent per unit of rounding on the price, not a percentage: prices
    carry six significant figures and a fixed relative slack would excuse a genuine
    misread on large trades while flagging nothing on small ones.
    """
    findings: list[Finding] = []
    for row in transactions:
        if row["kind"] not in TRADED_KINDS:
            continue
        if not row["quantity"] or not row["price"] or row["amount"] is None:
            continue
        expected = row["quantity"] * row["price"]
        # Sign: a purchase is cash out, a sale is cash in.
        if row["kind"] == "purchase":
            expected = -abs(expected)
        elif row["kind"] == "sale":
            expected = abs(expected)
        # Both factors are rounded in the export, so their product cannot reproduce
        # the amount exactly: the price is printed to the cent while the institution
        # computed from full precision, and on a mutual-fund purchase the *shares*
        # are the derived quantity — the investor said "$92" and the file rounds
        # 92/price to four places. Slack is therefore the sum of both roundings plus
        # a cent, and even that leaves a tail, which is why the test below is
        # deliberately gross rather than tight.
        price_slack = row["quantity"].copy_abs() * Decimal("0.005")
        quantity_slack = row["price"].copy_abs() * Decimal("0.00005")
        slack = Decimal("0.01") + price_slack + quantity_slack + row["fees"].copy_abs()
        delta = abs(row["amount"] - expected)
        # A column mispairing is off by orders of magnitude, not pennies: pairing a
        # price with a quantity, or reading a balance column as an amount, moves the
        # figure by multiples. So the trigger is gross disagreement — more than 2% of
        # the amount and more than a dollar — and anything smaller is rounding noise
        # from a source that rounds both factors. A check that fires on 106 of 669
        # ordinary rows is not a check; it is noise that will be ignored, and the one
        # real mispairing would be ignored with it.
        if delta > slack and (delta > abs(row["amount"]) * Decimal("0.02")) \
                and delta > Decimal("1.00"):
            findings.append(Finding(
                row["account"], row["doc_id"], "trade-arithmetic",
                f"{row['kind']} on {row['date']}: {row['quantity']} x {row['price']} "
                f"= {expected.quantize(Decimal('0.01'))} but the row states "
                f"{row['amount']}; a column mispairing looks exactly like this",
                REVIEW))
    return findings


def audit_duplicate_transactions(transactions: list[dict],
                                 resolved: set[str] | None = None) -> list[Finding]:
    """Find the same economic event recorded by two documents.

    Overlapping exports make this normal rather than exceptional: this household's
    corpus holds a 100-row recent export and a 2,273-row full export covering the
    same period, so every transaction in the overlap arrives twice. Booking both
    would double the ledger silently — the amounts would still be internally
    consistent, and a balance assertion would then *fail* and point at the statements
    rather than at the duplicate.

    Identity is the natural key (account, date, amount, security), not a row hash:
    two files describing one trade must collide, and two genuinely identical trades
    on one day in one account are rare enough that flagging them for a human is the
    right cost of missing the case that matters.
    """
    resolved = resolved or set()
    seen: dict[tuple, dict] = {}
    dupes: dict[tuple, list[dict]] = {}
    for row in transactions:
        if row["kind"] in ("ignore", "", None) or row["amount"] is None:
            continue
        # A duplicate whose narrower document the coverage rule already suppresses
        # is resolved, not outstanding: `generate` books it once. Reporting it again
        # as a finding would put 92 answered items back into a queue whose value
        # depends on containing only questions.
        if row["doc_id"] in resolved:
            continue
        key = (row["account"], row["date"], str(row["amount"]), row["security"])
        if key in seen and seen[key]["doc_id"] != row["doc_id"]:
            dupes.setdefault(key, [seen[key]]).append(row)
        else:
            seen[key] = row
    findings: list[Finding] = []
    for key, rows in dupes.items():
        docs = sorted({r["doc_id"] for r in rows})
        findings.append(Finding(
            key[0], docs[0], "duplicate-transaction",
            f"the same {key[3] or 'unnamed'} entry on {key[1]} for {key[2]} appears in "
            f"{len(docs)} documents ({', '.join(d[:10] for d in docs)}); overlapping "
            "exports do this — book it once and record which document owns it",
            REVIEW, key="|".join(str(x) for x in key)))
    return findings


def audit(roots: Roots, extractions, today: date | None = None,
          llm_config: dict | None = None) -> AuditReport:
    """Run the deterministic tier and, if configured, report the LLM tier's state."""
    from .generate import load_extractions

    if extractions is None:
        extractions = load_extractions(roots)
    statements = _statements(extractions)
    report = AuditReport(documents_reviewed=len({s["doc_id"] for s in statements}))
    report.findings = audit_statements(statements, today=today,
                                       known_gaps=recorded_gaps(roots))
    report.findings.extend(audit_transactions(_transactions(extractions)))
    from .csvextract import redundant_documents
    resolved_docs = set(redundant_documents(extractions))
    report.findings.extend(
        audit_duplicate_transactions(_transactions(extractions), resolved_docs))
    acknowledged = load_acknowledgements(roots)
    report.acknowledged_count = len(acknowledged)
    if acknowledged:
        report.findings = [f for f in report.findings
                           if f.address not in acknowledged]
    report.quarantine = sorted({f.doc_id for f in report.findings
                                if f.severity == QUARANTINE and f.doc_id})
    if llm_config is None:
        try:
            llm_config = load_llm_config(roots)
        except RuntimeError as exc:
            # A config file that exists but cannot be read is reported as a broken
            # tier, not as an unconfigured one. "not configured" would let a stray
            # tab in audit.yaml look like a deliberate choice, and the whole value
            # of this tier is that its absence is always visible.
            report.llm_tier = f"BROKEN — {exc}"
            report.findings.append(Finding(
                "*", "", "semantic-tier-broken",
                str(exc), REVIEW))
            return report
    report.llm_tier = (
        f"configured ({llm_config['model']}, sampling "
        f"{llm_config['sample_fraction']:.0%})" if llm_config
        else "not configured — semantic checks did not run"
    )
    return report


def _normalize_amount(value) -> str | None:
    """Reduce a model's answer to a plain decimal string, or None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = re.sub(r"[^0-9.\-]", "", text)
    if not text or text in {"-", "."}:
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    return str(-amount if negative else amount)


def sampled_verification(roots: Roots, client, *, sample_fraction: float = 0.05,
                         min_per_layout: int = 2, max_samples: int = 12) -> list[Finding]:
    """Ask a model to read a sample of printed totals back from the page image.

    This is the only tier that can catch a figure that is well-formed, chains
    correctly, and *means something else* — a balance printed net of a plan loan,
    say, which every deterministic check would pass.

    **Sampling is valid because parser errors are systematic.** A parser that
    reads the wrong column does not get one document wrong and the rest right; it
    gets every document of that layout wrong identically. So a small sample
    represents the population, and a failure quarantines the *fingerprint*, not
    the file. That is also why the sample is stratified by format rather than
    drawn uniformly: a uniform draw can miss a layout entirely, and the layout it
    misses is exactly the one that would ship bad numbers.

    The model is asked to transcribe a specific printed value, not to judge
    whether a number looks reasonable — asked to opine on plausibility, a model
    agrees with almost anything.
    """
    from .extraction import raw_path_for
    from .generate import load_extractions

    groups: dict[str, list[dict]] = {}
    for record, document in load_extractions(roots):
        if record.get("status") == "quarantined":
            continue
        fmt = document.get("header", {}).get("source-format", "unknown")
        for rec in document.get("records") or []:
            if rec.get("type") != "statement-summary" or not rec.get("closing-balance"):
                continue
            groups.setdefault(fmt, []).append({
                "record": record, "doc_id": document["header"]["doc-id"],
                "account": str(rec.get("account-slug") or rec.get("account-ref") or "?"),
                "as_of": str(rec.get("period-end") or rec.get("as-of")),
                "closing": str(rec["closing-balance"]),
                "account_ref": rec.get("account-ref"),
                "account_slug": rec.get("account-slug"),
            })

    findings: list[Finding] = []
    for fmt, rows in sorted(groups.items()):
        take = max(min_per_layout, int(len(rows) * sample_fraction))
        take = min(take, max_samples, len(rows))
        # Newest first: a layout change shows up at the recent end, and sampling
        # the oldest documents would re-confirm a layout that no longer exists.
        sample = sorted(rows, key=lambda r: r["as_of"], reverse=True)[:take]
        checked = disagreed = 0
        for row in sample:
            path = raw_path_for(roots, row["record"])
            if not path.exists():
                continue
            hint = row.get("account_ref") or row.get("account_slug")
            # "Consolidated" means one document stating several balances, which is
            # what makes the question ambiguous — not merely a format with many
            # documents in it. Counting rows per format instead skipped ordinary
            # single-account corpora entirely.
            summaries_for_doc = sum(1 for r in groups[fmt] if r["doc_id"] == row["doc_id"])
            if not hint and summaries_for_doc > 1:
                # Multiple summaries from one document and no account to name: the
                # question cannot be asked precisely, so it must not be asked at
                # all. A false mismatch here quarantines every document sharing the
                # format, which is a far worse outcome than not sampling this one.
                findings.append(Finding(
                    row["account"], row["doc_id"], "semantic-audit-skipped",
                    f"{fmt}: consolidated statement with no account reference, so "
                    "the model could not be asked which total to read; skipped "
                    "rather than risk a false indictment of the format", REVIEW))
                continue
            outcome = client.verify_balance(path, row["closing"], row["as_of"],
                                           account_hint=hint)
            if not outcome.ok:
                findings.append(Finding(
                    row["account"], row["doc_id"], "semantic-audit-unavailable",
                    f"{fmt}: the model tier could not run ({outcome.error}); this "
                    "document was NOT semantically verified", REVIEW))
                continue
            checked += 1
            # Models return the figure as printed: "$1,234.56", "(123.45)", sometimes
            # with a currency word. Comparing the raw string against a Decimal would
            # call every agreement a mismatch — and a mismatch indicts the whole
            # format, so a formatting artifact becomes a mass false quarantine.
            reported = _normalize_amount(outcome.payload.get("amount"))
            if outcome.payload.get("found") and reported is not None \
                    and reported != row["closing"]:
                disagreed += 1
                label = str(outcome.payload.get("label") or "").strip()
                findings.append(Finding(
                    row["account"], row["doc_id"], "semantic-mismatch",
                    f"{fmt}: the model read {reported} under the label "
                    f"{label!r} where the extraction recorded {row['closing']} for "
                    f"{row['as_of']}. Check which label is the account's own value — "
                    "a combined figure such as \"Total Including Other Holdings\" is "
                    "not the account balance", REVIEW))
        if disagreed:
            # Blast radius is the layout, not the document. One disagreement means
            # the parser for this format is wrong in a way the deterministic checks
            # could not see, so every document it produced is now suspect.
            findings.append(Finding(
                "*", "", "fingerprint-suspect",
                f"{fmt}: {disagreed} of {checked} sampled documents disagreed with "
                f"the model. All {len(rows)} documents parsed by this format are "
                "suspect — review the parser, not just these files.", QUARANTINE))
    return findings


def load_acknowledgements(roots: Roots) -> dict[tuple[str, str, str], dict]:
    """Findings a human has already looked at and explained (§9.11).

    The point is not to hide them. An unanswered finding that repeats every run is
    indistinguishable from a new one, so the queue's real failure mode is not noise
    but that the one genuinely new item arrives into a list nobody reads any more.
    An acknowledgement records what was found; `pf check` counts them so the total
    stays visible, and an entry with no reason is not treated as an answer.
    """
    path = roots.config / "review.yaml"
    if not path.exists():
        return {}
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: dict[tuple[str, str, str], dict] = {}
    for entry in data.get("reviewed") or []:
        if not isinstance(entry, dict):
            continue
        reason = str(entry.get("reason") or "").strip()
        if not reason or reason.lower() == "unexplained":
            continue
        out[(str(entry.get("account")), str(entry.get("check")),
             str(entry.get("key") or ""))] = entry
    return out


def write_review_template(roots: Roots, findings: list[Finding]) -> Path | None:
    """Emit every open finding as an entry to annotate, preserving what exists.

    Written as a template rather than applied silently: the file is the human's
    answer sheet, and the pipeline's job is to hand it over pre-filled with the
    question, not to answer it.
    """
    import yaml

    path = roots.config / "review.yaml"
    existing: list[dict] = []
    known: set[tuple[str, str, str]] = set()
    if path.exists():
        existing = ((yaml.safe_load(path.read_text(encoding="utf-8")) or {})
                    .get("reviewed") or [])
        for e in existing:
            if isinstance(e, dict):
                known.add((str(e.get("account")), str(e.get("check")),
                           str(e.get("key") or "")))
    added = 0
    for f in findings:
        if f.address in known:
            continue
        existing.append({"account": f.account, "check": f.check, "key": f.key,
                         "document": f.doc_id or None, "question": f.detail,
                         "reason": "unexplained"})
        added += 1
    if not added:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# Findings a human has reviewed. Replace `reason: unexplained` with what\n"
        "# actually happened — 'no activity that month, Vanguard issues quarterly "
        "then',\n"
        "# 'rollover to Fidelity on 2023-04-12', 'statement never issued'. An entry\n"
        "# with a reason is not re-reported; an unexplained one is (§9.11).\n"
        + yaml.safe_dump({"version": 1, "reviewed": existing}, sort_keys=False,
                         width=100),
        encoding="utf-8")
    return path


def write_review_queue(roots: Roots, report: AuditReport) -> Path | None:
    """Persist findings for a human, in the private repository.

    Written as JSON rather than only printed because a cron run's stdout is
    usually discarded, and an audit whose findings vanish with the log is an audit
    nobody performs.
    """
    if not report.findings:
        return None
    path = roots.data / "review-queue.json"
    payload = {
        "generated-by": "pf audit",
        "summary": report.summary(),
        "findings": [f.as_dict() for f in report.findings],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path
