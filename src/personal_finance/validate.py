"""Schema loading and validation.

`jsonschema` does the work; this module maps a file's *location* to the schema
that governs it, because none of these formats carry a self-declaring `$schema`
key — YAML has no convention for it, and the registry and extraction files are
identified by where they live (§6.4, §8).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from .paths import Roots

SCHEMA_DIR = "schemas"

#: schema file name -> human label
SCHEMAS = {
    "registry-record": "registry record",
    "extraction": "extraction",
    "config-household": "household.yaml",
    "config-accounts": "accounts.yaml",
    "config-employers": "employers.yaml",
    "config-plaid": "plaid.yaml",
    "config-rules": "rules/rules.yaml",
    "config-overrides": "overrides/overrides.yaml",
    "tax-record": "tax record",
}


@dataclass
class ValidationError:
    path: str
    message: str
    json_path: str = ""

    def render(self) -> str:
        where = f"{self.path}"
        if self.json_path:
            where += f" ({self.json_path})"
        return f"{where}: {self.message}"


@dataclass
class ValidationReport:
    checked: int = 0
    errors: list[ValidationError] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def merge(self, other: "ValidationReport") -> None:
        self.checked += other.checked
        self.errors.extend(other.errors)
        self.skipped.extend(other.skipped)


@lru_cache(maxsize=8)
def load_schema(repo_root: str, name: str) -> dict:
    path = Path(repo_root) / SCHEMA_DIR / f"{name}.schema.json"
    if not path.exists():
        raise FileNotFoundError(f"no schema at {path}")
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _validator():
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "jsonschema is not installed; run scripts/setup-env.sh"
        ) from exc
    return Draft202012Validator


def validate_instance(roots: Roots, schema_name: str, instance, label: str) -> list[ValidationError]:
    """Validate one decoded document against one schema."""
    schema = load_schema(str(roots.repo), schema_name)
    try:
        Validator = _validator()
    except RuntimeError as exc:
        return [ValidationError(label, str(exc))]
    validator = Validator(schema)
    errors = []
    for error in sorted(validator.iter_errors(instance), key=lambda e: list(e.absolute_path)):
        errors.append(
            ValidationError(
                label,
                error.message,
                "$" + "".join(f"[{p!r}]" if isinstance(p, str) else f"[{p}]" for p in error.absolute_path),
            )
        )
    return errors


def schema_for_path(roots: Roots, path: Path) -> str | None:
    """Decide which schema governs a file based on where it lives."""
    try:
        rel = path.relative_to(roots.data)
    except ValueError:
        return None
    parts = rel.parts
    if not parts:
        return None
    if parts[0] == "documents":
        return "registry-record"
    if parts[0] == "extracted":
        return "extraction"
    if parts[0] == "config":
        return {
            "household.yaml": "config-household",
            "accounts.yaml": "config-accounts",
            "employers.yaml": "config-employers",
            "plaid.yaml": "config-plaid",
            "rules/rules.yaml": "config-rules",
            "overrides/overrides.yaml": "config-overrides",
        }.get(str(rel))
    if parts[0] == "tax":
        return "tax-record"
    return None


def validate_tree(roots: Roots, subset: str = "all") -> ValidationReport:
    """Validate every schema-governed file under the data root.

    `subset` narrows the walk: "config", "registry", "extracted", "tax", or
    "all".
    """
    import yaml

    report = ValidationReport()
    targets: list[Path] = []
    if subset in ("config", "all"):
        targets.extend(sorted((roots.config).glob("*.yaml")))
    if subset in ("registry", "all"):
        targets.extend(sorted((roots.documents).rglob("*.yaml")))
    if subset in ("extracted", "all"):
        targets.extend(sorted((roots.extracted).rglob("*.json")))
    if subset in ("tax", "all"):
        targets.extend(sorted((roots.tax).rglob("*.yaml")))

    for path in targets:
        schema_name = schema_for_path(roots, path)
        if not schema_name:
            continue
        label = roots.relative(path)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            report.errors.append(ValidationError(label, f"unreadable: {exc}"))
            continue
        if "<UNKNOWN" in text:
            # A half-registered record fails its schema on every judgment field
            # at once, which buries the one useful message: fill these in. It is
            # reported as incomplete instead, and `pf check` still fails on it.
            report.skipped.append(f"{label} (judgment fields unfilled)")
            continue
        try:
            instance = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
        except (json.JSONDecodeError, yaml.YAMLError) as exc:
            report.errors.append(ValidationError(label, f"does not parse: {exc}"))
            continue
        if instance is None:
            report.checked += 1
            continue
        report.checked += 1
        report.errors.extend(validate_instance(roots, schema_name, instance, label))
    return report
