"""The single-page UI (served at /). No external dependencies.

Information architecture for day-to-day use:

- **Dashboard** (default) — the glance view: money in/out, top categories,
  recent rows with their categories, what needs review, transfer health.
- **Top-right actions** — environment switch, Accounts, Rules, Review,
  Sync now.
- **Accounts** — management: your banks, add a bank, beancount mapping.
- **Rules** — user rules (edit/add with amount conditions) + the bundled
  defaults (read-only) + a live preview against real recent rows.
- **Review** — the edge-case queue: rows nothing categorized, and
  unpaired transfer legs. One click creates the rule; the pipeline
  recomputes the whole dataset with it.
- **Sync / Ledger** — the machinery: cursor sync, backfill, recompute,
  the raw-log stats, and the generated files.
"""

PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>beangulp · plaid</title>
<style>
  :root { color-scheme: light dark; --accent:#2563eb; --ok:#1a7f37; --err:#b42318;
          --warn:#8a6d00; --line:#8884; }
  * { box-sizing: border-box; }
  body { font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
         max-width: 64rem; margin: 0 auto; padding: 1.5rem 1.25rem 3rem;
         line-height: 1.5; }
  header { display: flex; align-items: baseline; justify-content: space-between;
           flex-wrap: wrap; gap: .75rem; margin-bottom: .75rem; }
  .hdr-actions { display: flex; align-items: center; gap: .5rem; flex-wrap: wrap; }
  h1 { font-size: 1.3rem; margin: 0; }
  h1 small { font-weight: 400; opacity: .6; font-size: .8rem; }
  .envtoggle { display: inline-flex; border: 1px solid var(--line); border-radius: 99px;
               overflow: hidden; }
  .envtoggle button { font: inherit; font-size: .85rem; padding: .35rem .9rem;
                      border: 0; background: transparent; cursor: pointer; opacity: .6; }
  .envtoggle button.on { background: var(--accent); color: #fff; opacity: 1; }
  nav { display: flex; gap: .25rem; border-bottom: 1px solid var(--line);
        margin-bottom: 1.25rem; flex-wrap: wrap; }
  nav button { font: inherit; font-size: .9rem; padding: .5rem .9rem; border: 0;
               background: transparent; cursor: pointer; color: inherit; opacity: .65;
               border-bottom: 2px solid transparent; margin-bottom: -1px; }
  nav button.on { opacity: 1; border-bottom-color: var(--accent); font-weight: 600; }
  section.view { display: none; }
  section.view.on { display: block; animation: fade .25s ease-out; }
  @keyframes fade { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; } }
  .card { border: 1px solid var(--line); border-radius: 12px; padding: 1.1rem 1.25rem;
          margin: 0 0 1rem; }
  .card h3 { margin: 0 0 .6rem; font-size: 1rem; }
  .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; }
  @media (max-width: 50rem) { .grid2 { grid-template-columns: 1fr; } }
  .grid2 > .card { margin-bottom: 0; }
  button.act { font: inherit; padding: .55rem 1rem; border-radius: 8px;
               border: 1px solid transparent; background: var(--accent); color: #fff;
               cursor: pointer; }
  button.act:disabled { opacity: .5; cursor: default; }
  button.ghost { font: inherit; padding: .5rem .9rem; border-radius: 8px;
                 border: 1px solid var(--line); background: transparent;
                 color: inherit; cursor: pointer; }
  button.ghost.danger { border-color: var(--err); color: var(--err); }
  button.mini { font: inherit; font-size: .78rem; padding: .2rem .55rem;
                border-radius: 6px; border: 1px solid var(--line);
                background: transparent; color: inherit; cursor: pointer; }
  a.linkbtn { display: inline-block; font: inherit; padding: .55rem 1rem;
              border-radius: 8px; background: #111; color: #fff;
              text-decoration: none; }
  .status { font-variant-numeric: tabular-nums; font-size: .92rem; }
  .ok { color: var(--ok); } .err { color: var(--err); } .wait { color: var(--warn); }
  .muted { opacity: .65; font-size: .88rem; }
  code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  code { background: #8882; padding: .08rem .35rem; border-radius: 4px; font-size: .85em; }
  pre.ledger { background: #14161c; color: #dfe3ea; padding: 1rem; border-radius: 10px;
        overflow-x: auto; font-size: .8rem; line-height: 1.55; max-height: 30rem; }
  pre.cron { background: #8882; padding: .7rem .9rem; border-radius: 8px;
             font-size: .8rem; overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: .9rem; }
  th, td { text-align: left; padding: .5rem .6rem; border-bottom: 1px solid var(--line);
           vertical-align: middle; }
  th { font-size: .75rem; text-transform: uppercase; letter-spacing: .06em; opacity: .7; }
  input[type=text], input[type=date], input[list] { font: inherit; font-size: .85rem;
                     padding: .35rem .5rem; border: 1px solid var(--line);
                     border-radius: 6px; }
  td input { min-width: 14rem; }
  .row { display: flex; gap: .75rem; align-items: center; flex-wrap: wrap; }
  .kv { font-size: .88rem; }
  .kv b { font-variant-numeric: tabular-nums; }
  .chip { display: inline-flex; align-items: center; gap: .4rem; border: 1px solid var(--line);
          border-radius: 99px; padding: .25rem .7rem; margin: .15rem .3rem .15rem 0;
          font-size: .85rem; }
  .filelist { list-style: none; margin: 0 0 .8rem; padding: 0; }
  .filelist li { padding: .4rem .6rem; border: 1px solid var(--line); border-radius: 8px;
                 margin-bottom: .35rem; font-size: .88rem; cursor: pointer;
                 display: flex; justify-content: space-between; gap: 1rem; }
  .filelist li:hover { border-color: var(--accent); }
  .filelist li.cur { border-color: var(--accent); background: #2563eb11; }
  .attention { border: 1px solid var(--warn); background: #8a6d0011; border-radius: 10px;
               padding: .6rem 1rem; margin: 0 0 1rem; font-size: .92rem; }
  .attention a { color: var(--warn); font-weight: 600; }
  /* dashboard widgets */
  .big { font-size: 1.5rem; font-weight: 650; font-variant-numeric: tabular-nums; }
  .catbar { display: grid; grid-template-columns: 9rem 1fr 4.5rem; gap: .6rem;
            align-items: center; font-size: .85rem; margin: .3rem 0; }
  .catbar .bar { height: .55rem; border-radius: 4px; background: var(--accent);
                 opacity: .75; min-width: 2px; }
  .catbar .amt { text-align: right; font-variant-numeric: tabular-nums; }
  .txrow { display: grid; grid-template-columns: 5.2rem 1fr auto auto; gap: .6rem;
           align-items: baseline; padding: .35rem 0; border-bottom: 1px solid var(--line);
           font-size: .87rem; }
  .txrow:last-child { border-bottom: 0; }
  .txrow .amt { font-variant-numeric: tabular-nums; white-space: nowrap; }
  .txrow .amt.neg { color: inherit; }
  .badge { display: inline-block; font-size: .72rem; padding: .08rem .5rem;
           border-radius: 99px; border: 1px solid var(--line); white-space: nowrap; }
  .badge.cat { border-color: var(--ok); color: var(--ok); background: #1a7f3711; }
  .badge.nocat { border-color: var(--warn); color: var(--warn); background: #8a6d0011; }
  .badge.transfer { border-color: var(--accent); color: var(--accent); background: #2563eb11; }
  .badge.income { border-color: var(--ok); color: var(--ok); }
  .badge.default { opacity: .75; }
  .preview { border: 1px solid var(--line); border-radius: 10px; overflow: hidden;
             display: flex; flex-direction: column; }
  .preview-head { padding: .6rem .9rem; font-size: .85rem; border-bottom: 1px solid var(--line);
                  background: #8881; display: flex; justify-content: space-between; gap: 1rem; }
  .preview-list { overflow-y: auto; max-height: 34rem; }
  .prow { padding: .5rem .9rem; border-bottom: 1px solid var(--line); font-size: .85rem; }
  .prow:last-child { border-bottom: 0; }
  #spendDialog[hidden] { display: none !important; }
.prow .desc { font-weight: 500; }
  .prow .meta { opacity: .6; font-size: .78rem; font-variant-numeric: tabular-nums; }
  footer { margin-top: 2rem; font-size: .8rem; opacity: .6;
           font-variant-numeric: tabular-nums; }
</style>
<script src="/static/echarts.min.js"></script>
</head>
<body>
<header>
  <h1>beangulp · plaid <small>personal finance</small></h1>
  <div class="hdr-actions">
    <div class="envtoggle" id="envtoggle">
      <button data-env="sandbox">sandbox</button>
      <button data-env="production" class="on">production</button>
    </div>
    <button class="ghost" onclick="showTab('accounts')">Accounts</button>
    <button class="ghost" onclick="showTab('rules')">Rules</button>
    <button class="ghost" onclick="showTab('review')" id="hdrReview">Review</button>
    <button class="act" id="hdrSync" onclick="hdrSync()">Sync now</button>
    <span class="status" id="hdrSyncStatus"></span>
  </div>
</header>

<nav id="tabs">
  <button data-tab="dashboard" class="on">Dashboard</button>
  <button data-tab="spending">Spending</button>
  <button data-tab="accounts">Accounts</button>
  <button data-tab="rules">Rules</button>
  <button data-tab="review">Review</button>
  <button data-tab="transfers">Transfers</button>
  <button data-tab="sync">Sync</button>
  <button data-tab="ledger">Ledger</button>
</nav>

<!-- DASHBOARD -->
<section id="tab-dashboard" class="view on">
  <div id="attention" class="attention" hidden></div>
  <div id="dashEmpty" class="card" hidden>
    <h3>Welcome</h3>
    <p class="kv">No data in <b id="dashEnvName"></b> yet.</p>
    <div class="row">
      <button class="act" onclick="showTab('accounts')">Add your first bank</button>
      <button class="ghost" onclick="backfill()">Import full history</button>
    </div>
  </div>
  <div id="dashBody" hidden>
    <div class="grid2" style="margin-bottom:1rem">
      <div class="card">
        <h3>Overview</h3>
        <div id="dashOverview"></div>
      </div>
      <div class="card">
        <h3>Top categories</h3>
        <div id="dashCategories"></div>
      </div>
    </div>
    <div class="grid2" style="margin-bottom:1rem">
      <div class="card">
        <div class="row" style="justify-content:space-between">
          <h3 style="margin:0">Recent activity</h3>
          <button class="ghost" onclick="showTab('ledger')">Ledger</button>
        </div>
        <div id="dashRecent"></div>
      </div>
      <div>
        <div class="card">
          <div class="row" style="justify-content:space-between">
            <h3 style="margin:0">Needs review</h3>
            <button class="ghost" onclick="showTab('review')">Open queue</button>
          </div>
          <div id="dashReview"></div>
        </div>
        <div class="card">
          <h3>Transfers</h3>
          <div id="dashTransfers" class="kv"></div>
        </div>
        <div class="card">
          <h3>Reconciliation</h3>
          <div id="dashRecon" class="kv"></div>
        </div>
      </div>
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:1rem;margin-bottom:1rem">
      <div class="card">
        <h3>Cash flow (monthly)</h3>
        <div id="dashCashflow" class="kv"></div>
      </div>
      <div class="card">
        <h3>Net worth</h3>
        <div id="dashNetworth" class="kv"></div>
        <div id="dashNwChart" style="width:100%;height:170px"></div>
      </div>
      <div class="card">
        <h3>Portfolio (by cost)</h3>
        <div id="dashPortfolio" style="width:100%;height:250px"></div>
      </div>
    </div>
    <div class="card">
      <div class="row" style="justify-content:space-between">
        <h3 style="margin:0">Connections &amp; data</h3>
        <div class="row">
          <button class="ghost" onclick="showTab('accounts')">Manage</button>
          <button class="ghost" onclick="showTab('sync')">Pipeline</button>
        </div>
      </div>
      <div id="dashItems" class="kv"></div>
    </div>
  </div>
</section>

<!-- TRANSFERS (unpaired legs) -->
<section id="tab-transfers" class="view">
  <div class="card" style="margin-bottom:1rem">
    <h3>Unpaired legs</h3>
    <p class="muted" style="font-size:.85em;margin-top:0">
      One side of a transfer whose counterparty the matcher could not
      find. <b>Pair</b> two legs (same amount, opposite direction) to
      render them as one direct transfer. <b>One-sided</b> acknowledges
      a leg with no visible counterparty — family money, an unlinked
      card's autopay — it stops counting as an open leg.
    </p>
    <div id="transferUnpaired"></div>
  </div>
  <div class="card">
    <h3>One-sided (acknowledged)</h3>
    <div id="transferOneSided"></div>
  </div>
</section>

<!-- SPENDING (charts) -->
<section id="tab-spending" class="view">
  <div class="card" style="margin-bottom:1rem">
    <div class="row" style="justify-content:space-between;align-items:center">
      <h3 style="margin:0">Spending by category</h3>
      <label class="muted" style="font-size:.85rem">
        <input type="checkbox" id="spendInv" onchange="loadSpending()">
        include investment spending (fund purchases + fees in 401k/IRA)
      </label>
    </div>
  </div>
  <div class="card" style="margin-bottom:1rem">
    <div class="muted" style="font-size:.8em;margin-bottom:.3rem">
      Click a cell for the complete transaction history</div>
    <div id="spendTreemap" style="width:100%;height:440px"></div>
  </div>
  <div class="card">
    <div id="spendLines" style="width:100%;height:400px"></div>
  </div>
</section>

<!-- category transaction dialog -->
<div id="spendDialog" hidden
     style="position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:50;
            display:flex;align-items:center;justify-content:center">
  <div style="background:var(--card,#fff);border:1px solid var(--line,#ddd);
              border-radius:10px;max-width:760px;width:92%;max-height:82vh;
              display:flex;flex-direction:column">
    <div class="row" style="justify-content:space-between;padding:1rem 1rem .4rem">
      <h3 id="spendDialogTitle" style="margin:0"></h3>
      <button class="ghost" onclick="closeSpendDialog()">close ✕</button>
    </div>
    <div id="spendDialogBody" style="overflow:auto;padding:0 1rem 1rem">
    </div>
  </div>
</div>

<!-- ACCOUNTS (management) -->
<section id="tab-accounts" class="view">
  <div class="card">
    <h3>Your banks</h3>
    <div id="itemsList"></div>
    <p class="muted" style="margin-top:.6rem">Disconnecting a bank clears its stored
      token, cursor, and account cache (the raw log and generated files are kept).
      The Plaid item itself is removed in the Plaid dashboard if ever needed.</p>
  </div>
  <div class="card" id="addBankCard">
    <h3>Add a bank</h3>
    <div class="row">
      <input type="text" id="products" value="transactions" style="width:13rem"
             title="comma-separated: transactions,investments,liabilities">
      <button class="act" id="startBtn" onclick="startLink()">Start Plaid Link</button>
      <span class="status" id="startStatus"></span>
    </div>
    <p class="muted">Products: <code>transactions</code> (add <code>investments</code>,
       <code>liabilities</code> for card and loan accounts). The link is single-use and
       expires in 30 minutes. Plaid hosts the login page. You can log into
       <b>several institutions in one session</b>; each becomes its own connection.</p>
    <div id="linkCard" hidden>
      <div class="row" style="margin-top:.5rem">
        <a class="linkbtn" id="linkUrl" target="_blank" rel="noopener">Open Plaid Link</a>
        <span class="status wait" id="waitStatus">Waiting… (auto-detects)</span>
        <span class="muted" id="linkExpires"></span>
      </div>
      <details style="margin-top:.8rem">
        <summary class="muted">Fallback: paste the public token</summary>
        <div class="row" style="margin-top:.5rem">
          <textarea id="pt" rows="2" placeholder="public_token…"
                    style="width:22rem;font:inherit;padding:.5rem;border:1px solid var(--line);border-radius:6px"></textarea>
          <button class="ghost" onclick="exchangeManual()">Exchange</button>
          <span class="status" id="manualStatus"></span>
        </div>
      </details>
    </div>
  </div>
  <div class="card">
    <div class="row" style="justify-content:space-between">
      <h3 style="margin:0">Accounts &amp; beancount mapping</h3>
      <div class="row">
        <button class="ghost" onclick="initMap()">Draft paths for unmapped</button>
        <button class="ghost" onclick="loadAccounts()">Reload</button>
      </div>
    </div>
    <p class="status" id="accountsStatus" style="margin:.6rem 0"></p>
    <table id="accountsTable" hidden>
      <thead><tr><th>Account</th><th>Bank</th><th>Mask</th><th>Type</th>
      <th>Balance</th><th>Beancount path</th><th></th></tr></thead>
      <tbody></tbody>
    </table>
    <p class="muted" id="accountsHint" hidden>✓ All accounts mapped —
      <a href="#" onclick="showTab('sync');return false">run the pipeline →</a></p>
  </div>
</section>

<!-- RULES -->
<section id="tab-rules" class="view">
  <div class="grid2" style="align-items:start">
    <div>
      <div class="card">
        <h3>Your rules</h3>
        <p class="muted" style="margin-top:-.3rem">These win over the bundled
           defaults (first match wins). Add one when the review queue shows a
           payee you see often — or just use the queue's one-click button.</p>
        <table id="rulesTable">
          <thead><tr><th>Name</th><th>Match (regex)</th><th>Account</th><th>Bounds</th><th></th></tr></thead>
          <tbody></tbody>
        </table>
        <p class="muted" id="rulesEmpty">No rules of your own yet — the bundled
           defaults handle the common cases.</p>
      </div>
      <div class="card">
        <h3>Add a rule</h3>
        <div class="row">
          <input type="text" id="ruleName" placeholder="name (optional)" style="width:9rem">
          <input type="text" id="ruleMatch" placeholder="regex, e.g. (interest paid)"
                 style="width:13rem">
          <input type="text" id="ruleAccount" placeholder="e.g. Income:Interest"
                 style="width:11rem">
          <button class="act" onclick="addRule()">Add</button>
          <span class="status" id="ruleStatus"></span>
        </div>
        <div class="row" style="margin-top:.5rem">
          <label class="muted">amount ≤</label>
          <input type="text" id="ruleLte" placeholder="12.00 (optional)" style="width:7rem">
          <label class="muted">&gt;</label>
          <input type="text" id="ruleGt" placeholder="50.00 (optional)" style="width:7rem">
          <span class="muted">— e.g. gas station ≤ $12 → convenience store</span>
        </div>
        <p class="muted" style="margin-top:.6rem">First match wins, case-insensitive,
           tested against the full description. The preview on the right updates
           as you type (your draft rule is applied with top priority, as it would
           be after adding).</p>
      </div>
      <details class="card">
        <summary style="cursor:pointer"><b>Bundled defaults</b>
          <span class="muted">(applied after your rules — read-only)</span></summary>
        <table id="defaultsTable" style="margin-top:.6rem">
          <thead><tr><th>Name</th><th>Match</th><th>Account</th><th>Bounds</th></tr></thead>
          <tbody></tbody>
        </table>
      </details>
    </div>
    <div>
      <div class="preview">
        <div class="preview-head">
          <span><b>Live preview</b> — real recent rows</span>
          <span class="muted" id="previewCount"></span>
        </div>
        <div class="preview-list" id="previewList"></div>
      </div>
      <p class="muted" style="margin-top:.6rem">Matches your current rules — plus
         the rule you're drafting — against recent rows from the raw log. The
         server's matcher is authoritative at recompute time.</p>
      <div class="row" style="margin-top:.5rem">
        <input type="text" id="testSample" placeholder="test: paste a description…"
               style="width:16rem">
        <input type="text" id="testAmount" placeholder="$ (optional)" style="width:6rem">
        <button class="ghost" onclick="testRule()">Server test</button>
        <span class="status" id="testStatus"></span>
      </div>
    </div>
  </div>
</section>

<!-- REVIEW (the edge-case queue) -->
<section id="tab-review" class="view">
  <div class="card">
    <h3>Uncategorized rows</h3>
    <p class="muted" style="margin-top:-.3rem">Nothing matched — these book to
       <code>Uncategorized</code> until you decide. Pick a category and the rule
       is created and the whole dataset recomputed. <span id="reviewCount"></span></p>
    <div id="reviewList"></div>
  </div>
  <div class="card">
    <h3>Unpaired transfer legs</h3>
    <p class="muted" style="margin-top:-.3rem">Transfer rows with no matching
       partner in your data. Ones with a known destination (card payments,
       loan payments) post there directly; the rest sit in
       <code>Assets:InTransit</code> until the partner row appears.</p>
    <div id="unpairedList"></div>
  </div>
</section>

<!-- SYNC / PIPELINE -->
<section id="tab-sync" class="view">
  <div class="card">
    <h3>Pipeline</h3>
    <div class="row">
      <button class="act" id="syncBtn" onclick="runSync('cursor')">Fetch new rows</button>
      <button class="ghost" onclick="doRecompute()">Recompute (no API)</button>
      <button class="ghost" onclick="backfill()">Import full history</button>
      <span class="status" id="syncStatus"></span>
    </div>
    <p class="muted">Fetch appends Plaid's response to the <b>raw log</b>
       (append-only, never modified) and then recomputes. Recompute rebuilds
       everything — categories, transfer pairs, ledger — from raw log + your
       rules and account map, with no API calls: that's how a rule change
       applies to the entire history.</p>
    <div id="rawStats" class="kv" style="margin-top:.6rem"></div>
    <div id="syncResult" class="kv" style="margin-top:.8rem"></div>
  </div>
  <div class="card">
    <h3>Re-fetch a date range</h3>
    <div class="row">
      <input type="date" id="rangeStart">
      <button class="act" onclick="runSync('range')">Re-fetch range</button>
      <span class="status" id="rangeStatus"></span>
    </div>
    <p class="muted">Re-downloads a range into the raw log and recomputes — use
       this after adding rules to pick up rows that changed at the bank.</p>
  </div>
  <div class="card">
    <h3>On a schedule</h3>
    <p class="muted">Add this to crontab (daily at 06:30) once the flow looks right:</p>
    <pre class="cron" id="cronLine">—</pre>
  </div>
</section>

<!-- LEDGER -->
<section id="tab-ledger" class="view">
  <div class="card">
    <h3>Generated files</h3>
    <ul class="filelist" id="fileList"></ul>
    <p class="muted" id="ledgerFile"></p>
    <pre class="ledger" id="ledgerPre">—</pre>
    <p class="muted">The current ledger is recomputed from the raw log; the
       timestamped files are past snapshots. Validate with
       <code>bean-check &lt;file&gt;</code> (beancount 3.x).</p>
  </div>
</section>

<footer id="footer">—</footer>

<script>
let ENV = 'production';
let pollTimer = null;
let STATE = null;
let USER_RULES = [];
let RECENT = [];
const $ = id => document.getElementById(id);
const fmtMoney = v => {
  const n = Number(v);
  return n.toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
};
const esc = s => String(s ?? '').replace(/[&<>"']/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function showTab(name){
  document.querySelectorAll('#tabs button').forEach(b =>
    b.classList.toggle('on', b.dataset.tab === name));
  document.querySelectorAll('section.view').forEach(s =>
    s.classList.toggle('on', s.id === 'tab-' + name));
  if (name === 'dashboard') loadDashboard();
  if (name === 'spending') loadSpending();
  if (name === 'accounts') { loadItems(); loadAccounts(); }
  if (name === 'rules') { loadRules(); loadPreview(); }
  if (name === 'review') loadReview();
  if (name === 'transfers') loadTransfers();
  if (name === 'sync') loadCron();
  if (name === 'ledger') loadFiles();
}
document.querySelectorAll('#tabs button').forEach(b =>
  b.addEventListener('click', () => showTab(b.dataset.tab)));

function setEnv(env){
  ENV = env;
  document.querySelectorAll('#envtoggle button').forEach(b =>
    b.classList.toggle('on', b.dataset.env === env));
  poll();
  if (document.querySelector('section.view.on')?.id === 'tab-dashboard') loadDashboard();
}
document.querySelectorAll('#envtoggle button').forEach(b =>
  b.addEventListener('click', () => setEnv(b.dataset.env)));

async function api(path, body){
  const r = await fetch(path, {
    method: body ? 'POST' : 'GET',
    headers: {'Content-Type':'application/json'},
    body: body ? JSON.stringify(body) : undefined,
  });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}

/* --- state + link-session polling ------------------------------------------- */

async function poll(){
  let st;
  try { st = await api(`/status?env=${ENV}`); } catch(e){ return; }
  STATE = st;
  const s = st.link;
  $('startBtn').disabled = (s.state === 'waiting');
  if (s.state === 'waiting' && s.link_url){
    $('linkCard').hidden = false;
    $('linkUrl').href = s.link_url;
    $('waitStatus').textContent = 'Waiting for you to finish… (auto-detects)';
    $('waitStatus').className = 'status wait';
    $('linkExpires').textContent = s.expiration
      ? 'expires ' + new Date(s.expiration).toLocaleTimeString() : '';
    if (!pollTimer) pollTimer = setInterval(poll, 3000);
  } else {
    if (pollTimer){ clearInterval(pollTimer); pollTimer = null; }
    $('linkCard').hidden = (s.state !== 'expired' && s.state !== 'error');
    if (s.state === 'expired' || s.state === 'error'){
      $('waitStatus').textContent = (s.state === 'expired'
        ? 'Session expired — start a new one.' : 'Error: ' + (s.error || 'unknown'));
      $('waitStatus').className = 'status err';
    }
  }
  renderItems(st.items || []);
  const n = (st.items || []).length;
  $('footer').textContent =
    `env ${ENV} · ${n} connection${n === 1 ? '' : 's'}` +
    (n ? ' · ' + (st.items || []).map(i => i.institution || i.item_id).join(', ') : '');
}

function renderItems(items){
  const box = $('itemsList');
  if (!box) return;
  box.innerHTML = '';
  if (!items.length){
    box.innerHTML = '<span class="muted">No banks connected yet.</span>';
    return;
  }
  for (const it of items){
    const div = document.createElement('div');
    div.className = 'kv';
    div.style.marginBottom = '.5rem';
    div.innerHTML =
      `<span class="ok">✓</span> <b>${esc(it.institution || it.item_id)}</b>` +
      ` <span class="muted">· item ${esc(it.item_id)} · linked ${esc(it.linked || '?')} · ` +
      `${it.accounts} account(s) · cursor ${it.has_cursor ? 'set' : '—'}</span>` +
      ` <button class="mini" style="margin-left:.5rem" ` +
      `onclick="startUpdateLink('${esc(it.item_id)}')">add investments</button>` +
      ` <button class="mini" style="margin-left:.5rem" ` +
      `onclick="disconnect('${esc(it.item_id)}')">disconnect</button>`;
    box.appendChild(div);
  }
}

async function startLink(){
  const s = $('startStatus');
  s.textContent = 'creating session…'; s.className = 'status wait';
  try {
    await api('/link/start',
      {env: ENV, products: $('products').value.trim() || 'transactions'});
    s.textContent = 'ready — open the link below'; s.className = 'status ok';
    poll();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function startUpdateLink(item_id){
  const s = $('startStatus');
  s.textContent = 'creating update session…'; s.className = 'status wait';
  try {
    await api('/link/start',
      {env: ENV, item_id: item_id, additional_products: 'investments'});
    s.textContent = 'ready — open the link below (add investments to this bank)';
    s.className = 'status ok';
    poll();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function exchangeManual(){
  const pt = $('pt').value.trim();
  const s = $('manualStatus');
  if (!pt){ s.textContent = 'paste a token first'; return; }
  s.textContent = 'exchanging…'; s.className = 'status wait';
  try {
    await api('/link/exchange', {env: ENV, public_token: pt});
    s.textContent = 'connected ✓'; s.className = 'status ok';
    $('pt').value = '';
    poll();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function disconnect(item_id){
  if (!confirm('Disconnect this bank (clear its stored token, cursor, ' +
               'account cache)? The raw log and generated files are kept.')) return;
  try {
    await api('/disconnect', {env: ENV, item_id});
    poll();
  } catch(e){ alert(e.message); }
}

/* --- dashboard ---------------------------------------------------------------- */

async function loadDashboard(){
  let d;
  try { d = await api(`/dashboard?env=${ENV}`); } catch(e){ return; }
  const s = d.summary || {};
  const items = d.items || [];
  $('dashEnvName').textContent = ENV;
  $('dashEmpty').hidden = !!(d.raw && d.raw.current_rows);
  $('dashBody').hidden = !(d.raw && d.raw.current_rows);
  if (!d.raw || !d.raw.current_rows){
    $('attention').hidden = true;
    return;
  }

  // attention strip
  const unmapped = (d.accounts || []).filter(a => !a.mapped).length;
  const bits = [];
  if (unmapped) bits.push(`<a href="#" onclick="showTab('accounts');return false">${unmapped} account(s) unmapped →</a>`);
  if (d.review_count) bits.push(`<a href="#" onclick="showTab('review');return false">${d.review_count} row(s) need review →</a>`);
  if ((d.unpaired_transfers || []).length) bits.push(`<a href="#" onclick="showTab('review');return false">${d.unpaired_transfers.length} unpaired transfer leg(s) →</a>`);
  const att = $('attention');
  if (bits.length){
    att.innerHTML = '<b>Needs attention:</b> ' + bits.join(' &nbsp;·&nbsp; ');
    att.hidden = false;
  } else att.hidden = true;

  // overview
  const byCat = d.by_category || {};
  let spend = 0, income = 0;
  for (const [k, v] of Object.entries(byCat)){
    if (k.startsWith('Expenses:')) spend += Number(v);
    else if (k.startsWith('Income:')) income += Number(v);
  }
  $('dashOverview').innerHTML =
    `<div class="row" style="gap:2rem">` +
    `<div><div class="muted">spending (all time)</div><div class="big">−$${fmtMoney(spend)}</div></div>` +
    `<div><div class="muted">income (all time)</div><div class="big ok">+$${fmtMoney(income)}</div></div>` +
    `<div><div class="muted">rows</div><div class="big">${s.rows ?? 0}</div></div>` +
    `</div>` +
    `<div class="muted" style="margin-top:.5rem">` +
    `${s.posted ?? 0} posted · ${s.pending ?? 0} pending · ` +
    `${s.transfers_paired ?? 0} paired transfers · ` +
    `raw log: ${d.raw.batches} batch(es), ${d.raw.raw_rows} raw row(s)</div>` +
    (d.last_recompute ? `<div class="muted">last recompute ${new Date(d.last_recompute.at).toLocaleString()} (hash ${esc(d.last_recompute.hash)})</div>` : '');

  // top categories: pie + link to the Spending tab
  const cats = Object.entries(byCat)
    .filter(([k]) => k.startsWith('Expenses:'))
    .sort((a, b) => b[1] - a[1]);
  const top = cats.slice(0, 6);
  const restTotal = cats.slice(6).reduce((s, [, v]) => s + Number(v), 0);
  const pieData = top.map(([k, v]) => ({
    name: k.split(':').slice(1).join(':'), value: Number(v),
  }));
  if (restTotal > 0) pieData.push({ name: 'Other', value: restTotal });
  $('dashCategories').innerHTML =
    `<div id="dashCatPie" style="width:100%;height:230px"></div>` +
    `<div style="text-align:right"><a href="#"
      onclick="showTab('spending');return false"
      style="font-size:.85rem">more details →</a></div>`;
  if (pieData.length) {
    if (window.__dashPieChart) window.__dashPieChart.dispose();
    window.__dashPieChart = echarts.init($('dashCatPie'));
    window.__dashPieChart.setOption({
      tooltip: {
        trigger: 'item',
        formatter: p => `${esc(p.name)}<br>$${fmtMoney(p.value)} (${p.percent}%)`,
      },
      series: [{
        type: 'pie',
        radius: ['38%', '72%'],
        center: ['50%', '50%'],
        itemStyle: { borderRadius: 3, borderColor: 'var(--card,#fff)', borderWidth: 1 },
        label: { formatter: '{b}\n{d}%', fontSize: 10 },
        data: pieData,
      }],
    });
  }

  // recent
  $('dashRecent').innerHTML = (d.recent || []).length
    ? d.recent.slice(0, 15).map(txRow).join('')
    : '<span class="muted">no rows yet</span>';

  // review
  const rev = d.review_count || 0;
  $('dashReview').innerHTML = rev
    ? `<div class="wait"><b>${rev}</b> row(s) nothing categorized — ` +
      `<a href="#" onclick="showTab('review');return false">decide the edge cases →</a></div>`
    : '<div class="ok">✓ everything categorized</div>';

  // transfers
  const up = d.unpaired_transfers || [];
  $('dashTransfers').innerHTML =
    `<div>${s.transfers_paired ?? 0} paired (rendered as direct transfers)` +
    ` · <b>${up.length}</b> unpaired leg(s)</div>` +
    up.slice(0, 3).map(t =>
      `<div class="muted">· ${esc(t.date)} ${esc(t.name)} ${fmtMoney(t.amount)} ` +
      `(${esc(t.account_path)})</div>`).join('');

  // reconciliation: derived opening balances (ledger vs reported balance)
  const opens = d.openings || [];
  const oWarn = opens.filter(o => o.warning);
  $('dashRecon').innerHTML = opens.length
    ? `<div><b>${opens.length}</b> account(s) reconciled to reported balance via derived opening(s)</div>` +
      opens.slice(0, 3).map(o =>
        `<div class="muted">· ${esc(o.path)} opening ${fmtMoney(o.amount)} @ ${esc(o.date)} (reported ${fmtMoney(o.reported)})</div>`).join('') +
      (oWarn.length ? `<div class="err">⚠ ${oWarn.length} implausible opening(s) — check the report</div>` : '')
    : '<div class="muted">no balance snapshots yet (run a sync)</div>';

  // cash flow by month (newest last, so the latest month is at the bottom)
  const cf = d.cashflow || {};
  const cfMonths = Object.keys(cf).sort().slice(-6);
  $('dashCashflow').innerHTML = cfMonths.length
    ? cfMonths.map(m => {
        const row = cf[m];
        const inc = Number(row.income), exp = Number(row.expense_total);
        const net = Number(row.net);
        const top = Object.entries(row.expenses || []).slice(0, 2)
          .map(([k, v]) => `${esc(k)} $${fmtMoney(Number(v))}`).join(' · ');
        return `<div class="row" style="justify-content:space-between">` +
          `<div><b>${esc(m)}</b><div class="muted" style="font-size:.8em">${top}</div></div>` +
          `<div style="text-align:right">` +
          `<span class="income">+$${fmtMoney(inc)}</span> ` +
          `<span style="color:var(--neg,#c66)">−$${fmtMoney(exp)}</span>` +
          `<div class="muted" style="font-size:.8em">net ${net >= 0 ? '+' : '−'}$${fmtMoney(Math.abs(net))}</div></div></div>`;
      }).join('')
    : '<div class="muted">no categorized activity yet</div>';

  // net worth: latest point + trend line of the reported-balance series
  const nw = d.networth || [];
  if (nw.length) {
    const last = nw[nw.length - 1];
    $('dashNetworth').innerHTML =
      `<div class="row" style="justify-content:space-between;align-items:baseline">` +
      `<b style="font-size:1.3em">$${fmtMoney(Number(last.total))}</b>` +
      `<span class="muted">${esc(last.date)} · ${last.accounts} account(s)</span></div>` +
      `<div class="muted" style="font-size:.75em">${nw.length} reported-balance point(s) since first sync</div>`;
    if (window.__nwChart) window.__nwChart.dispose();
    window.__nwChart = echarts.init($('dashNwChart'));
    window.__nwChart.setOption({
      grid: { left: 52, right: 8, top: 8, bottom: 20 },
      tooltip: {
        trigger: 'axis',
        formatter: p => `${esc(p[0].axisValue)}<br>$${fmtMoney(p[0].value)}`,
      },
      xAxis: {
        type: 'category',
        data: nw.map(p => p.date),
        boundaryGap: false,
        axisLabel: { fontSize: 9 },
      },
      yAxis: {
        type: 'value',
        axisLabel: {
          fontSize: 9,
          formatter: v => '$' + Math.round(v / 1000) + 'k',
        },
      },
      series: [{
        type: 'line',
        data: nw.map(p => Number(p.total)),
        showSymbol: false,
        lineStyle: { width: 2, color: '#2e7d32' },
        areaStyle: { opacity: 0.08, color: '#2e7d32' },
      }],
    });
  } else {
    $('dashNetworth').innerHTML =
      '<div class="muted">no balance snapshots yet (run a sync)</div>';
  }

  // portfolio allocation by net invested cost (purchases − sales per fund)
  const pf = d.portfolio || [];
  if (pf.length) {
    if (window.__pfChart) window.__pfChart.dispose();
    window.__pfChart = echarts.init($('dashPortfolio'));
    window.__pfChart.setOption({
      tooltip: {
        trigger: 'item',
        formatter: p =>
          `<b>${esc(p.name)}</b><br>$${fmtMoney(p.value)} (${p.percent}%)`,
      },
      series: [{
        type: 'pie',
        radius: ['34%', '68%'],
        center: ['50%', '50%'],
        itemStyle: { borderRadius: 3, borderColor: 'var(--card,#fff)', borderWidth: 1 },
        label: { formatter: '{b}\n{d}%', fontSize: 9 },
        data: pf.map(x => ({ name: x.security, value: Number(x.net_cost) })),
      }],
    });
  } else {
    $('dashPortfolio').innerHTML =
      '<div class="muted" style="padding-top:4rem;text-align:center">no fund-level activity yet</div>';
  }

  // connections + data
  const di = $('dashItems');
  const tf = d.truthifi || {};
  di.innerHTML = (items || []).map(it =>
    `<span class="ok">✓</span> <b>${esc(it.institution || it.item_id)}</b> ` +
    `<span class="muted">· ${it.accounts} account(s) · linked ${esc(it.linked || '?')}</span>  `
  ).join('')
    + (tf.connected
      ? `<div style="margin-top:.4rem"><span class="ok">✓</span> <b>Truthifi</b> ` +
        `<span class="muted">· connected (Fidelity data source)</span></div>`
      : `<div style="margin-top:.4rem"><b>Truthifi</b> ` +
        `<span class="muted">· data source for accounts Plaid can't reach (e.g. Fidelity)</span> ` +
        `<a href="/truthifi/login" style="margin-left:.5rem">Connect →</a></div>`);
}

function txRow(r){
  const amt = Number(r.amount);
  const label = r.kind === 'transfer-paired' ? 'paired transfer'
    : r.kind === 'transfer' ? 'transfer'
    : r.category ? r.category.split(':').slice(1).join(':') : 'Uncategorized';
  const cls = r.kind === 'transfer-paired' || r.kind === 'transfer' ? 'transfer'
    : (r.category && r.category.startsWith('Income:')) ? 'income'
    : r.category ? 'cat' : 'nocat';
  const src = r.rule_source === 'default' ? ' (default)' : '';
  return `<div class="txrow">` +
    `<span class="muted">${esc((r.date || '').slice(0, 10))}</span>` +
    `<span title="${esc(r.rule || '')}${src}">${esc(r.name || '(no description)')}</span>` +
    `<span class="badge ${cls}">${esc(label)}</span>` +
    `<span class="amt">${amt >= 0 ? '−' : '+'}$${fmtMoney(Math.abs(amt))}</span>` +
    `</div>`;
}

/* --- accounts ------------------------------------------------------------------- */

async function loadAccounts(){
  const s = $('accountsStatus');
  try {
    const r = await api(`/accounts?env=${ENV}`);
    const unmapped = r.accounts.filter(a => !a.mapped).length;
    s.textContent = r.accounts.length + ' account(s)' +
      (unmapped ? ' · ' + unmapped + ' unmapped' : ' · all mapped');
    s.className = unmapped ? 'status wait' : 'status ok';
    $('accountsHint').hidden = !!unmapped;
    const tb = $('accountsTable').querySelector('tbody');
    tb.innerHTML = '';
    $('accountsTable').hidden = !r.accounts.length;
    for (const a of r.accounts){
      const tr = document.createElement('tr');
      tr.innerHTML =
        `<td>${esc(a.name || a.id)}</td><td>${esc(a.institution || '')}</td>` +
        `<td>${esc(a.mask || '')}</td>` +
        `<td>${esc(a.type || '')}/${esc(a.subtype || '')}</td><td>${fmtMoney(a.balance)}</td>` +
        `<td><input type="text" id="path-${esc(a.id)}" value="${esc(a.path || '')}" ` +
          `placeholder="${a.mapped ? '' : '(unmapped)'}"></td>` +
        `<td><button class="ghost" onclick="saveMap('${esc(a.id)}')">Save</button></td>`;
      tb.appendChild(tr);
    }
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function saveMap(id){
  const path = $('path-' + id).value.trim();
  if (!path) return;
  try {
    const r = await api('/accounts/map', {env: ENV, account_id: id, path});
    await api('/recompute', {env: ENV});
  } catch(e){ alert(e.message); }
}

async function initMap(){
  try {
    const r = await api('/accounts/init', {env: ENV});
    $('accountsStatus').textContent = 'drafted ' + r.drafted + ' path(s) — edit to taste';
    loadAccounts();
  } catch(e){ $('accountsStatus').textContent = e.message; $('accountsStatus').className = 'status err'; }
}

/* --- rules + live preview ---------------------------------------------------------- */

async function loadRules(){
  try {
    const r = await api(`/rules?env=${ENV}`);
    USER_RULES = r.rules.filter(x => x._source === 'user');
    const defaults = r.rules.filter(x => x._source === 'default');
    const tb = $('rulesTable').querySelector('tbody');
    tb.innerHTML = '';
    $('rulesEmpty').style.display = USER_RULES.length ? 'none' : 'block';
    for (const rule of USER_RULES){
      const tr = document.createElement('tr');
      tr.innerHTML =
        `<td>${esc(rule.name)}</td><td><code>${esc(rule.match)}</code></td>` +
        `<td>${esc(rule.account)}</td><td>${boundsTxt(rule)}</td>` +
        `<td><button class="mini" onclick="deleteRule('${esc(rule.name)}')">delete</button></td>`;
      tb.appendChild(tr);
    }
    const dtb = $('defaultsTable').querySelector('tbody');
    dtb.innerHTML = '';
    for (const rule of defaults){
      const tr = document.createElement('tr');
      tr.innerHTML =
        `<td>${esc(rule.name)}</td><td><code>${esc(rule.match)}</code></td>` +
        `<td>${esc(rule.account)}</td><td>${boundsTxt(rule)}</td>`;
      dtb.appendChild(tr);
    }
  } catch(e){ /* non-fatal */ }
}
const boundsTxt = r => (r['amount-lte'] ? '≤ ' + esc(r['amount-lte']) : '') +
                      (r['amount-lte'] && r['amount-gt'] ? ' · ' : '') +
                      (r['amount-gt'] ? '> ' + esc(r['amount-gt']) : '');

async function addRule(){
  const s = $('ruleStatus');
  const body = {env: ENV,
    name: $('ruleName').value.trim(),
    match: $('ruleMatch').value.trim(),
    account: $('ruleAccount').value.trim()};
  const lte = $('ruleLte').value.trim(), gt = $('ruleGt').value.trim();
  if (lte) body['amount-lte'] = lte;
  if (gt) body['amount-gt'] = gt;
  try {
    const r = await api('/rules/add', body);
    s.textContent = 'added ✓ · recomputed ' + (r.review ?? '?') + ' now need review';
    s.className = 'status ok';
    $('ruleName').value = $('ruleMatch').value = $('ruleAccount').value =
      $('ruleLte').value = $('ruleGt').value = '';
    loadRules(); loadPreview(); loadDashboard();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function deleteRule(name){
  if (!confirm('Delete rule "' + name + '"?')) return;
  try { await api('/rules/delete', {env: ENV, name}); loadRules(); loadPreview(); }
  catch(e){ alert(e.message); }
}

async function testRule(){
  const s = $('testStatus');
  const sample = $('testSample').value.trim();
  if (!sample) return;
  try {
    const r = await api('/rules/test',
      {env: ENV, sample, amount: $('testAmount').value.trim()});
    if (r.matched)
      { s.textContent = '→ ' + r.matched + ' · ' + r.account; s.className = 'status ok'; }
    else
      { s.textContent = 'no match (would need review)'; s.className = 'status wait'; }
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

// --- live preview: match rules (incl. the in-progress draft) against real rows ----

function activeRules(){
  const m = $('ruleMatch').value.trim();
  const a = $('ruleAccount').value.trim();
  const lte = $('ruleLte').value.trim();
  const gt = $('ruleGt').value.trim();
  const out = [
    ...USER_RULES.map(r => ({...r, _source: 'user'})),
    ...loadRulesCache().map(r => ({...r, _source: 'default'})),
  ];
  if (m && a){
    try { new RegExp(m, 'i'); out.unshift({name: '(draft)', match: m, account: a,
      'amount-lte': lte || undefined, 'amount-gt': gt || undefined}); }
    catch(e){ /* draft regex not valid yet */ }
  }
  return out;
}
let DEFAULTS_CACHE = [];
function loadRulesCache(){ return DEFAULTS_CACHE; }

function matchAny(rules, text, amount){
  for (const r of rules){
    try { if (!new RegExp(r.match, 'i').test(text)) continue; } catch(e){ continue; }
    if (r['amount-lte'] != null && amount != null && amount > Number(r['amount-lte'])) continue;
    if (r['amount-gt'] != null && amount != null && amount <= Number(r['amount-gt'])) continue;
    return r;
  }
  return null;
}

async function loadPreview(){
  let r;
  try { r = await api(`/recent?env=${ENV}`); } catch(e){ return; }
  RECENT = r.rows;
  // refresh defaults cache for the preview's matching
  try {
    const rr = await api(`/rules?env=${ENV}`);
    DEFAULTS_CACHE = rr.rules.filter(x => x._source === 'default');
    if (!USER_RULES.length) loadRules();
  } catch(e){}
  renderPreview();
}

function renderPreview(){
  const list = $('previewList');
  $('previewCount').textContent = RECENT.length ? RECENT.length + ' rows' : '';
  if (!RECENT.length){
    list.innerHTML = '<div class="prow"><span class="muted">No transaction data yet.</span><br>' +
      'Run a sync — or <b>Import full history</b> from the Sync tab — and the ' +
      'preview fills with your real rows.</div>';
    return;
  }
  const rules = activeRules();
  list.innerHTML = '';
  for (const row of RECENT){
    const text = [row.name, row.official_name, row.payee].filter(Boolean).join(' ');
    const amt = Math.abs(Number(row.amount));
    const m = matchAny(rules, text, amt);
    const div = document.createElement('div');
    div.className = 'prow';
    div.innerHTML =
      `<div class="desc">${esc(text || '(no description)')}</div>` +
      `<div class="meta">${esc(row.date || '')} · $${fmtMoney(amt)} · ` +
      `${esc(row.account_id || '')}</div>` +
      (m
        ? `<span class="badge ${m._source === 'default' ? 'cat default' : 'cat'}">→ ` +
          `${esc(m.account)}${m._source === 'default' ? ' (default)' : ''}</span>`
        : `<span class="badge nocat">→ needs review</span>`);
    list.appendChild(div);
  }
}

for (const id of ['ruleMatch', 'ruleAccount', 'ruleLte', 'ruleGt'])
  $(id).addEventListener('input', renderPreview);

/* --- review queue ----------------------------------------------------------------- */

// --- transfers tab ---------------------------------------------------------
let TRANSFERS = { unpaired: [], one_sided: [] };

async function loadTransfers(){
  const d = await api(`/transfers?env=${ENV}`);
  TRANSFERS = d;
  renderTransfers();
}

function legRow(l, extra = ''){
  const sign = Number(l.amount) < 0 ? '+' : '−';
  return `<tr>
    <td>${esc(l.date)}</td>
    <td>${esc(l.name)}</td>
    <td style="text-align:right;font-variant-numeric:tabular-nums">${sign}$${fmtMoney(Math.abs(Number(l.amount)))}</td>
    <td class="muted" style="font-size:.8em">${esc(l.account_path)}</td>
    <td style="white-space:nowrap">${extra}</td>
  </tr>`;
}

function renderTransfers(){
  const up = TRANSFERS.unpaired || [];
  const byAmount = {};
  up.forEach(l => {
    const k = Math.abs(Number(l.amount)).toFixed(2);
    (byAmount[k] = byAmount[k] || []).push(l);
  });
  $('transferUnpaired').innerHTML = up.length ?
    `<table style="width:100%;border-collapse:collapse;font-size:.88em">
      <tr style="border-bottom:2px solid var(--line,#ccc)">
        <th style="text-align:left;padding:.3rem .4rem">date</th>
        <th style="text-align:left;padding:.3rem .4rem">name</th>
        <th style="text-align:right;padding:.3rem .4rem">amount</th>
        <th style="text-align:left;padding:.3rem .4rem">account</th>
        <th style="text-align:right;padding:.3rem .4rem">resolve</th>
      </tr>` +
    up.map(l => {
      const k = Math.abs(Number(l.amount)).toFixed(2);
      const cands = (byAmount[k] || []).filter(x => x.id !== l.id);
      const pairCtl = cands.length ?
        `<select id="pairSel-${l.id}" style="font-size:.85em">` +
        cands.map(c =>
          `<option value="${c.id}">${esc(c.date)} ${esc(c.name)}</option>`).join('') +
        `</select> ` +
        `<button class="act" onclick="pairLegs('${l.id}', 'pairSel-${l.id}')">pair</button>`
        : '<span class="muted" style="font-size:.85em">no matching amount</span>';
      return legRow(l, pairCtl +
        ` <button class="ghost" onclick="markOneSided('${l.id}')">one-sided</button>`);
    }).join('') + `</table>`
    : '<div class="ok">✓ every transfer leg is paired or acknowledged</div>';

  const os = TRANSFERS.one_sided || [];
  $('transferOneSided').innerHTML = os.length ?
    `<table style="width:100%;border-collapse:collapse;font-size:.88em">
      <tr style="border-bottom:2px solid var(--line,#ccc)">
        <th style="text-align:left;padding:.3rem .4rem">date</th>
        <th style="text-align:left;padding:.3rem .4rem">name</th>
        <th style="text-align:right;padding:.3rem .4rem">amount</th>
        <th style="text-align:left;padding:.3rem .4rem">account</th>
        <th style="text-align:right;padding:.3rem .4rem"></th>
      </tr>` +
    os.map(l => legRow(l,
      `<button class="ghost" onclick="unmarkOneSided('${l.id}')">undo</button>`)).join('') +
    `</table>`
    : '<div class="muted">none acknowledged yet</div>';
}

async function pairLegs(a, selId){
  const b = $(selId).value;
  const r = await api('/transfers/pair', { env: ENV, a, b });
  if (r.error) { alert(r.error); return; }
  loadTransfers();
}
async function markOneSided(id){
  const r = await api('/transfers/onesided', { env: ENV, id });
  if (r.error) { alert(r.error); return; }
  loadTransfers();
}
async function unmarkOneSided(id){
  const r = await api('/transfers/unmark', { env: ENV, id });
  if (r.error) { alert(r.error); return; }
  loadTransfers();
}

// --- spending tab (ECharts) ---------------------------------------------
let SPEND_DATA = null;
let spendTreemapChart = null;
let spendLinesChart = null;

async function loadSpending(){
  const inc = $('spendInv').checked ? '1' : '0';
  const d = await api(`/spending?env=${ENV}&investments=${inc}`);
  SPEND_DATA = d;
  renderSpendTreemap(d);
  renderSpendLines(d);
}

function renderSpendTreemap(d){
  const el = $('spendTreemap');
  if (!spendTreemapChart) spendTreemapChart = echarts.init(el);
  const cats = d.categories || [];
  spendTreemapChart.setOption({
    tooltip: {
      formatter: p => `<b>${esc(p.name)}</b><br>$${fmtMoney(p.value)}`,
    },
    series: [{
      type: 'treemap',
      roam: false,
      nodeClick: false,
      breadcrumb: { show: false },
      label: {
        show: true,
        formatter: p => `${p.name}\n$${fmtMoney(p.value)}`,
      },
      upperLabel: { show: false },
      data: cats.map(c => ({
        name: c.name,
        value: Number(c.total),
      })),
    }],
  }, true);
  spendTreemapChart.off('click');
  spendTreemapChart.on('click', p => {
    if (p.componentType === 'series' && SPEND_DATA) {
      const c = (SPEND_DATA.categories || []).find(x => x.name === p.name);
      if (c) showSpendDialog(c);
    }
  });
}

function renderSpendLines(d){
  const el = $('spendLines');
  if (!spendLinesChart) spendLinesChart = echarts.init(el);
  const months = d.months || [];
  const cats = d.categories || [];
  spendLinesChart.setOption({
    tooltip: { trigger: 'axis' },
    legend: {
      type: 'scroll',
      bottom: 0,
      data: cats.map(c => c.name),
    },
    grid: { left: 56, right: 16, top: 16, bottom: 56 },
    xAxis: { type: 'category', data: months, boundaryGap: false },
    yAxis: {
      type: 'value',
      axisLabel: { formatter: v => '$' + Number(v).toLocaleString() },
    },
    series: cats.map(c => ({
      name: c.name,
      type: 'line',
      smooth: false,
      symbol: 'circle',
      symbolSize: 4,
      data: months.map(m => Number((c.series || {})[m] || 0)),
    })),
  }, true);
}

function showSpendDialog(c){
  $('spendDialogTitle').textContent =
    `${c.name} — $${fmtMoney(Number(c.total))} · ${c.rows.length} transaction(s)`;
  const rows = c.rows.map(r =>
    `<tr><td>${esc(r.date)}</td><td>${esc(r.name)}</td>` +
    `<td style="text-align:right;font-variant-numeric:tabular-nums">$${fmtMoney(Number(r.amount))}</td>` +
    `<td class="muted" style="font-size:.8em">${esc(r.account_path)}</td>` +
    `<td class="muted" style="font-size:.8em">${esc(r.category)}</td></tr>`
  ).join('');
  $('spendDialogBody').innerHTML =
    `<table style="width:100%;border-collapse:collapse;font-size:.88em">` +
    `<tr style="border-bottom:2px solid var(--line,#ccc);text-align:left">` +
    `<th style="padding:.3rem .4rem">date</th><th style="padding:.3rem .4rem">payee</th>` +
    `<th style="padding:.3rem .4rem;text-align:right">amount</th>` +
    `<th style="padding:.3rem .4rem">account</th><th style="padding:.3rem .4rem">category</th></tr>` +
    rows + `</table>`;
  $('spendDialog').hidden = false;
}
function closeSpendDialog(){ $('spendDialog').hidden = true; }
$('spendDialog').addEventListener('click', e => {
  if (e.target === $('spendDialog')) closeSpendDialog();
});

async function loadReview(){
  let d;
  try { d = await api(`/review?env=${ENV}`); } catch(e){ return; }
  $('reviewCount').textContent = d.count
    ? d.count + ' row(s)' : '— empty, nothing to decide';
  const knownCats = [...new Set(RECENT.map(r => r.category).filter(Boolean))]
    .sort();
  const dl = document.createElement('datalist');
  dl.id = 'catList';
  dl.innerHTML = [...new Set([...knownCats,
    'Expenses:Groceries','Expenses:Gas','Expenses:Convenience',
    'Expenses:FastFood','Expenses:Restaurants','Expenses:Shopping',
    'Expenses:Utilities','Expenses:Insurance','Expenses:Phone',
    'Expenses:Fitness','Expenses:Medical','Expenses:Auto','Expenses:Travel',
    'Income:Payroll','Income:Interest','Liabilities:CreditCard',
    'Liabilities:Mortgage','Liabilities:StudentLoan',
    'Assets:InTransit'])].map(c => `<option value="${esc(c)}">`).join('');
  $('reviewList').innerHTML = '';
  if (dl.parentNode) dl.remove();
  $('reviewList').appendChild(dl);
  if (!d.rows.length){
    $('reviewList').innerHTML =
      '<span class="ok">✓ nothing waiting</span>';
  }
  for (const r of d.rows){
    const div = document.createElement('div');
    div.style.marginBottom = '.6rem';
    div.innerHTML =
      `<div class="txrow" style="border:0">` +
      `<span class="muted">${esc((r.date || '').slice(0, 10))}</span>` +
      `<span>${esc(r.name || '(no description)')}</span>` +
      `<span></span>` +
      `<span class="amt">−$${fmtMoney(Math.abs(Number(r.amount)))}</span></div>` +
      `<div class="row" style="margin:-.3rem 0 0 5.2rem">` +
      `<input list="catList" type="text" placeholder="category, e.g. Expenses:Groceries" ` +
      `class="revAcct" style="width:18rem" value="">` +
      `<button class="mini" onclick="assignReview(this)">Categorize</button>` +
      `<span class="status revStatus"></span></div>`;
    $('reviewList').appendChild(div);
  }
  const ul = $('unpairedList');
  ul.innerHTML = (d.unpaired_transfers || []).length
    ? d.unpaired_transfers.map(t =>
        `<div class="kv" style="margin:.3rem 0">· ${esc(t.date)} ${esc(t.name)} ` +
        `$${fmtMoney(Math.abs(Number(t.amount)))} — ${esc(t.account_path)}</div>`).join('')
    : '<span class="muted">none</span>';
}

async function assignReview(btn){
  // the generated row is: outer div > (.txrow, .row > (input, button, status))
  const div = btn.parentElement.parentElement;
  const row = div.querySelector('.txrow');
  const acct = div.querySelector('.revAcct').value.trim();
  const status = div.querySelector('.revStatus');
  if (!acct){ status.textContent = 'pick a category first'; status.className = 'status wait'; return; }
  const payee = row.children[1].textContent;
  btn.disabled = true;
  status.textContent = 'creating rule + recomputing…'; status.className = 'status wait';
  try {
    const r = await api('/review/assign', {env: ENV, payee, account: acct});
    status.textContent = 'done — ' + (r.review ?? '?') + ' left to review';
    status.className = 'status ok';
    loadReview(); loadDashboard();
  } catch(e){
    status.textContent = e.message; status.className = 'status err';
    btn.disabled = false;
  }
}

/* --- sync / pipeline ----------------------------------------------------------------- */

function loadCron(){
  api(`/state?env=${ENV}`).then(st => {
    $('cronLine').textContent =
      `30 6 * * * cd ${st.app_dir} && python3 -m beangulp_plaid --env ${ENV} fetch >> out/server.log 2>&1`;
    loadRawStats();
  }).catch(() => {});
}

async function loadRawStats(){
  try {
    const d = await api(`/dashboard?env=${ENV}`);
    const r = d.raw || {};
    $('rawStats').innerHTML = r.batches
      ? `<b>raw log:</b> ${r.batches} batch(es) · ${r.raw_rows} raw row(s) · ` +
        `${r.current_rows} current row(s) — append-only, never modified. ` +
        `Derived: ${d.summary?.posted ?? 0} posted, ${d.review_count ?? 0} to review.`
      : '<span class="muted">raw log is empty — fetch or import full history first.</span>';
  } catch(e){}
}

async function doRecompute(){
  const s = $('syncStatus');
  s.textContent = 'recomputing…'; s.className = 'status wait';
  try {
    const r = await api('/recompute', {env: ENV});
    s.textContent = `done ✓ ${r.rows} rows, ${r.review} to review, ` +
      `${r.transfers_paired} paired — ${r.changed ? 'ledger changed' : 'no change'}`;
    s.className = 'status ok';
    showPipelineResult(r);
    loadRawStats(); loadDashboard();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function backfill(){
  const s = $('syncStatus');
  s.textContent = 'importing full history (this can take a minute)…';
  s.className = 'status wait';
  try {
    const r = await api('/backfill', {env: ENV});
    s.textContent = `done ✓ ${r.fetched} rows imported — ${r.report}`;
    s.className = 'status ok';
    showPipelineResult(r);
    loadRawStats(); loadDashboard();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

function showPipelineResult(r){
  $('syncResult').innerHTML =
    `<div>${esc(r.report || 'no rows')}</div>` +
    (r.changed === false ? '<div>nothing changed — no rewrite</div>'
      : `<div>ledger: <code>${esc((r.ledger || '').split('/').pop())}</code></div>`) +
    (r.review != null ? `<div>${r.review} row(s) need review</div>` : '') +
    (r.transfers_paired != null ? `<div>${r.transfers_paired} paired transfer(s), ` +
      `${r.transfers_unpaired} unpaired leg(s)</div>` : '');
}

async function runSync(mode){
  const s = $(mode === 'range' ? 'rangeStatus' : 'syncStatus');
  const h = $('hdrSyncStatus');
  const btn = mode === 'range' ? null : $('syncBtn');
  if (btn) btn.disabled = true;
  s.textContent = 'running…'; s.className = 'status wait';
  h.textContent = 'syncing…'; h.className = 'status wait';
  const body = {env: ENV, mode};
  if (mode === 'range') body.start = $('rangeStart').value;
  try {
    const r = await api('/sync', body);
    s.textContent = 'done ✓'; s.className = 'status ok';
    h.textContent = 'sync done ✓'; h.className = 'status ok';
    setTimeout(() => { h.textContent = ''; }, 4000);
    showPipelineResult(r);
    loadRawStats(); poll(); loadDashboard();
  } catch(e){
    s.textContent = e.message; s.className = 'status err';
    h.textContent = 'sync failed'; h.className = 'status err';
  }
  if (btn) btn.disabled = false;
}

async function hdrSync(){
  await runSync('cursor');
}

/* --- ledger ------------------------------------------------------------------------ */

async function loadFiles(){
  try {
    const r = await api(`/files?env=${ENV}`);
    const ul = $('fileList');
    ul.innerHTML = '';
    if (!r.files.length){
      ul.innerHTML = '<li style="cursor:default">no files yet — run a sync</li>';
      return;
    }
    for (const f of r.files){
      const li = document.createElement('li');
      li.innerHTML = `<span>${esc(f.name)}${f.derived ? ' <span class="badge cat">current</span>' : ''}</span>` +
        `<span class="muted">${new Date(f.mtime*1000).toLocaleString()} · ${Math.max(1, Math.round(f.size/1024))} KB</span>`;
      li.onclick = () => showFile(f.name, li);
      ul.appendChild(li);
    }
    showFile(r.files[0].name, ul.firstChild);
  } catch(e){ /* non-fatal */ }
}

async function showFile(name, li){
  document.querySelectorAll('#fileList li').forEach(x => x.classList.remove('cur'));
  if (li) li.classList.add('cur');
  try {
    const r = await api(`/ledger?env=${ENV}&file=${encodeURIComponent(name)}`);
    $('ledgerPre').textContent = r.text;
    $('ledgerFile').textContent = r.file;
  } catch(e){ $('ledgerPre').textContent = e.message; }
}

// default range start: 90 days ago
(() => {
  const d = new Date(Date.now() - 90*86400000);
  $('rangeStart').value = d.toISOString().slice(0, 10);
})();

poll();
loadDashboard();
</script>
</body></html>
"""
