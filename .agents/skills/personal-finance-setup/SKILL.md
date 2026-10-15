---
name: personal-finance-setup
description: Bootstrap the private data repository for a personal-finance repo built on this architecture. Creates data/ as a nested private git repository with the tier directories, ignore rules, and configuration templates, then interviews the household for the facts that configuration needs. Use when data/ is missing or empty, after a fresh clone, or when someone reuses this repository for their own household.
whenToUse: Use when the data directory does not exist yet, when `scripts/pf status` reports nothing bootstrapped, or when a new person is adopting this repository for their own financial record. Not for ingesting documents — registration and extraction are separate work.
---

# Personal finance setup

Bootstrap the private data layer of this repository: the `data/` tree, its own
git repository, the ignore rules that keep raw files out of version control, and
configuration filled with **this** household's facts.

Two parts, deliberately separated:

- **The script** (`scripts/pf`) does the mechanical work and is deterministic.
  Run it; do not reproduce it by hand.
- **You** do the interview. Configuration is human judgment — which account is
  whose, which employer sends stubs — and no
  script can supply it. `intake.md` in this directory is the question list.

## What this skill is not for

It sets up structure. It does **not** ingest documents. `pf register` and
`pf extract` are interfaces in this version of the repository; if the user asks
you to bring in statements, say that ingestion is separate work and stop.

## Ground rules, before anything else

1. **Nothing personal goes into the public repository.** Not in code, comments,
   tests, commit messages, or output. No account numbers including last-four, no
   employer or institution names that reveal the household's relationships, no
   personal dates, no amounts. `data/` is where all of that lives. Read
   `AGENTS.md` Rule 1 if you have not.
2. **Never ask for a full account number or an SSN.** They exist only in raw
   files, and no configuration field wants them (§5.6). If a user volunteers
   one, do not repeat it back and do not write it into a config file.
3. **Do not echo household values into chat.** Write the user's answers straight
   into `data/config/`. When you report on configuration, name the *field*, not
   the value — "state is set" rather than the value itself.
4. **Never delete anything under `data/`.** The bootstrap is create-if-absent for
   exactly this reason. If something looks wrong, stop and say so.
5. **The specification is the authority.** `DATA_ARCHITECTURE.md` wins over this
   skill, and if they disagree, that is a bug to fix in the same change.

## Step 0 — Confirm where you are

```bash
scripts/pf status
```

If this errors, you are not at the repository root or the spec file is missing.
Resolve that before continuing; every path in this system is resolved from the
repository root, never the working directory.

Read the output. `data root ... (does not exist)` means a fresh setup. A populated
report means the tree already exists — go to Step 4 and help the user fill gaps
rather than re-bootstrapping.

## Step 1 — Preflight

```bash
scripts/pf check --preflight
```

This verifies the boundary between the public and private repositories: that the
public repo ignores `data/`, tracks nothing under it, and that `data/` is (or
will be) its own repository with no third-party remote.

**Do not skip a failure here to get to the pretty part.** A public repository that
does not ignore `data/` means the next `git add -A` commits someone's bank
statements to a public host. Fix the ignore rule first:

```bash
grep -q '^data/$' .gitignore || echo 'data/' >> .gitignore
```

A remote on `data/` pointing at github.com, gitlab.com, or any hosted service
violates §5.3. Remove it and tell the user why.

## Step 2 — Environment

The tooling needs PyYAML, jsonschema, and beancount. Check first:

```bash
.venv/bin/python -c "import yaml, jsonschema, beancount; print('ready')" 2>&1 | tail -1
```

If that fails, **ask the user before running this** — it reaches the network and
creates a directory on their machine:

```bash
scripts/setup-env.sh
```

It also sets `core.hooksPath = .githooks`, which enables the pre-commit leak
check. That is a git configuration change on their repo; the script prints it
rather than doing it silently, and you should mention it.

## Step 3 — Bootstrap

Always dry-run first and show the user what will be created:

```bash
scripts/pf bootstrap --dry-run
scripts/pf bootstrap
```

Expected: the tier directories, `data/.gitignore`, per-directory READMEs, four
configuration templates, and a generated but empty ledger. The run ends with a
note that configuration has unanswered fields. **That is the correct end state**,
not a failure.

If it aborts with "data/ already contains …", the directory holds something this
tool did not create. Stop. Ask the user what it is. Only pass
`--allow-existing` once they have confirmed nothing there needs preserving — and
even then the bootstrap never overwrites or deletes.

## Step 4 — The interview

This is the part that needs you. Open `intake.md` in this directory and work
through it **in conversation with the user**. Ask in the order given; later
questions depend on earlier answers.

Rules for the interview:

- **Batch questions by section.** Asking one field at a time takes an hour and
  makes people give up. Present section A and B together, then C, and so on.
- **Accept "I don't know".** Record it as an unanswered field by leaving the key
  out, or as a gap in `gaps:` with a reason. The rule is:
  **absent key = not answered; explicit `null` = answered "none"**. A household
  in a state with no income tax writes `state: null`; a household that has not
  looked yet omits the key. Those are different facts and the tooling treats
  them differently.
- **Explain why a question matters when it is not obvious.** "Whether an
  account is aggregator-fed decides whether anything can verify its
  transactions are complete" gets a better answer than "balance source?".
- **Write as you go.** Do not collect forty answers and write one file at the
  end; you will lose some. Edit `data/config/household.yaml`, then
  `accounts.yaml`, as sections complete.
- **Never write into the public repository.** If you find yourself editing
  anything outside `data/` during the interview, stop.

Configuration files and what belongs in each:

| File | Holds | Spec |
|---|---|---|
| `data/config/household.yaml` | people, currency, jurisdictions, filing status | §11 |
| `data/config/accounts.yaml` | every account, and therefore the ledger account tree | §11, §9 |
| `data/config/employers.yaml` | employers, stub coverage, pay-stub label maps | §9.6, §11 |
| `data/config/plaid.yaml` | aggregator item/account ids mapped to slugs | §11 |

Each template documents its own fields inline. Read the file before editing it.

### The two questions people get wrong

1. **`owner` is identity, nothing more.** `self`, `spouse`, or `joint` answers
   *whose* account this is, which matters for tax documents and per-person
   attributes like HSA limits. The system does not classify property as marital
   or separate (§9.9), so there is no second ownership axis to get confused.
2. **`balance-assertions`.** `asserted` means a document exists that states a
   period-end balance. If the only source is an aggregator feed, there is no such
   document, and the honest answer is `waived` with a reason. Guessing `asserted`
   here means the ledger will fail to reconcile later for a reason nobody can
   see.
3. **`booking-method`.** It must match what the *institution* actually does when
   shares are sold, or ledger cost basis will disagree with the 1099-B. Valid
   values are Beancount v3's own: `NONE`, `STRICT`, `FIFO`, `LIFO`, `HIFO`,
   `AVERAGE`. Mutual funds are usually `AVERAGE`. When genuinely unknown, say so
   and leave it — do not pick one.

## Step 5 — Validate

```bash
scripts/pf check
```

Four things must pass: the repository boundary, configuration, schemas, and the
ledger. `check --config` names the exact fields still unanswered; `check --ledger`
regenerates `accounts.beancount` and runs real `bean-check`.

If bean-check fails on generated output, **the configuration is wrong, not
Beancount.** Read the error against `data/ledger/accounts.beancount`; the usual
causes are an account name Beancount cannot parse, a booking method it does not
know, or a commodity used before it is declared. Fix `accounts.yaml`, never the
generated file.

Iterate until `pf check` is green or every remaining failure is a field the user
consciously deferred. Report which is which.

## Step 6 — Commit the private repository

The public repository is committed by its own workflow. `data/` needs its first
commit here:

```bash
git -C data status --short
git -C data add -A
git -C data commit -m "Bootstrap the data tree and record household configuration

<one paragraph on what was decided and why — which employers have no stubs,
which accounts cannot be balance-verified, which coverage gaps are unrecoverable>"
```

The message must explain the *decisions*, because this history is the audit
trail for the record itself: when a fact was recorded, and on what evidence.
"Add config" is not acceptable here.

Confirm before committing that `git -C data status` shows nothing under `raw/`,
`inbox/`, or `derived/`. If it does, the private `.gitignore` is broken — fix
that first and say so.

## Step 7 — Hand off

Tell the user plainly:

- what is now in place (tree, private repo, configuration, validated ledger);
- which fields are still unanswered and what each one blocks;
- that **no documents have been ingested** — registration and extraction are
  separate work, and until then the ledger is an empty, valid skeleton;
- that `data/raw/` has no backup yet, and §5.4 requires at least one copy
  outside the NAS before real documents arrive. This is the single most
  consequential unmet requirement, and it is easy to forget because nothing
  errors about it.

## Portability notes for someone reusing this repository

- **US and USD are assumed**, in the specification (§9.1), the tax vocabularies,
  and the form names in `reference/`. A household outside the US can use the
  tiering, the registry, the provenance chain, and the ledger structure — those
  are general — but must amend §9.1 for currency and replace the tax sections
  before the tax record means anything.
- **Two people, `self` and `spouse`** is baked into §1 and the schemas. A
  different household shape is a specification change, not a configuration edit.
- **Marital property is not modelled at all.** The system records who holds an
  account and stops there (§9.9). A household that needs separate-versus-marital
  tracing must restore it in the specification first; see §16 for what was
  removed and what a restoration would require.
- **`FINANCE_DATA_ROOT`** relocates the data root if `data/` should not live
  inside the working tree.

## Failure modes worth recognizing

| Symptom | Cause |
|---|---|
| `check-ignore` says data/ is not ignored | The rule is `data/` and the directory does not exist yet — that is fine; the preflight tests the trailing-slash form for exactly this reason |
| `bean-check` says a glob matches no files | The `_placeholder.beancount` files were deleted; restore them or add real files |
| `bean-check` "Invalid booking method" | A value outside v3's set; see the three questions above |
| `pf` says `No module named yaml` | The venv is missing or `PYTHON` points elsewhere; run Step 2 |
| The pre-commit hook blocks a commit | The leak check found a digit run. If it is synthetic, add the exact string to `leakcheck.allow` with a comment saying what it is. Do not use `--no-verify` to move real data through |
| `data/` is a plain folder, not a repo | Someone created it by hand. `pf bootstrap` will `git init` it, but check first that nothing in it was meant to be tracked elsewhere |
