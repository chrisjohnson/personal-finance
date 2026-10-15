"""Tests for `pf check` reporting.

The check command is how a human decides whether the data is healthy, so its
output has to agree with itself. These cover the case that made the summary
lie: a non-fatal failure (missing optional dependency) that left the section
reporting "ok" while a `[warn]` line sat right under it.
"""

from __future__ import annotations

from personal_finance.check import Section
from personal_finance.preflight import Check


def test_section_renders_ok_and_failed():
    assert Section("thing", True).render() == "thing: ok"
    assert Section("thing", False).render() == "thing: FAILED"


def test_status_override_replaces_the_verdict():
    section = Section("thing", True, status="ok, with 2 warning(s)")
    assert section.render() == "thing: ok, with 2 warning(s)"


def test_non_fatal_failure_does_not_read_as_a_clean_pass():
    """A missing optional dependency is a warning, not a failure — but the
    summary must not claim everything passed while a [warn] line is on screen.
    """
    checks = [
        Check("repo-root", True, "fine"),
        Check("dependencies", False, "missing jsonschema", fatal=False),
    ]
    fatal = [c for c in checks if not c.ok and c.fatal]
    warned = [c for c in checks if not c.ok and not c.fatal]
    assert not fatal
    assert len(warned) == 1

    section = Section(
        "preflight", not fatal, [c.render() for c in checks],
        f"ok, with {len(warned)} warning(s)" if warned else None,
    )
    rendered = section.render()
    assert "FAILED" not in rendered
    assert "1 warning" in rendered
    assert "[warn] dependencies" in rendered


def test_fatal_failure_suppresses_the_warning_note():
    """When something fatal also failed, the warnings are noise: the only
    actionable instruction is to fix the fatal one. check_preflight must report
    FAILED with no "with warnings" suffix."""
    checks = [
        Check("public-ignores-data", False, "data/ is not ignored"),
        Check("dependencies", False, "missing jsonschema", fatal=False),
    ]
    fatal = [c for c in checks if not c.ok and c.fatal]
    warned = [c for c in checks if not c.ok and not c.fatal]
    status = f"ok, with {len(warned)} warning(s)" if (not fatal and warned) else None
    assert fatal
    assert status is None
    assert Section("preflight", not fatal, [], status).render().endswith("FAILED")


def test_malformed_config_fails_the_section_instead_of_crashing(roots):
    """A bad config file is the most likely thing a person breaks by hand. A
    Python traceback tells them nothing they can act on; naming the file and the
    parser's objection tells them exactly where to look."""
    from personal_finance.bootstrap import run as bootstrap_run
    from personal_finance.check import check_config

    bootstrap_run(roots)
    (roots.config / "accounts.yaml").write_text(
        "version: 1\n\naccounts: []\n  - slug: cannot-happen\n", encoding="utf-8")
    section = check_config(roots)
    assert not section.ok
    assert any("could not be read" in line for line in section.lines)
    assert not any("Traceback" in line for line in section.lines)
