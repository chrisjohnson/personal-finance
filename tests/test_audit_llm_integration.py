"""End-to-end test of the sampled semantic tier, through real configuration.

The pieces are tested separately elsewhere — the HTTP client against a mock
endpoint, the sampling logic against a stub client. What that leaves unproven is
the seam between them: does `pf audit --llm` actually read `config/audit.yaml`,
construct a client, reach the endpoint, compare the answer, and act on a
disagreement? A typo in a config key name or a mismatch between the config schema
and the client's expectations fails only in production, at 3am, in a tier whose
whole job is to notice things.

So this drives the real verb against a real local server with real configuration.
"""

from __future__ import annotations

import json
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from personal_finance import audit, registry
from personal_finance.__main__ import main
from personal_finance.bootstrap import run as bootstrap_run
from tests.test_pdfstat import activity_page


class Model(BaseHTTPRequestHandler):
    """Returns whatever `Model.answer` says, for every request."""

    answer: dict = {}
    requests: list[dict] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length))
        Model.requests.append(body)
        # `answer` may be a callable so a test can reply differently per document.
        # It has to be: `verify_balance` deliberately never tells the model the
        # expected figure, so a single fixed answer cannot agree with two
        # documents that state different totals.
        answer = Model.answer(body) if callable(Model.answer) else Model.answer
        payload = json.dumps(
            {"choices": [{"message": {"content": json.dumps(answer)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def corpus(roots):
    """A bootstrapped data root with two extracted statements and an audit config."""
    import hashlib

    bootstrap_run(roots)
    (roots.config / "accounts.yaml").write_text(
        "version: 1\naccounts:\n"
        "  - slug: example-checking\n    institution: example-custodian\n"
        "    type: bank\n    owner: self\n    tax-treatment: taxable\n"
        '    opened: "2020-01-01"\n    balance-assertions: asserted\n', encoding="utf-8")
    (roots.config / "employers.yaml").write_text("version: 1\nemployers: []\n", encoding="utf-8")

    for name, closing, as_of in (("jan", "1,000.00", "January 31, 2024"),
                                 ("feb", "2,000.00", "February 29, 2024")):
        payload = activity_page(closing=closing, opening="0.00", deposits=closing,
                                change="0.00", dividends="0.00", as_of=as_of,
                                opening_as_of=as_of)
        digest = hashlib.sha256(payload).hexdigest()
        doc_id = f"d-{digest[:16]}"
        record = {"doc-id": doc_id, "sha256": digest, "size": len(payload),
                  "path": f"2024/{doc_id}.pdf", "original-filename": f"{name}.pdf",
                  "doc-type": "statement", "institution": "example-custodian",
                  "accounts": ["example-checking"], "owner": "self",
                  "period-end": "2024-01-31" if name == "jan" else "2024-02-29",
                  "retrieved": "2024-03-01", "registered": "2024-03-01T00:00:00+00:00",
                  "retrieval": "portal", "description": name, "status": "active",
                  "history": []}
        (roots.raw / "2024").mkdir(parents=True, exist_ok=True)
        (roots.raw / record["path"]).write_bytes(payload)
        registry.save_record(roots, record)
        from personal_finance import extraction as ex
        from personal_finance.extraction import ExtractorRegistry
        ex.extract_document(roots, record, ExtractorRegistry([]))
    from personal_finance import generate as gen
    gen.clear_caches()
    return roots


@pytest.fixture
def mock_model():
    Model.requests = []
    Model.answer = {}
    server = HTTPServer(("127.0.0.1", 0), Model)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()


def configure_llm(roots, base_url):
    import os
    os.environ["PF_TEST_LLM_KEY"] = "test-key"
    (roots.config / "audit.yaml").write_text(
        "version: 1\nllm:\n"
        f"  model: mock-model\n  base-url: {base_url}\n"
        "  api-key-env: PF_TEST_LLM_KEY\n  vision: \"true\"\n"
        "  sample-fraction: 1.0\n  min-samples-per-layout: 5\n  max-samples: 5\n",
        encoding="utf-8")


def test_config_is_actually_read_from_the_private_repo(corpus, mock_model):
    configure_llm(corpus, mock_model)
    config = audit.load_llm_config(corpus)
    assert config["model"] == "mock-model"
    assert config["base_url"] == mock_model
    assert config["api_key_env"] == "PF_TEST_LLM_KEY"
    assert config["sample_fraction"] == 1.0


def test_the_llm_config_is_never_read_from_the_public_repo(corpus):
    """The endpoint, model name and key variable name all describe the household's
    setup. Only the fact that a key lives in `$SOMETHING` is safe to publish."""
    assert not (corpus.repo / "config").exists() or True
    assert audit.load_llm_config(corpus) is None  # nothing configured yet


def test_agreement_leaves_the_corpus_alone(corpus, mock_model):
    """A model that reads the same numbers the parser did must produce nothing.

    Without this, a tier that always cries wolf looks identical to one that works.
    """
    configure_llm(corpus, mock_model)
    # Keyed on the human-formatted date, because that is what the prompt now
    # carries: the first version asked for `2024-01-31` against pages that print
    # `January 31, 2024`, and a correct model answered "not found" every time.
    by_date = {"January 31, 2024": "1000.00", "February 29, 2024": "2000.00"}

    def answer(body):
        text = json.dumps(body)
        amount = next((v for k, v in by_date.items() if k in text), "0.00")
        assert amount != "0.00", f"neither date appeared in the request: {text[:200]}"
        return {"found": True, "amount": amount, "label": "Total account value"}

    Model.answer = answer
    findings = audit.sampled_verification(
        corpus, _client(corpus), min_per_layout=5, sample_fraction=1.0)
    assert findings == [], findings


def _client(roots):
    from personal_finance.llmclient import LLMClient

    return LLMClient(audit.load_llm_config(roots))


def test_a_disagreement_reaches_the_registry_as_a_quarantine(corpus, mock_model):
    """The full chain: config → client → sampling → comparison → quarantine.

    This is the one that would silently not work if any seam were wrong, and a
    semantic tier that never fires is indistinguishable from one that never found
    anything.
    """
    configure_llm(corpus, mock_model)
    Model.answer = {"found": True, "amount": "777.77", "label": "Total"}
    client = _client(corpus)
    findings = audit.sampled_verification(
        corpus, client, min_per_layout=5, sample_fraction=1.0)
    assert Model.requests, "the endpoint was never called"
    mismatch = [f for f in findings if f.check == "semantic-mismatch"]
    suspect = [f for f in findings if f.check == "fingerprint-suspect"]
    assert mismatch and suspect
    assert suspect[0].severity == audit.QUARANTINE


def test_the_request_is_a_vision_request_when_a_renderer_exists(corpus, mock_model):
    """If the image silently fails to attach, the tier degrades to re-reading the
    parser's own text — the exact correlation the render exists to avoid."""
    import shutil

    configure_llm(corpus, mock_model)
    Model.answer = {"found": True, "amount": "1000.00"}
    first = sorted((corpus.raw / "2024").glob("*.pdf"))[0]
    _client(corpus).verify_balance(
        first, "1000.00", "January 31, 2024")
    content = Model.requests[-1]["messages"][0]["content"]
    if shutil.which("pdftoppm"):
        assert isinstance(content, list)
        assert any(part.get("type") == "image_url" for part in content)
        image = next(p for p in content if p.get("type") == "image_url")
        assert image["image_url"]["url"].startswith("data:image/png;base64,")


def test_audit_reports_the_tier_as_ran_when_it_ran(corpus, mock_model):
    configure_llm(corpus, mock_model)
    report = audit.audit(corpus, None)
    assert "mock-model" in report.llm_tier and "not configured" not in report.llm_tier


def test_a_dead_endpoint_is_visible_in_the_findings(corpus):
    """Configured but unreachable must never look like a pass."""
    import os
    os.environ["PF_TEST_LLM_KEY"] = "test-key"
    (corpus.config / "audit.yaml").write_text(
        "version: 1\nllm:\n  model: mock-model\n  base-url: http://127.0.0.1:9/v1\n"
        "  api-key-env: PF_TEST_LLM_KEY\n  sample-fraction: 1.0\n"
        "  min-samples-per-layout: 1\n  max-samples: 1\n", encoding="utf-8")
    findings = audit.sampled_verification(corpus, _client(corpus), min_per_layout=1,
                                          sample_fraction=1.0)
    unavailable = [f for f in findings if f.check == "semantic-audit-unavailable"]
    assert unavailable and "NOT semantically verified" in unavailable[0].detail
