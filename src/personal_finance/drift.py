"""Format-drift monitoring (§7.1 layer 3).

The premise: an institution changing its documents is not detectable by looking
at the documents for something familiar, because a layout change that produces a
*plausible wrong number* leaves no structural trace. Two fingerprint schemes were
tried against six years of real statements and both failed — one because content
varies every month, one because the "structural" labels varied with account
activity rather than layout.

So this module watches **outcomes instead of appearance.** Every extraction
already records whether it produced a parsed summary or a refusal with a reason.
A format change shows up as a cluster of refusals at the recent end of a source's
history, which is detectable without knowing anything about what the new layout
looks like — and the alarm fires on the first affected document rather than the
hundredth.

It is deliberately read-only. It computes a verdict from what is already on disk;
it does not store a history, because a second mutable record of the same facts is
a second thing that can be wrong and can drift out of agreement with the first.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .bootstrap import Roots


@dataclass
class SourceHealth:
    """Extraction outcomes for one institution's statement documents."""

    institution: str
    total: int = 0
    parsed: int = 0
    refused: int = 0
    #: Documents refused, newest first, with the recorded reason.
    recent_refusals: list[tuple[str, str]] = field(default_factory=list)
    #: Documents whose own arithmetic checked out, and documents that parsed
    #: cleanly but carry nothing to check against. A layout can lose its activity
    #: block without ever failing to parse — which is precisely what happened to
    #: the most recent statements in this household's history — so a monitor that
    #: watches only parse success reports perfect health while verifiability
    #: quietly goes to zero.
    verified: int = 0
    unverifiable: int = 0
    #: (date, self-verified?) for every parsed document, newest last. Kept as
    #: pairs rather than two counts because the question that matters is recency:
    #: a source at 70% overall coverage whose last year is 0% is drifting, and an
    #: aggregate number cannot see that at all.
    verification_by_date: list[tuple[str, bool]] = field(default_factory=list)
    #: Dates of documents that parsed, newest last. Compared against the newest
    #: refusal to decide whether the *latest* thing this source sent is unreadable.
    parsed_dates: list[str] = field(default_factory=list)
    #: True when the newest document from this source failed to parse while
    #: earlier ones succeeded. That is the shape of "they just changed the format".
    newest_is_refused: bool = False
    #: Formats seen, so a silent switch of layout is visible even when both old
    #: and new parse.
    formats: list[str] = field(default_factory=list)

    @property
    def hit_rate(self) -> float:
        return self.parsed / self.total if self.total else 0.0

    @property
    def verification_coverage(self) -> float:
        """Share of parsed documents that could check their own figures."""
        return self.verified / self.parsed if self.parsed else 0.0


def survey(roots: Roots) -> list[SourceHealth]:
    """Group every statement extraction by institution and classify its outcome.

    A `raw-payload` record whose reason mentions a statement PDF is a refusal;
    anything else is a parse. The classification reads what the extractor already
    wrote rather than re-parsing, so the monitor cannot disagree with the thing it
    is monitoring about whether a document succeeded.
    """
    from .generate import load_extractions

    by_source: dict[str, SourceHealth] = {}
    for record, document in load_extractions(roots):
        if record.get("status") == "quarantined":
            continue
        institution = str(record.get("institution") or "unknown")
        health = by_source.setdefault(institution, SourceHealth(institution))

        date = str(record.get("period-end") or record.get("retrieved") or "")
        records = document.get("records") or []
        kinds = {r.get("type") for r in records}
        fmt = document.get("header", {}).get("source-format", "")

        if "statement-summary" in kinds:
            health.parsed += 1
            health.parsed_dates.append(date)
            if fmt and fmt not in health.formats:
                health.formats.append(fmt)
            for rec in records:
                if rec.get("type") != "statement-summary":
                    continue
                if str(rec.get("self-verification", "")).startswith("verified"):
                    health.verified += 1
                    health.verification_by_date.append((date, True))
                elif rec.get("opening-balance") is None:
                    health.verification_by_date.append((date, False))
                    # Neither self-verification nor a chain anchor: the figure
                    # was transcribed and nothing about it can be checked.
                    health.unverifiable += 1
        elif any(r.get("type") == "raw-payload" and "statement PDF" in str(r.get("reason", ""))
                 for r in records):
            health.refused += 1
            reason = next((str(r.get("reason", "")) for r in records
                           if r.get("type") == "raw-payload"), "")
            health.recent_refusals.append((date, reason[:160]))
        else:
            # Not a statement at all — a pay stub, a tax form, an API payload.
            # Counting it would dilute the rate with documents that were never
            # meant to produce a balance.
            continue

    for health in by_source.values():
        health.total = health.parsed + health.refused
        health.recent_refusals.sort(key=lambda x: x[0], reverse=True)
        # The alarm is comparative, not absolute: a refusal only means "the
        # format changed" if it is *newer* than the last document that parsed.
        # An old failure — a file that arrived before the parser existed — is
        # history, and reporting it on every run is how a monitor gets muted.
        newest_refusal = health.recent_refusals[0][0] if health.recent_refusals else ""
        newest_parse = max(health.parsed_dates) if health.parsed_dates else ""
        health.newest_is_refused = bool(newest_refusal) and newest_refusal > newest_parse
    return sorted(by_source.values(), key=lambda h: h.institution)


def check_drift(roots: Roots) -> list[str]:
    """Human-readable alarms. Empty means nothing looks like a format change.

    Only the *newest* refusal is an alarm. Older ones are history — a document
    that arrived before a parser existed, or one genuinely unreadable file — and
    reporting those on every run is how a monitor gets muted.
    """
    alarms: list[str] = []
    for health in survey(roots):
        if health.newest_is_refused:
            date, reason = health.recent_refusals[0] if health.recent_refusals else ("?", "")
            alarms.append(
                f"{health.institution}: the most recent statement ({date}) could not be "
                f"parsed while {health.parsed} earlier ones did — this is the shape of a "
                f"format change. {reason}"
            )
    for health in survey(roots):
        health.verification_by_date.sort(key=lambda x: x[0])
        recent = health.verification_by_date[-12:]
        historical = health.verification_by_date[:-12]
        if (len(recent) >= 4 and not any(v for _, v in recent)
                and historical and any(v for _, v in historical)):
            alarms.append(
                f"{health.institution}: the last {len(recent)} statements verify "
                "themselves none of the time, while earlier ones did. The layout "
                "changed in a way that removed the check without breaking the parse."
            )

    # Coverage collapse: parse everything, verify nothing. Reported on the newest
    # documents specifically, because a source that was always unverifiable is a
    # known limitation, while one that *became* unverifiable is an event.
    for health in survey(roots):
        if health.parsed >= 3 and health.verified == 0:
            alarms.append(
                f"{health.institution}: {health.parsed} statements parsed but NONE could "
                "check their own figures. Either the layout lost its activity block or the "
                "parser is reading a document it does not understand."
            )
        elif health.parsed >= 5 and health.verification_coverage < 0.5:
            alarms.append(
                f"{health.institution}: only {health.verified} of {health.parsed} "
                f"statements ({health.verification_coverage:.0%}) could verify themselves; "
                f"{health.unverifiable} can be checked by no means at all."
            )
        if len(health.formats) > 1:
            alarms.append(
                f"{health.institution}: statements are being parsed by {len(health.formats)} "
                f"different formats ({', '.join(health.formats)}). Not necessarily wrong, "
                "but worth confirming the switch was the institution's and not a regression."
            )
    return alarms
