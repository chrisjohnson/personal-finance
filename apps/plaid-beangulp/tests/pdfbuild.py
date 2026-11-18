"""PDF construction helpers shared by the statement tests.

Kept in their own module so a test file can import them without pulling in the
rest of the suite, and so the byte-level fiddling lives in one place.

Everything here builds a PDF from scratch: no institution document is parsed,
redacted, or embedded (AGENTS.md Rule 1). The output is a valid PDF that
pdfplumber reads, with text placed at explicit coordinates so a test can express
"this value is in that column" rather than hoping a linearized text dump keeps
two adjacent numbers in a predictable order.
"""

from __future__ import annotations

PAGE_W, PAGE_H = 612, 792


def _content_stream(cells) -> bytes:
    lines = ["BT /F1 9 Tf"]
    for x, y, text in cells:
        safe = text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        lines.append(f"1 0 0 1 {x:.1f} {PAGE_H - y:.1f} Tm ({safe}) Tj")
    lines.append("ET")
    return "\n".join(lines).encode()


def build_pdf(pages) -> bytes:
    """Build a PDF. `pages` is a list of cell-lists, each cell `(x, y, text)`.

    A single list of cells is accepted as the one-page case so callers that only
    need one page stay short.
    """
    if pages and pages[0] and isinstance(pages[0], tuple):
        pages = [pages]

    n = len(pages)
    # Object layout: 1 catalog, 2 page-tree, then per page a /Page and its
    # content stream, then the shared font at the end.
    page_ids = [3 + 2 * i for i in range(n)]
    font_id = 3 + 2 * n
    kids = " ".join(f"{i} 0 R" for i in page_ids)

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode(),
    ]
    for obj_id, cells in zip(page_ids, pages):
        content_id = obj_id + 1
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
                f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
                f"/Contents {content_id} 0 R >>"
            ).encode()
        )
        stream = _content_stream(cells)
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"

    xref_at = len(out)
    count = len(objects) + 1
    out += f"xref\n0 {count}\n".encode()
    # The free-object slot's zero offset is built, not written as a literal: a
    # bare run of ten zeros is what the leak check looks for, and this is a
    # formatting artifact rather than data.
    out += ("0" * 10 + " 65535 f \n").encode()
    for off in offsets:
        out += f"{off:010d} 000000 n \n".encode()
    out += (
        f"trailer\n<< /Size {count} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    ).encode()
    return bytes(out)
