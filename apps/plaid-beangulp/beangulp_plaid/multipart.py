"""A minimal multipart/form-data parser (stdlib only).

Python 3.13 removed the ``cgi`` module, and this app takes no dependencies:
file uploads from the Import tab arrive as multipart bodies and are parsed
here, byte-exactly. The parser is intentionally strict about the parts it
understands (text fields + binary files) and raises on anything else — an
upload that cannot be parsed is a loud error, never a half-import.
"""

from __future__ import annotations


class MultipartError(ValueError):
    """The body is not a parseable multipart/form-data message."""


def _boundary(content_type: str) -> str:
    for part in (content_type or "").split(";"):
        part = part.strip()
        if part.lower().startswith("boundary="):
            b = part[len("boundary="):].strip()
            if len(b) >= 2 and b[0] == b[-1] and b[0] in "\"'":
                b = b[1:-1]
            if not b:
                raise MultipartError("empty multipart boundary")
            return b
    raise MultipartError("no multipart boundary in Content-Type")


def _part_headers(block: bytes) -> tuple[dict[str, str], int]:
    """(lower-cased header dict, offset of the body start) for one part.

    Headers end at the first blank line (CRLF-CRLF)."""
    end = block.find(b"\r\n\r\n")
    if end < 0:
        raise MultipartError("part has no header/body separator")
    headers: dict[str, str] = {}
    for line in block[:end].decode("utf-8", "replace").split("\r\n"):
        if ":" in line:
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
    return headers, end + 4


def parse_multipart(body: bytes, content_type: str) -> tuple[dict[str, str], list[dict]]:
    """Parse a multipart/form-data body.

    Returns ``(fields, files)`` where ``fields`` maps field name -> text
    value and ``files`` is a list of ``{"name", "filename", "data"}`` in
    body order (a file field may carry several files under one name).
    """
    boundary = _boundary(content_type)
    delim = ("--" + boundary).encode()
    if not body.startswith(delim):
        raise MultipartError("body does not start with the boundary")
    fields: dict[str, str] = {}
    files: list[dict] = []
    # split on the boundary; the first fragment is empty (before the first
    # delimiter) and the last is the closing "--" trailer
    chunks = body.split(delim)
    for chunk in chunks[1:]:
        if chunk in (b"--\r\n", b"--", b"\r\n"):
            break  # closing boundary (with/without trailing CRLF)
        # each part is CRLF-prefixed after the delimiter
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        elif not chunk:
            continue
        headers, start = _part_headers(chunk)
        disp = headers.get("content-disposition", "")
        if "form-data" not in disp:
            raise MultipartError(f"part is not form-data: {disp!r}")
        attrs = _attrs(disp)
        name = attrs.get("name")
        if not name:
            raise MultipartError("part has no name attribute")
        data = chunk[start:]
        if data.endswith(b"\r\n"):
            data = data[:-2]
        if "filename" in attrs:
            files.append({"name": name, "filename": attrs["filename"],
                          "data": data})
        else:
            fields[name] = data.decode("utf-8")
    return fields, files


def _attrs(disposition: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for piece in disposition.split(";")[1:]:
        piece = piece.strip()
        if not piece:
            continue
        k, _, v = piece.partition("=")
        if not _:
            continue
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip().lower()] = v
    return out
