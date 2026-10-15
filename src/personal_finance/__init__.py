"""personal_finance — tooling for the household financial data system.

The specification is DATA_ARCHITECTURE.md at the repository root; this package
is one implementation of it. Nothing here may depend on where the repository is
cloned (AGENTS.md Rule 6), and nothing here may contain personal data: the
household's own facts live in the private repository under `data/`, which this
package reads but never writes into the public tree.

Public entry points:

    paths.resolve_roots   locate the repository and data roots
    bootstrap.run         create the data tree
    check.run             run the invariants
    status.collect        describe what exists
    config.load           read private configuration
    validate              schema loading and validation
    registry              registration: inbox -> raw + registry record (§6.2)
    extraction            the T1 contract: record ids, totals gate, dispatch
"""

from __future__ import annotations

__version__ = "0.1.0"

#: The tiers this package knows about, in data flow order (§3).
TIERS = ("T0", "R", "T1", "C", "T2-L", "T2-T", "T3")

__all__ = ["__version__", "TIERS"]
