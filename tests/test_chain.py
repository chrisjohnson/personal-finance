"""Tests for cross-document balance continuity (§7.1 layer 2)."""

from __future__ import annotations

from decimal import Decimal

from personal_finance.chain import build_chain, chain_from_extractions


def stmt(acct, end, close, opening=None, opening_as_of=None):
    """Extraction records store comma-free decimal text; mirror that here."""
    dec = lambda v: Decimal(str(v).replace(",", "")) if v is not None else None
    return (acct, end, dec(close), dec(opening), opening_as_of)


def test_a_contiguous_sequence_verifies():
    rows = [
        stmt("a", "2024-01-31", "100.00"),
        stmt("a", "2024-02-29", "150.00", "100.00", "2024-01-31"),
        stmt("a", "2024-03-31", "175.00", "150.00", "2024-02-29"),
    ]
    report = build_chain(rows)
    assert len(report.verified) == 2
    assert report.broken == []


def test_order_of_arrival_does_not_matter():
    rows = [
        stmt("a", "2024-03-31", "175.00", "150.00", "2024-02-29"),
        stmt("a", "2024-01-31", "100.00"),
        stmt("a", "2024-02-29", "150.00", "100.00", "2024-01-31"),
    ]
    assert len(build_chain(rows).verified) == 2


def test_a_mismatch_is_broken():
    """The case the check exists for: the numbers do not line up and the
    documents are otherwise contiguous, so something is wrong."""
    rows = [
        stmt("a", "2024-01-31", "100.00"),
        stmt("a", "2024-02-29", "150.00", "999.00", "2024-01-31"),
    ]
    report = build_chain(rows)
    assert len(report.broken) == 1
    assert report.broken[0].from_date == "2024-01-31"


def test_a_zero_opening_is_an_account_event_not_a_violation():
    """Measured behaviour: a Roth IRA that converted from a fund account to a
    brokerage account legitimately states a zero opening after a non-zero
    closing. Calling that an error would fire on every account opening."""
    rows = [
        stmt("roth", "2023-03-31", "110,233.79"),
        stmt("roth", "2023-06-30", "118,024.58", "0.00", "2023-03-31"),
    ]
    report = build_chain(rows)
    assert report.broken == []
    assert len(report.account_events) == 1


def test_a_statement_with_no_opening_is_uncheckable_not_verified():
    """The older layout prints no opening figure. Recording that as a pass would
    make the check look healthier than the data is."""
    rows = [
        stmt("a", "2024-01-31", "100.00"),
        stmt("a", "2024-02-29", "150.00"),
    ]
    report = build_chain(rows)
    assert len(report.uncheckable) == 1
    assert report.verified == []


def test_non_contiguous_periods_are_uncheckable():
    """A gap in the statement sequence means any difference is expected, so
    calling it broken would be the check lying about its own evidence."""
    rows = [
        stmt("a", "2024-01-31", "100.00"),
        stmt("a", "2024-06-30", "150.00", "120.00", "2024-05-31"),
    ]
    report = build_chain(rows)
    assert len(report.uncheckable) == 1
    assert "not contiguous" in report.uncheckable[0].detail


def test_accounts_are_chained_separately():
    """Interleaving two accounts must not manufacture breaks at their boundaries."""
    rows = [
        stmt("a", "2024-01-31", "100.00"),
        stmt("b", "2024-01-31", "500.00"),
        stmt("a", "2024-02-29", "150.00", "100.00", "2024-01-31"),
        stmt("b", "2024-02-29", "450.00", "500.00", "2024-01-31"),
    ]
    report = build_chain(rows)
    assert len(report.verified) == 2
    assert report.broken == []


def test_summary_counts_every_link_once():
    rows = [
        stmt("a", "2024-01-31", "100.00"),
        stmt("a", "2024-02-29", "150.00", "100.00", "2024-01-31"),
        stmt("a", "2024-03-31", "175.00", "999.00", "2024-02-29"),
    ]
    report = build_chain(rows)
    assert len(report.links) == 2
    assert "1 verified, 1 broken, 0 account events, 0 uncheckable" == report.summary()


def test_chain_from_extractions_reads_only_statement_summaries():
    """The wiring under test: extraction documents in, chain out. Records without
    an account-slug are skipped rather than guessed at, because chaining two
    accounts together would invent a break out of nothing."""
    extractions = [
        ({}, {"header": {"doc-id": "d-1"}, "records": [{
            "type": "statement-summary", "account-slug": "a",
            "period-end": "2024-01-31", "closing-balance": "100.00",
        }]}),
        ({}, {"header": {"doc-id": "d-2"}, "records": [{
            "type": "statement-summary", "account-slug": "a",
            "period-end": "2024-02-29", "period-start": "2024-01-31",
            "closing-balance": "150.00", "opening-balance": "100.00",
        }]}),
        ({}, {"header": {"doc-id": "d-3"}, "records": [{
            "type": "transaction", "account-slug": "a", "amount": "5.00",
        }]}),
        ({}, {"header": {"doc-id": "d-4"}, "records": [{
            "type": "statement-summary", "period-end": "2024-03-31",
            "closing-balance": "999.00",  # no account-slug: skipped
        }]}),
    ]
    report = chain_from_extractions(extractions)
    assert len(report.verified) == 1
    assert len(report.links) == 1


def test_an_empty_corpus_chains_to_nothing():
    assert build_chain([]).links == []
    assert chain_from_extractions([]).links == []


# --- two documents covering the same period -----------------------------------------


def test_duplicate_period_ends_corroborate_instead_of_chaining():
    """An annual report and a December statement both end 2019-12-31. Chaining
    straight through them compares a balance against its own duplicate and calls
    the trivial match 'verified'. Collapsed first, agreement becomes evidence."""
    rows = [
        stmt("a", "2019-12-31", "100.00"),
        stmt("a", "2019-12-31", "100.00"),   # second document, same period end
        stmt("a", "2020-12-31", "150.00", "100.00", "2019-12-31"),
    ]
    report = build_chain(rows)
    assert len(report.corroborated) == 1
    assert report.contradictions == []
    # The real link is Dec 2019 -> Dec 2020, not Dec 2019 -> Dec 2019.
    assert len(report.verified) == 1
    assert report.verified[0].to_date == "2020-12-31"


def test_duplicate_period_ends_that_disagree_are_a_contradiction():
    """Two documents cannot both be right about one date. This is a violation,
    not a note: the ledger cannot hold both figures."""
    rows = [
        stmt("a", "2019-12-31", "100.00"),
        stmt("a", "2019-12-31", "250.00"),
    ]
    report = build_chain(rows)
    assert len(report.contradictions) == 1
    assert "cannot hold both" in report.contradictions[0].detail


def test_duplicates_are_collapsed_per_account_not_globally():
    """Two accounts each having a December statement is ordinary, not a
    duplicate — collapsing across accounts would erase real history."""
    rows = [
        stmt("a", "2019-12-31", "100.00"),
        stmt("b", "2019-12-31", "500.00"),
        stmt("a", "2020-12-31", "150.00", "100.00", "2019-12-31"),
        stmt("b", "2020-12-31", "450.00", "500.00", "2019-12-31"),
    ]
    report = build_chain(rows)
    assert report.corroborated == []
    assert len(report.verified) == 2


def test_summary_mentions_corroboration_only_when_it_happened():
    rows = [stmt("a", "2019-12-31", "100.00"), stmt("a", "2019-12-31", "100.00")]
    assert "1 corroborated" in build_chain(rows).summary()
    plain = build_chain([stmt("a", "2019-12-31", "100.00")])
    assert "corroborated" not in plain.summary()


def test_quarantined_documents_do_not_poison_the_chain():
    """Quarantine has to *resolve* the failure it is applied to.

    If a quarantined statement still participated in the chain, the invariant
    would keep failing on that statement's numbers forever, and a check that can
    never go green is a check that gets ignored. This is the property that makes
    automatic quarantine safe to run from cron.
    """
    good = {"doc-id": "d-1", "status": "active"}
    bad = {"doc-id": "d-2", "status": "quarantined"}
    doc = lambda did, end, close, opening=None, start=None: {"header": {"doc-id": did}, "records": [
        {"type": "statement-summary", "account-slug": "a", "period-end": end,
         "closing-balance": close,
         **({"opening-balance": opening} if opening else {}),
         **({"period-start": start} if start else {})}]}

    # d-2 states an impossible value for 2024-01-31 that breaks the link to Feb.
    extractions = [
        (good, doc("d-1", "2024-01-31", "1000.00")),
        (bad, doc("d-2", "2024-01-31", "9999.00")),
        (good, doc("d-3", "2024-02-29", "1100.00", "1000.00", "2024-01-31")),
    ]
    report = chain_from_extractions(extractions)
    assert report.contradictions == [], [l.detail for l in report.contradictions]
    assert report.broken == [], [l.detail for l in report.broken]
    assert len(report.verified) == 1
