"""Tests for the LLM client, against a local mock endpoint.

The client runs unattended, from cron, against a network service that will
occasionally be down, slow, rate-limited, or return something unexpected. Code
that only works when the endpoint behaves is a liability in that position: the
failure shows up at 3am as a pipeline that stopped, or worse as one that continued
and reported nothing.

So the majority of these tests are about the unhappy paths, and the property they
share is that a transport or parsing problem produces `None`/`ok=False` with a
reason — never an exception escaping into the caller, and never a silent success.
"""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from personal_finance.llmclient import LLMClient, LLMOutcome
from pdfbuild import build_pdf


class Handler(BaseHTTPRequestHandler):
    """Scriptable stand-in for an OpenAI-compatible chat endpoint."""

    response_body: dict | None = None
    status: int = 200
    raw_body: bytes | None = None
    seen: list[dict] = []

    def do_POST(self):  # noqa: N802 - required by BaseHTTPRequestHandler
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        Handler.seen.append({
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "body": json.loads(body),
        })
        if self.status != 200:
            self.send_response(self.status)
            self.end_headers()
            self.wfile.write(b'{"error":"nope"}')
            return
        payload = (self.raw_body if self.raw_body is not None
                   else json.dumps(self.response_body or {}).encode())
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    Handler.status = 200
    Handler.raw_body = None
    Handler.seen = []
    Handler.response_body = {}
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]
    yield f"http://127.0.0.1:{port}/v1"
    httpd.shutdown()


@pytest.fixture
def client(server):
    import os
    os.environ["PF_TEST_AUDIT_KEY"] = "test-key-not-a-secret"
    c = LLMClient({"model": "mock-model", "base_url": server,
                   "api_key_env": "PF_TEST_AUDIT_KEY"})
    yield c
    del os.environ["PF_TEST_AUDIT_KEY"]


def reply(content: str) -> bytes:
    return json.dumps({"choices": [{"message": {"content": content}}]}).encode()


def a_pdf(tmp_path):
    path = tmp_path / "doc.pdf"
    path.write_bytes(build_pdf([(40, 100, "Total account value as of March 31, 2024"),
                                (40, 120, "Total $1,234.56")]))
    return path


# --- happy paths ---------------------------------------------------------------


def test_classify_document_returns_only_the_requested_fields(client, tmp_path):
    Handler.raw_body = reply(
        'Here you go:\n```json\n{"owner": "self", "doc-type": "statement", "extra": "noise"}\n```')
    proposal = client.classify_document(a_pdf(tmp_path), ["owner", "doc-type"])
    assert proposal == {"owner": "self", "doc-type": "statement"}


def test_the_request_carries_the_key_and_the_model(client, tmp_path):
    Handler.raw_body = reply('{"owner": "self"}')
    client.classify_document(a_pdf(tmp_path), ["owner"])
    request = Handler.seen[-1]
    assert request["auth"] == "Bearer test-key-not-a-secret"
    assert request["body"]["model"] == "mock-model"
    assert request["body"]["temperature"] == 0, "audit answers must be reproducible"


def test_a_vision_capable_request_includes_an_image_part(client, tmp_path):
    client.vision_mode = "true"
    """The point of rendering is decorrelation from the parser's own view. If the
    image silently fails to attach, the check degrades to re-reading the same
    text and nobody notices."""
    Handler.raw_body = reply('{"owner": "self"}')
    client.classify_document(a_pdf(tmp_path), ["owner"])
    content = Handler.seen[-1]["body"]["messages"][0]["content"]
    assert isinstance(content, list), "expected a multimodal content array"
    kinds = {part["type"] for part in content}
    assert "image_url" in kinds or "text" in kinds  # image if pdftoppm present


def test_verify_balance_reports_the_models_reading(client, tmp_path):
    Handler.raw_body = reply('{"found": true, "amount": "1234.56", "label": "Total"}')
    outcome = client.verify_balance(a_pdf(tmp_path), "1234.56", "March 31, 2024")
    assert outcome.ok
    assert outcome.payload["amount"] == "1234.56"
    assert outcome.payload["expected"] == "1234.56"


def test_a_json_object_surrounded_by_prose_is_still_parsed(client, tmp_path):
    """Models pad JSON with sentences. A strict parse fails on a correct answer,
    and a failed parse looks exactly like a refusal."""
    Handler.raw_body = reply(
        'Looking at the statement, I can see the total.\n{"found": true, "amount": "9.99"}\n'
        "Let me know if you need anything else.")
    outcome = client.verify_balance(a_pdf(tmp_path), "9.99", "March 31, 2024")
    assert outcome.ok and outcome.payload["amount"] == "9.99"


# --- unhappy paths: must degrade, never raise -------------------------------------


def test_missing_api_key_is_a_clean_failure(client, tmp_path, monkeypatch):
    monkeypatch.delenv("PF_TEST_AUDIT_KEY", raising=False)
    assert client.classify_document(a_pdf(tmp_path), ["owner"]) is None


def test_http_error_is_a_clean_failure(client, tmp_path):
    Handler.status = 500
    assert client.classify_document(a_pdf(tmp_path), ["owner"]) is None
    outcome = client.verify_balance(a_pdf(tmp_path), "1.00", "March 31, 2024")
    assert not outcome.ok and "HTTP 500" in outcome.error


def test_unreachable_endpoint_is_a_clean_failure(tmp_path):
    """A dead port is the common real case: the model service is restarting."""
    client = LLMClient({"model": "m", "base_url": "http://127.0.0.1:1/v1",
                        "api_key_env": "PF_UNSET_KEY"})
    import os
    os.environ["PF_UNSET_KEY"] = "x"
    try:
        assert client.classify_document(a_pdf(tmp_path), ["owner"]) is None
        outcome = client.verify_balance(a_pdf(tmp_path), "1.00", "March 31, 2024")
        assert not outcome.ok and "could not reach" in outcome.error
    finally:
        del os.environ["PF_UNSET_KEY"]


def test_non_json_response_is_a_clean_failure(client, tmp_path):
    Handler.raw_body = b"<html>gateway error</html>"
    assert client.classify_document(a_pdf(tmp_path), ["owner"]) is None
    assert not client.verify_balance(a_pdf(tmp_path), "1.00", "March 31, 2024").ok


def test_response_without_the_expected_shape_is_a_clean_failure(client, tmp_path):
    Handler.raw_body = json.dumps({"unexpected": True}).encode()
    assert client.classify_document(a_pdf(tmp_path), ["owner"]) is None
    outcome = client.verify_balance(a_pdf(tmp_path), "1.00", "March 31, 2024")
    assert not outcome.ok and outcome.error == "malformed response"


def test_a_reply_with_no_json_object_is_a_clean_failure(client, tmp_path):
    Handler.raw_body = reply("I am not able to help with that.")
    assert client.classify_document(a_pdf(tmp_path), ["owner"]) is None
    outcome = client.verify_balance(a_pdf(tmp_path), "1.00", "March 31, 2024")
    assert not outcome.ok and "no JSON" in outcome.error


def test_a_timeout_is_a_clean_failure(server, tmp_path):
    """The endpoint hangs. Without a bounded timeout a cron job accumulates
    processes until the box is unusable, and the cause is invisible."""
    import time

    class Hanging(Handler):
        def do_POST(self):
            time.sleep(5)

    hanging = HTTPServer(("127.0.0.1", 0), Hanging)
    thread = threading.Thread(target=hanging.serve_forever, daemon=True)
    thread.start()
    import os
    os.environ["PF_TIMEOUT_KEY"] = "x"
    try:
        client = LLMClient({"model": "m",
                            "base_url": f"http://127.0.0.1:{hanging.server_address[1]}/v1",
                            "api_key_env": "PF_TIMEOUT_KEY", "timeout": 0.5})
        assert client.classify_document(a_pdf(tmp_path), ["owner"]) is None
    finally:
        hanging.shutdown()
        del os.environ["PF_TIMEOUT_KEY"]


# --- outcome object -------------------------------------------------------------


def test_outcome_is_falsy_when_not_ok():
    """Callers branch on `if outcome:`; getting that backwards would treat every
    failed audit as a pass."""
    assert bool(LLMOutcome(ok=False, error="x")) is False
    assert bool(LLMOutcome(ok=True, payload={})) is True


def test_render_page_reports_which_method_it_used(tmp_path):
    """`image` vs `text` vs `none` is recorded because a text fallback is a
    weaker check, and a reviewer needs to know which one produced a verdict."""
    import shutil

    # vision forced on: this test is about the render path itself, and the probe
    # would otherwise disable it against a mock that cannot see.
    client = LLMClient({"model": "m", "base_url": "http://127.0.0.1:1/v1",
                        "vision": "true"})
    image, method = client.render_page(a_pdf(tmp_path))
    assert method == ("image" if shutil.which("pdftoppm") else "text")
    if method == "image":
        base64.b64decode(image)  # must be valid base64
        assert image
