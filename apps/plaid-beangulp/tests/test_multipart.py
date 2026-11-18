"""Multipart/form-data parser: fields, files (binary-exact), multiple
files per field, quoted filenames, and loud failure on malformed input."""

import unittest

from beangulp_plaid import multipart

BOUNDARY = "----testboundary42"
CT = f"multipart/form-data; boundary={BOUNDARY}"


def _body(parts: list[tuple[str, str | None, bytes]]) -> bytes:
    """Build a multipart body: parts of (field_name, filename|None, data)."""
    out = []
    for name, filename, data in parts:
        out.append(f"--{BOUNDARY}".encode())
        disp = f'form-data; name="{name}"'
        if filename is not None:
            disp += f'; filename="{filename}"'
        out.append(f"Content-Disposition: {disp}\r\n\r\n".encode() + data + b"\r\n")
    out.append(f"--{BOUNDARY}--\r\n".encode())
    return b"".join(out)


class MultipartTests(unittest.TestCase):
    def test_fields_and_one_file(self):
        body = _body([("env", None, b"production"),
                      ("source", None, b"credit-union"),
                      ("file", "export.csv", b"Date,Amount\n11/01/2026,5.00\n")])
        fields, files = multipart.parse_multipart(body, CT)
        self.assertEqual(fields, {"env": "production", "source": "credit-union"})
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["name"], "file")
        self.assertEqual(files[0]["filename"], "export.csv")
        self.assertEqual(files[0]["data"], b"Date,Amount\n11/01/2026,5.00\n")

    def test_multiple_files_same_field(self):
        body = _body([("files", "a.html", b"<html>a</html>"),
                      ("files", "b.html", b"<html>b</html>"),
                      ("kind", None, b"amazon-order-list")])
        fields, files = multipart.parse_multipart(body, CT)
        self.assertEqual(fields["kind"], "amazon-order-list")
        self.assertEqual([f["filename"] for f in files], ["a.html", "b.html"])
        self.assertEqual(files[1]["data"], b"<html>b</html>")

    def test_binary_data_survives_byte_exact(self):
        data = bytes(range(256)) * 10  # every byte value, incl. \r \n \x00
        body = _body([("files", "doc.pdf", data)])
        _, files = multipart.parse_multipart(body, CT)
        self.assertEqual(files[0]["data"], data)

    def test_filename_with_spaces(self):
        body = _body([("file", "my orders 2026.html", b"x")])
        _, files = multipart.parse_multipart(body, CT)
        self.assertEqual(files[0]["filename"], "my orders 2026.html")

    def test_missing_boundary_raises(self):
        with self.assertRaises(multipart.MultipartError):
            multipart.parse_multipart(b"whatever", "application/octet-stream")

    def test_body_not_starting_with_boundary_raises(self):
        with self.assertRaises(multipart.MultipartError):
            multipart.parse_multipart(b"hello\r\n", CT)

    def test_quoted_boundary(self):
        body = _body([("a", None, b"1")])
        fields, _ = multipart.parse_multipart(body,
                                              f'multipart/form-data; boundary="{BOUNDARY}"')
        self.assertEqual(fields["a"], "1")


if __name__ == "__main__":
    unittest.main()
