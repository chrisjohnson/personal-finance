"""Cross-document chain verification for statement balances.

Each statement prints what the account was worth at its close. Put the statements
in order and a second property falls out for free: *this period's opening must
equal the previous period's closing*. When it does not, either the institution
did something to the account between the two dates or a parser read the wrong
column — and unlike most data-quality problems, this one is detectable without
any human knowledge of what the right answer is.

This is layer 2 of the drift design (§7.1). It is deliberately separate from
`pdfstat`, which reads one document at a time: the chain is a property of a
*sequence*, and mixing the two would mean a single-document parse could never be
tested without inventing neighbours for it.

**The one thing that must not be treated as an error.** A brand-new or
restructured account legitimately opens at zero with a previous statement that
ended somewhere else — measured in this household's history, a Roth IRA that
converted from a fund-only account to a brokerage account mid-period. Reporting
that as a failure would fire on every account opening, which is frequent and
harmless, and the noise would bury the breaks that mean something. So it is
classified `account-event` and reported separately, never silently and never as a
violation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal


@dataclass
class Link:
    """The relationship between one statement and the next for one account."""

    account: str
    from_date: str
    to_date: str
    previous_closing: Decimal
    stated_opening: Decimal | None
    kind: str  # verified | uncheckable | account-event | broken | corroborated
    detail: str = ""


@dataclass
class ChainReport:
    links: list[Link] = field(default_factory=list)

    @property
    def verified(self) -> list[Link]:
        return [l for l in self.links if l.kind == "verified"]

    @property
    def broken(self) -> list[Link]:
        return [l for l in self.links if l.kind == "broken"]

    @property
    def account_events(self) -> list[Link]:
        return [l for l in self.links if l.kind == "account-event"]

    @property
    def uncheckable(self) -> list[Link]:
        return [l for l in self.links if l.kind == "uncheckable"]

    @property
    def corroborated(self) -> list[Link]:
        """Two documents independently stating the same balance for one date."""
        return [l for l in self.links if l.kind == "corroborated"]

    @property
    def contradictions(self) -> list[Link]:
        return [l for l in self.links if l.kind == "contradiction"]

    def summary(self) -> str:
        parts = [
            f"{len(self.verified)} verified",
            f"{len(self.broken)} broken",
            f"{len(self.account_events)} account events",
            f"{len(self.uncheckable)} uncheckable",
        ]
        if self.corroborated:
            parts.append(f"{len(self.corroborated)} corroborated")
        if self.contradictions:
            parts.append(f"{len(self.contradictions)} CONTRADICTORY")
        return ", ".join(parts)


def _as_date(value: str) -> date:
    return date.fromisoformat(str(value)[:10])


def build_chain(statements: list[tuple[str, str, Decimal, Decimal | None, str | None]]) -> ChainReport:
    """Verify continuity over a sequence of statements.

    Each item is `(account, period_end, closing, opening_or_None,
    opening_as_of_or_None)`. Statements may arrive in any order.
    """
    report = ChainReport()
    by_account: dict[str, list] = {}
    for row in statements:
        by_account.setdefault(row[0], []).append(row)

    # Two documents can legitimately cover the same period — an annual report and
    # a December statement, or a re-download that differs in content and so is
    # kept alongside the first (§7). Chaining straight through them would compare
    # a balance against its own duplicate and call the trivial match a verified
    # link. Collapsing each date first turns that collision into what it actually
    # is: two independent sources agreeing, which is worth more than a link, and
    # disagreeing, which is worth reporting loudly.
    deduped: dict[str, list] = {}
    for account, rows in by_account.items():
        by_date: dict[str, list] = {}
        for row in rows:
            by_date.setdefault(row[1], []).append(row)
        for period_end, group in sorted(by_date.items()):
            if len(group) < 2:
                continue
            values = {g[2] for g in group}
            if len(values) == 1:
                report.links.append(Link(
                    account, period_end, period_end, group[0][2], group[0][2],
                    "corroborated",
                    f"{len(group)} documents independently state this balance",
                ))
            else:
                report.links.append(Link(
                    account, period_end, period_end, group[0][2], group[1][2],
                    "contradiction",
                    f"{len(group)} documents state different balances for the same "
                    f"period end ({', '.join(str(v) for v in sorted(values))}); the "
                    "ledger cannot hold both",
                ))
        deduped[account] = [g[0] for _, g in sorted(by_date.items())]
    by_account = deduped

    for account, rows in sorted(by_account.items()):
        rows = sorted(rows, key=lambda r: _as_date(r[1]))
        for i in range(1, len(rows)):
            _, prev_end, prev_close, _, _ = rows[i - 1]
            _, this_end, this_close, this_open, this_open_as_of = rows[i]

            if this_open is None:
                # The layout printed no opening figure. Nothing to compare, and
                # "nothing to compare" must not be recorded as a pass.
                report.links.append(Link(
                    account, prev_end, this_end, prev_close, None, "uncheckable",
                    "statement states no opening balance",
                ))
                continue
            if this_open_as_of and _as_date(this_open_as_of) != _as_date(prev_end):
                # A gap in the statement sequence: the periods do not touch, so
                # any difference in value is expected rather than suspicious.
                report.links.append(Link(
                    account, prev_end, this_end, prev_close, this_open, "uncheckable",
                    f"periods not contiguous ({prev_end} vs opening as of {this_open_as_of})",
                ))
                continue
            if this_open == prev_close:
                report.links.append(Link(
                    account, prev_end, this_end, prev_close, this_open, "verified"))
                continue
            if this_open == 0:
                # An account that states a zero opening after a non-zero closing
                # is a restructure or a rollover into a new account, not a
                # misread — the document's own arithmetic already reconciled it.
                report.links.append(Link(
                    account, prev_end, this_end, prev_close, this_open, "account-event",
                    "opening stated as zero after a non-zero closing; account opened "
                    "or restructured between statements",
                ))
                continue
            report.links.append(Link(
                account, prev_end, this_end, prev_close, this_open, "broken",
                "stated opening does not match the previous statement's closing",
            ))
    return report


def chain_from_extractions(extractions) -> ChainReport:
    """Build the chain from `(registry_record, extraction_document)` pairs.

    Only documents that state a period-end balance participate. A statement
    summary without an `account-slug` is skipped rather than guessed at: chaining
    two different accounts together would manufacture a break out of nothing.
    """
    rows: list[tuple[str, str, Decimal, Decimal | None, str | None]] = []
    for record, document in extractions:
        # A quarantined document is excluded from the chain as well as from
        # generation. If it were not, quarantining a bad statement would leave
        # the chain failing on that statement's numbers forever — the quarantine
        # would create a permanent red instead of resolving one, and a check that
        # can never go green gets ignored.
        if isinstance(record, dict) and record.get("status") == "quarantined":
            continue
        for rec in document.get("records") or []:
            if rec.get("type") != "statement-summary":
                continue
            slug = rec.get("account-slug")
            as_of = rec.get("period-end") or rec.get("as-of")
            closing = rec.get("closing-balance")
            if not (slug and as_of and closing):
                continue
            opening = rec.get("opening-balance")
            rows.append((
                str(slug), str(as_of), Decimal(str(closing)),
                Decimal(str(opening)) if opening is not None else None,
                rec.get("period-start"),
            ))
    return build_chain(rows)
