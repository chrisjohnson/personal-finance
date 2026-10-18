"""Print every line mentioning a fund across all pages of one statement."""
import re

import pdfplumber

path = "data/raw/vanguard"
import glob

files = glob.glob("data/raw/**/2024-11-30_statement_d-2a2a4fb7bc5470ef.pdf", recursive=True)
if not files:
    raise SystemExit("not found")
with pdfplumber.open(files[0]) as pdf:
    print("pages:", len(pdf.pages))
    for i, page in enumerate(pdf.pages):
        text = page.extract_text() or ""
        hits = [ln for ln in text.splitlines()
                if re.search(r"(?i)vanguard|total bond|total world|treasury", ln)
                and re.search(r"\$[\d,]+\.\d{2}", ln)]
        if hits:
            print(f"--- page {i+1} ---")
            for ln in hits[:12]:
                print("   ", repr(ln[:118]))
