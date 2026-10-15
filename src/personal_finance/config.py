"""Loading private configuration from the data root.

Configuration is where all human judgment lives (§11), so every consumer reads
it through here rather than re-parsing YAML and inventing defaults. A missing
file is a hard error with a pointer to `pf bootstrap`; a file that still
carries `<UNKNOWN>` markers is reported as incomplete rather than silently
treated as empty.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .paths import Roots
from .templates import unfilled

CONFIG_FILES = (
    "household.yaml",
    "accounts.yaml",
    "employers.yaml",
    "plaid.yaml",
)


class ConfigError(RuntimeError):
    pass


@dataclass
class Config:
    roots: Roots
    household: dict = field(default_factory=dict)
    accounts: list[dict] = field(default_factory=list)
    employers: list[dict] = field(default_factory=list)
    plaid: dict = field(default_factory=dict)
    #: filename -> dotted paths not yet answered. Absent keys and empty
    #: required lists count as unanswered; an explicit `null` does not.
    unanswered: dict[str, list[str]] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)

    @property
    def incomplete(self) -> list[str]:
        return sorted(self.unanswered)

    def account_by_slug(self) -> dict[str, dict]:
        return {a["slug"]: a for a in self.accounts if a.get("slug")}

    def cross_file_problems(self) -> list[str]:
        """Consistency checks that span files, which no single schema can do."""
        problems: list[str] = []
        slugs = set(self.account_by_slug())
        for item in self.plaid.get("items") or []:
            for account in item.get("accounts") or []:
                slug = account.get("account-slug")
                if slug and slug not in slugs:
                    problems.append(
                        f"plaid.yaml item {item.get('slug')!r} maps to account "
                        f"slug {slug!r}, which is not in accounts.yaml"
                    )
        for employer in self.employers:
            for slug in employer.get("deposit-accounts") or []:
                if slug not in slugs:
                    problems.append(
                        f"employer {employer.get('slug')!r} deposits into "
                        f"{slug!r}, which is not in accounts.yaml"
                    )
        return problems


def _read(path: Path):
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def load(roots: Roots, *, strict: bool = False) -> Config:
    """Read every configuration file. Missing files are recorded, not fatal,
    unless `strict` is set."""
    config = Config(roots=roots)
    if not roots.config.is_dir():
        if strict:
            raise ConfigError(f"no config directory at {roots.config}; run `pf bootstrap`")
        config.missing.extend(CONFIG_FILES)
        return config

    for name in CONFIG_FILES:
        path = roots.config / name
        if not path.exists():
            config.missing.append(name)
            continue
        try:
            data = _read(path)
        except yaml.YAMLError as exc:
            raise ConfigError(f"{path}: does not parse: {exc}") from exc

        findings = unfilled(data if isinstance(data, dict) else {}, name)
        if findings:
            config.unanswered[name] = findings

        if name == "household.yaml":
            config.household = data
        elif name == "accounts.yaml":
            config.accounts = data.get("accounts") or []
        elif name == "employers.yaml":
            config.employers = data.get("employers") or []
        elif name == "plaid.yaml":
            config.plaid = data

    if strict and config.missing:
        raise ConfigError(f"missing configuration: {', '.join(config.missing)}")
    return config
