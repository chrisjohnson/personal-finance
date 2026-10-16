"""The LLM client used by the unattended pipeline stages.

Two rules shape this module, and they are the reason it is not a thin wrapper
around an HTTP call.

**The model proposes; code decides.** Nothing returned here is written anywhere.
Callers validate every value against a closed vocabulary before accepting it, so a
hallucinated account name produces a rejected proposal and a still-marked field,
not a wrong registry record. A client that returned "cleaned" values would move
the failure somewhere less visible.

**Failures are data, never exceptions.** A cron job that dies because a model
endpoint timed out stops the pipeline for a reason unrelated to the household's
data, which is the worst kind of outage: silent, and blamed on the wrong thing.
Every error path here returns `None` and records why, and callers must report "the
semantic tier did not run" rather than treating it as a pass.

Rendering uses `pdftoppm` when present so the model reads a *picture* of the
document rather than the same linearized text the parser already misread. Asking
a model to confirm a figure by re-reading the text stream the parser used
correlates its errors with the parser's, which defeats the point of a second
opinion. Without a renderer it falls back to text and says so, because a
correlated check is still better than no check — and worse than one that is honest
about being weaker.
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass


@dataclass
class LLMOutcome:
    """A model response plus enough provenance to audit the answer later."""

    ok: bool
    payload: dict | None = None
    error: str | None = None
    model: str = ""
    rendered: str = "none"

    def __bool__(self) -> bool:
        return self.ok


class LLMClient:
    """An OpenAI-compatible chat endpoint, configured from the private repository.

    The API key is read from the environment variable *named by* config rather
    than stored in it, so the configuration file stays safe to commit to the
    private repo and the secret stays where cron already keeps its environment.
    """

    def __init__(self, config: dict, timeout: float = 90.0):
        self.last_error: str | None = None
        self.model = config.get("model", "")
        self.base_url = (config.get("base_url") or "http://127.0.0.1:4000/v1").rstrip("/")
        self.timeout = float(config.get("timeout", timeout))
        self._key_env = config.get("api_key_env") or "PF_AUDIT_API_KEY"
        # A key resolved from `data/secrets/env` by the caller. Preferred over the
        # environment because cron's environment is minimal and a secret that works
        # in a shell and vanishes under cron is the classic unattended failure.
        self._explicit_key = config.get("api_key")
        self.max_tokens = int(config.get("max-tokens", 400))

    # -- transport ---------------------------------------------------------------

    @property
    def api_key(self) -> str | None:
        return self._explicit_key or os.environ.get(self._key_env)

    def _post(self, body: dict) -> tuple[dict | None, str | None]:
        key = self.api_key
        if not key:
            return None, f"no API key in ${self._key_env}"
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode()), None
        except urllib.error.HTTPError as exc:
            return None, f"HTTP {exc.code} from {self.base_url}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return None, f"could not reach {self.base_url}: {exc}"
        except json.JSONDecodeError as exc:
            return None, f"response was not JSON: {exc}"

    @staticmethod
    def _extract_json(text: str) -> dict | None:
        """Parse a JSON object out of a reply that may be fenced or padded.

        Models wrap JSON in prose or code fences often enough that a strict parse
        fails on correct answers, and a failed parse looks identical to a refusal.
        Braces are matched from the first `{` so a trailing sentence does not
        discard a valid object.
        """
        if not text:
            return None
        start = text.find("{")
        if start == -1:
            return None
        depth = 0
        for index in range(start, len(text)):
            if text[index] == "{":
                depth += 1
            elif text[index] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:index + 1])
                    except json.JSONDecodeError:
                        return None
        return None

    # -- rendering ---------------------------------------------------------------

    def render_page(self, path, page_index: int = 0) -> tuple[str | None, str]:
        """Return (base64 PNG, method). Method is 'image' or 'text' or 'none'."""
        renderer = shutil.which("pdftoppm")
        if renderer:
            with tempfile.TemporaryDirectory() as workdir:
                try:
                    subprocess.run(
                        [renderer, "-f", str(page_index + 1), "-l", str(page_index + 1),
                         "-r", "150", "-png", str(path), f"{workdir}/page"],
                        check=True, capture_output=True, timeout=60,
                    )
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
                    pass
                else:
                    produced = sorted(__import__("glob").glob(f"{workdir}/page*.png"))
                    if produced:
                        data = pathlib.Path(produced[0]).read_bytes()
                        return base64.b64encode(data).decode(), "image"
        # Text fallback: weaker, because it re-uses the parser's own view.
        try:
            import pdfplumber

            with pdfplumber.open(str(path)) as pdf:
                if page_index < len(pdf.pages):
                    return pdf.pages[page_index].extract_text(), "text"
        except Exception:
            pass
        return None, "none"

    # -- the two questions the pipeline asks -------------------------------------

    def classify_document(self, path, missing_fields: list[str]) -> dict | None:
        """Ask what a document is, for the fields derivation could not settle.

        Returns a dict restricted to `missing_fields`, or None. Values are
        *unvalidated* by design — the caller checks them against closed
        vocabularies in `triage.propose_with_llm`.
        """
        image, method = self.render_page(path)
        if image is None:
            return None
        prompt = (
            "You are classifying one page of a financial document so it can be "
            "filed. Answer with a single JSON object and nothing else.\n\n"
            f"Fields to fill: {json.dumps(sorted(set(missing_fields)))}\n\n"
            "Rules:\n"
            "- 'owner' must be exactly one of: self, spouse, joint. Use 'self' "
            "unless the page clearly names a second person as the account holder.\n"
            "- 'doc-type' must be exactly one of: statement, tax-form, pay-stub, "
            "confirmation, other.\n"
            "- 'institution' must be the short lowercase name of the institution "
            "that issued the document, e.g. 'example-custodian'.\n"
            "- 'retrieval' is how such documents are normally obtained: one of "
            "'portal', 'email', 'mail', 'api'.\n"
            "- Omit a field rather than guess.\n"
        )
        content = self._content(image, method, prompt)
        body = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": 0,
            "messages": [{"role": "user", "content": content}],
        }
        response, error = self._post(body)
        if error:
            self.last_error = error
            return None
        try:
            text = response["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            self.last_error = "malformed response"
            return None
        parsed = self._extract_json(text)
        if parsed is None:
            # Distinguished from an empty object: "the reply was not parseable"
            # and "the model declined to guess" need different follow-ups, and
            # collapsing them makes a broken endpoint look like a cautious model.
            self.last_error = "no JSON in reply"
            return None
        return {k: v for k, v in parsed.items() if k in set(missing_fields)}

    def verify_balance(self, path, expected: str, as_of: str) -> LLMOutcome:
        """Independent read of the account total, for the sampled audit.

        The question is deliberately narrow and asks for a transcription, not a
        judgement: "what number is printed as the total as of this date". A model
        asked to decide whether a figure is *reasonable* will agree with almost
        anything; asked to read a specific printed value it will often disagree
        with a parser that misread a column.
        """
        image, method = self.render_page(path)
        if image is None:
            return LLMOutcome(ok=False, error="document could not be rendered",
                              model=self.model, rendered="none")
        prompt = (
            "This is one page of a financial account statement.\n"
            f"Find the total account value as of {as_of}.\n"
            "Answer with JSON only: {\"found\": true|false, \"amount\": \"1234.56\", "
            "\"label\": \"the exact words printed next to that number\"}\n"
            "If no such total is printed, use {\"found\": false}.\n"
            "Do not compute or estimate; transcribe what is printed.\n"
        )
        body = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": 0,
            "messages": [{"role": "user", "content": self._content(image, method, prompt)}],
        }
        response, error = self._post(body)
        if error:
            return LLMOutcome(ok=False, error=error, model=self.model, rendered=method)
        try:
            text = response["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            return LLMOutcome(ok=False, error="malformed response", model=self.model,
                              rendered=method)
        parsed = self._extract_json(text)
        if not parsed:
            return LLMOutcome(ok=False, error="no JSON in reply", model=self.model,
                              rendered=method)
        return LLMOutcome(ok=True, payload={"expected": expected, **parsed},
                          model=self.model, rendered=method)

    @staticmethod
    def _content(image_b64: str, method: str, prompt: str):
        if method == "image":
            return [
                {"type": "text", "text": prompt},
                {"type": "image_url",
                 "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
            ]
        return f"{prompt}\n\n--- page text ---\n{image_b64[:6000]}"

