#!/usr/bin/env bash
# Cron entrypoint for the financial data pipeline.
#
# One run does, in order:
#
#   1. register   anything sitting in inbox/ becomes a raw document + registry record
#   2. triage     derivable judgment fields are filled and complete records finalize
#   3. extract    every registered document is transcribed into T1
#   4. audit      extracted figures are checked; anything certainly wrong is quarantined
#   5. generate   the ledger is rebuilt from T1 and configuration
#   6. check      the §13 invariants are verified
#   7. commit     the private data repository records what this run did
#
# Triage sits between register and extract because registration deliberately
# stages records with unfilled markers and extraction refuses them. Without that
# stage a cron run would register new documents forever and never process one.
#
# Design constraints, in order of importance:
#
#   * It must be safe to run unattended. No prompts, no interactive fallback, and
#     a failure at any stage is recorded rather than swallowed.
#   * It must be idempotent. Running it twice in a row changes nothing the second
#     time, so a retry after a crash is not a special case.
#   * It must not lose work if a middle stage dies. Stages 1-4 write as they go and
#     stage 6 commits whatever exists, so a partial run leaves a valid, if
#     incomplete, state — never a half-written ledger presented as a finished one.
#   * Its output must survive cron, which discards stdout. Everything goes to a log
#     file and the data repo's git history.
#
# Exit codes: 0 clean, 1 findings exist that need attention, 2 the run itself
# failed. A cron mail on non-zero is the intended alerting path.
#
#   scripts/run-pipeline.sh                 # full run
#   scripts/run-pipeline.sh --dry-run       # report, change nothing
#   scripts/run-pipeline.sh --skip-register # start from whatever is already registered

set -uo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
PF="$REPO_ROOT/scripts/pf"

DRY_RUN=0
SKIP_REGISTER=0
for arg in "$@"; do
  case "$arg" in
    --dry-run)      DRY_RUN=1 ;;
    --skip-register) SKIP_REGISTER=1 ;;
    -h|--help)      sed -n '2,32p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *)              echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

# Resolve the data root the same way the CLI does, so the log and lock live with
# the data rather than in /tmp where a reboot erases them.
DATA_ROOT="$(cd -- "$REPO_ROOT" && "$REPO_ROOT/.venv/bin/python" - <<'PY' 2>/dev/null
import sys; sys.path.insert(0, "src")
from personal_finance.paths import resolve_roots
print(resolve_roots().data)
PY
)"
[ -n "$DATA_ROOT" ] || DATA_ROOT="$REPO_ROOT/data"

# Logs live inside the data root so they survive with the data, but they are
# gitignored there: committing them means every cron run adds a file to history,
# which grows forever and buries the records that matter (raw documents, config,
# the ledger) under machine chatter nobody reads.
LOG_DIR="$DATA_ROOT/logs"
LOCK_FILE="$DATA_ROOT/.pipeline.lock"
mkdir -p "$LOG_DIR" 2>/dev/null || LOG_DIR="${TMPDIR:-/tmp}"
if [ -d "$DATA_ROOT/.git" ]; then
  grep -qx "logs/" "$DATA_ROOT/.gitignore" 2>/dev/null || echo "logs/" >> "$DATA_ROOT/.gitignore"
fi
# Keep at most 30 runs; a year of daily cron would otherwise accumulate quietly.
ls -1t "$LOG_DIR"/pipeline-*.log 2>/dev/null | tail -n +31 | xargs -r rm -f
LOG_FILE="$LOG_DIR/pipeline-$(date -u +%Y%m%dT%H%M%SZ).log"

log() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" | tee -a "$LOG_FILE"; }

# An overlapping run would have two processes writing the same generated files.
# A stale lock from a killed run is more annoying than a concurrent run, so the
# lock records its pid and is broken when that pid is gone.
if ! ( set -o noclobber; echo "$$" > "$LOCK_FILE" ) 2>/dev/null; then
  existing="$(cat "$LOCK_FILE" 2>/dev/null || echo '')"
  if [ -n "$existing" ] && kill -0 "$existing" 2>/dev/null; then
    log "ABORT: another pipeline run is active (pid $existing)"
    exit 2
  fi
  log "breaking stale lock from pid ${existing:-unknown}"
  echo "$$" > "$LOCK_FILE"
fi
trap 'rm -f "$LOCK_FILE"' EXIT

# Secrets. Sourced rather than parsed because this file is shell by convention and
# the pipeline needs the variables exported for the child `pf` processes. The
# alternative — requiring them in the crontab — fails silently on every machine
# where someone edits the schedule and forgets.
SECRETS_FILE="$DATA_ROOT/secrets/env"
if [ -f "$SECRETS_FILE" ]; then
  # shellcheck disable=SC1090
  set -a; . "$SECRETS_FILE"; set +a
  log "secrets: loaded $SECRETS_FILE"
else
  log "secrets: no $SECRETS_FILE; any stage needing a key will report it"
fi
if [ -n "${PF_AUDIT_API_KEY:-}" ]; then
  log "semantic tier: key present"
else
  log "semantic tier: no key; the audit will report that the tier did not run"
fi

log "pipeline start (repo=$REPO_ROOT data=$DATA_ROOT dry_run=$DRY_RUN)"

STAGE_STATUS=()
FAILED=0
NEEDS_ATTENTION=0

run_stage() {
  local name="$1"; shift
  log "--- $name"
  if [ "$DRY_RUN" = "1" ] && [ "${NO_DRY:-0}" = "0" ]; then
    log "    skipped (--dry-run)"
    STAGE_STATUS+=("$name:dry")
    return 0
  fi
  local output status
  output="$("$@" 2>&1)"; status=$?
  printf '%s\n' "$output" >> "$LOG_FILE"
  if [ "$status" -eq 0 ]; then
    log "    ok"
    STAGE_STATUS+=("$name:ok")
  elif [ "$status" -eq 1 ]; then
    # 1 means "ran fine, found something". Different from a crash, and the
    # distinction is the whole point: a finding is information, a crash is not.
    log "    findings (exit 1)"
    printf '%s\n' "$output" | sed 's/^/    | /' | tail -25 | tee -a "$LOG_FILE"
    STAGE_STATUS+=("$name:findings")
    NEEDS_ATTENTION=1
  else
    log "    FAILED (exit $status)"
    printf '%s\n' "$output" | sed 's/^/    | /' | tail -25 | tee -a "$LOG_FILE"
    STAGE_STATUS+=("$name:failed")
    FAILED=1
  fi
  return 0
}

if [ "$SKIP_REGISTER" = "0" ]; then
  run_stage "register" "$PF" register
else
  log "--- register (skipped)"
fi
if [ "$SKIP_REGISTER" = "0" ]; then
  # A non-zero here means some records still need a human. That is a finding, not
  # a crash, and the run continues: the documents that could be triaged proceed.
  run_stage "triage" "$PF" triage
fi
run_stage "extract" "$PF" extract --all
# The security directory is built from what extraction just produced, then
# extraction runs again so statement holdings can be resolved to tickers. This is
# a fixed point, not a workaround: the bulk holdings export (a CSV) is the only
# document that pairs a fund name with its ticker, and it has to be read before the
# PDFs that name positions in words alone can be resolved. The second pass is a no-op
# once the directory is current, so a steady-state run costs nothing extra.
run_stage "securities" "$PF" securities --write
run_stage "extract" "$PF" extract --all
# audit runs before generate on purpose: quarantining after generation would leave
# the ledger holding a figure the audit had already condemned.
run_stage "audit" "$PF" audit
run_stage "generate" "$PF" generate
# The full check, not `check --invariants`: the invariants are structural and
# would pass on a ledger that beancount itself rejects. A cron job that verified
# only the invariants reported CLEAN while bean-check was failing underneath.
NO_DRY=1 run_stage "check" "$PF" check

# --- commit whatever this run produced ------------------------------------------
if [ "$DRY_RUN" = "0" ] && git -C "$DATA_ROOT" rev-parse --git-dir >/dev/null 2>&1; then
  git -C "$DATA_ROOT" add -A >/dev/null 2>&1
  if ! git -C "$DATA_ROOT" diff --cached --quiet; then
    git -C "$DATA_ROOT" -c user.name="pipeline" -c user.email="pipeline@localhost" \
      commit -q -F - <<MSG
pipeline run $(date -u +%Y-%m-%dT%H:%M:%SZ)

stages: ${STAGE_STATUS[*]}
log: $(basename "$LOG_FILE")
MSG
    log "committed data-repo changes"
  else
    log "no changes to commit"
  fi
fi

log "--- stages: ${STAGE_STATUS[*]}"
if [ "$FAILED" = "1" ]; then
  log "PIPELINE FAILED — see $LOG_FILE"
  exit 2
fi
if [ "$NEEDS_ATTENTION" = "1" ]; then
  log "PIPELINE COMPLETED WITH FINDINGS — see $LOG_FILE and review-queue.json"
  exit 1
fi
log "PIPELINE CLEAN"
exit 0
