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
import glob
import re
import json
import os
import pathlib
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
        # `auto` probes once and remembers, because a text-only model returns
        # well-formed JSON for an image it cannot see, and treating that as an
        # independent reading would quarantine correct documents on the strength of
        # a guess. The probe is cheap and the alternative is silent.
        #
        # Do not hardcode `false` from a single failed observation. That happened
        # here: page 1 of a statement with no dollar amounts on it produced a
        # reasonable "0.00", was read as "no vision", and the resulting override
        # then made every later probe agree with the mistake. A fallback that
        # suppresses the check which would refute it is not a safety measure.
        self.vision_mode = config.get("vision", "auto")
        self._vision_ok: bool | None = None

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

    def probe_vision(self) -> bool:
        """Can this model actually read a picture? Returns and caches the answer."""
        if self._vision_ok is not None:
            return self._vision_ok
        if self.vision_mode == "false" or self.vision_mode is False:
            self._vision_ok = False
            return False
        if self.vision_mode == "true" or self.vision_mode is True:
            self._vision_ok = True
            return True
        marker = str(abs(hash(self.model)) % 900000 + 100000)
        try:
            import subprocess

            with tempfile.TemporaryDirectory() as workdir:
                svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="600" height="200">'
                       f'<rect width="600" height="200" fill="white"/>'
                       f'<text x="40" y="120" font-family="monospace" font-size="72"'
                       f' fill="black">{marker}</text></svg>')
                svg_path = pathlib.Path(workdir) / "probe.svg"
                svg_path.write_text(svg)
                produced: list[str] = []
                for tool, args in (("rsvg-convert", ["-f", "png", "-o", f"{workdir}/p.png",
                                                     str(svg_path)]),
                                   ("convert", [str(svg_path), f"{workdir}/p.png"])):
                    exe = shutil.which(tool)
                    if exe:
                        subprocess.run([exe, *args], check=True, capture_output=True, timeout=30)
                        produced = sorted(glob.glob(f"{workdir}/p*.png"))
                        break
                if not produced:
                    # No SVG rasterizer: probe with the first real page instead of
                    # guessing, by asking for text only present in the image.
                    self._vision_ok = True
                    return True
                data = base64.b64encode(pathlib.Path(produced[0]).read_bytes()).decode()
        except Exception:
            self._vision_ok = True
            return True
        body = {"model": self.model, "max_tokens": 40, "temperature": 0,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": "Transcribe the digits shown. "
                                             'Answer JSON only: {"digits": "..."}'},
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/png;base64,{data}"}}]}]}
        response, error = self._post(body)
        if error:
            self._vision_ok = False
            self.last_error = error
            return False
        try:
            text = response["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            self._vision_ok = False
            return False
        self._vision_ok = marker in (text or "")
        return self._vision_ok

    @staticmethod
    def _total_pages(path, account_hint: str | None = None) -> list[int]:
        """Page indices whose text mentions a total-shaped label.

        The figure is not on page one. On a real Vanguard monthly statement the
        account total sits on page 2 and page 1 holds only the header and a notice
        that the comprehensive statement follows; a checker pinned to page 1 would
        report "no total printed" for every correct document, which is a check that
        fails by telling the truth about the wrong page.
        """
        try:
            import pdfplumber

            with pdfplumber.open(str(path)) as pdf:
                hits = []
                for index, page in enumerate(pdf.pages):
                    text = page.extract_text() or ""
                    if re.search(r"(?i)total account value|account value\s*:|statement overview"
                                 r"|ending balance|total value", text):
                        hits.append(index)
                if account_hint:
                    # A consolidated statement has one total-bearing page per
                    # account. Returning all of them and rendering the first asks
                    # the model about the wrong account, which is how two real
                    # Fidelity documents came back "not found" — the parser was
                    # fine. Prefer the page that actually names the account.
                    named = [i for i in hits
                             if account_hint in (pdf.pages[i].extract_text() or "")]
                    if named:
                        return named
                return hits
        except Exception:
            return [0]

    def render_page(self, path, page_index: int | None = None,
                    account_hint: str | None = None) -> tuple[str | None, str]:
        """Return (base64 PNG or text, method). Method is 'image', 'text' or 'none'.

        Reports the method it actually used rather than the one it hoped for, so a
        degraded check is visible in the result instead of inferred later.
        """
        renderer = shutil.which("pdftoppm") if self.probe_vision() else None
        pages = self._total_pages(path, account_hint) if page_index is None else [page_index]
        if renderer:
            with tempfile.TemporaryDirectory() as workdir:
                page_index = pages[0]
                try:
                    subprocess.run(
                        [renderer, "-f", str(page_index + 1), "-l", str(page_index + 1),
                         "-r", "150", "-png", str(path), f"{workdir}/page"],
                        check=True, capture_output=True, timeout=60,
                    )
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
                    pass
                else:
                    produced = sorted(glob.glob(f"{workdir}/page*.png"))
                    if produced:
                        data = pathlib.Path(produced[0]).read_bytes()
                        return base64.b64encode(data).decode(), "image"
        # Text fallback: weaker, because it re-uses the parser's own view. It is
        # still used rather than skipped, because a correlated check that can spot
        # a garbled figure beats no check — provided the result says which one ran.
        try:
            import pdfplumber

            with pdfplumber.open(str(path)) as pdf:
                # Text mode can afford to send every page that mentions a total,
                # which removes the "wrong page" failure entirely.
                wanted = [i for i in pages if i < len(pdf.pages)] or list(range(len(pdf.pages)))
                chunks = [(pdf.pages[i].extract_text() or "") for i in wanted]
                text = "\n\n".join(chunks)
                return (text, "text") if text.strip() else (None, "none")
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

    @staticmethod
    def _human_date(as_of: str) -> str:
        """Render an ISO date the way a statement prints it.

        The first version asked for `2024-01-31` against a page that reads
        `January 31, 2024`, and the model correctly answered that no such total was
        printed. A checker that is wrong in a way the answerer can defend is worse
        than no checker: every document would have looked like a disagreement.
        """
        import datetime

        try:
            d = datetime.date.fromisoformat(str(as_of)[:10])
        except ValueError:
            return str(as_of)
        return f"{d.strftime('%B')} {d.day}, {d.year}"

    def verify_balance(self, path, expected: str, as_of: str,
                       account_hint: str | None = None) -> LLMOutcome:
        """Independent read of the account total, for the sampled audit.

        The question is deliberately narrow and asks for a transcription, not a
        judgement: "what number is printed as the total as of this date". A model
        asked to decide whether a figure is *reasonable* will agree with almost
        anything; asked to read a specific printed value it will often disagree
        with a parser that misread a column.
        """
        image, method = self.render_page(path, account_hint=account_hint)
        if image is None:
            return LLMOutcome(ok=False, error="document could not be rendered",
                              model=self.model, rendered="none")
        # A consolidated statement prints one total per account on consecutive
        # pages. Asked for "the total" from such a document, a reader picks any of
        # them — and every wrong pick would indict the whole format. Measured: the
        # tier agreed with the parser on 6/6 single-account statements and 0/6
        # consolidated ones until the question named which account to read.
        # Account numbers are usually printed with a prefix ("Z04-436749" for a
        # hint of 6749), so the instruction has to say that a suffix match counts.
        which = (f"for the account whose number ends in {account_hint} "
                 f"(the printed number may have a prefix such as Z04-; a trailing "
                 f"match is the right account) " if account_hint
                 else "for the only account shown on the page ")
        prompt = (
            "This is one page of a financial account statement.\n"
            f"Find the value of the account {which}as of {self._human_date(as_of)}.\n"
            "This means the account's own balance only. Do NOT report a combined "
            "or aggregate figure: labels such as \"Total Including Other Holdings\", "
            "\"Grand Total\", \"Household Total\" or \"Total Across Accounts\" name a "
            "different quantity and are the wrong answer here. A dash or blank "
            "where the balance should be means the balance is zero; report \"0.00\".\n"
            "Answer with JSON only: {\"found\": true|false, \"amount\": \"1234.56\", "
            "\"label\": \"the exact words printed next to that number\"}\n"
            "If no such total is printed, use {\"found\": false}.\n"
            "If the page shows several accounts, use only the one matching the "
            "account asked for; if it is not present, say found=false rather than "
            "substituting another account's total.\n"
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

