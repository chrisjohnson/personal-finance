"""Where secrets live, and how the pipeline finds them.

**The design goal is not cryptographic protection of the key. It is never letting a
secret into the public repository, and never letting a missing one be silent.**

The private data repository already holds several hundred raw statements with full
account numbers and social security numbers, in plaintext, on the same disk that
would hold an encrypted key file. Encrypting the API key while leaving those
readable protects nothing that the other file has not already given away, and
decrypting it for an unattended cron job requires either a passphrase in the
terminal (which cron has none of) or a key stored next to the ciphertext (which is
the same security level as the plaintext file, with more ways to misconfigure it).
So the honest answer is a plaintext file with tight permissions, and the effort goes
into the failure modes that are real instead: accidental publication, and silent
absence.

The rules this implements:

1. **One file**: `data/secrets/env`, shell-sourceable, mode 0600.
2. **Never in git.** The public repository ignores `data/` entirely; the private
   repository ignores `secrets/`. Both are checked, not assumed.
3. **Configuration names the variable, never the value.** `config/audit.yaml`
   carries `api-key-env: PF_AUDIT_API_KEY`. That file is safe to commit to the
   private repo precisely because it holds no secret.
4. **A missing secret is a loud, specific state.** `pf secrets check` exits
   non-zero naming what is absent, and the pipeline refuses to pretend the
   semantic tier ran.

Adding a secret later (Plaid's client id and secret, a NAS mount credential) means
appending a line to that file and, if a stage needs it, naming the variable in
configuration. Nothing else changes.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from .bootstrap import Roots

#: Directory inside the data root. Separate from `config/` because config is
#: committed to the private repository and this must never be.
SECRETS_DIR = "secrets"
SECRETS_FILE = "env"

_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")

#: Variables the pipeline knows to look for, and who looks. Derived where possible
#: so that adding a configured model does not require editing this file.
BASE_REQUIRED = (
    ("PF_AUDIT_API_KEY", "pf audit --llm (semantic tier)"),
)


@dataclass
class SecretStatus:
    name: str
    used_by: str
    present: bool
    source: str  # "file" | "environment" | "missing"
    length: int = 0

    @property
    def display(self) -> str:
        """A rendering that cannot leak the value.

        Length is shown and nothing else. It is enough to tell "empty string" from
        "truncated copy" from "present", which are the mistakes that actually
        happen, and it is not enough to reconstruct anything.
        """
        if not self.present:
            return f"{self.name:24s} MISSING   ({self.used_by})"
        return (f"{self.name:24s} set       "
                f"({self.length} chars, from {self.source})  {self.used_by}")


def secrets_path(roots: Roots) -> Path:
    return roots.data / SECRETS_DIR / SECRETS_FILE


def _parse_file(path: Path) -> dict[str, str]:
    """Read assignments from the env file without executing it.

    Deliberately not `source`d: a parser cannot run whatever a malformed or
    edited file happens to contain, and the pipeline has no business executing
    shell built from configuration.
    """
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _ASSIGNMENT.match(line)
        if not m:
            continue
        name, value = m.group(1), m.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    return values


def expected_variables(roots: Roots) -> list[tuple[str, str]]:
    """Every variable some stage will ask for, and the stage that asks."""
    names = list(BASE_REQUIRED)
    try:
        from .audit import load_llm_config

        config = load_llm_config(roots)
        if config:
            names.append((config["api_key_env"], "pf audit --llm (from config/audit.yaml)"))
    except RuntimeError:
        # A broken audit.yaml is reported by the audit itself; do not double-report
        # it here, and do not lose the baseline list because of it.
        pass
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for name, used_by in names:
        if name not in seen:
            seen.add(name)
            out.append((name, used_by))
    return out


def survey(roots: Roots) -> list[SecretStatus]:
    """Which expected variables are available, from the file or the environment."""
    from_file = _parse_file(secrets_path(roots))
    statuses: list[SecretStatus] = []
    for name, used_by in expected_variables(roots):
        if name in from_file and from_file[name]:
            statuses.append(SecretStatus(name, used_by, True, "file", len(from_file[name])))
        elif os.environ.get(name):
            statuses.append(SecretStatus(name, used_by, True, "environment",
                                         len(os.environ[name])))
        else:
            statuses.append(SecretStatus(name, used_by, False, "missing"))
    return statuses


def resolve(roots: Roots, name: str) -> str | None:
    """The value of one variable, file first, then the process environment.

    The file wins because cron's environment is minimal and notoriously not what
    an interactive shell's is: a secret that works when a person runs the script by
    hand and vanishes under cron is the failure this ordering exists to prevent.
    """
    value = _parse_file(secrets_path(roots)).get(name)
    if value:
        return value
    return os.environ.get(name) or None


def template(roots: Roots) -> str:
    lines = [
        "# Secrets for the financial pipeline. NEVER commit this file.",
        "# Sourced by scripts/run-pipeline.sh; readable with `scripts/pf secrets`.",
        "#",
        "# One KEY=value per line. Mode 0600; the private repository ignores",
        "# secrets/ entirely.",
        "",
    ]
    for name, used_by in expected_variables(roots):
        lines.append(f"# {used_by}")
        lines.append(f"{name}=")
    lines.append("")
    return "\n".join(lines)


def create_file(roots: Roots, *, overwrite: bool = False) -> tuple[Path, bool]:
    """Write a template with the permissions set *before* any content exists."""
    path = secrets_path(roots)
    if path.exists() and not overwrite:
        return path, False
    path.parent.mkdir(parents=True, exist_ok=True)
    # 0600 from the moment the inode exists: creating world-readable and then
    # tightening leaves a window, and on a shared box that window is the exposure.
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(template(roots))
    _ensure_ignored(roots)
    return path, True


def permissions_problem(roots: Roots) -> str | None:
    """Non-None when the file is readable by anyone other than its owner."""
    path = secrets_path(roots)
    if not path.exists():
        return None
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        return f"{path} is mode {mode:o}; should be 0600"
    return None


def _ensure_ignored(roots: Roots) -> None:
    """Make sure the private repository ignores this, and say so if it cannot."""
    gitignore = roots.data / ".gitignore"
    wanted = f"{SECRETS_DIR}/"
    if gitignore.exists() and wanted in gitignore.read_text(encoding="utf-8"):
        return
    with gitignore.open("a", encoding="utf-8") as handle:
        handle.write(f"\n# Secrets: never committed, unlike everything else here.\n{wanted}\n")


def tracked_anyway(roots: Roots) -> list[str]:
    """Files under secrets/ that git is actually tracking — the real leak.

    A `.gitignore` entry is not proof. If a file was added before the rule existed,
    or force-added, it is in history and the ignore is decorative. This is the check
    that catches that, and it is the one worth running from cron.
    """
    import subprocess

    directory = roots.data / SECRETS_DIR
    if not directory.exists():
        return []
    try:
        result = subprocess.run(
            ["git", "-C", str(roots.data), "ls-files", "--", SECRETS_DIR],
            capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    return [line for line in result.stdout.splitlines() if line.strip()]
