#!/usr/bin/env python3
"""Independently re-read printed totals and compare them to the parser's answer.

Self-consistency is not correctness. Every check in the pipeline so far asks the
document to agree with *itself* — the activity block sums to the printed ending,
this month's opening matches last month's closing. A parser that reads the wrong
column passes all of those, because it reads the wrong column consistently and
the wrong column often does add up.

So this script derives the printed total by a deliberately different route: a
plain regex over the linearized text stream, with no coordinates, no row
clustering, and no format classes. Different code path, same bytes. When the two
disagree, one of them is wrong, and the disagreement is worth a look. When they
agree across a large sample, the parser is doing something real rather than
merely something self-consistent.

**What this can and cannot catch.** It checks that a figure the parser claims is
actually printed near a total-shaped label on the page. That rules out a value
invented from arithmetic, a decimal shifted by a misread, or a total taken from a
different document — but it does *not* rule out reading the wrong column, because
the wrong column's number is also printed on the page. The check that catches a
wrong column is the arithmetic and holdings cross-check inside the parser, and the
sampled vision tier in `pf audit --llm`, which reads the figure from a rendered
image at its coordinates rather than from the text stream.

Read-only. Nothing is written anywhere. Amounts are printed only with
`--amounts`, and this file lives in the public repo, so run it against a corpus
and read the terminal rather than logging the values.

    scripts/verify-accuracy.py CORPUS_DIR [CORPUS_DIR...] [--amounts] [--show N]
"""

from __future__ import annotations

import argparse
import collections
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import pdfplumber  # noqa: E402

from personal_finance import pdfstat  # noqa: E402

#: Labels that introduce a total, each scanned as *label then nearby money* rather
#: than "label and money on one line". Two independent reasons, both found by
#: running the first version against the real corpus: Vanguard prints the figure
#: on the following line, and Fidelity's label is `Account Value:` with a colon
#: that no whole-word pattern matches. A checker that misses the layout it is
#: checking produces confident nonsense — the first run reported 72 disagreements
#: and the parser was right in every one.
MONEY = r"-?\$[\d,]+\.\d{2}"
LABELS = [
    r"Total account value as of\s+[A-Z][a-z]+ \d{1,2},? \d{4}",
    # Where Vanguard actually prints the figure. The anchor above names the date;
    # the number sits under `Statement overview`, which is how the first full-corpus
    # run came to report 58 disagreements on quarterly statements while the parser
    # was right every time — its value was on the page, just not near the label this
    # script knew about. Adding it turned those into agreements.
    r"Statement overview",
    r"Account Value\s*:",
    r"Total account value\s*:",
    r"Net contribution value\s*:",
    r"Portfolio value as of",
    r"Ending balance\s*:",
]
ANCHORS = [re.compile(p, re.I) for p in LABELS]
#: Characters after a label to accept as "nearby". 90 covered Fidelity's inline
#: `Account Value: $X` but missed Vanguard entirely: there the printed total sits
#: 523 characters after its label in the text stream, because the two are columns
#: side by side and linearization puts intervening text between them. Measured,
#: not guessed — see the coverage note below.
WINDOW = 600


def independent_candidates(text: str) -> set[Decimal]:
    """Every figure printed near a total-shaped label, by naive text scan.

    Deliberately coordinate-free: no row clustering, no column positions, no
    format classes — a completely different code path from the parser, so that
    agreement between them means something. A set, not a first match, because a
    consolidated statement prints one total per account plus sub-table figures
    sharing the same label shape.

    The honest question for a multi-account document is membership: is the figure
    the parser claims actually printed on the page? Not "does the page's first
    printed figure equal it".
    """
    found: set[Decimal] = set()
    for anchor in ANCHORS:
        for match in anchor.finditer(text):
            for token in re.finditer(MONEY, text[match.end(): match.end() + WINDOW]):
                try:
                    found.add(Decimal(token.group(0).replace("$", "").replace(",", "")))
                except InvalidOperation:
                    continue
    return found


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("roots", nargs="+", type=Path)
    ap.add_argument("--amounts", action="store_true")
    ap.add_argument("--show", type=int, default=12)
    ap.add_argument("--all", action="store_true", help="check every document")
    args = ap.parse_args()

    def money(value) -> str:
        return str(value) if args.amounts else ("<amount>" if value is not None else "-")

    verdicts = collections.Counter()
    disagreements: list[tuple[str, Decimal | None, Decimal | None, str]] = []
    per_format = collections.defaultdict(collections.Counter)
    checked = 0

    for root in args.roots:
        files = sorted(root.rglob("*.pdf"))
        if not args.all and len(files) > 60:
            # Stratified by name prefix so a sample still spans the accounts in a
            # mixed directory rather than the alphabetically-first one.
            by_key: dict[str, list[Path]] = {}
            for path in files:
                by_key.setdefault(path.stem.split("_")[-1], []).append(path)
            files = [v[i % len(v)]
                     for i, (_, v) in enumerate(sorted(by_key.items()))][:60]
        for path in files:
            try:
                raw_text = "\n".join(
                    (page.extract_text() or "") for page in pdfplumber.open(str(path)).pages)
            except Exception as exc:
                verdicts["unreadable"] += 1
                continue
            try:
                summaries = pdfstat.extract_summaries(path)
            except pdfstat.StatementFormatUnknown:
                verdicts["format-unknown"] += 1
                continue
            except Exception as exc:
                verdicts[f"parser-error:{type(exc).__name__}"] += 1
                continue
            if not summaries:
                verdicts["no-summary"] += 1
                continue
            checked += 1
            fmt = summaries[0].format_name
            candidates = independent_candidates(raw_text)
            if not candidates:
                # Not a failure and not a pass: this method simply has nothing to
                # say about the document. Reporting it as either would be a lie.
                verdicts["no-total-shaped-label-found"] += 1
                continue
            for summary in summaries:
                stated = summary.account_total
                if stated in candidates:
                    verdicts["agree"] += 1
                    per_format[fmt]["agree"] += 1
                elif any(abs(stated - c) <= Decimal("0.01") for c in candidates):
                    verdicts["agree-within-a-penny"] += 1
                    per_format[fmt]["agree"] += 1
                else:
                    verdicts["DISAGREE"] += 1
                    per_format[fmt]["disagree"] += 1
                    disagreements.append((path.name, stated, None, fmt))

    print(f"\nindependent re-read of {checked} documents\n")
    for kind, count in verdicts.most_common():
        print(f"  {kind:40s} {count:5d}")
    print("\nby format:")
    for fmt, counts in sorted(per_format.items()):
        total = sum(counts.values())
        rate = counts["agree"] / total if total else 0
        print(f"  {fmt:34s} {counts['agree']:4d}/{total:<4d} agree ({rate:.0%})"
              f"{'  <-- DISAGREEMENTS' if counts['disagree'] else ''}")
    if disagreements:
        print(f"\ndisagreements (first {args.show} of {len(disagreements)}):")
        for name, stated, _naive, fmt in disagreements[:args.show]:
            print(f"  {name[:56]:56s} parser={money(stated):>12} "
                  f"printed-nowhere  [{fmt}]")
        return 1
    print("\nno disagreements: the parser and an independent naive scan agree "
          "everywhere they both found a total")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
